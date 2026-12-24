"""One bounded JSON request on stdin, one versioned JSON response on stdout.

External controllers own their SDKs and job lifecycles. This interface knows
only persistent workflows and shared model admission, and never launches one.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, redirect_stdout
import json
import os
from pathlib import Path
import re
import sys

from lib.domain.control_protocol import (MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, MUTATIONS,
                                         PROTOCOL, SINGLE_RUN_ACTIONS, VERSION, validate_request)


def add_agent_arguments(parser):
    parser.add_argument("--agent", default=os.getenv("DATAFORGE_AGENT", ""),
                        help="Show this operator's run actions in the live monitor")
    parser.add_argument("--parent-agent", default=os.getenv("DATAFORGE_PARENT_AGENT", ""),
                        help="Display name of the delegating agent")


def agent_labels(args, root):
    from lib.infrastructure.export_credentials import ExportCredentialGuard
    actor, parent = args.agent, args.parent_agent
    if (parent and not actor) or any(name and not re.fullmatch(r"[\w.-][\w .-]{0,47}", name)
                                    for name in (actor, parent)):
        raise ValueError("invalid_control_agent")
    if actor:
        ExportCredentialGuard.from_root(root).check_value([actor, parent])
    return actor or "CLI", parent


def response(request, *, data=None, error=None):
    identity = request.get("request_id") if isinstance(request, dict) else None
    if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", identity):
        identity = None
    value = {"protocol": PROTOCOL, "version": VERSION,
             "request_id": identity,
             "ok": error is None}
    value["error" if error else "data"] = error if error else data
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_RESPONSE_BYTES:
        return response(request, error={"code": "control_response_too_large"})
    return encoded


def main(argv=None):
    parser = argparse.ArgumentParser(description="DataForge external control protocol v1")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--workspace", default="default")
    parser.add_argument("--only-run", help="Restrict this invocation to one delegated workflow run ID")
    parser.add_argument("--allow-mutations", action="store_true")
    add_agent_arguments(parser)
    args = parser.parse_args(argv)
    request = None
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError("control_request_too_large")
        # Retain a valid correlation ID even when parameter validation fails.
        # response() independently rejects unsafe or oversized identifiers.
        request = json.loads(raw.decode("utf-8"))
        validate_request(request, only_run=args.only_run)
        if request["action"] in MUTATIONS and not args.allow_mutations:
            raise ValueError("control_mutations_disabled")
        # Keep old pipeline progress and provider diagnostics off the protocol
        # channel. The durable event/stream journals own incremental monitoring.
        with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink):
            from lib.bootstrap.workspaces import workspace_application
            from lib.bootstrap.workflows import workflow_application
            from lib.bootstrap.backends import backend_application
            from lib.infrastructure.workflow_control import WorkflowControl
            root = args.root.resolve()
            output = workspace_application(root).output(args.workspace)
            app = workflow_application(root, output)
            actor, parent = agent_labels(args, root)
            controller = WorkflowControl(app, backend_application(root), output)
            action, params = request["action"], request["params"]
            with ExitStack() as operations:
                # Anonymous reads stay read-only. Signed notes already have their own atomic receipt.
                if (args.agent or action in MUTATIONS) and action not in ("runs.advise", "runs.activity"):
                    ids = params.get("run_ids", [params["run_id"]] if "run_id" in params else [])
                    for run_id in ids:
                        operations.enter_context(app.observe_operation(run_id, action, actor, parent))
                data = controller.handle(request, actor=args.agent, parent_actor=parent)
                if action != "capabilities":
                    from lib.infrastructure.export_credentials import ExportCredentialGuard
                    ExportCredentialGuard.from_root(root).check_value(data)
            if request["action"] == "capabilities":
                if args.only_run is not None:
                    data.update(scope="single_run", actions=sorted(SINGLE_RUN_ACTIONS),
                                max_supervised_runs=1, mutations=sorted(MUTATIONS & SINGLE_RUN_ACTIONS))
        payload, code = response(request, data=data), 0
    except Exception as error:
        detail = str(error)
        safe = detail if isinstance(error, ValueError) and re.fullmatch(r"[a-z][a-z0-9_]{2,90}", detail) else "control_operation_failed"
        payload, code = response(request, error={"code": safe}), 2
    sys.stdout.buffer.write((payload + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
