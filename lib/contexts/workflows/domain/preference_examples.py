"""Pin private examples for the selected synthetic preference design."""
from copy import deepcopy

from lib.domain.workflow_quality import canonical
from lib.prompts.workflow_preference_examples import PREFERENCE_EXAMPLES_V1


def freeze_preference_examples(recipe, default_template, *, tuning=None):
    if (recipe.get("preference_design_version") != 3
            or recipe["preference_design"].get("reviewed_only")
            or recipe["node_prompt_templates"]["preference"]["workflow.alternative"] != default_template):
        return {}
    mode = recipe["preference_design"]["mode"]
    catalog = tuning["preference_author"] if tuning else PREFERENCE_EXAMPLES_V1
    pairs = [[{"prompt": case["prompt"], "reference_response": case["reference_response"],
               "contrastive_design": {"mode": mode}}, case[mode]] for case in catalog["cases"]]
    return {"preference_examples": {"version": 1, "mode": mode, "opening": catalog["opening"],
                                    "pairs": deepcopy(pairs), "closing": catalog["closing"]}}


def preference_examples(recipe, request):
    """Only the author sees practice, and never a demonstration of the actual question."""
    frozen = recipe.get("preference_examples")
    if frozen is None:
        return None
    if type(frozen["version"]) is not int or frozen["version"] != 1:
        raise ValueError("invalid_preference_examples_version")
    if frozen["mode"] != request["contrastive_design"]["mode"]:
        raise ValueError("preference_examples_mode_mismatch")
    questions = [turn.get("content") for turn in request["prompt"] if turn.get("role") == "user"]
    pairs = [[canonical(task), answer] for task, answer in frozen["pairs"]
             if task["prompt"][-1]["content"] not in questions]
    return {**frozen, "pairs": pairs} if pairs else None
