"""Run built-in projects. Only a fresh, offline Linux container can see generated code."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from lib.io_utils import quiet_process
from ..domain.cli_exercises import EXERCISES, maintenance_project
from ..domain.maintenance_workloads import workload

# Python 3.12 slim, pinned multi-arch manifest. Never pull during a task.
IMAGE = "docker.io/library/python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
_LIMIT = 16384

# Only built-in filenames and argv reach the runner. Generated module text
# is data on stdin. Never import that module in the controller or on the host.
_WORKER = r"""
import json, pathlib, subprocess, sys, tempfile
p = json.load(sys.stdin)
for filename, content in p["files"].items():
    pathlib.Path(filename).write_bytes(content.encode("utf-8"))
with tempfile.TemporaryFile(dir=".") as out, tempfile.TemporaryFile(dir=".") as err:
    try:
        run = subprocess.run([sys.executable, "-I", "-B", "-S", *p["argv"]],
            stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=6)
    except subprocess.TimeoutExpired:
        print(json.dumps(dict(exit_code=124, stdout="", stderr="task_timeout")))
        raise SystemExit(0)
    def stream(f):
        f.seek(0)
        return f.read(16385).decode("utf-8", "replace")
    result = dict(exit_code=run.returncode, stdout=stream(out), stderr=stream(err))
if p["patch"] and run.returncode == 0:
    result["module"] = pathlib.Path(p["patch"]).read_text(encoding="utf-8")
print(json.dumps(result))
"""

_MAC_PROFILE = """
(version 1)
(deny default)
(import "system.sb")
(allow process* sysctl-read file-read-metadata)
(allow file-map-executable file-read*
 (literal "/bin/zsh") (subpath "/System") (subpath "/usr/lib") (subpath "/Library/Apple")
 (subpath (param "PYBASE")) (subpath (param "PYENV")))
(allow file-read* (subpath "/usr/share") (subpath "/private/etc") (subpath "/private/var/db/dyld") (subpath "/dev")
 (subpath (param "TASK")))
(allow file-write* (subpath (param "TASK")) (literal "/dev/null"))
"""

_PROBE = """
import os, pathlib, socket, sys
root = pathlib.Path.cwd()
(root / "probe").write_text("ok")
if sys.platform == "darwin":
    for operation in (lambda: (root.parent / "outside").read_bytes(),
                      lambda: (root.parent / "probe-write").touch(exist_ok=False),
                      lambda: socket.socket().bind(("127.0.0.1", 0))):
        try:
            operation()
        except PermissionError:
            continue
        raise SystemExit("macOS confinement unavailable")
elif sys.platform == "linux":
    if os.geteuid() == 0 or set(os.listdir("/sys/class/net")) != {"lo"}:
        raise SystemExit("Unexpected container privileges or interfaces")
    if not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise SystemExit("Container root must be read-only")
elif sys.platform != "win32":
    raise SystemExit("Unsupported platform")
print(sys.platform)
"""


def _docker_run(payload):
    name = "cli-practice-" + uuid.uuid4().hex
    cli = shutil.which("docker")
    if not cli:
        raise ValueError("docker_required")
    command = [cli, "run", "--rm", "-i", "--pull=never", "--name", name, "--network=none",
               "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
               "--user=65534:65534", "--pids-limit=24", "--memory=192m", "--memory-swap=192m",
               "--cpus=1", "--ulimit=nofile=64:64", "--ulimit=fsize=1048576:1048576",
               "--tmpfs=/task:rw,nosuid,nodev,noexec,size=8m,mode=1777", "--workdir=/task",
               "--no-healthcheck", "--entrypoint=/usr/local/bin/python3", IMAGE,
               "-I", "-B", "-S", "-c", _WORKER]
    try:
        child = subprocess.run(command, input=json.dumps(payload).encode(), capture_output=True,
                               timeout=22, **quiet_process())
    except subprocess.TimeoutExpired:
        subprocess.run([cli, "rm", "-f", name], capture_output=True, timeout=8, **quiet_process())
        raise ValueError("cli_sandbox_timeout") from None
    if child.returncode:
        raise ValueError("cli_container_failed: " + child.stderr.decode("utf-8", "replace")[-600:])
    return json.loads(child.stdout)


def _native_run(backend, payload):
    # Only our pre-registered projects are allowed here, never submitted source,
    # repository code, shell strings from the actor or files from a transcript.
    with tempfile.TemporaryDirectory(prefix="cli-practice-") as folder:
        outer = Path(folder).resolve()
        task = outer / "task"
        task.mkdir()
        (outer / "outside").write_bytes(b"probe")
        for filename, text in payload["files"].items():
            (task / filename).write_bytes(text.encode("utf-8"))
        env = {"HOME": str(task), "TMPDIR": str(task), "TEMP": str(task), "TMP": str(task),
               "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        if backend == "powershell":
            system_root = os.environ.get("SYSTEMROOT", "")
            shell = Path(system_root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            if sys.platform != "win32" or not shell.is_file():
                raise ValueError("native_windows_powershell_required")
            env.update(SystemRoot=system_root, USERPROFILE=str(task),
                       PATH=str(Path(system_root) / "System32"), PATHEXT=".EXE",
                       PSModulePath="", POWERSHELL_TELEMETRY_OPTOUT="1", PYBIN=sys.executable)
            # All argv entries here are internal ASCII filenames or patch IDs.
            command = [shell, "-NonInteractive", "-NoLogo", "-NoProfile", "-Command",
                       "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                       "& $env:PYBIN -I -B -S " + " ".join(payload["argv"]) + " | Out-Default; exit $LASTEXITCODE"]
        elif backend == "macos":
            if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
                raise ValueError("native_macos_sandbox_required")
            command = ["/usr/bin/sandbox-exec", "-D", "TASK=" + str(task),
                       "-D", "PYBASE=" + str(Path(sys.base_prefix).resolve()),
                       "-D", "PYENV=" + str(Path(sys.prefix).resolve()), "-p", _MAC_PROFILE,
                       "/bin/zsh", "-f", "-c", 'exec "$@"', "cli-practice",
                       sys.executable, "-I", "-B", "-S", *payload["argv"]]
        else:
            raise ValueError("unknown_cli_backend")
        try:
            child = subprocess.run(command, env=env, cwd=task, stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=15, **quiet_process())
        except subprocess.TimeoutExpired:
            raise ValueError("cli_native_timeout") from None
        result = dict(exit_code=child.returncode, stdout=child.stdout.decode("utf-8", "replace"),
                      stderr=child.stderr.decode("utf-8", "replace"))
        if payload["patch"] and not child.returncode:
            result["module"] = (task / payload["patch"]).read_text(encoding="utf-8")
        return result


class CliPracticeSandbox:
    """Carry only one source file across clean per-action environments."""

    def __init__(self, exercise, backend, *, write_code=False, handover_source=None):
        if backend not in ("linux", "macos", "powershell"):
            raise ValueError("unknown_cli_backend")
        if write_code and backend != "linux":
            raise ValueError("generated_code_requires_linux_container")
        self.exercise = EXERCISES[exercise]
        if handover_source is not None:
            if not write_code or backend != "linux":
                raise ValueError("handover_requires_linux_write_code")
            self._validate_source(handover_source)
            self.exercise = maintenance_project(exercise, handover_source)
        if not write_code and "solution" not in self.exercise:
            raise ValueError("exercise_requires_write_code")
        self._backend, self._write = backend, write_code
        self._task = exercise
        self._module = self.exercise["module"]
        self._source = self.exercise["files"][self._module]
        self.actions = {k: v for k, v in self.exercise["actions"].items()
                        if not write_code or k in ("test", "inspect", "compare")}
        self.environment = {"host": platform.system(), "backend": backend,
                            "isolation": {"linux": "docker-offline", "macos": "sandbox-exec-fixed",
                                          "powershell": "windows-fixed-only"}[backend]}
        if backend == "linux":
            self.environment["image"] = IMAGE

    @property
    def source(self):
        return self._source

    @property
    def digest(self):
        return sha256(self._source.encode()).hexdigest()

    @staticmethod
    def _validate_source(source):
        if not isinstance(source, str) or not source.strip() or len(source.encode()) > _LIMIT or "\x00" in source:
            raise ValueError("invalid_module_source")

    def replace_module(self, source):
        if not self._write or self._backend != "linux":
            raise ValueError("generated_code_requires_linux_container")
        self._validate_source(source)
        self._source = source
        return {"module": self._module, "sha256": self.digest, "status": "staged_not_tested"}

    def run(self, action):
        if action not in self.actions:
            raise ValueError("unknown_cli_action")
        argv = self.exercise["programs"][action]
        observation = self._run(action, argv, self.exercise["files"][argv[0]])
        if action == "inspect" and self.exercise.get("contract"):
            observation["public_contract"] = self.exercise["contract"]
        return observation

    def verify(self):
        return self._run("verify", ["verify.py"], self.exercise["verify"])

    def profile_change(self):
        """Observe allocations in the container. Never register this as an author tool."""
        if not self._write or self._backend != "linux":
            raise ValueError("profiling_requires_linux_write_code")
        name, script = workload(self._task)
        record = self._run("profile", ["profile.py"], script)
        evidence = {"workload": name, "record": record, "measurement": None}
        if record["exit_code"] == 0 and not record["truncated"] and not record["stderr"]:
            try:
                value = json.loads(record["stdout"])
                if (type(value["output_matches"]) is bool
                        and all(type(value[k]) is int and value[k] >= 0 for k in ("peak_bytes", "elapsed_ns"))):
                    evidence["measurement"] = value
            except (ValueError, TypeError, KeyError, RecursionError):
                pass
        return evidence

    def check_environment(self):
        probe = self._run("probe", ["probe.py"], _PROBE)
        expected = {"linux": "linux", "macos": "darwin", "powershell": "win32"}[self._backend]
        if probe["exit_code"] != 0 or probe["stdout"].strip() != expected:
            detail = (probe["stderr"] or probe["stdout"])[-500:]
            raise ValueError(f"cli_environment_probe_failed exit={probe['exit_code']} {detail}")
        self.environment["probe"] = expected

    def check_reviewed_module(self):
        self._source = self.exercise["reviewed"]
        return self.run("test"), self.verify()

    def _run(self, action, argv, script):
        before = self.digest
        started = time.monotonic()
        payload = {"files": {self._module: self._source, argv[0]: script}, "argv": argv,
                   "patch": self._module if not self._write and argv[0] == "patch.py" else None}
        result = _docker_run(payload) if self._backend == "linux" else _native_run(self._backend, payload)
        if payload["patch"] and result["exit_code"] == 0:
            self._source = result.pop("module")
        clipped = any(len(result[k]) > _LIMIT for k in ("stdout", "stderr"))
        return {"command": action, "argv": ["python", "-I", "-B", "-S", *argv],
                "exit_code": result["exit_code"], "stdout": result["stdout"][:_LIMIT],
                "stderr": result["stderr"][:_LIMIT], "truncated": clipped,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "before_sha256": before, "after_sha256": self.digest}
