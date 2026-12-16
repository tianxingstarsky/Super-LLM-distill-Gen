"""Check literal calculation evidence in student work, public tutoring and final delivery."""

import ast
import operator
import re

from .experience_evolution import digest
from .guided_answers import contains_chat_control, number


_UNIT = r"\\(?:text|mathrm)\{\s*\(?[A-Za-z]{1,16}(?:/[A-Za-z]{1,16})?\)?\s*\}"
_TEX_OPERATOR = {r"\times": "*", r"\cdot": "*", r"\div": "/"}
_SYMBOLS = str.maketrans({"×": "*", "÷": "/", "−": "-"})
_MATH_RUN = re.compile(rf"(?:{_UNIT}|\\(?:times|cdot|div)\b|[\d \t.()+×÷−*/=\-])+")
_ANNOTATION = re.compile(r"<<([^<>\n]{1,220})>>")
_NONASSERTION = re.compile(
    r"\b(?:if|suppos\w*|assum\w*|hypothetic\w*|guess\w*|maybe|perhaps|possibly|could|would|might|"
    r"unless|not|never|wrong|incorrect|false|mistak\w*|invalid|instead|rather than|reject\w*)\b"
    r"|n['’]t\b|[?？]|假设|如果|若|猜测|也许|可能|错误|不对|不是|不能|并非|未必", re.I,
)
_OPERATIONS = {ast.Add: ("+", operator.add), ast.Sub: ("-", operator.sub),
               ast.Mult: ("*", operator.mul), ast.Div: ("/", operator.truediv)}


def _expression_value(text, *, require_operation=False):
    if len(text) > 160 or not re.fullmatch(r"[0-9.() +*/\t\-]+", text):
        return None

    def calculate(node):
        if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
            value = number(ast.get_source_segment(text, node))
            if value is not None:
                return value, ("number", str(value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            value, key = calculate(node.operand)
            return -value, ("negate", key)
        if not isinstance(node, ast.BinOp) or type(node.op) not in _OPERATIONS:
            raise ValueError
        op, apply = _OPERATIONS[type(node.op)]
        a, first = calculate(node.left)
        b, second = calculate(node.right)
        if op in {"+", "*"} and second < first:
            first, second = second, first
        return apply(a, b), (op, first, second)

    try:
        tree = ast.parse(text, mode="eval")
        if ((require_operation and not isinstance(tree.body, ast.BinOp))
                or sum(1 for _ in ast.walk(tree)) > 48):
            return None
        return calculate(tree.body)
    except (SyntaxError, ValueError, ZeroDivisionError):
        return None


def _normalized_equation(literal):
    math = literal.translate(_SYMBOLS)
    for latex, op in _TEX_OPERATOR.items():
        math = math.replace(latex, op)
    return math


def _checked_equation(literal):
    if len(literal) > 384:
        return None
    math = _normalized_equation(re.sub(_UNIT, " ", literal))
    left, equals, right = math.partition("=")
    left, right = left.strip(), right.strip()
    answer = number(right)
    result = _expression_value(left, require_operation=True) if equals and answer is not None else None
    if result is not None and result[0] == answer:
        return result[1], answer, f"{' '.join(left.split())} = {right}"
    return None


def verified_equation_result(text):
    """Return the computed value when a complete standalone equation checks out."""
    equation = _checked_equation(text)
    return equation[1] if equation else None


def matches_calculation_expression(expected, proposed):
    """Compare arithmetic structure as well as value, permitting commuted sums and products."""
    if not isinstance(proposed, str):
        return False
    left = _expression_value(_normalized_equation(expected).strip(), require_operation=True)
    right = _expression_value(_normalized_equation(proposed).strip(), require_operation=True)
    return left is not None and left == right


_NONSTANDARD_NUMBERS = re.compile(
    r"\b(?:mod(?:ulo)?|modular|remainder|integer division|base[\s-]*(?:\d+|two|eight|sixteen)|binary|octal|hexadecimal|clock arithmetic|"
    r"rounded?|rounding|approximately|approximation|significant figures?)\b|\\(?:approx|pmod)|[≈≃]"
    r"|进制|取模|余数|四舍五入|近似|约等于", re.I)
_MENTION = re.compile(
    r"\b(?:counterexample|counterfactual|contradiction|err(or|oneous)|typo|claims?|claimed|wrote|"
    r"seems?|appears?|may|example of|check whether|test whether|equality holds only|previous answer|student says)\b"
    r"|反例|反证|引述|原话|错算|错写|写成|误称|不成立|不正确|错的|能否|是否|假如|不等于", re.I)
_SENTENCE_END = re.compile(r"[。！？;；\n]|[.!?](?:\s+|$)")
_QUOTED = re.compile(r'''“[^“”]*”|"[^"]*"|‘[^‘’]*’|(?<!\w)'[^'\n]*'(?!\w)|「[^「」]*」|『[^『』]*』''')
_RESULT_CALCULATION = re.compile(
    r"\b(?:the (?:correct |expected |actual )?(?:final )?(?:answer|result|total) (?:is|equals)|"
    r"(?:correct |final )(?:answer|result|total)\s*:)\s*"
    r"(?P<assertion>(?P<value>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"\((?P<expression>[\d. +*/×÷−\t-]{1,150})\))(?=\s*[,.;!?]|\s*$)", re.I)
_ATTRIBUTED_CALCULATION = re.compile(
    r"\b(?:student|learner|candidate|pupil)(?:['’]s)?\s+(?:\w+\s+){0,3}"
    r"(?:answer|result|calculat\w*|comput\w*|writ\w*|says?|thinks?|reports?|believes?|assumes?|gets?|uses?|found)\b"
    r"|\b(?:according to|quoted|reported|asserts?|argues?)\b", re.I)


def quoted_ranges(text):
    return [match.span() for match in _QUOTED.finditer(text)]


def arithmetic_statements(text, question):
    """Share attribution boundaries between plain arithmetic and typeset comparisons."""
    if _NONSTANDARD_NUMBERS.search(question) or any(mark in text for mark in ("`", "~~~")):
        return
    sentence_start = 0
    ends = [m.end() for m in _SENTENCE_END.finditer(text)]
    for end in [*ends, len(text)]:
        sentence = text[sentence_start:end]
        offset, sentence_start = sentence_start, end
        if (_NONASSERTION.search(sentence) or _MENTION.search(sentence)
                or _NONSTANDARD_NUMBERS.search(sentence) or sentence.lstrip().startswith(">")):
            continue
        # A preceding heading or a following correction can qualify a displayed formula.
        preceding = text[max(0, offset - 400):offset].rstrip()
        if preceding.endswith((":", "：", ",", "，")):
            lead_in = preceding.splitlines()[-1]
            if _NONASSERTION.search(lead_in) or _MENTION.search(lead_in):
                continue
        if preceding and re.search(r"(?:counterexample|for contradiction|erroneous calculation|反例|错误示例)[.:：。]?$",
                                   preceding, re.I):
            continue
        if re.match(r"\s*(?:(?:this|that|which|the (?:above|equation)) (?:is|was) |这(?:是|个等式))"
                    r"(?:not |false|wrong|incorrect|a mistake|错误|不对)", text[end:], re.I):
            continue
        yield offset, sentence


def asserted_arithmetic_errors(text, *, quoted_spans=(), question="", check_result_expressions=False):
    """Report refuted literal equalities with exact public offsets. Silence certifies no claim."""
    if "=" not in text and not (check_result_expressions and "(" in text):
        return []
    exclusions = [*quoted_spans, *quoted_ranges(text)]
    errors = []
    for offset, sentence in arithmetic_statements(text, question):
        if "=" not in sentence and not (check_result_expressions and "(" in sentence):
            continue
        if check_result_expressions:
            for match in _RESULT_CALCULATION.finditer(sentence):
                start, stop = match.span("assertion")
                start, stop = offset + start, offset + stop
                if (_ATTRIBUTED_CALCULATION.search(sentence[:match.end("value")])
                        or any(lo < stop and hi > start for lo, hi in exclusions)):
                    continue
                expression = _normalized_equation(match["expression"].strip())
                # An unspaced hyphen between two numbers may denote a range or date.
                if re.fullmatch(r"\d+-\d+", expression):
                    continue
                result = _expression_value(expression, require_operation=True)
                claimed = number(match["value"])
                if result is not None and claimed is not None and result[0] != claimed:
                    errors.append({"equation": match["assertion"], "span": [start, stop], "expression": match["expression"],
                                   "values": [str(claimed), str(result[0])]})
            if _ATTRIBUTED_CALCULATION.search(sentence):
                continue
        for match in _MATH_RUN.finditer(sentence):
            literal = match[0].strip().removesuffix(".").rstrip()
            if "=" not in literal or len(literal) > 384 or re.search(_UNIT, literal):
                continue
            at = offset + match.start() + match[0].index(literal)
            stop = at + len(literal)
            if any(lo < stop and hi > at for lo, hi in exclusions):
                continue
            left, right = text[max(0, at - 100):at], text[stop:stop + 100]
            adjacent_token = any(c.isalnum() and not "\u3400" <= c <= "\u9fff" for c in (left[-1:], right[:1]))
            if (adjacent_token
                    or re.search(r"\d[,:]$|[\\^%<>!{}_\[\]~≈≃]\s*$", left.rstrip("$"))
                    or re.search(r"(?:\b(?:[a-z]|times|plus|minus|over)|\d[a-z]|[)\]])\s+$", left, re.I)
                    or re.match(r"\s*[\\^%<>!{}_≈≃]|,\d|:\d|\s+(?:[xy]\b|times\b|plus\b|minus\b|over\b)", right, re.I)):
                continue
            sides = _normalized_equation(literal).split("=")
            values = [_expression_value(side.strip()) for side in sides]
            if all(v is not None for v in values) and any(v[1][0] in {"+", "-", "*", "/"} for v in values):
                exact = [v[0] for v in values]
                if any(v != exact[0] for v in exact[1:]):
                    errors.append({"equation": literal, "span": [at, stop], "values": [str(v) for v in exact]})
    return errors


def _student_equations(text):
    # Match a complete numeric island. Never start inside another expression,
    # a LaTeX command, or an alphanumeric token.
    for run in _MATH_RUN.finditer(text):
        expr = run.group().strip().removesuffix(".").rstrip()
        if "=" not in expr:
            continue
        start = text.index(expr, run.start(), run.end())
        if expr.startswith("=") and text[:start].rstrip()[-1:].isalpha():
            after_label = expr[1:].lstrip()
            start += len(expr) - len(after_label)
            expr = after_label
        if not expr:
            continue
        end = start + len(expr)
        previous = text[start - 1:start] if start else ""
        following = text[end:end + 1]
        if (any(ch.isalnum() for ch in (previous, following))
                or (previous == "," and text[start - 2:start - 1].isdigit())
                or (following == "," and text[end + 1:end + 2].isdigit())
                or any(ch in r"\^%<>!{}_" for ch in (text[:start].rstrip()[-1:], text[end:].lstrip()[:1]) if ch)):
            continue
        equation = _checked_equation(expr)
        if equation:
            yield equation, expr, start


_SOURCE_QUANTITY = re.compile(r"(?P<amount>\d+(?:\.\d+)?)\s+(?P<unit>[a-z][a-z-]{1,24})\b", re.ASCII)
_PROSE_UNIT = re.compile(r"[ \t]*\$*[ \t]+(?P<unit>[A-Za-z][A-Za-z-]{1,24})\b")
_UNIT_QUALIFIER = re.compile(r"\s*(?:/|\b(?:per|squared|cubed|as|times|each|apiece|for (?:each|every))\b)", re.I)


def _paired_result_unit(source, annotation, pieces, index, at, quote):
    """Bind the unit printed alongside the source result to a local student quantity or equation label."""
    reasoning = source["source_reasoning"]
    supplied = _SOURCE_QUANTITY.match(reasoning, annotation.end())
    if not supplied:
        return None
    amount, unit = supplied.group("amount", "unit")
    rhs = quote.rsplit("=", 1)[-1].strip()
    if (amount != rhs or not re.search(r"\b" + re.escape(unit) + r"\b", source["question"], re.I)
            or unit in {"times", "plus", "minus", "more", "less", "extra", "square", "cubic",
                        "is", "was", "does", "has", "equals", "means", "gives", "leaves", "remains"}
            or not (unit.endswith("s") or unit in {"feet", "mice", "kg", "km", "cm", "ml"})
            or _UNIT_QUALIFIER.match(reasoning, supplied.end())):
        return None
    piece = pieces[index]
    text = piece["text"]
    end = at + len(quote)
    amount_start, amount_end = end - len(rhs), end
    suffix = _PROSE_UNIT.match(text, end)
    if suffix:
        if suffix["unit"].casefold() != unit or _UNIT_QUALIFIER.match(text, suffix.end()):
            return None
        unit_start, unit_end = suffix.span("unit")
    else:
        label = re.search(r"\b(?P<unit>" + re.escape(unit) + r")[ \t]*[=:][ \t]*\$*$", text[:at], re.I)
        if label:
            unit_start, unit_end = label.span("unit")
            if re.search(r"(?:/|\b(?:per|square|cubic))\s*$", text[:unit_start], re.I):
                return None
        elif index and (label := re.fullmatch(r"\s*([A-Za-z][A-Za-z ]{0,48}?)\s*=\s*\$*", text[:at])):
            # Accept “Green = 6 rooms. Paint Green = (3/5) ...” only with a matching local label.
            previous = pieces[index - 1]
            evidence = re.fullmatch(
                r"\s*(?P<label>[A-Za-z][A-Za-z ]{0,48}?)\s*=\s*\$?(?P<amount>" + re.escape(amount)
                + r")\$?\s+(?P<unit>" + re.escape(unit) + r")[.!]?\s*", previous["text"], re.I)
            if (not evidence or previous["author"] != "student" or previous["end"] != piece["start"]
                    or _NONASSERTION.search(previous["text"])
                    or not (" " + label[1].strip().casefold()).endswith(" " + evidence["label"].strip().casefold())):
                return None
            piece, text = previous, previous["text"]
            amount_start, amount_end = evidence.span("amount")
            unit_start, unit_end = evidence.span("unit")
        else:
            return None
    start, stop = min(unit_start, amount_start), max(unit_end, amount_end)
    offset = piece["start"]
    return {"amount_text": amount, "unit": unit, "text": f"{amount} {unit}", "student_segment_id": piece["id"],
            "student_quote": text[start:stop], "student_span": [offset + start, offset + stop],
            "student_amount_span": [offset + amount_start, offset + amount_end],
            "student_unit_span": [offset + unit_start, offset + unit_end],
            "source_quote": supplied.group(), "source_span": list(supplied.span())}


def recovered_student_calculations(source, pieces, *, prior_hints=(), pair_result_units=False):
    """Return one authenticated arithmetic finding per student segment for protocol 4.8.2."""
    gold = source.get("gold") or {}
    answer = number(gold.get("value")) if gold.get("kind") == "number" else None
    if answer is None:
        return {}
    reasoning = source.get("source_reasoning") or ""
    supplied = {value[0] for value, _, _ in _student_equations(source.get("question", ""))}
    for hint in prior_hints:
        supplied.update(value[0] for value, _, _ in _student_equations(hint))
    annotations = {}
    for match in _ANNOTATION.finditer(reasoning):
        equation = _checked_equation(match[1])
        if equation and equation[1] != answer and equation[0] not in supplied:
            annotations.setdefault(equation[0], match)
    found = {}
    for index, piece in enumerate(pieces):
        if not annotations:
            break
        text, offset = piece["text"], piece["start"]
        if (piece["author"] != "student" or offset < 0 or piece["end"] - offset != len(text)
                or contains_chat_control(text) or _NONASSERTION.search(text)):
            continue
        if index:
            lead_in = pieces[index - 1]["text"].rstrip()
            if lead_in.endswith((":", "：", ",", "，")) and _NONASSERTION.search(lead_in):
                continue
        for (key, _, statement), quote, at in _student_equations(text):
            annotation = annotations.pop(key, None)
            if annotation is None:
                continue
            sid = piece["id"]
            found[sid] = {
                "segment_id": sid, "author": "student", "text": statement,
                "source_span": [offset + at, offset + at + len(quote)], "student_quote": quote,
                "source_calculation_quote": annotation.group(), "source_calculation_span": list(annotation.span()),
                "basis_id": "arithmetic", "depends_on": [], "calculation_key": digest(key),
                "evidence_level": "source_verified_student_calculation", "faithfulness_checked": True,
            }
            if pair_result_units:
                quantity = _paired_result_unit(source, annotation, pieces, index, at, quote)
                if quantity:
                    found[sid]["quantity_unit"] = quantity
                    found[sid]["text"] += " " + quantity["unit"]
            break
    return found


def attributable_mixed_calculations(text, findings, archived, prior_texts, attempt):
    """Verify the exact saved learner span and rule out earlier exposure of its value."""
    quantities = re.compile(r"(?<![A-Za-z0-9.])[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
                            r"(?:/\d+|[eE][+-]?\d+)?(?![A-Za-z0-9])")
    seen = {number(m[0]) for prior in prior_texts for m in quantities.finditer(prior)}
    previous_findings = {f.get("calculation_key") for f in archived if isinstance(f.get("source_attempt"), int)
                         and f["source_attempt"] < attempt}
    for prior in prior_texts:
        for match in _MATH_RUN.finditer(prior):
            math = _normalized_equation(re.sub(_UNIT, " ", match[0]))
            for side in math.split("="):
                checked = _expression_value(side.strip().rstrip(".").strip(), require_operation=True)
                if checked:
                    previous_findings.add(digest(checked[1]))
    saved = {f.get("calculation_key"): f for f in archived if f.get("source_attempt") == attempt
             and f.get("author") == "student" and f.get("evidence_level") == "source_verified_student_calculation"}
    exclusions = [m.span() for m in _QUOTED.finditer(text)]
    exclusions.extend(m.span() for m in re.finditer(r"(?is)<think>.*?(?:</think>|\Z)|(?P<fence>`{3,}|~{3,}).*?(?:(?P=fence)|\Z)", text))
    attribution = re.compile(r"\b(?:the )?(?:teacher|tutor|problem|hint|reference|source)\s+(?:said|says|states?|gave|gives)\b"
                             r"|^\s*(?:quote|hint|teacher|tutor|reference|引文|教师|老师|提示)\s*[:：]", re.I)
    qualifiers = (_NONASSERTION, _MENTION, _ATTRIBUTED_CALCULATION, attribution)
    verified = []
    for finding in findings:
        key = finding["calculation_key"]
        prior = saved.get(key)
        if not prior or key in previous_findings:
            continue
        provenance = ("source_span", "student_quote", "source_calculation_span", "source_calculation_quote")
        if any(prior.get(field) != finding[field] for field in provenance):
            continue
        start, end = finding["source_span"]
        if text[start:end] != finding["student_quote"] or any(lo < end and start < hi for lo, hi in exclusions):
            continue
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line = text[line_start:len(text) if line_end < 0 else line_end]
        lead = text[:line_start].rstrip().rsplit("\n", 1)[-1]
        if (line.lstrip().startswith(">") or "`" in line or contains_chat_control(line)
                or any(pattern.search(line) for pattern in qualifiers)
                or (lead.endswith((":", "：", ",", "，")) and any(pattern.search(lead) for pattern in qualifiers))):
            continue
        value = verified_equation_result(finding["student_quote"])
        if value is not None and value not in seen:
            verified.append({"calculation_key": key, "source_attempt": attempt,
                             **{field: finding[field] for field in provenance}})
    return verified
