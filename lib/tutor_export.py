"""Inspect frozen single-teacher runs or export independently approved examples. No inference."""
import argparse
import json
from pathlib import Path

from lib.bootstrap.tutor_export import export_tutor, prepare_inspection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--geometry-companion", type=Path,
                        help="Output of lib.tutor_geometry, paired with one original --run")
    parser.add_argument("--code-report", type=Path, action="append", default=[])
    parser.add_argument("--render-report", type=Path, action="append", default=[])
    parser.add_argument("--inspect", type=Path, help="Write a new JSONL inspection sheet, initially all on hold")
    parser.add_argument("--decisions", type=Path, help="Completed inspection sheet with split and evidence")
    parser.add_argument("--output", type=Path, help="New release folder")
    args = parser.parse_args()
    if args.inspect and not (args.decisions or args.output):
        prepare_inspection(args.run, args.code_report, args.render_report, args.inspect,
                           geometry_companion=args.geometry_companion)
    elif args.decisions and args.output and not args.inspect:
        print(json.dumps(export_tutor(args.run, args.code_report, args.decisions, args.output, args.render_report,
                                      geometry_companion=args.geometry_companion)))
    else:
        parser.error("Use either --inspect or both --decisions and --output")


if __name__ == "__main__":
    main()
