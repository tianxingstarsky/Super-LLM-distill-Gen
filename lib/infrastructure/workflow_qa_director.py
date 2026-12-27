"""Bounded, durable QA planning and actual per-batch generation feedback.

The planner supplies teaching contracts, not executable commands. Workers keep
teacher evidence separate from learner-visible context and independently assess
both answer quality and contract adherence. Historical answers are examples for
coverage and duplicate avoidance, never authoritative evidence.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import deque
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import uuid
from itertools import groupby, islice
from filelock import FileLock, Timeout

from lib.domain.workflow_qa_director import (
    allocate_qa_types, bind_director_selection, validate_director_task, validate_qa_director,
    DIRECTOR_SKIP_REASONS, validate_director_skip, validate_dialogue_step,
    validate_question_brief, learning_goal_types, scheduled_user_language, ANSWER_POLICIES,
    QuestionBriefValidationError, validate_question_brief_protocol_version,
)
from lib.domain.workflow_quality import canonical, text_issue
from lib.domain.workflow_scale import DEFAULT_CONTEXT_WINDOW_TOKENS, DEFAULT_MAX_OUTPUT_TOKENS
from lib.domain.human_augmentation import (
    human_design, human_messages_identity, validate_human_check,
    HUMAN_DIRECTOR_INSTRUCTION, HUMAN_REVISION_INSTRUCTION, human_generation_instruction, HUMAN_QA_TARGETS,
)
from lib.infrastructure.qa_history import QAHistory, contract_identity, learner_task_identity, MAX_QUESTION_CHARS
from lib.infrastructure.workflow_rows import WorkflowRows
from lib.model_request_reliability import ModelJSONError
from lib.contexts.workflows.contracts import open_dialogue_question_route
from lib.contexts.workflows.contracts import actual_qa_input_identity, actual_qa_input_messages
from lib.contexts.workflows.domain.dialogue import DialoguePlanError
from lib.contexts.workflows.domain.generation import learner_prompt
from lib.contexts.workflows.domain.generation import task_controls as _task_controls


_PLAN_VALIDATION_CODES = frozenset({
    "invalid_qa_director_batch", "qa_director_batch_id_mismatch", "qa_director_dialogue_design_required",
    "invalid_qa_director_task", "qa_director_type_mismatch", "qa_director_id_mismatch",
    "invalid_qa_director_answer_policy", "qa_director_closed_book_contract",
    "qa_director_visible_evidence_required", "invalid_qa_director_evidence",
    "qa_director_evidence_not_in_source", "qa_director_visible_context_not_in_source",
    "qa_director_evidence_not_in_source_line_ranges", "qa_director_multiple_evidence_required",
    "qa_director_evidence_not_visible", "invalid_question_brief", "question_brief_contains_private_source",
    "source_line_ranges_required", "source_line_materials_required", "invalid_source_line_ranges",
    "source_line_material_not_found", "source_line_range_out_of_bounds", "source_line_range_empty",
    "invalid_qa_director_skip",
    "invalid_expression_design", "invalid_dialogue_design", "invalid_dialogue_context_types",
    "qa_director_learning_goal_mismatch", "qa_director_user_language_mismatch",
    "invalid_qa_director_learning_goal", "invalid_qa_director_user_language",
})

_DIALOGUE_VALIDATION_CODES = frozenset({
    "invalid_dialogue_step", "dialogue_step_stopped_before_multiturn", "invalid_expression_design",
    "invalid_question_brief", "invalid_qa_director_learning_goal", "invalid_qa_director_user_language",
    "qa_director_learning_goal_mismatch", "qa_director_user_language_mismatch",
    "invalid_dialogue_context_types",
})


class _QuestionDispatchValidationError(ValueError):
    """Expected local dispatch rejection, distinct from model/config failures."""

    def __init__(self, code, feedback=None):
        super().__init__(code)
        self.feedback = deepcopy(feedback) if feedback is not None else {"code": code}


def _plan_validation_code(error):
    """Known contract codes only; never echo model text or private source values."""
    code = str(error)
    return code if code in _PLAN_VALIDATION_CODES else "qa_director_contract_validation_failed"


def _typed_director_repair(recipe, *, minimum=(1, 9, 0)):
    """New contracts opt in; historical repair requests remain byte identical."""
    prompts = recipe.get("prompts")
    pinned = prompts.get("workflow.qa_director") if isinstance(prompts, dict) else None
    version = pinned.get("version") if isinstance(pinned, dict) else None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version) if isinstance(version, str) else None
    return bool(match and tuple(map(int, match.groups())) >= minimum)


_DIALOGUE_DESIGN_REPAIR = (
    "dialogue_design必须是对象，仅允许interaction_goal、user_intent、context_links、"
    "success_criteria、turn_guidance、stop_when及conversational_frame。interaction_goal是必填非空字符串"
    "且最多4000字符；user_intent和stop_when如提供须是非空字符串且各最多2000字符。"
    "context_links、success_criteria、turn_guidance如提供必须是字符串数组，每个数组最多12项，"
    "每项非空且最多1000字符；尤其turn_guidance应为[\"可调整方向\"]，不能是单个字符串。"
    "conversational_frame如提供须是对象，只允许speaker_role、listener_role、relationship、setting、register"
    "字符串字段，分别最多800、800、1200、2000、800字符。不新增事实或放宽逐字证据与选区校验。"
)


def _digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _fixed_human_input(design):
    if not isinstance(design, dict):
        return False
    seed = design.get("seed") or {}
    return bool(seed.get("question") or seed.get("revision_context") or design.get("context"))


def _candidate_controls(config, offset, design=None, *, recipe=None, candidate=None):
    """Keep fixed human input outside automatic evidence/language scheduling."""
    if not any(key in config for key in ("learning_goal", "user_languages")):
        return {}
    if _fixed_human_input(design):
        return {"automatic_controls_applied": False, "preserve_human_input": True}
    controls = {"automatic_controls_applied": True}
    if "learning_goal" in config:
        controls["learning_goal"] = config["learning_goal"]
        if config.get("learning_goal_mix") is not None:
            from lib.contexts.workflows.domain.qa_learning_goal_routing import learning_goal_route
            has_evidence = candidate.get("kind") == "document" and bool(candidate.get("teacher_evidence", "").strip())
            route = learning_goal_route(recipe, candidate["id"], visual=bool(candidate.get("visual_source")),
                reading_material_available=has_evidence)
            controls.update(learning_goal=route["learning_goal"], learning_goal_routing=route)
        controls["allowed_qa_types"] = list(learning_goal_types(config["learning_goal"]))
        if controls["learning_goal"] != config["learning_goal"]:
            controls["allowed_qa_types"] = list(learning_goal_types(controls["learning_goal"]))
    if "user_languages" in config:
        controls["user_language"] = scheduled_user_language(config["user_languages"], offset)
    return controls


_MULTITURN_PREFERENCE = "multiturn_preference"
_DIALOGUE_NAMESPACES = {"multiturn", _MULTITURN_PREFERENCE}


def _actual_question_summary(question):
    if len(question) <= MAX_QUESTION_CHARS:
        return question
    note = "\n[History excerpt only; complete input is identified by actual_input_sha256.]\n"
    size = (MAX_QUESTION_CHARS - len(note)) // 2
    return question[:size] + note + question[-size:]


class DirectorPlanError(ValueError):
    """Invalid planner output after bounded repair; safe for task feedback."""

    code = "qa_director_plan_invalid_after_repair"
    kind = "invalid"

    def __init__(self):
        super().__init__(self.code)


class DirectorBatchTooLarge(ValueError):
    """Split a batch before any model request; never trim qualified context."""


class WorkflowQADirector:
    def _question_brief_protocol_version(self):
        return validate_question_brief_protocol_version(self.recipe.get("question_brief_protocol_version", 1))

    def _dialogue_style_context_options(self):
        version = self.recipe.get("dialogue_style_context_version")
        if version is None:
            return {}
        if type(version) is not int or version != 1:
            raise ValueError("invalid_dialogue_style_context_version")
        return {"dialogue_style_context_version": version}

    def _dialogue_style_context_guidance(self):
        options = self._dialogue_style_context_options()
        if not options:
            return {}
        from lib.contexts.workflows.domain.dialogue_style_context import catalog_index
        return {**options, "dialogue_style_context_catalog": catalog_index(self.recipe)}

    def _director_style_selection(self, value, *, next_turn=False):
        """Discard malformed optional labels after the raw response is durable.

        Explicit program inputs still use the strict domain validator. A style
        suggestion cannot purchase another plan or weaken its content checks.
        """
        if not self._dialogue_style_context_options() or not isinstance(value, dict):
            return value, None
        from lib.contexts.workflows.domain.dialogue_style_context import validate_context_types
        paths = [("dialogue_state",)] if next_turn else [()]
        paths.append(("question_brief",))
        invalid = []
        for path in paths:
            container = value.get(path[0]) if path else value
            if isinstance(container, dict) and "dialogue_contexts" in container:
                try:
                    validate_context_types(container["dialogue_contexts"])
                except ValueError:
                    invalid.append(path)
        misplaced = next_turn and "dialogue_contexts" in value
        if not invalid and not misplaced:
            return value, None
        normalized = deepcopy(value)
        fields = []
        for path in invalid:
            container = normalized[path[0]] if path else normalized
            container["dialogue_contexts"] = []
            fields.append(".".join((*path, "dialogue_contexts")))
        if misplaced:
            normalized.pop("dialogue_contexts")
            fields.append("dialogue_contexts")
        return normalized, {"version": 1, "status": "invalid_selection_fallback",
            "issue": "invalid_dialogue_context_types", "fields": fields, "fallback": "common",
            "raw_response": "preserved_in_model_checkpoint"}

    def _question_dispatch_error(self, code):
        return (_QuestionDispatchValidationError(code) if self._question_brief_protocol_version() == 2
                else ValueError(code))

    def natural_expressions(self):
        """New snapshots opt in; older request/checkpoint hashes stay valid."""
        return self.recipe.get("qa_expression_version") in {1, 2}

    def participant_utterances(self):
        return self.recipe.get("qa_expression_version") == 2

    def _natural_expression_guidance(self):
        if not self.natural_expressions():
            return {}
        from lib.domain.dialogue_expression import natural_expression_guide
        return {"natural_expression_guidance": natural_expression_guide(self.recipe["qa_expression_version"])}

    def separated_questions(self, unit=None):
        if unit is not None and (route := open_dialogue_question_route(self.recipe, unit)):
            return route["route"] == "source_blind_questioner"
        return self.recipe.get("qa_director", {}).get("question_separation") is True

    def _question_brief_boundary(self, unit, contract, brief, visible_messages=None):
        """No source bodies, reference answers or addressed identities cross."""
        if contract.get("user_language") and isinstance(brief, dict):
            if brief.get("user_language", contract["user_language"]) != contract["user_language"]:
                raise self._question_dispatch_error("qa_director_user_language_mismatch")
            brief = {**brief, "user_language": contract["user_language"]}
        try:
            brief = validate_question_brief(brief, version=self._question_brief_protocol_version(),
                **self._dialogue_style_context_options())
        except QuestionBriefValidationError as error:
            raise _QuestionDispatchValidationError(str(error), error.feedback) from error
        body = canonical(brief)
        public = "\n".join(message["content"] for message in visible_messages or [])
        def private_span(text, minimum):
            span = text.strip()
            # Short factual statements and numeric answers must not bypass
            # the boundary. A broad concept name may be a valid topic; the
            # source-aware semantic assessment below checks it before sending.
            factual = bool(re.search(r"[0-9。！？.!?；;]", span))
            return bool(span and (len(span) >= minimum or factual) and span in body and span not in public)
        for quote in contract.get("evidence_quotes", []):
            if private_span(quote, 12):
                raise self._question_dispatch_error("question_brief_contains_private_source")
        materials = self._director_evidence_materials(unit) or []
        for material in materials:
            identity = material.get("material_id")
            if identity and identity in body:
                raise self._question_dispatch_error("question_brief_contains_private_source")
            # Briefs describe a topic and action, never reproduce source lines.
            for line in material["text"].splitlines():
                if private_span(line, 24):
                    raise self._question_dispatch_error("question_brief_contains_private_source")
        return brief

    def _assess_question_brief(self, unit, contract, brief, visible_messages, *, key):
        """Check paraphrased facts before they cross into the blind role."""
        from lib.infrastructure.source_memory_messages import directed_source_request
        data = directed_source_request(self.recipe, {
            "source_context": unit, "qa_contract": contract, "question_brief": brief,
            "visible_dialogue": visible_messages, **_task_controls(contract)}, unit, contract)
        for attempt in range(2):
            try:
                result = self.ask([*key, "brief_boundary", _digest(brief), _digest(visible_messages), attempt],
                    "generation", "workflow.question_brief_check", data,
                    model_stage="director", prompt_stage="director", allow_reasoning_fallback=False)
            except ModelJSONError:
                continue
            if (not isinstance(result, dict) or set(result) != {"keep", "reason"}
                    or type(result.get("keep")) is not bool or not isinstance(result.get("reason"), str)
                    or not result["reason"].strip() or len(result["reason"]) > 4000):
                continue
            if not result["keep"]:
                # The source-aware explanation stays in this call's private
                # checkpoint. It is never a retry instruction to the questioner.
                raise self._question_dispatch_error("question_brief_contains_private_source")
            self.event("question_brief_checked", role="generation", visible_turns=len(visible_messages) // 2)
            return
        raise self._question_dispatch_error("invalid_question_brief_assessment")

    def _closed_book_question(self, unit, contract, *, key, visible_messages=None, brief=None, expression_design=None,
                              dialogue_contexts=None):
        """Separate authorship, then verify the real question against evidence."""
        from lib.contexts.workflows.contracts import without_injected_public_experience
        from lib.infrastructure.dialogue_role_messages import visible_dialogue
        visible_messages = without_injected_public_experience(visible_messages, self.recipe)
        visible_messages = (visible_dialogue([*visible_messages, {"role": "user", "content": "next turn"}])[:-1]
                            if visible_messages else [])
        brief = contract.get("question_brief") if brief is None else brief
        style_context_options = self._dialogue_style_context_options()
        if style_context_options and isinstance(brief, dict):
            from lib.contexts.workflows.domain.dialogue_style_context import validate_context_types
            contexts = validate_context_types(contract.get("dialogue_contexts", [])
                if dialogue_contexts is None else dialogue_contexts)
            brief = {**brief, "dialogue_contexts": contexts}
            key = [*key, "dialogue_style_context_v1", _digest(contexts)]
        if self.participant_utterances() and isinstance(brief, dict):
            from lib.domain.dialogue_expression import carry_expression_design
            inherited = contract.get("expression_design") if expression_design is None else expression_design
            design = carry_expression_design(inherited, brief.get("expression_design"),
                first_turn=not visible_messages or expression_design is not None)
            if design:
                brief = {**brief, "expression_design": design}
        brief = self._question_brief_boundary(unit, contract, brief, visible_messages)
        self._assess_question_brief(unit, contract, brief, visible_messages, key=key)
        scene_index = None
        lexicon = self.recipe["qa_director"].get("scene_lexicon")
        if not visible_messages and lexicon and lexicon["probability"]:
            from lib.contexts.workflows.domain.scene_lexicon import scene_index_for_unit
            seed = (self.recipe.get("document_branch") or {}).get("seed", 0)
            scene_index = scene_index_for_unit(lexicon, unit, seed=seed)
            if scene_index is not None:
                key = [*key, "scene_v1", scene_index, _digest(lexicon["entries"][scene_index])]
        retry_code = None
        for attempt in range(2):
            data = {"question_brief": brief, "question_rules": self.recipe["qa_director"]["question_rules"],
                    **self._natural_expression_guidance()}
            if visible_messages:
                data["visible_dialogue"] = visible_messages
            elif scene_index is not None:
                data["scene_index"] = scene_index
            if retry_code:
                data["retry_code"] = retry_code
            try:
                response = self.ask([*key, "question", attempt], "question", "workflow.question_user", data,
                    model_stage="director", prompt_stage="director", allow_reasoning_fallback=False)
            except ModelJSONError:
                retry_code = "invalid_question_output"
                continue
            if (not isinstance(response, dict) or set(response) != {"message"}
                    or text_issue(response.get("message")) or len(response["message"]) > 6000):
                retry_code = "invalid_question_output"
                continue
            question = response["message"].strip()
            from lib.infrastructure.source_memory_messages import directed_source_request
            fit_data = directed_source_request(self.recipe, {
                "source_context": unit, "qa_contract": contract, "question": question,
                "question_brief": brief, "visible_dialogue": visible_messages or [],
                **_task_controls(contract)}, unit, contract)
            try:
                fit = self.ask([*key, "question_fit", attempt], "generation", "workflow.question_fit", fit_data,
                    model_stage="director", prompt_stage="director", allow_reasoning_fallback=False)
            except ModelJSONError:
                retry_code = "invalid_question_assessment"
                continue
            if (not isinstance(fit, dict) or set(fit) != {"keep", "answer_policy", "reason"}
                    or type(fit.get("keep")) is not bool or fit.get("answer_policy") not in ANSWER_POLICIES
                    or not isinstance(fit.get("reason"), str) or not fit["reason"].strip() or len(fit["reason"]) > 4000):
                retry_code = "invalid_question_assessment"
                continue
            if fit["keep"]:
                self.event("question_dispatched", role="question", qa_type="closed_book",
                           **({"scene_index": scene_index, "scene_transport": "system"}
                              if scene_index is not None else {}),
                           visible_turns=len(visible_messages or []) // 2)
                return {**contract, "question": question, "answer_policy": fit["answer_policy"],
                        "question_brief": brief,
                        **({"dialogue_contexts": deepcopy(brief["dialogue_contexts"])}
                           if style_context_options else {}),
                        **({"expression_design": deepcopy(brief["expression_design"])}
                           if self.natural_expressions() and brief.get("expression_design") else {})}
            # Never send a source-aware judge's free text to the questioner.
            retry_code = "question_not_suitable"
        raise self._question_dispatch_error(retry_code or "invalid_question_output")

    def _require_clean_director_evidence(self, unit):
        """A shared document route must never plan from raw/rejected text."""
        if not self.shared_source_cleaning() or unit.get("kind") != "document":
            return
        cleaning = unit.get("source_cleaning") or {}
        if (unit.get("status") not in {"ready", "eligible"}
                or cleaning.get("status") != "accepted"
                or cleaning.get("cleaned_text_sha256") != _digest(unit.get("text"))):
            raise ValueError("qa_director_clean_source_required")

    def human_package_issue(self, row, target):
        """No derived/cached sample may bypass its human-design assessment."""
        if target == "agent" and self.recipe.get("agent_trajectory_optimization_version") == 1:
            from lib.contexts.workflows.contracts import valid_agent_optimization_record
            if (valid_agent_optimization_record(row)
                    and row["agent_optimization"].get("status") in {"unchanged", "edited"}):
                from lib.contexts.review.contracts import candidate_payload_issue
                return candidate_payload_issue("agent", row)
            return "agent_optimization_consistency_changed"
        from lib.contexts.review.contracts import (
            native_sft_review_evolution_enabled, native_sft_review_evolution_release_valid,
            guided_publication_valid, requires_guided_review,
        )
        if requires_guided_review(self.recipe, target, row):
            try:
                if guided_publication_valid(row, self._review_payload(target, row), self.recipe["review_repair"]):
                    return None
            except (KeyError, TypeError, ValueError):
                pass
            return "guided_review_receipt_missing_or_changed"
        if target in {"sft", "cot"} and native_sft_review_evolution_enabled(self.recipe, row):
            try:
                if native_sft_review_evolution_release_valid(row,
                        self._review_payload(target, row), self.recipe.get("review_repair")):
                    return None
            except (KeyError, TypeError, ValueError):
                pass
            return "native_sft_review_evolution_receipt_missing_or_changed"
        if self.recipe.get("review_advisory_policy_version") == 1:
            from lib.contexts.review.contracts import advisory_release_valid
            try:
                if advisory_release_valid(row, self._review_payload(target, row), self.recipe.get("review_repair"),
                        preference_review_version=(self.recipe.get("preference_review_version")
                            if target in {"dpo", "orpo", "rlaif"} else None)):
                    return None
            except (KeyError, TypeError, ValueError):
                pass
            return "review_advisory_receipt_missing_or_changed"
        if self.recipe.get("review_repair") is not None:
            receipt = row.get("review_repair", {})
            try:
                expected = _digest(self._review_payload(target, row))
                if (receipt.get("status") == "accepted" and receipt.get("candidate_sha256") == expected
                        and receipt.get("config_sha256") == _digest(self.recipe["review_repair"])):
                    return None
            except (KeyError, TypeError, ValueError):
                pass
            return "review_repair_assessment_missing"
        if target not in HUMAN_QA_TARGETS:
            return None
        contract = row.get("qa_contract") or {}
        design = contract.get("human_design")
        if design is None:
            if (self.recipe.get("qa_director", {}).get("human_augmentation", {}).get("enabled")
                    and row.get("evidence_level") != "recorded_context_model_assessed"
                    and row.get("human_augmentation_status") != "recorded_conversation_preserved"):
                return "human_augmentation_design_missing"
            return None
        try:
            expected = human_design(self.recipe.get("qa_director", {}).get("human_augmentation"),
                                    seed_id=design["seed"]["id"], validated=True)
        except (KeyError, TypeError, ValueError):
            return "human_augmentation_design_mismatch"
        if design != expected:
            return "human_augmentation_design_mismatch"
        if target in {"dpo", "orpo", "rlaif"}:
            messages = [*row.get("prompt", []), *row.get("chosen", [])]
        elif target == "cot":
            reasoning = row.get("reasoning", [])
            messages = [*row.get("question", []), {"role": "assistant", "content": row.get("answer", ""),
                        "reasoning_content": "\n".join(reasoning) if isinstance(reasoning, list) else reasoning}]
        else:
            messages = row.get("messages", [])
        receipt = row.get("qa_contract_check", {})
        if target == "multiturn" and row.get("turn_reviews"):
            receipt = row["turn_reviews"][-1].get("qa_contract_check", {})
        try:
            if (receipt.get("keep") is not True or type(receipt.get("adherence")) is not int
                    or receipt["adherence"] < 4):
                return "human_augmentation_review_missing"
            check = receipt.get("human_augmentation", {})
            assessed = validate_human_check({key: value for key, value in check.items()
                                             if key not in {"design_sha256", "messages_sha256"}})
            if (not assessed["keep"] or check.get("design_sha256") != _digest(design)
                    or check.get("messages_sha256") != human_messages_identity(messages)):
                return "human_augmentation_review_mismatch"
        except (TypeError, ValueError, AttributeError):
            return "human_augmentation_review_missing"
        return None

    def qa_identity_design(self, contract):
        """Only adaptive contracts opt in; old persistent identities stay valid."""
        return (contract.get("dialogue_design")
                if self.recipe.get("qa_director", {}).get("planning_mode") == "adaptive" else None)

    def _qa_publication_namespace(self, row, target):
        # A corrected turn can share its entire input with the SFT opening or
        # the final dialogue. Its preference views share a separate identity.
        if target == "multiturn":
            return "multiturn"
        if target in {"dpo", "orpo", "rlaif"} and self.recipe.get("revision_preference"):
            source = row.get("preference_negative_source")
            if (isinstance(source, dict) and source.get("version") == 3
                    and source.get("origin") == "guided_revision"
                    and source.get("revision", {}).get("guided_review", {}).get("target") == "multiturn"):
                return _MULTITURN_PREFERENCE
        return "sft"

    def qa_core_dedup(self, namespace):
        # A multi-turn opening may lead to genuinely different later user
        # constraints. Its complete dialogue is deduplicated after generation.
        return self.recipe.get("qa_agent_memory_version") == 1 and namespace not in _DIALOGUE_NAMESPACES

    def qa_actual_only(self, namespace):
        return self.recipe.get("qa_agent_memory_version") == 1 and namespace in _DIALOGUE_NAMESPACES

    def _invalidate_director_call(self, key, *, stage=None):
        stage = stage or self.stage
        invalidate = getattr(self, "invalidate_checkpoint", None)
        if callable(invalidate):
            invalidate(["call", key], stage=stage)
        else:
            (self.path / "checkpoints" / stage / f"{_digest(['call', key])}.json").unlink(missing_ok=True)

    def activate_directed_stage(self, stage):
        self.stage = stage
        for key in ("director", "sft", "multiturn"):
            metrics = self.state["stages"].get(key)
            if metrics and metrics.get("status") in {"running", "pending"}:
                metrics["status"] = "running" if key == stage else "pending"
        self.save()

    @contextmanager
    def qa_publication_guard(self):
        """Serialize final QA dedup/write/publication without holding LLM calls."""
        if not self.recipe.get("qa_director", {}).get("enabled") and not self.recipe.get("repair_inputs"):
            yield None
            return
        lock = FileLock(str(self.path.parent.parent / ".qa-publication.lock"))
        while True:
            self.check_cancel()
            try:
                lock.acquire(timeout=0.25)
                break
            except Timeout:
                continue
        try:
            with QAHistory(self.path.parent.parent / "qa-history.sqlite3") as history:
                pending_path = None
                pending = None
                if self.recipe.get("qa_agent_memory_version") == 1:
                    directory = self.path / "stage-results"
                    directory.mkdir(parents=True, exist_ok=True)
                    pending_path = directory / (".qa-publication-" + uuid.uuid4().hex + ".sqlite3")
                    pending = sqlite3.connect(pending_path)
                    pending.execute("PRAGMA cache_size=-2048")
                    pending.execute("CREATE TABLE actual_inputs (namespace TEXT, identity TEXT, sample_id TEXT, "
                                    "PRIMARY KEY(namespace,identity), UNIQUE(namespace,sample_id)) WITHOUT ROWID")
                self._qa_publication_actuals = pending
                try:
                    yield history
                finally:
                    self._qa_publication_actuals = None
                    if pending is not None:
                        pending.close()
                    if pending_path is not None:
                        pending_path.unlink(missing_ok=True)
        finally:
            lock.release()

    def register_final_qa_input(self, row, target):
        """Reserve a fully accepted pending input, not a published QA record."""
        pending = getattr(self, "_qa_publication_actuals", None)
        if pending is None or not row.get("qa_contract"):
            return
        identity = actual_qa_input_identity(row, target)
        if identity is None:
            raise ValueError("qa_publication_actual_input_missing")
        namespace = self._qa_publication_namespace(row, target)
        sample_id = self.state["id"] + ":" + row["id"]
        previous = pending.execute("SELECT identity FROM actual_inputs WHERE namespace=? AND sample_id=?",
                                   (namespace, sample_id)).fetchone()
        if previous is not None and previous[0] != identity:
            raise ValueError("qa_publication_sample_input_conflict")
        inserted = pending.execute("INSERT OR IGNORE INTO actual_inputs VALUES (?,?,?)", (namespace, identity, sample_id))
        if not inserted.rowcount:
            owner = pending.execute("SELECT sample_id FROM actual_inputs WHERE namespace=? AND identity=?",
                                    (namespace, identity)).fetchone()
            if owner is None or owner[0] != sample_id:
                raise ValueError("qa_publication_actual_input_conflict")

    def final_qa_duplicate(self, row, target, history):
        if history is None or row.get("status") != "eligible" or not row.get("qa_contract"):
            return None
        c = row["qa_contract"]
        namespace = self._qa_publication_namespace(row, target)
        if self.recipe.get("qa_agent_memory_version") == 1:
            actual = actual_qa_input_identity(row, target)
            pending = getattr(self, "_qa_publication_actuals", None)
            if pending is not None and actual is not None:
                prior = pending.execute("SELECT sample_id FROM actual_inputs WHERE namespace=? AND identity=?",
                                        (namespace, actual)).fetchone()
                if prior is not None and prior[0] != self.state["id"] + ":" + row["id"]:
                    return {"id": prior[0], "run_id": self.state["id"], "match_kind": "exact_actual_input",
                            "duplicate_scope": "current_publication"}
            duplicate = history.duplicate_actual(actual, namespace=namespace)
            if (duplicate and duplicate.get("id") != self.state["id"] + ":" + row["id"]
                    and not self.qa_revision_duplicate_allowed(row, target, duplicate)):
                return duplicate
            if self.qa_actual_only(namespace):
                return None
        duplicate = history.duplicate(c["question"], visible_context=c["visible_context"],
            answer_policy=c["answer_policy"], qa_type=c["qa_type"],
            dialogue_design=self.qa_identity_design(c),
            namespace=namespace, learner_task_dedup=self.qa_core_dedup(namespace))
        return (duplicate if duplicate and duplicate.get("run_id") != self.state["id"]
                and not self.qa_revision_duplicate_allowed(row, target, duplicate) else None)

    def qa_revision_duplicate_allowed(self, row, target, duplicate):
        if target == "sft" and self.recipe.get("sft_reanswer_version") == 1:
            from lib.bootstrap.planned_sft_reanswer import reanswer_duplicate_allowed
            if reanswer_duplicate_allowed(self, row, duplicate):
                return True
        if self.human_revision_duplicate_allowed(row["qa_contract"], duplicate):
            return True
        if self.recipe.get("training_format_lineage_version") == 1:
            from lib.bootstrap.automatic_review import training_format_lineage
            return training_format_lineage(self).execute(row, target, duplicate)
        return False

    def human_revision_duplicate_allowed(self, contract, duplicate):
        """Only the exact selected ancestor may have a separately saved version.

        Unrelated duplicate questions and duplicates inside this child still fail.
        Old artifacts remain unchanged; session consumers explicitly choose a
        version rather than combining each iteration as independent examples.
        """
        revision = contract.get("revision_context") or contract.get("human_design", {}).get("seed", {}).get("revision_context")
        if not revision or not duplicate:
            return False
        if not any(duplicate.get("run_id") == ancestor["run_id"] and duplicate.get("id") ==
                   ancestor["run_id"] + ":" + ancestor["candidate_id"] for ancestor in revision["ancestors"]):
            return False
        from lib.infrastructure.human_revision import verified_revision_parent
        verified_revision_parent(self.path.parent.parent, self.state["id"], revision)
        return True

    def qa_history_row(self, row, target=None):
        contract = row.get("qa_contract")
        messages = row.get("messages", [])
        if not contract or row.get("status") != "eligible":
            return None
        if not messages:
            messages = row.get("chosen", [])
        answer = (next((message["content"] for message in messages if message.get("role") == "assistant"), None)
                  if messages else row.get("answer"))
        if not isinstance(answer, str) or not answer.strip():
            return None
        actual_metadata = {}
        if self.recipe.get("qa_agent_memory_version") == 1:
            inputs = actual_qa_input_messages(row, target)
            if inputs is not None:
                namespace = self._qa_publication_namespace(row, target)
                # Preserve the historical digest for older visual runs. New
                # revisions must bind the same images as the publication guard.
                actual_metadata["actual_input_sha256"] = (
                    actual_qa_input_identity(row, target)
                    if row.get("images") and self.recipe.get("revision_preference") else _digest(inputs))
                if self.qa_actual_only(namespace):
                    actual_metadata["actual_input_only_identity"] = True
                context = reversed(inputs) if namespace == _MULTITURN_PREFERENCE else inputs
                user = next((message.get("content") for message in context if message.get("role") == "user"), None)
                if isinstance(user, str) and user != learner_prompt(contract):
                    actual_metadata.update(actual_input_revision=True, actual_question=_actual_question_summary(user))
        return {"id": self.state["id"] + ":" + row["id"],
                "run_id": self.state["id"], "family_id": row["family_id"],
                "source_id": row.get("source_id"), "source_name": row.get("source_name"), "status": "eligible",
                "question": contract["question"], "answer": answer,
                "qa_type": contract["qa_type"], "visible_context": contract["visible_context"],
                "answer_policy": contract["answer_policy"],
                **actual_metadata,
                **({"expression_design": deepcopy(contract["expression_design"])}
                   if self.natural_expressions() and contract.get("expression_design") else {}),
                **{name: contract[name] for name in ("topic", "skill") if contract.get(name)},
                **({"dialogue_design": self.qa_identity_design(contract)}
                   if self.qa_identity_design(contract) is not None else {})}

    def qa_contract_check(self, key, unit, messages, *, prompt_id="workflow.sft_directed_check",
                          dialogue_state=None, dialogue_steps=None, review_scope="complete",
                          model_stage=None, prompt_stage=None):
        from lib.domain.learner_context import learner_contract, prompt_at_least
        contract = unit["qa_contract"]
        source = unit.get("source_context", unit)
        if not isinstance(source, dict):
            source = unit
        data = {
            "qa_contract": contract, "teacher_evidence": source.get("text", ""), "source_context": source,
            "learner_messages": messages, "messages": messages, "user_input": messages[:-1],
            "answer": messages[-1].get("content", ""), "reasoning": messages[-1].get("reasoning_content", ""),
            "answer_rules": self.recipe["qa_director"]["answer_rules"],
            "question_rules": self.recipe["qa_director"]["question_rules"],
            "source_kind": source.get("kind", "brief"), "history_is_not_evidence": True,
            **({"dialogue_state": dialogue_state} if dialogue_state is not None else {}),
            **({"dialogue_steps": dialogue_steps} if dialogue_steps is not None else {}),
            **_task_controls(contract),
        }
        minimum = (1, 2, 0) if prompt_id in {"workflow.sft_directed_check", "workflow.multiturn_directed_check"} else (1, 1, 0)
        if prompt_at_least(self.recipe, prompt_id, minimum):
            # The source-aware factual review is separate. This reviewer must
            # not reconstruct missing learner context from private evidence.
            data = {name: value for name, value in data.items()
                    if name not in {"teacher_evidence", "source_context", "dialogue_state", "dialogue_steps"}}
            data.update(qa_contract=learner_contract(contract), learner_context_only=True)
        node_options = {**({"model_stage": model_stage} if model_stage is not None else {}),
                        **({"prompt_stage": prompt_stage} if prompt_stage is not None else {})}
        value = self.ask(key, "jev", prompt_id, data, allow_reasoning_fallback=False, **node_options)
        format_metadata = (type(self.recipe.get("style_verdict_protocol_version")) is int
                           and self.recipe["style_verdict_protocol_version"] == 2)
        if format_metadata:
            from lib.domain.style_judge import style_verdict
            try:
                value = style_verdict(value, allow_format_metadata=True)
            except ValueError as error:
                self._invalidate_director_call(key)
                raise ValueError("invalid_qa_director_judge_schema") from error
        elif (not isinstance(value, dict) or set(value) != {"keep", "adherence", "reason"}
                or type(value.get("keep")) is not bool
                or type(value.get("adherence")) is not int
                or not 1 <= value["adherence"] <= 5
                or not isinstance(value.get("reason"), str) or not value["reason"].strip()):
            self._invalidate_director_call(key)
            raise ValueError("invalid_qa_director_judge_schema")
        if design := contract.get("human_design"):
            human_key = [*key, "human_augmentation"]
            check = self.ask(human_key, "jev", "workflow.human_augmentation_check", {
                "human_design": design, "qa_contract": contract, "learner_messages": messages,
                "teacher_evidence": source.get("text", source.get("task", "")),
                "source_kind": "human_provided" if source.get("human_provided") else source.get("kind", "document"),
                "question_rules": self.recipe["qa_director"]["question_rules"],
                "answer_rules": self.recipe["qa_director"]["answer_rules"],
                "fact_verification": "not_independently_verified",
                "review_scope": review_scope,
            }, allow_reasoning_fallback=False,
                **node_options,
                **({"instruction": HUMAN_REVISION_INSTRUCTION} if design.get("seed", {}).get("revision_context") else {}))
            try:
                check = validate_human_check(check)
            except ValueError:
                self._invalidate_director_call(human_key)
                raise
            value["human_augmentation"] = {**check, "design_sha256": _digest(design),
                                            "messages_sha256": human_messages_identity(messages)}
            if not check["keep"]:
                value.update(keep=False, adherence=1, reason="human_augmentation_design_rejected")
        return value

    def next_dialogue_step(self, unit, messages, previous_state, *, attempt=0, feedback=None):
        """Replan from actual accepted messages using the director node binding.

        Never change self.stage: different conversations can be generated in
        parallel. The request and response stay in the current worker's durable
        checkpoints while model and editable prompt are resolved at director.
        """
        from lib.contexts.workflows.contracts import director_context_authority, dialogue_constraint_reference_request
        # Public experience/style messages and tool exchanges are not user to
        # assistant turns. Keep old checkpoint/request contracts unchanged.
        completed_turns = (sum(message.get("role") == "assistant" and not
            message.get("tool_calls", message.get("toolCalls")) for message in messages)
            if self.recipe.get("multiturn_advisory_review_version") == 1 else len(messages) // 2)
        key = [unit["id"], "dialogue_director", completed_turns, attempt, _digest(messages)]
        data = {
            "request_phase": "next_turn", "planning_mode": "adaptive",
            "qa_contract": unit["qa_contract"],
            "dialogue_design": unit["qa_contract"].get("dialogue_design", {}),
            "dialogue_messages": messages, "previous_dialogue_state": previous_state,
            "teacher_evidence": (unit.get("text", "") if unit.get("source_context_pack")
                                 or self.recipe.get("qa_agent_memory_version") == 1
                                 else unit.get("text", "")[:20_000]),
            **({"source_context_pack": unit["source_context_pack"]} if unit.get("source_context_pack") else {}),
            **({"source_line_material_id": unit["source_line_material_id"]}
               if unit.get("source_line_material_id") else {}),
            "teacher_evidence_not_shared_understanding": True,
            "completed_turns": completed_turns,
            "maximum_turns": self.recipe.get("conversation_turns", 3),
            "question_rules": self.recipe["qa_director"]["question_rules"],
            "answer_rules": self.recipe["qa_director"]["answer_rules"], "feedback": feedback,
            **director_context_authority(self.recipe),
            **dialogue_constraint_reference_request(self.recipe, messages),
            **self._natural_expression_guidance(),
            **self._dialogue_style_context_guidance(),
            **_task_controls(unit["qa_contract"]),
        }
        if route := open_dialogue_question_route(self.recipe, unit):
            data["question_routing"] = route
            data["question_separation"] = self.separated_questions(unit)
        if self.separated_questions(unit):
            from lib.infrastructure.source_memory_messages import directed_source_request
            data = directed_source_request(self.recipe, {**data, "question_separation": True}, unit, unit["qa_contract"])
        runtime = self._dialogue_knowledge_runtime(unit)
        if runtime:
            from lib.infrastructure.source_memory_messages import directed_source_request
            data = directed_source_request(self.recipe, data, unit, unit["qa_contract"])
            data["dialogue_source_tools_scope"] = runtime[1]["dialogue_source_tools_scope"]
        with self.knowledge_planning_lock(runtime) if runtime else nullcontext():
            return self._next_dialogue_plan(key, data, runtime, unit, messages, previous_state)

    def _dialogue_knowledge_runtime(self, unit):
        """Read only the first turn's authenticated evidence, never a new range.

        Continuations share answer-free coverage with the original knowledge
        ledger. Their conversation window is separate from batch planning,
        whose earlier turns may contain evidence outside this task's range.
        Whole-document expansion needs a new evidence/worker contract and is
        deliberately unavailable in this protocol.
        """
        descriptor = unit.get("knowledge_agent_context")
        if (self.recipe.get("qa_dialogue_agent_version") != 1
                or self.recipe.get("knowledge_agent_context_version") != 1
                or unit.get("kind") != "document" or not descriptor):
            return None
        from lib.domain.source_line_ranges import number_source_material, resolve_source_line_ranges
        materials = self._director_evidence_materials(unit)
        if not materials:
            return None
        ranges = unit["qa_contract"].get("source_line_ranges")
        if ranges is None:
            ranges = [{"material_id": item["material_id"], "start_line": 1,
                       "end_line": item["line_count"]} for item in materials]
        selected = resolve_source_line_ranges(materials, ranges)
        originals = {item["material_id"]: item for item in materials}
        narrowed, addresses = [], []
        for block in selected:
            original = originals[block["material_id"]]
            identity = "dialogue-scope-" + _digest([block["material_id"],
                block["start_line"], block["end_line"], original["cleaned_text_sha256"]])
            # A derived material uses local tool addresses. The exact original
            # range stays attached as a receipt, never as additional text.
            narrowed.append(number_source_material({"unit_id": identity,
                "source_id": original["source_id"], "source_name": original.get("source_name", ""),
                "source_location": original.get("source_location", {}), "text": block["text"],
                "cleaning_status": "accepted", "cleaned_text_sha256": _digest(block["text"])}))
            addresses.append({"material_id": identity, "start_line": 1,
                "end_line": narrowed[-1]["line_count"],
                "original_range": {name: block[name] for name in ("material_id", "start_line", "end_line")}})
        scope = {"mode": "first_turn_selected_evidence_only", "materials": addresses,
                 "source_expansion_available": False, "history_is_not_evidence": True}
        context = {"version": 1, "knowledge_id": descriptor["knowledge_id"],
            "session_id": _digest(["dialogue_agent_v1", descriptor["session_id"],
                                   [(item["material_id"], item["cleaned_text_sha256"]) for item in narrowed]]),
            "dialogue_source_tools_scope": scope}
        self.state.setdefault("qa_director", {}).setdefault("knowledge_context", {
            **descriptor, "tool_calls": 0, "history_is_not_evidence": True})
        return narrowed, context

    def _next_dialogue_plan(self, key, data, runtime, unit, messages, previous_state):
        """Validate the actual step and blind actor before durable Agent commit."""
        from lib.contexts.workflows.contracts import (
            DialogueConstraintReferenceError, validate_referenced_dialogue_step,
        )
        brief_version = self._question_brief_protocol_version()
        options = ({"instruction": HUMAN_DIRECTOR_INSTRUCTION + human_generation_instruction(unit["qa_contract"])}
                   if unit["qa_contract"].get("human_design") else {})
        try:
            value = (self.knowledge_agent_plan(key, data, runtime, prompt_stage="director", **options) if runtime else
                self.ask(key, "generation", "workflow.qa_director", data,
                    allow_reasoning_fallback=False, model_stage="director", prompt_stage="director", **options))
        except ModelJSONError as error:
            if runtime:
                self.invalidate_knowledge_plan(key)
            raise DialoguePlanError() from error
        validating_step = True
        try:
            value, context_selection = self._director_style_selection(value, next_turn=True)
            validation_options = {"completed_turns": data["completed_turns"],
                                  "natural_utterance": self.participant_utterances(),
                                  "question_brief_protocol_version": brief_version,
                                  **self._dialogue_style_context_options(),
                                  **_task_controls(unit["qa_contract"])}
            step = (validate_referenced_dialogue_step(value, messages=messages, **validation_options)
                    if data.get("dialogue_constraint_provenance_version") == 1
                    else validate_dialogue_step(value, **validation_options))
            if context_selection is not None:
                step["dialogue_context_selection"] = context_selection
            if self.participant_utterances():
                from lib.domain.dialogue_expression import carry_expression_design
                inherited = (previous_state or {}).get("expression_design", unit["qa_contract"].get("expression_design"))
                design = carry_expression_design(inherited, step["dialogue_state"].get("expression_design"))
                if design:
                    step["dialogue_state"]["expression_design"] = design
            validating_step = False
            if (self.separated_questions(unit) and unit["qa_contract"]["qa_type"] == "closed_book"
                    and step["continue"]):
                # A replacement Agent plan may change the brief under the
                # same operation key. Never reuse an actor reply purchased
                # for a rejected plan; historical recipes keep their old key.
                followup_key = ([*key, "followup", "knowledge_plan", _digest(step)]
                                if runtime else [*key, "followup"])
                dispatched = self._closed_book_question(unit, unit["qa_contract"],
                    key=followup_key, visible_messages=messages, brief=step.get("question_brief"),
                    **({"expression_design": step["dialogue_state"].get("expression_design", {})}
                       if self.participant_utterances() else {}),
                    **({"dialogue_contexts": step["dialogue_state"]["dialogue_contexts"]}
                       if self._dialogue_style_context_options() else {}))
                step["user_message"] = dispatched["question"]
                step["response_policy"] = dispatched["answer_policy"]
                if self.participant_utterances() and dispatched.get("expression_design"):
                    step["dialogue_state"]["expression_design"] = deepcopy(dispatched["expression_design"])
            # An omitted update retains the last accepted role/register frame.
            # Explicit updates remain untrusted and are checked with real turns.
            if ("conversational_frame" not in step["dialogue_state"]
                    and isinstance(previous_state, dict) and "conversational_frame" in previous_state):
                step["dialogue_state"]["conversational_frame"] = deepcopy(previous_state["conversational_frame"])
            if runtime and brief_version == 1:
                self.commit_knowledge_plan(key)
        except ValueError as error:
            if brief_version == 2 and not (
                    validating_step and (str(error) in _DIALOGUE_VALIDATION_CODES
                                         or isinstance(error, DialogueConstraintReferenceError))
                    or isinstance(error, _QuestionDispatchValidationError)):
                # Request/config/integrity failures are not candidate defects.
                # In particular no failed durable commit may buy a new plan.
                raise
            if runtime:
                self.invalidate_knowledge_plan(key)
            else:
                self._invalidate_director_call(key)
            raise DialoguePlanError(error if brief_version == 2 or isinstance(error, DialogueConstraintReferenceError)
                                    else None) from error
        if runtime and brief_version == 2:
            self.commit_knowledge_plan(key)
        if route := open_dialogue_question_route(self.recipe, unit):
            step["question_routing"] = route
        return step

    @staticmethod
    def qa_metadata(sample, check=None):
        from lib.contexts.workflows.domain.generation import qa_metadata
        return qa_metadata(sample, check)

    def directed_sft(self, unit):
        from lib.bootstrap.node_generation import directed_sft_generator
        return directed_sft_generator(self).execute(unit)

    def _director_batch_plan(self, batch, offset, config, local_history, published_history, stages):
        """Persist inputs *before* calling so resume cannot observe changed history."""
        brief_version = self._question_brief_protocol_version()
        self.activate_directed_stage("director")
        guided = [unit for unit in batch if unit["kind"] != "conversation"]
        guided_by_id = {unit["id"]: unit for unit in guided}
        if not guided:
            return batch
        for unit in guided:
            self._require_clean_director_evidence(unit)
        runtime = (self.prepare_knowledge_agent(guided, published_history, stages)
                   if self.recipe.get("knowledge_agent_context_version") == 1 else None)
        key = ["director_batch", offset, _digest(guided)]
        adaptive = config.get("planning_mode", "balanced") == "adaptive"
        human = config.get("human_augmentation", {})
        design_offset = offset + (self.state.get("production", {}).get("attempted", 0)
                                  if human.get("enabled") and self.production_enabled() else 0)
        assigned = ((None,) * len(guided) if adaptive or config.get("learning_goal_mix") is not None else
                    ("closed_book",) * len(guided) if config.get("learning_goal") == "knowledge_application" else
                    allocate_qa_types(len(guided), config["type_weights"], offset=offset))
        # Language assignments are checkpointed with the plan, not inferred
        # from text or translated after generation. Production attempts carry
        # the ordinal across rounds; omitted controls retain the old schedule.
        language_offset = offset + (self.state.get("production", {}).get("attempted", 0)
                                   if "user_languages" in config else 0)
        def snapshot():
            limit = config["history_limit"]
            history = []
            query = " ".join(unit.get("text", "")[:1000] for unit in guided[:4])
            if limit and runtime:
                history = self._knowledge_search(runtime[1]["knowledge_id"], query=query[:4000], limit=limit)
            elif limit:
                def history_candidates():
                    for store in (local_history, published_history):
                        for stage in stages:
                            yield from store.similar(query, limit=limit, namespace=stage,
                                **({"include_expression": True} if self.natural_expressions() else {}))
                    # Source wording can differ from the actual dialogue's
                    # language, register or goal. Empty lexical recall must
                    # not erase the immediately preceding accepted work.
                    for store in (local_history, published_history):
                        for stage in stages:
                            yield from store.recent(limit=limit, namespace=stage,
                                **({"include_expression": True} if self.natural_expressions() else {}))
                seen, examples = set(), []
                for example in history_candidates():
                    identity = (example["id"], example.get("run_id"))
                    if identity not in seen:
                        seen.add(identity)
                        examples.append(example)
                    if len(examples) == limit:
                        break
                history = examples
            text_limit = min(20_000, max(1000, 120_000 // len(guided)))
            data = {"candidates": [
                        {"id": unit["id"], "source_id": unit["source_id"], "kind": unit["kind"],
                         **({"visual_source": True} if self.recipe.get("visual_sft_version") == 1
                            and unit.get("images") else {}),
                         "teacher_evidence": (unit.get("text", "") if unit.get("source_context_pack")
                                              or self.recipe.get("qa_agent_memory_version") == 1
                                              else unit.get("text", "")[:text_limit]),
                         **({"source_context_pack": deepcopy(unit["source_context_pack"])}
                            if unit.get("source_context_pack") else {}),
                         **({"source_line_material_id": unit["source_line_material_id"]}
                            if unit.get("source_line_material_id") else {}),
                         "generation_variant": unit.get("generation_variant"),
                         "assigned_type": qa_type,
                         "source_is_synthetic": unit["kind"] == "brief",
                         **({"evidence_origin": "qualified_cleaned_source",
                             "source_cleaning": deepcopy(unit["source_cleaning"])}
                            if unit.get("source_cleaning") else {}),
                         **({"human_design": human_design(human, design_offset + index,
                                  seed_id=(unit.get("human_design") or {}).get("seed", {}).get("id"), validated=True),
                             "source_kind": "human_provided" if unit.get("human_provided") else unit["kind"]}
                            if human.get("enabled") else {})}
                        for index, (unit, qa_type) in enumerate(zip(guided, assigned))],
                    "assigned_types": list(assigned), "offset": design_offset,
                    "coverage": deepcopy(self.state["qa_director"]["coverage"]),
                    "feedback": deepcopy(self.state["qa_director"]["feedback"]),
                    "history": history, "history_is_not_evidence": True,
                    "question_rules": config["question_rules"], "answer_rules": config["answer_rules"],
                    "requirement": self.recipe.get("brief", ""),
                    "targets": list(stages), **self._natural_expression_guidance(),
                    **self._dialogue_style_context_guidance()}
            if self.recipe.get("document_branch"):
                attempted = self.state.get("production", {}).get("attempted", 0)
                self.question_scenario.enrich(data, attempted + offset)
            if self.recipe.get("qa_batch_phase_version") == 1:
                data.update(request_phase="batch_design", planning_mode=config.get("planning_mode", "balanced"),
                    history_role="completed_independent_examples_for_coverage_and_deduplication",
                    history_is_current_dialogue=False)
            if any(name in config for name in ("learning_goal", "user_languages")):
                for index, candidate in enumerate(data["candidates"]):
                    controls = _candidate_controls(config, language_offset + index, candidate.get("human_design"),
                        recipe=self.recipe, candidate=candidate)
                    candidate.update(controls)
                    if controls.get("learning_goal") == "knowledge_application":
                        candidate["assigned_type"] = "closed_book"
                    elif controls.get("learning_goal") == "document_reading" and not adaptive:
                        weights = {kind: weight if kind != "closed_book" else 0
                                   for kind, weight in config["type_weights"].items()}
                        if not sum(weights.values()):
                            raise ValueError("qa_director_learning_goal_weights_conflict")
                        candidate["assigned_type"] = allocate_qa_types(1, weights, offset=design_offset + index)[0]
                data["assigned_types"] = [candidate["assigned_type"] for candidate in data["candidates"]]
                data.update({name: deepcopy(config[name]) for name in ("learning_goal", "learning_goal_mix", "user_languages") if name in config})
                data["automatic_controls_preserve_fixed_human_input"] = True
            if runtime:
                data["knowledge_agent_memory"] = self._knowledge_memory(runtime[1]["knowledge_id"])
            elif self.recipe.get("qa_agent_memory_version") == 1:
                from lib.infrastructure.qa_agent_memory import build_agent_memory
                data["agent_memory"] = build_agent_memory(local_history, published_history, stages,
                    history=history, feedback=data["feedback"], candidates=data["candidates"],
                    include_expression=self.natural_expressions(),
                    **({"expression_version": 2} if self.participant_utterances() else {}))
            elif self.natural_expressions():
                # Explicit opt-in without agent memory still uses indexed,
                # bounded accepted coverage rather than scanning old bodies.
                data["expression_coverage"] = {label: {stage: store.dimension_coverage(
                    namespace=stage, limit=8, include_expression=True,
                    **({"expression_version": 2} if self.participant_utterances() else {})) for stage in stages}
                    for label, store in (("current_run", local_history), ("published", published_history))}
            if self.recipe.get("source_line_protocol_version") == 1:
                data["source_line_protocol_version"] = 1
                if self.recipe.get("director_line_selection_version") == 1 and all(
                        c["kind"] == "document" and c.get("source_context_pack")
                        for c in data["candidates"]):
                    data["director_line_selection_version"] = 1
            if self.recipe.get("open_dialogue_routing_version") is not None:
                for candidate in data["candidates"]:
                    source = guided_by_id[candidate["id"]]
                    candidate["question_routing"] = open_dialogue_question_route(self.recipe, source)
                    candidate["question_separation"] = self.separated_questions(source)
                choices = {candidate["question_separation"] for candidate in data["candidates"]}
                data["question_separation"] = choices.pop() if len(choices) == 1 else "per_candidate"
            elif self.separated_questions():
                data["question_separation"] = True
            if config.get("scene_lexicon", {}).get("probability"):
                for candidate in data["candidates"]:
                    if candidate.get("assigned_type") == "closed_book" and candidate.get("generation_variant"):
                        # Keep the visit identity, not a forced task type such as troubleshooting.
                        candidate["generation_variant"] = {
                            name: value for name, value in candidate["generation_variant"].items()
                            if name not in {"focus", "instruction"}}
                if self.recipe.get("document_branch"):
                    data["requirement"] += (
                        "\n独立用户只看到 question_brief。把来访者自己知道的处境和想问的具体对象"
                        "自然融入简报，留给本人决定怎么开口。原文和解读留给回答者。")
            if adaptive:
                data.update(request_phase="batch_design", planning_mode="adaptive",
                    evidence_modes=(list(learning_goal_types(config["learning_goal"]))
                                    if "learning_goal" in config and not any(candidate.get("preserve_human_input")
                                        for candidate in data["candidates"]) else list(config["type_weights"])),
                    type_weights_are_not_quotas=True)
            lead = getattr(self, "production_lead", None)
            if lead and lead.policy.get("goal"):
                if not runtime and (goal := lead.plan_context(data)):
                    data["goal_plan"] = goal
                    if lead.policy["goal"]["version"] == 2:
                        data.pop("natural_expression_guidance", None)
                        if adaptive:
                            goal["optional_skip"] = {"fields": ["index", "skip_reason"],
                                                     "skip_reason": list(DIRECTOR_SKIP_REASONS)}
                else:
                    data["production_context"] = lead.goal_context()
            binding = self.recipe.get("node_models", {}).get("director", {}).get("generation", {})
            context_limit = binding.get("context_window_tokens", DEFAULT_CONTEXT_WINDOW_TOKENS)
            output_limit = binding.get("max_output_tokens", DEFAULT_MAX_OUTPUT_TOKENS)
            from lib.infrastructure.workflow_agent_experience import experience_system
            experience = experience_system(self.recipe, "workflow.qa_director",
                goal_plan=bool(data.get("goal_plan") and lead.policy["goal"]["version"] == 2))
            system = self.recipe["node_prompt_system"] + "\n" + self.prompt_text("workflow.qa_director") + experience
            if data.get("goal_plan"):
                system = lead.policy["goal"]["director"] + experience
            available = context_limit - output_limit - len(system.encode("utf-8")) - 512
            if self.recipe.get("source_context_pack_version") == 1 and any(
                    candidate.get("source_context_pack") for candidate in data["candidates"]):
                from lib.infrastructure.model_context_prefix import (
                    serialize_context_request, split_context_request, NODE_RULE_HEADER,
                )
                instruction = None
                if human.get("enabled"):
                    instruction = HUMAN_DIRECTOR_INSTRUCTION + (
                        HUMAN_REVISION_INSTRUCTION if any("revision_context" in seed for seed in human["seeds"]) else "")
                if self.recipe.get("source_memory_protocol_version") in {1, 2}:
                    from lib.infrastructure.source_memory_messages import source_memory_messages
                    # Match ask() and ChatClient's real text preflight. Tool
                    # receipts, arguments and the source-memory header all
                    # consume context; a JSON-pack estimate omits those bytes.
                    memory_system = (self.recipe["node_prompt_system"] + NODE_RULE_HEADER
                                     + "\n" + self.prompt_text("workflow.qa_director") + experience)
                    if data.get("goal_plan"):
                        memory_system = NODE_RULE_HEADER + "\n" + system
                    available = context_limit - output_limit - 2048 - 512
                    def request_size():
                        messages = source_memory_messages(memory_system,
                            split_context_request(self.path, data, instruction=instruction,
                                protocol_version=self.recipe["source_memory_protocol_version"]))
                        size = sum(len(message.get("content", "").encode("utf-8")) for message in messages)
                        size += sum(len(json.dumps(message["tool_calls"], ensure_ascii=False).encode("utf-8"))
                                    for message in messages if message.get("tool_calls"))
                        return size + (1024 if any(message.get("role") == "tool" for message in messages) else 0)
                else:
                    # Preserve immutable requests from before source memory.
                    available -= 2048 + len(NODE_RULE_HEADER.encode("utf-8"))
                    def request_size():
                        return len(serialize_context_request(self.path, data, instruction=instruction).encode("utf-8"))
                while data["history"] and request_size() > available:
                    data["history"].pop()
                if data.get("agent_memory"):
                    from lib.infrastructure.qa_agent_memory import compact_agent_memory
                    while request_size() > available and compact_agent_memory(data["agent_memory"]):
                        pass
                if self.natural_expressions() and data.get("natural_expression_guidance"):
                    from lib.domain.dialogue_expression import compact_expression_guide
                    while request_size() > available and compact_expression_guide(data["natural_expression_guidance"]):
                        pass
                if request_size() > available:
                    if len(batch) > 1:
                        raise DirectorBatchTooLarge("qa_director_batch_context_too_large")
                    raise ValueError("qa_director_context_too_small")
                return data
            if self.recipe.get("qa_agent_memory_version") == 1:
                from lib.infrastructure.qa_agent_memory import compact_agent_memory
                while data["history"] and len(canonical(data).encode("utf-8")) > available:
                    data["history"].pop()
                while len(canonical(data).encode("utf-8")) > available and compact_agent_memory(data["agent_memory"]):
                    pass
                if self.natural_expressions() and data.get("natural_expression_guidance"):
                    from lib.domain.dialogue_expression import compact_expression_guide
                    while (len(canonical(data).encode("utf-8")) > available
                           and compact_expression_guide(data["natural_expression_guidance"])):
                        pass
                if len(canonical(data).encode("utf-8")) > available:
                    if len(batch) > 1:
                        raise DirectorBatchTooLarge("qa_director_batch_context_too_large")
                    raise ValueError("qa_director_context_too_small")
                return data
            original = [candidate["teacher_evidence"] for candidate in data["candidates"]]
            for candidate in data["candidates"]:
                candidate["teacher_evidence"] = ""
            while data["history"] and len(canonical(data).encode("utf-8")) + 128 * len(guided) > available:
                data["history"].pop()
            source_budget = available - len(canonical(data).encode("utf-8"))
            if source_budget < 128 * len(guided):
                raise ValueError("qa_director_context_too_small")
            per_source = source_budget // len(guided)
            for candidate, text in zip(data["candidates"], original):
                # Leave headroom for JSON control-character escaping and UTF-8.
                clipped = text.encode("utf-8")[:max(64, per_source - 32)].decode("utf-8", errors="ignore")
                candidate["teacher_evidence"] = clipped
            while len(canonical(data).encode("utf-8")) > available:
                longest = max(data["candidates"], key=lambda item: len(item["teacher_evidence"]))
                if len(longest["teacher_evidence"]) < 64:
                    raise ValueError("qa_director_context_too_small")
                longest["teacher_evidence"] = longest["teacher_evidence"][:len(longest["teacher_evidence"]) // 2]
            return data
        inputs = None
        def plan():
            production = adaptive or bool(inputs.get("goal_plan")) or (
                self.recipe.get("version", 0) >= 12 and self.recipe.get("production") is not None)
            repair_feedback = None
            for attempt in range(3 if production else 1):
                call_key = [*key, "plan"] if attempt == 0 else [*key, "plan", attempt]
                data = inputs if repair_feedback is None else {**inputs, "plan_repair": repair_feedback}
                try:
                    options = ({"instruction": HUMAN_DIRECTOR_INSTRUCTION +
                               (HUMAN_REVISION_INSTRUCTION if any("revision_context" in seed for seed in human["seeds"]) else "")}
                               if human.get("enabled") else {})
                    response = (self.knowledge_agent_plan(call_key, data, runtime, **options) if runtime else
                                self.ask(call_key, "generation", "workflow.qa_director", data,
                                         allow_reasoning_fallback=False, **options))
                except ModelJSONError:
                    if not production:
                        raise
                    response = None
                validated_plan = False
                evidence_context = None
                try:
                    tasks = response.get("tasks") if isinstance(response, dict) else None
                    if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
                        raise ValueError("invalid_qa_director_batch")
                    if (inputs.get("goal_plan") and len(guided) == 1 and len(tasks) > 1
                            and inputs.get("targets") == ["multiturn"]):
                        from lib.contexts.workflows.domain.production_goal import plan_goal_dialogue
                        candidate, = inputs["candidates"]
                        tasks = [plan_goal_dialogue(tasks, candidate, self._director_evidence_materials(candidate),
                                                    self.recipe["conversation_turns"])]
                    elif len(tasks) != len(guided):
                        raise ValueError("invalid_qa_director_batch")
                    elif inputs.get("goal_plan"):
                        from lib.contexts.workflows.domain.production_goal import assign_goal_task
                        tasks = [assign_goal_task(task, i, candidate, self._director_evidence_materials(candidate),
                                                  allow_skip=adaptive,
                                                  reading_evidence=self.recipe["production_lead"]["goal"].get("reading_evidence") == 1)
                                 for i, (task, candidate) in enumerate(zip(tasks, inputs["candidates"]), 1)]
                    elif inputs.get("director_line_selection_version") == 1:
                        # Compact batches are positional. Never guess a candidate
                        # from an excerpt or a nearly matching identifier.
                        tasks = [bind_director_selection(task, i, candidate, self._director_evidence_materials(candidate))
                                 for i, (task, candidate) in enumerate(zip(tasks, inputs["candidates"]), 1)]
                    # A malformed (unhashable) id is output invalidity too.
                    if any(not isinstance(task.get("id"), str) for task in tasks):
                        raise ValueError("qa_director_batch_id_mismatch")
                    by_id = {task["id"]: task for task in tasks}
                    if len(by_id) != len(guided) or set(by_id) != {unit["id"] for unit in guided}:
                        raise ValueError("qa_director_batch_id_mismatch")
                    contracts = {}
                    for candidate in inputs["candidates"]:
                        task = by_id[candidate["id"]]
                        if adaptive and "skip_reason" in task:
                            contracts[candidate["id"]] = validate_director_skip(task, candidate["id"])
                            continue
                        if adaptive and "dialogue_design" not in task:
                            raise ValueError("qa_director_dialogue_design_required")
                        if config.get("scene_lexicon", {}).get("probability") and candidate.get("question_separation"):
                            from lib.domain.workflow_qa_director import normalize_simulated_user_plan
                            task = normalize_simulated_user_plan(task)
                        task, context_selection = self._director_style_selection(task)
                        if (self.recipe.get("source_line_protocol_version") == 1
                                and candidate.get("kind") == "document"
                                and candidate.get("source_context_pack")
                                and "source_line_ranges" not in task
                                and "workflow.qa_director" not in self.recipe.get("node_prompts", {}).get("director", {})):
                            # New default planners must actually select the
                            # blocks that their SFT workers will receive.
                            # Literal custom prompts retain their old contract.
                            raise ValueError("source_line_ranges_required")
                        if candidate.get("preserve_human_input"):
                            # A model's label cannot change or translate fixed
                            # human input. Keep its existing visibility choice.
                            task = {name: value for name, value in task.items()
                                    if name not in {"learning_goal", "user_language"}}
                            if isinstance(task.get("question_brief"), dict):
                                task["question_brief"] = {name: value for name, value in task["question_brief"].items()
                                                          if name != "user_language"}
                        controls = _task_controls(candidate)
                        if lead := getattr(self, "production_lead", None):
                            task = lead.bind_visibility(candidate, task)
                        source_text = self._director_evidence_text(candidate)
                        evidence_context = (candidate, task, source_text)
                        contracts[candidate["id"]] = validate_director_task(
                            task, expected_type=candidate["assigned_type"],
                            source_text=source_text,
                            expected_id=candidate["id"],
                            source_materials=self._director_evidence_materials(candidate),
                            question_brief_protocol_version=brief_version,
                            **self._dialogue_style_context_options(), **controls)
                        if candidate.get("learning_goal_routing") is not None:
                            contracts[candidate["id"]]["learning_goal_routing"] = deepcopy(candidate["learning_goal_routing"])
                        if candidate.get("visual_source") and task["qa_type"] != "closed_book":
                            contract = contracts[candidate["id"]]
                            contract["visual_images"] = list(guided_by_id[candidate["id"]]["images"])
                            contract["question"] = contract["question"].removeprefix("<image>").lstrip()
                        if context_selection is not None:
                            contracts[candidate["id"]]["dialogue_context_selection"] = context_selection
                        if (self.separated_questions(guided_by_id[candidate["id"]]) and task["qa_type"] == "closed_book"
                                and not candidate.get("preserve_human_input")):
                            self._question_brief_boundary(candidate, contracts[candidate["id"]], task.get("question_brief"))
                        if candidate.get("human_design"):
                            contracts[candidate["id"]]["human_design"] = deepcopy(candidate["human_design"])
                    validated_plan = True
                    if runtime:
                        self.commit_knowledge_plan(call_key)
                    return contracts
                except ValueError as error:
                    if brief_version == 2 and (validated_plan or str(error) not in _PLAN_VALIDATION_CODES
                                              and not isinstance(error, _QuestionDispatchValidationError)):
                        raise
                    if runtime and (self.recipe.get("knowledge_agent_finalization_version") == 1
                                    or self.recipe.get("qa_dialogue_agent_version") == 1):
                        self.invalidate_knowledge_plan(call_key)
                    else:
                        self._invalidate_director_call(call_key)
                    if not production:
                        raise
                    # Fixed feedback explains the contract without echoing the
                    # rejected model response, provider text or source excerpts.
                    repair_feedback = {
                        "code": "qa_director_contract_validation_failed",
                        "instruction": "返回与 candidates 数量及 id 完全一致的 tasks；balanced 保持分配题型，"
                            "adaptive 选择依据合适的类型并附 dialogue_design，或明确 skip_reason。"
                            "字段与类型须符合模板，visible_context 和 evidence_quotes 必须逐字来自对应"
                            " teacher_evidence；无线索题的 visible_context 必须为空。不得新增资料或引用历史为事实。",
                        "attempt": attempt + 1,
                    }
                    if self.recipe.get("qa_agent_memory_version") == 1:
                        validation_code = _plan_validation_code(error)
                        # Older templates did not identify this code. Keep
                        # their immutable repair/checkpoint input unchanged.
                        if validation_code == "invalid_dialogue_design" and not _typed_director_repair(self.recipe):
                            validation_code = "qa_director_contract_validation_failed"
                        repair_feedback["validation_code"] = validation_code
                    if brief_version == 2 and isinstance(error, (QuestionBriefValidationError, _QuestionDispatchValidationError)):
                        repair_feedback["validation_code"] = str(error)
                        repair_feedback["validation"] = deepcopy(error.feedback)
                    compact = inputs.get("director_line_selection_version") == 1
                    if compact:
                        repair_feedback["instruction"] = (
                            "按候选顺序逐项返回同一批index。有效任务的selections须为非空数组，"
                            "每项为[本候选包内的material_index,起行,止行]，均为从1起的整数，不越界、不重复、不重叠。"
                            "程序提取原文并绑定编号。只写问题和设计字段，不输出原文、引文或长编号。"
                            "balanced保持assigned_type，adaptive有效任务须含dialogue_design，也可明确skip_reason。")
                    if str(error) == "invalid_dialogue_design" and _typed_director_repair(self.recipe):
                        repair_feedback["instruction"] += _DIALOGUE_DESIGN_REPAIR
                    if str(error) == "invalid_dialogue_context_types" and self._dialogue_style_context_options():
                        repair_feedback["instruction"] += (
                            "dialogue_contexts须为不重复的数组，只能含direct、narrative、exploratory、"
                            "iterative、emotional；没有需要选择的类别时返回[]，common由程序处理。"
                            "只按本轮用户表达与交流方式选择，不按主题或行业分类。")
                    if (evidence_context is not None
                            and _typed_director_repair(self.recipe, minimum=(1, 13, 0))
                            and str(error) in {"invalid_qa_director_task", "invalid_qa_director_evidence",
                                               "qa_director_evidence_not_in_source"}):
                        candidate, task, source_text = evidence_context
                        quotes = task.get("evidence_quotes")
                        issue = ("missing" if "evidence_quotes" not in task else
                                 "empty" if quotes == [] else
                                 "not_verbatim" if str(error) == "qa_director_evidence_not_in_source" else
                                 "invalid_type_or_items" if str(error) == "invalid_qa_director_evidence" else None)
                        if issue is not None and source_text is not None:
                            repair_feedback["validation"] = {
                                "field": "evidence_quotes", "candidate_id": candidate["id"], "issue": issue,
                                "minimum_items": 2 if task.get("qa_type") == "multi_source" else 1,
                                "source_available": bool(source_text.strip()),
                                "source_kind": candidate.get("kind", "brief"),
                            }
                            if not compact:
                                repair_feedback["instruction"] += (
                                    "evidence_quotes是必填的非空字符串数组，不能省略、填null或空数组。"
                                    "有源文本时至少摘录一条该候选中的逐字片段；不能改写、翻译或引用外部知识，"
                                    "multi_source至少两条不同片段。closed_book仅visible_context为空，私有evidence_quotes仍须提供。"
                                    "kind=brief时可摘录明确目标、限制或场景条件作为任务依据，不表示这些内容已被事实认证。"
                                    "不要补造事实来满足引用；adaptive下确实没有可用依据时才使用skip_reason。")
                    if not compact and self.recipe.get("source_line_protocol_version") == 1:
                        repair_feedback["instruction"] += (
                            "编号资料的 source_line_ranges 只能引用该包 material_id 和实际1-based行号；"
                            "范围包含完整事实及条件，不把辅助行号写入问题、答案或逐字引用。")
                    if any(self.separated_questions(unit) for unit in guided):
                        repair_feedback["instruction"] += (
                            "closed_book须提供question_brief宽泛主题与交往目标，不含原文、摘要、参考问答或标识。")
                    if compact and any(name in config for name in ("learning_goal", "user_languages")):
                        repair_feedback["instruction"] += (
                            "按候选的用途和语言设计。知识应用只能closed_book，阅读任务必须给读者可见选区。")
                    elif any(name in config for name in ("learning_goal", "user_languages")):
                        repair_feedback["instruction"] += (
                            "逐候选遵守assigned_type、learning_goal和user_language；knowledge_application只能closed_book且visible_context为空，"
                            "可直接应用私有教师知识回答，不把无线索等同于证据不足；document_reading保留用户可见原文且不能closed_book。"
                            "同一对话保持指定用户语言，不自动翻译或改写preserve_human_input=true的人工问题与上下文。")
                    if inputs.get("goal_plan"):
                        repair_feedback = {"validation_code": _plan_validation_code(error), "attempt": attempt + 1}
                    self.event("director_plan_repair", attempt=attempt + 1,
                        **({"validation_code": repair_feedback["validation_code"]}
                           if "validation_code" in repair_feedback else {}),
                               reason="qa_director_contract_validation_failed")
            raise DirectorPlanError()
        try:
            # A second job on the same knowledge must observe the first
            # completed turn before freezing its request. Other agents remain
            # independent and model admission still controls actual API calls.
            with self.knowledge_planning_lock(runtime) if runtime else nullcontext():
                inputs = self.checkpoint([*key, "inputs"], snapshot)
                contracts = self.checkpoint([*key, "contracts"], plan)
        except DirectorPlanError:
            # Preserve unrelated batches and recorded conversations. No worker
            # may silently fall back to unguided generation for this batch.
            metrics = self.state["stages"]["director"]
            metrics["done"] += len(guided)
            metrics["outputs"] += len(guided)
            metrics["quarantined"] += len(guided)
            metrics["batches_done"] += 1
            feedback = self.state["qa_director"]["feedback"]
            feedback[DirectorPlanError.code] = feedback.get(DirectorPlanError.code, 0) + len(guided)
            self.event("director_batch_quarantined", reason=DirectorPlanError.code, count=len(guided))
            return [unit if unit["kind"] == "conversation" else
                    {**unit, "director_plan_failure": DirectorPlanError.code} for unit in batch]
        result = []
        preserved_human = {candidate["id"] for candidate in inputs["candidates"]
                           if candidate.get("preserve_human_input")}
        for unit in batch:
            if unit["kind"] == "conversation":
                result.append(unit)
                continue
            contract = contracts[unit["id"]]
            if "skip_reason" in contract:
                result.append({**unit, "director_skip_reason": contract["skip_reason"],
                               "director_skip_guidance": contract.get("guidance", "")})
                feedback = self.state["qa_director"]["feedback"]
                feedback[contract["skip_reason"]] = feedback.get(contract["skip_reason"], 0) + 1
                self.state["qa_director"]["skipped"] = self.state["qa_director"].get("skipped", 0) + 1
                continue
            if (self.separated_questions(unit) and contract["qa_type"] == "closed_book"
                    and unit["id"] not in preserved_human):
                try:
                    contract = self.checkpoint([*key, "question_dispatch", unit["id"], _digest(contract)],
                        lambda: self._closed_book_question(unit, contract, key=[*key, unit["id"]]))
                except ValueError as error:
                    if brief_version == 2 and not isinstance(error, _QuestionDispatchValidationError):
                        raise
                    if str(error) not in {"invalid_question_brief", "question_brief_contains_private_source",
                            "invalid_question_output", "invalid_question_assessment", "question_not_suitable",
                            "invalid_question_brief_assessment"}:
                        raise
                    result.append({**unit, "director_plan_failure": str(error),
                        "generation_failure_kind": "quality" if str(error) == "question_not_suitable" else "invalid_output"})
                    self.state["qa_director"]["feedback"][str(error)] = self.state["qa_director"]["feedback"].get(str(error), 0) + 1
                    continue
            if unit.get("images") and self.recipe.get("visual_sft_version") == 1 and contract["qa_type"] == "closed_book":
                # Explicit knowledge-only tasks keep their closed-book boundary.
                unit = {k: v for k, v in unit.items() if k != "images"}
            result.append({**unit, "qa_contract": contract,
                           **({"question_routing": route} if (route := open_dialogue_question_route(self.recipe, unit)) else {}),
                           "family_id": _digest([unit["source_id"], contract["question"]]),
                           "parent_id": unit.get("generation_variant", {}).get("source_unit_id", unit["id"]),
                           "director_batch": offset // config["batch_size"]})
            if contract.get("learning_goal_routing") is not None:
                self.event("qa_learning_goal_routed", unit_id=unit["id"],
                    learning_goal=contract["learning_goal"],
                    selected_learning_goal=contract["learning_goal_routing"]["selected_learning_goal"],
                    reason=contract["learning_goal_routing"]["reason"])
            self.state["qa_director"]["coverage"][contract["qa_type"]]["planned"] += 1
            self.state["qa_director"]["coverage"][contract["qa_type"]]["assigned"] += len(stages)
            if contract.get("user_language"):
                language_coverage = self.state["qa_director"].setdefault("user_language_coverage", {})
                counts = language_coverage.setdefault(contract["user_language"], {"planned": 0, "assigned": 0, "accepted": 0, "rejected": 0})
                counts["planned"] += 1
                counts["assigned"] += len(stages)
            if unit["id"] in preserved_human:
                self.event("human_learning_controls_preserved", unit_id=unit["id"], automatic_controls_applied=False)
        metrics = self.state["stages"]["director"]
        metrics["done"] += len(guided)
        metrics["outputs"] += len(guided)
        skipped = sum(bool(unit.get("director_skip_reason") or unit.get("director_plan_failure")) for unit in result)
        metrics["eligible"] += len(guided) - skipped
        metrics["quarantined"] += skipped
        metrics["batches_done"] += 1
        self.state["qa_director"]["batches_planned"] += 1
        self.save()
        return result

    def _director_evidence_text(self, candidate):
        if self.recipe.get("source_context_pack_version") == 1 and candidate.get("source_context_pack"):
            from lib.infrastructure.workflow_source_context import pack_evidence_text
            return pack_evidence_text(candidate, self.path)
        return candidate["teacher_evidence"]

    def _director_evidence_materials(self, candidate):
        if (self.recipe.get("source_line_protocol_version") == 1
                and candidate.get("source_context_pack")):
            from lib.infrastructure.workflow_source_context import load_context_pack
            return load_context_pack(self.path, candidate["source_context_pack"])["materials"]
        return None

    def _directed_worker_batch(self, stage, batch, offset, handle, local_history, published_history,
                               *, sft_openings=None):
        """Workers may finish out of order; acceptance and dedup commit in order."""
        from lib.contexts.workflows.contracts import attach_node_control_text
        self.activate_directed_stage(stage)
        self._abort.clear()
        metrics = self.state["stages"][stage]
        self.event("stage_batch_started", batch=metrics["batches_done"] + 1)
        action = getattr(self, stage)
        registered, duplicates = {}, {}
        for index, unit in enumerate(batch):
            if not unit.get("qa_contract") or self.qa_actual_only(stage):
                continue
            c = unit["qa_contract"]
            identity = (learner_task_identity(c["question"], c["visible_context"]) if self.qa_core_dedup(stage)
                        else contract_identity(c["question"], c["visible_context"], c["answer_policy"], c["qa_type"],
                                               dialogue_design=self.qa_identity_design(c)))
            if identity in registered:
                duplicates[index] = registered[identity]
            else:
                registered[identity] = unit["id"]
        def process(index, unit):
            self.check_cancel()
            item_key = ["item", index, _digest(unit)]
            opening = None
            adaptive = self.recipe.get("adaptive_sft_version") == 1
            if sft_openings is not None and adaptive and (unit.get("kind") == "conversation"
                    or not unit.get("qa_contract") or not any(row.get("status") == "eligible"
                        for row in sft_openings[index - offset])):
                # Imported history and failed openings have no synthetic continuation.
                return [], False
            if sft_openings is not None and (adaptive or unit.get("kind") == "document") and unit.get("qa_contract"):
                opening = sft_openings[index - offset]
                # The old adaptive route rejected revised IDs before asking
                # for a follow-up. Bypass only those failed continuation keys.
                revised = (adaptive and len(opening) == 1 and opening[0].get("id") != unit["id"]
                           and opening[0].get("semantic_status") == "revised_unreviewed")
                item_key.extend(["sft_revised_opening_v2" if revised else "sft_opening_v1", _digest(opening)])
            has_checkpoint = getattr(self, "checkpoint_has", None)
            cached = (has_checkpoint(item_key, stage=stage) if callable(has_checkpoint) else
                      (self.path / "checkpoints" / stage / f"{_digest(item_key)}.json").exists())
            def generate():
                if unit.get("director_plan_failure"):
                    return [{**self.rejected(unit, unit["director_plan_failure"]),
                             **({"generation_failure_kind": unit["generation_failure_kind"]}
                                if unit.get("generation_failure_kind") else {})}]
                if unit.get("director_skip_reason"):
                    return [{**self.rejected(unit, unit["director_skip_reason"]),
                             "director_skip_guidance": unit.get("director_skip_guidance", "")}]
                if self.recipe.get("knowledge_agent_context_version") == 1:
                    duplicate = self.checkpoint(["knowledge_agent_claim", stage, index, _digest(unit)],
                                               lambda: self.claim_knowledge_task(unit, stage))
                    if duplicate:
                        return [{**self.rejected(unit, "duplicate_knowledge_agent_task"),
                                 "qa_contract": unit["qa_contract"], "duplicate_of": duplicate["id"]}]
                if unit.get("qa_contract") and not self.qa_actual_only(stage):
                    c = unit["qa_contract"]
                    def dispatch():
                        if index - offset in duplicates:
                            return {"reason": "duplicate_qa_contract_in_batch", "duplicate_of": duplicates[index - offset]}
                        duplicate = local_history.duplicate(c["question"], visible_context=c["visible_context"],
                            answer_policy=c["answer_policy"], qa_type=c["qa_type"], namespace=stage,
                            dialogue_design=self.qa_identity_design(c),
                            learner_task_dedup=self.qa_core_dedup(stage),
                            exclude_id=self.state["id"] + ":" + unit["id"])
                        if duplicate:
                            return {"reason": "duplicate_qa_contract", "duplicate_of": duplicate["id"]}
                        duplicate = published_history.duplicate(c["question"], visible_context=c["visible_context"],
                            answer_policy=c["answer_policy"], qa_type=c["qa_type"], namespace=stage,
                            dialogue_design=self.qa_identity_design(c),
                            learner_task_dedup=self.qa_core_dedup(stage))
                        if (duplicate and duplicate.get("run_id") != self.state["id"]
                                and not self.human_revision_duplicate_allowed(c, duplicate)):
                            return {"reason": "duplicate_qa_contract", "duplicate_of": duplicate["id"]}
                        return {"reason": None}
                    decision = self.checkpoint(["qa_dispatch", index, _digest(unit)], dispatch)
                    if decision["reason"]:
                        return [{**self.rejected(unit, decision["reason"]), "qa_contract": c,
                                 "family_id": unit["family_id"], "duplicate_of": decision["duplicate_of"]}]
                run_safely = getattr(self, "run_item_safely", None)
                generate_item = action
                if opening is not None:
                    from functools import partial
                    from lib.bootstrap.dialogue_generation import dialogue_generation
                    generate_item = partial(dialogue_generation(self).execute, opening=opening)
                return run_safely(stage, unit, generate_item) if callable(run_safely) else generate_item(unit)
            return self.checkpoint(item_key, generate), cached

        lead = getattr(self, "production_lead", None)
        ordered = {}

        def generate_group(indices, executor):
            futures = {executor.submit(process, offset + index, batch[index]): index for index in indices}
            try:
                for future in as_completed(futures):
                    ordered[futures[future]] = future.result()
            except BaseException:
                self._abort.set()
                for future in futures:
                    future.cancel()
                raise
            pending = []
            for index in indices:
                unit = batch[index]
                rows, cached = ordered[index]
                metrics["cached"] += int(cached)
                for row in rows:
                    historical = self.qa_history_row(row, stage)
                    if historical is not None and not local_history.add(historical, namespace=stage,
                                                                      learner_task_dedup=self.qa_core_dedup(stage)):
                        row = {**self.rejected(unit, "duplicate_qa_contract"),
                               "qa_contract": unit["qa_contract"], "family_id": unit["family_id"]}
                    pending.append(attach_node_control_text(row, stage, self.recipe))
            # Reviews switch the shared runtime stage only after all authors have finished.
            return lead.supervise(stage, pending, executor) if lead else pending

        groups = lead.author_groups(stage, batch) if lead else (range(len(batch)),)
        completed = []
        with ThreadPoolExecutor(max_workers=self.recipe.get("concurrency", 1)) as executor:
            for indices in groups:
                completed.extend(generate_group(indices, executor))
        results = iter(completed)
        for index, unit in enumerate(batch):
            for _ in ordered[index][0]:
                row = next(results)
                metrics["outputs"] += 1
                metrics["eligible"] += int(row["status"] == "eligible")
                metrics["quarantined"] += int(row["status"] == "quarantined")
                if row.get("qa_contract"):
                    qa_type = row["qa_contract"]["qa_type"]
                    self.state["qa_director"]["coverage"][qa_type][
                        "accepted" if row["status"] == "eligible" else "rejected"] += 1
                    if row.get("reason"):
                        feedback = self.state["qa_director"]["feedback"]
                        feedback[row["reason"]] = feedback.get(row["reason"], 0) + 1
                    if language := row["qa_contract"].get("user_language"):
                        counts = self.state["qa_director"].setdefault("user_language_coverage", {}).setdefault(
                            language, {"planned": 0, "assigned": 0, "accepted": 0, "rejected": 0})
                        counts["accepted" if row["status"] == "eligible" else "rejected"] += 1
                if self.recipe.get("knowledge_agent_context_version") == 1:
                    self.record_knowledge_outcome(unit, row, stage)
                handle.write(canonical(row) + "\n")
            metrics["done"] += 1
        handle.flush()
        metrics["batches_done"] += 1
        self.save()
        if stage == "sft" and (self.recipe.get("adaptive_sft_version") == 1 or
                (self.recipe.get("production_lead") or {}).get("goal", {}).get("sft_followup_version") == 1):
            # Preserve positions even for rejected inputs and recorded conversations.
            by_unit = iter(completed)
            return [list(islice(by_unit, len(ordered[i][0]))) for i in range(len(batch))]

    def directed_generation(self, units, *, needs_sft, needs_multiturn):
        config = validate_qa_director(self.recipe.get("qa_director"))
        visual = self.recipe.get("visual_sft_version") == 1
        if human := config.get("human_augmentation"):
            binding = self.recipe.get("node_models", {}).get("director", {}).get("generation", {})
            from lib.infrastructure.workflow_agent_experience import experience_system
            system = (self.recipe["node_prompt_system"] + "\n" + self.prompt_text("workflow.qa_director", stage="director")
                      + experience_system(self.recipe, "workflow.qa_director"))
            available = (binding.get("context_window_tokens", DEFAULT_CONTEXT_WINDOW_TOKENS)
                         - binding.get("max_output_tokens", DEFAULT_MAX_OUTPUT_TOKENS)
                         - len(system.encode("utf-8")) - len(HUMAN_DIRECTOR_INSTRUCTION.encode("utf-8")) - 4096)
            largest = max(len(canonical(human_design(human, index, validated=True)).encode("utf-8"))
                          for index in range(len(human["seeds"]))) + 2048
            if available < largest:
                raise ValueError("human_augmentation_context_too_small")
            config["batch_size"] = min(config["batch_size"], max(1, available // largest))
        stages = [stage for stage, active in (("sft", needs_sft), ("multiturn", needs_multiturn)) if active]
        directory = self.path / "stage-results"
        directory.mkdir(exist_ok=True)
        guided_count, guided_batches, previous_batch = 0, 0, -1
        for index, unit in enumerate(units):
            self._require_clean_director_evidence(unit)
            if unit["kind"] != "conversation":
                guided_count += 1
                current_batch = index // config["batch_size"]
                if current_batch != previous_batch:
                    guided_batches += 1
                    previous_batch = current_batch
        self.state["qa_director"] = {
            "enabled": True, "batches_planned": 0, "batch_size": config["batch_size"],
            "planning_mode": config.get("planning_mode", "balanced"), "skipped": 0,
            "history_limit": config["history_limit"], "coverage": {
                qa_type: {"planned": 0, "assigned": 0, "accepted": 0, "rejected": 0} for qa_type in config["type_weights"]},
            "feedback": {}, "recorded_conversations_preserved": len(units) - guided_count,
            "deduplication": ("exact_message_context_type_policy_goal_intent" if config.get("planning_mode") == "adaptive"
                              else "normalized_exact_question_context_type_policy"),
            "history_recall": "bounded_lexical_examples_not_evidence",
            "teacher_evidence_export": "only_explicit_visible_context",
            "acceptance_basis": "generation_quality_and_contract_checks",
            "publication_basis": "final_package_eligible",
            **({"agent_memory": "bounded_deterministic_ledger_projection",
                "deduplication": "exact_learner_task_for_sft_contract_for_multiturn"}
               if self.recipe.get("qa_agent_memory_version") == 1 else {}),
            **({"evidence_source": "qualified_cleaning"} if self.shared_source_cleaning() else {}),
            **({"question_separation": True,
                "question_dispatch": "source_free_questioner_for_closed_book_otherwise_director",
                "answer_dispatch": "source_memory_tool_and_actual_dialogue_roles"}
               if self.separated_questions() else {}),
        }
        if any(key in config for key in ("learning_goal", "user_languages")):
            self.state["qa_director"].update({key: deepcopy(config[key])
                for key in ("learning_goal", "learning_goal_mix", "user_languages") if key in config})
            self.state["qa_director"]["coverage_scope"] = "current_directed_generation_actual_contracts"
            if "user_languages" in config:
                self.state["qa_director"]["user_language_basis"] = "scheduled_request_semantically_reviewed_not_text_inference"
        if config.get("human_augmentation"):
            self.state["qa_director"]["human_augmentation"] = {
                "enabled": True, "seeds": len(config["human_augmentation"]["seeds"]),
                "evidence_kind": "human_provided", "fact_verification": "not_independently_verified",
                "checks": ["question_and_answer_design", "source_consistency", "quality", "deduplication"],
                "identity_sha256": _digest(config["human_augmentation"])}
        for stage, total in [("director", guided_count), *[(stage, len(units)) for stage in stages]]:
            self.state["stages"].setdefault(stage, {"label": "问答指导与调度"})
            self.state["stages"][stage].update(status="running" if stage == "director" else "pending", done=0, total=total, outputs=0,
                eligible=0, quarantined=0, cached=0, batch_size=config["batch_size"],
                concurrency=1 if stage == "director" else self.recipe.get("concurrency", 1),
                batches_done=0, batches_total=(guided_batches if stage == "director" else
                    (total + config["batch_size"] - 1) // config["batch_size"]),
                started_at=_now())
        self.save()
        handles = {}
        iterator = None
        plan_path = directory / ".director.pending"
        try:
            with QAHistory(self.path / "qa-history.sqlite3") as local_history, \
                    QAHistory(self.path.parent.parent / "qa-history.sqlite3") as published_history, \
                    plan_path.open("w", encoding="utf-8") as plans:
                for stage in stages:
                    handles[stage] = (directory / f".{stage}.pending").open("w", encoding="utf-8")
                iterator, offset = iter(units), 0
                pending_batches = deque()
                while True:
                    if not pending_batches:
                        batch = list(islice(iterator, config["batch_size"]))
                        if not batch:
                            break
                        # Keep the configured batch for text and repeated tasks
                        # on one image. Never expose an unrelated page to a plan.
                        if visual:
                            pending_batches.extend(list(group) for _, group in
                                groupby(batch, key=lambda item: item.get("images")))
                            if len(pending_batches) > 1:
                                guided_parts = sum(any(u["kind"] != "conversation" for u in part)
                                                   for part in pending_batches)
                                self.state["stages"]["director"]["batches_total"] += max(0, guided_parts - 1)
                                for stage in stages:
                                    self.state["stages"][stage]["batches_total"] += len(pending_batches) - 1
                        else:
                            pending_batches.append(batch)
                    batch = pending_batches.popleft()
                    self.check_cancel()
                    try:
                        from lib.contexts.workflows.infrastructure.visual_requests import visual_scope
                        images = batch[0].get("images") if visual else None
                        with visual_scope(self, images) if images else nullcontext():
                            planned = self._director_batch_plan(batch, offset, config, local_history, published_history, stages)
                    except DirectorBatchTooLarge:
                        midpoint = len(batch) // 2
                        first, second = batch[:midpoint], batch[midpoint:]
                        pending_batches.appendleft(second)
                        pending_batches.appendleft(first)
                        guided_parts = sum(any(unit["kind"] != "conversation" for unit in part)
                                           for part in (first, second))
                        self.state["stages"]["director"]["batches_total"] += guided_parts - 1
                        for stage in stages:
                            self.state["stages"][stage]["batches_total"] += 1
                        self.event("director_batch_split", source_count=len(batch),
                                   split_sizes=[len(first), len(second)], reason="model_context_window")
                        continue
                    for unit in planned:
                        plans.write(canonical({"id": unit["id"], "source_id": unit["source_id"],
                            "status": "quarantined" if unit.get("director_plan_failure") or unit.get("director_skip_reason") else "ready",
                            **({"reason": unit["director_plan_failure"]} if unit.get("director_plan_failure") else {}),
                            **({"reason": unit["director_skip_reason"],
                                "guidance": unit.get("director_skip_guidance", "")} if unit.get("director_skip_reason") else {}),
                            "qa_contract": unit.get("qa_contract"),
                            "family_id": unit.get("family_id"), "director_batch": unit.get("director_batch"),
                            **({"source_cleaning": unit["source_cleaning"]} if unit.get("source_cleaning") else {}),
                            **({"source_context_pack": unit["source_context_pack"]} if unit.get("source_context_pack") else {}),
                            "route": "recorded_conversation_preserved" if unit["kind"] == "conversation" else
                                [] if unit.get("director_plan_failure") or unit.get("director_skip_reason") else list(stages)}) + "\n")
                    plans.flush()
                    openings = None
                    for stage in stages:
                        openings = self._directed_worker_batch(stage, planned, offset, handles[stage],
                            local_history, published_history, sft_openings=openings)
                    offset += len(batch)
        finally:
            # Future exception tracebacks may retain this frame until cyclic GC.
            # Close the disk iterator now so an immediate Windows resume can
            # atomically replace generation-inputs.jsonl without a sharing error.
            if callable(close_iterator := getattr(iterator, "close", None)):
                close_iterator()
            for handle in handles.values():
                handle.close()
        plan_path.replace(directory / "director.jsonl")
        result = {}
        for stage in stages:
            (directory / f".{stage}.pending").replace(directory / f"{stage}.jsonl")
            metrics = self.state["stages"][stage]
            metrics.update(status="completed", finished_at=_now())
            result[stage] = WorkflowRows(directory / f"{stage}.jsonl", metrics["outputs"])
        self.stage = "director"
        self.state["stages"]["director"].update(status="completed", finished_at=_now())
        self.event("stage_completed", outputs=guided_count)
        return result

    def publish_qa_history(self, destination):
        """Publish only rows that survived all configured downstream filters."""
        if not self.recipe.get("qa_director", {}).get("enabled") and not self.recipe.get("repair_inputs"):
            return
        with QAHistory(self.path.parent.parent / "qa-history.sqlite3") as history:
            for target in ("sft", "multiturn", "dpo", "orpo", "rlaif", "cot"):
                path = destination / f"{target}.records.json"
                if not path.exists():
                    continue
                from lib.infrastructure.json_stream import iter_json_records
                for row in iter_json_records(path):
                    self.check_cancel()
                    if self.recipe.get("knowledge_agent_context_version") == 1:
                        self.record_knowledge_outcome(row, row, target, final=True)
                    record = self.qa_history_row(row, target)
                    if record is not None:
                        namespace = self._qa_publication_namespace(row, target)
                        inserted = history.add(record, namespace=namespace, learner_task_dedup=self.qa_core_dedup(namespace))
                        if not inserted:
                            duplicate = history.duplicate_actual(record.get("actual_input_sha256"), namespace=namespace)
                            if duplicate is None:
                                contract = row["qa_contract"]
                                duplicate = history.duplicate(contract["question"], visible_context=contract["visible_context"],
                                    answer_policy=contract["answer_policy"], qa_type=contract["qa_type"], namespace=namespace,
                                    dialogue_design=self.qa_identity_design(contract), learner_task_dedup=self.qa_core_dedup(namespace))
                            if not (duplicate and self.qa_revision_duplicate_allowed(row, target, duplicate)):
                                raise ValueError("qa_publication_history_conflict")
