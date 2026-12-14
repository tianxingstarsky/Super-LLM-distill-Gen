"""Verify a full release before opening any weights or writing optimizer state."""
from ..domain.full_sft import validate_full_sft_optimizer


class RunVisualLatexSft:
    def __init__(self, verify, prepare, train):
        self.verify = verify
        self.prepare = prepare
        self.train = train

    def execute(self, release, *, model=None, output=None, max_length=None,
                learning_rate=5e-5, gradient_accumulation=4, device="cuda", threads=4, bf16=False):
        if model is None and (output is not None or max_length is not None):
            raise ValueError("A local Qwen3.5 model directory is required")
        if max_length is not None and (type(max_length) is not int or max_length < 1):
            raise ValueError("Max length must be positive")
        if device not in {"cpu", "cuda"} or type(threads) is not int or threads < 1 or (bf16 and device != "cpu"):
            raise ValueError("Expected cuda or cpu, positive threads and --bf16 only for CPU")
        validate_full_sft_optimizer(learning_rate, gradient_accumulation)
        summary = self.verify(release)
        if model is None:
            return summary
        with self.prepare(release, model, summary, max_length, output=output) as (report, training):
            if output is None or report["status"] != "preflight_passed":
                return report
            config = {"epochs": 1, "batch_size": 1, "gradient_accumulation_steps": gradient_accumulation,
                      "learning_rate": learning_rate, "qlora": False, "lora_rank": 8, "lora_alpha": 16,
                      "device": device, "threads": threads, "cpu_bf16": bf16}
            return self.train(model, training, output, config, visual_report=report)
