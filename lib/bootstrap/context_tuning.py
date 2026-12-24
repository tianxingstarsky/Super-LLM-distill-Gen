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
    return {**profile.examples(), "receipt": profile.receipt()}


def main():
    parser = argparse.ArgumentParser(description="Check a multi-turn context profile without running a model.")
    parser.add_argument("path", nargs="?", help="YAML file. Defaults to the selected profile.")
    args = parser.parse_args()
    try:
        profile = load_context_tuning(args.path)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps({**profile.receipt(), "tutors": sorted(profile.tutors)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
