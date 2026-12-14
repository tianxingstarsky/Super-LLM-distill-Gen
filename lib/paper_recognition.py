"""Read real academic crops locally or compare two independently assessed readings."""
import argparse
import json
from pathlib import Path

from lib.bootstrap.paper_recognition import learn_readings, transcribe_regions


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True)
    read = actions.add_parser("read", help="Draft transcriptions without importing reference answers")
    read.set_defaults(run=transcribe_regions)
    read.add_argument("--input", dest="manifest", required=True, type=Path)
    read.add_argument("--output", dest="destination", required=True, type=Path)
    read.add_argument("--id", dest="selected", action="append", help="Select a region ID. Repeat to select several.")
    read.add_argument("--direct", action="store_true", help="Control run without guidance or thinking")
    read.add_argument("--examples", type=Path, help="Reviewed training regions for cross-paper demonstrations")
    read.add_argument("--memory-id", help="Test a transcription proposal on a different paper")
    read.add_argument("--max-tokens", type=int)
    read.add_argument("--vision-only", action="store_true", help="Skip the independent PDF reading and comparison")
    read.add_argument("--max-image-pixels", dest="max_pixels", type=int, default=2_097_152,
                      help="Client pixel ceiling for the submitted PNG, before server-side vision preprocessing")
    read.add_argument("--strata-vision-tokens", type=int,
                      help="Mirror the local Qwen4 image token cap if the reader cannot be detected automatically")
    learn = actions.add_parser("learn", help="Induce a private MaTTS candidate from opposite outcomes")
    learn.set_defaults(run=learn_readings)
    learn.add_argument("--assessments", type=Path, required=True)
    learn.add_argument("--answers", action="store_true", help="Compare assessed SFT candidate files instead of images")
    for command in (read, learn):
        command.add_argument("--local-url", default="http://127.0.0.1:8080/v1")
        command.add_argument("--model", required=True)
        command.add_argument("--library", type=Path, required=command is learn)
    args = vars(parser.parse_args(argv))
    run = args.pop("run")
    try:
        print(json.dumps(run(**args), ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
