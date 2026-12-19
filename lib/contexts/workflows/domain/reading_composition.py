"""Resolve author-selected quotations against the learner's actual passage."""
import re

from lib.contexts.review.contracts import review_fragments

from .authored_submission import strict_tool_schema
from .dialogue import dialogue_digest
from .knowledge_reasoning_editor import read_edit_tool


def _source_fragments(passage, segmenter):
    if segmenter is None:
        yield from review_fragments(passage)
        return
    if segmenter != "pysbd-0.3.4":
        raise ValueError("reading_segmenter_unsupported")
    import pysbd

    # Preserve source lines, including indentation. pySBD handles abbreviations such as
    # "vs." inside an English sentence. It may skip text in non-prose input.
    detector = pysbd.Segmenter(language="en", clean=False)
    for line in passage.splitlines(keepends=True):
        if "." not in line or not line.strip():
            yield from review_fragments(line)
            continue
        sentences = detector.segment(line)
        prefix = line[:len(line) - len(line.lstrip())]
        if prefix + "".join(sentences) == line:
            yield prefix
            yield from sentences
        else:
            # Keep the entire original if the model-facing index would lose any characters.
            yield from review_fragments(line)


def index_passage(passage, *, segmenter=None):
    """Select by position, even if the same sentence occurs more than once."""
    offset, numbered, catalog = 0, [], []
    for part in _source_fragments(passage, segmenter):
        if quote := part.strip():
            start = offset + len(part) - len(part.lstrip())
            catalog.append({"start": start, "end": start + len(quote), "text": quote})
            numbered.append(f"[S{len(catalog)}] {quote}")
        offset += len(part)
    return "\n".join(numbered), catalog


def _placement(match):
    """Preview the insertion site, not another copy of a potentially very long quote."""
    text, start, end = match.string, match.start(), match.end()
    before = text[max(0, start - 36):start].rsplit("\n", 1)[-1]
    after = text[end:end + 36].split("\n", 1)[0]
    return before + match[0] + after


def reading_tool(*, drafting, indexed=False):
    text = {"type": "string"}
    fields = {"reasoning": text, "answer": text}
    name = "draft_reading" if drafting else "finish_reading"
    if indexed:
        # Both submissions share one schema. The saved draft determines the phase.
        name = "write_reading"
        fields["reasoning"] = {"type": "string", "description":
            "完整推导正文。用 [S1] 这样的标记嵌入原句，结合原话解释判断。"}
        fields["answer"] = {"type": "string", "description": "对用户的直接回复。"}
        description = "提交推导和答复草稿。" if drafting else "提交展开后的完整推导和正式答复。"
    elif drafting:
        fields["quotes"] = {"type": "array", "items": {"type": "object",
                            "properties": {"start": text, "end": text}}}
        description = "提交推导和回答草稿。quotes 中的开头和结尾须能逐字定位。推导用 [[1]] 等引入原句。"
    else:
        description = "提交展开后的推导和答复。推导用 [[1]] 等引用已核实的原句。"
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "strict": True, "parameters": strict_tool_schema({"type": "object", "properties": fields})}}


def _locate(passage, anchor):
    start, end = anchor["start"], anchor["end"]
    if not start.strip() or end and not end.strip():
        raise ValueError("reading_empty_anchor")
    left = passage.find(start)
    if left < 0:
        raise ValueError("reading_missing_anchor")
    if passage.find(start, left + 1) >= 0:
        raise ValueError("reading_ambiguous_anchor")
    right = left + len(start)
    if end and not start.endswith(end):
        close = passage.find(end, right)
        if close < 0:
            raise ValueError("reading_missing_end")
        right = close + len(end)
        boundary = re.search(r"\r?\n[ \t]*\r?\n", passage[right:])
        if passage.find(end, close + 1, right + boundary.start() if boundary else len(passage)) >= 0:
            raise ValueError("reading_ambiguous_end")
    original = passage[left:right]
    if re.search(r"\r?\n[ \t]*\r?\n", original):
        raise ValueError("reading_split_quote")
    return {"start": left, "end": right, "text": original}


def _expand_indexed(body, resolve):
    """A source tag may introduce an exact quotation already typed by the author."""
    pieces, cursor = [], 0
    for marker in re.finditer(r"\[S([0-9][^\[\]\n]*)\]", body):
        if marker.start() < cursor:
            continue
        pieces.append(body[cursor:marker.start()])
        original = resolve(marker)
        cursor = marker.end()
        start = cursor
        while start < len(body) and body[start] in " \t":
            start += 1
        # Consume only a full verbatim echo, preserving any surrounding quotation marks.
        # Advance past the source itself so a literal [S1] in it stays literal.
        if body.startswith(original, start):
            cursor = start + len(original)
        elif start < len(body) and body[start] in "\"'“‘「『" and body.startswith(original, start + 1):
            pieces.append(body[start])
            cursor = start + 1 + len(original)
        pieces.append(original)
    pieces.append(body[cursor:])
    return "".join(pieces)


def _quote_index(match, quotes):
    if not re.fullmatch(r"[0-9]+", match[1]):
        raise ValueError("reading_invalid_reference")
    index = int(match[1])
    if not 1 <= index <= len(quotes):
        raise ValueError("reading_unknown_quote")
    return index


def reading_replacement(text, passage, composition):
    """A returning author can use the same source IDs as the initial submission."""
    if "[S" not in text:
        return text
    if dialogue_digest(passage) != composition["source_sha256"]:
        raise ValueError("reading_source_changed")
    _, quotes = index_passage(passage, segmenter=composition.get("segmenter"))
    if composition.get("catalog_sha256") and dialogue_digest(quotes) != composition["catalog_sha256"]:
        raise ValueError("reading_catalog_changed")
    return _expand_indexed(text, lambda match: quotes[_quote_index(match, quotes) - 1]["text"])


def compose_passages(reply, tool, passage, quotes=None, *, indexed=False, placements=None):
    """Substitute only registered references, once, without reparsing the original words."""
    fn = tool["function"]
    submission = read_edit_tool(reply, fn["name"], fn["parameters"])
    if quotes is None:
        quotes = [_locate(passage, anchor) for anchor in submission["quotes"]]
    mentions = {"reasoning": [], "answer": []}

    def insert(match):
        index = _quote_index(match, quotes)
        mentions[field].append(index)
        if placements is not None:
            placements.setdefault(field, {}).setdefault(f"[S{index}]", []).append(_placement(match))
        return quotes[index - 1]["text"]

    composed = {}
    for field in mentions:
        body = submission[field].strip()
        if not body:
            raise ValueError("reading_missing_channel")
        # Scoped references do not consume bare numbers in arrays or bibliographies.
        composed[field] = (_expand_indexed(body, insert) if indexed
                           else re.sub(r"\[\[([0-9]+)\]\]", insert, body))
    if not mentions["reasoning"]:
        raise ValueError("reading_unreferenced_reasoning")
    return composed, quotes, mentions
