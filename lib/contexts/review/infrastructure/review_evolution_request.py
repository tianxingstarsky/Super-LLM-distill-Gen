"""Submit one review and both guidance scopes through existing strict tools."""
from copy import deepcopy
import json
import re

from lib.contexts.review.contracts import (
    review_evolution_submission_schema, parse_review_evolution_submission,
)
from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from lib.domain.workflow_quality import canonical
from ..application.review_dialogue import review_in_context
from ..domain.candidate_content import candidate_digest
from ..domain.review_dialogue import missing_review_fields, project_tool_ids
from ..domain.preference_comparison import comparison_submission_schema

SUBMIT_REVIEW_EVOLUTION = "submit_review_evolution"
SUBMISSION_INSTRUCTION = (
    "提交时使用 submit_review_evolution 的扁平参数合同。质量判断和各维度分数直接写入工具参数顶层；"
    "memory_status 与 memory_items 也在顶层。程序会构造 verdict、scores 和 memory_proposal，"
    "不要自行增加这些嵌套对象，不要重复分数或判断字段。这里只规定传输格式，不改变质量标准。"
)


def _review_system(runtime, system, payload):
    if "production_context" in payload and payload.get("submission_contract") != "goal_review_v1":
        return system + "\n" + runtime.recipe["production_lead"]["review"]
    return system


def request_preference_review(runtime, key, role, payload):
    from lib.infrastructure.workflow_agent_experience import experience_system
    name = "submit_preference_review"
    prompt_id = "workflow.preference_design_check"
    system = runtime.prompt_text(prompt_id, stage="preference") + experience_system(runtime.recipe, prompt_id)
    tool = {"type": "function", "function": {"name": name, "strict": True,
        "description": "Compare A and B on the original task. Submit both grades and the decision once.",
        "parameters": comparison_submission_schema(payload["contrast_required"])}}
    practice = runtime.recipe.get("preference_review_examples")
    if practice:
        if practice.get("version") != 1:
            raise ValueError("invalid_preference_review_examples_version")
        if not payload["contrast_required"]:
            practice = {**practice, "pairs": [(question, {k: v for k, v in grade.items() if not k.startswith("contrast_")})
                                               for question, grade in practice["pairs"]]}
    prepared = _practice_messages(_review_system(runtime, system, payload), practice, name)
    prepared.append({"role": "user", "content": canonical(payload)})
    return _request_submission(runtime, key, role, prepared, tool, retain_incomplete=True)


def request_answer_delivery(runtime, key, role, payload, practice):
    """Fresh reviewer context, without the rationale or a previous grade."""
    from ..domain.answer_delivery import delivery_document, delivery_schema, inspect_delivery
    candidate = payload["candidate"]
    document = delivery_document(candidate)
    payload = {**payload, "candidate": document}
    examples = practice.get("practice")
    indexed = practice.get("version") == "answer-delivery/3"
    if examples:
        examples = {**examples, "closing": examples["closing"] + "\n只调用 submit_answer_delivery 一次提交。"}
    return _guided_check(runtime, key, role, payload, practice["system"], practice=examples,
        name="submit_answer_delivery", description="Check the visible response to each user turn.",
        schema=delivery_schema(turns=document["turns"], retain_by_id=indexed),
        parse=lambda raw: inspect_delivery(raw, candidate, retain_by_id=indexed))


def request_guided_review(runtime, key, role, payload, practice, *, investigation=None):
    from ..domain.guided_review import guided_schema, goal_review_schema, parse_guided_submission
    goal = payload.get("submission_contract") == "goal_review_v1"
    tracking = goal and practice.get("issue_tracking") == 1
    reading = tracking and payload.get("reading_review_version") == 2
    linked = reading and payload.get("linked_reading_repair") == 1
    direct_edit = linked and practice.get("direct_edit") == 1
    draft_changes = payload.get("draft_changes", {})
    system = "\n".join(filter(None, [practice["system"], practice["custom"]]))

    def parse(raw):
        if goal and not tracking and isinstance(raw, dict) and "watch" in raw:
            raise ValueError("invalid_goal_decision")
        parsed = parse_guided_submission(raw, goal=goal)
        if tracking and any(("impact" in issue) != reading for issue in raw.get("watch", [])):
            raise ValueError("invalid_reading_impact")
        if goal and not linked and any("also_repair" in patch for patch in raw["correction"]):
            raise ValueError("unexpected_linked_repair")
        if goal and not direct_edit and any("replacement" in patch for patch in raw["correction"]):
            raise ValueError("unexpected_direct_edit")
        if "restore" in raw and (not draft_changes or any(ref not in draft_changes for ref in raw["restore"])):
            raise ValueError("unknown_draft_change")
        if linked and raw["action"] == "repair":
            from ..domain.revision_issues import linked_selections
            linked_selections(payload["candidate"]["turns"], raw["correction"][0])
        return parsed

    schema = (goal_review_schema(payload["candidate"]["turns"], track_issues=tracking, reading_impact=reading,
                                 linked_repair=linked, reading_check_targets=payload.get("reading_check_targets") == 1,
                                 reading_edit_refs=linked and payload.get("reading_edit_refs") == 1,
                                 draft_changes=draft_changes, direct_edit=direct_edit)
              if goal else guided_schema(payload["candidate"]["turns"]))
    if linked and payload.get("reading_focus") == 1:
        fields = schema["properties"]
        fields["checks"]["description"] = (
            "每格填一个编号。premise 可指读者的要求或选段中的依据。单独核实旁注时，inference 和 claim "
            "可以对照一处错误和一处正确表述。test 说明具体差异、反例或核查结果。")
        fields["watch"]["items"]["properties"]["impact"]["description"] = (
            "material 包括违反读者明确要求或无依据的断言。style 是读者未要求的个人表达偏好。resolved 已有依据排除。")
    return _guided_check(runtime, key, role, payload, system, practice=practice, investigation=investigation,
        name="submit_guided_review", description="Inspect the complete draft. Identify a grounded correction only if needed.",
        schema=schema, parse=parse)


def _reading_wire(payload):
    """Point to an exact run of learner-visible lines. Keep the complete text for validation."""
    source = payload.get("source_evidence")
    turns = payload["candidate"]["turns"]
    if len(turns) != 1 or not isinstance(source, dict) or set(source) != {"teacher_evidence"}:
        return payload
    text = source["teacher_evidence"]
    if not isinstance(text, str) or not text.strip():
        return payload
    lines = turns[0]["user"]
    full = "".join(lines.values())
    start = full.find(text)
    if start < 0 or full.find(text, start + 1) >= 0:
        return payload
    end = start + len(text)
    refs, offset = [], 0
    for ref, line in lines.items():
        if offset < end and offset + len(line) > start:
            refs.append(ref)
        offset += len(line)
    if "".join(lines[ref] for ref in refs).strip() != text.strip():
        return payload
    return {**payload, "source_evidence": {"visible_user_lines": refs}}


def uses_review_tools(client):
    return (getattr(client, "api_format", None) == "chat"
            and (getattr(client, "model_info", None) or {}).get("tools") is True
            and callable(getattr(client, "tool_turn", None)))


def _guided_check(runtime, key, role, payload, system, *, name, description, schema, parse, practice=None,
                  investigation=None):
    client = runtime.client(role, stage="review")
    if uses_review_tools(client):
        tool = {"type": "function", "function": {"name": name, "strict": True,
            "description": description, "parameters": schema}}
        if practice:
            previous = practice.get("leader_attempts")
            basis = []
            if investigation and investigation.reading.get("version") == 1 and not previous:
                goal = runtime.recipe["production_lead"]["goal"]
                required = (goal.get("reading_composition") or {}).get("tool_choice") == "required"

                def read(blind_key, messages, basis_tool, capture, *, consult=False):
                    return _tool_turn(runtime, blind_key, role, messages, basis_tool, True, capture=capture,
                                      require_tool=required, investigation=investigation if consult else None)

                basis = investigation.establish_basis(payload, read)
            prepared = _practice_messages(_review_system(runtime, system, payload), {**practice, "opening": ""}, name)
            body = _reading_wire(payload) if payload.get("reading_editor_version") == 2 else payload
            prepared.append({"role": "user", "content": json.dumps(body, ensure_ascii=False, separators=(",", ":"))})
            if payload.get("submission_contract") == "goal_review_v1" and (lead := getattr(runtime, "production_lead", None)):
                # Place prior exchanges before the closing tool instruction and current draft.
                if previous:
                    current = {k: v for k, v in body.items() if k != "prior_revisions"}
                    prepared[-1]["content"] = json.dumps(current, ensure_ascii=False, separators=(",", ":"))
                available = [tool, *investigation.tools] if investigation else [tool]
                with_basis = [*prepared[:-1], *basis, prepared[-1]]
                prepared[-2:-2] = lead.review_dialogue(client, role, with_basis, available,
                    **({"prior_attempts": previous} if previous else {}))
            prepared[-1:-1] = basis
        else:
            prepared = [{"role": "system", "content": system + f"\n只调用 {name} 一次提交。"},
                        {"role": "user", "content": canonical(payload)}]
        return _request_submission(runtime, key, role, prepared, tool, retain_incomplete=True,
                                   payload=payload, parse=parse, investigation=investigation)
    instruction = system + "\n返回符合此结构的 JSON 对象。\n" + canonical(schema)
    return request_json_review(runtime, key, role, payload, parse, instruction=instruction)


def _review_question(runtime, payload):
    if "production_context" in payload:
        return (runtime.recipe.get("production_lead") or {}).get("review_question")


def request_json_review(runtime, key, role, payload, parse, *, instruction=None):
    question = _review_question(runtime, payload)

    def submit(call_key, exchange):
        raw = runtime.ask(call_key, role, "workflow.review_score", payload, model_stage="review",
            prompt_stage="review", instruction=instruction, allow_reasoning_fallback=False,
            structured_response_attempts=1, **({"capture_response_details": True} if question else {}),
            **({"review_exchange": exchange} if exchange else {}))
        details = getattr(raw, "response_details", {})
        assistant = {"role": "assistant", "content": canonical(raw)}
        if "reasoning_content" in details:
            assistant["reasoning_content"] = details["reasoning_content"]
        return raw, details, assistant

    assessment, raw, details = review_in_context(key, payload, question, submit, parse)
    if payload.get("reading_review_version") == 2 and assessment["verdict"]["keep"]:
        # Text-only reviewers do not have the paired tool protocol for a follow-up.
        from ..domain.revision_issues import unchecked_reading_issues, unchanged_reading_issues
        uncovered = unchecked_reading_issues(payload["candidate"]["turns"], raw.get("watch", []),
                                             assessment["checks"], unchanged_reading_issues(payload))
        if uncovered:
            details = {**details, "review_dialogue": {"outcome": "unresolved", "reading_issues": uncovered}}
    return assessment, raw, details


def request_review_evolution(runtime, key, role, payload, *, examples=None):
    schema = review_evolution_submission_schema()
    dialogue = payload.get("submission_contract") == "dialogue_verdict_flat_v1"
    if dialogue:
        # The complete-dialogue observer stores evidence for later learning.
        # It never writes correction instructions or a reusable policy here.
        for key_name in ("task_notes", "memory_status", "memory_items"):
            schema["properties"].pop(key_name)
            schema["required"].remove(key_name)
        name = "submit_dialogue_review"
        description = "Assess the complete conversation once, including earlier turns."
        system = examples["tool_prompt"]
    else:
        name = SUBMIT_REVIEW_EVOLUTION
        description = "Submit the current draft review, temporary task instructions and optional reusable experience together."
        system = runtime.prompt_text("workflow.review_score", stage="review") + "\n\n" + SUBMISSION_INSTRUCTION
    tool = {"type": "function", "function": {"name": name, "description": description,
        "strict": True, "parameters": schema}}
    prepared = _practice_messages(_review_system(runtime, system, payload), examples, name)
    content = canonical(payload)
    if examples and examples["version"] in (3, 4, 5, 6):
        # Canonical ordering puts private reasoning after the delivered answer. Keep every
        # field, but end the evidence with what the user would actually read.
        document = json.loads(content)
        candidate = document.pop("candidate")
        for message in candidate["messages"]:
            if "content" in message:
                message["content"] = message.pop("content")
        document["candidate"] = candidate
        content = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    prepared.append({"role": "user", "content": content})
    def parse(raw):
        if not dialogue:
            return parse_review_evolution_submission(raw)
        if not isinstance(raw, dict) or set(raw) != set(schema["required"]):
            raise ValueError("invalid_dialogue_review_submission")
        from lib.domain.workflow_quality import verdict
        return {"verdict": verdict(raw)}

    return _request_submission(runtime, key, role, prepared, tool, payload=payload, parse=parse)


def _practice_messages(system, examples, name):
    prepared = [{"role": "system", "content": system}]
    if examples:
        prepared[0]["content"] += "\n" + examples["opening"]
        for question, reply in examples.get("preservation_pairs", ()):
            prepared.extend([{"role": "user", "content": question},
                             {"role": "assistant", "content": reply, "reasoning_content": ""}])
        for index, (question, judgment, *consultations) in enumerate(examples["pairs"]):
            prepared.append({"role": "user", "content": question})
            for step, lookup in enumerate(consultations):
                call_id = f"practice_lookup_{index}_{step}"
                prepared.append({"role": "assistant", "content": "", "tool_calls": [{
                    "type": "function", "id": call_id, "function": {
                        "name": lookup["name"], "arguments": canonical(lookup["arguments"])}}]})
                prepared.append({"role": "tool", "tool_call_id": call_id,
                                 "content": canonical({"practice": True, **lookup["observation"]})})
            if examples["version"] == 1 and isinstance(judgment, str):
                prepared.append({"role": "assistant", "content": judgment, "reasoning_content": ""})
                continue
            identifier = f"practice_review_{index}"
            # For a reading lesson preserve the author's evidence-before-decision
            # dialogue. Canonical JSON elsewhere keeps old request prefixes stable.
            arguments = (json.dumps(judgment, ensure_ascii=False, separators=(",", ":"))
                         if examples.get("reading_edit_refs") == 1 else canonical(judgment))
            call = {"type": "function", "id": identifier, "function": {"name": name, "arguments": arguments}}
            prepared.append({"role": "assistant", "content": "", "reasoning_content": "", "tool_calls": [call]})
            prepared.append({"role": "tool", "tool_call_id": identifier, "content": "示范结束，未执行实际提交。"})
        prepared.append({"role": "system", "content": examples["closing"]})
    return prepared


def _subject_tool(tool, instruction):
    """One finding names one subject. The assessment still cites all supporting lines in checks."""
    projected = deepcopy(tool)
    watch = projected["function"]["parameters"]["properties"]["watch"]["items"]
    del watch["properties"]["references"]
    watch["properties"]["subject"] = {"type": "string", "description": instruction}
    watch["required"] = list(watch["properties"])
    return projected


def _restore_watch_references(turn, *, shared_history=False):
    """A retained turn may use either wire spelling of exactly the same subject."""
    raw, details, assistant = turn
    items = raw.get("watch") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        return turn
    watch = []
    for item in items:
        if not isinstance(item, dict) or "subject" not in item:
            if not shared_history:
                return turn
            watch.append(item)
            continue
        subject = item["subject"]
        if not isinstance(subject, str) or ("references" in item and (
                not shared_history or item["references"] != [subject])):
            # Never union two selections, discard a reference or pick a winner.
            # Leave the conflict to the normal submission check and clarification.
            return turn
        normalized = {**item, "references": [subject]}
        del normalized["subject"]
        watch.append(normalized)
    if watch == items:
        return turn
    return {**raw, "watch": watch}, {**details, "original_submission": raw}, assistant


def _reading_premises(checks, document):
    """Project a joint citation into the single-ID contract, preserving every premise and the joint test."""
    if len(document) != 1 or not isinstance(checks, list):
        return checks, []
    user = document[0]["user"]
    expanded, groups = [], []
    for index, check in enumerate(checks):
        if (not isinstance(check, dict) or not isinstance(check.get("premise"), str)
                or not isinstance(check.get("claim"), str) or check["claim"] not in document[0]["answer"]
                or not isinstance(check.get("inference"), str) or check["inference"] not in document[0]["reasoning"]):
            # Completion refers to the original check indices. Keep all indices stable on a partial submission.
            return checks, []
        premise = check["premise"]
        if premise not in user:
            refs = re.split(r"(?:\s*[,、，]\s*|\s+)", premise.strip())
            if (1 < len(refs) <= len(user) and len(set(refs)) == len(refs)
                    and all(user.get(ref, "").strip() for ref in refs)):
                groups.append({"index": index, "premises": refs})
                expanded.extend({**check, "premise": ref} for ref in refs)
                continue
            return checks, []
        expanded.append(check)
    return expanded, groups


def _resolve_reading_turn(turn, document, *, reading_focus=False):
    """Keep the signed tool call and normalize only explicit, unambiguous values."""
    from ..domain.guided_review import resolve_reading_selection

    raw, details, assistant = turn
    try:
        resolved, selection = resolve_reading_selection(raw, document)
    except ValueError as error:
        invalid = ModelJSONError(1)
        invalid.response_details = {"original_submission": raw, **details}
        raise invalid from error
    # Some tool servers echo individual scores alongside the nested object.
    # Never fill a missing score, convert a value or prefer one conflicting score.
    scores = raw.get("scores") if isinstance(raw, dict) else None
    if isinstance(scores, dict):
        # "reasoning" can also name the rationale, so it isn't an unambiguous score.
        echoes = {"correctness", "grounding", "instruction", "safety"} & raw.keys()
        if echoes and all(type(raw[k]) is int and type(scores.get(k)) is int and raw[k] == scores[k] for k in echoes):
            resolved = {k: v for k, v in resolved.items() if k not in echoes}
    # A local tool server sometimes echoes a blank annotation on each watch.
    # Keep the original call and let the closed schema reject any actual text.
    if reading_focus and isinstance(resolved, dict) and isinstance(resolved.get("watch"), list):
        watch = [{k: v for k, v in item.items() if k != "impact_note" or v != ""}
                 if isinstance(item, dict) else item for item in resolved["watch"]]
        if watch != resolved["watch"]:
            resolved = {**resolved, "watch": watch}
    if reading_focus and isinstance(resolved, dict):
        checks, groups = _reading_premises(resolved.get("checks"), document)
        if groups:
            resolved = {**resolved, "checks": checks}
            details = {**details, "reading_premise_groups": groups}
    if resolved is raw:
        return turn
    return (resolved, {"original_submission": raw, **details,
                       **({"reading_selection": selection} if selection else {})}, assistant)


def _graded_reading_fields(turn, properties):
    """Decode only explicit values. Keep the wire receipt and revalidate every claim as usual."""
    raw, details, assistant = turn
    if not isinstance(raw, dict):
        return turn
    decision = raw.copy()
    if isinstance(raw.get("checks"), str):
        try:
            checks = json.loads(raw["checks"])
        except (ValueError, RecursionError):
            checks = None
        if isinstance(checks, list):
            decision["checks"] = checks
    if raw.get("restore") == [] and raw.get("action") != "restore" and "restore" not in properties:
        del decision["restore"]
    patches = raw.get("correction")
    if (raw.get("action") == "repair" and not {"reason", "reasoning"}.intersection(raw)
            and isinstance(patches, list) and len(patches) == 1
            and isinstance(patches[0], dict) and patches[0].get("guidance")):
        decision["reason"] = patches[0]["guidance"]
        details = {**details, "reason_source": "correction.guidance"}
    if decision == raw:
        return turn
    return decision, {"original_submission": raw, **details}, assistant


def _request_submission(runtime, key, role, prepared, tool, *, retain_incomplete=False, payload=None, parse=None,
                        investigation=None):
    from lib.contexts.workflows.contracts import apply_open_qa
    name = tool["function"]["name"]
    prepared = apply_open_qa(getattr(runtime, "recipe", {}).get("open_qa"), "reviewer", prepared, submission=name)
    goal = (getattr(runtime, "recipe", {}).get("production_lead") or {}).get("goal") or {}
    guided_goal = name == "submit_guided_review" and goal and payload.get("submission_contract") == "goal_review_v1"
    conversation = goal.get("conversation", {})
    subject = guided_goal and payload.get("watch_subject")
    reading_focus = guided_goal and payload.get("reading_focus") == 1
    wire_tool = _subject_tool(tool, subject) if subject else tool

    def submit(call_key, exchange, capture=None):
        messages = [*prepared, *exchange]
        revisions = (payload or {}).get("prior_revisions")
        turn = _tool_turn(runtime, call_key, role, messages, wire_tool, retain_incomplete, capture=capture,
                          investigation=investigation if capture else None,
                          require_tool=bool(guided_goal and payload.get("linked_reading_repair")
                              and (goal.get("reading_composition") or {}).get("tool_choice") == "required"),
                          edited=bool(revisions and revisions[-1].get("applied_edit")))
        if guided_goal:
            # Confirmation is a real turn. A subsequent quote request answers the
            # confirmation, not the original tool call a second time.
            if capture:
                messages = [*prepared, *exchange[:-1]]
                turn = (turn[0], turn[1], exchange[-1])
            recover = conversation.get("version") == 2
            references = payload.get("reading_edit_refs") == 1
            editor = (goal.get("reading_composition") or {}).get("reference_editor", {})
            if references and recover and editor.get("direct_edit") == 1:
                turn = _graded_reading_fields(turn, tool["function"]["parameters"]["properties"])
            if subject or references:
                turn = _restore_watch_references(turn, shared_history=references)
            if references:
                turn = _resolve_reading_turn(turn, payload["candidate"]["turns"], reading_focus=reading_focus)
            if recover and payload.get("reading_editor_version") == 2:
                original, details, assistant = turn
                # These decisions cannot authorize an edit. Do not guess a missing
                # action, overwrite an explicit value or complete a repair this way.
                if (isinstance(original, dict) and original.get("action") in ("release", "hold", "check")
                        and "correction" not in original):
                    turn = ({**original, "correction": []},
                            {"original_submission": original, **details, "empty_correction": True}, assistant)
            if recover:
                from ..domain.goal_review import partition_repair_memory
                raw, withheld = partition_repair_memory(turn[0], all_actions=bool(capture),
                                                       isolate_proposals=goal.get("issue_tracking") == 1)
                if withheld:
                    turn = (raw, {"original_submission": turn[0], **turn[1], "withheld_memory": withheld}, turn[2])
            if recover and isinstance(turn[0], dict) and not {"reason", "reasoning"}.intersection(turn[0]):
                if payload.get("reading_editor_version") == 2:
                    from ..domain.guided_review import reading_release_basis
                    basis = reading_release_basis(turn[0], tool["function"]["parameters"], payload,
                                                  runtime.recipe["review_repair"])
                    if basis:
                        original, details, assistant = turn
                        return ({**original, "reason": basis},
                                {"original_submission": original, **details, "reason_source": "checks.test"},
                                assistant)
                return _complete_fields(runtime, call_key, role, messages, tool, turn,
                    conversation["complete_reason"], reason_only=True, capture=capture)
            return _complete_evidence(runtime, call_key, role, messages, turn, payload["candidate"]["turns"],
                allow_repair=recover, quote_note=conversation.get("repair_quotes"), capture=capture,
                related_note=(goal.get("reading_composition") or {}).get("confirm_related")
                if payload.get("linked_reading_repair") == 1 else None,
                evidence=payload.get("source_evidence"))
        if exchange:
            note = runtime.recipe["production_lead"].get("complete_fields")
            if note:
                return _complete_fields(runtime, call_key, role, messages, tool, turn, note)
        return turn

    if guided_goal and goal.get("verify_decision") and conversation.get("tool_history"):
        from ..application.review_dialogue import decide_in_conversation
        reading = goal.get("reading_composition") or {}
        return decide_in_conversation(key, payload, prepared, submit, parse, goal["verify_decision"],
                                      runtime.recipe["review_repair"],
                                      reading_question=reading.get("verify_decision") if reading_focus else None,
                                      reading_schema=tool["function"]["parameters"] if reading_focus else None,
                                      investigation=investigation)
    if parse is None:
        raw, details, _ = submit(key, ())
        return raw, details
    return review_in_context(key, payload, _review_question(runtime, payload), submit, parse)


def _complete_evidence(runtime, key, role, messages, turn, turns, *, allow_repair=False, quote_note=None,
                       capture=None, evidence=None, related_note=None):
    from ..domain.guided_review import complete_evidence, evidence_completion_schema
    raw, details, assistant = turn
    call_id = assistant["tool_calls"][0].get("id")
    if not isinstance(call_id, str) or not call_id.strip():
        return turn
    schema = evidence_completion_schema(raw, turns, runtime.recipe["review_repair"],
        allow_repair=allow_repair, repair_quotes=bool(quote_note), resolve_anchor=bool(capture),
        confirm_related=bool(related_note),
        label_sources=bool((runtime.recipe.get("production_lead") or {}).get("goal", {}).get("teacher_python")),
        evidence=evidence, facts=(runtime.recipe.get("open_qa") or {}).get("facts", ""))
    if not schema:
        return turn
    note = ("原判断、评分和每项 test 已锁定。check_1 指原 checks 第一项，依次类推。"
            "按各项 test 从原文选对应证据，每格只填一个现有 U、R 或 A 编号，不附解释。"
            "若找不到支持，该格填空字符串，保留未核实状态。")
    if not any(key.startswith("check_") for key in schema["required"]):
        note = ""
    if set(schema["required"]) & {"correction_retain", "correction_defect"}:
        note += ("\n" if note else "") + quote_note
    if "correction_related" in schema["required"]:
        note += ("\n" if note else "") + related_note
    if "correction_anchor" in schema["required"]:
        note += ("\n" if note else "") + "返修依据没有在用户原话或已知事实中定位。请核实原评语，选择支持该修改的用户原句 U 编号，找不到就留空。"
    tool = {"type": "function", "function": {"name": "complete_review_evidence", "description": note,
            "strict": True, "parameters": schema}}
    feedback = {"role": "tool", "tool_call_id": call_id,
                "content": canonical({"instruction": note, "unresolved": schema["required"]})}
    completion_key = ["review_evidence", key, candidate_digest([assistant, feedback])]
    record = {"submitted": raw, "feedback": feedback, "key": completion_key}
    receipt = {**details, "evidence_completion": record}
    try:
        patch, extra, _ = _tool_turn(runtime, completion_key, role, [*messages, assistant, feedback], tool, True,
                                     capture=capture)
    except (ModelJSONError, ModelRequestError, ModelStreamError, ModelQueueTimeout, BudgetExceeded) as error:
        record["response_details"] = getattr(error, "response_details", {})
        error.response_details = receipt
        raise
    record.update(fields=patch, response_details=extra)
    try:
        return complete_evidence(raw, turns, schema, patch), receipt, assistant
    except ValueError as error:
        invalid = ModelJSONError(1)
        invalid.response_details = receipt
        raise invalid from error


def _decision_fields(tool):
    # Strict tools declare all properties. Optional notes are never evidence for
    # a decision, and their absence alone must not require a second submission.
    schema = tool["function"]["parameters"]
    if "watch" in schema["properties"]:
        return {**schema, "required": [name for name in schema["required"] if name != "watch"]}
    return schema


def _complete_fields(runtime, key, role, messages, tool, turn, note, *, reason_only=False, capture=None):
    """Keep the submitted verdict and request only the missing fields."""
    from jsonschema import Draft202012Validator
    raw, details, assistant = turn
    schema = missing_review_fields(_decision_fields(tool), raw, reason_only=reason_only)
    if not schema:
        return turn
    supplement = {"type": "function", "function": {"name": "complete_review_fields",
        "description": note, "strict": True, "parameters": schema}}
    feedback = {"role": "tool", "tool_call_id": assistant["tool_calls"][0]["id"],
                "content": canonical({"instruction": note, "missing": schema["required"]})}
    completion_key = ["review_fields", key, candidate_digest([assistant, feedback])]
    record = {"submitted": raw, "feedback": feedback, "key": completion_key}
    receipt = {**details, "field_completion": record}
    try:
        patch, extra, _ = _tool_turn(runtime, completion_key, role, [*messages, assistant, feedback], supplement, True,
                                     capture=capture)
    except (ModelJSONError, ModelRequestError, ModelStreamError, ModelQueueTimeout, BudgetExceeded) as error:
        record["response_details"] = getattr(error, "response_details", {})
        error.response_details = receipt
        raise
    record.update(fields=patch, response_details=extra)
    if not Draft202012Validator(schema).is_valid(patch):
        invalid = ModelJSONError(1)
        invalid.response_details = receipt
        raise invalid
    return {**raw, **patch}, receipt, assistant


def _tool_turn(runtime, key, role, prepared, tool, retain_incomplete, *, edited=False, capture=None,
               require_tool=False, investigation=None):
    from lib.bootstrap.review_evolution import review_evolution_tool_transport
    name = tool["function"]["name"]

    def request(messages, tools):
        wire = project_tool_ids(messages) if capture else messages
        goal = (getattr(runtime, "recipe", {}).get("production_lead") or {}).get("goal") or {}
        editor = (goal.get("reading_composition") or {}).get("reference_editor") or {}
        menu = investigation and editor.get("require_menu") == 1
        return review_evolution_tool_transport(runtime).prepared_tool_turn(key, role, wire, tools,
            model_stage="review", strict=True, capture_details=True,
            **({"require_tool": True} if require_tool and (len(tools) == 1 or menu) else {}),
            **({"checkpoint_incomplete": True} if retain_incomplete else {}))
    try:
        if investigation:
            prepared, response = investigation.consult(prepared, tool, request, capture)
        else:
            response = request(prepared, [tool])
    except ValueError as error:
        details = getattr(error, "response_details", {})
        if str(error) != "invalid_model_tool_arguments" or not details.get("incomplete_response"):
            raise
        invalid = ModelJSONError(1)
        invalid.response_details = deepcopy(details)
        raise invalid from error
    try:
        assistant = response["assistant"]
        if capture:
            capture(prepared, assistant)
        calls = assistant.get("tool_calls", [])
        if len(calls) != 1 or calls[0].get("function", {}).get("name") != name:
            raise ValueError("review_evolution_submission_invalid")
        raw = json.loads(calls[0]["function"]["arguments"])
        aside = (assistant.get("content") or "").strip()
        goal = (getattr(runtime, "recipe", {}).get("production_lead") or {}).get("goal") or {}
        confirm = None
        # Confirmation cannot supply a missing decision, a score or a check.
        # Legacy tasks only support confirming requests to repair.
        # A reader's observation carries no decision. Keep the assistant's
        # accompanying text on the wire, but only index validated tool arguments.
        if (aside and name not in {"confirm_review_repair", "confirm_passage_submission",
                                   "record_reading_basis", "amend_reading_basis", "trace_reading_claims"}
                and not (goal and _consistent_note(aside, name, raw))):
            from jsonschema import Draft202012Validator
            if edited and isinstance(raw, dict) and raw.get("action") == "release":
                confirm = goal.get("conversation", {}).get("confirm_passage")
            elif isinstance(raw, dict) and raw.get("action") == "repair":
                confirm = goal.get("conversation", {}).get("confirm_repair")
            if not (confirm and name == "submit_guided_review" and isinstance(raw, dict)
                    and calls[0].get("id")
                    and Draft202012Validator(_decision_fields(tool)).is_valid(raw)):
                raise ValueError("review_evolution_submission_invalid")
    except (KeyError, TypeError, ValueError) as error:
        invalid = ModelJSONError(1)
        if retain_incomplete:
            invalid.response_details = deepcopy(response.get("response_details", {}))
        raise invalid from error
    if confirm:
        return _confirm_submission(runtime, key, role, prepared, response, raw, confirm, capture=capture)
    return deepcopy(raw), deepcopy(response.get("response_details", {})), assistant


def _confirm_submission(runtime, key, role, prepared, response, raw, note, *, capture=None):
    """Ask the same lead to resolve a mixed submission, then apply the unchanged review checks."""
    assistant = response["assistant"]
    feedback = {"role": "tool", "tool_call_id": assistant["tool_calls"][0]["id"], "content": note}
    schema = {"type": "object", "properties": {"confirm": {"type": "boolean"}},
              "required": ["confirm"], "additionalProperties": False}
    repair = raw["action"] == "repair"
    name = "confirm_review_repair" if repair else "confirm_passage_submission"
    tool = {"type": "function", "function": {"name": name,
            "description": note, "strict": True, "parameters": schema}}
    confirmation_key = [name, key, candidate_digest([assistant, feedback])]
    record = {"key": confirmation_key, "feedback": feedback}
    receipt = {**response.get("response_details", {}),
               ("repair_confirmation" if repair else "passage_confirmation"): record}
    try:
        choice, extra, _ = _tool_turn(runtime, confirmation_key, role,
                                      [*prepared, assistant, feedback], tool, True, capture=capture)
    except (ModelJSONError, ModelRequestError, ModelStreamError, ModelQueueTimeout, BudgetExceeded) as error:
        record["response_details"] = getattr(error, "response_details", {})
        error.response_details = receipt
        raise
    record.update(choice=choice, response_details=extra)
    if not isinstance(choice, dict) or set(choice) != {"confirm"} or choice["confirm"] is not True:
        invalid = ModelJSONError(1)
        invalid.response_details = receipt
        raise invalid
    return deepcopy(raw), receipt, assistant


def _consistent_note(text, name, raw):
    """Accept redundant commentary only when the tool remains the sole decision."""
    if not isinstance(raw, dict) or name not in {"submit_guided_review", "submit_answer_delivery"}:
        return False
    if re.fullmatch(r"(?:已提交|(?:核对|审查|校验)完成|done|submitted)[。.!！]?", text, re.I):
        return True
    checks = raw.get("checks")
    approved = (raw.get("action") in ("release", "check") if name == "submit_guided_review" else
                isinstance(checks, list) and checks and all(
                    isinstance(item, dict) and item.get("ok") is True for item in checks))
    if not approved:
        return False
    # Disputed, ambiguous and structured side channels stay in the failed receipt.
    if re.fullmatch(r"(?:通过|无误|approved|passed)[。.!！]?", text, re.I):
        return True
    return bool(re.fullmatch(r"(?:核对|审查|校验)完成[：:][^不未无否拒错撤驳但{}。！？\n，,]+一致"
                             r"[，,]无需(?:纠错|修改|返修)[。.!！]?", text))
