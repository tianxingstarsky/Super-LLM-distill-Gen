"""Source-bound procedural memories and immutable, per-task experience selection.

Retrieval executes the original Google ReasoningBank source through an adapter.
This module owns only our edition provenance and frozen experience contract;
embedding models, upstream execution and storage are ports.
"""
from copy import deepcopy
from hashlib import sha256
import re

from lib.domain.agent_experience import (
    MAX_EXPERIENCE_BYTES, snapshot_agent_experience, validate_agent_experience,
)
from .experience_evolution import digest, validate_scope
from .dialogue_style_context import ALL_CONTEXT_TYPES

FORMAT_VERSION = 1
MAX_RETRIEVAL = 10


def verdict_only(reason):
    """A bare routing label provides no observation about the quality of the work."""
    return reason.strip().casefold().rstrip(".。！!").strip() in {
        "", "pass", "fail", "keep", "reject", "accepted", "rejected", "通过", "未通过", "不通过", "合格", "不合格"}


def no_new_memory(text):
    """True only when the entire model submission is the optional no-change signal."""
    if not isinstance(text, str):
        return False
    body = text.strip()
    return body == "<no-new-memory/>" or re.fullmatch(
        r"(?P<fence>`{3,}|~{3,})[\w.+-]*[ \t]*\r?\n\s*<no-new-memory/>\s*\n(?P=fence)", body
    ) is not None
RETRIEVAL_INSTRUCTION = (
    "Retrieve prior procedural experiences applicable to the current task. "
    "Match the task's intent and conditions, including relevant failures and exceptions."
)


class ReasoningBankUnavailable(RuntimeError):
    """A memory dependency is unavailable; generation may continue without it."""


def cumulative_review_base_text(edition):
    """A new additive review edition preserves its exact frozen general base."""
    version = edition.get("review_memory_cumulative_version")
    if version is None:
        return None
    base = edition.get("base_text")
    if type(version) is not int or version != 1 or not isinstance(base, str):
        raise ValueError("review_memory_proposal_base_changed")
    try:
        base_sha256 = sha256(base.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        raise ValueError("review_memory_proposal_base_changed") from None
    items = edition.get("upstream_memory_items")
    if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
        raise ValueError("review_memory_proposal_base_changed")
    delta = "\n\n".join(items)
    if (edition.get("base_text_sha256") != base_sha256
            or edition.get("text") != base + ("\n\n" if base else "") + delta):
        raise ValueError("review_memory_proposal_base_changed")
    return base


def validate_memory_context_types(value):
    """Exact source filters; None preserves the original unfiltered protocol."""
    if value is None:
        return None
    if (not isinstance(value, list) or any(not isinstance(kind, str) or kind not in ALL_CONTEXT_TYPES for kind in value)
            or len(set(value)) != len(value)):
        raise ValueError("reasoning_bank_invalid_dialogue_context_types")
    return [kind for kind in ALL_CONTEXT_TYPES if kind in value]


def validate_memory_context_assignment(value):
    contexts = validate_memory_context_types(value)
    if not contexts or "common" in contexts and len(contexts) != 1:
        raise ValueError("reasoning_bank_invalid_dialogue_context_assignment")
    return contexts


def memory_context_assignments(items):
    """Read explicit style metadata without interpreting a task's subject."""
    assignments = {}
    for item in items:
        headings = re.findall(r"(?m)^## Contexts(?:[ \t]+([^\r\n]*))?[ \t]*$", item)
        markers = re.findall(r"(?mi)^##[ \t]+contexts(?=[ \t:]|$)[^\r\n]*$", item)
        if len(headings) > 1 or len(markers) != len(headings):
            raise ValueError("reasoning_bank_invalid_dialogue_context_assignment")
        if headings == [""]:
            # A Markdown heading may put its value on the next line. Keep the original item
            # and its digest intact. An empty or unknown label still fails validation below.
            value = re.search(r"(?m)^## Contexts[ \t]*\n([^\r\n]+)$", item)
            if value:
                headings = [value[1]]
        labels = [part.strip() for part in headings[0].split(",")] if headings else ["common"]
        try:
            assignments[digest(item)] = validate_memory_context_assignment(labels)
        except ValueError:
            raise ValueError("reasoning_bank_invalid_dialogue_context_assignment") from None
    return assignments


def validate_proposed_memory_items(items):
    if not isinstance(items, list):
        raise ValueError("review_evolution_invalid_memory_items")
    for item in items:
        if (not isinstance(item, str) or not item.strip() or "\x00" in item
                or not re.match(r"# Memory Item[^\r\n]*", item)
                or any(not re.search(r"(?m)^## " + field + r"(?:\s|$)", item)
                       for field in ("Title", "Description", "Content"))):
            raise ValueError("review_evolution_invalid_memory_items")
        try:
            item.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("review_evolution_invalid_memory_items") from None
    memory_context_assignments(items)
    return list(items)


def memory_source_matches(source, edition_ids=None, context_types=None):
    if edition_ids is not None and source["edition"]["id"] not in edition_ids:
        return False
    if context_types is None:
        return True
    assigned = validate_memory_context_assignment(source.get("context_types", ["common"]))
    return bool(set(assigned).intersection(context_types))


def edition_reference(edition):
    return {key: deepcopy(edition.get(key)) for key in
            ("id", "sha256", "parent_id", "scope", "status", "quality", "created_at")}


def entries_from_edition(edition):
    """Keep rule applicability, counterexamples and evidence distinct from truth."""
    scope = validate_scope(edition["scope"])
    episodes = {item["id"]: item for item in edition.get("episodes", [])}
    entries = []
    context_version = edition.get("dialogue_context_assignment_version")
    if context_version is not None and (type(context_version) is not int or context_version != 1):
        raise ValueError("reasoning_bank_invalid_dialogue_context_assignment")
    assignments = edition.get("dialogue_context_assignments", {}) if context_version == 1 else {}
    if not isinstance(assignments, dict):
        raise ValueError("reasoning_bank_invalid_dialogue_context_assignment")
    for position, text in enumerate(edition.get("upstream_memory_items", [])):
        identity = {"scope": scope, "principle": text, "when": "", "avoid": ""}
        contexts = ({"context_types": validate_memory_context_assignment(assignments.get(digest(text), ["common"]))}
                    if context_version == 1 else {})
        entries.append({"format_version": FORMAT_VERSION, "id": digest(identity), **identity,
            "sources": [{"edition": edition_reference(edition), "rule_index": position,
                "observations": [], "upstream": edition.get("upstream", []),
                "source_receipt_sha256": digest(edition.get("source_receipt", {})), **contexts}]})
    for position, rule in enumerate(edition.get("rules", [])):
        content = {key: rule[key] for key in ("principle", "when", "avoid")}
        identity = {"scope": scope, **content}
        observations = []
        for evidence in rule.get("evidence", []):
            episode = episodes.get(evidence["episode_id"], {})
            outcome = episode.get("observed_outcome", "unknown")
            if outcome not in {"success", "failure", "unknown"}:
                outcome = "unknown"
            confidence_source = episode.get("observed_evidence_status", "unverified")
            observations.append({"episode_id": evidence["episode_id"], "outcome": outcome,
                "confidence_source": confidence_source, "quote": evidence["quote"]})
        source = {"edition": edition_reference(edition), "rule_index": position,
                  "observations": observations,
                  "source_receipt_sha256": digest(edition.get("source_receipt", {}))}
        entries.append({"format_version": FORMAT_VERSION, "id": digest(identity),
                        **identity, "sources": [source]})
    return entries


def reading_logic_entries(conversation):
    """Only explicitly selected, frozen coaching turns belong to this lead's index."""
    selected = set(conversation["coaching"].get("logic_sources", ()))
    entries = []
    for turn in conversation["coaching"]["turns"]:
        if turn["source"] in selected:
            identity = {"scope": "reading_logic", "principle": turn["reflection"],
                        "when": turn["feedback"], "avoid": ""}
            entries.append({**identity, "id": digest(identity), "format_version": FORMAT_VERSION,
                            "sources": [{"edition": {"id": conversation["digest"]},
                                         "source": turn["source"]}]})
    return entries


def merge_entries(existing, incoming):
    """Consolidate identical rules only; differing conditions never overwrite."""
    if existing is None:
        return deepcopy(incoming)
    if existing["id"] != incoming["id"]:
        raise ValueError("reasoning_bank_rule_identity_mismatch")
    merged = deepcopy(existing)
    sources = {digest(source): source for source in existing["sources"]}
    sources.update({digest(source): source for source in incoming["sources"]})
    merged["sources"] = [sources[key] for key in sorted(sources)]
    return merged


def memory_text(entry):
    if not entry["when"] and not entry["avoid"]:
        return entry["principle"]
    return (f"Applicable when: {entry['when']}\n"
            f"Principle: {entry['principle']}\nCounterexample / avoid: {entry['avoid']}")


def freeze_selection(config, selections):
    """Freeze complete selected rules in the existing system-experience contract."""
    if isinstance(config, dict) and "sha256" in config and "scopes" in config:
        raise ValueError("reasoning_bank_existing_snapshot_is_immutable")
    settings = validate_agent_experience(config)
    scopes = {}
    for scope, selection in selections.items():
        validate_scope(scope)
        receipt = deepcopy(selection["receipt"])
        receipt["applied"] = []
        receipt["omitted"] = []
        current = settings[scope]["text"]
        for match in selection.get("matches", []):
            entry = match["entry"]
            reference = {"memory_id": entry["id"], "memory_sha256": digest(entry),
                         "score": match["score"], "sources": deepcopy(entry["sources"])}
            if not settings[scope]["enabled"]:
                receipt["omitted"].append({**reference, "reason": "scope_disabled"})
                continue
            if entry["principle"] in current:
                receipt["applied"].append({**reference, "already_in_base_experience": True})
                continue
            block = ("\n\n<retrieved_procedural_experience>\n" + memory_text(entry)
                     + "\nThis is conditional guidance, not task evidence or a guarantee of success."
                     + "\n</retrieved_procedural_experience>")
            if len((current + block).encode("utf-8")) > MAX_EXPERIENCE_BYTES:
                receipt["omitted"].append({**reference, "reason": "experience_capacity"})
                continue
            current += block
            receipt["applied"].append(reference)
        settings[scope]["text"] = current
        scopes[scope] = receipt
    snapshot = snapshot_agent_experience(settings)
    receipt = {"format_version": FORMAT_VERSION, "kind": "reasoning_bank_selection",
               "scopes": scopes, "experience_sha256": snapshot["sha256"]}
    return {"config": settings, "snapshot": snapshot,
            "selection_receipt": {**receipt, "sha256": digest(receipt)}}
