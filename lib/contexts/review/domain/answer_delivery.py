"""Independent per-turn checks on the exact visible conversation."""

import re

from lib.domain.workflow_quality import text_issue
from .candidate_content import candidate_digest


def review_fragments(text):
    """Delimiters remain attached. Concatenating the values restores every character."""
    return re.split(r"(?<=[。？！\n])(?=\S)|(?<=[.!?])(?= [^\s])", text)


def _numbered(text, prefix):
    return {f"{prefix}.{i}": part for i, part in enumerate(review_fragments(text), 1)}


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


def review_document(messages):
    """Keep chronology, but separate each speaker and both native answer channels."""
    turns, context, user = [], [], None
    for message in messages:
        if message["role"] == "user":
            if user is not None:
                context.append(user)
            user = message
        elif message["role"] == "assistant" and not message.get("tool_calls"):
            n = len(turns) + 1
            turns.append({"turn": n, "context": context,
                "user": _numbered(user["content"] if user else "", f"U{n}"),
                "reasoning": _numbered(message.get("reasoning_content", ""), f"R{n}"),
                "answer": _numbered(message["content"], f"A{n}")})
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


def delivery_schema(*, reasoning=False, turns=(), retain_by_id=False):
    check = {"turn": {"type": "integer"}, "ok": {"type": "boolean"},
             "quote": {"type": "string"}, "test": {"type": "string"}}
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
    if retain_by_id:
        fields["retain"]["description"] = "One other correct answer reference in the failed turn, or empty."
        if "enum" in check["quote"]:
            fields["retain"]["enum"] = ["", *check["quote"]["enum"]]
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _references(value):
    return [key.strip() for key in value.split(",")]


def _located(value, sentences):
    # Some local engines supply several IDs even with a single-choice schema.
    keys = _references(value)
    return len(keys) == len(set(keys)) and all(sentences.get(key, "").strip() for key in keys)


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


def inspect_delivery(raw, record, *, reasoning=False, retain_by_id=False):
    """Reject incomplete or misattributed decisions. Only send back an evidenced defect."""
    schema = delivery_schema(reasoning=reasoning)
    answers = review_document(record["messages"])
    if (not answers or not isinstance(raw, dict) or set(raw) != set(schema["required"])
            or not isinstance(raw["checks"], list) or len(raw["checks"]) != len(answers)
            or any(not isinstance(raw[k], str) or "\x00" in raw[k] for k in ("anchor", "retain", "guidance"))):
        raise ValueError("invalid_delivery_submission")
    fields = set(schema["properties"]["checks"]["items"]["required"])
    failed = None
    for n, (check, answer) in enumerate(zip(raw["checks"], answers, strict=True), 1):
        if (not isinstance(check, dict) or set(check) != fields or type(check["turn"]) is not int
                or check["turn"] != n or type(check["ok"]) is not bool
                or any(text_issue(check[k]) for k in fields - {"turn", "ok"})
                or not _located(check["quote"], answer["answer"])
                or reasoning and not _located(check["inference"], answer["reasoning"])):
            raise ValueError("invalid_delivery_check")
        if not check["ok"] and failed is None:
            failed = check
    if failed is None and any(raw[k] for k in ("anchor", "retain", "guidance")):
        raise ValueError("contradictory_delivery_approval")
    if failed and retain_by_id and raw["retain"]:
        ref = raw["retain"]
        if (not answers[failed["turn"] - 1]["answer"].get(ref, "").strip()
                or ref in _references(failed["quote"])):
            raise ValueError("invalid_delivery_retained_reference")
    return {"passed": failed is None, "candidate_sha256": candidate_digest(record),
            "raw_response": raw, "response_sha256": candidate_digest(raw)}


def _user_anchor(anchor, turns):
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
            return anchor
        fragments.append(source)
    return "".join(fragments).strip()


def delivery_feedback(submission, record, *, retain_by_id=False):
    """Adapt a refusal to the existing source- and chronology-checked hint contract."""
    raw = submission["raw_response"]
    failed = next(c for c in raw["checks"] if not c["ok"])
    turns = review_document(record["messages"])[:failed["turn"]]
    answer = turns[-1]["answer"]
    anchor = _user_anchor(raw["anchor"], turns) if retain_by_id else raw["anchor"]
    rejected = _references(failed["quote"])
    retained = (answer[raw["retain"]] if retain_by_id and raw["retain"] else
                _source_excerpt(raw["retain"], answer, rejected))
    return {"verdict": {"keep": False}, "task_notes": [raw["guidance"]] if raw["guidance"].strip() else [],
            "focus": {"turn": failed["turn"], "anchor": anchor,
                      "defect": answer[rejected[0]], "retain": retained}}
