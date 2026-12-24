"""Run a local, resumable dialogue with model review of student answers or teacher drafts.

With --task-profile, reviews normally check the current delivery in one request. Numbered
drafts can opt into --review-session for follow-up evidence without editing the submission.
Resumed runs keep their original protocol and settings.
"""
import argparse
from pathlib import Path

from lib.bootstrap.tutor_dialogue import build_tutor_prefix, tutor_dialogue


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", dest="input_path", type=Path, required=True,
                     help="JSONL with case_id and question. For --review-session include steps (numbered in order "
                          "from zero by the reader). Other modes may use an image, teacher_work and student_answer.")
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--prefix", type=Path, help="Teacher messages or a paired edition from lib.tutor_lessons")
    cli.add_argument("--teacher-memory", nargs=2, metavar=("EDITION_ID", "ITEM"),
                     help="Try one teacher lesson (numbered from 1) in the same task profile, without global activation.")
    cli.add_argument("--library", type=Path, help="Isolated library used by lib.tutor_matts for --teacher-memory")
    cli.add_argument("--revise-from", type=Path, help="Parent single-teacher run. Supply case_id, original question, "
                     "feedback, and optionally a relative render_report in the new input file.")
    cli.add_argument("--repair-existing", action="store_true",
                     help="Review imported teacher_work first. Only revise rejected drafts, then review again. "
                          "Requires a revision profile and at least three calls per case.")
    cli.add_argument("--model", required=True)
    cli.add_argument("--local-url", default="http://127.0.0.1:8080")
    cli.add_argument("--runtime-root", type=Path)
    cli.add_argument("--max-tokens", type=int,
                     help="Local output ceiling per request. Default 250000 within server capacity. "
                          "Input and output share the slot. Resume uses the frozen value.")
    cli.add_argument("--task-profile", metavar="PATH_OR_@NAME",
                     help="JSON task profile or a name from the active context tuning configuration "
                          "such as @math, @adaptive or @geometry-proof. Resume keeps the frozen profile.")
    cli.add_argument("--production-lead", action=argparse.BooleanOptionalAction, default=None,
                     help="Manage live single-author text math production. Default for new question batches "
                          "using the conversation math profiles. Use explicitly to repair imported drafts.")
    cli.add_argument("--temperature", type=float, help="Sampling temperature from 0 to 2. Omit for server defaults.")
    cli.add_argument("--top-p", type=float, help="Nucleus sampling probability in (0, 1]. Omit for server defaults.")
    cli.add_argument("--evidence-review", action="store_true",
                     help="Text math only. Give the manager optional reference and worked_solution fields, "
                          "check disputed feedback on demand. Combine with --self-challenge for an initial critique.")
    cli.add_argument("--verify-prefix", action="store_true",
                     help="On numbered blind steps, independently check the prefix preceding a reported error once.")
    cli.add_argument("--focused-steps", action="store_true",
                     help="Use the dedicated numbered-solution reader without author editing examples.")
    cli.add_argument("--review-session", action="store_true",
                     help="Keep a numbered review open for optional calculations and fresh prefix readings. "
                          "Includes --evidence-review and --focused-steps. Up to five model calls by default.")
    cli.add_argument("--review-memory", type=Path,
                     help="Explicitly select a reviewed calibration proposal for new numbered solutions only.")
    cli.add_argument("--effort", choices=("high", "xhigh"),
                     help="Reasoning effort for thinking turns. Defaults to high. Resume uses the frozen setting.")
    cli.add_argument("--self-challenge", action="store_true",
                     help="Let the same local author challenge its first answer. A case manager weighs the evidence "
                          "and can request a focused check. Use a text math profile. An imported answer needs "
                          "two calls for inspection or --repair-existing and at least four for a repair.")
    cli.add_argument("--review-mode", choices=("answer", "full"),
                     help="Use answer (default) to check only the requested result, including any required proof. "
                          "Use full to review both the teacher and student drafts in full.")
    selection = cli.add_mutually_exclusive_group()
    selection.add_argument("--answers", type=int, choices=(1, 2, 3),
                           help="Student answers per question before the first review. New runs default to 1. "
                                "Use answer mode for 2 or 3. Resumes keep the original count.")
    selection.add_argument("--teacher-drafts", type=int, choices=(1, 2, 3),
                           help="Review teacher drafts in full, including verification and final delivery. "
                                "Use 1 to generate or import teacher_work. Use 2 or 3 to generate independent "
                                "drafts. Omit student_answer and do not combine with full mode.")
    cli.add_argument("--notebook", action="store_true",
                     help="Enable isolated calculations with --teacher-drafts 1. In new runs only the teacher "
                          "can use the notebook. Requires requirements-tutor.txt.")
    cli.add_argument("--agent-environment", choices=("auto", "text", "python"),
                     help="Single teacher, unchanged task. Auto offers an installed, permitted Python notebook. "
                          "Text disables execution. Python requires the notebook but never forces a call.")
    cli.add_argument("--max-calls", type=int,
                     help="Per-case request limit including tool continuations, revisions and reviews. "
                          "Defaults to 5 for --review-session, at most 2 for traditional blind review, 10 otherwise. "
                          "With --teacher-drafts 1 and teacher_work on every row, use 1 for review only. "
                          "A revision request then ends the case as budget_exhausted.")
    cli.add_argument("--next-prefix", type=Path,
                     help="After a single-teacher run, prepare a trial context for the next batch, without promoting it")
    options = cli.parse_args()
    library = vars(options).pop("library")
    if library:
        if not options.teacher_memory:
            cli.error("--library requires --teacher-memory")
        from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
        options.memory_bank = google_reasoning_bank_application(root=library)
    trial = vars(options).pop("next_prefix")
    if trial and options.teacher_drafts != 1:
        cli.error("--next-prefix requires --teacher-drafts 1")
    statuses = tutor_dialogue(**vars(options))
    if trial and "review_passed" in statuses.values():
        edition = build_tutor_prefix(options.output, trial)
        print("Trial prefix", edition["sha256"], "new solutions", len(edition["sources"]))
    return 0 if all(value == "review_passed" for value in statuses.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
