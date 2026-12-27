"""A corrected text answer can be exported without attributing its predecessor's review to it."""

from lib.contexts.datasets.contracts import without_control_text_metadata

from .candidate_content import candidate_digest as digest
from .answer_delivery import answer_sections, review_document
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


def section_assignments(target, row, observed, evidence):
    """A single review can request edits from more than one author session."""
    if not document_correction_requested(observed):
        return []
    messages, focus = row["messages"], observed["focus"]
    sections = assigned_sections(messages, observed)
    if focus["turn"] not in sections:
        return []
    primary = next_hint(target, row, observed, evidence)
    if not primary and focus["retain"]:
        # A paraphrase cannot grant edit authority. Keep it as advice; only the
        # explicitly assigned answer ranges can be edited in this mode.
        primary = next_hint(target, row, {**observed, "focus": {**focus, "retain": ""}}, evidence)
        if primary and focus["turn"] == len(answer_positions(messages)):
            primary["retain_meaning"] = focus["retain"]
    if not primary or not any(primary["reconsider"] in p["text"] for p in sections[focus["turn"]]):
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
