"""Public extension point for local, multi-turn SFT workflows."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Protocol


class BranchWorkbench(Protocol):
    """Read the designer catalogue and operate standalone projection jobs."""

    def list_document_branches(self) -> dict[str, dict[str, str]]: ...

    def document_embeddings_available(self) -> bool: ...

    def list_branches(self) -> list[dict]: ...

    def list_branch_jobs(self, root: Path) -> list[dict]: ...

    def branch_details(self, root: Path, job_id: str) -> dict: ...

    def launch_branch(
        self, *, root: Path, source: bytes, branch: str, seed: int, options: dict, endpoint: str, model: str
    ) -> str: ...

    def resume_branch(self, root: Path, job_id: str) -> str: ...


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


def generate_records(branch: WorkflowBranch, source: bytes, recipe: dict, chat: BranchChat, preview):
    """Report only consumed records, throttling file updates while projecting a large book."""
    records = branch.generate(
        source.decode("utf-8-sig"),
        seed=recipe["seed"],
        options=branch.parameters(recipe["options"]),
        chat=chat,
    )
    last_preview = 0
    last_update = 0.0
    count = 0
    for count, record in enumerate(records, 1):
        yield record
        now = monotonic()
        if not last_preview or now - last_update >= 0.5:
            preview(count, record["messages"])
            last_preview, last_update = count, now
    if count > last_preview:
        preview(count, record["messages"])
