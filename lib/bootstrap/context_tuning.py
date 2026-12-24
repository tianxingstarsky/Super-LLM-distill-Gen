"""Select one context profile for a new workflow, or check it offline."""
import argparse
import json

from lib.contexts.workflows.infrastructure.context_tuning import load_context_tuning


def workflow_practice(*, targets, examples, preference, objective, agent_edit, repair):
    """Keep unrelated jobs and repair replays independent of the current profile."""
    authoring = preference or bool(set(targets).intersection({"sft", "multiturn", "cot"}))
    if not (agent_edit or objective or (examples and authoring and not repair)):
        return {}
    profile = load_context_tuning()
    practice = profile.examples()
    if repair or not (examples or objective):
        practice.pop("reading_guidance", None)
    return {**practice, "receipt": profile.receipt()}


def reading_director_defaults(director, tuning):
    """Share the reading perspective across opening and continuation without replacing user rules."""
    from lib.domain.workflow_qa_director import DEFAULT_ANSWER_RULES, DEFAULT_QUESTION_RULES

    guidance = tuning.get("reading_guidance")
    if not guidance or director.get("learning_goal") != "document_reading":
        return director
    defaults = {"question_rules": DEFAULT_QUESTION_RULES, "answer_rules": DEFAULT_ANSWER_RULES}
    return {**director, **{k: guidance[k].strip() for k, default in defaults.items() if director.get(k) == default}}


def main():
    parser = argparse.ArgumentParser(description="Check a multi-turn context profile without running a model.")
    parser.add_argument("path", nargs="?", help="Bundled profile name or YAML path. Defaults to the selected profile.")
    args = parser.parse_args()
    try:
        profile = load_context_tuning(args.path)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps({**profile.receipt(), "tutors": sorted(profile.tutors)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
