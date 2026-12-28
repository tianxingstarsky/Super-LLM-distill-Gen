"""Independent per-turn checks on the exact visible conversation."""

import re

from lib.domain.workflow_quality import text_issue
from .candidate_content import candidate_digest


_BOUNDARY = re.compile(r"(?<=[。？！\n])(?=\S)|(?<=[.!?])(?= [^\s])")
_DOTTED_WORD = re.compile(r"(?<![a-z0-9])([a-z]+(?:\.[a-z]+)*)\.\Z", re.ASCII | re.I)


def _continues_after_period(text, stop):
    # pySBD covers titles, figures and numbered references. Its English
    # vocabulary misses statistical column names in mixed-language tables.
    from pysbd.lang.english import English

    match = _DOTTED_WORD.search(text, max(0, stop - 24), stop)
    if not match:
        return False
    word = match[1].lower()
    following = text[stop + 1]  # The boundary guarantees one space and a non-space.
    if word in English.Abbreviation.NUMBER_ABBREVIATIONS:
        return following.isdigit()
    if word in English.Abbreviation.PREPOSITIVE_ABBREVIATIONS or word in {"e.g", "i.e", "figs", "eq", "eqs"}:
        return True
    return word in {"avg", "std", "dev", "min", "max", "al", "etc", "ref", "refs"} and not following.isupper()


def review_fragments(text, *, version=1):
    """Keep exact source slices. Frozen reviews retain their original v1 IDs."""
    if version == 1:
        return _BOUNDARY.split(text)
    if version != 2:
        raise ValueError("unsupported_review_fragment_version")
    parts = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        stop = match.start()
        if text[stop - 1] == "." and _continues_after_period(text, stop):
            continue
        parts.append(text[start:stop])
        start = stop
    parts.append(text[start:])
    return parts


def _numbered(text, prefix, version):
    return {f"{prefix}.{i}": part for i, part in enumerate(review_fragments(text, version=version), 1)}


def answer_lines(answer):
    """Project the original layout onto fragment IDs, including blank lines and indentation."""
    lines = [[]]
    for ref, text in answer.items():
        for chunk in text.splitlines(keepends=True):
            if chunk.strip():
                lines[-1].append(ref)
            if chunk.endswith(("\n", "\r")):
                lines.append([])
    return lines


def review_document(messages, *, version=1):
    """Keep chronology, but separate each speaker and both native answer channels."""
    turns, context, user = [], [], None
    for message in messages:
        # Checkpoints store sorted JSON keys. Keep the same role-first wire
        # order on replay so a tool lookup does not buy a second review.
        message = {"role": message["role"], **message}
        if message["role"] == "user":
            if user is not None:
                context.append(user)
            user = message
        elif message["role"] == "assistant" and not message.get("tool_calls"):
            n = len(turns) + 1
            turns.append({"turn": n, "context": context,
                "user": _numbered(user["content"] if user else "", f"U{n}", version),
                "reasoning": _numbered(message.get("reasoning_content", ""), f"R{n}", version),
                "answer": _numbered(message["content"], f"A{n}", version)})
            context, user = [], None
        else:
            context.append(message)
    return turns


def delivery_document(record, *, reasoning=False):
    turns = review_document(record["messages"])
    if not reasoning:
        for turn in turns:
            del turn["reasoning"]
    return {"turns": turns, **({"tools": record["tools"]} if record.get("tools") else {})}


def answer_sections(answer):
    """Assign every nonempty answer fragment once, keeping a heading with the following prose."""
    sections, block = [], {}
    for ref, text in answer.items():
        if text.strip():
            block[ref] = text
        if not block or not re.search(r"\n[ \t\r]*\n", text):
            continue
        prose = "".join(block.values()).strip()
        if (prose.startswith("#") and "\n" not in prose) or prose.endswith(("：", ":")):
            continue
        sections.append(block)
        block = {}
    if block:
        sections.append(block)
    return sections


_ACCEPTABLE_FINDINGS = ("supported", "reasonable_estimate", "conditional")
_VISUAL_FINDINGS = (*_ACCEPTABLE_FINDINGS, "wrong_reading", "unsupported_claim", "inherited_error", "other_error")
_DOCUMENT_FINDINGS = (*_ACCEPTABLE_FINDINGS, "unsupported_claim", "unsupported_causality", "inherited_error", "other_error")


def _document_sections(turns):
    return {next(iter(section)): section for turn in turns for section in answer_sections(turn["answer"])}


def document_decisions(raw, *, assigned_turns=None):
    """Project a single categorical decision to the existing review receipt.

    Preserve any explicit vote so a conflict in an older response still fails.
    """
    if assigned_turns is not None:
        sections = _document_sections(assigned_turns)
        received = raw.get("checks") if isinstance(raw, dict) else None
        if not isinstance(received, dict) or received.keys() != sections.keys():
            raise ValueError("unexamined_document_section")
        collected = []
        for first, allowed in sections.items():
            submitted = received[first]
            if not isinstance(submitted, list) or not submitted:
                raise ValueError("unexamined_document_section")
            for check in submitted:
                if (not isinstance(check, dict) or "ok" in check or not isinstance(check.get("quote"), str)
                        or check["quote"] not in allowed):
                    raise ValueError("invalid_delivery_check")
                collected.append(check)
        raw = index_delivery_checks({**raw, "checks": collected}, assigned_turns)
    if not isinstance(raw, dict) or not isinstance(raw.get("checks"), list):
        return raw
    checks = []
    for check in raw["checks"]:
        if isinstance(check, dict) and "ok" not in check and check.get("finding") in _DOCUMENT_FINDINGS:
            check = {**check, "ok": check["finding"] in _ACCEPTABLE_FINDINGS}
        checks.append(check)
    return {**raw, "checks": checks}


def delivery_schema(*, reasoning=False, turns=(), retain_by_id=False, visual=False, turn_from_quote=False,
                    document=False, finding_only=False, section_slots=False):
    check = {"turn": {"type": "integer"}, "ok": {"type": "boolean"},
             "quote": {"type": "string"}, "test": {"type": "string"}}
    if visual or document:
        # Identify the vulnerable assertion and its provenance before judging it.
        basis = ("State the user or source evidence for this claim, its limits and any missing premise."
                 if document else "Point, tick, unit or other visual support. State what is missing.")
        check = {key: check[key] for key in ("turn", "quote")} | {
            "basis": {"type": "string", "description": basis},
            "depends_on": {"type": "integer", "minimum": 0,
                           "description": ("Premise turn or 0 if independent. For an inherited error within one "
                                           "turn cite the earlier faulty A reference in basis." if document else
                                           "Turn providing the premise, or 0 if independent. Inherited errors must name an earlier turn.")},
            "test": check["test"],
            "finding": {"type": "string", "enum": list(_DOCUMENT_FINDINGS if document else _VISUAL_FINDINGS)},
            "ok": check["ok"]}
        if turn_from_quote or section_slots:
            del check["turn"]
        if document and (finding_only or section_slots):
            del check["ok"]
    if reasoning:
        check["inference"] = {"type": "string"}
    for name, field in (("quote", "answer"), ("inference", "reasoning")):
        if name in check:
            refs = [k for turn in turns for k, v in turn[field].items() if v.strip()]
            if 0 < len(refs) <= 150:
                check[name]["enum"] = refs
    fields = {"checks": {"type": "array", "items": {"type": "object", "properties": check,
              "required": list(check), "additionalProperties": False}},
              "anchor": {"type": "string"}, "retain": {"type": "string"}, "guidance": {"type": "string"}}
    if (visual or document) and turns:
        fields["checks"]["description"] = (
            f"Cover every turn from 1 to {len(turns)}, even after an error. "
            "For follow-ups, check whether the reply carries forward the same assumption.")
        if document:
            fields["checks"]["description"] += " Check distinct consequential claims separately within a turn."
    if retain_by_id:
        fields["retain"]["description"] = "One other correct answer reference in the failed turn, or empty."
        if "enum" in check["quote"]:
            fields["retain"]["enum"] = ["", *check["quote"]["enum"]]
    if section_slots:
        # Each paragraph owns its choice of claim(s). A global minimum length
        # would still allow repeated checks of the same paragraph.
        slots = {}
        item = fields["checks"]["items"]
        for first, refs in _document_sections(turns).items():
            scoped = {**check, "quote": {"type": "string", "enum": list(refs)}}
            slots[first] = {"type": "array", "minItems": 1, "items": {**item, "properties": scoped}}
        fields["checks"] = {"type": "object", "properties": slots, "required": list(slots),
                            "additionalProperties": False}
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _references(value):
    return [key.strip() for key in value.split(",")]


def _located(value, sentences):
    # Some local engines supply several IDs even with a single-choice schema.
    keys = _references(value)
    return len(keys) == len(set(keys)) and all(sentences.get(key, "").strip() for key in keys)


def index_delivery_checks(raw, turns):
    """Resolve each unique answer ID from the submitted draft, never from depends_on."""
    if not isinstance(raw, dict) or not isinstance(raw.get("checks"), list):
        raise ValueError("invalid_delivery_submission")
    index = {key: turn["turn"] for turn in turns for key, text in turn["answer"].items() if text.strip()}
    checks = []
    for check in raw["checks"]:
        if (not isinstance(check, dict) or "turn" in check or not isinstance(check.get("quote"), str)
                or check["quote"] not in index):
            raise ValueError("invalid_delivery_check")
        checks.append({**check, "turn": index[check["quote"]]})
    return {**raw, "checks": checks}


def _source_excerpt(excerpt, answer, rejected):
    """Resolve a rendered bold list back to a unique, contiguous source span."""
    original = "".join(answer.values())
    if excerpt in original:
        return excerpt
    # A reviewer may describe several indexed excerpts. Never send its
    # paraphrase to the author. Resolve every cited ID against this turn.
    keys = re.findall(r"(?<![A-Za-z0-9])[URA][0-9]+\.[0-9]+(?![0-9])", excerpt)
    if keys:
        if any(key in rejected or not answer.get(key, "").strip() for key in keys):
            return excerpt
        return [answer[key] for key in dict.fromkeys(keys)]
    rendered, positions = [], []
    for match in re.finditer(r"(?m)^- (?=\*\*)|\*\*|\r?\n|.", original):
        if len(match[0]) == 1 and match[0] != "\n":
            rendered.append(match[0])
            positions.append(match.start())
    text = "".join(rendered)
    start = text.find(excerpt)
    if start < 0 or start != text.rfind(excerpt):
        return excerpt  # next_hint rejects any excerpt absent from the original.
    left, right = positions[start], positions[start + len(excerpt) - 1] + 1
    if original[:left].endswith("**"):
        left -= 2
    if original[right:].startswith("**"):
        right += 2
    return original[left:right]


def inspect_delivery(raw, record, *, reasoning=False, retain_by_id=False, visual=False, document=False,
                     recheck_refs=()):
    """Reject incomplete or misattributed decisions. Only send back an evidenced defect."""
    schema = delivery_schema(reasoning=reasoning, visual=visual, document=document)
    per_claim = visual or document
    answers = review_document(record["messages"])
    if (not answers or not isinstance(raw, dict) or set(raw) != set(schema["required"])
            or not isinstance(raw["checks"], list) or (not per_claim and len(raw["checks"]) != len(answers))
            or any(not isinstance(raw[k], str) or "\x00" in raw[k] for k in ("anchor", "retain", "guidance"))):
        raise ValueError("invalid_delivery_submission")
    fields = set(schema["properties"]["checks"]["items"]["required"])
    failed = None
    covered, decisions, local_links = set(), {}, []
    for index, check in enumerate(raw["checks"], 1):
        n = check.get("turn") if per_claim and isinstance(check, dict) else index
        if type(n) is not int or not 1 <= n <= len(answers):
            raise ValueError("invalid_delivery_check")
        answer = answers[n - 1]
        covered.add(n)
        if (not isinstance(check, dict) or set(check) != fields or type(check["turn"]) is not int
                or check["turn"] != n or type(check["ok"]) is not bool
                or any(text_issue(check[k]) for k in fields - {"turn", "ok", "depends_on"})
                or not _located(check["quote"], answer["answer"])
                or document and check["quote"] not in answer["answer"]
                or reasoning and not _located(check["inference"], answer["reasoning"])):
            raise ValueError("invalid_delivery_check")
        if per_claim:
            error = "inconsistent_document_delivery_check" if document else "inconsistent_visual_delivery_check"
            link, finding = check["depends_on"], check["finding"]
            if (type(link) is not int or not 0 <= link <= n
                    or finding not in (_DOCUMENT_FINDINGS if document else _VISUAL_FINDINGS)
                    or finding == "inherited_error" and not (0 < link < n or document and link == n)
                    or check["ok"] != (finding in _ACCEPTABLE_FINDINGS)):
                raise ValueError(error)
            if finding == "inherited_error" and link == n:
                local_links.append((answer["answer"], check))
            for ref in _references(check["quote"]):
                if decisions.setdefault(ref, check["ok"]) != check["ok"]:
                    raise ValueError(error)
        if not check["ok"] and (failed is None or n < failed["turn"]):
            failed = check
    if len(covered) != len(answers):
        raise ValueError("invalid_delivery_submission")
    if document and not failed and set(recheck_refs).difference(decisions):
        raise ValueError("unexamined_document_reference")
    # A later sentence may rely on an earlier error within the same turn.
    # Compare source order, not the order in which the reader reported it.
    for text, check in local_links:
        refs = set(re.findall(r"(?<![A-Za-z0-9])A[0-9]+\.[0-9]+(?![A-Za-z0-9])", check["basis"]))
        order = list(text)
        earlier = order[:order.index(check["quote"])]
        if not any(ref in refs and decisions.get(ref) is False for ref in earlier):
            raise ValueError("inconsistent_document_delivery_check")
    if document and not failed and any(
            decisions.keys().isdisjoint(section)
            for answer in answers for section in answer_sections(answer["answer"])):
        raise ValueError("unexamined_document_section")
    if failed is None and any(raw[k] for k in ("anchor", "retain", "guidance")):
        raise ValueError("contradictory_delivery_approval")
    if failed and retain_by_id and raw["retain"]:
        ref = raw["retain"]
        if (not answers[failed["turn"] - 1]["answer"].get(ref, "").strip()
                or ref in _references(failed["quote"]) or decisions.get(ref) is False):
            raise ValueError("invalid_delivery_retained_reference")
    return {"passed": failed is None, "candidate_sha256": candidate_digest(record),
            "raw_response": raw, "response_sha256": candidate_digest(raw)}


def delivery_recheck_refs(attempts, messages):
    """Point at still-present claims, never copy an old grade or a superseded reading."""
    current = review_document(messages)
    due = set()
    for attempt in attempts:
        pending = [c for c in attempt.get("delivery", {}).get("raw_response", {}).get("checks", [])
                   if not c["ok"]]
        if not pending:
            continue
        old = review_document(attempt["payload"]["messages"])
        for check in pending:
            turn = check["turn"] - 1
            for ref in _references(check["quote"]):
                text = old[turn]["answer"][ref].strip()
                due.update(key for key, value in current[turn]["answer"].items() if text == value.strip())
    return sorted(due)


visual_recheck_refs = delivery_recheck_refs  # Public name used by earlier image review clients.


def _user_anchor(anchor, turns, *, allow_excerpt=False):
    """Recover a contiguous user excerpt only when every cited span matches."""
    if not anchor.startswith("U") or any(anchor in "".join(t["user"].values()) for t in turns):
        return anchor
    # A reviewer may decorate its verbatim user quotes with their source IDs.
    # Never drop an intervening condition, ignore trailing prose, or join users.
    parts = re.split(r"\s*[;；]\s*(?=U\d+\.\d+)", anchor)
    first = re.match(r"U([1-9]\d{0,5})\.([1-9]\d{0,5})(?!\d)", parts[0])
    if not first:
        return anchor
    turn, start = map(int, first.groups())
    if turn > len(turns):
        return anchor
    fragments = []
    for index, part in enumerate(parts, start):
        key = f"U{turn}.{index}"
        source = turns[turn - 1]["user"].get(key)
        if not source or not part.startswith(key):
            return anchor
        quote = part[len(key):].strip()
        if quote and quote not in (f'“{source.strip()}”', f'"{source.strip()}"'):
            if not allow_excerpt:
                return anchor
            quoted = re.fullmatch(r'[:：]?\s*(?:"(.+)"|“(.+)”)', quote, re.DOTALL)
            if not quoted or not (excerpt := quoted[1] or quoted[2]).strip() or excerpt not in source:
                return anchor
        fragments.append(source)
    return "".join(fragments).strip()


def delivery_feedback(submission, record, *, retain_by_id=False):
    """Adapt a refusal to the existing source- and chronology-checked hint contract."""
    raw = submission["raw_response"]
    failed = min((c for c in raw["checks"] if not c["ok"]), key=lambda check: check["turn"])
    turns = review_document(record["messages"])[:failed["turn"]]
    answer = turns[-1]["answer"]
    anchor = raw["anchor"]
    if retain_by_id:
        anchor = _user_anchor(anchor, turns, allow_excerpt=bool(submission.get("independent_basis")))
    rejected = _references(failed["quote"])
    retained = (answer[raw["retain"]] if retain_by_id and raw["retain"] else
                _source_excerpt(raw["retain"], answer, rejected))
    focus = {"turn": failed["turn"], "anchor": anchor, "defect": answer[rejected[0]], "retain": retained}
    if submission.get("independent_basis"):
        # Only transmit the author's own words from this turn. A later user
        # correction or an alternative proposed by the reader is not evidence.
        refs = {c["quote"] for c in raw["checks"] if not c["ok"] and c["turn"] == failed["turn"]}
        focus["disputed"] = [text for ref, text in answer.items() if ref in refs]
    return {"verdict": {"keep": False}, "task_notes": [raw["guidance"]] if raw["guidance"].strip() else [],
            "focus": focus}

def delivery_quote_options(turns, submission):
    """A rejected answer cannot also be its own preservation instruction."""
    failures = [c for c in submission["checks"] if not c["ok"]]
    turn = min(c["turn"] for c in failures)
    excluded = {ref for check in failures for ref in _references(check["quote"])}
    anchors = {key: text.strip() for item in turns[:turn] for key, text in item["user"].items()
               if text.strip() and text.strip() != "<image>"}
    retain = {key: key for key, text in turns[turn - 1]["answer"].items()
              if text.strip() and key not in excluded}
    return {"anchor": anchors, "retain": retain}
