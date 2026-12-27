"""Private document context for a single knowledge answer."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256

from .authored_task_contract import compile_task_contract
from .dialogue import dialogue_digest
from .passage_ranking import MAX_PASSAGES
from .planned_sft_reanswer import authenticated_teacher_text
from .qa_learning_goal_routing import effective_learning_goal

_REFERENCE = re.compile(
    r"^(?:那|这|此|其|再|还有|如果改|为什么[？?]?$|怎么说|有何例外|有什么例外)"
    r"|它们?|他[们的]|她[们的]|前者|后者|上述|上面|刚才|上次|这[种一个样条点句段]|那[个条句段]"
    r"|^(?:and|then|what about|how about|why[?]?$|any exceptions)\b"
    r"|\b(?:it|its|they|them|their|this|these|that|those|former|latter)\b",
    re.I,
)


@dataclass(frozen=True)
class AnswerQuery:
    text: str
    history_turns: int = 0
    current_user_chars: int | None = None

    def receipt(self, focus, supplied, count):
        """Bind both source views without copying the user or teacher messages."""
        return {
            "version": 2,
            "query_sha256": dialogue_digest(self.text),
            "history_turns": self.history_turns,
            "passages": count,
            "focus_sha256": dialogue_digest(focus),
            "author_source_sha256": dialogue_digest(supplied),
        }


def answer_query(recipe, stage, sample, request, contract):
    """Only user text can identify a topic. Never search on a proposed answer."""
    version = recipe.get("answer_retrieval_version")
    assignment = sample.get("qa_contract") or {}
    if (
        version not in (1, 2)
        or stage not in {"sft", "multiturn"}
        or sample.get("kind") != "document"
        or sample.get("human_provided")
        or contract.get("source_scope") in {"learner_excerpt_only", "learner_dialogue_only"}
        or not (request.get("source") or {}).get("text")
        or assignment.get("visual_images")
        or (version == 1 and not assignment.get("source_line_ranges"))
        or (version == 2 and (sample.get("images") or assignment.get("human_design")))
        or effective_learning_goal(recipe, assignment) != "knowledge_application"
    ):
        return None
    users = [m.get("content") for m in request["prompt"] if m.get("role") == "user"]
    if not users or not isinstance(users[-1], str) or not users[-1].strip():
        return None
    if version == 1:
        return AnswerQuery(users[-1])
    from .generation import learner_prompt
    # The standard visible-material wrapper can be much longer than MiniLM's
    # window. Unwrap only an exact learner message, never a changed live turn.
    if (
        assignment.get("visible_context")
        and assignment.get("question")
        and users[0] == learner_prompt(assignment)
    ):
        users[0] = assignment["question"]
    parts = [users[-1].strip()]
    if stage == "multiturn":
        for previous in reversed(users[-3:-1]):
            if not _REFERENCE.search(parts[-1]) or not isinstance(previous, str):
                break
            # Keep quotation boundaries for corroboration against the focus.
            # The adapter drops ungrounded historical quotes before ranking.
            topic = previous.strip()[:160]
            if not topic or topic in parts:
                break
            parts.append(topic)
    return AnswerQuery("\n".join(parts), len(parts) - 1, len(parts[0]) if len(parts) > 1 else None)


def with_answer_passages(focus, hits, version):
    """The selected lines remain an exact, ordered prefix of a v2 answer."""
    if not hits:
        return focus
    blocks = [focus]
    if version == 1:
        # Frozen requests used paragraph-level deduplication.
        blocks = [block for block in focus.split("\n\n") if not any(block in hit["text"] for hit in hits)]
    return "\n\n".join([*blocks, *(hit["text"] for hit in hits)])


def _verified_answer_hits(recipe, stage, unit, receipt, prompt, reply, contract, evidence):
    native = receipt.get("native_generation") or {}
    hits = native.get("answer_retrieval")
    if (not isinstance(hits, list) or not 0 < len(hits) <= MAX_PASSAGES
            or native.get("content_sha256") != dialogue_digest([reply.get("reasoning_content"), reply["content"]])):
        return []
    try:
        focus = authenticated_teacher_text(receipt, evidence, recipe=recipe)
    except ValueError:
        return []
    query = answer_query(recipe, stage, unit, {"prompt": prompt, "source": {"text": focus}}, contract)
    if query is None:
        return []
    for hit in hits:
        if (not isinstance(hit, dict) or hit.get("source_id") != unit["source_id"]
                or not isinstance(text := hit.get("text"), str) or not text.strip()
                or hit.get("text_sha256") != sha256(text.encode()).hexdigest()
                or type(hit.get("start")) is not int or hit["start"] < 0
                or hit.get("end") != hit["start"] + len(text)):
            return []
    supplied = with_answer_passages(focus, hits, 2)
    if native.get("answer_lookup") != query.receipt(focus, supplied, len(hits)):
        return []
    # Dialogue audits may retain only a session digest. Where the actual request
    # survives, a mismatch must override even a self-consistent lookup receipt.
    if "author_session" in native:
        messages = (native.get("author_session") or {}).get("messages") or []
        block = "\n<knowledge>\n" + json.dumps({"text": supplied}, ensure_ascii=False) + "\n</knowledge>"
        if not messages or messages[0].get("role") != "system" or block not in messages[0].get("content", ""):
            return []
    return [hit["text"] for hit in hits if hit["text"].strip() not in focus]


def review_answer_passages(recipe, target, row, evidence):
    """Replay the author's receipt, never a fresh search. Keep each quotation scoped to its turns."""
    check = (recipe.get("guided_review") or {}).get("evidence_check") or {}
    assignment = row.get("qa_contract") or {}
    unit = row.get("source_context") or {}
    if (check.get("author_passages", {}).get("version") != 1 or recipe.get("answer_retrieval_version") != 2
            or target not in {"sft", "multiturn"} or not evidence or row.get("images")
            or (recipe.get("production_lead") or {}).get("goal")
            or evidence.get("source_kind") == "learner_visible_excerpt"
            or not row.get("source_id") or unit.get("source_id") != row["source_id"]
            or effective_learning_goal(recipe, assignment) != "knowledge_application"
            or assignment.get("learning_goal") == "document_reading"):
        return []
    messages = row["messages"]
    indices = [i for i, m in enumerate(messages) if m.get("role") == "assistant" and not m.get("tool_calls")]
    sources = row.get("turn_reviews") or ()
    if target == "multiturn" and len(sources) != len(indices):
        return []
    passages = {}
    for turn, index in enumerate(indices, 1):
        if target == "sft" and index != len(messages) - 1:
            continue
        prompt = messages[:index]
        contract = compile_task_contract({"prompt": prompt})
        # One request contains the entire conversation. A restricted turn
        # must not acquire another turn's private material through the review.
        if contract["source_scope"] == "learner_excerpt_only":
            return []
        if target == "multiturn":
            source = sources[turn - 1]
            if source.get("turn") != turn or source.get("end_message_index") != index:
                continue
        else:
            source = row
        if (source.get("provided_source_context") or {}).get("scope") in {"learner_excerpt_only", "learner_dialogue_only"}:
            return []
        for text in _verified_answer_hits(recipe, target, {**unit, "qa_contract": assignment}, source, prompt,
                                          messages[index], contract, evidence):
            entry = passages.setdefault(text.strip(), {"turns": [], "text": text})
            if turn not in entry["turns"]:
                entry["turns"].append(turn)
    return list(passages.values())
