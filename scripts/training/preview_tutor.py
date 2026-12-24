"""Check the actual Qwen3.5 training inputs from an unpacked tutor release, without training."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lib.bootstrap.tutor_export import qwen35_tutor_batches
from lib.contexts.datasets.contracts import ReasoningLengthBands


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True, help="Local Qwen3.5 processor directory")
    parser.add_argument("--by-reasoning-length", action="store_true",
                        help="Read final reasoning with question images and report its character band")
    args = parser.parse_args()
    count = 0
    metadata = {}
    batches = qwen35_tutor_batches(args.release, args.model,
                                   length_bands=ReasoningLengthBands() if args.by_reasoning_length else None,
                                   on_target=metadata.update)
    for count, batch in enumerate(batches, 1):
        print(json.dumps(dict(metadata, line=count, tokens=batch["input_ids"].numel(),
                              supervised=int((batch["labels"] != -100).sum()),
                              image_grid=batch["image_grid_thw"].tolist() if "pixel_values" in batch else [])))
    if not count:
        parser.error("The training split is empty")


if __name__ == "__main__":
    main()
