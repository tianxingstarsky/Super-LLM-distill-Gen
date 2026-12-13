"""Continue a reviewed local geometry solution in the other medium, without resampling the first."""
import argparse
from pathlib import Path

from lib.bootstrap.tutor_dialogue import geometry_companion


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run", type=Path, required=True, help="Single-teacher solution batch")
    cli.add_argument("--case", action="append", default=[], dest="selected", help="Exercise ID, repeatable")
    cli.add_argument("--output", type=Path, required=True, help="New or matching continuation directory")
    cli.add_argument("--local-url", default="http://127.0.0.1:8080")
    cli.add_argument("--runtime-root", type=Path)
    cli.add_argument("--max-tokens", type=int, help="Per-request ceiling, default 250000 within slot capacity")
    cli.add_argument("--max-calls", type=int, help="Calls per exercise per stage, including review")
    statuses = geometry_companion(**vars(cli.parse_args()))
    print("Companion:", statuses)
    return 0 if all(value == "review_passed" for value in statuses.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
