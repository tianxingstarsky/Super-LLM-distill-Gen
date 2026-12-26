"""Public extension point for local, multi-turn SFT workflows."""
from dataclasses import dataclass, field
from collections.abc import Iterable
from typing import Protocol


class BranchChat(Protocol):
    def __call__(self, task: str, system: str, prompt: str, turns: int) -> list[dict]: ...

    def text(self, task: str, system: str, prompt: str) -> str: ...


class BranchGenerator(Protocol):
    def __call__(self, source: str, *, seed: int, options: dict, chat: BranchChat) -> Iterable[dict]:
        """Yield {id, branch, messages, metadata}. chat(task_id, system, prompt, turns) is optional."""
        ...


@dataclass(frozen=True)
class WorkflowBranch:
    label: str
    description: str
    generate: BranchGenerator
    options: dict[str, int | bool] = field(default_factory=dict)
    option_labels: dict[str, str] = field(default_factory=dict)
    option_ranges: dict[str, tuple[int, int]] = field(default_factory=dict)
    version: str = "1"

    def parameters(self, overrides: dict) -> dict:
        if not isinstance(overrides, dict) or overrides.keys() - self.options.keys():
            raise ValueError("branch_invalid_options")
        values = {**self.options, **overrides}
        for key, value in values.items():
            if type(value) not in (int, bool) or type(value) is not type(self.options[key]):
                raise ValueError("branch_invalid_options")
            if key in self.option_ranges:
                lower, upper = self.option_ranges[key]
                if not lower <= value <= upper:
                    raise ValueError("branch_invalid_options")
        return values
