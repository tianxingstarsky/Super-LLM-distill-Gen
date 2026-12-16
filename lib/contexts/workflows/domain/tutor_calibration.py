"""Independent measurements for first-error detection and single-author revisions."""
from collections import Counter

from .reasoning_bank import verdict_only


def benchmark_scores(predictions, labels):
    if not isinstance(labels, dict) or not predictions or {r["case_id"] for r in predictions} != set(labels):
        raise ValueError("Provide exactly one label for every frozen case")
    if len(predictions) != len(labels):
        raise ValueError("Duplicate benchmark cases")
    results = []
    for row in predictions:
        expected = labels[row["case_id"]]
        if type(expected) is not int or not -1 <= expected < row["step_count"]:
            raise ValueError("Expected -1 or the zero-based index of the first erroneous step")
        results.append(dict(row, expected=expected, exact=row["prediction"] == expected,
                            original_exact=row["original_prediction"] == expected))
    return dict(total=len(results), original_exact=sum(r["original_exact"] for r in results),
                exact=sum(r["exact"] for r in results), unresolved=sum(r["prediction"] is None for r in results),
                correct_count=sum(r["expected"] == -1 for r in results),
                correct_kept=sum(r["expected"] == -1 and r["exact"] for r in results),
                errors_detected=sum(r["expected"] >= 0 and r["prediction"] not in (None, -1) for r in results),
                cases=results)


def paired_review_scores(control, trial):
    """Count changes in exact agreement, keeping abstentions and the correct-draft subset visible."""
    comparisons = []
    for a, b in zip(control["cases"], trial["cases"], strict=True):
        if (a["case_id"], a["expected"]) != (b["case_id"], b["expected"]):
            raise ValueError("A paired review requires identical exercises and independent labels")
        comparisons.append(dict(case_id=a["case_id"], expected=a["expected"], control=a["prediction"],
                                trial=b["prediction"], change=int(b["exact"]) - int(a["exact"])))
    gained = sum(row["change"] == 1 for row in comparisons)
    lost = sum(row["change"] == -1 for row in comparisons)
    return dict(control=control, trial=trial, gained=gained, lost=lost, net_exact=gained - lost,
                correct_kept_delta=trial["correct_kept"] - control["correct_kept"], comparisons=comparisons)


_TRANSITIONS = {
    ("failure", "success"): "corrected", ("success", "failure"): "regressed",
    ("success", "success"): "retained", ("failure", "failure"): "still_wrong",
}


def _summary(transitions):
    counts = Counter(transitions)
    return {**{key: counts[key] for key in (*_TRANSITIONS.values(), "pending")},
            "net_corrections": counts["corrected"] - counts["regressed"]}


def _assessment(row):
    tag, evidence = row.get("outcome"), row.get("evidence")
    if tag == "" and evidence == "":
        return ""
    if (tag not in ("success", "failure") or not isinstance(evidence, str) or verdict_only(evidence)
            or evidence.strip().casefold().rstrip(".。！!") in {
                "success", "failure", "成功", "失败", "pass a", "revise_teacher", "revise_teacher a", "review_passed"}):
        raise ValueError("Confirm each outcome with independent evidence or leave both fields empty")
    return tag


def correction_scores(cases):
    """Report the first-to-last change and each edit. Never infer a label from the review."""
    results, edits, changes = [], [], []
    for case in cases:
        drafts = case["drafts"]
        labels = [_assessment(row) for row in drafts]
        transitions = [_TRANSITIONS.get(pair, "pending") for pair in zip(labels, labels[1:])]
        change = _TRANSITIONS.get((labels[0], labels[-1]), "pending") if transitions else "no_revision"
        if not case["complete"]:
            # An interrupted author turn cannot receive credit for an earlier draft.
            change = "pending"
        edits.extend(transitions)
        if change != "no_revision":
            changes.append(change)
        results.append(dict(case_id=case["case_id"], change=change, edits=transitions,
                            first=labels[0] if labels else "", final=labels[-1] if labels else ""))
    return dict(cases=results, edits=_summary(edits), first_to_final=_summary(changes),
                no_revision=len(results) - len(changes))
