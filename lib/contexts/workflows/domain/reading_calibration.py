"""Compare decisions on identical manuscripts and optional independent final labels."""
from collections.abc import Mapping
import json

from lib.contexts.datasets.contracts import without_control_text_metadata
from lib.prompts.workflow_goal_review import reading_practice_dialogue_v2

from .dialogue import dialogue_digest
from .goal_conversation import freeze_conversation
from .knowledge_reasoning_editor import read_edit_tool
from .targets import training_record
from .tutor_comparison_decisions import compare_decisions


def read_practice(response, schema, findings):
    """Teach a grounded edit, never the retrospective or the previously disputed verdict."""
    details = response.get("response_details") or {}
    if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise ValueError("incomplete_reading_practice")
    practice = read_edit_tool(response.get("assistant"), schema["name"], schema["parameters"])
    if not practice["finding"].strip():
        raise ValueError("missing_reading_finding")
    if practice["action"] == "abstain":
        return practice, None
    draft, defect = practice["draft"], practice["defect"]
    if (not all(value.strip() for value in practice.values()) or practice["anchor"] not in practice["situation"]
            or defect not in draft or draft.find(defect) != draft.rfind(defect)
            or not draft.replace(defect, "").strip() or practice["replacement"].strip() == defect.strip()):
        raise ValueError("unbound_reading_practice")
    exchange = reading_practice_dialogue_v2(practice)
    if any(note in message for note in (findings or {}).values() for message in exchange):
        raise ValueError("reading_practice_copied_feedback")
    return practice, exchange


def author_edit_example(trial, parent):
    """Bind one transferable edit to the original lead, without installing the reviewer dialogue."""
    if (not isinstance(trial, dict) or trial.get("method") != "reading_practice_v2"
            or trial.get("status") != "trial" or trial.get("source_route") != "document_reading"
            or trial.get("parent") != parent["digest"]):
        raise ValueError("invalid_reading_author_trial")
    coaching = trial.get("goal_coaching")
    edit = trial.get("practice")
    fields = ("situation", "draft", "anchor", "defect", "replacement")
    if (not coaching or freeze_conversation(coaching)["digest"] != trial.get("candidate")
            or coaching.get("source_route") != "document_reading" or not coaching.get("reading_inputs")
            or not coaching["turns"] or coaching["turns"][:-1] != parent["coaching"]["turns"]
            or not isinstance(edit, dict) or edit.get("action") != "propose"
            or not all(isinstance(edit.get(k), str) and edit[k].strip() for k in fields)):
        raise ValueError("reading_practice_changed")
    question, reply = reading_practice_dialogue_v2(edit)
    if coaching["turns"][-1] != {"source": trial.get("source"), "feedback": question, "reflection": reply}:
        raise ValueError("reading_practice_changed")
    return {"candidate": trial["candidate"], "source": trial["source"],
            "reading_inputs": list(coaching["reading_inputs"]),
            "example": {key: edit[key] for key in ("anchor", "defect", "replacement")}}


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


def _decisions(rows, *, seed=None):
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
        if seed is not None:
            # A practice trial starts each manuscript in a fresh conversation.
            # An imported verdict from another lesson cannot count as a trial.
            request = observed.get("response_details", {}).get("leader_request", {})
            packet = json.loads(request.get("content", "{}"))
            context = packet.get("production_context", {}).get("goal", {}).get("conversation", {})
            if context.get("digest") != dialogue_digest([seed]) or context.get("seen") != 0:
                raise ValueError("reading_calibration_conversation_mismatch")
        users = [m["content"] for m in first["payload"]["messages"] if m["role"] == "user"]
        action = observed.get("action") if observed.get("status") == "observed" else None
        decision = {"release": "PASS", "repair": "REVISE_TEACHER", "restore": "REVISE_TEACHER"}.get(action)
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
    return summarize_reading_reviews(labels, predictions, deliveries, revisited, final_labels)


def summarize_reading_reviews(labels, predictions, deliveries, revisited, final_labels):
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


def practice_control(rows, labels, parent, reading_inputs):
    """Preflight a control cohort without holding manuscripts or starting trial calls."""
    baseline, delivered, known = {}, {}, set(reading_inputs)
    for key, question, decision, released in _decisions(rows, seed=parent):
        if key in baseline or question in known:
            raise ValueError("reading_practice_reused_case")
        baseline[key] = decision
        if released is not None:
            delivered[key] = _final_digest(released)
    if (set(labels) != baseline.keys() or set(labels.values()) != {"PASS", "REVISE_TEACHER"}
            or None in baseline.values()):
        raise ValueError("reading_practice_requires_balanced_control")
    return baseline, delivered


def practice_verdict(row, key, seed):
    (observed, _, decision, released), = _decisions((row,), seed=seed)
    if observed != key:
        raise ValueError("reading_practice_draft_mismatch")
    return decision, _final_digest(released) if released is not None else None
