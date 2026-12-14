"""Build, check or train on verified academic image-to-LaTeX examples."""
import argparse
import json
import os
from pathlib import Path

from lib.bootstrap.visual_latex import build_visual_latex, visual_latex_sft


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    build = actions.add_parser("build", help="Package inspected PDF regions")
    build.add_argument("--input", type=Path, required=True, help="UTF-8 regions.jsonl")
    build.add_argument("--output", type=Path, required=True, help="New release directory")
    build.add_argument("--assessments", type=Path, help="Approved dual readings in source order, instead of manual labels")
    check = actions.add_parser("check", help="Check the release and optionally encode every example on CPU")
    train = actions.add_parser("train", help="Run one pass of multimodal LoRA on CPU or a single GPU")
    for command in (check, train):
        command.add_argument("--release", type=Path, required=True)
        command.add_argument("--model", type=Path, required=command is train, help="Local Qwen3.5 directory")
        command.add_argument("--max-length", type=int, help="Reject longer sequences without truncating")
    train.add_argument("--output", type=Path, required=True, help="New or matching checkpoint directory")
    train.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    train.add_argument("--threads", type=int, default=4, help="CPU training thread count")
    train.add_argument("--bf16", action="store_true", help="Load CPU weights in bfloat16 to reduce memory")
    train.add_argument("--learning-rate", type=float, default=5e-5)
    train.add_argument("--gradient-accumulation", type=int, default=4)
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    try:
        if action == "build":
            report = build_visual_latex(args["input"], args["output"], assessments=args["assessments"])
        else:
            if args.get("device") == "cpu":
                os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
                os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = str(args["threads"])
            report = visual_latex_sft().execute(**args)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report.get("status") == "preflight_blocked":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
