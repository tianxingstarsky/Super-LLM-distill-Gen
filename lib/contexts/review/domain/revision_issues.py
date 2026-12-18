"""Project the lead's own questions onto the latest draft, without deciding their merit."""


def _locations(draft):
    return {key: (turn["turn"], field, text.strip())
            for turn in draft for field in ("user", "reasoning", "answer")
            for key, text in turn[field].items() if text.strip()}


def _linked_checks(decision, locations):
    """An edit can target just the answer while the check also implicates the reasoning."""
    for correction in decision["correction"]:
        defect = correction["defect"].strip()
        if not defect:
            continue
        for check in decision["checks"]:
            refs = [check["premise"], check["inference"], check["claim"]]
            for ref in refs[1:]:
                if ref in locations:
                    turn, _, quote = locations[ref]
                    if turn == correction["turn"] and (defect in quote or quote in defect):
                        yield {"concern": check["test"], "references": refs}
                        break


def revisit_issues(revisions, current):
    """Use the actual versions, including full rewrites. Old line numbers are draft-local."""
    latest = _locations(current)
    by_quote = {}
    for key, location in latest.items():
        by_quote.setdefault(location, []).append(key)
    trail = []
    for index, revision in enumerate(revisions):
        draft = revision["draft"]
        after = revisions[index + 1]["draft"] if index + 1 < len(revisions) else current
        decision = revision["decision"]
        locations = _locations(draft)
        changed = [{"turn": before["turn"], "field": field}
                   for before, updated in zip(draft, after) for field in ("reasoning", "answer")
                   if before[field] != updated[field]]
        questions = list(decision.get("watch", []))
        questions.extend(_linked_checks(decision, locations))
        for check in (revision.get("delivery") or {}).get("checks", []):
            if not check["ok"]:
                questions.append({"source": "delivery", "concern": check["test"],
                                  "references": [ref.strip() for ref in check["quote"].split(",")]})
        # Keep unanswered and superseded concerns available together. Even a vanished
        # quote can survive in paraphrase, and an unchanged one can be vindicated.
        evidence = {}
        for question in questions:
            for ref in question["references"]:
                if ref in locations:
                    location = locations[ref]
                    evidence[ref] = {"quote": location[2], "current_matches": by_quote.get(location, [])}
        trail.append({"draft": index + 1, "changed_in_next": changed, "questions": questions,
                      "prior_reason": decision.get("reason") or decision.get("reasoning")
                      or revision["guidance"].get("guidance"), "evidence": evidence})
    return trail
