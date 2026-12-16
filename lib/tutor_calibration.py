"""Freeze ProcessBench, measure tutor decisions or propose a reviewed revision lesson."""
import argparse
import json
from pathlib import Path

from lib.bootstrap.guided_teacher_feedback import local_teacher_induction
from lib.bootstrap.tutor_dialogue import (
    coach_tutor_reviews, inspect_review_feedback, inspect_tutor_revisions, learn_tutor_revision, sample_processbench,
    score_review_feedback, score_tutor_benchmark, score_tutor_revisions,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    sample = actions.add_parser("sample", help="Sample an equal number of valid and erroneous solutions per split")
    sample.add_argument("--source", required=True, type=Path)
    sample.add_argument("--seed", type=int, default=20261216)
    sample.add_argument("--per-group", type=int, default=1)
    sample.add_argument("--exclude", type=Path, action="append", default=[], help="Previous blind JSONL, repeatable")
    sample.add_argument("--output", type=Path, required=True, help="New directory")
    coach = actions.add_parser("coach", help="Revisit verified disagreements and propose a reviewer note")
    coach.add_argument("--run", required=True, type=Path, action="append", help="One blind run, repeat as needed")
    inputs = coach.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--rounds", type=Path, help="JSON array of groups of findings")
    inputs.add_argument("--assessments", type=Path, help="Paired feedback form with verified review errors")
    coach.add_argument("--control", type=Path, help="Matching unassisted batch for --assessments")
    coach.add_argument("--parent", type=Path, help="Previously selected reviewer note")
    refine = actions.add_parser("refine", help="Reconsider a compressed note without replaying old questions")
    refine.add_argument("--parent", required=True, type=Path)
    refine.add_argument("--feedback", required=True, type=Path, help="Mentor observations in plain text")
    for action in (coach, refine):
        action.add_argument("--output", required=True, type=Path, help="New coaching directory or matching checkpoint")
        action.add_argument("--model", required=True)
        action.add_argument("--local-url", required=True)
        action.add_argument("--max-tokens", type=int)
    for name in ("benchmark", "inspect", "score", "learn", "feedback"):
        command = actions.add_parser(name)
        command.add_argument("--run", required=True, type=Path)
        command.add_argument("--output", type=Path, required=True, help="New JSON file")
        if name == "benchmark":
            command.add_argument("--labels", type=Path, required=True)
            command.add_argument("--control", type=Path, help="Also compare a matching focused run without the note")
        if name == "feedback":
            command.add_argument("--control", type=Path, required=True)
            command.add_argument("--assessments", type=Path, help="Score an annotated form. Omit for a blank form.")
        if name in ("score", "learn"):
            command.add_argument("--assessments", type=Path, required=True)
        if name == "learn":
            command.add_argument("--case", required=True)
            command.add_argument("--library", required=True, type=Path)
            command.add_argument("--model", required=True)
            command.add_argument("--local-url", required=True, help="Local OpenAI-compatible URL including /v1")
            command.add_argument("--context-tokens", type=int, default=262144)
            command.add_argument("--max-tokens", type=int, default=250000)
            command.add_argument("--parent")
    args = parser.parse_args(argv)
    if args.action in ("coach", "refine"):
        learning = args.action == "coach"
        if learning and bool(args.control) != bool(args.assessments):
            parser.error("Supply --control and --assessments together")
        def read(path):
            return json.loads(path.read_text(encoding="utf-8-sig"))
        path = coach_tutor_reviews(runs=args.run if learning else [],
                                   rounds=read(args.rounds) if learning and args.rounds else [],
                                   control=args.control if learning else None,
                                   assessments=read(args.assessments) if learning and args.assessments else None,
                                   feedback=None if learning else args.feedback.read_text(encoding="utf-8-sig"),
                                   output=args.output, model=args.model, local_url=args.local_url,
                                   max_tokens=args.max_tokens, parent=args.parent)
        print(path)
        return 0
    if args.output.exists():
        parser.error("Choose an unused output path")
    if args.action == "sample":
        sample_processbench(args.source, args.output, seed=args.seed, per_group=args.per_group, exclude=args.exclude)
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.action == "benchmark":
        result = score_tutor_benchmark(args.run, args.labels, control=args.control)
    elif args.action == "feedback":
        if args.assessments is None:
            result = inspect_review_feedback(args.run, args.control)
        else:
            result = score_review_feedback(args.run, args.control,
                                           json.loads(args.assessments.read_text(encoding="utf-8-sig")))
    elif args.action == "inspect":
        result = inspect_tutor_revisions(args.run)
    else:
        form = json.loads(args.assessments.read_text(encoding="utf-8-sig"))
        if args.action == "score":
            result = score_tutor_revisions(args.run, form)
        else:
            bank = local_teacher_induction(args.library, Path(__file__).resolve().parents[1], args.model,
                                           local_url=args.local_url, context_tokens=args.context_tokens,
                                           max_tokens=args.max_tokens, chat_effort="high")
            edition = learn_tutor_revision(args.run, args.case, form=form, bank=bank, parent_id=args.parent)
            result = {k: edition[k] for k in ("id", "sha256", "parent_id", "status", "quality",
                                             "upstream_memory_items") if k in edition}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
