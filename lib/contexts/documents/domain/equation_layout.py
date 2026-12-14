"""Conservative checks for numbered displays and aligned pairs of small glyphs."""
import re
from collections import Counter


def equation_marks(glyphs):
    """Observe typesetting, not semantics. Ambiguous marks are left for review."""
    ordered = sorted(glyphs, key=lambda g: g["x0"])
    if not ordered:
        return {}
    size = max(g["size"] for g in ordered)
    marks = {}
    right = len(ordered) - 1
    # Only a separated parenthesized label at the far right of the display.
    for i in range(right - 2, max(0, right - 10), -1):
        if ordered[i]["x0"] - ordered[i - 1]["x1"] < size:
            continue
        label = "".join(g["text"] for g in ordered[i:])
        found = re.fullmatch(r"\((\d+(?:\.\d+)*[a-z]?)\)", label)
        if found:
            marks["number"] = found[1]
            break
    pairs = []
    for a, b in zip(ordered, ordered[1:]):
        if (a["size"] < size * .88 and abs(a["x0"] - b["x0"]) < .12 * a["size"]
                and abs(a["top"] - b["top"]) > .55 * a["size"] and a["size"] == b["size"]
                and a["text"] == b["text"] and re.fullmatch("[a-zA-Z0-9]", a["text"])):
            pairs.append(a["text"])
    if pairs:
        marks["stacked"] = pairs
    digits = Counter(g["text"] for g in ordered if re.fullmatch("[0-9]", g["text"]))
    if digits:
        marks["digits"] = dict(digits)
    return marks


def mark_disagreements(marks, transcript):
    """Flag losses for review without silently changing the model's math."""
    issues = []
    number = marks.get("number")
    if number and not re.search(r"\\tag\s*\{\s*" + re.escape(number) + r"\s*\}", transcript):
        issues.append("equation_label_disagrees")
    for text, count in Counter(marks.get("stacked", ())).items():
        for script in ("_", "^"):
            pattern = re.escape(script) + r"\s*(?:\{\s*)?" + re.escape(text) + r"(?![a-zA-Z0-9])"
            if len(re.findall(pattern, transcript)) < count:
                issues.append("check_stacked_glyph:" + script + text)
    if marks.get("digits") and Counter(re.findall("[0-9]", transcript)) != marks["digits"]:
        issues.append("check_equation_digits")
    return issues
