"""Compare two frozen review-only batches, with or without an author challenge, against offline labels."""
import argparse
import json
from pathlib import Path

from lib.bootstrap.tutor_dialogue import compare_tutor_reviews


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--baseline", required=True, type=Path)
    cli.add_argument("--candidate", required=True, type=Path)
    cli.add_argument("--labels", required=True, type=Path, help="JSON object {case_id: PASS or REVISE_TEACHER}")
    report = compare_tutor_reviews(**vars(cli.parse_args()))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
