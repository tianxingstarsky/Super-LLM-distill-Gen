"""Conservative, exact checks for arithmetic in public mathematics deliveries."""
from fractions import Fraction
import json
import math
import operator
import re

from .guided_student_calculations import arithmetic_statements, asserted_arithmetic_errors, quoted_ranges
from .tutor_calculation import calculate, inconsistent_table_total


_FORMULA = re.compile(
    r"(?<!\\)(?P<fence>\${1,2})(?P<dollar>[^$\n]+)(?P=fence)"
    r"|\\\((?P<inline>.*?)\\\)|\\\[(?P<display>.*?)\\\]"
)
_RELATION = re.compile(r"(<=|>=|[=<>≤≥≠]|\\(?:geq?|leq?|neq?)(?![A-Za-z]))")
RELATIONS = {"=": operator.eq, "<": operator.lt, ">": operator.gt,
            **dict.fromkeys(("≠", r"\ne", r"\neq"), operator.ne),
            **dict.fromkeys(("<=", "≤", r"\le", r"\leq"), operator.le),
            **dict.fromkeys((">=", "≥", r"\ge", r"\geq"), operator.ge)}
_SPACING = re.compile(r"\\(?:quad\b|qquad\b|[,;:! ])|\\checkmark\b|[✓✔✅]")
_INTEGER_PAIR = re.compile(r"(?:\\operatorname\{(gcd|lcm)\}|\\?(gcd|lcm))\(\s*(\d+)\s*,\s*(\d+)\s*\)")
_RETRACTED = re.compile(
    r"[\s,，.。]*(?:(?:(?:which|this) )?(?:is|was) (?:clearly |obviously )?"
    r"(?:wrong|false|incorrect|impossible|a contradiction)\b|a contradiction\b"
    r"|(?:这(?:个等式|一等式)?(?:显然|当然)?)?(?:不成立|是错的|是矛盾|是?不可能)"
    r"|矛盾|与[^\n。]{0,20}矛盾)", re.I)
_OPERATORS = str.maketrans("−×÷", "-*/")


def review_repeats_other_exercise(messages, feedback, question, candidates, *, known_questions=()):
    """A verdict that answers an earlier exercise cannot decide the current one."""
    def normalized(text):
        return " ".join(text.casefold().split())

    current = normalized("\n".join([question, *candidates.values()]))
    response = normalized(feedback)

    def misplaced(text):
        other = normalized(text)
        return bool(other and other not in current and other in response)

    # Selecting fewer examples for the prompt must not disable an existing
    # off-topic check. A match alone does not establish how it got there.
    if any(misplaced(q) for q in known_questions):
        return True
    for message in messages[:-1]:
        if message["role"] != "user" or not isinstance(message["content"], str):
            continue
        try:
            material = json.loads(message["content"])
        except ValueError:
            continue
        if not isinstance(material, dict) or not isinstance(material.get("question"), str):
            continue
        if misplaced(material["question"]):
            return True
    return False


def _integer_pair(match):
    op = math.gcd if (match[1] or match[2]) == "gcd" else math.lcm
    return f"({op(int(match[3]), int(match[4]))})"


def exact_operand(source):
    """Translate a whole operand into the existing bounded rational calculator, or abstain."""
    if len(source) > 384:
        return None
    expr = _SPACING.sub(" ", source).strip().translate(_OPERATORS)
    if re.search(r"\d\s*\\[dt]?frac", expr):
        return None  # A mixed numeral is not implicit multiplication.
    expr = re.sub(r"\\(?:times|cdot)(?![A-Za-z])", "*", expr)
    expr = re.sub(r"\\div(?![A-Za-z])", "/", expr)
    expr = re.sub(r"\\boxed\s*\{([^{}]+)\}", r"(\1)", expr)
    expr = re.sub(r"\\[dt]?frac\{([^{}]+)\}\{([^{}]+)\}", r"((\1)/(\2))", expr)
    expr = re.sub(r"\^\{(-?\d+)\}", r"^(\1)", expr)
    expr = _INTEGER_PAIR.sub(_integer_pair, expr)
    expr = re.sub(r"\\binom\{(\d+)\}\{(\d+)\}", r"comb(\1,\2)", expr)
    expr = re.sub(r"(?<![\w.])(\d+)!(?![!=])", r"factorial(\1)", expr)
    expr = re.sub(r"(?<=[0-9)])\s*(?=\()", "*", expr)
    if not re.fullmatch(r"(?:[0-9 \t.,+*/^()-]|comb|factorial)+", expr) or "//" in expr:
        return None
    try:
        return Fraction(calculate(expr))
    except (ValueError, RecursionError):
        return None


def _rounded_equality(error, answer):
    """Identify rounding uncertainty, never use it to certify an inequality."""
    literal = error["equation"]
    if ("." not in literal or literal.count("=") != 1 or re.search(r"[<>]=", literal)
            or len(error["values"]) != 2):
        return False
    left, right = map(Fraction, error["values"])
    result = literal.rpartition("=")[-1].strip()
    result = re.sub(r"^\\boxed\s*\{([^{}]*)\}$", r"\1", result).strip()
    rounded = re.fullmatch(r"[+-]?\d*\.(\d+)", result)
    if rounded and abs(left - right) <= Fraction(1, 2 * 10**len(rounded[1])):
        return True
    # In an explicitly approximate worked example the inputs may already
    # be rounded. Leave discrepancies of that scale to contextual review.
    start = error["span"][0]
    lead = answer[answer.rfind("\n\n", 0, start) + 1:start]
    if not re.search(r"\\approx(?![A-Za-z])|≈|\b(?:approximate(?:ly)?|numerical check)\b|近似|约为", lead, re.I):
        return False
    uncertainty = sum(Fraction(1, 2 * 10**len(d)) for d in re.findall(r"\.(\d+)", literal))
    return abs(left - right) <= uncertainty


def disputed_arithmetic(error, answer, prior_drafts):
    """Separate a shown approximation or a refuted prior claim from a fresh assertion."""
    if "equation" not in error:
        return True
    if _rounded_equality(error, answer):
        return False
    return not retracted_equation(error, answer, prior_drafts)


def _closed_conflicts(expression, start):
    # Compare adjacent complete terms. A symbolic left side never licenses
    # treating its final constant as a separate operand.
    parts = _RELATION.split(expression)
    if len(parts) < 3:
        return
    values = [exact_operand(part) for part in parts[::2]]
    for i, sign in enumerate(parts[1::2]):
        left, right = values[i:i + 2]
        literal = "".join(parts[2 * i:2 * i + 3])
        if left is not None and right is not None and not RELATIONS[sign](left, right):
            at = start + len(literal) - len(literal.lstrip())
            yield dict(equation=literal.strip(), span=[at, at + len(literal.strip())],
                       values=[str(left), str(right)])
        start += len(parts[2 * i]) + len(sign)


def retracted_equation(error, answer, prior_drafts):
    """A disputed display is a quotation only when we can bind it to this author's work."""
    if not prior_drafts or "equation" not in error:
        return False
    start, end = error["span"]
    before = answer[:start].rstrip()
    after = answer[end:].lstrip().removeprefix(".").lstrip()
    for opener, closer in (("$$", "$$"), (r"\[", r"\]")):
        if before.endswith(opener) and after.startswith(closer):
            break
    else:
        return False
    literal = re.escape("".join(error["equation"].split()))
    prior = re.compile(r"(?<![\d.])" + literal + r"(?!\d|\.\d)")
    if not any(prior.search("".join(draft.split())) for draft in prior_drafts):
        return False
    explanation = after[len(closer):].lstrip()
    if re.match(r"(?:(?:is|was) (?:wrong|false|incorrect)\b|是(?:错的|错误的|不对的)|不成立)", explanation, re.I):
        return True
    # For a separated refutation require explicit attribution, rejection and both
    # independently computed values together, not just a general apology.
    lead = before[:-len(opener)].rstrip().split("\n")[-1]
    if not re.search(r"(?:disputed|flagged|original|previous) (?:line|equation|calculation)|原稿|前稿|有争议的", lead, re.I):
        return False
    for paragraph in explanation.split("\n\n")[:3]:
        if (re.search(r"\b(?:false|incorrect|wrong)\b|不成立|错误|有误", paragraph, re.I)
                and all(re.search(r"(?<![\d.])" + re.escape(v) + r"(?!\d|\.\d)", paragraph)
                        for v in error["values"])):
            return True
    return False


def normalized_products(text):
    """Parse a multiplication dot as a full operator, retaining original character offsets."""
    return text.replace("·", "×").replace("⋅", "×")


def refuted_review_calculation(error, feedback, draft):
    """Require a local arithmetic witness before treating a false equality as a rebuttal."""
    if "equation" not in error or error["equation"].count("=") != 1 or len(error.get("values", ())) != 2:
        return False
    start, end = error["span"]
    feedback = normalized_products(feedback)
    if feedback[start:end] != error["equation"]:
        return False
    display = next((m for m in _FORMULA.finditer(feedback) if m.start() < start and end < m.end()), None)
    if not display or feedback[end:display.end(display.lastgroup)].strip(" \t.,，。"):
        return False
    # An impossible equality can be the point of a reductio. Require its *own*
    # computed pair in the adjacent rejected restatement, in the same order.
    after = _FORMULA.search(feedback, display.end())
    if not after:
        return False
    link = feedback[display.end():after.start()].strip(" \t\n,，:：").casefold()
    restatement = after[after.lastgroup].strip()
    if link in ("i.e.", "that is", "即", "也就是"):
        return (display[display.lastgroup].strip() == error["equation"]
                and "".join(restatement.split()) == "=".join(error["values"])
                and bool(_RETRACTED.match(feedback, after.end())))
    if link not in ("but", "whereas", "但", "但是", "而", "实际", "实际上"):
        return False
    # A copied display followed by a correction must be present in the draft,
    # and the corrected value must equal the computed left side of that exact claim.
    original = "".join(display[display.lastgroup].split()).rstrip(".,，。")
    if not any("".join(m[m.lastgroup].split()).rstrip(".,，。") == original
               for m in _FORMULA.finditer(normalized_products(draft))):
        return False
    lhs, _, rhs = restatement.partition("=")
    lhs = re.sub(r"\\frac(\d)(\d)(?!\d)", r"\\frac{\1}{\2}", lhs)
    return ("".join(lhs.split()) == "".join(error["equation"].partition("=")[0].split())
            and exact_operand(rhs) == Fraction(error["values"][0]))


def cited_contradiction(error, feedback, draft):
    """Only a repeated, explicitly rejected contradiction can be attributed to the proof."""
    equation = error.get("equation", "")
    if not re.fullmatch(r"\d+\s*=\s*\d+", equation):
        return False
    start, end = error["span"]
    if equation not in draft or feedback[start:end] != equation:
        return False
    # The author must have rejected this literal display. The reviewer must
    # independently identify it as a contradiction in the same sentence.
    for match in _FORMULA.finditer(draft):
        if match[match.lastgroup].strip(" \t\n,，.") != equation or not _RETRACTED.match(draft, match.end()):
            continue
        context = re.split(r"[\n。;；]", feedback[end:], maxsplit=1)[0]
        return bool(re.search(r"矛盾|\b(?:is|a) (?:clear )?contradiction\b", context, re.I)
                    and not re.search(r"成立|等式正确|(?:并非|不|无|没有|非)[^，,。]{0,6}矛盾|"
                                      r"\b(?:no|not|isn't)\b", context, re.I))
    return False


def math_delivery_conflicts(question, answer, *, prior_drafts=()):
    """Only refutations are actionable. Unreadable or symbolic work still needs model review."""
    formulas = list(_FORMULA.finditer(answer))
    # The plain text checker must never read a suffix of an algebraic expression.
    errors = asserted_arithmetic_errors(answer, question=question, quoted_spans=[m.span() for m in formulas])
    quotes = quoted_ranges(answer)
    # An approximation is a boundary. A later, separate equality may still be false.
    surface = re.sub(r"\\approx(?![A-Za-z])|≈|\\;", lambda m: " " * len(m[0]), answer)
    # A substitution like "if $x = -1$, then ..." specifies the input.
    # It does not make a false comparison after 'then' hypothetical.
    surface = re.sub(r"\bif(?=\s+\$[a-z]\s*=\s*[+-]?\d+\$\s*,\s*then\b)", "  ", surface, flags=re.I)
    for offset, sentence in arithmetic_statements(surface, question):
        original = answer[offset:offset + len(sentence)]
        for match in _FORMULA.finditer(original):
            if any(lo < offset + match.end() and hi > offset + match.start() for lo, hi in quotes):
                continue
            if _RETRACTED.match(answer, offset + match.end()):
                continue
            text = match[match.lastgroup]
            start = offset + match.start(match.lastgroup)
            boundary = re.search(r"\\approx(?![A-Za-z])|≈", text)
            if boundary:
                text = text[boundary.end():]
                start += boundary.end()
            # Prose can supply a unit outside the formula, e.g. "$60 = 1$ hour".
            if (re.fullmatch(r"\s*[\d.]+\s*=\s*[\d.]+\s*", text)
                    and re.match(r"\s*[a-zA-Z\u4e00-\u9fff]", original[match.end():])):
                continue
            errors.extend(_closed_conflicts(text.rstrip(".,，。 "), start))
    if inconsistent_table_total(answer):
        errors.append({"table": "inconsistent_total"})
    return [e for e in errors if disputed_arithmetic(e, answer, prior_drafts)]
