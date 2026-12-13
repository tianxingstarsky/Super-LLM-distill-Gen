"""Ruff reads module text on stdin. Only the isolated production copy is formatted."""
import json
import shutil
import subprocess

from lib.io_utils import quiet_process


def _ruff(executable, *args, source=""):
    return subprocess.run(
        [executable, *args], input=source.encode(), capture_output=True, timeout=10, **quiet_process()
    )


def format_candidate(source):
    """Format a separate draft before verification, without applying lint fixes."""
    executable = shutil.which("ruff")
    if not executable:
        raise ValueError("ruff_unavailable")
    result = _ruff(executable, "format", "--isolated", "--no-cache", "--target-version", "py312",
                   "-", source=source)
    return result.stdout.decode() if result.returncode == 0 else source


def inspect_style(source):
    executable = shutil.which("ruff")
    if not executable:
        return {"status": "unavailable"}
    flags = ("--isolated", "--no-cache", "--target-version", "py312")
    try:
        lint = _ruff(executable, "check", *flags, "--ignore-noqa", "--select", "E4,E7,E9,F,B,UP,N,C90,SIM",
                     "--output-format", "json", "-", source=source)
        fmt = _ruff(executable, "format", *flags, "--check", "-", source=source)
        version = _ruff(executable, "--version")
        if lint.returncode not in (0, 1) or fmt.returncode not in (0, 1) or version.returncode:
            return {"status": "tool_error"}
        findings = json.loads(lint.stdout)
        return {
            "status": "measured", "version": version.stdout.decode().strip(),
            "format_clean": fmt.returncode == 0, "lint_count": len(findings),
            "diagnostics": [{"line": d["location"]["row"], "code": d["code"], "message": d["message"]}
                            for d in findings[:12]],
        }
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return {"status": "tool_error"}
