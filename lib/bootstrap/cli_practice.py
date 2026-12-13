"""Assemble one local, recorded model dialogue. The sandbox owns all tool execution."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from lib.contexts.workflows.infrastructure.guided_llama import MIN_OUTPUT, wire_body
from lib.contexts.workflows.infrastructure.tutor_dialogue_records import RecordedDialogue
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint
from lib.prompts.cli_practice import SYSTEM, VERSION, examples, practice_tools
from .guided_answers import _native_slot_pool


class _LoopbackTutorEndpoint(TutorEndpoint):
    def http(self, url, body=None):
        # Even a loopback address can leave the machine through a proxy or redirect.
        response = httpx.request(
            "GET" if body is None else "POST", url, headers=self.headers,
            content=None if body is None else wire_body(body),
            trust_env=False, follow_redirects=False, timeout=3600 if body is None else None,
        )
        response.raise_for_status()
        return response.json()


class _LocalCliActor:
    version = VERSION

    def __init__(self, dialogue, coaching, write_code, maintenance=False, example=None):
        self.dialogue = dialogue
        self.prefix = [dict(role="system", content=SYSTEM)]
        self.coaching = coaching and not maintenance
        if maintenance:
            from lib.prompts import cli_maintenance
            self.version = cli_maintenance.VERSION
            self.prefix = [dict(role="system", content=cli_maintenance.SYSTEM)]
            if coaching:
                self.prefix.extend(cli_maintenance.examples())
                if example:
                    self.version += "+revision/1"
                    self.prefix.extend(cli_maintenance.revision_example(example))
        self.write_code = write_code
        self.actions = None
        self.tools = []

    def decide(self, history, actions):
        """Send this exercise's history once and leave every proposed call to the host."""
        if not history or any(message["role"] not in ("user", "assistant", "tool") for message in history):
            raise ValueError("Expected user, assistant and tool messages for the current exercise")
        if self.actions is None:
            self.actions = dict(actions)
            if self.coaching:
                self.prefix.extend(examples(compare="compare" in self.actions))
            self.tools = practice_tools(self.actions, write_code=self.write_code)
        elif actions != self.actions:
            raise ValueError("Cannot change actions in an active CLI exercise")

        index = len(self.dialogue.chain) + 1
        path = self.dialogue.directory / f"{index:02}-assistant.json"
        if path.exists():
            raise ValueError("Cannot overwrite an unconfirmed CLI request")
        choice = self.dialogue.submit(index, "assistant", [*self.prefix, *history], self.tools)
        if choice.get("finish_reason") not in {"stop", "tool_calls"}:
            raise ValueError("Incomplete CLI model response")
        receipt = json.loads(path.read_bytes())
        counts = receipt["response"]["usage"]
        usage = {key: counts[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
        usage["elapsed_seconds"] = receipt["elapsed_seconds"]
        return choice["message"], usage


def local_cli_dialogue(directory: Path, *, local_url: str, model: str, context_tokens: int, max_tokens: int):
    """Check a local endpoint and reserve a new, isolated receipt directory."""
    url = local_url.rstrip("/").removesuffix("/v1")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parts.username is not None or parts.password is not None or parts.path or parts.query or parts.fragment):
        raise ValueError("CLI practice requires a loopback model URL")
    root = Path(__file__).resolve().parents[2]
    endpoint = _LoopbackTutorEndpoint(
        url, model, None, MIN_OUTPUT, local=True, context=context_tokens,
        pool=_native_slot_pool(root, url, slots=1),
    )
    endpoint.validate()
    if endpoint.context < context_tokens:
        raise ValueError("Local server context is below the requested CLI capacity")
    requests = Path(directory) / "requests"
    endpoint.configure_output(requests, max_tokens)
    requests.mkdir(parents=True, exist_ok=False)
    return RecordedDialogue(requests, endpoint)


def local_cli_actor(directory: Path, *, coaching: bool, write_code: bool = False,
                    maintenance=False, example=None, **settings):
    return _LocalCliActor(local_cli_dialogue(directory, **settings), coaching, write_code, maintenance, example)
