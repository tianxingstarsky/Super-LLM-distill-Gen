"""Load a trusted benchmark pack. Only the Python view of the baseline is for the author."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from ..domain.cli_repository import is_test_file, split_pytest_targets
from ..domain.dialogue import dialogue_digest
from .cli_repository_box import _arguments, _files, _path, _regular, run_repository
from .cli_sandbox import IMAGE


def _snapshot(root, *, include_python=False, tests_only=False):
    for parent in (root, *root.parents):
        _regular(parent.lstat())
    hashes, files = {}, {}
    remaining = 512 << 20
    for name, path, size in sorted(_files(root)):
        remaining -= size
        if remaining < 0 or len(hashes) >= 50000 or size > 16 << 20:
            raise ValueError("repository_input_too_large")
        raw = Path(path).read_bytes()
        hashes[name] = sha256(raw).hexdigest()
        if tests_only and (not name.endswith(".py") or not is_test_file(name)):
            raise ValueError("expected_test_overlay")
        if include_python and name.endswith(".py"):
            try:
                files[name] = raw.decode("utf-8")
            except UnicodeDecodeError:
                if tests_only:
                    raise
    return dialogue_digest(hashes), files


class RepositoryPack:
    def __init__(self, directory, dependencies):
        root = Path(directory).absolute()
        self.dependencies = Path(dependencies).absolute()
        config = json.loads((root / "task.json").read_bytes())
        self.package, self.runner = config["package"], config["runner"]
        self.problem = config["problem"]
        if (
            self.runner not in ("pytest", "django")
            or not isinstance(self.package, str)
            or not self.package.isidentifier()
            or not isinstance(self.problem, str)
            or not self.problem.strip()
        ):
            raise ValueError("invalid_repository_task")
        name = _path(config["source"])
        if "/" in name or name == "overlay":
            raise ValueError("invalid_source_root")
        self.source = root / name
        self.overlay = root / "overlay"
        code, self.files = _snapshot(self.source, include_python=True)
        tests, self.private_files = _snapshot(self.overlay, include_python=True, tests_only=True)
        deps, _ = _snapshot(self.dependencies)
        if not self.private_files or not any(p.startswith(self.package + "/") for p in self.files):
            raise ValueError("missing_package_or_holdout")
        self.targets = self._selection(config)
        self.snapshot = dict(source=code, tests=tests, dependencies=deps)
        self.digest = dialogue_digest([config, self.snapshot, IMAGE])

    def _selection(self, config):
        targets = {s: config[s] for s in ("public", "holdout", "supplement") if s in config}
        for group in targets.values():
            _arguments(self.runner, group)
        if "patched_pytest" in config:
            if self.runner != "pytest" or {"public", "holdout"} & targets.keys():
                raise ValueError("ambiguous_patched_test_selection")
            selected = config["patched_pytest"]
            _arguments(self.runner, selected)
            groups = split_pytest_targets(
                selected, self.files, self.private_files, targets.get("supplement", ())
            )
            return {**groups, **targets}
        if not {"public", "holdout"} <= targets.keys():
            raise ValueError("missing_test_selection")
        return targets

    def check(self, suite, changes):
        return run_repository(
            self.source,
            self.dependencies,
            changes,
            runner=self.runner,
            targets=self.targets[suite],
            extra_files=None if suite == "public" else self.private_files,
        )

    def experiment(self, changes, code):
        name = "__repository_example__.py"
        if (self.source / name).exists():
            raise ValueError("reserved_experiment_path")
        return run_repository(
            self.source,
            self.dependencies,
            changes,
            runner="experiment",
            targets=[name],
            extra_files={name: code},
            timeout=60,
        )

    def confirm(self):
        if (
            _snapshot(self.source)[0] != self.snapshot["source"]
            or _snapshot(self.dependencies)[0] != self.snapshot["dependencies"]
        ):
            raise ValueError("repository_changed_during_run")
