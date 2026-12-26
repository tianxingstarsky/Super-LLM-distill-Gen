"""Project real, reviewed edits onto exactly the input seen at the changed turn."""
from copy import deepcopy
import re

from lib.contexts.datasets.contracts import with_source_control_text, without_control_text_metadata
from lib.domain.workflow_quality import same_answer, text_issue
from .candidate_content import candidate_digest
from .guided_review import guided_release_valid, answer_positions
from .answer_delivery import review_document, review_fragments, _source_excerpt


def checked_passages(source, side, *, failed_only=False):
    """Cite inspected passages, never a previous verdict or an answer from another turn."""
    if source.get("version") != 3:
        return []
    attempts = source["revision"]["guided_review"]["attempts"]
    entry = attempts[source["attempt"] if side == "rejected" else -1]
    turn = source["turn"]
    checks = (entry.get("delivery") or {}).get("raw_response", {}).get("checks", [])
    if not checks:
        return []
    answer = review_document(entry["payload"]["messages"])[turn - 1]["answer"]
    refs = {ref.strip() for check in checks if check["turn"] == turn and (not failed_only or not check["ok"])
            for ref in check["quote"].split(",")}
    return [value.strip() for key, value in answer.items() if key in refs and value.strip()]


def _distinct_passages(text, other, *, budget=1200):
    """Bound only the duplicate excerpts; the reviewer still receives both full candidates."""
    shared = {p.strip() for p in review_fragments(other, version=2)}
    excerpts = []
    for part in review_fragments(text, version=2):
        quote = part.strip()
        if quote and quote not in shared and len(quote) <= budget:
            excerpts.append(quote)
            shared.add(quote)
            budget -= len(quote)
    return excerpts


def comparison_focus(row, labels):
    """Show both sides of a revised turn without exposing the earlier review or edit direction."""
    source = row["preference_negative_source"]
    if source.get("version") != 3:
        return {}
    messages = {labels[side]: row[side][0] for side in labels}
    checked = {labels[side]: checked_passages(source, side) for side in labels}
    # A reasoning defect can stop review before the visible answer is checked.
    # In that case use the same comparison for both answers, never one side's checks.
    focus = {}
    for label, other in (("A", "B"), ("B", "A")):
        own, peer = messages[label], messages[other]
        focus[label] = {
            "reasoning": _distinct_passages(own.get("reasoning_content") or "", peer.get("reasoning_content") or ""),
            "answer": checked[label] if all(checked.values()) else _distinct_passages(own["content"], peer["content"]),
        }
    return focus if any(any(parts.values()) for parts in focus.values()) else {}


def common_claims(row):
    """The same claim in both answers is not corroboration by a second source."""
    left, right = (row[k][0]["content"] for k in ("chosen", "rejected"))
    return sorted({part.strip() for body, other in ((left, right), (right, left))
                   for part in review_fragments(body) if any(c.isalpha() for c in part)
                   and part.strip() in other})


def _quoted_span(original, quote):
    # A reviewer can cite several complete lines with an ellipsis. Only
    # restore omitted text if every line exists exactly once, in that order.
    pieces = [p.strip() for p in re.split(r"\.{3}|…+", quote)]
    lines = {line.strip() for line in original.splitlines()}
    if len(pieces) > 1 and all(p and p in lines and original.count(p) == 1 for p in pieces):
        start = end = original.index(pieces[0])
        for piece in pieces:
            offset = original.index(piece)
            if offset < end:
                return quote
            end = offset + len(piece)
        return original[start:end]
    span = _source_excerpt(quote, {"answer": original}, set())
    if isinstance(span, str) and span.replace("**", "") == quote and span in original:
        return span
    return quote


def bind_repair_quotes(row, proof):
    """Resolve rendered emphasis to its exact source. Never use approximate text or numbers."""
    bound = deepcopy(proof)
    if not isinstance(proof, dict) or proof.get("status") != "resolved":
        return bound
    for side, key in (("chosen", "fix_quote"), ("rejected", "defect_quote")):
        quote = proof.get(key)
        if not isinstance(quote, str) or not quote.strip():
            continue
        original = row[side][0]["content"]
        if quote not in original and quote not in (row[side][0].get("reasoning_content") or ""):
            bound[key] = _quoted_span(original, quote)
    return bound


def _authored_prefix(attempts, step, position):
    """A carried-over answer was authored before its surrounding turns were edited."""
    messages = attempts[step]["payload"]["messages"]
    while step and attempts[step - 1]["payload"]["messages"][position] == messages[position]:
        step -= 1
    return attempts[step]["payload"]["messages"][:position]


def _changes(row, config):
    audit = row["guided_review"]
    final = without_control_text_metadata({"messages": row["messages"],
        **{k: row[k] for k in ("images", "tools") if row.get(k)}})
    if (row.get("status") != "eligible" or row["review_repair"].get("grade") == "B" or row.get("tools")
            or not guided_release_valid(row, final, config)):
        return
    positions = answer_positions(final["messages"])
    seen = set()
    for n, attempt in enumerate(audit["attempts"][:-1]):
        hint = attempt.get("hint", {})
        pos = hint.get("index")
        if (pos not in positions or pos in seen or attempt.get("scope_return") or "restore" in hint
                or hint.get("turn") != positions.index(pos) + 1):
            continue
        obs, delivery = attempt["observation"], attempt.get("delivery")
        if delivery:
            if not any(c["turn"] == hint["turn"] and not c["ok"] for c in delivery["raw_response"]["checks"]):
                continue
        elif obs["verdict"]["keep"] or obs["focus"]["turn"] != hint["turn"]:
            continue
        before = attempt["payload"]
        messages, prior = final["messages"], before["messages"]
        # A later correction of an earlier answer changes the question's context.
        if (prior[:pos] != messages[:pos]
                or _authored_prefix(audit["attempts"], n, pos) != messages[:pos]
                or _authored_prefix(audit["attempts"], len(audit["attempts"]) - 1, pos) != messages[:pos]
                or before.get("images") != final.get("images")
                or before.get("tools") != final.get("tools")
                or same_answer(prior[pos]["content"], messages[pos]["content"])
                or any(text_issue(m.get("reasoning_content")) or text_issue(m.get("content"))
                       for m in (prior[pos], messages[pos]))):
            continue
        if row.get("images"):
            # A historical OCR-only pass cannot certify an image comparison.
            checks = (obs, audit["attempts"][-1]["observation"])
            if any(check.get("independent_image_read", {}).get("images") != row["images"] for check in checks):
                continue
        owned = with_source_control_text(row["messages"][:pos + 1], row)
        seen.add(pos)
        # Single-turn projections share one task identity at publication.
        pair_id = row["id"] if audit["target"] == "sft" else candidate_digest(
            ["revision_pair_v1", audit["target"], row["id"], pos])
        yield {"id": pair_id,
               "prompt": owned[:-1], "chosen": [owned[-1]], "rejected": [prior[pos]],
               "turn": hint["turn"], "attempt": n}


def revision_pairs(row, config):
    """At most one candidate per corrected turn. Separate blind comparison is mandatory."""
    snapshot = {k: row[k] for k in ("id", "parent_id", "source_id", "source_context", "qa_contract",
        "messages", "tools", "images", "family_id", "control_text_config", "control_text_node",
        "semantic_status", "status", "reviewed_first_draft", "review_observation", "review_repair",
        "guided_review", "native_sft_review_evolution") if k in row}
    for change in _changes(snapshot, config):
        source = {"version": 3, "kind": "reviewed_failure", "origin": "guided_revision",
                  "source_id": row["source_id"], "config": config, "revision": snapshot,
                  "turn": change.pop("turn"), "attempt": change.pop("attempt")}
        yield deepcopy({**change, "preference_negative_source": source})


def validate_revision_pair(record, recipe):
    source = record["preference_negative_source"]
    try:
        revision, config = source["revision"], source["config"]
        if recipe is not None and (not recipe.get("revision_preference")
                or recipe.get("preference_review_version") != 1 or config != recipe.get("review_repair")):
            raise ValueError
        if record.get("tools") or any(record.get(k) != revision.get(k)
                for k in ("images", "source_id", "source_context", "qa_contract", "family_id", "parent_id")):
            raise ValueError
        for expected in revision_pairs(revision, config):
            if all(record.get(k) == value for k, value in expected.items()):
                return True
    except (KeyError, TypeError, AttributeError, ValueError, IndexError):
        pass
    raise ValueError("reviewed_failure_body_or_task_changed")
