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
from lib.prompts.open_qa import OPEN_QA_VERSION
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
        body = self.endpoint.payload(messages, None)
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
            content = _checked_content(receipt["response"], self.endpoint.model)
        else:
            if self.offline:
                raise FileNotFoundError(f"Offline run needs missing receipt {key}")
            started = monotonic()
            response = self.endpoint.request(body)
            self.calls += 1
            content = _checked_content(response, self.endpoint.model)
            receipt = dict(key=key, request=body, response=response, version=version,
                           digest=_digest(response), seconds=monotonic() - started)
            atomic_json(path, receipt)
        return content, key, cached


def _checked_content(response, model):
    choice = response["choices"][0]
    if choice["finish_reason"] != "stop" or response.get("model") != model:
        raise ValueError("Incomplete open conversation response or unexpected model")
    content = choice["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Missing open conversation text")
    return content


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
        report.update(version=f"open-qa/{OPEN_QA_VERSION}" if fresh else VERSION,
                      model=model.endpoint.model if model else None,
                      calls=model.calls if model else 0, replayed=model.hits if model else 0)
        atomic_json(release / "summary.json", report)
        release.rename(output)
    return report
