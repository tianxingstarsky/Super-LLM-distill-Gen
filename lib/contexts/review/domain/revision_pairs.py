"""Project real, reviewed edits onto exactly the input seen at the changed turn."""
from copy import deepcopy

from lib.contexts.datasets.contracts import with_source_control_text, without_control_text_metadata
from lib.domain.workflow_quality import same_answer, text_issue
from .candidate_content import candidate_digest
from .guided_review import guided_release_valid, answer_positions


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
