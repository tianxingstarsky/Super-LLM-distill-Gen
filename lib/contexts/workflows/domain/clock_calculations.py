"""Recalculate explicit minute offsets in clock equations and adjacent timetable rows."""
import re

from .tutor_calculation import calculate


_TIME = r"(?:[01]?[0-9]|2[0-3])[:：][0-5][0-9]"
_MINUTES = r"(?:分钟?|min(?:ute)?s?\b)"
_INLINE = re.compile(
    rf"(?:\*\*)?(?<![0-9:])(?P<base>{_TIME})(?:\*\*)?\s*"
    rf"(?P<delta>[+−-][0-9() \t+−*/×÷-]{{1,128}})(?:{_MINUTES})?\s*[=＝]\s*"
    rf"(?:\*\*)?(?P<stated>{_TIME})(?![0-9:]|\s*[+−*/×÷-]\s*[0-9])(?:\*\*)?", re.I)
_STEP = re.compile(
    rf"(?P<op>加|减|[+−-]|add|subtract|plus|minus)\s*(?P<count>[0-9]{{1,4}})\s*{_MINUTES}", re.I)
_OPERATORS = str.maketrans("−×÷", "-*/")


def _minutes(clock):
    hour, minute = map(int, re.split("[:：]", clock))
    return hour * 60 + minute


def _observation(base, delta, stated, span, source):
    normalized = delta.translate(_OPERATORS)
    if "**" in normalized or "//" in normalized:
        return
    try:
        result = int(calculate(f"{_minutes(base)} {normalized}"))
    except ValueError:
        return  # A fractional minute cannot be compared at this precision.
    result %= 24 * 60
    actual = _minutes(stated)
    values = [f"{m // 60}:{m % 60:02d}" for m in (result, actual)]
    return {"span": span, "equation": source, "expression": f"{base} {delta[0]} {delta[1:].strip()} min",
            "base": base, "stated": stated, "same_day_delta_minutes": actual - _minutes(base), "values": values,
            "status": "match" if result == actual else "mismatch"}


def _timed_row(line):
    if "|" not in line:
        return
    cells = [cell.strip().strip("*").strip() for cell in line.strip().strip("|").split("|")]
    times = [i for i, cell in enumerate(cells) if re.fullmatch(_TIME, cell)]
    if len(times) != 1:
        return
    index = times[0]
    steps = [step for cell in cells for step in _STEP.finditer(cell)]
    step = steps[0] if len(steps) == 1 and steps[0].start() == 0 else None
    return (len(cells), index), cells[index], step


def clock_checks(text: str):
    """An unsigned timetable entry anchors the next step without asserting a calculation."""
    previous = None
    offset = 0
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        span = [offset, offset + len(line)]
        for match in _INLINE.finditer(line):
            at = [offset + match.start(), offset + match.end()]
            if check := _observation(*match.groups(), at, match[0]):
                yield check
        row = _timed_row(line)
        if row and previous and row[0] == previous[0] and (step := row[2]):
            sign = "+" if step["op"].lower() in ("+", "加", "plus", "add") else "-"
            if check := _observation(previous[1], sign + step["count"], row[1], span, line):
                basis = previous[2]
                yield {**check, "basis_span": basis, "previous_row": text[slice(*basis)]}
        previous = (row[0], row[1], span) if row else None
        offset += len(raw)
