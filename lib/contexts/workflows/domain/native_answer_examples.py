"""Keep private demonstrations distinct from actual dialogue and review evidence."""
from copy import deepcopy

from lib.domain.workflow_node_prompts import active_node_prompt_ids, builtin_node_prompt
from lib.domain.workflow_quality import canonical
from lib.prompts import get, render
from lib.prompts.answer_delivery import (
    AUTHOR_DIALOGUE_V3, DELIVERY_VERSION, EARLIER_REPLY_BOUNDARY_V1, EARLIER_REPLY_V1,
)
from lib.prompts.workflow_native_examples import (
    DIALOGUE_FOLLOWUP_EXAMPLES_V1, NATIVE_ANSWER_EXAMPLES_V4, STRUCTURED_ANSWER_CLOSING_V4,
    SOURCE_APPLICATION_EXAMPLES_V1, SOURCE_PRACTICE_BOUNDARY_V1,
    reading_design_practice_v2,
)
from .dialogue import dialogue_digest
from .execution import BatchGenerationPlan
from .native_generation import native_generation_enabled
from .qa_learning_goal_routing import effective_learning_goal


def _catalog(stages, tuning):
    catalog = tuning["author"] if tuning else NATIVE_ANSWER_EXAMPLES_V4
    return deepcopy({key: value for key, value in catalog.items()
        if key not in {"sft", "multiturn"} or key in stages})


def use_source_practice(recipe, tuning=None):
    """Specialize the opt-in, per-run catalog without changing other jobs or personal templates."""
    catalog = recipe.get("native_answer_examples")
    if catalog and recipe.get("native_answer_examples_version") == 4:
        source = tuning["source_author"] if tuning else {
            **SOURCE_PRACTICE_BOUNDARY_V1, "pairs": SOURCE_APPLICATION_EXAMPLES_V1}
        catalog.update(opening=source["opening"], closing=source["closing"])
        if "sft" in recipe["native_answer_example_stages"]:
            catalog["sft"]["knowledge_application"] = [list(pair) for pair in source["pairs"]]


def use_corrected_dialogues(recipe, goal):
    """Add the selected public exchange to private author practice, never to a training prompt."""
    examples = goal["conversation"]["coaching"].get("author_examples")
    if not examples:
        return
    if recipe.get("native_answer_examples_version") != 4:
        raise ValueError("corrected_dialogue_requires_native_examples")
    catalog = recipe["native_answer_examples"]
    catalog["corrected_dialogues"] = {route: deepcopy(item["pairs"]) for route, item in examples.items()}
    # The citation writer has its own tool-based practice in place of the
    # ordinary demonstrations. Keep all tool exchanges and their closing boundary.
    reading = goal.get("reading_composition", {})
    if "document_reading" in examples:
        for author in (reading, reading.get("independent_writer", {})):
            practice = author.get("author_practice") or author.get("practice")
            if practice:
                practice["turns"].extend(_example_messages(examples["document_reading"]["pairs"], catalog["closing"]))


def freeze_native_answer_examples(recipe, default_template, *, tuning=None):
    """Snapshot the teaching text only for unchanged native draft templates."""
    stages = [stage for stage in ("sft", "multiturn")
        if native_generation_enabled(recipe, stage)
        and recipe["node_prompt_templates"][stage]["workflow.cot_native_joint"] == default_template]
    if not stages:
        return {}
    frozen = {"native_answer_examples_version": 4, "native_answer_example_stages": stages,
              "native_answer_examples": _catalog(stages, tuning)}
    if recipe.get("open_qa") and recipe.get("review_repair", {}).get("paired_answers"):
        frozen["open_answer_practice_version"] = DELIVERY_VERSION
        catalog = frozen["native_answer_examples"]
        # An open conversation has no reading excerpt. Replace the unrelated
        # knowledge examples instead of stacking two sets of histories.
        practice = tuning["open_author"] if tuning else {
            "pairs": AUTHOR_DIALOGUE_V3, "reconsider": EARLIER_REPLY_V1, "boundary": EARLIER_REPLY_BOUNDARY_V1}
        catalog["mixed"] = [list(pair) for pair in practice["pairs"]]
        for stage in stages:
            catalog[stage]["knowledge_application"] = deepcopy(catalog["mixed"])
        if "multiturn" in stages:
            frozen["earlier_open_reply"] = {"version": 1, "pairs": [list(pair) for pair in practice["reconsider"]],
                                            "boundary": practice["boundary"]}
    return frozen


def dialogue_revision_recipe(recipe, hint):
    """Use a separate practice conversation only when revisiting an earlier open turn."""
    earlier = recipe.get("earlier_open_reply")
    if not earlier or not hint.get("reconsider"):
        return recipe
    catalog = recipe["native_answer_examples"]
    dialogue = {**catalog["multiturn"], "knowledge_application": earlier["pairs"]}
    practice = {**catalog, "multiturn": dialogue, "mixed": earlier["pairs"],
                "opening": earlier["boundary"] + "\n" + catalog["opening"]}
    return {**recipe, "native_answer_examples": practice}


def freeze_structured_answer_examples(recipe, *, tuning=None):
    """Freeze the active JSON author templates independently of the native path."""
    director = recipe["qa_director"]
    plan = BatchGenerationPlan(frozenset(recipe["targets"]), director.get("enabled", False))
    authors = {}
    for stage, needed in (("sft", plan.needs_sft), ("multiturn", "multiturn" in plan.targets)):
        if not needed or native_generation_enabled(recipe, stage):
            continue
        for prompt_id in active_node_prompt_ids(stage, "", node_generation=recipe["node_generation"],
                                                qa_director=director):
            if (prompt_id in {"workflow.sft", "workflow.sft_styled", "workflow.sft_answer",
                              "workflow.sft_directed", "workflow.multiturn_assistant"}
                    and recipe["node_prompt_templates"][stage].get(prompt_id) == builtin_node_prompt(prompt_id)):
                authors[prompt_id] = stage
    frozen = {}
    if authors:
        catalog = _catalog(authors.values(), tuning)
        catalog["closing"] = tuning["structured_closing"] if tuning else STRUCTURED_ANSWER_CLOSING_V4
        frozen["structured_answer_examples"] = {"version": 4, "authors": authors, "catalog": catalog}
    templates = recipe["node_prompt_templates"]
    builtin_director = plan.director_enabled and templates["director"]["workflow.qa_director"] in (
        render(get("workflow.qa_director", "1.15.0")), render(get("workflow.qa_director", "1.16.0")))
    if builtin_director and director.get("learning_goal") == "document_reading":
        frozen["reading_design_practice"] = ({"version": 2, **tuning["reading_design"]}
                                             if tuning else reading_design_practice_v2())
    if "multiturn" in plan.targets:
        # Both ordinary and native answers can be followed by a JSON user action.
        prompts = []
        if templates["multiturn"]["workflow.multiturn_user"] == builtin_node_prompt("workflow.multiturn_user"):
            prompts.append("workflow.multiturn_user")
        if builtin_director:
            prompts.append("workflow.qa_director")
        if prompts:
            practice = tuning["followup"] if tuning else deepcopy(DIALOGUE_FOLLOWUP_EXAMPLES_V1)
            frozen["dialogue_followup_examples"] = {"version": 1, **practice, "prompts": prompts}
    return frozen


def dialogue_followup_examples(recipe, prompt_id, task):
    """Use only private user-action examples for a real, direct continuation."""
    frozen = recipe["dialogue_followup_examples"]
    if prompt_id not in frozen["prompts"] or task.get("feedback"):
        return None
    if type(frozen["version"]) is not int or frozen["version"] != 1:
        raise ValueError("invalid_dialogue_followup_examples_version")
    director = prompt_id == "workflow.qa_director"
    if director:
        # A blind questioner needs a source-free brief, not a direct user utterance.
        if (task.get("request_phase") != "next_turn"
                or task.get("question_separation") and task["qa_contract"]["qa_type"] == "closed_book"):
            return None
    elif not any(m["role"] == "assistant" for m in task.get("previous_messages", [])):
        return None
    pairs = []
    for messages, step in frozen["pairs"]:
        if director:
            case = {"request_phase": "next_turn", "dialogue_messages": messages,
                    "user_message_indices": [i for i, m in enumerate(messages) if m["role"] == "user"]}
            action = step
        else:
            case = {"previous_messages": messages}
            action = ({"message": step["user_message"]} if step["continue"]
                      else {"end": True, "reason": step["reason"]})
        pairs.append([canonical(case), action])
    return {**frozen, "pairs": pairs}


def structured_draft_examples(recipe, prompt_id, task, *, excerpt_only):
    frozen = recipe.get("structured_answer_examples")
    if not frozen or prompt_id not in frozen["authors"] or task.get("feedback"):
        return None
    if type(frozen["version"]) is not int or frozen["version"] != 4:
        raise ValueError("invalid_structured_answer_examples_version")
    contract = task.get("qa_contract") or {}
    if contract.get("human_design", {}).get("seed", {}).get("revision_context"):
        return None
    return _project_examples(frozen["version"], frozen["catalog"], frozen["authors"][prompt_id],
        effective_learning_goal(recipe, contract), excerpt_only)


def draft_examples(recipe, stage, context):
    version = recipe.get("native_answer_examples_version")
    if version is None:
        return None
    if type(version) is not int or version not in (1, 2, 3, 4):
        raise ValueError("invalid_native_answer_examples_version")
    if stage not in recipe["native_answer_example_stages"]:
        return None
    return _project_examples(version, recipe["native_answer_examples"], stage,
        context.get("learning_goal"), context.get("learner_excerpt_only"))


def _project_examples(version, catalog, stage, goal, excerpt_only):
    if excerpt_only or goal == "document_reading":
        profile = "document_reading"
    elif goal == "knowledge_application":
        profile = "knowledge_application"
    else:
        profile = "mixed"
    if version == 4:
        pairs = catalog["mixed"] if profile == "mixed" else catalog[stage][profile]
    elif profile == "mixed":
        # Reproduce the exact legacy selection for already frozen requests.
        pairs = ([catalog["document_reading"][0], *catalog["knowledge_application"][1:]]
                 if version == 1 else [*catalog["knowledge_application"][:2], catalog["document_reading"][-1]])
    else:
        pairs = catalog[profile]
    turns = _example_messages(pairs, catalog["closing"])
    if extra := catalog.get("corrected_dialogues", {}).get(profile):
        turns.extend(_example_messages(extra, catalog["closing"]))
    return {"version": version, "profile": profile, "opening": catalog["opening"], "turns": turns}


def extend_author_practice(task, example, closing):
    """Extend only the disposable, route-specific author conversation."""
    practice = task["native_answer_examples"]
    turns = [*practice["turns"], *_example_messages(example, closing)]
    return {**task, "native_answer_examples": {**practice, "turns": turns}}


def _example_messages(pairs, closing):
    turns = []
    for question, answer in pairs:
        turns.append({"role": "user", "content": question})
        # These examples were authored without a reasoning channel. The empty
        # field belongs only to them, never to a projected historical response.
        turns.append({"role": "assistant", "content": answer, "reasoning_content": ""})
    turns.append({"role": "system", "content": closing})
    return turns


def dialogue_turn_audit(native):
    """The full request survives in the call checkpoint, outside the turn judges' input."""
    if "answer_examples" not in native or "author_session" not in native:
        return native
    audit = dict(native)
    audit["author_session_sha256"] = dialogue_digest(audit.pop("author_session"))
    return audit
