"""Build a new local context edition from a frozen single-teacher review batch.

With no explicit selections this creates a trial with all model-released solutions.
It never changes a default, retrains weights, or executes the archived code.
"""
import argparse
from pathlib import Path

from lib.bootstrap.tutor_dialogue import build_tutor_prefix


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run", required=True, type=Path, help="Frozen teacher batch directory")
    cli.add_argument("--output", required=True, type=Path, help="New JSON file for tutor_dialogue --prefix")
    cli.add_argument("--select", nargs="+", default=[], help="IDs of solutions checked for teaching")
    cli.add_argument("--reviews", nargs="+", default=[], help="Selected IDs whose entire review history is sound")
    cli.add_argument("--checks", type=Path, help="Original batch with notebook receipts")
    cli.add_argument("--verify", action="append", default=[], metavar="CALL_ID=SCOPE",
                     help="Include a checked notebook as a follow-up. Explain what it verifies and its limits.")
    cli.add_argument("--false-pass", action="append", default=[], metavar="CASE_ID=REASON",
                     help="Teach only the reviewer a confirmed error in a released draft. Keep the original verdict.")
    options = cli.parse_args()

    def annotations(values):
        records = {}
        for item in values:
            key, _, text = item.partition("=")
            if not key or not text.strip() or key in records:
                cli.error("Each annotation needs a distinct ID and a nonempty explanation")
            records[key] = text
        return records
    edition = build_tutor_prefix(options.run, options.output, selected=options.select, reviews=options.reviews,
                                 checks=options.checks, scopes=annotations(options.verify),
                                 false_passes=annotations(options.false_pass))
    print(edition["selection"], edition["sha256"])
    for source in edition["sources"]:
        print(source["case_id"], source.get("adjudication", "teacher"), "reviews", len(source["reviews"]), "checks", len(source["checks"]))


if __name__ == "__main__":
    main()
