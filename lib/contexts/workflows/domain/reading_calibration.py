"""Compare decisions on identical manuscripts, separately from eventual export."""
from .dialogue import dialogue_digest
from .tutor_comparison_decisions import compare_decisions


def _decisions(rows):
    for row in rows:
        audit = row.get("guided_review") or {}
        if (audit.get("target") != "sft" or not audit.get("attempts")
                or (row.get("qa_contract") or {}).get("learning_goal") != "document_reading"):
            raise ValueError("reading_calibration_requires_reviewed_sft")
        first = audit["attempts"][0]
        observed = first["observation"]
        digest = dialogue_digest(first["payload"])
        # Invalid tool replies only carry the request receipt. A disputed
        # submission has a checkpoint but no accepted candidate stamp.
        stamp = observed.get("checkpoint", {}).get("candidate_sha256")
        if (stamp is not None or observed.get("status") == "observed") and stamp != digest:
            raise ValueError("reading_calibration_candidate_changed")
        users = [m["content"] for m in first["payload"]["messages"] if m["role"] == "user"]
        action = observed.get("action") if observed.get("status") == "observed" else None
        decision = {"release": "PASS", "repair": "REVISE_TEACHER"}.get(action)
        # Quarantine, abstention and a tool failure do not establish that the defect was found.
        exported = row["status"] == "eligible" and audit["stop"] == "accepted"
        yield digest, dialogue_digest(users), decision, exported


def compare_reading_reviews(control, trial, labels, *, reading_inputs=()):
    """Labels apply to the first reviewed payload, including all reasoning and answer text.

    Only exact matches against declared coaching inputs count as reused. Absence
    of a match cannot certify independent data or a correct repair.
    """
    known = set(reading_inputs)
    predictions, deliveries, revisited = [], [], set()
    for rows in (control, trial):
        decisions, exported = {}, set()
        for key, question, decision, released in _decisions(rows):
            if key in decisions:
                raise ValueError("duplicate_reading_calibration_case")
            if question in known:
                revisited.add(key)
            decisions[key] = decision
            if released:
                exported.add(key)
        predictions.append(decisions)
        deliveries.append(exported)
    comparison = compare_decisions(labels, *predictions)

    def metrics(decisions, exported):
        return {
            "false_releases": sorted(k for k, v in decisions.items() if v == "PASS" and labels[k] != v),
            "false_repairs": sorted(k for k, v in decisions.items() if v == "REVISE_TEACHER" and labels[k] != v),
            "undecided": sorted(k for k, v in decisions.items() if v is None),
            "exported": sorted(exported),
        }
    return {**comparison, "reused_inputs": sorted(revisited),
            "control": metrics(predictions[0], deliveries[0]), "trial": metrics(predictions[1], deliveries[1]),
            "recommendation": "keep_baseline" if revisited else comparison["recommendation"]}
