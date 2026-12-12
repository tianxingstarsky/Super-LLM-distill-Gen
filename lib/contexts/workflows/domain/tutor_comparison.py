"""Source checks for a reviewer comparing an authored solution with the original question."""
import re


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


def _source_quote(fragment, source, locate_math):
    if not fragment.strip():
        return None
    if fragment in source:
        return fragment
    if locate_math:
        # Fall back only for a whole math citation. Require the entire expression
        # to exist in the source, preserving signs, operands and internal spacing.
        match = re.fullmatch(r"(\${1,2})([^$]+)\1", fragment)
        if match:
            body = match[2]
            unescaped = re.sub(r"\\\\(?=[a-zA-Z{}])", lambda _: "\\", body)
            for formula in re.finditer(r"(?<!\$)(\${1,2})([^$]+)\1(?!\$)", source):
                if formula[2] in (body, unescaped, body + ".", unescaped + "."):
                    return formula[0]
    return None


def check_comparison(feedback, question, draft, *, locate_math=True):
    """Validate attribution only. Reviewers remain responsible for mathematical equivalence."""
    quotes = {}
    for label, source in (("题面", question), ("稿中", draft), ("末答", draft)):
        matches = re.findall(label + r"[*：:\s]*「([^」]+)」", feedback)
        located = [_source_quote(fragment, source, locate_math) for fragment in matches]
        if not located or not all(located):
            return None
        quotes[label] = located
    return quotes
