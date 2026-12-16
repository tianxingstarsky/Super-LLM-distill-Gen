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


def _review_speaker(entry, finding):
    quote = finding["quote"]
    if "turns" not in entry:
        if quote not in entry["comment"]:
            raise ValueError("Use a distinct quote from this review")
        return None
    hits = [turn for turn in entry["turns"] if quote in turn["text"]
            and ("call" not in finding or (type(finding["call"]) is int and turn["call"] == finding["call"]))]
    if len(hits) != 1:
        raise ValueError("Anchor each quote to one review turn using its call number")
    return hits[0]


def review_feedback_scores(cases):
    """Score evidenced claims separately from benchmark labels. A blank check stays unknown."""
    summaries = {}
    counts = {}
    for side in ("control", "trial"):
        kinds, speakers = Counter(), Counter()
        checked, affected, material, uncertain, candidates = [], [], [], [], []
        for case in cases:
            key = case["case_id"]
            assessment = case[side]["assessment"]
            if assessment is None:
                continue
            if (not (case[side].get("turns") or case[side].get("comment")) or not isinstance(assessment, dict)
                    or not isinstance(assessment.get("check"), str) or not assessment["check"].strip()
                    or not isinstance(assessment.get("findings"), list)):
                raise ValueError("Provide an independent check and findings for each assessed review")
            checked.append(key)
            impacts, anchors, evidence = set(), set(), []
            for finding in assessment["findings"]:
                if not isinstance(finding, dict):
                    raise ValueError("Expected an anchored review finding")
                quote, kind, impact, reason = (finding.get(k) for k in ("quote", "kind", "impact", "evidence"))
                if (not isinstance(quote, str) or not quote.strip()
                        or not isinstance(reason, str) or not reason.strip()
                        or kind not in ("calculation", "logic", "conditions", "attribution", "counterexample")
                        or impact not in ("material", "minor", "disputed")
                        or (quote.strip(), kind) in anchors):
                    raise ValueError("Use a distinct quote from this review, a category, impact and evidence")
                speaker = _review_speaker(case[side], finding)
                anchors.add((quote.strip(), kind))
                impacts.add(impact)
                if impact != "disputed":
                    kinds[kind] += 1
                    source = ""
                    if speaker:
                        speakers[speaker["role"]] += 1
                        source = f'{speaker["role"]} #{speaker["call"]} '
                    evidence.append(f"{source}{kind} ({impact}): {quote}\n{reason.strip()}")
            if "disputed" in impacts:
                uncertain.append(key)
            if "material" in impacts:
                material.append(key)
            if evidence:
                affected.append(key)
                # Keep each source separate. A follow-up can group several tasks in one coaching turn.
                candidates.append(dict(case_id=key, kind="review_error", evidence="\n\n".join(evidence)))
        counts[side] = set(checked), set(affected)
        summaries[side] = dict(checked=len(checked), unchecked=len(cases) - len(checked),
                               errors=sum(kinds.values()), by_kind=dict(kinds), affected=affected,
                               material=material, disputed=uncertain, coaching_candidates=candidates)
        if cases and "turns" in cases[0][side]:
            summaries[side]["by_role"] = dict(speakers)
    (before, bad_before), (after, bad_after) = counts["control"], counts["trial"]
    paired = before & after
    return dict(**summaries, paired=len(paired), cleared=sorted((bad_before - bad_after) & paired),
                introduced=sorted((bad_after - bad_before) & paired), persistent=sorted(bad_before & bad_after))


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
