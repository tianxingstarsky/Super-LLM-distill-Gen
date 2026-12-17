"""Checks on one attributed statement. A critic's error is never attributed to the author."""
from bisect import bisect_right
from itertools import accumulate
import re

from .guided_answers import number
from .guided_training_targets import GuidedTargetHeld
from .tutor_corrections import declared_result
from .tutor_math_evidence import math_delivery_conflicts, normalized_products


def statement_checks(question, text, earlier=()):
    # The plain parser can otherwise read only the suffix of 14·1260/126.
    return math_delivery_conflicts(question, normalized_products(text),
                                   prior_drafts=[normalized_products(d) for d in earlier])


def reference_check(question, draft, reference):
    return reference_observation(question, draft, reference)["status"]


def reference_observation(question, draft, reference):
    """The declared value is a parser observation, never an endorsement of either answer."""
    expected = number(reference)
    if expected is None:
        return {"status": "unresolved", "extracted": None}
    try:
        result = declared_result(question, draft)
    except GuidedTargetHeld:
        result = None
    if result is None:
        return {"status": "unresolved", "extracted": None}
    return {"status": "matched" if result == expected else "mismatched", "extracted": str(result)}


def disputed_passages(draft, observation, *, across_lines=False):
    """Only point back to source text. Never turn a critic's paraphrase into a quotation."""
    def plain(text):
        return re.sub(r"\s+|\*\*|\\[()]|\$", "", text)

    lines = draft.splitlines()
    visible = [plain(line) for line in lines]
    if across_lines:
        joined = "".join(visible)
        ends = list(accumulate(map(len, visible)))
    excerpts = re.finditer(r'“([^”\n]+)”|"([^"\n]+)"|`([^`\n]+)`|(?m:^[ \t]*>[ \t]*([^\n]+))',
                           observation)
    matched = {}
    for excerpt in excerpts:
        quote = next(s for s in excerpt.groups() if s).strip().strip('"“”')
        fragment = plain(quote)
        if len(fragment) < 4:
            continue
        # Markdown emphasis and inline math delimiters can differ. Only emit an
        # unambiguous line copied from the draft, never the normalized lookup text.
        hits = [n for n, line in enumerate(visible) if fragment in line]
        if len(hits) == 1:
            n = hits[0]
            matched[n] = {"line": n + 1, "quote": lines[n]}
        elif across_lines and not hits:
            # A reviewer may quote a sentence and display math as one line.
            # Return the actual lines only for one exact, unambiguous match.
            start = joined.find(fragment)
            if start >= 0 and joined.find(fragment, start + 1) < 0:
                first = bisect_right(ends, start)
                last = bisect_right(ends, start + len(fragment) - 1)
                for n in range(first, last + 1):
                    matched[n] = {"line": n + 1, "quote": lines[n]}
    return [matched[key] for key in sorted(matched)]


def possible_reinterpretation(feedback):
    """A rationale that excuses a false claim merits examination, never automatic rejection."""
    return bool(re.search(r"\b(?:false|garbled|untrue|inaccurate|counterexample)\b|字面.{0,8}不成立|反例|错误断言",
                          feedback, re.I)
                and re.search(r"harmless|loose wording|intended|ordinary (?:contextual )?reading|"
                              r"wording (?:issue|blemish)|本意|无伤大雅|只是措辞|按通常理解", feedback, re.I))


def ordered_step_verdict(content):
    """Recognize the same two terminal fields in either order on a parsing copy."""
    reason, _, index = content.strip().rpartition("\n")
    reason, _, decision = reason.rstrip().rpartition("\n")
    if (decision.strip() in ("REVISE_TEACHER", "REVISE_TEACHER A")
            and re.fullmatch(r"FIRST_ERROR[ \t]+(?:[0-9]{1,6}|\[[0-9]{1,6}\])", index)
            and reason.strip() and "FIRST_ERROR" not in reason):
        return "\n".join((reason, index, decision))
    return content


def first_error(review, count, *, version=2):
    """Never infer the first wrong step from a correct answer or an unlocated objection."""
    if version == 2:
        text = review.get("model_feedback", review["feedback"]).strip()
        if review["decision"] == "PASS":
            return -1 if text and "FIRST_ERROR" not in text else None
        if review["decision"] != "REVISE_TEACHER" or text.count("FIRST_ERROR") != 1:
            return None
        reason, _, line = text.rpartition("\n")
        # A prefix reader may put the requested index on its own line. Require
        # adjacent final lines and substantive grounds before either spelling.
        if "prefix_before" in review.get("assessment_audit", {}) and reason.endswith("\nFIRST_ERROR"):
            reason, _, _ = reason.rpartition("\n")
            line = "FIRST_ERROR " + line
        marker = re.fullmatch(r"FIRST_ERROR[ \t]+(?:([0-9]{1,6})|\[([0-9]{1,6})\])", line)
        if not reason.strip() or not marker:
            return None
        index = int(marker[1] or marker[2])
        return index if index < count else None
    if version != 1:
        raise ValueError("Unknown step index format")
    # Reproduce the original decision when authenticating the first recorded pilot.
    if review["decision"] == "PASS":
        return -1
    if review["decision"] != "REVISE_TEACHER":
        return None
    text = review["feedback"].strip()
    markers = re.findall(r"(?m)^FIRST_ERROR[ \t]+([0-9]{1,6})[ \t]*$", text)
    if len(markers) != 1 or not text.rpartition("\n")[0].strip():
        return None
    index = int(markers[0])
    return index if index < count else None
