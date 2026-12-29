"""Stdio host for official Codex CLI. Codex, not the host, runs the model/tool loop."""
from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

from lib.domain.workflow_node_models import is_local_qwen4


class CodexError(RuntimeError):
    """Stable error code safe for task events. Never attach the RPC payload."""


def _configuration(base_url, model, window):
    if not is_local_qwen4(model, base_url):
        raise CodexError("codex_local_qwen4_required")
    return f"""model = {json.dumps(model)}
model_provider = "strata_local"
model_context_window = {int(window)}
web_search = "disabled"
check_for_update_on_startup = false
[analytics]
enabled = false
[feedback]
enabled = false
[model_providers.strata_local]
name = "Strata"
base_url = {json.dumps(base_url.rstrip('/'))}
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
stream_idle_timeout_ms = 900000
"""


def _receive(pipe, inbox):
    try:
        for line in pipe:
            inbox.put(json.loads(line))
    except (ValueError, OSError):
        pass
    finally:
        inbox.put(None)


class LocalCodex:
    """One private, ephemeral app-server. No account, project, shell or MCP inheritance."""

    def __init__(self, *, model, base_url, context_window, check_cancel, on_event):
        self.config = _configuration(base_url, model, context_window)
        self.model = model
        self.check_cancel = check_cancel
        self.on_event = on_event
        self.inbox = Queue()
        self.seq = 0

    def __enter__(self):
        executable = shutil.which("codex.exe" if os.name == "nt" else "codex")
        if not executable:
            raise CodexError("codex_cli_not_found")
        self.home = TemporaryDirectory(prefix="sj-codex-")
        root = self.home.name
        try:
            Path(root, "config.toml").write_text(self.config, encoding="utf-8")
            env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "LANG")
                   if k in os.environ}
            env.update(CODEX_HOME=root, HOME=root, USERPROFILE=root, NO_PROXY="*")
            self.proc = subprocess.Popen(
                [executable, "app-server", "--listen", "stdio://"], cwd=root, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except BaseException:
            self.home.cleanup()
            raise
        self.reader = Thread(target=_receive, args=(self.proc.stdout, self.inbox), daemon=True)
        self.reader.start()
        return self

    def __exit__(self, *_):
        try:
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        finally:
            self.reader.join(timeout=1)
            self.proc.stdout.close()
            self.home.cleanup()

    def send(self, data):
        self.proc.stdin.write((json.dumps(data, ensure_ascii=False) + "\n").encode())
        self.proc.stdin.flush()

    def receive(self, deadline):
        while monotonic() < deadline:
            self.check_cancel()
            try:
                packet = self.inbox.get(timeout=0.25)
            except Empty:
                continue
            if not isinstance(packet, dict):
                raise CodexError("codex_connection_closed")
            return packet
        raise CodexError("codex_rpc_timeout")

    def request(self, method, params):
        self.seq += 1
        self.send({"id": self.seq, "method": method, "params": params})
        deadline = monotonic() + 45
        while True:
            packet = self.receive(deadline)
            if "id" not in packet:
                self.on_event(packet["method"], packet.get("params") or {})
                continue
            if packet.get("id") != self.seq or "method" in packet or "error" in packet:
                raise CodexError("codex_rpc_failed_" + method.replace("/", "_"))
            return packet["result"]

    def start(self, instructions, developer, tools, history, prompt, effort):
        hello = self.request("initialize", {
            "clientInfo": {"name": "shujian_cube", "version": "1"},
            "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized"})
        settings = self.request("thread/start", {
            "modelProvider": "strata_local", "model": self.model, "allowProviderModelFallback": False,
            "isolatedDynamicTools": True, "ephemeral": True, "environments": [],
            "baseInstructions": instructions, "developerInstructions": developer, "dynamicTools": tools,
            "approvalPolicy": "never", "sandbox": "read-only"})
        if (settings.get("isolatedDynamicTools") is not True or settings.get("model") != self.model
                or settings.get("modelProvider") != "strata_local"):
            raise CodexError("codex_isolation_or_model_mismatch")
        self.thread = settings["thread"]["id"]
        if history:
            self.request("thread/inject_items", {"threadId": self.thread, "items": history})
        result = self.request("turn/start", {"threadId": self.thread, "effort": effort,
            "input": [{"type": "text", "text": prompt, "text_elements": []}]})
        self.turn_id = result["turn"]["id"]
        return hello.get("userAgent", "").split(" ")[0]

    def events(self):
        """Respond only to this turn's dynamic calls, preserving both RPC and business ids."""
        while True:
            packet = self.receive(monotonic() + 930)
            method, params = packet.get("method"), packet.get("params") or {}
            if "id" in packet:
                if (method != "item/tool/call" or params.get("threadId") != self.thread
                        or params.get("turnId") != self.turn_id or params.get("namespace")):
                    raise CodexError("codex_unexpected_tool_request")
            elif method == "item/tool/call" or not method:
                raise CodexError("codex_invalid_notification")
            elif params.get("threadId", self.thread) != self.thread or params.get("turnId", self.turn_id) != self.turn_id:
                continue
            self.on_event(method, params)
            yield packet
            if method == "turn/completed":
                return

    def respond(self, packet, text, *, success=True):
        self.send({"id": packet["id"], "result": {"success": success,
                   "contentItems": [{"type": "inputText", "text": text}]}})

    def stop_turn(self):
        # Do not start another inference just to have the model repeat its submission.
        # The terminal request stays pending until Codex cancels it. Drain usage events.
        self.seq += 1
        self.send({"id": self.seq, "method": "turn/interrupt",
                   "params": {"threadId": self.thread, "turnId": self.turn_id}})
        deadline = monotonic() + 15
        while True:
            packet = self.receive(deadline)
            if "error" in packet or ("id" in packet and "method" in packet):
                raise CodexError("codex_conflicting_submission")
            if method := packet.get("method"):
                params = packet.get("params") or {}
                self.on_event(method, params)
                if method == "turn/completed" and params["turn"]["id"] == self.turn_id:
                    if params["turn"]["status"] != "interrupted":
                        raise CodexError("codex_interrupt_failed")
                    return
