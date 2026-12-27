"""Private document context for a single knowledge answer."""

import re
from dataclasses import dataclass

from .dialogue import dialogue_digest
from .generation import learner_prompt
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
