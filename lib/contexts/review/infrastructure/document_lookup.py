"""Authenticate one already-recorded review lookup against the frozen document."""
from hashlib import sha256
import json
from pathlib import Path

from ..domain.reading_attribution import locate_retrieved_quote


def _search_hits(history, digest):
    """A tool result must answer the reviewer's own document search in this scope."""
    pending = set()
    for message in history:
        if message["role"] == "assistant":
            for call in message.get("tool_calls", ()):
                function = call["function"]
                if (function["name"] == "search_source"
                        and json.loads(function["arguments"]).get("mode") == "rag"):
                    pending.add(call["id"])
        elif message["role"] == "tool" and message.get("tool_call_id") in pending:
            pending.remove(message["tool_call_id"])
            result = json.loads(message["content"])
            if result.get("ok") is True and result.get("mode") == "rag" and result.get("source_sha256") == digest:
                yield from result.get("document_hits", ())


def verified_review_passage(runtime, row, observed, evidence):
    """Do not expand a reading excerpt, search again, or copy any subsequent dialogue."""
    details = observed.get("response_details") or {}
    access = details.get("source_access") or {}
    unit = row.get("source_context") or {}
    location = unit.get("source_location") or {}
    identity = row.get("source_id")
    if (not identity or unit.get("source_id") != identity or unit.get("kind") != "document"
            or (row.get("qa_contract") or {}).get("learning_goal") != "knowledge_application"
            or access.get("scope") != "focus" or access.get("document") != identity
            or access.get("location") != location or location.get("record") != "document"
            or not evidence or evidence.get("source_kind") != "document" or evidence.get("source_id") != identity
            or any((s.get("provided_source_context") or {}).get("scope") != "selected_lines"
                   for s in row.get("turn_reviews") or [row])):
        return None
    digest = sha256(evidence["teacher_evidence"].encode()).hexdigest()
    if access.get("source_sha256") != digest:
        return None
    try:
        hits = list(_search_hits(details["document_tool_history"], digest))
        anchor = observed["focus"]["anchor"]
        quote = locate_retrieved_quote(hits, anchor)
        if not quote["ok"] or quote["text"] != anchor or quote["source_id"] != identity:
            return None
        hit = next(h for h in hits if h.get("unit_id") == quote.get("unit_id") and anchor in h["text"])
        text = hit["text"]
        if (not hit.get("unit_id") or hit["source_id"] != identity
                or hit["source_location"].get("record") != location["record"]
                or hit["source_location"].get("file") != location.get("file")
                or hit["text_sha256"] != sha256(text.encode()).hexdigest()
                or hit["start"] < 0 or hit["end"] != hit["start"] + len(text)):
            return None
        # Only plain-text inputs have an unambiguous original byte stream.
        # Verify the whole returned hit, then pass on just the exact citation.
        source = next(s for s in runtime.recipe["sources"] if s["sha256"] == identity)
        filename = source["file"]
        if (source.get("kind") == "document_collection" or Path(filename).name != filename
                or Path(filename).suffix.lower() not in {".txt", ".md"}):
            return None
        path = runtime.path / "inputs" / filename
        if (path.parent.is_symlink() or path.is_symlink() or not path.is_file()
                or ("bytes" in source and path.stat().st_size != source["bytes"])):
            return None
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != identity:
            return None
        original = raw.decode("utf-8")
        if original.count(text) != 1:
            return None
        start = original.index(text) + text.index(anchor)
        return {**quote, "input_start": start, "input_end": start + len(anchor),
                "hit_sha256": hit["text_sha256"]}
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError):
        return None
