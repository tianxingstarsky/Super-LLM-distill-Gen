"""Foreground supervisor for the local repository queue, without installing a system service."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from filelock import FileLock, Timeout

from lib.io_utils import atomic_json, quiet_process


def supervise(args, root):
    delay = 2
    stop = root / "stop.request"
    while not stop.is_file():
        started = time.monotonic()
        token = uuid4().hex
        child = subprocess.Popen(
            [sys.executable, "-m", "lib.cli", "agent-repository-worker", *args],
            stdin=subprocess.DEVNULL,
            env={**os.environ, "DF_REPOSITORY_LAUNCH": token},
            **quiet_process(),
        )
        try:
            code = child.wait()
        except KeyboardInterrupt:
            stop.touch()
            child.wait()
            return 130
        if code in (0, 130) or stop.is_file():
            return code
        # A bad command, a second owner, or a changed manifest must fail once.
        try:
            heartbeat = json.loads((root / "heartbeat.json").read_bytes())
        except (OSError, ValueError):
            return code
        if heartbeat.get("launch") != token:
            return code
        if time.monotonic() - started >= 300:
            delay = 2
        atomic_json(
            root / "last-restart.json",
            dict(
                at=datetime.now(timezone.utc).isoformat(),
                supervisor=os.getpid(),
                worker=heartbeat["pid"],
                exit_code=code,
                backoff_seconds=delay,
            ),
        )
        for _ in range(delay):
            if stop.is_file():
                return 0
            time.sleep(1)
        delay = min(120, delay * 2)
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True)
    parser.add_argument("--watch-seconds", type=int, required=True)
    settings, _ = parser.parse_known_args(argv)
    if not 1 <= settings.watch_seconds <= 3600:
        parser.error("--watch-seconds must be between 1 and 3600")
    root = Path(settings.out).resolve()
    root.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(
            str(root.with_name("." + root.name + ".supervisor.lock")), timeout=0
        ):
            return supervise(argv, root)
    except Timeout:
        parser.error("supervisor already running for this queue")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
