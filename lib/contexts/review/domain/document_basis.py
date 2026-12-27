"""Answer-free input and scope for one independent reading of a document dialogue."""
import re

from lib.domain.workflow_quality import text_issue

from .answer_delivery import review_document


def document_questions(row, messages, evidence, passages):
    """Project user turns, never an assistant prefill, agent notes or task metadata."""
    goal = (row.get("qa_contract") or {}).get("learning_goal")
    if (goal not in {"document_reading", "knowledge_application"} or not row.get("source_id")
            or row.get("images") or row.get("tools") or not evidence
            or any(m.get("tool_calls") or m["role"] == "tool" for m in messages)):
        return None
    questions = []
    for turn in review_document(messages):
        previous = [m["content"] for m in turn["context"] if m["role"] == "user"]
        question = "".join(turn["user"].values())
        questions.append({"turn": turn["turn"], "user": "\n".join([*previous, question])})
    if not questions:
        return None
    packet = {"assessment": "document_basis", "questions": questions}
    # The visible excerpt already occurs in a question. A private retrieval
    # from another turn must never widen the boundary of a reading exercise.
    if goal == "knowledge_application" and evidence.get("source_kind") != "learner_visible_excerpt":
        if text := evidence.get("teacher_evidence"):
            packet["source_evidence"] = text
        if passages:
            packet["passages"] = [{"turns": p["turns"], "text": p["text"]} for p in passages]
    return packet


def reading_schema(turns):
    fields = {"turn": {"type": "integer", "minimum": 1, "maximum": turns},
              "evidence": {"type": "string"}, "alternatives": {"type": "string"}}
    entry = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    return {"type": "object", "additionalProperties": False, "required": ["readings"],
            "properties": {"readings": {"type": "array", "items": entry, "minItems": turns, "maxItems": turns}}}


def valid_readings(notes, count):
    if not isinstance(notes, dict) or set(notes) != {"readings"}:
        return False
    rows = notes["readings"]
    return isinstance(rows, list) and len(rows) == count and all(
        isinstance(r, dict) and set(r) == {"turn", "evidence", "alternatives"}
        and type(r["turn"]) is int and r["turn"] == n and not text_issue(r["evidence"])
        and isinstance(r["alternatives"], str) and "\x00" not in r["alternatives"]
        for n, r in enumerate(rows, 1))


def valid_basis(basis, count):
    """The retained memo must still identify its source packet and cover the delivered turns."""
    return (isinstance(basis, dict) and type(basis.get("version")) is int and basis["version"] == 1
            and all(isinstance(basis.get(k), str) and re.fullmatch("[0-9a-f]{64}", basis[k])
                    for k in ("input_sha256", "checkpoint_sha256"))
            and valid_readings({"readings": basis.get("readings")}, count))
