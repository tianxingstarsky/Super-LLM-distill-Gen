"""Resolve author-selected quotations against the learner's actual passage."""
from bisect import bisect_left, bisect_right
from operator import itemgetter
import re
from xml.sax.saxutils import unescape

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


def reading_tool(*, drafting, indexed=False, author_version=None, tool_text=None):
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
        if author_version in (4, 5, 6, 7):
            fields["reasoning"]["description"] = (
                "用 [S1] 引入整句，或用 [S1|逐字片段] 引入该句中唯一的连续原话，结合引文说明判断。")
            if author_version in (6, 7):
                description = "提交推导与答复，引句自动展开。读者看到的内容由这两个字段构成。"
            elif drafting:
                fields["challenge"] = {"type": "string", "description":
                    "仅用于定稿前试读。哪些拟写的断言在另一种同样符合原文的情形下会失效？无需额外假设时可留空。"}
            if author_version == 5:
                # Keep the tool declaration identical across the cached conversation.
                description = "用相同的三个字段提交草稿或定稿。是否已写入草稿由工具回执说明。"
                fields["challenge"] = {"type": "string", "description":
                    "不交付给读者。哪种符合原文的情形会使某个判断失效？定稿可写如何处理该疑点，无则留空。"}
    elif drafting:
        fields["quotes"] = {"type": "array", "items": {"type": "object",
                            "properties": {"start": text, "end": text}}}
        description = "提交推导和回答草稿。quotes 中的开头和结尾须能逐字定位。推导用 [[1]] 等引入原句。"
    else:
        description = "提交展开后的推导和答复。推导用 [[1]] 等引用已核实的原句。"
    if tool_text:
        description = tool_text["description"]
        for field in ("reasoning", "answer"):
            fields[field]["description"] = tool_text[field]
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "strict": True, "parameters": strict_tool_schema({"type": "object", "properties": fields})}}


class MissingReadingQuote(ValueError):
    """Keep the failed selection available to its author without guessing a replacement."""

    def __init__(self, phrase):
        super().__init__("reading_missing_anchor")
        self.marker = f"<q>{phrase}</q>"


class ReadingQuoteConflict(ValueError):
    """An inline quote has multiple locations. Only the author can select one."""

    def __init__(self, marker, alternatives):
        super().__init__("reading_ambiguous_anchor")
        self.marker = marker
        self.alternatives = alternatives


class UnmarkedReadingDraft(ValueError):
    """A complete pair of working notes can request a lookup, never stand in for a cited final."""

    def __init__(self, notes):
        super().__init__("reading_unreferenced_reasoning")
        self.notes = notes


def _unique_context(passage, line, pos, phrase):
    end = pos + len(phrase)
    for width in (24, 64):
        left, right = max(line["start"], pos - width), min(line["end"], end + width)
        before, after = passage[left:pos], passage[end:right]
        if left > line["start"] and " " in before.rstrip():
            before = before.partition(" ")[2]
        if right < line["end"] and " " in after.lstrip():
            after = after.rpartition(" ")[0]
        before, after = before.lstrip(), after.rstrip()
        for text in (before + phrase, phrase + after, before + phrase + after):
            if text == phrase or "<q>" in text or "</q>" in text:
                continue
            # find/rfind also detect overlapping occurrences.
            if passage.find(text) == passage.rfind(text):
                return text


def _quote_alternatives(passage, catalog, phrase):
    """Offer bounded verbatim context, including for repeated words in the same sentence."""
    alternatives = []
    if len(phrase) > 256:
        return alternatives
    # Limit full-passage uniqueness checks even for a single frequently used word.
    remaining = 8
    for line in catalog:
        cursor = line["start"]
        while (pos := passage.find(phrase, cursor, line["end"])) >= 0:
            context = _unique_context(passage, line, pos, phrase)
            if context and context not in alternatives:
                alternatives.append(context)
            remaining -= 1
            if not remaining or len(alternatives) == 4:
                return alternatives
            cursor = pos + 1
    return alternatives


def _locate(passage, anchor, *, catalog=None):
    start, end = anchor["start"], anchor["end"]
    if not start.strip() or end and not end.strip():
        raise ValueError("reading_empty_anchor")
    left = passage.find(start)
    if left < 0:
        raise MissingReadingQuote(start)
    if passage.find(start, left + 1) >= 0:
        if catalog is not None:
            raise ReadingQuoteConflict(f"<q>{start}</q>", _quote_alternatives(passage, catalog, start))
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


def _expand_indexed(body, resolve, *, phrases=False, literal_brackets=False):
    """A source tag may introduce an exact quotation already typed by the author."""
    pieces, cursor = [], 0
    pattern = r"\[S([0-9][^\[\]\n]*)\]"
    if literal_brackets:
        # Token names and bibliography entries can be part of the original.
        # The two alternatives are disjoint. A nested source instruction is never a literal.
        pattern = r"\[S([0-9](?:[^\[\]\n]|\[(?!S[0-9])[^\[\]\n]*\])*)\]"
    if phrases:
        # An unclosed or nested phrase must not leave a literal control tag in the text.
        pattern += r"|\[S[0-9]+\|"
    for marker in re.finditer(pattern, body):
        if marker.start() < cursor:
            continue
        if marker[1] is None:
            raise ValueError("reading_invalid_reference")
        pieces.append(body[cursor:marker.start()])
        original = resolve(marker)
        cursor = marker.end()
        if "|" in marker[1]:
            # A word or even a single digit can legitimately begin the next clause.
            pieces.append(original)
            continue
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


def _quote_index(ref, quotes):
    if not re.fullmatch(r"[0-9]+", ref):
        raise ValueError("reading_invalid_reference")
    index = int(ref)
    if not 1 <= index <= len(quotes):
        raise ValueError("reading_unknown_quote")
    return index


_QUOTES = str.maketrans("“”‘’", "\"\"''")


class ReadingPhraseError(ValueError):
    """Return the exact source sentence to the author without guessing the span."""

    def __init__(self, marker, index, original):
        super().__init__("reading_phrase_not_unique")
        self.marker = marker
        self.sentence = f"[S{index}]"
        self.original = original


def _selection(marker, quotes, excerpts, *, typography=False):
    """A phrase belongs to exactly one position within the selected sentence."""
    ref, separator, phrase = marker[1].partition("|")
    if not separator or excerpts is None:
        index = _quote_index(marker[1], quotes)
        return index, quotes[index - 1]["text"]
    index = _quote_index(ref, quotes)
    source = quotes[index - 1]
    line = source["text"]
    if typography and phrase not in line:
        # Only straight/curly quote variants preserve 1:1 offsets. An editorial
        # ellipsis can flank an excerpt; it never joins non-contiguous words.
        line, phrase = line.translate(_QUOTES), phrase.translate(_QUOTES)
        if phrase not in line:
            phrase = re.sub(r"^(?:\.\.\.|…)\s*|\s*(?:\.\.\.|…)$", "", phrase)
    pos = line.find(phrase)
    if not phrase.strip() or pos == -1 or line.find(phrase, pos + 1) != -1:
        raise ReadingPhraseError(marker[0], index, source["text"])
    start = source["start"] + pos
    original = source["text"][pos:pos + len(phrase)]
    excerpts[marker[0]] = {"start": start, "end": start + len(original), "text": original}
    return index, original


def _source_spelling(phrase, passage):
    """Resolve one XML layer and 1:1 quote glyphs, always emitting the actual source spelling."""
    if phrase in passage:
        return phrase
    decoded = unescape(phrase, {"&quot;": '"', "&apos;": "'"})
    if decoded in passage:
        return decoded
    plain = decoded.translate(_QUOTES)
    if '"' not in plain and "'" not in plain:
        return decoded
    normalized = passage.translate(_QUOTES)
    start = normalized.find(plain)
    if start < 0:
        return decoded
    if normalized.find(plain, start + 1) >= 0:
        raise ReadingQuoteConflict(f"<q>{phrase}</q>", [])
    return passage[start:start + len(plain)]


def _restore_line_breaks(phrase, passage, *, wrapped_words=False):
    """Resolve an unwrapped PDF quote to an exact range, never a rewritten string."""
    if phrase in passage or "\n" not in passage:
        return phrase
    # A PDF line may end in either an inserted hyphen (cor-\npus) or the
    # original one (pre-\ntraining). Both matches emit the original bytes.
    if wrapped_words and re.search(r"[a-zA-Z]-\r?\n[a-zA-Z]", passage):
        parts = []
        for i, char in enumerate(phrase):
            if i and char.isascii() and char.isalpha():
                prev = phrase[i - 1]
                if prev.isascii() and prev.isalpha():
                    parts.append(r"(?:-\r?\n)?")
                elif prev == "-" and i >= 2 and phrase[i - 2].isalpha():
                    parts.append(r"(?:\r?\n)?")
            parts.append(r"(?: |\r?\n)" if char == " " else re.escape(char))
        pattern = re.compile("".join(parts))
    else:
        pattern = re.compile(r"(?: |\r?\n)".join(re.escape(word) for word in phrase.split(" ")))
    match = pattern.search(passage)
    if not match:
        return phrase
    if pattern.search(passage, match.start() + 1):
        raise ReadingQuoteConflict(f"<q>{phrase}</q>", [])
    return match.group()


def _quoted_integer(passage, phrase, evidence):
    """Confirm a repeated digit string only as a unique whole value in a row already quoted."""
    if not phrase.isdecimal():
        return None
    matches = re.finditer(r"(?<!\d)" + re.escape(phrase) + r"(?!\d)", passage)
    match = next(matches, None)
    if not match or next(matches, None):
        return None
    left, right = match.span()
    row_start = passage.rfind("\n", 0, left) + 1
    row_end = passage.find("\n", right)
    row_end = len(passage) if row_end == -1 else row_end
    before, after = passage[row_start:left].strip(), passage[right:row_end].strip()
    if (before and not before.endswith("|")) or (after and not after.startswith("|")):
        return None
    if (before or after) and any(s["start"] <= left and right <= s["end"] for s in evidence):
        return {"start": left, "end": right, "text": phrase}
    return None


def _one_wrapped_sentence(passage, fragments):
    """Recheck a potential PDF wrap without changing the catalog or the located span."""
    # The index segments each physical line separately. Rejoin only line boundaries,
    # leaving intra-line sentence boundaries and tabular alignment intact.
    if any(passage[a["end"]:b["start"]] not in ("\n", "\r\n")
           for a, b in zip(fragments, fragments[1:])):
        return False
    surrounding = passage[fragments[0]["start"]:fragments[-1]["end"]]
    if re.search(r"\t| {2,}", surrounding):
        return False
    prose = " ".join(surrounding.splitlines())
    return [part.strip() for part in _source_fragments(prose, "pysbd-0.3.4") if part.strip()] == [prose]


def _expand_quotes(body, passage, catalog, mentions, excerpts, *, quote_version=1):
    """Expand unnumbered quotes from the reader's text without exposing the sentence index."""
    pieces, cursor, opening = [], 0, None
    for tag in re.finditer(r"</?q>", body):
        if tag[0] == "<q>" and opening is None:
            opening = tag
            continue
        if tag[0] != "</q>" or opening is None:
            raise ValueError("reading_invalid_reference")
        phrase = body[opening.end():tag.start()]
        if quote_version >= 2:
            phrase = _source_spelling(phrase, passage)
        if quote_version >= 4:
            phrase = _restore_line_breaks(phrase, passage, wrapped_words=quote_version >= 5)
        try:
            span = _locate(passage, {"start": phrase, "end": ""}, catalog=catalog)
        except ReadingQuoteConflict:
            span = _quoted_integer(passage, phrase, excerpts.values()) if quote_version >= 3 else None
            if not span:
                raise
        # _locate already authenticated one unique, verbatim range inside a
        # paragraph. The sentence index partitions that range for lookup only.
        first = bisect_right(catalog, span["start"], key=itemgetter("end"))
        stop = bisect_left(catalog, span["end"], key=itemgetter("start"))
        if (first >= stop or span["start"] < catalog[first]["start"]
                or span["end"] > catalog[stop - 1]["end"]):
            raise ValueError("reading_split_quote")
        if stop - first > 1:
            complete = span["start"] == catalog[first]["start"] and span["end"] == catalog[stop - 1]["end"]
            if quote_version < 2 or not complete and (
                    quote_version < 5 or not _one_wrapped_sentence(passage, catalog[first:stop])):
                raise ValueError("reading_split_quote")
        mentions.extend(range(first + 1, stop + 1))
        excerpts[body[opening.start():tag.end()]] = span
        pieces.extend([body[cursor:opening.start()], span["text"]])
        cursor, opening = tag.end(), None
    if opening is not None:
        raise ValueError("reading_invalid_reference")
    return "".join([*pieces, body[cursor:]])


def reading_replacement(text, passage, composition):
    """A returning author can use the same source IDs as the initial submission."""
    literal = composition.get("inline_quotes") == 1
    if not any(tag in text for tag in (("<q>", "</q>") if literal else ("[S",))):
        return text
    if dialogue_digest(passage) != composition["source_sha256"]:
        raise ValueError("reading_source_changed")
    _, quotes = index_passage(passage, segmenter=composition.get("segmenter"))
    if composition.get("catalog_sha256") and dialogue_digest(quotes) != composition["catalog_sha256"]:
        raise ValueError("reading_catalog_changed")
    if literal:
        return _expand_quotes(text, passage, quotes, [], {}, quote_version=composition.get("quote_version", 1))
    excerpts = {} if composition.get("author_version") in (4, 5, 6, 7) else None
    typography = composition.get("author_version") in (5, 6, 7)
    return _expand_indexed(text, lambda match: _selection(match, quotes, excerpts, typography=typography)[1],
                           phrases=excerpts is not None, literal_brackets=composition.get("literal_brackets") == 1)


def compose_passages(reply, tool, passage, quotes=None, *, indexed=False, placements=None, excerpts=None,
                     typography=False, literal_brackets=False, inline_quotes=False, quote_version=1):
    """Substitute only registered references, once, without reparsing the original words."""
    fn = tool["function"]
    submission = read_edit_tool(reply, fn["name"], fn["parameters"])
    return render_passages(submission, passage, quotes, indexed=indexed, placements=placements, excerpts=excerpts,
                           typography=typography, literal_brackets=literal_brackets, inline_quotes=inline_quotes,
                           quote_version=quote_version)


def render_passages(submission, passage, quotes=None, *, indexed=False, placements=None, excerpts=None,
                    typography=False, literal_brackets=False, inline_quotes=False, quote_version=1):
    """Use identical quotation and channel checks for full submissions and assembled edits."""
    if quotes is None:
        quotes = [_locate(passage, anchor) for anchor in submission["quotes"]]
    mentions = {"reasoning": [], "answer": []}

    def insert(match):
        index, original = _selection(match, quotes, excerpts, typography=typography)
        mentions[field].append(index)
        if placements is not None:
            placements.setdefault(field, {}).setdefault(match[0], []).append(_placement(match))
        return original

    composed = {}
    for field in mentions:
        body = submission[field].strip()
        if not body:
            raise ValueError("reading_missing_channel")
        if inline_quotes:
            composed[field] = _expand_quotes(body, passage, quotes, mentions[field], excerpts,
                                             quote_version=quote_version)
            continue
        # Scoped references do not consume bare numbers in arrays or bibliographies.
        composed[field] = (_expand_indexed(body, insert, phrases=excerpts is not None,
                                           literal_brackets=literal_brackets) if indexed
                           else re.sub(r"\[\[([0-9]+)\]\]", insert, body))
    if not mentions["reasoning"]:
        if inline_quotes and not mentions["answer"]:
            raise UnmarkedReadingDraft(composed)
        raise ValueError("reading_unreferenced_reasoning")
    if "challenge" in submission:
        composed["challenge"] = submission["challenge"]
    return composed, quotes, mentions
