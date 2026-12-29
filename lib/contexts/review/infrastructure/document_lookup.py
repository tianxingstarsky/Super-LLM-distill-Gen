"""Authenticate one already-recorded review lookup against the frozen document."""
from hashlib import sha256
import json
from pathlib import Path
import re

from ..domain.answer_delivery import review_document
from ..domain.reading_attribution import locate_retrieved_quote


def _search_receipts(history, digest):
    """A tool result must answer the reviewer's own document search in this scope."""
    pending, hits, keywords = {}, [], []
    for message in history:
        if message["role"] == "assistant":
            for call in message.get("tool_calls", ()):
                function = call["function"]
                if function["name"] == "search_source":
                    pending[call["id"]] = json.loads(function["arguments"])
        elif message["role"] == "tool" and message.get("tool_call_id") in pending:
            request = pending.pop(message["tool_call_id"])
            result = json.loads(message["content"])
            if (result.get("ok") is not True or result.get("source_sha256") != digest
                    or result.get("mode") != request.get("mode")):
                continue
            if request["mode"] == "rag":
                hits.extend(result.get("document_hits", ()))
            elif request["mode"] == "keyword" and request.get("query"):
                keywords.append(request["query"])
    return hits, keywords


def _lookup_quote(hits, anchor):
    """Recover the original punctuation and sentence breaks, preserving all lexical characters."""
    quote = locate_retrieved_quote(hits, anchor)
    if quote["ok"] and quote["text"] != anchor:
        return {"ok": False, "issue": "ambiguous_spacing"}
    if quote.get("issue") != "quote_not_found":
        return quote
    parts = re.split(r"(?<=[。！？；])(?=\S)", anchor)
    pattern = re.compile(r"(?:\r?\n)?".join(
        re.sub(r"(?<=[」』”])[，、]", "[，、]", re.escape(part)) for part in parts))
    matches = {m.group() for hit in hits for m in pattern.finditer(hit["text"])}
    if len(matches) == 1:
        return locate_retrieved_quote(hits, matches.pop())
    return {"ok": False, "issue": "ambiguous_quote"} if matches else quote


def _cited_line(row, focus, keywords):
    """Bind a labelled citation to a reviewer keyword and to the disputed turn's literal quotation."""
    match = re.fullmatch(r"[\u3400-\u9fff]+[：:](\*\*|)「([\u3400-\u9fff]+)：([^「」\r\n]+)」\1",
                         focus["anchor"])
    if not match or not keywords:
        return None
    _, title, body = match.groups()
    citation = f"「{title}：{body}」"
    turns = review_document(row["messages"])
    if (not 1 <= focus["turn"] <= len(turns)
            or "".join(turns[focus["turn"] - 1]["answer"].values()).count(citation) != 1
            or not any(query in body and any(c.isalnum() for c in query) for query in keywords)):
        return None
    # Only an entire independently located line is admissible. A draft line,
    # keyword, or another author's search result alone cannot serve as evidence.
    pattern = re.escape(body).replace("，", "[，。]")
    return re.compile(rf"^《{title}》{pattern}(?=\r?$)", re.M)


def _frozen_source(runtime, identity):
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
    return raw.decode("utf-8") if sha256(raw).hexdigest() == identity else None


def verified_review_passage(runtime, row, observed, evidence):
    """Resolve one reviewed citation in the frozen document without another model or a later turn."""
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
        hits, keywords = _search_receipts(details["document_tool_history"], digest)
        anchor = observed["focus"]["anchor"]
        quote = _lookup_quote(hits, anchor)
        if quote.get("issue") == "quote_not_found":
            pattern = _cited_line(row, observed["focus"], keywords)
            if pattern and (original := _frozen_source(runtime, identity)):
                match = pattern.search(original)
                if match and not pattern.search(original, match.end()):
                    return {"ok": True, "source_id": identity, "scope": "frozen_document_line",
                            "text": match.group(), "input_start": match.start(), "input_end": match.end()}
            return None
        if not quote["ok"] or quote["source_id"] != identity:
            return None
        anchor = quote["text"]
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
        original = _frozen_source(runtime, identity)
        if not original or original.count(text) != 1:
            return None
        start = original.index(text) + text.index(anchor)
        return {**quote, "input_start": start, "input_end": start + len(anchor),
                "hit_sha256": hit["text_sha256"]}
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError):
        return None
