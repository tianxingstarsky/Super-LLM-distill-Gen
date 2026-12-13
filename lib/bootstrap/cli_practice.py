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
            trust_env=False, follow_redirects=False, timeout=httpx.Timeout(3600, connect=10),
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
        if path.exists() and self.dialogue.previous[index - 1:index] != [path]:
            raise ValueError("Cannot overwrite an unconfirmed CLI request")
        choice = self.dialogue.submit(index, "assistant", [*self.prefix, *history], self.tools)
        if choice.get("finish_reason") not in {"stop", "tool_calls"}:
            raise ValueError("Incomplete CLI model response")
        receipt = json.loads(path.read_bytes())
        counts = receipt["response"]["usage"]
        usage = {key: counts[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
        usage["elapsed_seconds"] = receipt["elapsed_seconds"]
        return choice["message"], usage


def loopback_url(local_url):
    url = local_url.rstrip("/").removesuffix("/v1")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parts.username is not None or parts.password is not None or parts.path or parts.query or parts.fragment):
        raise ValueError("CLI practice requires a loopback model URL")
    if parts.port == 0:
        raise ValueError("invalid_loopback_port")
    return url


def local_cli_dialogue(directory: Path, *, local_url: str, model: str, context_tokens: int,
                       max_tokens: int, resume=False):
    """Reuse a local receipt directory only when explicitly resuming the same task."""
    url = loopback_url(local_url)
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
    requests.mkdir(parents=True, exist_ok=resume)
    return RecordedDialogue(requests, endpoint)


def local_cli_actor(directory: Path, *, coaching: bool, write_code: bool = False,
                    maintenance=False, example=None, **settings):
    return _LocalCliActor(local_cli_dialogue(directory, **settings), coaching, write_code, maintenance, example)


def _review_decision(choice, function):
    from jsonschema import Draft202012Validator

    def unique(pairs):
        arguments = dict(pairs)
        if len(arguments) != len(pairs):
            raise ValueError("duplicate_review_argument")
        return arguments

    try:
        message = choice["message"]
        call, = message["tool_calls"]
        if (choice["finish_reason"] not in ("tool_calls", "stop") or message["role"] != "assistant"
                or call["type"] != "function" or call["function"]["name"] != function["name"]):
            raise ValueError("wrong_delivery_tool")
        payload = json.loads(call["function"]["arguments"], object_pairs_hook=unique)
        if not Draft202012Validator(function["parameters"]).is_valid(payload) or not payload["reason"].strip():
            raise ValueError("invalid_delivery_decision")
    except (TypeError, KeyError, RecursionError) as exc:
        raise ValueError("invalid_delivery_response") from exc
    return payload


def local_delivery_review(directory, *, goals, source, answer, evidence, model, local_url,
                          context_tokens, max_tokens, allow_edit=True, resume=False):
    """Record one local review. Only the caller may verify or adopt a proposed revision."""
    from lib.prompts.cli_maintenance import delivery_review

    system, tool = delivery_review(allow_edit)
    task = dict(goals=goals, source=source, answer=answer, evidence=evidence)
    messages = [dict(role="system", content=system),
                dict(role="user", content=json.dumps(task, ensure_ascii=False, allow_nan=False))]
    dialogue = local_cli_dialogue(directory, local_url=local_url, model=model,
                                  context_tokens=context_tokens, max_tokens=max_tokens, resume=resume)
    choice = dialogue.submit(1, "reviewer", messages, [tool], tool_choice="required")
    decision = _review_decision(choice, tool["function"])
    if decision["decision"] == "revise":
        replacement = (decision["source"], decision["answer"])
        if not all(v.strip() for v in replacement) or replacement == (source, answer):
            raise ValueError("empty_or_unchanged_revision")
        source, answer = replacement
    elif decision.get("source") or decision.get("answer"):
        raise ValueError("unexpected_delivery_edit")
    receipt = json.loads((dialogue.directory / "01-reviewer.json").read_bytes())
    usage = dict(total_tokens=receipt["response"]["usage"]["total_tokens"],
                 elapsed_seconds=receipt["elapsed_seconds"])
    return dict(decision=decision["decision"], reason=decision["reason"],
                source=source, answer=answer, usage=usage)
