"""A corrected text answer can be exported without attributing its predecessor's review to it."""

import re

from lib.contexts.datasets.contracts import without_control_text_metadata

from .candidate_content import _evidence_quote_spans, candidate_digest as digest
from .answer_delivery import answer_sections, review_document
from .document_quotes import assigned_quote, numbered_user_quotes, script_evidence_quote
from .guided_review import (
    answer_positions, document_correction_requested, document_edits, guided_release_valid, next_hint,
    parse_guided_submission, single_document_review, unchanged_task,
)


UNREVIEWED = "revised_unreviewed"


def assigned_sections(messages, observed):
    """Resolve reviewer-supplied ranges against the original numbered answer, never a later draft."""
    notes = document_edits(observed)
    grouped = {}
    if not notes:
        return grouped
    for turn in review_document(messages):
        for part in answer_sections(turn["answer"]):
            first, last = next(iter(part)), next(reversed(part))
            key = first if first == last else f"{first}-{last}"
            if key in notes:
                grouped.setdefault(turn["turn"], []).append(
                    {"refs": list(part), "text": "".join(part.values()).strip(), "note": notes.pop(key)})
    return {} if notes else grouped


def _expand_evidence_quote(anchor, evidence, *, source_note=False):
    """Restore an omitted span only inside the author's verified material."""
    text = (evidence or {}).get("teacher_evidence") or ""
    if not text or anchor in text:
        return None
    if source_note:
        # A parenthetical explanation of a closed source citation is not part
        # of the evidence. Never discard an arbitrary qualifier or a second quote.
        anchor = re.sub(r"(?<=[。！？][」』”])\s*（\s*source_evidence\b[^（）\r\n]+）\s*\Z", "", anchor)
        if anchor in text:
            return anchor if text.count(anchor) == 1 and _evidence_quote_spans(evidence, [anchor]) else None
    # Adjacent Chinese sentences can be quoted on one line. Preserve their
    # exact source bytes, never bridge paragraphs, split numbers or join blocks.
    sentences = re.split(r"(?<=[。！？；])(?=\S)", anchor)
    if len(sentences) > 1 and "\n" in text:
        pattern = re.compile(r"(?:\r?\n)?".join(map(re.escape, sentences)))
        match = pattern.search(text)
        if match:
            if pattern.search(text, match.start() + 1):
                return None
            quote = match.group()
            return quote if _evidence_quote_spans(evidence, [quote]) else None
    pieces = [s.strip() for s in re.split(r"…+|\.{3,}", anchor)]
    if len(pieces) < 2 or not all(any(c.isalnum() for c in s) for s in pieces):
        return None
    # Each piece must belong to a real block, never to a synthetic block join.
    spans = _evidence_quote_spans(evidence, pieces)
    if not spans:
        return None
    start, end = text.find(pieces[0]), 0
    for piece in pieces:
        offset = text.find(piece)
        if offset < 0 or offset < end or text.find(piece, offset + 1) >= 0:
            return None
        end = offset + len(piece)
    if "source_block_index" in spans[0]:
        first, last = spans[0]["source_block_index"], spans[-1]["source_block_index"]
        if "\n\n".join(evidence["teacher_evidence_blocks"]).strip() != text.strip():
            return None
        if first != last:
            # Disjoint selections must still come from the same numbered
            # material, in its original order. A document id alone is weaker.
            ranges = evidence.get("source_line_ranges", [])[first:last + 1]
            if (len(ranges) != last - first + 1 or not ranges[0].get("material_id")
                    or any(r["material_id"] != ranges[0]["material_id"] for r in ranges)
                    or any(a["end_line"] >= b["start_line"] for a, b in zip(ranges, ranges[1:]))):
                return None
            sources = evidence.get("teacher_evidence_source_ids")
            if sources and len(set(sources[first:last + 1])) != 1:
                return None
    return text[start:end]


def _adjacent_blocks(row, evidence, passage, turns):
    """Permit an elision over a lookup and a selection only when contiguous in the same source unit."""
    unit = row.get("source_context") or {}
    source, material = unit.get("source_id"), unit.get("id")
    text = unit.get("text") or ""
    if (not source or not material or row.get("source_id") != source or evidence.get("source_id") != source
            or evidence.get("source_line_scope") != "selected" or text.count(passage) != 1):
        return
    # A hit from a different unit might repeat the same wording. Require
    # its original offsets as well as the verified passage text.
    start = text.index(passage)
    receipts = row.get("turn_reviews") or [row]
    if not any(hit.get("unit_id") == material and hit.get("source_id") == source
               and hit.get("start") == start and hit.get("end") == start + len(passage)
               and hit.get("text") == passage
               for n, receipt in enumerate(receipts, 1) if n in turns
               for hit in receipt.get("native_generation", {}).get("answer_retrieval", ())):
        return
    blocks = evidence.get("teacher_evidence_blocks", ())
    ranges = evidence.get("source_line_ranges", ())
    sources = evidence.get("teacher_evidence_source_ids", ())
    if len(ranges) != len(blocks) or len(sources) != len(blocks):
        return
    lines = text.splitlines(keepends=True)
    for block, selection, owner in zip(blocks, ranges, sources):
        if (owner != source or selection["material_id"] != material or not block or text.count(block) != 1
                or "".join(lines[selection["start_line"] - 1:selection["end_line"]]) != block):
            continue
        for joined in (passage + block, block + passage):
            if joined in text:
                yield joined


def _lookup_anchor(anchor, turn, row, evidence, passages):
    """Only replayed, same-document hits available by the disputed turn can ground this edit."""
    matches = []
    for item in passages:
        earlier = [n for n in item["turns"] if 1 <= n <= turn]
        if not earlier:
            continue
        text = item["text"]
        if anchor in text and text.find(anchor, text.index(anchor) + 1) >= 0:
            return None
        quote = anchor if anchor in text else _expand_evidence_quote(anchor, {"teacher_evidence": text})
        if quote:
            matches.append((quote, max(earlier)))
        elif "…" in anchor or "..." in anchor:
            for joined in _adjacent_blocks(row, evidence or {}, text, earlier):
                if quote := _expand_evidence_quote(anchor, {"teacher_evidence": joined}):
                    matches.append((quote, max(earlier)))
    if len(matches) == 1:
        return matches[0]


def _section_hint(target, row, observed, evidence, passages, sections):
    """Resolve only the assignment copy. The checkpoint still contains the submitted verdict and excerpts."""
    focus = observed["focus"]
    turn, anchor = focus["turn"], focus["anchor"]
    turns = review_document(row["messages"])[:turn]
    defect = assigned_quote(focus["defect"], turns[-1]["answer"], sections)
    if not defect:
        return None
    users = ["".join(t["user"].values()) for t in turns]
    binding = {}
    source = (evidence or {}).get("teacher_evidence") or ""
    if not any(anchor in text for text in users) and anchor not in source:
        if quotes := numbered_user_quotes(anchor, turns):
            anchor = next(iter(quotes.values()))
            binding["user_evidence"] = quotes
        elif expanded := _expand_evidence_quote(anchor, evidence, source_note=True):
            anchor = expanded
        elif original := script_evidence_quote(anchor, source):
            if any(original in text for text in users) or not _evidence_quote_spans(evidence, [original]):
                return None
            anchor = original
        else:
            # Do not splice an elided user quote across messages.
            matches = [q for text in users if (q := _expand_evidence_quote(anchor, {"teacher_evidence": text}))]
            if len(matches) == 1:
                anchor = matches[0]
            elif not matches and (hit := _lookup_anchor(anchor, turn, row, evidence, passages)):
                anchor, binding["evidence_turn"] = hit
                evidence = {"teacher_evidence": anchor}
            else:
                return None
    focus = {**focus, "defect": defect, "anchor": anchor}
    # task_notes contains *additional* issues. An explicit edit in an
    # authenticated section is sufficient, but cannot authorize a whole turn.
    # Replay in draft order even if storage sorted the margin keys lexically.
    notes = list(observed["task_notes"])
    for part in sections:
        if part["note"] not in notes:
            notes.append(part["note"])
    request = {**observed, "focus": focus, "task_notes": notes}
    hint = next_hint(target, row, request, evidence)
    if not hint and focus["retain"]:
        # A paraphrase grants no edit authority. It can only advise the final author.
        hint = next_hint(target, row, {**request, "focus": {**focus, "retain": ""}}, evidence)
        if hint and turn == len(answer_positions(row["messages"])):
            hint["retain_meaning"] = focus["retain"]
    if not hint or hint["reconsider"] != defect:
        return None
    if "evidence_turn" in binding:
        # The author may not have the cited lookup in the current session.
        hint.setdefault("guidance", []).append("请对照同一来源的原文核实 " + anchor)
    return {**hint, **binding}


def section_assignments(target, row, observed, evidence, *, passages=()):
    """A single review can request edits from more than one author session."""
    if not document_correction_requested(observed):
        return []
    messages, focus = row["messages"], observed["focus"]
    sections = assigned_sections(messages, observed)
    if focus["turn"] not in sections:
        return []
    primary = _section_hint(target, row, observed, evidence, passages, sections[focus["turn"]])
    if not primary:
        return []
    jobs = []
    for turn, parts in sections.items():
        index = answer_positions(messages)[turn - 1]
        if turn == focus["turn"]:
            hint = primary
        else:
            if target != "multiturn":
                return []
            user = next(m["content"] for m in reversed(messages[:index]) if m["role"] == "user")
            hint = {"turn": turn, "index": index, "origin": "user", "anchor": user,
                    "preserve": "", "reconsider": parts[0]["text"]}
        jobs.append({**hint, "passage": hint["reconsider"], "document_edit": True,
                     "sections": [{"refs": p["refs"], "note": p["note"]} for p in parts]})
    return jobs


def verified_document_changes(before, after, observed, edits):
    """Reconstruct all changed turns from their literal edits, checking unchanged turns as well."""
    from lib.contexts.workflows.contracts import verify_document_sections

    sections = assigned_sections(before["messages"], observed)
    if not sections or not after or [e["turn"] for e in edits] != list(sections):
        return False
    current = before
    for job in edits:
        turn = job["turn"]
        index = answer_positions(before["messages"])[turn - 1]
        candidate = {**current, "messages": list(current["messages"])}
        candidate["messages"][index] = after["messages"][index]
        if not unchanged_task(current, candidate, index):
            return False
        if not verify_document_sections(before["messages"][index], after["messages"][index], turn,
                                        sections[turn], job["passage_edit"]):
            return False
        current = candidate
    return (current["messages"] == after["messages"]
            and unchanged_task(current, after, index))


def revision_receipt(payload, audit, config):
    return {"mode": "auto", "node": "review", "assessment": "guided_review", "attempts": 1,
            "status": "released_advisory", "review_status": UNREVIEWED,
            "candidate_sha256": digest(payload), "guided_sha256": digest(audit), "config_sha256": digest(config)}


def _confirmed_changes(before, after, observed, hint, revision):
    from lib.contexts.workflows.contracts import document_preview_valid

    positions = answer_positions(before["messages"])
    sections = assigned_sections(before["messages"], observed)
    edits = revision.get("turn_edits") or [{"turn": hint["turn"], "passage_edit": revision["passage_edit"]}]
    if document_edits(observed) and (not sections or [e["turn"] for e in edits] != list(sections)):
        return False
    for entry in edits:
        turn = entry["turn"]
        index = positions[turn - 1]
        job = hint
        if sections:
            parts = sections[turn]
            job = {"turn": turn, "sections": [{"refs": p["refs"], "note": p["note"]} for p in parts],
                   "passage": hint["passage"] if turn == hint["turn"] else parts[0]["text"],
                   "preserve": hint["preserve"] if turn == hint["turn"] else ""}
        if not document_preview_valid(before["messages"][index], after["messages"][index],
                                      job, entry["passage_edit"]):
            return False
    return True


def guided_publication_valid(row, payload, config):
    """Publishing an ungraded edit grants no approval for preference or experience learning."""
    if row.get("semantic_status") != UNREVIEWED:
        return guided_release_valid(row, payload, config)
    try:
        audit, first = row["guided_review"], row["reviewed_first_draft"]
        if (not single_document_review(config, row) or not config["guided_rounds"]
                or row["status"] != "eligible" or audit["version"] != 2 or audit["stop"] != UNREVIEWED
                or audit["target"] not in ("sft", "multiturn") or audit["archive_sha256"] != digest(first)
                or row.get("review_observation")):
            return False
        attempt, = audit["attempts"]
        observed, before = attempt["observation"], first["record"]
        original = without_control_text_metadata({"messages": before["messages"]})
        current = without_control_text_metadata({"messages": row["messages"]})
        if row.get("reasoning_route") == "sft_native_projection":
            messages = row["messages"]
            if (audit["target"] != "sft" or payload != {"question": messages[:-1],
                    "answer": messages[-1]["content"], "reasoning": [messages[-1]["reasoning_content"]]}):
                return False
            payload = current
        if (row["review_repair"] != revision_receipt(payload, audit, config)
                or payload != current or current == original or not single_document_review(config, before)
                or first["payload"] != original or attempt["payload"] != original or "delivery" in attempt
                or observed != first["observation"] or observed["status"] != "observed"
                or observed["checkpoint"]["candidate_sha256"] != digest(original)
                or observed["checkpoint"]["response_sha256"] != digest(observed["raw_response"])
                or observed["checkpoint"].get("document_review") != "single"):
            return False
        decision = parse_guided_submission(observed["raw_response"])
        if (not document_correction_requested(observed) or not attempt.get("revision")
                or any(observed[k] != v for k, v in decision.items())):
            return False
        turn = decision["focus"]["turn"]
        positions = answer_positions(original["messages"])
        hint = attempt["hint"]
        if (config.get("document_preview_version") and (hint.get("document_edit") or document_edits(observed))
                and not _confirmed_changes(before, row, observed, hint, attempt["revision"])):
            return False
        if edits := attempt["revision"].get("turn_edits"):
            return (audit["target"] == "multiturn" and turn == hint["turn"]
                    and verified_document_changes(before, row, observed, edits))
        return (1 <= turn <= len(positions) and hint["turn"] == turn and hint["index"] == positions[turn - 1]
                and (audit["target"] != "sft" or turn == len(positions))
                and unchanged_task(before, row, hint["index"]))
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return False
