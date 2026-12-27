"""Extend a director's planning context without taking ownership of SFT."""

from collections.abc import Callable
from dataclasses import dataclass
from itertools import islice


def knowledge_sft_options(*, node_generation=None, qa_director=None, review_repair=None) -> dict:
    """Project the document preset onto a copy, leaving the ordinary draft intact."""
    generation = dict(node_generation or {})
    generation["sft"] = {**generation.get("sft", {}), "enabled": True, "answer_mode": "native_joint"}
    director = dict(qa_director or {})
    director.pop("learning_goal_mix", None)
    director.pop("human_augmentation", None)
    director.update(
        enabled=True,
        learning_goal="knowledge_application",
        type_weights={"grounded": 0, "closed_book": 100, "partial": 0, "multi_source": 0, "distractor": 0},
    )
    director.setdefault("user_languages", ["zh"])
    review = dict(review_repair or {})
    if review.get("mode") != "auto" or "guided_rounds" not in review:
        review = {"mode": "auto", "guided_rounds": 1, "score_threshold": review.get("score_threshold", 0.8)}
    return {
        "adaptive_sft": True,
        "qa_director": director,
        "node_generation": generation,
        "review_repair": review,
        "native_answer_examples": True,
        "dialogue_style_contexts": True,
    }


@dataclass(frozen=True)
class QuestionScenario:
    """The director sees the circumstances. The author sees only the resulting question."""

    guidance: str
    circumstances: Callable[[str, int], dict]
    context_only: frozenset[str] = frozenset()

    def enrich(self, plan: dict, first_index: int) -> None:
        plan["requirement"] = "\n".join(filter(None, [plan.get("requirement"), self.guidance]))
        for index, candidate in enumerate(plan["candidates"], start=first_index):
            candidate["scenario"] = self.circumstances(candidate["teacher_evidence"], index)


@dataclass(frozen=True)
class DocumentBranch:
    """A versioned single-source extension. No write, chat or delivery callbacks."""

    label: str
    description: str
    version: int
    prepare: Callable[[str, int], QuestionScenario]

    def selection(self, key: str, options: dict) -> dict:
        seed = options.get("seed", 0)
        if type(seed) is not int or seed < 0 or set(options) - {"id", "version", "seed"}:
            raise ValueError("invalid_document_branch")
        if "version" in options and options["version"] != self.version:
            raise ValueError("document_branch_version_unavailable")
        return {"id": key, "version": self.version, "seed": seed}


def validate_document_route(targets, director, generation, review, repair):
    if (
        repair
        or "sft" not in targets
        or not director.get("enabled")
        or director.get("learning_goal") != "knowledge_application"
        or (director.get("human_augmentation") or {}).get("enabled")
        or (generation.get("sft") or {}).get("answer_mode") != "native_joint"
        or (review or {}).get("mode") != "auto"
    ):
        raise ValueError("document_branch_requires_reviewed_knowledge_sft")


def source_processing_limit(recipe, ready_count):
    """A branch's topic quota cannot silently shrink its answer corpus."""
    return ready_count if recipe.get("document_branch") else recipe["max_units"]


def uses_document_focus(recipe):
    """New ordinary knowledge tasks plan locally and answer from the full document."""
    director = recipe.get("qa_director") or {}
    mix = director.get("learning_goal_mix") or {}
    return (
        recipe.get("answer_focus_complement") == 1
        and not recipe.get("document_branch")
        and director.get("enabled") is True
        and not (director.get("human_augmentation") or {}).get("enabled")
        and (director.get("learning_goal") == "knowledge_application"
             or mix.get("document_reading_probability", 1) < 1)
    )


def answer_index_tail(recipe, records, selected_count, ready_count):
    """Expose deferred input only to the answer index, never to generation or CPT."""
    if selected_count >= ready_count or not uses_document_focus(recipe):
        return {}
    ready = (row for row in records if row.get("status") == "ready")
    return {"retrieval_tail": islice(ready, selected_count, None)}
