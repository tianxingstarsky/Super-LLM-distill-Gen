"""Check final single-teacher Python functions against private examples offline. No model calls."""
import argparse
import json
from pathlib import Path

from lib.bootstrap.tutor_code_check import check_tutor_code


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run", type=Path, required=True, help="Completed --teacher-drafts 1 batch")
    cli.add_argument("--checks", type=Path, required=True,
                     help="JSON keyed by case_id with question_sha256, function, parameters and tests [{args, expected}]")
    cli.add_argument("--output", type=Path, help="New UTF-8 report file. Defaults to standard output.")
    args = cli.parse_args()
    try:
        report = check_tutor_code(args.run, args.checks)
    except (ValueError, OSError) as error:
        cli.error(str(error))
    payload = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            print(payload, file=stream)
    else:
        print(payload)
    return 0 if all(row["status"] == "passed" for row in report["cases"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
