"""Choose required dialogue design for new runs, without changing saved recipes."""
from copy import deepcopy

from lib.domain.workflow_qa_director import validate_qa_director, qa_director_applicable


def adaptive_dialogue_targets(targets, turns, production):
    """One user-facing target, two disjoint delivery files sharing a single quota.

    Generation always starts with SFT. Package the continuation first so its
    final disposition determines whether to mark the opening continued or hold it.
    """
    if "sft" not in targets or "multiturn" in targets or "multiturn" in (production or {}).get("goals", {}):
        raise ValueError("adaptive_sft_requires_one_sft_target")
    expanded = list(targets)
    if turns > 1:
        expanded.insert(expanded.index("sft"), "multiturn")
    return expanded


def share_sft_settings(settings):
    """Freeze one author's model, style and controls for follow-ups as well."""
    if not settings or "sft" not in settings:
        return settings
    return {**settings, "multiturn": deepcopy(settings["sft"])}


def requires_dialogue_director(targets, *, recorded_conversations=False, repair=False):
    """New questions need a designer; preserved conversations and repairs do not."""
    return bool(qa_director_applicable(targets) and not recorded_conversations and not repair)


def prepare_new_dialogue_director(value, targets, *, recorded_conversations=False, repair=False):
    """Freeze the required designer once, at creation, retaining configured rules."""
    config = validate_qa_director(value)
    if repair:
        # A reanswer inherits the parent's settings but keeps its sealed questions.
        config.pop("recitation", None)
    if config.get("recitation") and (recorded_conversations or "sft" not in targets):
        raise ValueError("recitation_requires_document_sft")
    if (config["enabled"] or not requires_dialogue_director(
            targets, recorded_conversations=recorded_conversations, repair=repair)):
        return config
    return validate_qa_director({
        "enabled": True,
        "planning_mode": "adaptive",
        "question_separation": True,
        "context_mode": "persistent",
        "tools_mode": "auto",
        "learning_goal": "mixed",
        "learning_goal_mix": {"version": 1, "document_reading_probability": .2},
        "user_languages": ["zh", "en"],
    })
