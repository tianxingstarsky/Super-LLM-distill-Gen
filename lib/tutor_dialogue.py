"""Run a local, resumable tutor → student → independent review conversation."""
import argparse
from pathlib import Path

from lib.bootstrap.tutor_dialogue import tutor_dialogue


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", dest="input_path", type=Path, required=True,
                     help="JSONL with case_id, question and optional teacher_work and student_answer")
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--prefix", type=Path, help="Completed teacher conversations in a messages object")
    cli.add_argument("--model", required=True)
    cli.add_argument("--local-url", default="http://127.0.0.1:8080")
    cli.add_argument("--runtime-root", type=Path)
    cli.add_argument("--review-mode", choices=("answer", "full"),
                     help="Check the student's final answer (default for new runs) or both solutions in full")
    selection = cli.add_mutually_exclusive_group()
    selection.add_argument("--answers", type=int, choices=(1, 2, 3),
                           help="Student answers per question before the first review. New runs default to 1. "
                                "Use answer mode for 2 or 3. Resumes keep the original count.")
    selection.add_argument("--teacher-drafts", type=int, choices=(1, 2, 3),
                           help="Review teacher solutions directly. Use 1 for source comparison and continued repair.")
    cli.add_argument("--notebook", action="store_true",
                     help="Enable isolated calculations for single-teacher review and repair. Requires requirements-tutor.txt.")
    cli.add_argument("--max-calls", type=int,
                     help="Per-case limit including tools and reviews. New runs default to 10. "
                          "Resumes use the original limit unless explicitly supplied.")
    statuses = tutor_dialogue(**vars(cli.parse_args()))
    return 0 if all(value == "review_passed" for value in statuses.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
