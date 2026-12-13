"""Source checks for a reviewer comparing an authored solution with the original question."""
import re
from enum import IntEnum


def marked_passages(draft):
    """Index original paragraphs, including the context around a highlighted term."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(draft)
    # Source maps count CRLF as one break. Never reconstruct text from rendered tokens.
    lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)", draft)
    passages = {}
    for parent, block in zip(tokens, tokens[1:]):
        if parent.type != "paragraph_open" or block.type != "inline" or not block.map:
            continue
        if any(t.type in ("code_inline", "strong_open", "em_open") for t in block.children):
            start, end = block.map
            passages[str(start + 1)] = "".join(lines[start:end]).rstrip("\r\n")
    return passages


class CitationFormat(IntEnum):
    """Each new reader can still resolve citations produced by earlier reviewers."""
    QUOTES = 0
    LINE_IDS = 1
    LABELED_IDS = 2
    RANGES = 3
    NORMALIZED_LABELS = 4


def question_symbols(question, *, mixed_script=True):
    """Show repeated short alphabets position by position. Never infer a verdict from them."""
    symbols = []
    flags = re.ASCII if mixed_script else 0
    for match in re.finditer(r"[正反]{2,}|[上下左右]{3,}|\b[HT]{2,}\b|\b[01]{3,}\b", question, flags):
        literal = match[0]
        if len(literal) > 64 or literal == "正反":
            continue
        row = dict(literal=literal, positions=list(literal))
        if "硬币" in question and set(literal) <= {"正", "反"}:
            row["heads_tails"] = literal.translate(str.maketrans("正反", "HT"))
        symbols.append(row)
    return symbols


def _fraction_tokens(body):
    # TeX takes exactly one unbraced digit as the denominator. Never treat
    # a run of digits as one argument or normalize arbitrary grouping.
    return re.sub(r"(\\[dt]?frac\{[0-9]+\})([0-9])(?![0-9])", r"\1{\2}", body)


def _source_quote(fragment, source, locate_math, inline_math):
    if not fragment.strip():
        return None
    if fragment in source:
        return fragment
    if locate_math:
        # Fall back only for a whole math citation. Require the entire expression
        # to exist in the source, preserving signs, operands and internal spacing.
        match = re.fullmatch(r"([^$]*)(\${1,2})([^$]+)\2([^$]*)", fragment)
        if match:
            prefix, _, body, suffix = match.groups()
            if (prefix or suffix) and not inline_math:
                return None
            unescaped = re.sub(r"\\\\(?=[a-zA-Z{}])", lambda _: "\\", body)
            forms = (body, unescaped, body + ".", unescaped + ".")
            if inline_math:
                forms = tuple(_fraction_tokens(item) for item in forms)
            for formula in re.finditer(r"(?<!\$)(\${1,2})([^$]+)\1(?!\$)", source):
                literal = _fraction_tokens(formula[2]) if inline_math else formula[2]
                if (literal in forms and source.endswith(prefix, 0, formula.start())
                        and source.startswith(suffix, formula.end())):
                    return prefix + formula[0] + suffix
    return None


def _source_lines(source, prefix):
    for number, line in enumerate(source.splitlines(), 1):
        yield f"{prefix}{number}", line


def numbered_source(source, prefix):
    """Expose positions only to the reviewer, leaving the actual teaching transcript intact."""
    return "\n".join(f"[{key}] {line}" if line.strip() else line
                     for key, line in _source_lines(source, prefix))


_LABELED_IDS = re.compile(
    r"(?:本题条件|题目条件|题面条件|题面)\s*（(Q[0-9]+)）\s*"
    r"(?:关键推导|稿中)\s*（(D[0-9]+)）\s*"
    r"(?:明确答案|末答)\s*（(D[0-9]+)）[。.]?"
)


_REFERENCE = r"[QD][0-9]+(?:[-–—][QD][0-9]+)?"
_REFERENCE_LIST = re.compile(
    rf"(?:核对依据[：:]\s*)?(?:题面|条件|题目条件)\s*({_REFERENCE})[；;]\s*"
    rf"(?:关键推导|稿中)\s*({_REFERENCE}(?:\s*(?:、|及[\u4e00-\u9fff]*)\s*{_REFERENCE})*)[；;]\s*"
    rf"(?:明确答案|末答)\s*({_REFERENCE})[。.]?"
)


def _reference_span(fragment, lines):
    start, *end = re.split("[-–—]", fragment)
    if start not in lines or not re.search(r"\w", lines[start]):
        return None
    if not end:
        return lines[start]
    if end[0] not in lines or not re.search(r"\w", lines[end[0]]):
        return None
    lo, hi = int(start[1:]), int(end[0][1:])
    if lo <= hi:
        return "\n".join(lines[f"{start[0]}{n}"] for n in range(lo, hi + 1))
    return None


def _citation_block(block, citations):
    if citations >= CitationFormat.NORMALIZED_LABELS:
        # Normalize only the labels and delimiters of the closing reference block.
        block = block.translate(str.maketrans("()【】", "（）（）"))
        block = re.sub(r"^(?:本题|题目|题面)?条件(?=\s*（)", "题面", block)
    refs = _LABELED_IDS.fullmatch(block)
    if not refs and citations >= CitationFormat.RANGES:
        refs = _REFERENCE_LIST.fullmatch(block)
    if not refs:
        return {}
    return {label: re.findall(_REFERENCE, section)
            for label, section in zip(("题面", "稿中", "末答"), refs.groups())}


def check_comparison(feedback, question, draft, *, locate_math=True, inline_math=True,
                     citations=CitationFormat.QUOTES):
    """Validate attribution only. Reviewers remain responsible for mathematical equivalence."""
    indexed = citations >= CitationFormat.LINE_IDS
    ref = _REFERENCE if citations >= CitationFormat.RANGES else r"[QD][0-9]+"
    block = {}
    if citations >= CitationFormat.LABELED_IDS:
        block = _citation_block(feedback.strip().rsplit("\n", 1)[-1].strip(), citations)
    quotes = {}
    for label, source, prefix in (("题面", question, "Q"), ("稿中", draft, "D"), ("末答", draft, "D")):
        matches = re.findall(label + r"[*：:\s]*「([^」]+)」", feedback)
        matches.extend(block.get(label, ()))
        lines = dict(_source_lines(source, prefix)) if indexed else {}
        located = []
        for fragment in matches:
            if indexed and re.fullmatch(rf"\s*(?:{ref}|\[{ref}\])\s*", fragment):
                located.append(_reference_span(fragment.strip().strip("[]"), lines))
            else:
                located.append(_source_quote(fragment, source, locate_math, inline_math))
        if not located or not all(located):
            return None
        quotes[label] = located
    return quotes
