"""SQLite FTS5/BM25 navigation over the task's authenticated source scope."""
from collections import OrderedDict
import re
import sqlite3
import threading

from lib.domain.knowledge import search_tokens
from lib.domain.source_line_ranges import source_lines
from ..domain.generation_sources import GenerationSources
from ..domain.reasoning_checklist import checklist_digest


_INDEXES = OrderedDict()
_LOCK = threading.RLock()
_PASSAGE_CHARS = 1400


def supplemental_source_lookup(material, selected):
    """Search only unprovided lines. Keep gaps separate so citations cannot span omissions."""
    material_id = material["material_id"]
    lines = source_lines(material["text"])
    spans = sorted((block["start_line"] - 1, block["end_line"]) for block in selected)
    extra, adjacent = [], []
    cursor = 0
    for start, end in [*spans, (len(lines), len(lines))]:
        text = "".join(lines[cursor:start])
        if text.strip():
            extra.append({"material_id": material_id, "start_line": cursor + 1, "text": text})
            # A long gap between two selections has two distinct nearby passages.
            offsets = [0] if cursor else []
            if start < len(lines) and (not offsets or len(text) > _PASSAGE_CHARS):
                offsets.append(max(0, len(text) - _PASSAGE_CHARS))
            adjacent.append(offsets)
        cursor = max(cursor, end)
    if not extra:
        return None
    sources = GenerationSources({"source_line_scope": "selected", "source": {"materials": extra}})

    def lookup(query: str) -> dict:
        if query.strip():
            locations = search_generation_sources(sources.passages, query, 3)
        else:
            locations = [{"source_id": passage["id"], "start": offset, "length": _PASSAGE_CHARS}
                         for passage, offsets in zip(sources.passages, adjacent) for offset in offsets][:3]
        return {**sources.search_receipt(locations), "material_id": material_id,
                "source_sha256": sources.binding}

    return lookup


def _query_terms(query):
    # Keep decimal numbers and hyphenated metric names intact. Splitting 44.4
    # into 44 and 4 retrieves unrelated figure numbers instead of the value.
    terms = []
    for phrase, term in re.findall(r'"([^"\n]+)"|([\w]+(?:[.-][\w]+)*)', query.casefold()):
        if phrase:
            terms.append(phrase)
        else:
            terms.extend(search_tokens(term) if re.search(r"[\u3400-\u9fff]", term) else [term])
    return list(dict.fromkeys(terms))[:64]


def search_generation_sources(passages, query, limit):
    tokens = _query_terms(query)
    if not tokens:
        return []
    # Scope/text/location all bind the index; a selected range never inherits a
    # larger source's cached results. FTS only ranks, it never edits quotations.
    identity = checklist_digest(passages)
    with _LOCK:
        if identity not in _INDEXES:
            database = sqlite3.connect(":memory:", check_same_thread=False)
            database.execute("CREATE VIRTUAL TABLE passages USING fts5(terms, source_id UNINDEXED, start UNINDEXED, length UNINDEXED, tokenize = \"unicode61 tokenchars '.-'\")")
            for passage in passages:
                text = passage["text"]
                for start in range(0, len(text), 1000):
                    end = min(start + _PASSAGE_CHARS, len(text))
                    chunk = text[start:end]
                    chinese = " ".join(token for token in search_tokens(chunk) if re.search(r"[\u3400-\u9fff]", token))
                    database.execute("INSERT INTO passages VALUES (?,?,?,?)",
                        (chunk + "\n" + chinese, passage["id"], start, end - start))
            _INDEXES[identity] = database
            while len(_INDEXES) > 4:
                _, old = _INDEXES.popitem(last=False)
                old.close()
        database = _INDEXES[identity]
        _INDEXES.move_to_end(identity)
        expression = " OR ".join('"' + t + '"' for t in tokens)
        matches = database.execute("SELECT source_id,start,length FROM passages WHERE passages MATCH ? ORDER BY bm25(passages),rowid LIMIT ?",
                                   (expression, limit)).fetchall()
    return [{"source_id": identity, "start": start, "length": length} for identity, start, length in matches]
