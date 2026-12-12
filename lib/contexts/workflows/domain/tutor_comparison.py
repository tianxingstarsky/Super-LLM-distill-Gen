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


def check_comparison(feedback, question, draft, *, locate_math=True, inline_math=True):
    """Validate attribution only. Reviewers remain responsible for mathematical equivalence."""
    quotes = {}
    for label, source in (("题面", question), ("稿中", draft), ("末答", draft)):
        matches = re.findall(label + r"[*：:\s]*「([^」]+)」", feedback)
        located = [_source_quote(fragment, source, locate_math, inline_math) for fragment in matches]
        if not located or not all(located):
            return None
        quotes[label] = located
    return quotes
