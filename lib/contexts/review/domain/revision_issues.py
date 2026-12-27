"""Project the lead's own questions onto the latest draft, without deciding their merit."""
from difflib import SequenceMatcher


def revision_focus(previous, current):
    """Align turns and channels separately. Keep the prior rationale and all grades private."""
    ranges = []
    remaining = 600  # Quote short omissions in full, never truncate an old condition into a new claim.
    for old, new in zip(previous, current, strict=True):
        for field in ("answer", "reasoning"):
            original = list(old[field].values())
            before = [s.strip() for s in original]
            after = [s.strip() for s in new[field].values()]
            if before == after:
                continue
            refs = list(new[field])
            for op, left, right, start, stop in SequenceMatcher(None, before, after).get_opcodes():
                if op == "equal":
                    continue
                if op == "delete":
                    # A lost condition has no current ID. Point at the surviving text on either side.
                    gap = {"near_deletion": refs[max(0, start - 1):stop + 1]}
                    if field == "answer" and remaining:
                        removed = "".join(original[left:right]).strip()
                        if 0 < len(removed) <= remaining:
                            gap["deleted_answer"] = removed
                            remaining -= len(removed)
                    ranges.append(gap)
                else:
                    ranges.append({"changed": [refs[start], refs[stop - 1]]})
    return ranges


def _locations(draft):
    return {key: (turn["turn"], field, text.strip())
            for turn in draft for field in ("user", "reasoning", "answer")
            for key, text in turn[field].items() if text.strip()}


def linked_selections(document, correction):
    """Only explicitly delegated sentences are writable. A watch item is not permission."""
    locations = _locations(document)
    related = {}
    for ref in correction.get("also_repair", []):
        turn, field, text = locations.get(ref, (None, None, None))
        if turn != correction["turn"] or field not in ("answer", "reasoning") or ref in related:
            raise ValueError("invalid_related_sentence")
        if not correction["retain"].strip() or correction["retain"] in text:
            raise ValueError("overlapping_related_sentence")
        related[ref] = {"field": field, "text": text}
    return related


def linked_quote_confirmation(turn, correction):
    """Ask about a mislocated second copy, never infer edit permission from proximity."""
    related = correction.get("also_repair", [])
    quote = correction["defect"]
    if len(related) != 1 or not quote.strip() or not correction["retain"].strip():
        return None
    for field in ("answer", "reasoning"):
        text = "".join(turn[field].values())
        if text.count(quote) != 1 or text.strip() == quote.strip():
            return None
    sentences = next((turn[k] for k in ("answer", "reasoning") if related[0] in turn[k]), None)
    if not sentences or quote in sentences[related[0]] or sentences[related[0]].strip() in quote:
        return None
    return next((ref for ref, text in sentences.items()
                 if quote in text and correction["retain"] not in text), None)


def unchanged_reading_issues(payload):
    """Carry unaddressed findings by exact text, not by a previous draft's line numbers."""
    if payload.get("linked_reading_repair") != 1:
        return []
    unresolved = list(payload.get("reading_peers", ()))
    for revision in payload.get("revisit", ()):
        for issue in revision["questions"]:
            if issue.get("impact") != "material":
                continue
            # A surviving assertion still merits a response even if its counterpart
            # changed. Evidence cited for context can be vindicated without editing.
            matches = [revision["evidence"].get(ref, {}).get("current_matches", [])
                       for ref in issue["references"] if ref.startswith(("A", "R"))]
            if any(matches):
                unresolved.append({**issue, "references": [ref for group in matches for ref in group]})
    return unresolved


def reading_revision_brief(payload):
    """Give the returning editor current locations, including its own earlier assumptions."""
    current = payload["candidate"]["turns"]
    last = payload["prior_revisions"][-1]
    previous = set(_locations(last["draft"]).values())
    changed = [ref for ref, loc in _locations(current).items()
               if loc[1] != "user" and loc not in previous]
    brief = {"changed": changed}
    # Preserving text limits the author's edit. It does not validate the text.
    retained = list(dict.fromkeys(
        patch["retain"] for revision in payload["prior_revisions"]
        for patch in revision["decision"].get("correction", []) if patch.get("retain")
    ))
    if retained:
        brief["previously_protected"] = retained
    pending = unchanged_reading_issues(payload)
    if pending:
        targets = reading_check_targets(current, pending, single_subject=bool(payload.get("watch_subject")))
        brief["open_checks"] = [
            {**target, "concern": issue.get("concern") or issue.get("links")}
            for target, issue in zip(targets, pending)
        ]
    return brief


def _reading_targets(issue, locations):
    # If the answer is implicated, checking only the supporting reasoning cannot clear it.
    refs = [ref for ref in dict.fromkeys(issue["references"]) if ref in locations]
    return [ref for ref in refs if ref.startswith("A")] or [ref for ref in refs if ref.startswith("R")]


def reading_check_targets(document, issues, *, single_subject=False):
    """Describe each missing check in the same order as the lead's outstanding issues."""
    locations = _locations(document)
    targets = []
    for index, issue in enumerate(issues, 1):
        target = {"issue": index}
        refs = _reading_targets(issue, locations)
        if refs:
            target.update(field="checks.claim" if refs[0].startswith("A") else "checks.inference", one_of=refs)
        else:
            target["missing_answer_or_reasoning_reference"] = True
        unknown = [ref for ref in issue["references"] if ref not in locations]
        if unknown:
            target["unknown_references"] = unknown
        if single_subject and refs and (issue.get("source") == "linked_check" or issue.get("impact") == "material"):
            target["if_resolved"] = {"watch.impact": "resolved", "watch.subject": refs[0] if len(refs) == 1 else "one_of"}
        elif issue.get("source") == "linked_check":
            target["if_resolved"] = {"watch.impact": "resolved", "watch.references": refs}
        elif issue.get("impact") == "material":
            target["if_resolved"] = {"watch.impact": "resolved", "watch.references": "include_checked_id"}
        targets.append(target)
    return targets


def reading_check_followup(document, previous, uncovered, *, single_subject=False):
    """Describe one complete resubmission without merging evidence across submissions."""
    groups = {}
    # The same sentence may appear both in a new watch and in an earlier open check.
    # Keep the two numbering spaces separate, including every underlying concern.
    for label, issues in (("issues", uncovered), ("open_checks", previous)):
        for target in reading_check_targets(document, issues, single_subject=single_subject):
            index = target.pop("issue")
            key = (frozenset(target.get("one_of", ())), frozenset(target.get("unknown_references", ())))
            group = groups.setdefault(key, target)
            group.setdefault(label, []).append(index)
            if condition := target.get("if_resolved"):
                # A linked check requires the exact reference, even when a second
                # concern on that sentence would accept a broader explanation.
                if not group.get("if_resolved") or isinstance(condition.get("watch.references"), list):
                    group["if_resolved"] = condition
    pending = [item for item in groups.values() if "issues" in item]
    retained = [item for item in groups.values() if "issues" not in item]
    return {**({"reading_check_targets": pending} if pending else {}),
            **({"reading_checks_to_resubmit": retained} if retained else {})}


def unchecked_reading_issues(document, watch, checks, prior=()):
    """Link a concern to the actual assertion, never to a neighbouring check on the same turn."""
    locations = _locations(document)
    checked = {item[key] for item in checks for key in ("claim", "inference")}
    missing = []

    def covered(issue):
        refs = issue["references"]
        if issue.get("impact") == "style":
            return True
        if issue.get("impact") == "material":
            return False
        return bool(checked.intersection(_reading_targets(issue, locations)) and all(ref in locations for ref in refs))

    for issue in watch:
        if not covered(issue) and issue not in missing:
            missing.append(issue)
    for issue in prior:
        # Reconsideration may retract a substantive concern, but quietly dropping it
        # from the list is not a resolution. Only valid, same-draft locations carry.
        refs = set(_reading_targets(issue, locations))
        if not refs or issue in missing:
            continue
        if issue.get("source") == "linked_check":
            # A single mixed dismissal of the fixed answer and the untouched
            # rationale is not a finding about the untouched statement.
            if not any(other.get("impact") == "resolved" and other["references"] == issue["references"]
                       and covered(other) for other in watch):
                missing.append(issue)
        elif issue.get("impact") == "material":
            if not any(other.get("impact") == "resolved" and covered(other)
                       and refs.intersection(other["references"], checked) for other in watch):
                missing.append(issue)
        elif not refs.intersection(checked):
            missing.append(issue)
    return missing


def _linked_checks(decision, locations, *, identify_target=False):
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
                        issue = {"concern": check["test"], "references": refs}
                        if identify_target:
                            issue.update(selected=ref, previous_defect=defect)
                        yield issue
                        # Both channels may contain the same phrase. Only the
                        # current draft tells us which occurrence disappeared.
                        if not identify_target:
                            break


def reading_peers(trail):
    """Find the other side of a check after an edit. A link alone never grants edit rights."""
    pending = {}
    for entry in trail:
        evidence = entry["evidence"]
        for issue in entry["questions"]:
            selected = issue.get("selected")
            if not selected or evidence[selected]["current_matches"]:
                continue
            _, inference, claim = issue["references"]
            peer = evidence.get(inference if selected == claim else claim)
            if not peer:
                continue
            # Matches use text, field and turn, even when an earlier edit renumbered a sentence.
            for ref in peer["current_matches"]:
                question = pending.setdefault(ref, {"source": "linked_check", "references": [ref],
                                                    "quote": peer["quote"], "links": []})
                link = {"concern": issue["concern"], "previous_defect": issue["previous_defect"]}
                if link not in question["links"]:
                    question["links"].append(link)
    return list(pending.values())


def revisit_issues(revisions, current, *, track_peers=False):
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
        questions.extend(_linked_checks(decision, locations, identify_target=track_peers))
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
