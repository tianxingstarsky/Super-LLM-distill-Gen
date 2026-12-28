"""One provider thinking response owns both the rationale and the answer."""
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache, partial

from .generation_ports import NativeAnswerPort
from ..domain.answer_context import answer_query, with_answer_passages
from ..domain.dialogue import without_source_reasoning, dialogue_digest as digest
from ..domain.generation import qa_metadata
from ..domain.native_answer_examples import draft_examples
from ..domain.authored_task_contract import compile_task_contract, project_task_context
from ..domain.cot_review_policy import cot_review_plan, SAMPLED_REVIEW_INSTRUCTION
from ..domain.integrated_reflection import integrated_reflection, reflection_instruction
from ..domain.review_guidance import review_guidance_message, authenticated_review_guidance_positions
from ..domain.dialogue_style_context import (
    authenticated_context_positions, context_message_provenance, context_system_message,
)
from ..domain.native_cot import (
    NATIVE_EXECUTION_STATE, native_execution_state, NATIVE_CONTEXT_CONTRACT, native_context_contract,
)
from ..domain.native_text_checks import check_native_text, learner_view
from lib.domain.workflow_quality import accepted, text_issue


class GenerateNativeCot:
    def __init__(self, port: NativeAnswerPort, recipe: dict, *, stage: str = "cot"):
        self.port, self.recipe, self.stage = port, recipe, stage

    def _answer_context(self, sample, request, contract, *, audit=None):
        """Augment only this author request. Keep the signed source and the dialogue intact."""
        query = answer_query(self.recipe, self.stage, sample, request, contract)
        if query is None:
            return request, []
        version = self.recipe["answer_retrieval_version"]
        source = request["source"]
        focus = source["text"]
        lookup = {**sample, "text": focus}
        if query.history_turns:
            lookup["current_user_chars"] = query.current_user_chars
        hits = [hit for hit in self.port.answer_evidence(lookup, query.text)
                if hit["text"] not in focus]
        text = with_answer_passages(focus, hits, version)
        if version == 2 and audit is not None:
            audit.update(query.receipt(focus, text, len(hits)))
        if not hits:
            return request, []
        return {**request, "source": {**source, "text": text}}, hits

    def execute(self, sample, style, *, instruction="", draft=False, guided_instruction=None, authored_edit=None,
                initial_author=False):
        messages = sample.get("messages", [])
        context_positions = authenticated_context_positions(messages, self.recipe)
        repair_session = (sample.get("native_tool_feedback") or {}).get("session") or {}
        public_note_context = (self.recipe.get("native_feedback_guidance_version") in {7, 8}
            and self.recipe.get("native_revision_context_version") == 2
            and sample.get("native_previous_candidate") is not None
            and messages and messages[-1].get("role") == "system"
            and repair_session.get("messages", [])[-1:] == messages[-1:]
            and any(message.get("role") == "user" for message in messages))
        context_note_context = (messages and len(messages) - 1 in context_positions
            and any(message.get("role") == "user" for message in messages))
        if not messages or (messages[-1].get("role") not in {"user", "assistant", "tool"}
                            and not public_note_context
                            and not context_note_context):
            return [self.port.reject(sample, "cot_missing_dialogue")]
        previous = messages[-1] if messages[-1].get("role") == "assistant" else None
        prompt = without_source_reasoning(messages[:-1] if previous else messages)
        provided_previous = sample.get("native_previous_candidate")
        if provided_previous is not None:
            if previous is not None:
                return [self.port.reject(sample, "native_previous_candidate_conflict")]
            previous = deepcopy(provided_previous)
        from ..domain.public_experience import public_experience_text, with_public_experience
        experience = public_experience_text(self.recipe)
        already_public = (self.stage != "cot" and experience and any(
            message.get("role") == "system" and message.get("content") ==
            "<working_principles>\n" + experience + "\n</working_principles>" for message in prompt))
        if not already_public:
            prompt = with_public_experience(prompt, experience)
        if self.recipe.get("dialogue_style_context_version") is not None:
            step = sample.get("dialogue_step")
            if isinstance(step, dict):
                selected = (step.get("dialogue_state") or {}).get("dialogue_contexts", [])
            elif isinstance(sample.get("dialogue_state"), dict):
                selected = sample["dialogue_state"].get("dialogue_contexts", [])
            elif "dialogue_contexts" in sample:
                selected = sample["dialogue_contexts"]
            else:
                selected = (sample.get("qa_contract") or {}).get("dialogue_contexts", [])
            note, _ = context_system_message(self.recipe, selected)
            # Tool and review-guided repairs continue the authenticated original
            # request. They must not claim a new note absent from that session.
            repairing = (self.recipe.get("native_revision_context_version") == 2
                         and (previous is not None or "native_tool_feedback" in sample))
            pending_user = max((i for i, m in enumerate(prompt) if m.get("role") == "user"), default=-1)
            existing = [i for i in authenticated_context_positions(prompt, self.recipe) if i > pending_user]
            if note is not None and not repairing and not existing:
                prompt = [*prompt, deepcopy(note)]
        task = {"prompt": prompt, "source": deepcopy(sample.get("source_context"))}
        if sample.get("answer_context_scope"):
            task["answer_context_scope"] = deepcopy(sample["answer_context_scope"])
        contract = compile_task_contract(task)
        from ..domain.qa_learning_goal_routing import routed_reading_excerpt
        qa_contract = sample.get("qa_contract") or {}
        try:
            excerpt = routed_reading_excerpt(self.recipe, qa_contract, prompt)
        except ValueError as error:
            if str(error) != "native_reading_context_missing_or_changed":
                raise
            return [self.port.reject(sample, str(error))]
        routed_reading = excerpt is not None
        if routed_reading:
            # Authenticate the original teacher context before narrowing this
            # disposable request. The full source remains in the candidate audit.
            if isinstance(task.get("source"), dict):
                task["source"] = {"text": self.port.source_evidence(task["source"])}
            contract = {**contract, "source_scope": "learner_excerpt_only", "visible_excerpts": [excerpt]}
        task = project_task_context(task, contract)
        # Authenticate cached source packs through the existing adapter. A
        # passage-only request never reads or carries the private full paper.
        if isinstance(task.get("source"), dict) and not routed_reading:
            task["source"] = {"text": self.port.source_evidence(task["source"])}
        context_contract = native_context_contract(self.recipe, sample, task, contract)
        if context_contract is not None:
            task[NATIVE_CONTEXT_CONTRACT] = context_contract
        revision_context_version = self.recipe.get("native_revision_context_version")
        if revision_context_version is not None and (
                type(revision_context_version) is not int or revision_context_version not in {1, 2}):
            raise ValueError("invalid_native_revision_context_version")
        revision_projection = None
        if previous:
            # The rejected private trace remains in the audit record, but is
            # not repeated as system-level input to a fresh native response.
            # Historical recipes retain the original complete request.
            request_previous = ({key: deepcopy(previous[key]) for key in ("role", "content") if key in previous}
                                if revision_context_version == 1 else deepcopy(previous))
            task["previous_candidate"] = request_previous
            if revision_context_version == 1:
                revision_projection = {"version": 1, "source_sha256": digest(previous),
                    "request_sha256": digest(request_previous), "included_fields": list(request_previous),
                    "excluded_fields": sorted(set(previous) - set(request_previous)),
                    "original_preserved": True, "scope": "previous_candidate_only"}
        if sample.get("native_revision_feedback"):
            task["revision_feedback"] = deepcopy(sample["native_revision_feedback"])
        execution_state = native_execution_state(self.recipe, task, contract)
        if execution_state is not None:
            task[NATIVE_EXECUTION_STATE] = execution_state
        instruction_scope_version = self.recipe.get("native_instruction_scope_version")
        if instruction_scope_version is not None and (
                type(instruction_scope_version) is not int or instruction_scope_version not in (1, 2)):
            raise ValueError("invalid_native_instruction_scope_version")
        config = self.recipe["node_generation"][self.stage]
        guidance = style.get("instruction", "")
        if instruction:
            guidance += "\n" + instruction
        if integrated_reflection(config.get("self_check")):
            guidance += "\n" + reflection_instruction(config["self_check"])
        feedback_receipt = None
        review_guidance = None
        examples = None
        goal = (self.recipe.get("production_lead") or {}).get("goal") or {}
        composition = None
        related = []
        answer_lookup = {}
        if authored_edit is not None:
            # Re-run the ordinary scope, leakage and delivery checks over the
            # assembled proposal. A patch receipt is never a release decision.
            response, details = authored_edit, authored_edit["details"]
        elif revision_context_version == 2 and (previous is not None or "native_tool_feedback" in sample):
            repair = sample.get("native_tool_feedback") or {}
            session = repair.get("session")
            if not previous or not isinstance(session, dict) or session.get("stage") != self.stage:
                raise ValueError("native_feedback_original_session_missing_or_mismatched")
            response, feedback_receipt = self.port.continue_native_feedback(
                [sample["id"], "native_feedback_v1"], session, previous, findings=repair.get("findings"))
            response = response or {"reasoning": "", "answer": ""}
            details = deepcopy(feedback_receipt.get("response_details") or {})
            details.setdefault("api_format", "chat")
            if (feedback_receipt.get("feedback_request_origin") == "system_review_guidance"
                    and feedback_receipt.get("status") == "completed"):
                # This is actual learner-visible input, not audit-only feedback.
                # Authenticate before adding it to checks and training exports.
                review_guidance = review_guidance_message(feedback_receipt)
                prompt = [*prompt, deepcopy(review_guidance)]
                task["prompt"] = prompt
        else:
            # Only the disposable author request gets demonstrations. The task
            # used by delivery checks, sampled review and training stays literal.
            if draft and not previous and context_contract is not None:
                examples = draft_examples(self.recipe, self.stage, context_contract)
            request = {**task, "native_answer_examples": examples} if examples else task
            if guided_instruction:
                request = {**request, "guided_instruction": guided_instruction}
            if (self.stage == "sft" and initial_author and routed_reading and not previous
                    and goal.get("reading_composition")):
                from .compose_reading import compose_reading
                response, details, composition = compose_reading(
                    self.port, sample["id"], request, guidance, excerpt, goal["reading_composition"],
                    question=qa_contract.get("question"))
            else:
                request, related = self._answer_context(sample, request, contract, audit=answer_lookup)
                response = self.port.request([sample["id"], self.stage + "_native_joint_v1", digest(request)],
                    "generation", "workflow.cot_native_joint", request, instruction=guidance,
                    capture_response_details=True, allow_reasoning_fallback=False, native_request_attempts=1)
                details = getattr(response, "response_details", {})
        # The reading author submits explicit training text via tools. Ordinary
        # native requests still require the provider's separate reasoning channel.
        reasoning, answer = response.get("reasoning", ""), response.get("answer", "")
        context_positions = authenticated_context_positions(prompt, self.recipe)
        context_provenance = context_message_provenance(prompt, self.recipe)
        public_note_positions = (authenticated_review_guidance_positions({
            "question": prompt, "reasoning": [reasoning], "answer": answer,
            "native_generation": {"review_guidance": feedback_receipt,
                                  **({"dialogue_style_contexts": context_provenance} if context_provenance else {}),
                                  "content_sha256": digest([reasoning, answer])}})
            if review_guidance is not None else ())
        public_note_positions = tuple(sorted(set(public_note_positions) | set(context_positions)))
        issues = []
        if composition and composition["status"] != "composed":
            issues.append("reading_composition_incomplete")
        if feedback_receipt is not None and feedback_receipt.get("status") != "completed":
            issues.append(feedback_receipt.get("issue") or "native_feedback_incomplete")
        repair_enabled = (self.recipe.get("native_surface_repair_version") == 1 and draft
                          and self.stage in {"sft", "multiturn"} and not previous and authored_edit is None)
        damaged = None
        if problem := text_issue(reasoning):
            if (repair_enabled and not issues and not goal.get("source_editor") and not feedback_receipt
                    and self.recipe.get("knowledge_edit_version") == 1
                    and self.recipe.get("knowledge_attribution_version") == 2
                    and context_contract and context_contract.get("knowledge_application_voice")
                    and problem == "invalid_encoding"
                    and not text_issue(reasoning.replace("\ufffd", " ")) and not text_issue(answer)):
                from ..domain.knowledge_edit_scope import damaged_character_finding
                damaged = damaged_character_finding(reasoning, answer)
            if not damaged:
                issues.append("native_reasoning_missing_or_invalid")
        if text_issue(answer):
            issues.append("native_answer_missing_or_invalid")
        inspect = partial(check_native_text, prompt=prompt, task_contract=contract,
            source=sample.get("source_context"), recipe=self.recipe, qa_contract=sample.get("qa_contract"),
            public_positions=public_note_positions,
            environment_version=execution_state["version"] if execution_state is not None else None)
        teacher_edit = authored_edit is not None and "changes" in authored_edit["passage_edit"]
        knowledge_check = None
        if (not issues and (authored_edit is None or teacher_edit) and self.recipe.get("knowledge_edit_version") == 1
                and self.stage in {"sft", "multiturn"} and context_contract
                and context_contract.get("knowledge_application_voice")
                and not previous and feedback_receipt is None):
            from .edit_knowledge_reasoning import EditKnowledgeReasoning, inspect_attribution
            knowledge_options = dict(learning_goal=context_contract["learning_goal"], stage=self.stage,
                                     version=self.recipe.get("knowledge_attribution_version", 1),
                                     public_system_positions=public_note_positions)
            knowledge_check = lru_cache(maxsize=1)(partial(inspect_attribution, question=prompt,
                                                          contract=qa_contract, **knowledge_options))

        source_edit = None
        if (goal.get("source_editor") and self.stage == "sft" and draft and not issues
                and (initial_author or goal["source_editor"]["version"] == 1)
                and not previous and feedback_receipt is None and authored_edit is None
                and qa_contract.get("learning_goal") in {"document_reading", "knowledge_application"}):
            from .edit_source_draft import edit_native_pair
            observe = None
            evidence = (task.get("source") or {}).get("text", "")
            # A user's passage-only request can narrow a knowledge assignment.
            # Keep the planning record intact, but do not reopen its private pack.
            excerpt_only = contract["source_scope"] == "learner_excerpt_only"
            edit_goal = "document_reading" if excerpt_only else qa_contract["learning_goal"]
            if goal["source_editor"].get("local_observations") == 1:
                # Cache only this candidate's latest pair. The final check uses
                # exactly the same text, or recomputes if a later stage changed it.
                inspect = lru_cache(maxsize=1)(inspect)

                def observe(draft):
                    pair = draft["reasoning_content"], draft["content"]
                    findings = inspect(*pair).editor_findings(
                        locate_surface=goal["source_editor"].get("locate_surface") == 1)
                    if knowledge_check:
                        attribution, spans = knowledge_check(*pair)
                        if attribution and not any(f["issue"] == attribution["reason"] for f in findings):
                            findings.extend({"field": "reasoning", "issue": attribution["reason"],
                                             "quote": pair[0][start:end]} for start, end in spans)
                            if not spans:
                                findings.append({"issue": attribution["reason"]})
                    view = learner_view(prompt, details.get("author_session"), draft, evidence)
                    if excerpt_only:
                        view["teacher_source_visibility"] = "learner_visible"
                    elif context_contract:
                        view["teacher_source_visibility"] = context_contract["teacher_source_visibility"]
                    return {"learner_view": view, "local_findings": findings}
            reasoning, answer, source_edit = edit_native_pair(
                self.port, sample, prompt, reasoning, answer, edit_goal,
                evidence, goal["source_editor"], observe=observe)
            if source_edit["status"] != "accept":
                issues.append("source_edit_" + source_edit["status"])
            elif text_issue(reasoning) or text_issue(answer):
                issues.append("source_edit_invalid_response")
        # Only the proposed training text is edited. The author's untouched
        # response stays bound to its own request and is never used as a verdict.
        edit = None
        can_repair = repair_enabled and not issues and not source_edit
        if not issues and knowledge_check and not damaged:
            if teacher_edit or source_edit is not None:
                edit, _ = knowledge_check(reasoning, answer)
            else:
                original = {"id": sample["id"], "question": prompt, "answer": answer,
                    "reasoning": [reasoning], "qa_contract": qa_contract,
                    "native_generation": {"content_sha256": digest([reasoning, answer]),
                                          "author_session": details.get("author_session")}}
                edit = EditKnowledgeReasoning(self.port).execute(
                    original, allow_surface_repair=can_repair, **knowledge_options)
            if edit and edit["status"] == "edited":
                edit["original_reasoning"] = reasoning
                reasoning = edit.pop("derived_reasoning")
                edit["derived_content_sha256"] = digest([reasoning, answer])
        proposed = edit.pop("proposed_reasoning", None) if edit else None
        pending = [damaged] if damaged else (edit or {}).get("findings", [])

        def inspect_repair(text, visible):
            result = inspect(text, visible)
            remaining = [f for f in pending if f["quote"] in text]
            return replace(result, leakage=[*result.leakage, *remaining]) if remaining else result

        checks = inspect_repair(proposed or reasoning, answer)
        if damaged and (checks.surface or checks.leakage != [damaged]):
            can_repair = False
        if edit and edit["status"] != "edited" and not proposed:
            # A protocol leak can require a sentence patch instead of removing
            # a detachable cue. Keep the existing repair path if no tool ran.
            if (edit["version"] == 2 and edit["reason"] == "knowledge_edit_no_safe_span"
                    and can_repair
                    and (checks.surface or checks.leakage)):
                edit = None
            else:
                issues.append(edit["reason"])
        surface_repair = None
        if can_repair and (not edit or proposed) and (checks.surface or checks.leakage):
            from .repair_native_surface import repair_native_surface
            preserve_quotes = bool(knowledge_check and self.recipe.get("knowledge_attribution_version") == 2)
            revised_r, revised_a, surface_repair = repair_native_surface(
                self.port, details.get("author_session"), sample["id"], self.stage,
                proposed or reasoning, answer, checks, inspect_repair,
                prompt=prompt, contract=qa_contract, public_positions=public_note_positions,
                preserve_quotes=preserve_quotes)
            if surface_repair and surface_repair["status"] == "edited":
                unresolved = knowledge_check(revised_r, revised_a)[0] if preserve_quotes else None
                if unresolved or (proposed and revised_a != answer):
                    reason = unresolved["reason"] if unresolved else "knowledge_edit_answer_changed"
                    surface_repair.update(status="unresolved", reason=reason)
                    issues.append(reason)
                else:
                    if proposed:
                        edit.update(status="edited", reason=edit["trigger"], original_reasoning=reasoning,
                                    derived_content_sha256=digest([proposed, answer]))
                    reasoning, answer = revised_r, revised_a
                    checks = inspect(reasoning, answer)
        if proposed and edit["status"] != "edited":
            # Both changes commit together or the provider's original pair
            # remains intact, with the failed receipts attached for review.
            issues.append(edit["reason"])
            checks = inspect(reasoning, answer)
        if damaged and text_issue(reasoning):
            issues.append("native_reasoning_missing_or_invalid")
            checks = inspect(reasoning, answer)
        surface = checks.surface
        if surface and (source_edit is None or surface not in issues):
            issues.append(surface)
        scope_evidence, leakage = checks.scope_evidence, checks.leakage
        if instruction_scope_version is not None:
            issues.extend(dict.fromkeys(finding["issue"] for finding in leakage))
        elif leakage:
            issues.append("native_generation_instruction_leakage")
        delivery = checks.delivery
        if not delivery["observable_passed"]:
            issues.append("cot_task_delivery_mismatch")
        plan = cot_review_plan(config, sample) or {
            "version": 1, "selected": False, "semantic_status": "not_assessed",
            "coverage": "local_checks_only", "selection": "no_independent_review_requested"}
        if (self.stage == "multiturn" and type(self.recipe.get("multiturn_advisory_review_version")) is int
                and self.recipe["multiturn_advisory_review_version"] == 1):
            plan = {"version": 1, "selected": False, "semantic_status": "deferred",
                "model_called": False, "review_stage": "review", "coverage": "local_checks_only",
                "selection": "single_pass_multiturn_advisory",
                **({"requested_policy": deepcopy(config["review_policy"])} if "review_policy" in config else {})}
        if (self.stage == "sft" and self.recipe.get("native_sft_review_evolution_version") == 1):
            plan = {"version": 1, "selected": False, "semantic_status": "deferred",
                "model_called": False, "review_stage": "review", "coverage": "local_checks_only",
                "selection": ("guided_final_review" if self.recipe.get("guided_review")
                              else "single_review_with_optional_optimization"),
                **({"requested_policy": deepcopy(config["review_policy"])} if "review_policy" in config else {})}
        if feedback_receipt is not None:
            plan = {"version": 1, "selected": False, "semantic_status": "not_assessed",
                "coverage": "local_checks_only", "selection": (
                    "explicit_beta_prefix_continuation_no_new_review" if feedback_receipt.get("guidance_version") == 8
                    else "explicit_review_guidance_regeneration_no_new_review" if review_guidance is not None
                    else "explicit_tool_feedback_repair_no_new_review")}
        row = {"id": sample["id"], "source_id": sample["source_id"], "status": "eligible",
            "question": prompt, "reasoning": [reasoning], "answer": answer,
            "source_context": deepcopy(sample.get("source_context")), "quotes": sample.get("quotes", []),
            "evidence_level": sample.get("evidence_level", "unassessed"),
            "generation_style": deepcopy(style), "reasoning_origin": "provider_reasoning",
            "reasoning_api_format": details.get("api_format"), "reasoning_call": details.get("checkpoint"),
            "task_delivery": delivery, "cot_review_policy": plan,
            "native_generation": {"version": 1, "channels": ["reasoning_content", "content"],
                **({"answer_retrieval": related} if related else {}),
                **({"answer_lookup": answer_lookup} if answer_lookup else {}),
                "content_sha256": digest([reasoning, answer]), "raw_reasoning_preserved": True,
                "previous_candidate": deepcopy(previous), "issues": issues, "leakage_evidence": leakage,
                **({"answer_examples": {"version": examples["version"], "profile": examples["profile"],
                    "sha256": digest(examples)}} if examples else {}),
                **({"dialogue_style_contexts": context_provenance} if context_provenance else {}),
                **({"author_experience": details["author_experience"]} if details.get("author_experience") else {}),
                **({"author_experience_lookup": details["author_experience_lookup"]}
                   if details.get("author_experience_lookup") else {}),
                **({"author_session": deepcopy(details["author_session"])} if details.get("author_session") else {}),
                **({("review_guidance" if feedback_receipt.get("feedback_request_origin") ==
                       "system_review_guidance" else "tool_feedback"): deepcopy(feedback_receipt),
                    **{name: deepcopy(feedback_receipt[name]) for name in
                        ("response_details", "continuation_session", "revised_assistant") if name in feedback_receipt},
                    **({"author_session": deepcopy(feedback_receipt["continuation_session"])}
                       if feedback_receipt.get("continuation_session") else {})}
                   if feedback_receipt is not None else {}),
                **({"revision_context_projection": revision_projection} if revision_projection is not None else {}),
                **({"instruction_scope_version": instruction_scope_version,
                    "instruction_scope_evidence": scope_evidence} if instruction_scope_version is not None else {}),
                **({"execution_state": deepcopy(execution_state)} if execution_state is not None else {}),
                "history_status": "unchanged_not_assessed" if any(m.get("role") == "assistant" for m in prompt) else "no_assistant_history"},
            **qa_metadata(sample)}
        if authored_edit is not None and details.get("reading_composition"):
            composition = deepcopy(details["reading_composition"])
        if composition is not None:
            row["native_generation"].update(reading_composition=composition, raw_reasoning_preserved=False)
            row["reasoning_origin"] = "reading_composition"
        if source_edit is not None:
            row["native_generation"]["source_edit"] = source_edit
            if reasoning != source_edit["original"]["reasoning_content"]:
                row["reasoning_origin"] = "lead_passage_edit"
                row["native_generation"]["raw_reasoning_preserved"] = False
        if authored_edit is not None:
            row["native_generation"]["passage_edit"] = deepcopy(authored_edit["passage_edit"])
            if details.get("prior_knowledge_edit"):
                row["native_generation"]["prior_knowledge_edit"] = deepcopy(details["prior_knowledge_edit"])
            if (details.get("source_edit") or {}).get("version") == 2:
                row["native_generation"]["source_edit"] = deepcopy(details["source_edit"])
            if details.get("answer_examples"):
                row["native_generation"]["answer_examples"] = deepcopy(details["answer_examples"])
            if details.get("reasoning_origin"):
                row["reasoning_origin"] = details["reasoning_origin"]
            if authored_edit["passage_edit"]["field"] == "reasoning_content":
                row["reasoning_origin"] = "author_passage_edit"
            if (row["reasoning_origin"] == "author_passage_edit"
                    or row["reasoning_origin"] == "lead_passage_edit" and "source_edit" in row["native_generation"]
                    or teacher_edit and row["reasoning_origin"] == "knowledge_local_edit"):
                row["native_generation"]["raw_reasoning_preserved"] = False
        if edit is not None:
            row["native_generation"]["knowledge_edit"] = edit
            if edit["status"] == "edited":
                row["reasoning_origin"] = "knowledge_local_edit"
                if edit["version"] == 2:
                    row["native_generation"]["raw_reasoning_preserved"] = False
        if surface_repair:
            row["native_generation"]["surface_repair"] = surface_repair
            if (surface_repair["status"] == "edited"
                    and surface_repair["original"]["reasoning_content"] != reasoning):
                row["reasoning_origin"] = "author_passage_edit"
                row["native_generation"]["raw_reasoning_preserved"] = False
        if routed_reading:
            row["provided_source_context"] = {"version": 1, "kind": "context_provided",
                "scope": "learner_excerpt_only", "text_sha256": digest(excerpt), "text_chars": len(excerpt),
                "semantic_support": "not_assessed", "model_selected_quotes": bool(composition and composition.get("quotes")),
                "visibility": "learner_visible"}
        from ..domain.generation_control import feedback_control_scope, generation_controls_metadata
        scope = feedback_control_scope(feedback_receipt) if feedback_receipt is not None else None
        if scope is not None and scope["status"] != "complete":
            # Per-call controls remain in the receipt, but joined reasoning
            # with mixed or unknown sources cannot train under one label.
            row["generation_control_scope"] = scope
        elif isinstance(details.get("generation_control"), dict):
            row["generation_control"] = deepcopy(details["generation_control"])
            row.update(generation_controls_metadata([(len(prompt), row)]))
        if feedback_receipt is not None:
            row["reasoning_origin"] = ("provider_reasoning_prefix_continuation" if feedback_receipt.get("guidance_version") == 8
                else "provider_reasoning_review_guided_regeneration" if
                review_guidance is not None else "provider_reasoning_tool_continuation")
            row.update(self.port.reject(sample, "native_feedback_rewrite_not_assessed"))
        # The teacher's pre-review edit belongs to the pending full-draft review.
        # A conflicting frozen policy cannot silently add a sampled judge here.
        if plan["selected"] and teacher_edit:
            issues.append("teacher_edit_requires_deferred_review")
        if issues:
            row.update(self.port.reject(sample, issues[0]))
            plan["semantic_status"] = "not_assessed"
        elif plan["selected"]:
            check = self.port.assess([sample["id"], "native_cot_review_v1", digest([task, reasoning, answer])],
                {k: v for k, v in task.items() if k not in {"previous_candidate", "revision_feedback", NATIVE_EXECUTION_STATE}},
                {"reasoning": reasoning, "answer": answer}, prompt_id="workflow.rationale_check",
                allow_reasoning_fallback=False, instruction=SAMPLED_REVIEW_INSTRUCTION)
            row["judge"] = check
            plan["semantic_status"] = "model_assessed" if accepted(check) else "not_accepted"
            if not accepted(check):
                row.update(self.port.reject(sample, "cot_native_review_rejected"))
        return [row]
