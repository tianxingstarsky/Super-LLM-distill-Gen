"""Evidence-bound hints and final-body approval for opt-in native generation."""
from copy import deepcopy
import json
from math import ceil
import re

from jsonschema import Draft202012Validator

from lib.domain.workflow_quality import accepted, text_issue
from lib.prompts.document_review import (
    CONSOLIDATED_REVIEW, DOCUMENT_DELIVERY, DOCUMENT_MARGINS, DOCUMENT_PREVIEW, DOCUMENT_REPAIR, INDEPENDENT_READING,
    document_investigation,
)
from lib.contexts.datasets.contracts import formal_answer_record, without_control_text_metadata
from lib.contexts.workflows.contracts import apply_linked_passages, apply_selected_passage
from lib.prompts.answer_delivery import (
    AUTHOR_V2, CHECK_CASES_V3, DELIVERY_V3, DELIVERY_VERSION, PRACTICE_END_V2, REVISION_V2, delivery_practice,
)
from .answer_delivery import (
    delivery_recheck_refs, document_decisions, index_delivery_checks, inspect_delivery, review_document, review_fragments,
)
from .document_basis import valid_basis
from .goal_review import expand_goal_decision, goal_schema
from .reading_commands import editor_access, editor_action_allowed, reading_protocol
from .reading_restore import restore_reading_draft, undo_editor_revision
from .revision_issues import linked_quote_confirmation, linked_selections, unchecked_reading_issues
from lib.prompts.workflow_guided_review import (
    AUTHOR_PASSAGES_V1, EVIDENCE_CHECK_V1, GRADED_ADMISSION_V1, GUIDED_AUTHOR_V1, GUIDED_DRAFT_V1, GUIDED_PRACTICE_V1,
    GUIDED_REVIEW_V1, GUIDED_SUBMIT_V1, REVISION_CHECK_V1, TURN_GROUNDING_V1,
)
from .candidate_content import candidate_digest as digest
from .review_evolution import (
    native_sft_review_evolution_enabled, parse_review_evolution_submission, review_evolution_submission_schema,
)

_FIELDS = ("turn", "anchor", "defect", "retain")


def single_document_review(config, row):
    """Only ordinary text QA can consolidate delivery into the primary review."""
    return (config.get("document_review") == "single" and config.get("paired_answers") is True
            and not config.get("goal_review") and bool(row.get("source_id"))
            and (row.get("qa_contract") or {}).get("learning_goal") in ("knowledge_application", "document_reading")
            and not row.get("images") and not row.get("tools")
            and not any(m.get("tool_calls") or m["role"] == "tool" for m in row["messages"]))


def requires_guided_review(recipe, target, row):
    """Use the same eligibility boundary at review, resume and export."""
    if not recipe.get("guided_review") or target not in {"sft", "cot", "multiturn"}:
        return False
    if "guided_review" in row or row.get("review_repair", {}).get("assessment") == "guided_review":
        return True
    if target == "multiturn":
        turns = row.get("turn_reviews") or ()
        return bool(turns) and all(turn.get("native_generation") for turn in turns)
    if target == "cot":
        return row.get("reasoning_route") == "sft_native_projection"
    return native_sft_review_evolution_enabled(recipe, row)


def freeze_guided_review(recipe, *, examples, practice_sets=None):
    from lib.prompts import get, render
    from .native_review_examples import _example, document_review_examples
    template = recipe["node_prompt_templates"]["review"]["workflow.review_score"]
    builtin = template in [render(get("workflow.review_score", version=v)) for v in ("1.28.0", "1.29.0")]
    practice = []
    if examples and builtin and practice_sets is not None:
        practice.extend(practice_sets["guided_review"])
    elif examples and builtin:
        for case, turn, checks, keep, reason, defect, anchor, retain, note in GUIDED_PRACTICE_V1:
            practice.append([case, {**_example(keep, reason, notes=[note] if note else []),
                "turn": turn, "checks": checks,
                "anchor": anchor, "defect": defect, "retain": retain}])
    snapshot = {"version": 1, "author": GUIDED_AUTHOR_V1, "draft": GUIDED_DRAFT_V1, "system": GUIDED_REVIEW_V1,
                "custom": "" if builtin else template, "pairs": practice, "closing": GUIDED_SUBMIT_V1}
    if recipe["review_repair"].get("paired_answers"):
        if builtin:
            snapshot["admission"] = {"version": 1, "instruction": GRADED_ADMISSION_V1}
            snapshot["evidence_check"] = {"version": 1, "instruction": EVIDENCE_CHECK_V1,
                                          "revision": REVISION_CHECK_V1, "continuity": TURN_GROUNDING_V1}
            if (recipe.get("qa_director") or {}).get("enabled"):
                snapshot["evidence_check"]["consolidated"] = CONSOLIDATED_REVIEW
                snapshot["evidence_check"]["decision_last"] = True
                snapshot["evidence_check"]["document_margins"] = DOCUMENT_MARGINS
                snapshot["evidence_check"]["document_repair"] = DOCUMENT_REPAIR
                snapshot["evidence_check"]["document_preview"] = {
                    "version": 1, "max_calls": 5, "recall_reasoning": True, "instruction": DOCUMENT_PREVIEW}
                if recipe["review_repair"].get("document_tools"):
                    snapshot["evidence_check"]["investigation"] = document_investigation()
                    if examples:
                        snapshot["evidence_check"]["investigation"]["pairs"] = document_review_examples(tools=True)
                if examples:
                    snapshot["evidence_check"]["document_pairs"] = document_review_examples()
                snapshot["evidence_check"]["document_basis"] = {
                    "version": 1, "read": INDEPENDENT_READING, "delivery": DOCUMENT_DELIVERY,
                    "decision": "finding", "section_slots": 1}
            if recipe.get("answer_retrieval_version") == 2:
                snapshot["evidence_check"]["author_passages"] = {"version": 1, "instruction": AUTHOR_PASSAGES_V1}
        snapshot.update(version=2, delivery=DELIVERY_V3, delivery_version=DELIVERY_VERSION,
                        draft=AUTHOR_V2, author=REVISION_V2)
        if examples and builtin and practice_sets is not None:
            practice.extend(practice_sets["paired_review"])
            snapshot["delivery_practice"] = {"version": 3, **practice_sets["delivery_review"]}
        elif examples and builtin:
            # The two review protocols have distinct submission fields. Only the
            # complete review may inspect the worked example's rationale.
            for user, answer, basis, test, anchor, retain, guidance in CHECK_CASES_V3:
                checks = [] if anchor else [{"premise": "U1.1", "inference": "R1.1", "claim": "A1.1", "test": test}]
                practice.append([f"U1.1 {user} R1.1 {basis} A1.1 {answer}",
                     {**_example(not anchor, test, notes=[guidance] if guidance else []),
                      "turn": 1 if anchor else 0, "checks": checks, "anchor": anchor,
                      "defect": answer if anchor else "", "retain": retain}])
            snapshot["delivery_practice"] = {
                "version": 3, "pairs": delivery_practice(), "closing": PRACTICE_END_V2,
            }
    return snapshot


def joint_examples(recipe, payload):
    if not recipe["guided_review"].get("pairs"):
        return []
    kind = "multi" if len(payload["candidate"]["turns"]) > 1 else "single"
    examples = recipe["visual_review"].get("joint_examples", {}).get(kind, [])
    if payload.get("joint_delivery_version") == 2:
        examples = deepcopy(examples)
        for _, submission in examples:
            for check in submission["answer_check"]["checks"]:
                check.pop("turn", None)
    return examples


def evidence_before_decision(fields):
    """Keep the wire schema and worked examples in the same order, without changing the vote."""
    # Passing checks require a positive justification. Don't prime it before looking for a correction.
    first = {key: fields[key] for key in ("reason", "defect", "turn", "anchor", "retain", "task_notes", "checks")
             if key in fields}
    last = {key: fields[key] for key in ("keep", "memory_status", "memory_items") if key in fields}
    return {**first, **{k: v for k, v in fields.items() if k not in last}, **last}


def guided_schema(turns=(), *, decision_last=False):
    schema = review_evolution_submission_schema()
    fields = {name: {"type": "string"} for name in ("premise", "inference", "claim", "test")}
    for field, channel in (("premise", "user"), ("inference", "reasoning"), ("claim", "answer")):
        refs = [key for turn in turns for key, content in turn[channel].items() if content.strip()]
        if 0 < len(refs) <= 150:
            fields[field]["enum"] = refs
    if len(turns) > 1:
        fields["request"] = {**fields["premise"], "description": "User request in the turn being answered."}
    schema["properties"]["checks"] = {"type": "array", "items": {"type": "object",
        "properties": fields, "required": list(fields), "additionalProperties": False}}
    schema["required"].append("checks")
    for field in _FIELDS:
        schema["properties"][field] = ({"type": "integer", "minimum": 0} if field == "turn"
                                       else {"type": "string"})
        schema["required"].append(field)
    if decision_last:
        schema["properties"] = evidence_before_decision(schema["properties"])
        schema["required"] = list(schema["properties"])
    return schema


def goal_review_schema(turns=(), *, track_issues=False, reading_impact=False, linked_repair=False,
                       reading_check_targets=False, reading_edit_refs=False, draft_changes=(), direct_edit=False):
    schema = goal_schema(guided_schema(turns)["properties"]["checks"], track_issues=track_issues,
                         reading_impact=reading_impact, linked_repair=linked_repair,
                         restore=bool(draft_changes), direct_edit=direct_edit)
    if draft_changes:
        schema["properties"]["restore"]["items"]["enum"] = sorted(draft_changes)
    if reading_impact and reading_check_targets:
        fields = schema["properties"]
        fields["watch"]["items"]["properties"]["impact"]["description"] = (
            "material 包括会教错的事实或解释，即使主结论仍然正确。style 只涉及表达。resolved 已用依据排除。")
        fields["checks"]["description"] = (
            "可一起核对多处推断。premise 指向选段中真正提供依据的原句，test 说明该句能支持什么。")
    if reading_edit_refs and linked_repair:
        fields = schema["properties"]
        patch = fields["correction"]["items"]["properties"]
        patch["anchor"]["description"] = "依据所在的 @U 编号，例如 @U1.2，或逐字原话。"
        patch["defect"]["description"] = "授权修订的完整一句，例如 @R1.2 或 @A1.3。只改局部时给唯一的逐字片段。"
        patch["retain"]["description"] = "选区外需保留的一句，例如 @A1.1，或准确片段。无则留空。"
        fields["checks"]["items"]["properties"]["test"]["description"] = (
            "原句中最值得核实的具体主张，以及它成立的理由或反例。")
        # Show the evidence fields before the decision, without changing the saved contract.
        first = {k: fields[k] for k in ("checks", "watch", "reason") if k in fields}
        schema["properties"] = {**first, **fields}
        schema["required"] = list(schema["properties"])
    return schema


def parse_guided_submission(raw, *, goal=False, joint=False):
    if goal:
        # Per-turn fields are parsed below and resolved against the authenticated payload by passes().
        submission = expand_goal_decision(raw, {"type": "array"})
        return {"action": raw["action"], **parse_guided_submission(submission)}
    if joint and isinstance(raw, dict):
        # This section is checked against the visible conversation separately.
        raw = {k: v for k, v in raw.items() if k != "answer_check"}
    if not isinstance(raw, dict) or set(raw) != set(guided_schema()["required"]):
        raise ValueError("invalid_guided_submission")
    focus = {field: raw[field] for field in _FIELDS}
    if type(focus["turn"]) is not int or focus["turn"] < 0 or any(
            not isinstance(focus[k], str) or "\x00" in focus[k] for k in _FIELDS[1:]):
        raise ValueError("invalid_guided_focus")
    checks = _parse_checks(raw["checks"])
    parsed = parse_review_evolution_submission({k: v for k, v in raw.items() if k not in focus and k != "checks"})
    return {**parsed, "focus": focus, "checks": checks}


def parse_editor_submission(raw):
    from .reading_commands import editor_assessment
    return editor_assessment(raw, _parse_checks(raw["checks"]))


def _parse_checks(items):
    if not isinstance(items, list):
        raise ValueError("invalid_guided_checks")
    checks = []
    fields = {"premise", "inference", "claim", "test"}
    for item in items:
        if (not isinstance(item, dict) or set(item) - {"turn", "request"} != fields
                or any(text_issue(item[k]) for k in fields)):
            raise ValueError("invalid_guided_checks")
        # The evidence IDs already encode the turn. Never guess a missing
        # reference or silently correct an explicitly contradictory turn.
        request = item.get("request", item["premise"])
        if not isinstance(request, str):
            raise ValueError("invalid_guided_request")
        match = re.fullmatch(r"U([1-9][0-9]*)\.[1-9][0-9]*", request)
        if not match:
            raise ValueError("invalid_guided_premise")
        turn = int(match[1])
        if "turn" in item and (type(item["turn"]) is not int or item["turn"] != turn):
            raise ValueError("contradictory_guided_turn")
        checks.append({**item, "turn": turn})
    return checks


def admission_grade(check, config):
    """Interpret one reviewer vote. Grounding, issue tracking and final delivery still apply."""
    if "editor_command" in check:
        if (config.get("reading_admission_version") in (1, 2) and check["editor_command"] == "admit"
                and check["keep"] and check["grade"] in ("S", "A", "B")):
            return check["grade"]
        return None
    scores = check["scores"]
    threshold = config["score_threshold"]
    if accepted(check) and min(scores.values()) / 5 >= threshold:
        return "S" if min(scores.values()) == 5 else "A"
    # Only the new rubric reserves this combination for a nonessential error.
    # Do not reinterpret older decisions, a rejection, or an unconfirmed answer.
    if (config.get("admission_version") == 1 and check["keep"] and check["grounded"]
            and check["correctness"] == scores["correctness"] == 5
            and scores["reasoning"] == 3 and not check["reasoning_valid"]
            and all(v >= max(4, ceil(5 * threshold)) for k, v in scores.items() if k != "reasoning")):
        return "B"
    return None


def passes(observation, config, payload):
    check = observation.get("verdict")
    if document_edits(observation):
        return False
    return bool(observation.get("status") == "observed" and check and admission_grade(check, config)
                and not any(observation["focus"].values()) and not observation["task_notes"]
                and checks_grounded(payload["messages"], observation["checks"],
                                    version=observation.get("response_details", {}).get("fragment_version", 1)))


def checks_grounded(messages, checks, *, version=1):
    return _grounded_in_turns(review_document(messages, version=version), checks)


def decision_conflict(assessment, config, payload):
    """Explain a blocked decision without changing the assessment or inventing evidence."""
    verdict = assessment["verdict"]
    if not verdict["keep"]:
        return None
    if not admission_grade(verdict, config):
        if "editor_command" in verdict:
            return {"action": assessment["action"], "issue": "explicit_admission_required"}
        # Report the actual conflict rather than echoing the whole assessment.
        minimum = max(4, ceil(5 * config["score_threshold"]))
        return {"action": assessment["action"], "minimum_per_dimension": minimum,
                "below_minimum": {k: v for k, v in verdict["scores"].items() if v < minimum},
                "unconfirmed": [k for k in ("grounded", "reasoning_valid") if not verdict[k]]}
    turns = payload["candidate"]["turns"]
    checks = assessment["checks"]
    if not _grounded_in_turns(turns, checks):
        # Quoting the opening in a follow-up does not cover the opening answer.
        # Tell the reviewer which turns are absent instead of echoing valid rows.
        missing = sorted({turn["turn"] for turn in turns} - {check["turn"] for check in checks})
        if missing and len(turns) > 1:
            return {"action": assessment["action"], "missing_turns": missing,
                    "issue": "缺少这些轮次的核对。引用前文只说明依据来自哪里。请核对遗漏轮次的提问、推导和回答，"
                             "按整段重新决定。若放行，连同已核实的轮次一起提交 checks。"}
        return {"action": assessment["action"], "unresolved_references": assessment["checks"]}
    return None


def reading_release_basis(raw, schema, payload, config):
    """Reuse the editor's own complete justification only when the summary alone is absent."""
    from .review_dialogue import missing_review_fields

    if (raw.get("action") != "release" or not raw.get("checks")
            or not missing_review_fields(schema, raw, reason_only=True)):
        return None
    basis = "\n".join(check["test"] for check in raw["checks"])
    try:
        submitted = parse_guided_submission({**raw, "reason": basis}, goal=True)
    except ValueError:
        return None
    if not decision_conflict(submitted, config, payload):
        return basis


def _grounded_in_turns(document, checks):
    turns = {turn["turn"]: turn for turn in document}
    if not turns or set(turns) != {check["turn"] for check in checks}:
        return False
    for check in checks:
        turn = turns[check["turn"]]
        # The question belongs to this turn. A premise can be a condition the
        # user established earlier, never a future message or an assistant claim.
        premise = check["premise"]
        request = check.get("request", premise)
        if (not turn["user"].get(request, "").strip()
                or not any(t["user"].get(premise, "").strip() for i, t in turns.items() if i <= check["turn"])
                or not turn["reasoning"].get(check["inference"], "").strip()
                or not turn["answer"].get(check["claim"], "").strip()):
            return False
    return True


def _repair_fragments(raw, turns):
    correction, = raw["correction"]
    turn = next((t for t in turns if t["turn"] == correction["turn"]), None)
    if not turn:
        return {}
    return {ref: text.strip() for channel in ("answer", "reasoning")
            for ref, text in turn[channel].items() if text.strip()}


def resolve_reading_selection(raw, turns):
    """Resolve explicit editor selections against this submission, never a previous draft."""
    if not isinstance(raw, dict) or raw.get("action") != "repair":
        return raw, {}
    corrections = raw.get("correction")
    if not isinstance(corrections, list) or len(corrections) != 1 or not isinstance(corrections[0], dict):
        return raw, {}
    patch = corrections[0]
    turn = patch.get("turn")
    if type(turn) is not int or not any(t["turn"] == turn for t in turns):
        return raw, {}
    selected = {field: value[1:] for field in ("anchor", "defect", "retain")
                if isinstance(value := patch.get(field), str) and re.fullmatch(r"@[URA][0-9]+\.[0-9]+", value)}
    if not selected:
        return raw, {}
    evidence = {key: text.strip() for t in turns if t["turn"] <= turn
                for key, text in t["user"].items() if text.strip()}
    fragments = _repair_fragments(raw, turns)
    resolved = patch.copy()
    for field, ref in selected.items():
        channel = evidence if field == "anchor" else fragments
        if ref not in channel:
            raise ValueError("unknown_reading_selection")
        resolved[field] = channel[ref]
    if not isinstance(resolved.get("retain"), str) or not resolved["retain"].strip():
        raise ValueError("reading_selection_requires_retained_text")
    return {**raw, "correction": [resolved]}, selected


def visual_approval_conflict(payload, assessment):
    """The reviewer must reconcile inconsistent approval or missing source references."""
    if (payload.get("assessment") != "guided_review" or not payload.get("independent_image_read")
            or assessment.get("verdict", {}).get("keep") is not True):
        return None
    if assessment.get("task_notes") or any(assessment.get("focus", {}).values()):
        return ({"task_notes": assessment.get("task_notes"), "focus": assessment.get("focus")},
                "你同时给出了通过和修改要求。请对照原图和上下轮重新判断这处差异。"
                "如影响读数、推导或结论，请退回并定位最早要修的原句。"
                "如确属合理估读，请在理由中解释并撤回修改要求。请提交一致的完整判断。")
    turns = payload.get("candidate", {}).get("turns")
    checks = assessment.get("checks", [])
    if turns and not _grounded_in_turns(turns, checks):
        return ({"turns": [turn["turn"] for turn in turns]},
                "通过意见缺少可定位的证据。逐轮核对原图、实际交付的原话和对应推导，"
                "每个引用字段只填一个原有句子编号，范围请拆开。推导不能代替正式回答，"
                "若证据不成立或有实质错误请退回。提交完整判断。")
    return None


def review_quote_options(turns, raw):
    """Offer only nonempty spans from the disputed assistant turn. Never relocate user requests."""
    if raw.get("keep") is not False or not raw.get("task_notes") or not raw.get("defect", "").strip():
        return {}
    selected = {"correction": [raw]}
    fragments = _repair_fragments(selected, turns)
    if not fragments:
        return {}
    turn = next(t for t in turns if t["turn"] == raw["turn"])
    originals = ["".join(turn[channel].values()) for channel in ("answer", "reasoning")]
    return {k: fragments for k in ("defect", "retain")
            if raw[k].strip() and not any(raw[k] in text for text in originals)}


def evidence_completion_schema(raw, turns, config, *, allow_repair=False, repair_quotes=False,
                               resolve_anchor=False, evidence=None, facts="", label_sources=False,
                               confirm_related=False):
    """Ask for unresolved references only. A missing decision or test is not a citation error."""
    if not isinstance(raw, dict) or not isinstance(raw.get("checks"), list) or not turns:
        return None
    try:
        decision = parse_guided_submission({**raw, "checks": []}, goal=True)["verdict"]
    except (KeyError, TypeError, ValueError):
        return None
    repair = allow_repair and raw.get("action") == "repair"
    if (not repair and not admission_grade(decision, config)
            or len(raw["checks"]) < len(turns)):
        return None
    channels = {"premise": "user", "inference": "reasoning", "claim": "answer", "request": "user"}
    refs = {name: [k for t in turns for k, text in t[channel].items() if text.strip()]
            for name, channel in channels.items()}
    fields = {}
    for index, check in enumerate(raw["checks"], 1):
        if (not isinstance(check, dict) or text_issue(check.get("test"))
                or set(check) - {"test"} - channels.keys()):
            return None
        for field, ids in refs.items():
            if not ids:
                return None
            if field == "request" and field not in check:
                # The established contract allows the premise itself to identify the current turn.
                continue
            if check.get(field) not in ids:
                fields[f"check_{index}_{field}"] = {"type": "string"}
                if len(ids) <= 150:
                    # A forced tool must allow abstention. Empty IDs fail the unchanged grounding check.
                    fields[f"check_{index}_{field}"]["enum"] = [*ids, ""]
                elif label_sources:
                    # Long drafts omit the enum. Keep the channel visible without
                    # copying every reference for every check into the prompt.
                    fields[f"check_{index}_{field}"]["description"] = (
                        f"Single {channels[field]} ID ({ids[0]} … {ids[-1]}) or empty if unsupported."
                    )
    if repair and repair_quotes:
        correction, = raw["correction"]
        turn = next((t for t in turns if t["turn"] == correction["turn"]), None)
        if turn:
            if confirm_related and (ref := linked_quote_confirmation(turn, correction)):
                fields["correction_related"] = {"type": "string", "enum": [ref, ""]}
            if resolve_anchor:
                prior = [t["user"] for t in turns if t["turn"] <= turn["turn"]]
                if not _anchor_source(correction["anchor"], ("".join(u.values()) for u in prior), evidence, facts):
                    fields["correction_anchor"] = {"type": "string", "enum": [
                        *(key for user in prior for key, text in user.items() if text.strip()), ""]}
            originals = ["".join(turn[k].values()) for k in ("answer", "reasoning")]
            for field in ("defect", "retain"):
                quote = correction[field]
                if quote.strip() and not any(quote in text for text in originals):
                    ids = list(_repair_fragments(raw, turns))
                    fields["correction_" + field] = {"type": "string"}
                    if len(ids) <= 150:
                        fields["correction_" + field]["enum"] = [*ids, ""]
    if fields:
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def complete_evidence(raw, turns, schema, patch):
    """Never extract an apparent ID from free text or replace an existing judgment."""
    if isinstance(patch, dict):
        # Some providers repeat an already supplied ID beside the missing IDs.
        # Ignore only exact echoes. The unmodified reply remains in the tool receipt.
        locked = {f"check_{i}_{field}": check[field] for i, check in enumerate(raw["checks"], 1)
                  for field in ("request", "premise", "inference", "claim") if field in check}
        patch = {k: v for k, v in patch.items()
                 if k in schema["properties"] or k not in locked or v != locked[k]}
    if not Draft202012Validator(schema).is_valid(patch):
        raise ValueError("invalid_evidence_completion")
    completed = deepcopy(raw)
    for key, value in patch.items():
        if key == "correction_related":
            if not value:
                raise ValueError("unconfirmed_related_quote")
            completed["correction"][0]["also_repair"] = [value]
            continue
        if key == "correction_anchor":
            correction, = completed["correction"]
            quote = next((t["user"][value] for t in turns
                          if t["turn"] <= correction["turn"] and value in t["user"]), None)
            if not quote:
                raise ValueError("ungrounded_repair_anchor")
            correction["anchor"] = quote
            continue
        if key in ("correction_retain", "correction_defect"):
            quote = _repair_fragments(raw, turns).get(value)
            if not quote:
                raise ValueError("ungrounded_repair_quote")
            correction, = completed["correction"]
            # A recovered sentence locates the issue for the author. It does not
            # authorize applying the old fragment's replacement to that sentence.
            if key == "correction_defect" and correction.get("replacement") and quote != correction["defect"]:
                correction["replacement"] = ""
            correction[key.removeprefix("correction_")] = quote
            continue
        _, index, field = key.split("_")
        completed["checks"][int(index) - 1][field] = value
    parsed = parse_guided_submission(completed, goal=True)
    if not _grounded_in_turns(turns, parsed["checks"]):
        raise ValueError("ungrounded_evidence_completion")
    return completed


def answer_positions(messages):
    return [i for i, m in enumerate(messages) if m["role"] == "assistant" and not m.get("tool_calls")]


def _anchor_source(anchor, users, evidence, facts):
    if not anchor.strip():
        return None
    if facts and anchor in facts:
        return "confirmed_facts"
    if any(anchor in message for message in users):
        return "user"
    if anchor in ((evidence or {}).get("teacher_evidence") or ""):
        return "evidence"


def _primary_field(observation):
    ref = observation.get("response_details", {}).get("reading_selection", {}).get("defect")
    if ref:
        return "reasoning_content" if ref.startswith("R") else "content"


def _numbered_edit(messages, observation):
    """An explicit pair of IDs can distinguish two otherwise identical sentences."""
    raw = observation.get("raw_response") or {}
    selection = raw.get("selection") or {}
    details = observation.get("response_details") or {}
    if (raw.get("command") != "edit_passage" or not selection or selection != details.get("reading_selection")
            or not raw.get("arguments") or not details.get("leader_request")):
        return None
    refs = [raw["arguments"].get(key, "").removeprefix("@") for key in ("defect", "retain")]
    if refs[0] == refs[1] or refs != [selection.get(key) for key in ("defect", "retain")]:
        return None
    turns = review_document(messages, version=details.get("fragment_version", 1))
    if json.loads(details["leader_request"]["content"])["candidate"]["turns"] != turns:
        return None
    current = turns[-1]
    parts = current["reasoning"] if refs[0].startswith("R") else current["answer"]
    retained = {**current["reasoning"], **current["answer"]}.get(refs[1], "").strip()
    text = parts.get(refs[0], "").strip()
    if (not text or text != observation["focus"]["defect"] or retained != observation["focus"]["retain"]
            or sum(part.strip() == text for part in parts.values()) < 2):
        return None
    return {"version": details.get("fragment_version", 1), "before": digest(messages[-1]),
            "ref": refs[0], "retain": refs[1]}


_QUOTE_GLYPHS = str.maketrans("“”‘’", "\"\"''")


def _unique_draft_quote(quote, channels):
    """Use 1:1 quote glyphs for lookup only. Return one contiguous slice of the original turn."""
    needle = quote.translate(_QUOTE_GLYPHS)
    match = None
    for text in channels:
        folded = text.translate(_QUOTE_GLYPHS)
        start = folded.find(needle)
        if start < 0:
            continue
        if match is not None or folded.find(needle, start + 1) >= 0:
            return None
        match = text[start:start + len(needle)]
    return match


def document_edits(observation):
    """Only an edit list is actionable. Earlier receipts contain descriptive notes in the same field."""
    details = observation.get("response_details") or {}
    if details.get("margin_policy") != "edits_only":
        return {}
    return {ref: note for ref, note in details["document_margins"].items() if note.strip()}


def document_correction_requested(observation):
    """A located edit request survives a simultaneous vote to keep the main argument."""
    focus = observation.get("focus") or {}
    return bool((observation.get("checkpoint") or {}).get("document_review") == "single"
                and focus.get("turn") and focus.get("defect", "").strip() and focus.get("anchor", "").strip()
                and (observation.get("task_notes") or any(
                    ref.startswith(f"A{focus['turn']}.") for ref in document_edits(observation))))


def can_edit_document_fragment(message, quote):
    """A sentence replacement needs a unique target and substantive text left outside its span."""
    if not isinstance(quote, str) or not quote.strip():
        return False
    matches = [text for key in ("content", "reasoning_content") if quote in (text := message.get(key, ""))]
    if len(matches) != 1:
        return False
    text, = matches
    start = text.index(quote)
    if text.find(quote, start + 1) >= 0:
        return False
    offset = 0
    for fragment in review_fragments(text, version=2):
        end = offset + len(fragment)
        if (end <= start or offset >= start + len(quote)) and any(c.isalnum() for c in fragment):
            return True
        offset = end
    return False


def next_hint(target, row, observation, evidence, *, facts="", numbered=False):
    """Ground each intervention before showing it to the answering model."""
    check = observation["verdict"]
    focus = observation["focus"]
    if check["keep"] and not document_correction_requested(observation):
        return None
    if not observation["task_notes"] or not focus["turn"]:
        return None
    messages = row["messages"]
    positions = answer_positions(messages)
    if focus["turn"] > len(positions) or target == "sft" and focus["turn"] != len(positions):
        return None
    index = positions[focus["turn"] - 1]
    response = messages[index]
    channels = (response["content"], response.get("reasoning_content", ""))
    defect, preserve = focus["defect"], focus["retain"]
    if not defect.strip():
        return None
    retained = preserve if isinstance(preserve, list) else [preserve]
    recover = any(part and not any(part in text for text in channels) for part in (defect, *retained))
    if recover:
        # Only a document review may recover free-text quotes. Keep the submission and draft intact.
        if (observation.get("checkpoint") or {}).get("document_review") != "single" or not isinstance(preserve, str):
            return None
        defect = _unique_draft_quote(defect, channels)
        preserve = _unique_draft_quote(preserve, channels) if preserve else ""
        if defect is None or preserve is None:
            return None
    anchor = focus["anchor"]
    users = [m["content"] for m in messages[:index] if m["role"] == "user"]
    origin = _anchor_source(anchor, users, evidence, facts)
    if not origin:
        return None
    hint = {"turn": focus["turn"], "index": index, "origin": origin, "anchor": anchor,
            "preserve": preserve}
    if field := _primary_field(observation):
        hint["primary_field"] = field
    if observation.get("response_details", {}).get("fragment_version") == 2:
        hint["fragment_version"] = 2
    corrections = (observation.get("raw_response") or {}).get("correction")
    if corrections and corrections[0].get("also_repair"):
        if target != "sft" or observation.get("response_details", {}).get("linked_reading_repair") != 1:
            return None
        document = review_document(messages, version=hint.get("fragment_version", 1))
        hint["related"] = linked_selections(document, corrections[0])
        if corrections[0].get("protected"):
            hint["protected"] = corrections[0]["protected"]
    elif (corrections and corrections[0].get("replacement") and target == "sft"
          and observation.get("response_details", {}).get("linked_reading_repair") == 1):
        hint["lead_replacement"] = corrections[0]["replacement"]
        if numbered and (span := _numbered_edit(messages, observation)):
            hint["selected_span"] = span
    if disputed := focus.get("disputed"):
        if not all(part and part in response["content"] for part in disputed):
            return None
        hint["reconsider"] = disputed
    elif (observation.get("checkpoint") or {}).get("document_review") == "single" or index != positions[-1]:
        hint["reconsider"] = defect
    # Free-form feedback may quote later turns. Only the final answer's
    # author can see it. Earlier turns receive authenticated excerpts only.
    if index == positions[-1]:
        hint["guidance"] = list(observation["task_notes"])
        # Only this turn's own notes. Review and editing use different sentence
        # splitters, so carry the finding as advice, never reuse its sentence ID.
        for ref, note in document_edits(observation).items():
            if ref.startswith(f"A{focus['turn']}.") and note not in hint["guidance"]:
                hint["guidance"].append(note)
    return hint


def unchanged_task(original, updated, index):
    if (not updated or updated.get("status") != "eligible"
            or any(updated.get(key) != original.get(key) for key in (
                "source_id", "source_context", "qa_contract", "tools", "family_id", "images"))):
        return False
    before, after = original["messages"], updated["messages"]
    return (len(before) == len(after) and before[:index] == after[:index] and before[index+1:] == after[index+1:]
            and after[index]["role"] == "assistant" and not text_issue(after[index].get("content"))
            and not text_issue(after[index].get("reasoning_content")))


def returned_reading_scope(attempt):
    """An author's objection and a refused write are not edits or approval evidence."""
    observed = attempt["observation"]
    details = observed.get("response_details") or {}
    revision = attempt.get("revision") or {}
    if (details.get("reading_editor_version") != 2 or not details.get("leader_turns")
            or observed.get("action") != "repair" or "passage" not in attempt.get("hint", {})
            or "passage_edit" in revision or text_issue(revision.get("reason"))):
        return False
    return (revision.get("issue") == "author_deferred"
            or (revision.get("issue") == "linked_passage_scope_conflict"
                and details.get("linked_reading_repair") == 1 and bool(attempt["hint"].get("related")))
            or (revision.get("issue") == "passage_revision_unavailable"
                and revision["reason"] == "passage_retained_text_changed"))


def resolved_author_objection(earlier, observed, payload):
    """A grounded retraction may preserve this same draft. An objection alone never approves it."""
    if (earlier.get("scope_review") != 2 or earlier["revision"].get("issue") != "author_deferred"
            or observed.get("action") != "release" or earlier["payload"] != payload
            or not returned_reading_scope(earlier)):
        return False
    ordered = earlier["observation"]["raw_response"]
    correction, = ordered["correction"]
    document = review_document(payload["messages"], version=earlier["hint"].get("fragment_version", 1))
    focus = correction["defect"]
    locations = [ref for turn in document for field in ("reasoning", "answer")
                 for ref, quote in turn[field].items() if focus in quote]
    if len(locations) != 1:
        return False
    prior = [{"impact": "material", "references": [ref]}
             for ref in [*locations, *correction.get("also_repair", [])]]
    prior.extend(item for item in ordered.get("watch", []) if item.get("impact") == "material")
    reply = observed["raw_response"]
    return not unchecked_reading_issues(document, reply.get("watch", []), reply["checks"], prior)


def draft_was_revised(history):
    """Returning an untouched draft to its editor is not an applied revision."""
    return any(not attempt.get("scope_return") for attempt in history[:-1])


def same_assignment(first, second):
    return all(first.get(k) == second.get(k) for k in ("passage", "primary_field", "related", "preserve", "protected", "index"))


def _matches_passage_receipt(attempt, before, after):
    edit = attempt["revision"]["passage_edit"]
    field = edit["field"]
    focus = attempt["observation"]["focus"]
    hint = attempt["hint"]
    if (field not in ("content", "reasoning_content")
            or hint.get("primary_field") != _primary_field(attempt["observation"])
            or hint["passage"] != focus["defect"] or hint["preserve"] != focus["retain"]
            or edit["before"] != digest(before) or edit["after"] != digest(after)):
        return False
    observation = attempt["observation"]
    version = observation.get("response_details", {}).get("fragment_version", 1)
    if hint.get("fragment_version", 1) != version:
        return False
    corrections = observation.get("raw_response", {}).get("correction")
    if corrections and corrections[0].get("also_repair"):
        if (observation.get("response_details", {}).get("linked_reading_repair") != 1
                or corrections[0].get("protected") != hint.get("protected")
                or linked_selections(review_document(attempt["payload"]["messages"], version=version), corrections[0])
                != hint.get("related")):
            return False
        omission = edit.get("omit_answer_block") is True
        if omission:
            explanation = attempt["revision"].get("author_observation") or {}
            if (explanation.get("source") != "author" or not isinstance(explanation.get("note"), str)
                    or not explanation["note"].strip()):
                return False
        replay, receipt = apply_linked_passages(before, hint, edit["replacements"], omit_answer_block=omission)
        return replay == after and receipt == {k: v for k, v in edit.items() if k != "skill"}
    if "related" in hint or "replacements" in edit:
        return False
    if "selected_span" in hint:
        if (edit.get("editor") != "lead" or hint["turn"] != focus["turn"]
                or hint["selected_span"] != _numbered_edit(attempt["payload"]["messages"], observation)):
            return False
    old, new = edit["change"]["old_text"], edit["change"]["new_text"]
    if edit.get("editor") == "lead" and (
            not corrections or corrections[0].get("replacement") != new or hint.get("lead_replacement") != new):
        return False
    if not old.strip():
        return False
    if "expanded_from" in edit:
        if edit["expanded_from"] != focus["defect"] or old == focus["defect"]:
            return False
    elif old != focus["defect"]:
        return False
    replay, change = apply_selected_passage(before, hint, field, old, new,
                                            omit_duplicate=edit.get("omit_duplicate") is True)
    if "selected_span" in hint and change != edit["change"]:
        return False
    return bool(focus["retain"].strip()) and replay == after


def review_score(verdict):
    if not verdict or "editor_command" in verdict:
        return None
    return min(verdict["scores"].values()) / 5


def joint_delivery(observation, payload):
    """Project a second set of findings from one call. None requests a fresh reader."""
    checkpoint = observation.get("checkpoint", {})
    version = checkpoint.get("joint_delivery_version")
    if version not in (1, 2):
        return None
    raw = observation["raw_response"]
    read = observation.get("independent_image_read")
    if (not read or not payload.get("images") or read.get("images") != payload["images"]
            or checkpoint.get("response_sha256") != digest(raw)
            or checkpoint.get("candidate_sha256") != digest(payload)):
        return {"status": "invalid", "error": "joint_review_source_mismatch"}
    if "answer_check" not in raw:
        return None
    answer = raw["answer_check"]
    visible = formal_answer_record(payload)
    try:
        if version == 2:
            answer = index_delivery_checks(answer, review_document(visible["messages"]))
        checked = inspect_delivery(answer, visible, visual=True, retain_by_id=True)
    except ValueError as error:
        # A partial set of positive checks cannot approve the draft. A veto
        # or a contradiction must never be replaced by another model's vote.
        if (str(error) == "invalid_delivery_submission" and isinstance(answer, dict)
                and set(answer) == {"checks", "anchor", "retain", "guidance"}
                and all(answer[k] == "" for k in ("anchor", "retain", "guidance"))
                and isinstance(answer["checks"], list)
                and all(isinstance(c, dict) and c.get("ok") is True for c in answer["checks"])):
            return None
        return {"status": "invalid", "error": str(error)}
    return {"status": "observed", "independent_image_read": read, **checked,
            "checkpoint": {"kind": "joint_delivery", "parent_sha256": digest(checkpoint),
                           "candidate_sha256": checked["candidate_sha256"],
                           "response_sha256": checked["response_sha256"]}}


def guided_release_valid(row, payload, config):
    """An export must agree with the final inspected body and the full correction history."""
    try:
        audit = row["guided_review"]
        receipt = row["review_repair"]
        archive = row["reviewed_first_draft"]
        history = audit["attempts"]
        protocol = reading_protocol(config, audit["target"], row)
        limit = config["guided_rounds"]
        final_local = protocol == 2 and limit > 0
        observed = history[-1]["observation"]
        paired = config.get("paired_answers") is True
        single = single_document_review(config, row)
        grade = admission_grade(observed["verdict"], config) if config.get("admission_version") else None
        if receipt.get("grade") != grade:
            return False
        if (audit["version"] != (2 if paired else 1) or receipt["guided_sha256"] != digest(audit)
                or receipt["mode"] != "auto" or receipt["node"] != "review" or receipt["assessment"] != "guided_review"
                or receipt["observation_sha256"] != digest(observed)
                or receipt["review_status"] != ("accepted_with_caveat" if grade == "B" else "accepted")
                or receipt["score"] != review_score(observed["verdict"])
                or receipt["candidate_sha256"] != digest(payload) or receipt["config_sha256"] != digest(config)
                or audit["archive_sha256"] != digest(archive) or not 1 <= len(history) <= limit + 1 + int(final_local)
                or receipt["attempts"] != len(history) - 1 or audit["target"] not in ("sft", "multiturn")
                or history[0]["payload"] != archive["payload"] or history[0]["observation"] != archive["observation"]
                or any(row.get(k) != archive["record"].get(k) for k in (
                    "source_id", "qa_contract", "source_context", "tools", "images", "family_id"))):
            return False
        tools = {"tools": row["tools"]} if row.get("tools") else {}
        media = {"images": row["images"]} if row.get("images") else {}
        canonical = without_control_text_metadata({"messages": row["messages"], **tools, **media})
        if row.get("reasoning_route") == "sft_native_projection":
            messages = row["messages"]
            if audit["target"] != "sft" or payload != {**tools, "question": messages[:-1], "answer": messages[-1]["content"],
                           "reasoning": [messages[-1]["reasoning_content"]]}:
                return False
            payload = canonical
        if (history[-1]["payload"] != payload or payload != canonical
                or row.get("review_observation") != observed):
            return False
        if audit["target"] == "sft":
            lineage = row["native_sft_review_evolution"]
            if (lineage["version"] != 2 or lineage["candidate_sha256"] != digest(payload)
                    or lineage["archive_sha256"] != audit["archive_sha256"]
                    or lineage["action"] != ("revised" if draft_was_revised(history) else "accepted")
                    or row["messages"][:-1] != archive["record"]["messages"][:-1]):
                return False
        if (audit["stop"] != "accepted" or row["status"] != "eligible" or receipt["status"] != "accepted"
                or row["semantic_status"] != "model_assessed" or not passes(observed, config, payload)
                or receipt["verdict"] != observed["verdict"]):
            return False
        returns = 0
        for i, attempt in enumerate(history):
            obs = attempt["observation"]
            goal = config.get("goal_review") == 1
            joint = obs["checkpoint"].get("joint_delivery_version") in (1, 2)
            if joint and (not paired or goal or protocol or not obs.get("independent_image_read")):
                return False
            if protocol in (1, 2):
                from .reading_commands import matches_editor_call
                details = obs["response_details"]
                if details.get("fragment_version", 1) != protocol:
                    return False
                if protocol == 2:
                    access = editor_access(limit, i)
                    request = json.loads(details["leader_request"]["content"])
                    if (request.get("edit_access") != access or request.get("fragment_version") != protocol
                            or not editor_action_allowed(access, obs["raw_response"]["command"])):
                        return False
                    if obs["raw_response"]["command"] == "edit_passage":
                        edit = attempt["revision"]["passage_edit"]
                        if (edit.get("editor") != "lead" or "expanded_from" in edit
                                or details.get("reading_selection") != obs["raw_response"]["selection"]):
                            return False
                turns = review_document(attempt["payload"]["messages"], version=protocol)
                restore = ["previous"] if i else (
                    (archive["record"].get("native_generation") or {}).get("reading_composition") or {}
                ).get("draft_changes", {})
                if not matches_editor_call(obs["raw_response"], obs["response_details"], turns,
                                           guided_schema(turns)["properties"]["checks"], restore):
                    return False
                parsed = parse_editor_submission(obs["raw_response"])
            else:
                parsed = parse_guided_submission(obs["raw_response"], goal=goal, joint=joint)
            if (obs["status"] != "observed" or obs["checkpoint"]["response_sha256"] != digest(obs["raw_response"])
                    or obs["checkpoint"]["candidate_sha256"] != digest(attempt["payload"])
                    or any(obs[k] != v for k, v in parsed.items())):
                return False
            accepted_draft = passes(obs, config, attempt["payload"])
            if goal and not paired:
                return False
            image_read = obs.get("independent_image_read")
            if image_read and image_read.get("images") != row.get("images"):
                return False
            if goal and parsed["action"] == "release" and not image_read:
                if not accepted_draft or "delivery" in attempt or i != len(history)-1:
                    return False
            elif goal and parsed["action"] == "restore":
                if ((i and obs["raw_response"].get("command") != "rollback") or audit["target"] != "sft"
                        or "delivery" in attempt or i == len(history) - 1):
                    return False
            elif single:
                if (len(history) != 1 or not accepted_draft or "delivery" in attempt
                        or obs["checkpoint"].get("document_review") != "single"):
                    return False
            elif paired and accepted_draft:
                delivery = attempt["delivery"]
                projection = joint_delivery(obs, attempt["payload"])
                if projection is not None or delivery["checkpoint"].get("kind") == "joint_delivery":
                    if projection != delivery or delivery.get("status") != "observed":
                        return False
                if image_read and delivery.get("independent_image_read") != image_read:
                    return False
                visible = formal_answer_record(attempt["payload"])
                checkpoint = delivery["checkpoint"]
                version = checkpoint.get("document_basis_version")
                document = type(version) is int and version == 1
                if ("document_basis_version" in checkpoint or "document_basis_sha256" in checkpoint
                        or "independent_basis" in delivery):
                    if (not document or "independent_image_read" in delivery
                            or not valid_basis(delivery.get("independent_basis"), len(answer_positions(visible["messages"])))
                            or checkpoint["document_basis_sha256"] != digest(delivery["independent_basis"])):
                        return False
                    if "document_submission" in delivery.get("response_details", {}):
                        wire = delivery["response_details"]["document_submission"]
                        assigned = (review_document(visible["messages"])
                                    if isinstance(wire, dict) and isinstance(wire.get("checks"), dict) else None)
                        if document_decisions(wire, assigned_turns=assigned) != delivery["raw_response"]:
                            return False
                checked = inspect_delivery(delivery["raw_response"], visible,
                    visual="independent_image_read" in delivery, document=document, retain_by_id=document,
                    recheck_refs=delivery_recheck_refs(history[:i], visible["messages"]) if document and i else ())
                if (delivery["status"] != "observed" or any(delivery[k] != v for k, v in checked.items())
                        or checkpoint["response_sha256"] != checked["response_sha256"]
                        or checkpoint["candidate_sha256"] != checked["candidate_sha256"]
                        or checked["passed"] != (i == len(history)-1)):
                    return False
            elif goal and (parsed["action"] != "repair" or "delivery" in attempt):
                return False
            if i:
                earlier = history[i-1]
                if earlier.get("scope_return"):
                    returns += 1
                    if (returns > 1 or not goal or audit["target"] != "sft"
                            or not returned_reading_scope(earlier) or earlier["payload"] != attempt["payload"]
                            or earlier["hint"]["passage"] != earlier["observation"]["focus"]["defect"]
                            or earlier["hint"]["preserve"] != earlier["observation"]["focus"]["retain"]):
                        return False
                    if parsed["action"] == "repair":
                        if "passage" not in attempt["hint"] or same_assignment(earlier["hint"], attempt["hint"]):
                            return False
                    elif not resolved_author_objection(earlier, obs, attempt["payload"]):
                        return False
                    continue
                position = earlier["hint"]["index"]
                current, previous = attempt["payload"]["messages"], earlier["payload"]["messages"]
                if ((not paired and passes(earlier["observation"], config, earlier["payload"]))
                        or not 0 <= position < len(previous)
                        or previous[position]["role"] != "assistant" or current[position]["role"] != "assistant"
                        or previous[:position] != current[:position] or previous[position+1:] != current[position+1:]):
                    return False
                if goal and earlier["observation"]["action"] == "restore":
                    decision = earlier["observation"]
                    hint = {"turn": len(answer_positions(previous)), "index": len(previous)-1,
                            "restore": decision["raw_response"]["restore"]}
                    restored = (undo_editor_revision(history[i-2], previous[position], decision) if i > 1
                                else restore_reading_draft(archive["record"], previous[position], decision))
                    if (not restored or earlier["hint"] != hint
                            or restored["passage_edit"] != earlier["revision"]["passage_edit"]
                            or restored["passage_edit"]["after"] != digest(current[position])):
                        return False
                elif ("editor_command" in parsed["verdict"] or "passage" in earlier["hint"]
                      or "passage_edit" in earlier.get("revision", {})) and (
                        not _matches_passage_receipt(earlier, previous[position], current[position])):
                    return False
        return True
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, UnicodeError):
        return False


def guided_review_summary(records):
    summary = dict(candidates=0, first_pass=0, revised_pass=0, held=0, assessed_drafts=0, stop_reasons={})
    for row in records:
        audit = row.get("guided_review")
        if not audit:
            continue
        summary["candidates"] += 1
        summary["assessed_drafts"] += sum(a["observation"].get("status") == "observed" for a in audit["attempts"])
        if audit.get("version") == 2:
            deliveries = [a["delivery"] for a in audit["attempts"] if "delivery" in a]
            joint = sum(d.get("checkpoint", {}).get("kind") == "joint_delivery" for d in deliveries)
            summary["answer_only_reviews"] = summary.get("answer_only_reviews", 0) + len(deliveries) - joint
            if joint:
                summary["joint_delivery_reviews"] = summary.get("joint_delivery_reviews", 0) + joint
        if audit["stop"] == "revised_unreviewed" and row.get("status") == "eligible":
            summary["revised_unreviewed"] = summary.get("revised_unreviewed", 0) + 1
        elif audit["stop"] == "accepted" and row.get("status") == "eligible":
            grade = row.get("review_repair", {}).get("grade")
            if grade:
                counts = summary.setdefault("admitted_by_grade", {"S": 0, "A": 0, "B": 0})
                counts[grade] += 1
            if grade != "B":
                summary["revised_pass" if draft_was_revised(audit["attempts"]) else "first_pass"] += 1
        else:
            summary["held"] += 1
            reasons = summary["stop_reasons"]
            reason = audit["stop"] if audit["stop"] != "accepted" else row.get("reason") or "export_blocked"
            reasons[reason] = reasons.get(reason, 0) + 1
    return summary
