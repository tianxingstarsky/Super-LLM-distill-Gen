"""Recompute printed quantities in a goal draft. Observations never decide admission."""
from bisect import bisect_right
from collections import Counter
from fractions import Fraction
from itertools import accumulate
import re

from .clock_calculations import clock_checks
from .tutor_math_evidence import RELATIONS, exact_operand, normalized_products


# Keep offsets in the unmodified draft, including emphasis, thousands separators and TeX.
_RUN = re.compile(
    r"(?:\\(?:times|cdot|div|[dt]?frac|binom|boxed|[lr](?:ceil|floor)|geq?|leq?|neq?|approx)(?![a-zA-Z])"
    r"|\\[%!,;:]|(?:comb|C|floor|ceil)(?=\()|(?<=\d),(?=\d)|\.(?=\d)|[0-9 \t(){}+*/^%!=<>≤≥≠≈×÷−∶-])+")
_SIGN = re.compile(r"<=|>=|[=<>≤≥≠≈]|\\(?:geq?|leq?|neq?|approx)")
_OPERATION = re.compile(
    r"[\d)%}]\s*(?:[!]|[+*/^×÷∶−-]\s*[-+(\d\\]|\\(?:times|cdot|div))|[\d)]\(\s*[-+\d]"
    r"|\\(?:[dt]?frac|binom)|(?:comb|C|floor|ceil)\(\d+,")
_BOLD = re.compile(r"(?<![\d)*])\*\*([^*\n]+)\*\*(?!\*)")
_DECIMAL = re.compile(r"[+-]?\d*\.(\d+)(\\?%)?$")
_NEGATED = re.compile(r"[ \t]*并?不成立(?=[ \t]*(?:[，。；！,.;!\r\n]|\Z))")


def _value(term):
    """Use the tutor's exact rational arithmetic, including printed percentages."""
    if len(term) > 384:
        return None
    expr = term.strip().replace("∶", "/").replace(r"\%", "%")
    if not expr.startswith(("comb(", "C(")):
        expr = re.sub(r"(?<![\d,])\d{1,3}(?:,\d{3})+(?![\d,])", lambda m: m[0].replace(",", ""), expr)
    expr = re.sub(r"\\[dt]?frac(\d)(\d)(?!\d)", r"(\1/\2)", expr)
    expr = re.sub(r"(?<![\w.])(\d+(?:\.\d+)?)%(?!\s*\d)", r"(\1/100)", expr)
    expr = re.sub(r"^C\(", "comb(", expr)
    for rounding in ("floor", "ceil"):
        body = re.fullmatch(rf"\\l{rounding}(.+)\\r{rounding}|{rounding}\((.+)\)", expr)
        if body:
            value = exact_operand(body[1] or body[2])
            if value is None:
                return None
            return value // 1 if rounding == "floor" else -(-value // 1)
    return exact_operand(expr)


def _comparison(left, sign, right, first, second):
    if first is None or second is None:
        return "unresolved"
    if sign in ("≈", r"\approx"):
        return "approximate"
    if RELATIONS[sign](first, second):
        return "match"
    if sign == "=":
        for term in (left, right):
            decimal = _DECIMAL.fullmatch(term.strip())
            if decimal:
                scale = 10 ** len(decimal[1]) * (100 if decimal[2] else 1)
                if abs(first - second) <= Fraction(1, 2 * scale):
                    return "rounded"
    return "mismatch"


def _numeric_runs(text):
    surface = _BOLD.sub(lambda m: "  " + m[1] + "  ", normalized_products(text))
    surface = re.sub(r"\\[()]", "$$", surface)
    surface = re.sub(r"\\boxed\{(?=[^{}]*\\text\{)", lambda m: " " * len(m[0]), surface)
    # These parentheses give another representation of the preceding decimal.
    surface = re.sub(r"(\d+\.\d+)[ \t]+(?=\(\d+/\d+\))",
                     lambda m: m[0][:-1] + ";", surface)
    # Leave room for the previous subtotal in "8+12=20, +12=32".
    surface = re.sub(r"(?<=\d)[,，;；](?=[ \t]*\+\s*\d+[ \t]*=)", " ", surface)
    for match in _RUN.finditer(surface):
        raw = match[0].strip()
        if not _OPERATION.search(raw) and not re.search(r"[<>≤≥≠]", raw):
            continue
        start = match.start() + match[0].index(raw)
        if raw.startswith("- ") and (not match.start() or surface[match.start() - 1] == "\n"):
            item = raw[1:].lstrip()
            start += len(raw) - len(item)
            raw = item
        end = start + len(raw)
        before, after = surface[max(0, start - 8):start], surface[end:end + 8]
        if re.search(r"\d[:：]$", before) or re.match(r"[:：]\d", after):
            continue  # time arithmetic is handled as minutes, never as a decimal suffix
        raw = raw.removesuffix(" (").rstrip()
        if raw.endswith("}") and raw.count("{") < raw.count("}"):
            raw = raw[:-1]
        if raw.startswith("(") and (raw.count("(") > raw.count(")") or
                                   (raw.endswith(")") and _SIGN.search(raw) and ")" not in raw[:-1])):
            raw, start = raw[1:], start + 1
        if raw.endswith(")") and raw.count("(") < raw.count(")"):
            raw = raw[:-1]
        yield start, raw, before, after


def _operands(terms, before, after):
    values = [_value(term) if term.strip() else None for term in terms]
    # Exclude the numeric tail of a symbolic sum, or a time range split by a dash.
    if re.search(r"[a-zA-Z_\\–—]$", before) or (
            re.search(r"[a-zA-Z]\s+$", before) and terms[0].startswith(("+", "-", "−"))):
        values[0] = None
    if re.match(r"[a-zA-Z_–—]", after):
        values[-1] = None
    return values


def _numeric_checks(text, version):
    for start, raw, before, after in _numeric_runs(text):
        terms = _SIGN.split(raw)
        signs = list(_SIGN.finditer(raw))
        values = _operands(terms, before, after)
        compared = set()
        for i, sign in enumerate(signs):
            left, right = terms[i:i + 2]
            if not re.search(r"\d", left) or not re.search(r"\d", right):
                continue
            first, second = values[i:i + 2]
            if i not in compared and not (_OPERATION.search(left) or _OPERATION.search(right)) and (
                    sign[0] == "=" or None in (first, second) or re.match(r"\s+[A-Za-z]", after)):
                continue
            a = start + sign.start() - len(left.lstrip())
            b = start + sign.end() + len(right.rstrip())
            # Running additions may share a subtotal. Verify every link, including
            # the final total, without treating the notation as an algebraic chain.
            if sign[0] == "=" and i + 1 < len(signs) and signs[i + 1][0] == "=":
                subtotal = re.fullmatch(r"\s*(\d+)\s*\+\s*\d+\s*", right)
                if subtotal and first is not None and first == _value(subtotal[1]):
                    b -= len(right.rstrip()) - subtotal.end(1)
                    second = first
            status = _comparison(left, sign[0], right, first, second)
            if i + 1 == len(signs) and after.startswith(("...", "…")):
                status = "approximate" if second is not None and first is not None else "unresolved"
            if text[b:b + 2] == "**" and "**" in text[a:b]:
                b += 2
            # A direct denial applies to a whole comparison, never one link of a chain.
            if version == 2 and len(signs) == 1 and status in ("match", "mismatch"):
                denial = _NEGATED.match(text, b)
                if denial:
                    b = denial.end()
                    status = "mismatch" if status == "match" else "match"
            yield {"span": [a, b], "equation": text[a:b], "status": status,
                   "values": [str(x) if x is not None else None for x in (first, second)]}
            compared.update((i, i + 1))
        for i, term in enumerate(terms):
            if i not in compared and _OPERATION.search(term) and re.search("[0-9]", term):
                a = start + (signs[i - 1].end() if i else 0) + len(term) - len(term.lstrip())
                b = a + len(term.strip())
                value = values[i]
                # A bare hyphen can delimit an interval, and ! can end a sentence.
                status = "computed" if value is not None else "unresolved"
                if value is not None and re.fullmatch(r"\d+(?:-\d+|!)", term.strip()):
                    status = "ambiguous"
                yield {"span": [a, b], "equation": text[a:b],
                       "status": status,
                       "values": [str(value)] if value is not None else []}


def draft_calculations(turns, *, version=1):
    """Yield each comparison or standalone calculation with its original R/A references."""
    for turn in turns:
        for channel in ("reasoning", "answer"):
            parts = turn[channel]
            refs = list(parts)
            ends = list(accumulate(map(len, parts.values())))
            text = "".join(parts.values())
            for checks in (_numeric_checks(text, version), clock_checks(text)):
                for finding in checks:
                    start, stop = finding["span"]
                    first = finding.get("basis_span", [start])[0]
                    yield {**finding, "turn": turn["turn"], "channel": channel,
                           "references": refs[bisect_right(ends, first):bisect_right(ends, stop - 1) + 1]}


def _difference(finding):
    left, right = finding["values"]
    detail = {"references": finding["references"], "equation": finding["equation"]}
    if "expression" not in finding:
        return {**detail, "left_value": left, "right_value": right}
    # A time computed from the operation can also appear elsewhere in a schedule.
    # Bind it to its actual source to disambiguate it from an unrelated timetable entry.
    if "previous_row" in finding:
        detail["previous_row"] = finding["previous_row"]
    return {**detail, "calculation": f'{finding["expression"]} = {left}',
            "printed_time": finding["stated"], "from_time": finding["base"],
            "same_day_delta_minutes": finding["same_day_delta_minutes"]}


def calculator_context(turns, *, version=1):
    """Keep the model input proportional to discrepancies, not to all correct arithmetic."""
    counts = Counter()
    differences = []
    for finding in draft_calculations(turns, version=version):
        counts[finding["status"]] += 1
        if finding["status"] == "mismatch":
            differences.append(_difference(finding))
    return {"counts": dict(counts), "differences": differences} if counts else {}
