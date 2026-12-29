"""One durable observation, including any clarification of a disputed source."""
from copy import deepcopy
import re

from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelOutputLimitError, ModelQueueTimeout,
    ModelRequestError, ModelStreamError,
)
from lib.domain.learner_context import learner_contract, learner_messages
from lib.contexts.workflows.contracts import review_answer_passages, routed_reading_excerpt
from lib.domain.workflow_quality import verdict
from lib.infrastructure.workflow_store import digest
from lib.infrastructure.workflow_stream_journal import review_stream_unit
from ..domain.control_text_suggestions import build_control_text_review_context
from ..domain.answer_delivery import delivery_recheck_refs, review_document
from ..domain.document_basis import document_questions
from ..domain.guided_review import single_document_review
from ..domain.reading_commands import editor_access, reading_protocol
from .control_text_suggestions import request_with_control_suggestions
from .review_evolution_request import uses_review_tools


def _safe_error(error, fallback):
    code = getattr(error, "code", None) or str(error)
    return code if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,127}", code) else fallback


def review_once(runtime, target, row, evidence, instruction, *, prior_attempts=(), previous_messages=None,
                teacher_receipt=None, review_unit_id=None):
    """Read an unchanged candidate once and checkpoint even an unavailable review.

    Original provider output remains in the ordinary request checkpoint. The
    observation is separately durable so resuming cannot buy another review
    after a malformed or unavailable reply. Cancellation and storage/program
    failures are not semantic advice and propagate instead of being swallowed.
    """
    candidate = runtime._review_payload(target, row)
    delivery = instruction == "answer_delivery_v1"
    guided = (instruction in ("guided_review_v1", "answer_delivery_v1")
              and target in {"sft", "multiturn"} and runtime.recipe.get("guided_review"))
    pair = target == "dpo" and runtime.recipe.get("preference_review_version") == 1
    lead = getattr(runtime, "production_lead", None)
    goal = (runtime.recipe.get("production_lead") or {}).get("goal") if guided else None
    protocol = reading_protocol(runtime.recipe["review_repair"], target, row) if guided and not delivery else None
    if runtime.recipe.get("reading_excerpt_policy_version") == 1 and (target in {"sft", "multiturn", "cot"} or pair):
        excerpt = routed_reading_excerpt(runtime.recipe, row.get("qa_contract"), learner_messages(target, candidate))
        if excerpt is not None:
            # Full evidence stays authenticated in the repair branch. A
            # reviewer cannot use private context to rescue the draft.
            evidence = {"teacher_evidence": excerpt, "source_kind": "learner_visible_excerpt"}
    payload = {"assessment": "single_pass_advisory", "target": target,
        "candidate": candidate, "source_evidence": deepcopy(evidence),
        "task_design_metadata": learner_contract(row.get("qa_contract")),
        "instruction": instruction or ""}
    revision_pair = pair and row.get("preference_negative_source") and runtime.recipe.get("revision_preference")
    if lead and not delivery and not revision_pair:
        initial = goal and goal.get("teacher_python", {}).get("version") == 1 and not prior_attempts
        payload["production_context"] = lead.review_context(
            target, candidate, **({"initial_draft": row} if initial else {}),
            **({"fragment_version": 2} if protocol == 2 else {}))
        recovery = getattr(runtime, "round_recovery", None)
        if recovery and not prior_attempts and recovery.review_target == target:
            payload["production_context"] = deepcopy(recovery.review_context)
        if teacher_receipt:
            payload["production_context"]["teacher_python"] = teacher_receipt
    if pair:
        from ..domain.preference_comparison import comparison_labels
        labels = comparison_labels(row["id"])
        payload.update(assessment="single_pass_preference", target="preference",
            contrast_required=not row.get("preference_negative_source"),
            candidate={labels.get(key, key): value for key, value in candidate.items()})
    evolving = (target == "sft" and runtime.recipe.get("native_sft_review_evolution_version") == 1)
    role = "jev" if runtime.recipe.get("package_review", {}).get("enabled") else "generation"
    control_context = None if pair or guided else build_control_text_review_context(target, row, candidate)
    examples = (runtime.recipe.get("native_review_examples") if evolving else
                runtime.recipe.get("dialogue_review_examples") if target == "multiturn" else None)
    dialogue_tool = pair_tool = False
    draft_changes = None
    investigation = None
    if ((not guided and target == "multiturn" and examples and examples.get("tool_prompt") and not control_context)
            or (pair and runtime.recipe.get("preference_review_transport_version") == 1)):
        tools_enabled = uses_review_tools(runtime.client(role, stage="review"), None if pair else runtime)
        dialogue_tool, pair_tool = tools_enabled and not pair, tools_enabled and pair
        if dialogue_tool:
            payload["submission_contract"] = "dialogue_verdict_flat_v1"
        if pair_tool:
            payload["submission_contract"] = "preference_comparison_flat_v1"
    if evolving:
        payload["assessment"] = "single_pass_review_evolution"
        payload["submission_contract"] = "review_evolution_flat_v1"
    if delivery:
        from lib.contexts.datasets.contracts import formal_answer_record
        candidate = formal_answer_record(candidate)
        # A change limited to private reasoning reuses the same visible review.
        # Do not expose task planning, earlier verdicts or author instructions.
        examples = {"system": guided["delivery"], "version": guided["delivery_version"],
                    "open_qa": runtime.recipe.get("open_qa")}
        if guided.get("delivery_practice"):
            examples["practice"] = guided["delivery_practice"]
        if goal:
            from lib.prompts.workflow_goal_review import GOAL_DELIVERY_V1
            examples["system"] += "\n" + goal.get("delivery", GOAL_DELIVERY_V1)
        payload = {"assessment": "answer_delivery", "target": target, "candidate": candidate,
                   "source_evidence": (evidence or {}).get("teacher_evidence") or ""}
    elif guided:
        if protocol == 2:
            limit = runtime.recipe["review_repair"]["guided_rounds"]
            payload.update(fragment_version=2, edit_access=editor_access(limit, len(prior_attempts)))
        examples = guided
        payload.update(assessment="guided_review", submission_contract="guided_v1", instruction="")
        if goal:
            from lib.prompts.workflow_goal_review import GOAL_SUBMIT_V1
            from ..domain.goal_review import goal_example
            tracking = goal.get("issue_tracking") == 1
            examples = {**guided, "system": goal["review"], "closing": goal.get("submit", GOAL_SUBMIT_V1),
                        "pairs": [[case, goal_example(example, track_issues=tracking)]
                                  for case, example in guided["pairs"]]}
            reading = goal.get("reading_composition") or {}
            if (reading.get("version") == 2 and target == "sft"
                    and (evidence or {}).get("source_kind") == "learner_visible_excerpt"):
                payload["reading_review_version"] = 2
                if reading.get("linked_repair") == 1 and tracking:
                    payload["linked_reading_repair"] = 1
                    if reading.get("check_targets") == 1:
                        payload["reading_check_targets"] = 1
                        if reading.get("reading_check_carry") == 1 and not guided.get("custom"):
                            payload["reading_check_carry"] = 1
                    if reading.get("peer_review") == 1:
                        payload["reading_peer_review"] = 1
                    if reading.get("editor_version") == 2 and not guided.get("custom"):
                        payload["reading_editor_version"] = 2
                    examples["system"] = reading["review"]
                else:
                    examples["system"] += reading["review"]
                editor = reading
                if (payload.get("reading_editor_version") == 2 and reading.get("reference_editor")
                        and uses_review_tools(runtime.client(role, stage="review"), runtime)):
                    editor = reading["reference_editor"]
                    if editor.get("reading_focus") == 1:
                        payload["reading_focus"] = 1
                    payload["reading_edit_refs"] = 1
                    examples["reading_edit_refs"] = 1
                    examples["system"] = editor["review"]
                    if editor.get("commands") == 1:
                        examples.pop("admission", None)
                    elif editor.get("direct_edit") == 1:
                        examples["direct_edit"] = 1
                        examples["admission"] = {"instruction": editor["grading"]}
                    policy = editor.get("investigation") or {}
                    if editor.get("independent_reading"):
                        policy = {**policy, "independent_reading": editor["independent_reading"]}
                    if policy.get("version") == 1 and goal.get("conversation", {}).get("tool_history"):
                        from lib.bootstrap.review_evolution import make_review_source, reading_source_text, run_review_python
                        from ..application.reading_investigation import ReadingInvestigation
                        excerpt = evidence["teacher_evidence"]
                        text = reading_source_text(runtime, row, excerpt)
                        source = make_review_source(text)
                        recall = None
                        if editor.get("logic_rag"):
                            from lib.bootstrap.review_evolution import reading_logic_recall
                            logic = {**editor["logic_rag"], "edition": goal["conversation"]["digest"]}
                            policy = {**policy, "logic_rag": logic}
                            recall = reading_logic_recall(runtime, logic)
                        investigation = ReadingInvestigation(policy, source, run_review_python, runtime.checkpoint,
                                                            runtime.check_cancel, recall=recall)
                        examples["system"] += "\n" + policy["instruction"]
                        examples["closing"] = policy["closing"]
                        payload["source_access"] = {"scope": "excerpt" if text == excerpt else "document",
                                                    "characters": len(text), "source_sha256": source.source_sha256}
                        if reading.get("excerpt_position") == 1 and text != excerpt:
                            if position := source.excerpt_position(excerpt):
                                payload["source_access"]["visible_excerpt"] = position
                    if (not prior_attempts and editor.get("draft_review")
                            and reading.get("draft_editor", {}).get("version") == 4):
                        from ..domain.reading_restore import reading_draft_changes
                        if draft_changes := reading_draft_changes(row, candidate["messages"][-1]):
                            payload["draft_changes"] = {
                                ref: {"before": change["before"], "after": change["after"]}
                                for ref, change in draft_changes.items()}
                            examples["system"] += "\n" + editor["draft_review"]
                if examples["pairs"] and not guided.get("custom"):
                    examples["pairs"] = editor["practice"]
                    if editor.get("editor_lesson"):
                        examples["preservation_pairs"] = editor["editor_lesson"]
            payload["submission_contract"] = "goal_review_v1"
            if prior_attempts:
                skill = goal.get("preservation")
                if skill and any(entry.get("hint", {}).get("preserve") for entry in prior_attempts):
                    examples["system"] += "\n" + skill["body"]
                    examples["preservation_pairs"] = [*examples.get("preservation_pairs", ()), *skill["pairs"]]
                # Only the same case's grounded work follows a revision. Never
                # forward a previous review to the independent delivery reader.
                payload["prior_revisions"] = [{
                    "draft": review_document(entry["payload"]["messages"], version=protocol or 1),
                    "decision": entry["observation"]["raw_response"],
                    "delivery": entry.get("delivery", {}).get("raw_response"),
                    **({"teacher_python": receipt}
                       if (receipt := entry["observation"].get("production_lead", {}).get("teacher_python")) else {}),
                    "guidance": entry["hint"],
                    **({"scope_return": {"instruction": entry["scope_return"], "revision": entry["revision"]}}
                       if entry.get("scope_return") else {}),
                    **({"applied_edit": entry["revision"]["passage_edit"]}
                       if entry.get("revision", {}).get("passage_edit") else {}),
                    **({"author_observation": note}
                       if (note := entry.get("revision", {}).get("author_observation")) else {}),
                } for entry in prior_attempts]
        if admission := examples.get("admission"):
            # Apply after the lead has selected its task-specific rubric, never to the blind answer reader.
            examples = {**examples, "system": examples["system"] + "\n" + admission["instruction"]}
        payload["candidate"] = {"turns": review_document(candidate["messages"], version=protocol or 1)}
        if payload.get("linked_reading_repair") and reading.get("answer_lines"):
            from ..domain.answer_delivery import answer_lines
            payload["answer_lines"] = [answer_lines(turn["answer"]) for turn in payload["candidate"]["turns"]]
        if goal and tracking:
            from ..domain.revision_issues import reading_peers, revisit_issues
            examples["issue_tracking"] = 1
            if prior_attempts:
                peers = payload.get("reading_peer_review") == 1
                payload["revisit"] = revisit_issues(payload["prior_revisions"], payload["candidate"]["turns"],
                                                    track_peers=peers)
                if peers and (pending := reading_peers(payload["revisit"])):
                    payload["reading_peers"] = pending
                if payload.get("reading_editor_version") == 2:
                    from ..domain.revision_issues import reading_revision_brief
                    if (payload.get("reading_peers") and reading.get("watch_subject")
                            and uses_review_tools(runtime.client(role, stage="review"), runtime)):
                        payload["watch_subject"] = reading["watch_subject"]
                    payload["revision_brief"] = reading_revision_brief(payload)
        if candidate.get("tools"):
            payload["candidate"]["tools"] = candidate["tools"]
        if evidence and evidence.get("teacher_evidence"):
            payload["source_evidence"] = {"teacher_evidence": evidence["teacher_evidence"]}
    blind_packet = None
    single = bool(guided and not delivery and single_document_review(runtime.recipe["review_repair"], row))
    recovery = getattr(runtime, "round_recovery", None)
    if guided and not goal and not row.get("images") and (check := guided.get("evidence_check")):
        if single and check.get("decision_last"):
            examples = {**examples, "system": check["consolidated"] + "\n" + guided["admission"]["instruction"]}
            # In a one-item window the SFT counters reveal the grade of the
            # very opening under review. Retain diagnostics, not earlier votes.
            if "production_context" in payload:
                payload["production_context"] = {k: v for k, v in payload["production_context"].items()
                                                 if k != "targets"}
            # Supply the evidence before the draft and finish on the reader's actual deliverable.
            payload["candidate"] = payload.pop("candidate")
        else:
            examples = {**examples, "system": examples["system"] + "\n" + check["instruction"]}
        if single:
            payload["document_review"] = "single"
            if recovery and recovery.recheck and recovery.review_target == target and not prior_attempts:
                examples = {**examples, "system": examples["system"] +
                            "\n重新对照原文核实关键称谓、关系和推导。只按可定位的原文提出勘误，推导和答案同时核对。"}
            if not check.get("decision_last"):
                examples["system"] += "\n" + check["consolidated"]
        if ((delivery or single) and check.get("continuity") and target == "multiturn"
                and sum(message["role"] == "user" for message in row["messages"]) > 1):
            examples["system"] += "\n" + check["continuity"]
        if passages := review_answer_passages(runtime.recipe, target, row, evidence):
            payload["author_passages"] = passages
            examples["system"] += "\n" + check["author_passages"]["instruction"]
        if single and (lookup := check.get("investigation")):
            from lib.bootstrap.review_evolution import document_review_lookup, make_review_source, run_review_python
            from ..application.reading_investigation import ReadingInvestigation
            client = runtime.client(role, stage="review")
            excerpt = (payload.get("source_evidence") or {}).get("teacher_evidence")
            if (excerpt and getattr(client, "api_format", None) == "chat"
                    and callable(getattr(client, "tool_turn", None))
                    and (getattr(client, "model_info", None) or {}).get("tools") is not False):
                source = make_review_source(excerpt)
                investigation = ReadingInvestigation(lookup, source, run_review_python, runtime.checkpoint,
                                                      runtime.check_cancel)
                search = document_review_lookup(runtime, row)
                payload["source_access"] = {"scope": "focus" if search else "excerpt",
                                            "characters": len(excerpt), "source_sha256": source.source_sha256}
                if search:
                    payload["source_access"].update(document=row["source_id"],
                        location=row["source_context"].get("source_location"),
                        search="用 search_source 的 rag 模式补查同一文档。read_source 只展开当前证据，全文命中自带原文和位置。")
                investigation.bind_draft(payload["candidate"]["turns"], scope=payload["source_access"],
                                         search_document=search)
                examples = {**examples, "closing": lookup["instruction"]}
        policy = check.get("document_basis") or {}
        if delivery and policy.get("version") == 1:
            blind_packet = document_questions(row, candidate["messages"], evidence, passages)
            if blind_packet:
                examples = {"system": policy["delivery"], "version": guided["delivery_version"],
                            "document_basis": policy}
                if prior_attempts and (refs := delivery_recheck_refs(prior_attempts, candidate["messages"])):
                    payload["recheck_answer_refs"] = refs
                    examples["system"] += "\nrecheck_answer_refs 中的原句也要分别核实。只看本稿依据，结论可以改变。"
        if previous_messages and not delivery:
            from ..domain.revision_issues import revision_focus
            if focus := revision_focus(review_document(previous_messages), payload["candidate"]["turns"]):
                payload["revision_focus"] = focus
                examples["system"] += "\n" + check["revision"]
    if protocol:
        if not investigation or editor.get("commands") != 1:
            return {"status": "invalid", "error": "reading_editor_tools_required"}
        examples["editor_commands"] = editor
        payload["submission_contract"] = "reading_editor_v1"
    visual = runtime.recipe.get("visual_review")
    if visual and row.get("images") and (guided or pair or evolving or target == "multiturn"):
        from .visual_evidence import independent_image_read
        readback = independent_image_read(runtime, role, row["images"])
        if not readback:
            return {"status": "invalid", "error": "visual_readback_invalid"}
        payload["independent_image_read"] = readback
        if (payload.get("submission_contract") == "guided_v1" and guided.get("version") == 2
                and visual.get("joint_delivery") and runtime.recipe["review_repair"].get("paired_answers")):
            from ..domain.guided_review import joint_examples
            payload["joint_delivery_version"] = visual.get("joint_delivery_version", 1)
            # Only the joint examples teach both sections of this submission.
            examples = {**examples, "system": examples["system"] + "\n" + visual["joint_delivery"],
                        "pairs": joint_examples(runtime.recipe, payload)}
        if delivery and visual.get("delivery"):
            examples["system"] += "\n" + visual["delivery"]
            examples["visual"] = True
            # The text-only examples use a different submission contract.
            examples.pop("practice", None)
        if guided and prior_attempts:
            if refs := delivery_recheck_refs(prior_attempts, row["messages"]):
                payload["recheck_answer_refs"] = refs
            payload["recheck_from_turn"] = min(attempt["hint"]["turn"] for attempt in prior_attempts)
        # The OCR-derived pack remains authenticated on disk. Its estimates
        # must not become an answer key independent of what the learner sees.
        if (row.get("qa_contract") or {}).get("visual_images"):
            payload["source_evidence"] = {"source_kind": "original_images"}
            payload["learner_context_only"] = True
    verify_repair = False
    if revision_pair:
        from ..domain.preference_comparison import checks_revision
        from ..domain.revision_pairs import comparison_focus, common_claims
        verify_repair = checks_revision(row, runtime.recipe)
        if verify_repair:
            payload["repair_check_version"] = 1
            if focus := comparison_focus(row, labels):
                payload["comparison_focus"] = focus
            if shared := common_claims(row):
                payload["shared_passages"] = shared
                payload["shared_check"] = (
                    "两方都留下的句子也可能有错。请在 regression_check 中单独核实这些共同断言，"
                    "区分证据缺失和事实不可能，对照同一回答其他段落有无自相矛盾。仍有问题选 unresolved。")
        else:
            payload["comparison_task"] = revision_pair.get("legacy_instruction", revision_pair["instruction"])
    # The observation wraps the tool checkpoint. Both identities must reflect
    # teaching changes, without putting practice cases into the candidate.
    identity = {"payload": payload}
    if runtime.recipe.get("review_agent_runtime") == "codex_cli" and (guided or evolving or dialogue_tool):
        identity["review_agent_runtime"] = "codex_cli"
    if blind_packet:
        identity["blind_packet"] = digest(blind_packet)
    if "independent_image_read" in payload:
        identity["visual_review"] = visual
    if investigation and not single:
        identity["investigation"] = {k: v for k, v in policy.items() if k != "library"}
    if draft_changes:
        identity["draft_changes_sha256"] = digest(draft_changes)
    if examples:
        identity["review_examples"] = examples
    if goal and not delivery and goal.get("verify_decision"):
        identity["verify_decision"] = goal["verify_decision"]
        if prior_attempts:
            identity["revision_trace"] = digest([a["observation"].get("response_details", {}).get("leader_turns")
                                                 for a in prior_attempts])
            if investigation and investigation.reading:
                identity["reading_trace"] = digest([a["observation"].get("response_details", {}).get("reading_basis_history")
                                                    for a in prior_attempts])
            examples = {**examples, "leader_attempts": prior_attempts}
    if pair:
        identity.update(preference_review_version=1, candidate_id=row["id"],
                        template=runtime.recipe["node_prompt_templates"]["preference"]["workflow.preference_design_check"])
        if verify_repair:
            identity["repair_instruction"] = revision_pair["instruction"]
        if revision_pair and not pair_tool:
            from ..domain.preference_comparison import revision_comparison_schema
            identity["revision_comparison_schema"] = revision_comparison_schema(repair=verify_repair)
        if pair_tool and runtime.recipe.get("preference_review_examples"):
            identity["review_examples"] = runtime.recipe["preference_review_examples"]
    elif target != "sft" and runtime.recipe.get("non_sft_advisory_prompt"):
        identity["advisory_prompt"] = runtime.recipe["non_sft_advisory_prompt"]
    dialogue = (runtime.recipe.get("production_lead") or {}).get("review_question") if (
        lead and not delivery and not pair and target in {"sft", "multiturn"} and not control_context) else None
    if dialogue:
        identity["review_question"] = dialogue
    unit_id = review_unit_id or row.get("id")
    supervised = (unit_id and lead and not delivery and target in {"sft", "multiturn"}
                  and (runtime.recipe["production_lead"].get("discussion") or {}).get("version") == 1)
    # The stable observation slot can be resumed without reading the live inbox.
    # The actual call below additionally binds the exact discussion on the wire.
    if supervised:
        identity["review_unit_id"] = unit_id
    slot = digest(identity if len(identity) > 1 else payload)
    observation_key = ["single_pass_advisory_observation", target, slot]
    if single and investigation and recovery and not prior_attempts and recovery.review_target == target:
        investigation.recorded_submission = recovery.submission(observation_key)
        observation_key = recovery.observation_key(observation_key)

    def failure_details(error, retain):
        saved = getattr(error, "response_details", None) or {}
        details = deepcopy(saved) if retain or "review_format_recovery" in saved else {}
        if blind_packet and isinstance(error, ModelJSONError):
            # A well-formed vote with a missing passage or an inconsistent link
            # must remain distinguishable from a transport or JSON decode error.
            if isinstance(error.__cause__, ValueError):
                details["document_review_issue"] = _safe_error(error.__cause__, "invalid_document_review")
                if hasattr(error, "submission"):
                    details["original_submission"] = deepcopy(error.submission)
        if investigation and investigation.history:
            details["document_tool_history" if single else "reading_basis_history"] = deepcopy(investigation.history)
            if investigation.logic_receipt:
                details["logic_memory"] = investigation.logic_receipt
        return {"response_details": details} if details else {}

    def observe():
        runtime.check_cancel()
        details = {}
        request_hash = slot
        key = ["single_pass_advisory_review", target, request_hash]
        basis = None
        try:
            if investigation and not single and not prior_attempts:
                from .review_evolution_request import establish_reading_basis
                establish_reading_basis(runtime, role, payload, examples, investigation)
            if supervised and (discussion := lead.review_discussion(slot, unit_id)):
                payload["supervision"] = discussion
                request_hash = digest(identity)
                key = ["single_pass_advisory_review", target, request_hash]
            if delivery:
                from .review_evolution_request import request_answer_delivery
                delivery_payload = payload
                if blind_packet:
                    from .document_basis import independent_document_read
                    basis = independent_document_read(runtime, role, blind_packet, examples["document_basis"])
                    # All sources precede the answer. Neither a draft nor a verdict is a source.
                    delivery_payload = {"assessment": "answer_delivery", "target": target,
                                        **{k: v for k, v in blind_packet.items() if k != "assessment"},
                                        "independent_basis": basis["readings"], "candidate": candidate}
                    if "recheck_answer_refs" in payload:
                        delivery_payload["recheck_answer_refs"] = payload["recheck_answer_refs"]
                    request_hash = digest([slot, basis])
                    key = ["single_pass_advisory_review", target, request_hash]
                parsed, raw, details = request_answer_delivery(runtime, key, role, delivery_payload, examples)
            elif guided:
                from .review_evolution_request import request_guided_review
                parsed, raw, details = request_guided_review(runtime, key, role, payload, examples,
                                                            investigation=investigation)
            elif pair_tool:
                from .review_evolution_request import request_preference_review
                raw, details = request_preference_review(runtime, key, role, payload)
            elif pair:
                raw = runtime.ask(key, role, "workflow.preference_design_check", payload,
                    model_stage="review", prompt_stage="preference", allow_reasoning_fallback=False,
                    # A local structured stream can end without a JSON value.
                    # Only transport decoding may retry, never a submitted grade.
                    structured_response_attempts=2 if revision_pair else 1,
                    **({"instruction": identity["repair_instruction"]} if verify_repair else {}),
                    **({"response_schema": identity["revision_comparison_schema"]} if revision_pair else {}))
            elif evolving or dialogue_tool:
                from .review_evolution_request import request_review_evolution
                parsed, raw, details = request_review_evolution(runtime, key, role, payload, examples=examples)
            elif dialogue:
                from .review_evolution_request import request_json_review
                parsed, raw, details = request_json_review(runtime, key, role, payload,
                    lambda value: {"verdict": verdict(value)})
            else:
                raw = request_with_control_suggestions(runtime, key, role, "workflow.review_score", payload,
                    control_context=control_context, model_stage="review", prompt_stage="review",
                    structured_response_attempts=1)
        except (ModelJSONError, ModelOutputLimitError, ModelStreamError) as error:
            return {"status": "invalid", "error": _safe_error(error, "advisory_response_invalid"),
                    "request_sha256": request_hash, "request_key": deepcopy(key),
                    **failure_details(error, guided or evolving or dialogue_tool or pair_tool or dialogue)}
        except (ModelRequestError, ModelQueueTimeout, BudgetExceeded, ValueError) as error:
            if isinstance(error, ValueError):
                # A completed lookup can fill this draft's review window. An oversized
                # initial request or a different validation failure must still stop the run.
                if not (str(error) == "model_context_window_exceeded" and single and runtime.recipe.get("production")
                        and investigation and investigation.history and investigation.history[-1].get("role") == "tool"):
                    raise
                runtime.check_cancel()
            return {"status": "unavailable", "error": _safe_error(error, "advisory_request_unavailable"),
                    "request_sha256": request_hash, "request_key": deepcopy(key),
                    **failure_details(error, dialogue or investigation)}
        runtime.check_cancel()
        if single and investigation:
            details = {**details, "document_tool_history": investigation.history,
                       "source_access": payload["source_access"]}
        if payload.get("reading_review_version") == 2:
            details = {**details, "reading_review_version": 2}
            if investigation and investigation.history:
                details["reading_basis_history"] = investigation.history
                if investigation.logic_receipt:
                    details["logic_memory"] = investigation.logic_receipt
            if payload.get("reading_editor_version") == 2:
                details["reading_editor_version"] = 2
            if payload.get("fragment_version") == 2:
                details["fragment_version"] = 2
            if payload.get("linked_reading_repair") == 1:
                details["linked_reading_repair"] = 1
            if draft_changes:
                details["draft_changes_sha256"] = identity["draft_changes_sha256"]
        checkpoint = {"stage": runtime.stage, "key": deepcopy(key),
            "checkpoint_sha256": digest(["call", key]), "request_sha256": request_hash,
            "response_sha256": digest(raw)}
        conversation = details.get("review_dialogue")
        if (conversation or investigation or details.get("transport") == "codex_app_server"
                or details.get("visual_review_quotes") or details.get("review_format_recovery")
                or details.get("document_margins")
                or details.get("reason_source") == "checks.test" or details.get("empty_correction")
                or ((delivery or payload.get("watch_subject") or payload.get("reading_edit_refs"))
                    and details.get("original_submission"))):
            checkpoint.update(kind="review_observation", key=deepcopy(observation_key),
                              checkpoint_sha256=digest(observation_key))
            if conversation and conversation["outcome"] == "unresolved":
                return {"status": "disputed", "checkpoint": checkpoint, "raw_response": raw,
                        "response_details": details}
        if guided:
            checkpoint["candidate_sha256"] = digest(candidate)
            if single:
                checkpoint["document_review"] = "single"
            if basis:
                checkpoint.update(document_basis_version=1, document_basis_sha256=digest(basis))
            if payload.get("joint_delivery_version") in (1, 2):
                checkpoint["joint_delivery_version"] = payload["joint_delivery_version"]
            return {"status": "observed", "checkpoint": checkpoint, "raw_response": raw,
                    **({"independent_basis": basis} if basis else {}), **parsed, "response_details": details}
        if pair:
            # The application validates the full comparison against the original
            # responses. Keep even unusable JSON without a second model request.
            if pair_tool:
                # Prepared tool turns use their own full-message cache key. Cite
                # the durable observation that actually contains this submission.
                checkpoint.update(kind="review_observation", key=deepcopy(observation_key),
                                  checkpoint_sha256=digest(observation_key))
            return {"status": "received", "checkpoint": checkpoint, "raw_response": deepcopy(raw),
                    **({"submission_contract": payload["submission_contract"], "response_details": details}
                       if pair_tool else {})}
        try:
            check = parsed["verdict"] if evolving or dialogue_tool or dialogue else verdict(raw)
        except ValueError as error:
            return {"status": "invalid", "error": _safe_error(error, "advisory_grade_invalid"),
                    "checkpoint": checkpoint, "raw_response": deepcopy(raw)}
        return {"status": "observed", "verdict": deepcopy(check),
                "checkpoint": checkpoint, "raw_response": deepcopy(raw),
                **({"task_notes": deepcopy(parsed["task_notes"]),
                    "memory_proposal": deepcopy(parsed["memory_proposal"])} if evolving else {}),
                **({"response_details": details} if evolving or dialogue_tool or conversation else {})}

    def observe_with_discussion():
        with review_stream_unit(unit_id):
            observation = observe()
        if discussion := payload.get("supervision"):
            observation["discussion"] = {
                "version": discussion["version"], "request_id": slot, "unit_id": unit_id,
                "reply_to": [m["id"] for m in discussion["messages"] if m["pending"]]}
        return observation

    result = runtime.checkpoint(observation_key, observe_with_discussion if supervised or blind_packet else observe)
    if verify_repair and result.get("status") == "received":
        from .revision_quotes import locate_missing_quotes
        result = locate_missing_quotes(runtime, observation_key, role, row, payload, result)
    if "independent_image_read" in payload:
        result = {**result, "independent_image_read": payload["independent_image_read"]}
    if supervised:
        lead.answer_discussion(result)
    if "production_context" in payload:
        result = {**result, "production_lead": payload["production_context"]}
    return result
