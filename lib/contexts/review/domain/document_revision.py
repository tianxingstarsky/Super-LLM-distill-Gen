"""A corrected text answer can be exported without attributing its predecessor's review to it."""

from lib.contexts.datasets.contracts import without_control_text_metadata

from .candidate_content import candidate_digest as digest
from .guided_review import (
    answer_positions, guided_release_valid, parse_guided_submission, single_document_review, unchanged_task,
)


UNREVIEWED = "revised_unreviewed"


def revision_receipt(payload, audit, config):
    return {"mode": "auto", "node": "review", "assessment": "guided_review", "attempts": 1,
            "status": "released_advisory", "review_status": UNREVIEWED,
            "candidate_sha256": digest(payload), "guided_sha256": digest(audit), "config_sha256": digest(config)}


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
        if (decision["verdict"]["keep"] or not decision["task_notes"] or not attempt.get("revision")
                or any(observed[k] != v for k, v in decision.items())):
            return False
        turn = decision["focus"]["turn"]
        positions = answer_positions(original["messages"])
        hint = attempt["hint"]
        return (1 <= turn <= len(positions) and hint["turn"] == turn and hint["index"] == positions[turn - 1]
                and (audit["target"] != "sft" or turn == len(positions))
                and unchanged_task(before, row, hint["index"]))
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return False
