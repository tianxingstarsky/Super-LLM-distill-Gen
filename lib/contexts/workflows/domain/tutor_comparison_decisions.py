"""Compare the same held-out review decisions. Never infer correctness from release counts."""


def compare_decisions(expected, baseline, candidate):
    if not expected or set(expected) != set(baseline) or set(expected) != set(candidate):
        raise ValueError("Both batches and independent labels must cover the same cases")
    if any(label not in ("PASS", "REVISE_TEACHER") for label in expected.values()):
        raise ValueError("Expected PASS or REVISE_TEACHER decisions")
    improvements, regressions, unresolved = [], [], []
    for key, label in expected.items():
        if candidate[key] != label:
            (regressions if baseline[key] == label else unresolved).append(key)
        elif baseline[key] != label:
            improvements.append(key)
    # A win on one case cannot cancel a new false acceptance on another.
    balanced = len(set(expected.values())) == 2
    complete = all(decision is not None for decision in [*baseline.values(), *candidate.values()])
    recommend = bool(improvements) and not regressions and balanced and complete
    return dict(total=len(expected), balanced=balanced, complete=complete,
                baseline_correct=sum(baseline[k] == label for k, label in expected.items()),
                candidate_correct=sum(candidate[k] == label for k, label in expected.items()),
                improvements=improvements, regressions=regressions, unresolved=unresolved,
                recommendation="evaluate_further" if recommend else "keep_baseline")
