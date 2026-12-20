"""Compare decisions on identical manuscripts and optional independent final labels."""
from collections.abc import Mapping

from lib.contexts.datasets.contracts import without_control_text_metadata

from .dialogue import dialogue_digest
from .targets import training_record
from .tutor_comparison_decisions import compare_decisions


def _final_digest(row):
    """Bind the last inspected manuscript to the accepted SFT row, including reasoning."""
    attempts = row["guided_review"]["attempts"]
    last = attempts[-1]
    observed = last["observation"]
    delivery = last.get("delivery") or {}
    released = (observed.get("action") == "release" or
                observed.get("action") == "check" and delivery.get("status") == "observed"
                and delivery.get("passed") is True)
    payload = last["payload"]
    digest = dialogue_digest(payload)
    original = attempts[0]["payload"]
    if (not released or observed.get("status") != "observed"
            or observed.get("checkpoint", {}).get("candidate_sha256") != digest
            or not row.get("messages") or without_control_text_metadata(training_record("sft", row)) != payload
            or original["messages"][:-1] != payload["messages"][:-1] or original.get("tools") != payload.get("tools")
            or payload["messages"][-1]["role"] != "assistant"):
        raise ValueError("reading_calibration_final_mismatch")
    return digest


def _compare_finals(labels, final_labels, deliveries):
    accepted = {digest for group in deliveries for digest in group.values()}
    if (not isinstance(final_labels, Mapping) or set(final_labels) - accepted
            or any(label not in ("PASS", "REVISE_TEACHER") or labels.get(digest, label) != label
                   for digest, label in final_labels.items())):
        raise ValueError("invalid_reading_calibration_final_labels")
    verified = {**labels, **final_labels}
    control, trial = ({key: {"payload_sha256": digest, "label": verified.get(digest)}
                       for key, digest in group.items()} for group in deliveries)
    improvements, regressions, undecided = [], [], []
    for key in labels:
        before = control.get(key, {}).get("label")
        after = trial.get(key, {}).get("label")
        if before is None or after is None:
            undecided.append(key)
        elif before != after:
            (improvements if after == "PASS" else regressions).append(key)
    return {"control": control, "trial": trial, "improvements": improvements,
            "regressions": regressions, "undecided": undecided}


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
        yield digest, dialogue_digest(users), decision, row if exported else None


def compare_reading_reviews(control, trial, labels, *, reading_inputs=(), final_labels=None):
    """Labels apply to the first reviewed payload, including all reasoning and answer text.

    Only exact matches against declared coaching inputs count as reused. Absence
    of a match cannot certify independent data or a correct repair. Pass final_labels
    keyed by accepted final payload digest to compare delivered work. An empty
    mapping reuses only labels of identical manuscripts. The caller verifies
    production receipts before passing the rows. This does not inspect package files.
    """
    known = set(reading_inputs)
    predictions, deliveries, revisited = [], [], set()
    for rows in (control, trial):
        decisions, exported = {}, {}
        for key, question, decision, released in _decisions(rows):
            if key in decisions:
                raise ValueError("duplicate_reading_calibration_case")
            if question in known:
                revisited.add(key)
            decisions[key] = decision
            if released is not None:
                exported[key] = _final_digest(released) if final_labels is not None else None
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
    report = {**comparison, "reused_inputs": sorted(revisited),
              "control": metrics(predictions[0], deliveries[0]), "trial": metrics(predictions[1], deliveries[1]),
              "recommendation": "keep_baseline" if revisited else comparison["recommendation"]}
    if final_labels is not None:
        final = report["final"] = _compare_finals(labels, final_labels, deliveries)
        if final["undecided"] or final["regressions"] or not final["improvements"]:
            report["recommendation"] = "keep_baseline"
    return report
