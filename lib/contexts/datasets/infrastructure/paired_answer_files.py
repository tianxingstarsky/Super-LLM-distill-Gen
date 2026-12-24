"""Write both projections together inside the workflow's unpublished staging directory."""
from contextlib import ExitStack
from lib.domain.workflow_quality import canonical
from ..application.paired_answers import publish_paired_answers


def write_paired_answer_files(directory, target, records, recipe):
    files = {}
    with ExitStack() as stack:
        def append(mode, record):
            if mode not in files:
                path = directory / f"{target}.{mode}.jsonl"
                files[mode] = stack.enter_context(path.open("w", encoding="utf-8", newline="\n"))
            files[mode].write(canonical(record) + "\n")

        report = publish_paired_answers(target, records, recipe, append)
    if not files and recipe.get("visual_sft_version") == 1:
        # A resumed selection can lose every guided row from its partial export.
        for mode in ("with-reasoning", "answer-only"):
            (directory / f"{target}.{mode}.jsonl").unlink(missing_ok=True)
    return {**report, "files": {mode: f"{target}.{mode}.jsonl" for mode in files}}
