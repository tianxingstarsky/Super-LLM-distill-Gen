"""Produce one local proposal and its receipt without replaying any recorded calls."""
import json
from pathlib import Path

from lib.contexts.workflows.application.condense_agent_request import condense_agent_request
from lib.io_utils import atomic_json
from lib.prompts.agent_brief import SYSTEM, VERSION


def write_agent_brief(source, *, line, turns, out, model, local_url, context_tokens, max_tokens):
    path = Path(source)
    with path.open("rb") as stream:
        if path.suffix.lower() == ".json":
            raw = stream.read() if line == 1 else None
        else:
            raw = next((row for n, row in enumerate(stream, 1) if n == line), None)
    if not raw:
        raise ValueError("agent_sample_line_not_found")
    sample = json.loads(raw)
    directory = Path(out)
    directory.mkdir(parents=True, exist_ok=False)

    def compose(utterances):
        from .cli_practice import local_cli_dialogue

        if not model:
            raise ValueError("multiple_user_turns_require_local_model")
        dialogue = local_cli_dialogue(directory, local_url=local_url, model=model,
                                      context_tokens=context_tokens, max_tokens=max_tokens)
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": json.dumps(utterances, ensure_ascii=False)}]
        choice = dialogue.submit(1, "assistant", messages, [])
        message = choice["message"]
        if (choice.get("finish_reason") != "stop" or message.get("role") != "assistant"
                or message.get("tool_calls")):
            raise ValueError("incomplete_agent_request")
        return message.get("content")

    brief = condense_agent_request(sample, turns=turns, compose=compose)
    if brief["method"] == "condensed":
        brief.update(model=model, prompt_version=VERSION)
    atomic_json(directory / "brief.json", brief)
    return brief
