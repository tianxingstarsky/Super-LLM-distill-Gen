"""Run a trusted test selection on a private, disposable copy of a Python project."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import uuid

from lib.io_utils import quiet_process
from .cli_sandbox import IMAGE

_SKIP = {".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".venv", ".dataforge", ".env"}
_MODULE = r"[A-Za-z_]\w*"
_DJANGO = re.compile(rf"{_MODULE}(?:\.{_MODULE})*", re.ASCII)
_PYTEST = re.compile(rf"(?:[\w.-]+/)*[\w.-]+\.py(?:::{_MODULE})*", re.ASCII)

# The controller constructs a regular-files-only tar; nothing is extracted on the host.
# The outer Python interpreter ignores PYTHONPATH and never loads any submitted module.
_RUNNER = r"""
import json, os, pathlib, shutil, subprocess, sys, tarfile, tempfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        path = pathlib.Path(member.name)
        if not member.isfile() or path.parts[0] not in ("src", "deps") or ".." in path.parts:
            raise ValueError("invalid repository entry")
        path.parent.mkdir(parents=True, exist_ok=True)
        with archive.extractfile(member) as reader, path.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
if os.geteuid() == 0 or set(os.listdir("/sys/class/net")) != {"lo"} or not os.statvfs("/").f_flag & os.ST_RDONLY:
    raise RuntimeError("unexpected sandbox environment")
with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
    try:
        result = subprocess.run([sys.executable, "-B", *sys.argv[2:]], cwd="src",
                                stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=int(sys.argv[1]))
        code = result.returncode
    except subprocess.TimeoutExpired:
        code = 124
    def excerpt(stream):
        stream.seek(0)
        text = stream.read().decode("utf-8", "replace")
        if len(text) <= 32768:
            return text, False
        failures = [line[:320] for line in text[8192:-16384].splitlines()
                    if line.startswith(("FAILED ", "FAIL: ", "ERROR ", "ERROR: "))]
        return text[:8192] + "\n[...]\n" + "\n".join(failures)[:8000] + "\n[...]\n" + text[-16384:], True
    stdout, cut_out = excerpt(out)
    stderr, cut_err = excerpt(err)
    print(json.dumps(dict(exit_code=code, stdout=stdout, stderr=stderr, truncated=cut_out or cut_err)))
"""


def _path(name):
    if (
        not isinstance(name, str)
        or any(c in name for c in "\\:\0\r\n")
        or any(p in {"", ".", ".."} | _SKIP for p in name.split("/"))
    ):
        raise ValueError("invalid_repository_path")
    return name


def _arguments(runner, targets):
    if runner == "experiment" and targets == ["__repository_example__.py"]:
        return targets
    if not isinstance(targets, list) or not targets or not all(isinstance(t, str) for t in targets):
        raise ValueError("repository_targets_required")
    if runner == "django" and all(_DJANGO.fullmatch(t) for t in targets):
        return [
            "tests/runtests.py",
            "--parallel",
            "1",
            "--verbosity",
            "1",
            "--settings=test_sqlite",
            *targets,
        ]
    if runner == "pytest" and all(_PYTEST.fullmatch(t) and _path(t.partition("::")[0]) for t in targets):
        return ["-m", "pytest", "--disable-warnings", "--tb=short", "-q", "--", *targets]
    raise ValueError("invalid_repository_test_selection")


def _regular(entry):
    if (
        stat.S_ISLNK(entry.st_mode)
        or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("repository_link_not_allowed")
    if not (stat.S_ISREG(entry.st_mode) or stat.S_ISDIR(entry.st_mode)):
        raise ValueError("repository_special_file_not_allowed")


def _files(root, prefix=""):
    with os.scandir(root) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            _regular(info)
            if entry.name in _SKIP or entry.name.endswith((".pyc", ".pyo")):
                continue
            name = _path(prefix + entry.name)
            if stat.S_ISDIR(info.st_mode):
                yield from _files(entry.path, name + "/")
            else:
                yield name, entry.path, info.st_size


def _bundle(handle, source, dependencies, overlay):
    # Bound both disk use and extraction work. Supply file data without metadata or hard links.
    remaining = 512 << 20
    with tarfile.open(fileobj=handle, mode="w:gz", compresslevel=1) as archive:

        def add(path, size, data):
            nonlocal remaining
            remaining -= size
            if remaining < 0 or len(archive.members) >= 50000:
                raise ValueError("repository_too_large")
            member = tarfile.TarInfo(path)
            member.size = size
            archive.addfile(member, data)

        for label, root in (("src", source), ("deps", dependencies)):
            for parent in (root, *root.parents):
                _regular(parent.lstat())
            for name, path, size in _files(root):
                if label == "src" and name in overlay:
                    continue
                with open(path, "rb") as reader:
                    add(label + "/" + name, size, reader)
        for name, text in overlay.items():
            value = text.encode("utf-8")
            add("src/" + name, len(value), io.BytesIO(value))
    handle.seek(0)


def run_repository(
    source_root: Path,
    dependencies: Path,
    changes: dict[str, str],
    *,
    runner: str,
    targets: list[str],
    extra_files: dict[str, str] | None = None,
    timeout: int = 180,
) -> dict:
    """Overlay edits and any independent tests for a single offline run. No shell or host mount."""
    arguments = _arguments(runner, targets)
    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ValueError("invalid_repository_timeout")
    if extra_files is not None and changes.keys() & extra_files.keys():
        raise ValueError("repository_overlay_conflict")
    overlay = {**changes, **(extra_files or {})}
    if any(not _path(k) or not isinstance(v, str) or "\0" in v for k, v in overlay.items()):
        raise ValueError("invalid_repository_overlay")
    cli = shutil.which("docker")
    if not cli:
        raise ValueError("docker_required")
    name = "cli-repo-" + uuid.uuid4().hex
    command = [
        cli,
        "run",
        "--rm",
        "-i",
        "--pull=never",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--user=65534:65534",
        "--pids-limit=64",
        "--memory=2g",
        "--memory-swap=2g",
        "--cpus=2",
        "--ulimit=nofile=1024:1024",
        "--ulimit=fsize=16777216:16777216",
        "--tmpfs=/task:rw,nosuid,nodev,noexec,size=768m,mode=1777",
        "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=128m,mode=1777",
        "--workdir=/task",
        "--env=PYTHONPATH=/task/src:/task/deps",
        "--env=HOME=/tmp",
        "--env=PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--env=PYTHONHASHSEED=0",
        "--no-healthcheck",
        "--entrypoint=/usr/local/bin/python3",
        IMAGE,
        "-I",
        "-B",
        "-S",
        "-c",
        _RUNNER,
        str(timeout),
        *arguments,
    ]
    started = time.monotonic()
    with tempfile.TemporaryFile() as archive:
        _bundle(archive, Path(source_root), Path(dependencies), overlay)
        try:
            child = subprocess.run(
                command, stdin=archive, capture_output=True, timeout=timeout + 25, **quiet_process()
            )
        except subprocess.TimeoutExpired:
            subprocess.run([cli, "rm", "-f", name], capture_output=True, timeout=8, **quiet_process())
            raise ValueError("cli_sandbox_timeout") from None
    if child.returncode:
        raise ValueError("cli_container_failed: " + child.stderr.decode("utf-8", "replace")[-600:])
    return {**json.loads(child.stdout), "elapsed_seconds": round(time.monotonic() - started, 3)}
