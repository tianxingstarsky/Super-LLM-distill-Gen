"""Optional local passage encoder using the model already installed for ReasoningBank."""

from __future__ import annotations

import logging
import os
import re
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from threading import Lock, RLock

import numpy as np

from .reasoning_bank import DEFAULT_EMBEDDING_MODEL

_LOAD_LOCK = Lock()
_BATCH_SIZE = 16
_WINDOW = 120  # MiniLM accepts 128 tokens including the two special tokens.
_OVERLAP = 16
_BREAK = re.compile(r"[。！？；\r\n]|[.!?;](?=\s)")
_WORD_BREAK = re.compile(r"[\s。！？；，、]")


class _DocumentEmbedder:
    def __init__(self, model, revision):
        self.identity = (
            f"fastembed:{version('fastembed')}:{DEFAULT_EMBEDDING_MODEL}@{revision}"
            f":mean-l2:sentence-v1:{_WINDOW}:{_OVERLAP}"
        )
        self._model = model
        self._lock = RLock()

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors = np.empty((len(texts), self._model.embedding_size), dtype=np.float32)
        for index in range(0, len(texts), _BATCH_SIZE):
            batch = texts[index : index + _BATCH_SIZE]
            with self._lock:
                block = np.stack(list(self._model.embed(batch, batch_size=_BATCH_SIZE)))
            norms = np.linalg.norm(block, axis=1, keepdims=True)
            if not np.isfinite(norms).all() or np.any(norms == 0):
                raise ValueError("invalid_document_embedding")
            vectors[index : index + len(batch)] = block / norms
        return vectors

    @lru_cache(maxsize=64)
    def _short_query(self, text):
        return self.embed([text])[0]

    def query(self, text: str) -> np.ndarray:
        # Never retain whole pages as keys when a question includes a long excerpt.
        if len(text) > 1024:
            return self.embed([text])[0]
        with self._lock:
            return self._short_query(text).copy()

    def offsets(self, text):
        with self._lock:
            return self._model.model.tokenizer.encode(text, add_special_tokens=False).offsets


@lru_cache(maxsize=1)
def _load(cache):
    try:
        from fastembed import TextEmbedding
        from huggingface_hub import try_to_load_from_cache

        spec = next(m for m in TextEmbedding.list_supported_models() if m["model"] == DEFAULT_EMBEDDING_MODEL)
        file = try_to_load_from_cache(spec["sources"]["hf"], spec["model_file"], cache_dir=cache)
        if not isinstance(file, str):
            return None
        snapshot = Path(file).parent
        model = TextEmbedding(
            model_name=DEFAULT_EMBEDDING_MODEL,
            cache_dir=str(cache),
            specific_model_path=str(snapshot),
            local_files_only=True,
            threads=2,
            providers=["CPUExecutionProvider"],
        )
        return _DocumentEmbedder(model, snapshot.name)
    except ImportError:
        return None
    except Exception:
        # A corrupt or incompatible optional ONNX runtime cannot prevent lexical retrieval.
        logging.getLogger(__name__).warning("Local document encoder unavailable", exc_info=True)
        return None


def get_embedder() -> _DocumentEmbedder | None:
    if os.getenv("SHUJIAN_DOCUMENT_EMBEDDINGS", "").strip().lower() in {"off", "false", "0"}:
        return None
    cache = Path.home() / ".shujian-cube" / "cache" / "reasoning-bank"
    if not cache.is_dir():
        return None
    with _LOAD_LOCK:
        return _load(cache)


def resolve_encoder(*, required=False, identity=None):
    """Never mix snapshots or claim a lexical search satisfies a dense-only run."""
    encoder = get_embedder()
    if identity is not None and encoder is not None and encoder.identity != identity:
        encoder = None
    if required and encoder is None:
        raise ValueError("document_embeddings_unavailable")
    return encoder


def passages(text: str):
    """Yield overlapping half-open Python character offsets into the untouched source."""
    encoder = get_embedder()
    if encoder is None:
        raise RuntimeError("document_embeddings_unavailable")
    start = 0
    while start < len(text):
        # Bound work on unbroken text. Re-tokenize at each start because a token
        # at the beginning of a string can differ from one inside a sentence.
        block = text[start : start + 1024]
        offsets = encoder.offsets(block)
        if len(offsets) <= _WINDOW and start + len(block) == len(text):
            yield start, len(text)
            break
        end = offsets[_WINDOW - 1][1] if len(offsets) > _WINDOW else len(block)
        # Prefer a complete sentence, then a word boundary, to splitting a word.
        floor = end * 2 // 3
        boundaries = [match.end() for match in _BREAK.finditer(block, floor, end)]
        if boundaries:
            end = boundaries[-1]
        elif (space := block.rfind(" ", floor, end)) >= 0:
            end = space + 1
        yield start, start + end
        visible = [left for left, right in offsets if right <= end]
        jump = visible[-_OVERLAP] if len(visible) > _OVERLAP else end
        if len(visible) >= 2 * _OVERLAP:
            # Avoid starting inside a word when the tokenizer breaks it into subwords.
            tolerance = _OVERLAP // 2
            breaks = _WORD_BREAK.finditer(
                block, visible[-_OVERLAP - tolerance], visible[-_OVERLAP + tolerance]
            )
            jump = min((m.end() for m in breaks), key=lambda i: abs(i - jump), default=jump)
        start += jump or end
