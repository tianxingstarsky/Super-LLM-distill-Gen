"""Keep private demonstrations distinct from actual dialogue and review evidence."""
from copy import deepcopy

from lib.prompts.workflow_native_examples import NATIVE_ANSWER_EXAMPLES_V3
from .dialogue import dialogue_digest
from .native_generation import native_generation_enabled


def freeze_native_answer_examples(recipe, default_template):
    """Snapshot the teaching text only for unchanged native draft templates."""
    stages = [stage for stage in ("sft", "multiturn")
        if native_generation_enabled(recipe, stage)
        and recipe["node_prompt_templates"][stage]["workflow.cot_native_joint"] == default_template]
    if not stages:
        return {}
    return {"native_answer_examples_version": 3, "native_answer_example_stages": stages,
            "native_answer_examples": deepcopy(NATIVE_ANSWER_EXAMPLES_V3)}


def draft_examples(recipe, stage, context):
    version = recipe.get("native_answer_examples_version")
    if version is None:
        return None
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("invalid_native_answer_examples_version")
    if stage not in recipe["native_answer_example_stages"]:
        return None
    catalog = recipe["native_answer_examples"]
    goal = context.get("learning_goal")
    if context.get("learner_excerpt_only") or goal == "document_reading":
        profile = "document_reading"
        pairs = catalog[profile]
    elif goal == "knowledge_application":
        profile = "knowledge_application"
        pairs = catalog[profile]
    else:
        # Unrouted mixed and unspecified tasks do not imply either source policy.
        profile = "mixed"
        pairs = ([catalog["document_reading"][0], *catalog["knowledge_application"][1:]]
                 if version == 1 else [*catalog["knowledge_application"][:2], catalog["document_reading"][-1]])
    turns = []
    for question, answer in pairs:
        turns.append({"role": "user", "content": question})
        # These examples were authored without a reasoning channel. The empty
        # field belongs only to them, never to a projected historical response.
        turns.append({"role": "assistant", "content": answer, "reasoning_content": ""})
    turns.append({"role": "system", "content": catalog["closing"]})
    return {"version": version, "profile": profile, "opening": catalog["opening"], "turns": turns}


def dialogue_turn_audit(native):
    """The full request survives in the call checkpoint, outside the turn judges' input."""
    if "answer_examples" not in native or "author_session" not in native:
        return native
    audit = dict(native)
    audit["author_session_sha256"] = dialogue_digest(audit.pop("author_session"))
    return audit
