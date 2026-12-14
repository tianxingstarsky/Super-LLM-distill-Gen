"""Persist one local author or alignment response per exact request."""
from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import monotonic

from lib.io_utils import atomic_json
from lib.prompts.open_conversation import VERSION, conversation_request
from ..domain.open_conversation import DialogueSeed, OpenQuestions


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class LocalConversationModel:
    def __init__(self, endpoint, cache, *, offline=False):
        self.endpoint = endpoint
        self.cache = Path(cache)
        self.offline = offline
        self.calls = 0
        self.hits = 0

    def request(self, turns, *, count=None, variants=None):
        messages = conversation_request(turns, count=count, variants=variants)
        return self.complete(messages, review=variants is not None)

    def complete(self, messages, *, review, version=VERSION):
        message, key, cached = self._response(messages, review=review, version=version)
        return message["content"], key, cached

    def native_turn(self, messages, *, version, schema=None):
        message, key, _ = self._response(messages, review=schema is not None, version=version,
                                         schema=schema, thinking=True)
        return message, key

    def _response(self, messages, *, review, version, schema=None, thinking=False):
        body = self.endpoint.payload(messages, schema)
        if thinking:
            body["chat_template_kwargs"] = {"enable_thinking": True}
            body["reasoning_format"] = "deepseek"
        body["temperature"] = 0.0 if review else 0.9
        key = _digest([version, self.endpoint.root, body])
        path = self.cache / f"{key}.json"
        cached = path.is_file()
        if cached:
            receipt = json.loads(path.read_bytes())
            if (_digest(receipt["request"]) != _digest(body) or receipt["key"] != key
                    or _digest(receipt["response"]) != receipt["digest"]):
                raise ValueError(f"Invalid open conversation receipt {key}")
            self.hits += 1
            response = receipt["response"]
        else:
            if self.offline:
                raise FileNotFoundError(f"Offline run needs missing receipt {key}")
            started = monotonic()
            response = self.endpoint.request(body)
            self.calls += 1
        if response.get("model") != self.endpoint.model:
            raise ValueError("Unexpected open conversation model")
        choice = response["choices"][0]
        message = choice["message"]
        content = message.get("content")
        complete = (choice["finish_reason"] == "stop" and isinstance(content, str) and content.strip()
                    and not message.get("tool_calls") and message.get("role", "assistant") == "assistant")
        if not complete and not thinking:
            raise ValueError("Incomplete open conversation response")
        if not cached:
            receipt = dict(key=key, request=body, response=response, version=version,
                           digest=_digest(response), seconds=monotonic() - started)
            atomic_json(path, receipt)
        # Keep a truncated native result in the receipt, never in a supervised turn.
        return message if complete else None, key, cached


def _seeds(path, parse):
    with path.open("r", encoding="utf-8-sig") as stream:
        for i, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield parse(json.loads(line))
                except ValueError as exc:
                    raise ValueError(f"Invalid seed line {i}: {exc}") from exc


def publish_conversations(expand, source, output, *, exclude_path=None, fresh=False):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError("Choose a new directory for this release")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        release = Path(work) / "release"
        release.mkdir()
        frozen = release / "seeds.jsonl"
        copyfile(source, frozen)
        if fresh:
            (release / "facts.txt").write_text(expand.facts, encoding="utf-8")
        exclude = set()
        if exclude_path:
            copyfile(exclude_path, release / "exclude.txt")
            exclude = set((release / "exclude.txt").read_text(encoding="utf-8-sig").split())
            if any(len(key) != 64 or set(key) - set("0123456789abcdef") for key in exclude):
                raise ValueError("Expected a file of sample IDs from the generated index")
        with ExitStack() as stack:
            names = ("train", "train_index", "discarded")
            if fresh and expand.guided_rounds is not None:
                names += ("train.answer-only",)
            if not fresh:
                names += ("holdout", "holdout_index", "batches")
            streams = {name: stack.enter_context((release / f"{name}.jsonl").open("w", encoding="utf-8"))
                       for name in names}

            def write(name, record):
                streams[name].write(json.dumps(record, ensure_ascii=False) + "\n")

            parse = OpenQuestions.parse if fresh else DialogueSeed.parse
            # Close a partly consumed source on offline receipt misses too. An
            # open handle prevents Windows from removing the staged release.
            def seeds():
                return stack.enter_context(closing(_seeds(frozen, parse)))

            report = expand.run(seeds, write, exclude=exclude)
        model = expand.model
        report.update(version=expand.version if fresh else VERSION,
                      model=model.endpoint.model if model else None,
                      calls=model.calls if model else 0, replayed=model.hits if model else 0)
        atomic_json(release / "summary.json", report)
        release.rename(output)
    return report
