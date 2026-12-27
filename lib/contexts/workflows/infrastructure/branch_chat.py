"""Optional loopback-only author for text SFT extensions. No hidden remote fallback."""

import json
import re
from hashlib import sha256
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from lib.io_utils import atomic_json


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _messages(data, turns):
    if not isinstance(data, dict) or set(data) != {f"{k}{i + 1}" for i in range(turns) for k in "qa"}:
        raise ValueError("branch_incomplete_dialogue")
    messages = []
    for i in range(1, turns + 1):
        for key, role in (("q", "user"), ("a", "assistant")):
            text = data[key + str(i)]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("branch_empty_utterance")
            messages.append({"role": role, "content": text.strip()})
    return messages


def parse_dialogue(raw):
    """Numbers are presentation hints. Actual alternating speakers delimit turns."""
    pieces = re.split(r"(?im)^[ \t]*\**([qa])\d+\**[ \t]*[:：]\**[ \t]*", raw)
    roles = "".join(pieces[1::2]).lower()
    if not re.fullmatch(r"(?:qa){2,10}", roles):
        raise ValueError("branch_incomplete_dialogue")
    data = {
        f"{role}{i // 2 + 1}": text for i, (role, text) in enumerate(zip(roles, pieces[2::2], strict=True))
    }
    _messages(data, len(data) // 2)
    return data


def validate_endpoint(endpoint):
    try:
        url = urlsplit(endpoint)
        port = url.port
    except ValueError:
        raise ValueError("branch_local_endpoint_required") from None
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "::1"}
        or url.path.rstrip("/") != "/v1"
        or url.username is not None
        or url.query
        or url.fragment
        or port == 0
    ):
        raise ValueError("branch_local_endpoint_required")


class LocalBranchChat:
    def __init__(self, directory: Path, endpoint: str, model: str):
        validate_endpoint(endpoint)
        self.endpoint, self.model = endpoint, model
        self.directory, self.client = directory, None
        self.directory.mkdir(exist_ok=True, parents=True)

    def __call__(self, task, system, prompt, turns):
        for attempt in range(3):
            try:
                return self._dialogue(task, system, prompt, turns)
            except ValueError as exc:
                if str(exc) not in ("branch_incomplete_dialogue", "branch_empty_utterance") or attempt == 2:
                    raise

    def _dialogue(self, task, system, prompt, turns):
        if not 2 <= turns <= 10:
            raise ValueError("branch_invalid_turn_count")
        labels = [f"{k}{i + 1}" for i in range(turns) for k in "qa"]
        task_format = "\n按以下次序写完对话，每条各占一行，以最后一个回答收尾。\n" + "\n".join(
            k + "：…" for k in labels
        )
        request = self._request(system + task_format, prompt)
        identity = digest([self.endpoint, task, request])
        data = self._cached(identity)
        if data is not None:
            return _messages(data, len(data) // 2)
        # Resume after a parser upgrade without buying a second response.
        for item in sorted(self.directory.glob(identity + "-*.invalid")):
            try:
                raw = json.loads(item.read_text(encoding="utf-8"))["text"]
                if item.stem != f"{identity}-{digest(raw)}":
                    continue
                data = parse_dialogue(raw)
            except (KeyError, ValueError):
                continue
            self._save(task, identity, data)
            return _messages(data, len(data) // 2)
        raw = self._stream(task, request, identity)
        try:
            data = parse_dialogue(raw)
        except ValueError:
            atomic_json(self.directory / f"{identity}-{digest(raw)}.invalid", {"task": task, "text": raw})
            raise
        self._save(task, identity, data)
        return _messages(data, len(data) // 2)

    def text(self, task: str, system: str, prompt: str) -> str:
        """For a branch that needs free text, e.g. questions with verbatim answers."""
        request = self._request(system, prompt)
        identity = digest(["text", self.endpoint, task, request])
        data = self._cached(identity)
        if data is None:
            data = self._stream(task, request, identity).strip()
            if not data:
                raise ValueError("branch_empty_utterance")
            self._save(task, identity, data)
        return data

    def _request(self, system, prompt):
        return dict(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            temperature=0.8,
            top_p=0.95,
            max_tokens=32768,
            stream=True,
            stream_options={"include_usage": True},
            extra_body={"chat_template_kwargs": {"enable_thinking": False}, "repeat_penalty": 1.05},
        )

    def _cached(self, identity):
        target = self.directory / (identity + ".json")
        if target.is_file():
            cached = json.loads(target.read_text(encoding="utf-8"))
            if cached["checksum"] != digest([identity, cached["data"]]):
                raise ValueError("branch_checkpoint_changed")
            return cached["data"]

    def _save(self, task, identity, data):
        atomic_json(
            self.directory / (identity + ".json"),
            {"task": task, "data": data, "checksum": digest([identity, data])},
        )

    def _stream(self, task, request, identity):
        if self.client is None:
            import httpx
            from openai import OpenAI

            self.client = OpenAI(
                base_url=self.endpoint,
                api_key="local",
                timeout=600,
                max_retries=0,
                http_client=httpx.Client(trust_env=False, follow_redirects=False, timeout=600),
            )
            if self.model not in {m.id for m in self.client.models.list().data}:
                raise ValueError("branch_local_model_unavailable")
        started = monotonic()
        usage, parts, finish = {}, [], None
        with (self.directory / "current.txt").open("w", encoding="utf-8") as live:
            live.write(task + "\n")
            live.flush()
            with self.client.chat.completions.create(**request) as stream:
                for chunk in stream:
                    if chunk.usage is not None:
                        usage = chunk.usage.model_dump(exclude_none=True)
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish = choice.finish_reason or finish
                    if choice.delta.content:
                        parts.append(choice.delta.content)
                        live.write(choice.delta.content)
                        live.flush()
        elapsed = round(monotonic() - started, 3)
        with (self.directory / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {
                        "task": task,
                        "id": identity,
                        "model": self.model,
                        "seconds": elapsed,
                        "usage": usage,
                        "finish": finish,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        if finish != "stop":
            raise ValueError("branch_response_incomplete")
        return "".join(parts)

    def close(self):
        if self.client:
            self.client.close()
