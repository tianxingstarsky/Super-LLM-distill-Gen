"""Assess same-exercise teacher deliveries and request one Google MaTTS candidate."""
import argparse
import json
import os
from pathlib import Path

from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
from lib.bootstrap.guided_teacher_feedback import local_teacher_induction
from lib.bootstrap.tutor_dialogue import inspect_tutor_contrast, learn_tutor_contrast


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect", help="Replay saved receipts offline and create a new assessment form")
    inspect.add_argument("--run", type=Path, required=True, action="append",
                         help="Repeat for each separate single-teacher run")
    inspect.add_argument("--case", required=True, help="Same case_id in every run")
    inspect.add_argument("--output", type=Path, required=True)
    learn = actions.add_parser("learn", help="Send verified trajectories and your evidence for memory induction")
    learn.add_argument("--assessments", type=Path, required=True,
                       help="Completed inspect form with success and failure outcomes and specific evidence")
    learn.add_argument("--library", type=Path, help="Optional isolated experience library")
    learn.add_argument("--parent", help="Earlier memory edition from the same teacher profile")
    endpoint = learn.add_mutually_exclusive_group(required=True)
    endpoint.add_argument("--backend", help="Registered induction service. It receives the recorded trajectories.")
    endpoint.add_argument("--local-url", help="Local OpenAI-compatible endpoint including /v1")
    learn.add_argument("--model", required=True)
    learn.add_argument("--context-tokens", type=int, default=131072)
    learn.add_argument("--max-tokens", type=int, default=32768)
    args = cli.parse_args(argv)
    if args.action == "inspect":
        form = inspect_tutor_contrast(args.run, args.case)
        locations = [Path(os.path.relpath(path, args.output.parent)).as_posix() for path in args.run]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(dict(runs=locations, case_id=args.case, **form), stream, ensure_ascii=False, indent=2)
        return 0

    form = json.loads(args.assessments.read_text(encoding="utf-8-sig"))
    if (not isinstance(form, dict) or not isinstance(form.get("case_id"), str)
            or not isinstance(form.get("runs"), list)
            or any(not isinstance(path, str) or not path or Path(path).anchor for path in form["runs"])):
        cli.error("Use a tutor_matts inspect form with its original relative run paths")
    runs = [args.assessments.parent / path for path in form.pop("runs")]
    if args.local_url:
        bank = local_teacher_induction(args.library, Path(__file__).resolve().parents[1], args.model,
                                       local_url=args.local_url, context_tokens=args.context_tokens,
                                       max_tokens=args.max_tokens)
    else:
        bank = google_reasoning_bank_application(
            {"backend": args.backend, "model": args.model, "context_window_tokens": args.context_tokens,
             "max_output_tokens": args.max_tokens}, root=args.library)
    proposal = learn_tutor_contrast(runs, form.pop("case_id"), bank=bank, assessments=form, parent_id=args.parent)
    print(json.dumps({k: proposal[k] for k in ("status", "id", "parent_id", "quality", "upstream_memory_items")
                      if k in proposal}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
