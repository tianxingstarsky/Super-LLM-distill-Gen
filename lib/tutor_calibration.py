"""Freeze ProcessBench, measure tutor decisions or propose a reviewed revision lesson."""
import argparse
import json
from pathlib import Path

from lib.bootstrap.guided_teacher_feedback import local_teacher_induction
from lib.bootstrap.tutor_dialogue import (
    inspect_tutor_revisions, learn_tutor_revision, sample_processbench,
    score_tutor_benchmark, score_tutor_revisions,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    sample = actions.add_parser("sample", help="Sample an equal number of valid and erroneous solutions per split")
    sample.add_argument("--source", required=True, type=Path)
    sample.add_argument("--seed", type=int, default=20261216)
    sample.add_argument("--per-group", type=int, default=1)
    sample.add_argument("--output", type=Path, required=True, help="New directory")
    for name in ("benchmark", "inspect", "score", "learn"):
        command = actions.add_parser(name)
        command.add_argument("--run", required=True, type=Path)
        command.add_argument("--output", type=Path, required=True, help="New JSON file")
        if name == "benchmark":
            command.add_argument("--labels", type=Path, required=True)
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
    if args.output.exists():
        parser.error("Choose an unused output path")
    if args.action == "sample":
        sample_processbench(args.source, args.output, seed=args.seed, per_group=args.per_group)
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.action == "benchmark":
        result = score_tutor_benchmark(args.run, args.labels)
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
