"""Coordinate a bounded director window with the usual review checkpoints and model pool."""
from concurrent.futures import wait
from importlib.resources import files
import json
import os

from ..application.compose_reading import reading_workshop
from ..domain.production_lead import can_review_early, freeze_production_lead
from ..domain.production_goal import freeze_goal
from ..domain.reading_calibration import author_edit_example
from ..domain.reading_draft import draft_edit_tool
from ..domain.native_answer_examples import use_corrected_dialogues, use_source_practice
from lib.infrastructure.workflow_store import digest
from lib.prompts.workflow_production_lead import REVIEW_AUTHOR_EXPERIENCE_V1
from lib.prompts.workflow_goal_author import (
    PYTHON_CHECK_V2, READING_ANSWER_RULES_V1, READING_ATTENTION_V3, READING_COMPOSITION_V10, READING_EVIDENCE_FEEDBACK_V4,
    READING_QUOTE_RETRY_V1, READING_RESUBMIT_V6, READING_TOOL_TEXT_V2, READING_WORKSHOP_OPENING_V1, READING_WORKSHOP_V2,
    READING_COMPOSITION_V11, READING_DRAFT_EDIT_V4, READING_DRAFT_TOOL_V1, READING_EDIT_PRACTICE_V1,
    READING_EDIT_TRANSFER_V1, READING_WRITER_V3, READING_WRITER_TOOL_V2,
)
from lib.prompts.workflow_goal_director import GOAL_DIRECTOR_V3, GOAL_DIRECTOR_V4
from lib.prompts.workflow_goal_review import (
    PASSAGE_EDIT_V3, REVIEW_GOAL_V7, REVIEW_GOAL_V9, SOURCE_EDITOR_V3, SOURCE_EDITOR_V4, SOURCE_REVIEW_V1,
    READING_COMPOSITION_REVIEW_V8, READING_EDITOR_LESSON_V2, READING_LINKED_AUTHOR_V2,
    READING_AUTHOR_OBSERVATION_V1, READING_SCOPE_RETURN_V1, READING_WATCH_SUBJECT_V1, SOURCE_WORKING_COPY_V2,
    VERIFY_LEAD_V2, VERIFY_READING_V1,
    CONFIRM_RELATED_QUOTE_V1, reading_review_practice_v6,
    READING_COMPOSITION_REVIEW_V10, READING_DRAFT_REVIEW_V1, READING_EDITOR_LESSON_V4, reading_review_practice_v7,
    graded_reading_editor_v1, reading_investigation_v1,
)


def freeze_preservation_skill(pairs=None):
    """Bind the repair lesson to the new run. Resumes never reopen the skill directory."""
    package = files("lib.prompts").joinpath("preserve-correct-work")
    content = package.joinpath("SKILL.md").read_text(encoding="utf-8")
    if pairs is None:
        pairs = json.loads(package.joinpath("dialogue.json").read_text(encoding="utf-8"))
    body = content.split("---", 2)[2].strip()
    skill = {"version": "preserve-correct-work/2", "body": body, "pairs": pairs, "author": PASSAGE_EDIT_V3}
    return {**skill, "sha256": digest(skill)}


def reading_author_protocol(*, adaptive):
    """Use the same quoting and edit tools to prepare a lesson and to run it."""
    protocol = {
        "author_version": 7, "instruction": READING_COMPOSITION_V10, "tool_text": dict(READING_TOOL_TEXT_V2),
        "inline_quotes": 1, "quote_version": 2, "evidence_context": 1, "segmenter": "pysbd-0.3.4",
        "draft_feedback": READING_EVIDENCE_FEEDBACK_V4,
    }
    if adaptive:
        text = READING_DRAFT_EDIT_V4
        protocol.update(instruction=READING_COMPOSITION_V11, tool_text=dict(READING_DRAFT_TOOL_V1),
                        draft_feedback=text["message"], quote_version=5)
        protocol["draft_editor"] = {"version": 4, "tool": draft_edit_tool(text),
                                    **{key: text[key] for key in ("message", "retry", "uncited", "pending", "verify")}}
    return protocol


def freeze_run_options(recipe, *, objective=None, goal_coaching=None, teacher_python=False, source_editor=False,
                       reading_composition=False, reading_author_trial=None, tuning=None):
    tuning = tuning or {}
    if reading_author_trial is not None and (
            not objective or not reading_composition
            or (recipe.get("qa_director") or {}).get("learning_goal") != "document_reading"):
        raise ValueError("reading_author_trial_requires_document_reading")
    policy = freeze_production_lead(recipe)
    if objective:
        policy["goal"] = {**freeze_goal(objective, goal_coaching), "review": REVIEW_GOAL_V7,
                          "issue_tracking": 1, "calculator": 2,
                          "verify_decision": VERIFY_LEAD_V2,
                          "preservation": freeze_preservation_skill(tuning.get("preservation"))}
        if teacher_python or os.getenv("DATAFORGE_GOAL_PYTHON") == "1":
            policy["goal"].update(teacher_python={"version": 2, "instruction": PYTHON_CHECK_V2},
                                  review=REVIEW_GOAL_V9)
        if (recipe.get("sources") and not recipe.get("open_qa")
                and (goal_coaching or {}).get("author_input") != "question_only"
                and recipe.get("qa_director", {}).get("learning_goal") in
                {"mixed", "knowledge_application", "document_reading"}):
            policy["goal"].update(source_learning=1, director=GOAL_DIRECTOR_V3)
            policy["goal"]["review"] += SOURCE_REVIEW_V1
            use_source_practice(recipe, tuning)
            if ({"sft", "multiturn"}.issubset(recipe["targets"])
                    and recipe.get("multiturn_advisory_review_version") == 1
                    and can_review_early(recipe, "sft", recipe["targets"])
                    and not (recipe["qa_director"].get("human_augmentation") or {}).get("enabled")
                    and not any(key in recipe.get("node_prompts", {}).get(stage, {}) for stage, key in (
                        ("director", "workflow.qa_director"), ("director", "workflow.question_user"),
                        ("multiturn", "workflow.multiturn_user")))):
                # The director owns the opening. Its question model can now
                # speak from the actual conversation rather than another plan.
                policy["goal"]["sft_followup_version"] = 1
                policy["goal"]["followup_excerpt_version"] = 1
        if reading_composition:
            if (not policy["goal"].get("source_learning") or "sft" not in recipe["targets"]
                    or recipe["qa_director"]["learning_goal"] not in {"mixed", "document_reading"}):
                raise ValueError("reading_composition_requires_reading_sft")
            choice = os.environ.get("DATAFORGE_READING_TOOL_CHOICE", "auto").strip().lower()
            if choice not in ("auto", "required"):
                raise ValueError("invalid_reading_tool_choice")
            writer = os.environ.get("DATAFORGE_READING_WRITER", "continue").strip().lower()
            policy["goal"].update(reading_evidence=1, director=GOAL_DIRECTOR_V4,
                                  reading_composition={
                                      "version": 2, **reading_author_protocol(adaptive=writer == "adaptive"),
                                      "draft_lookup_chars": 4096,
                                      "quote_location_feedback": 1,
                                      "evidence_receipt": 1, "quote_retry": READING_QUOTE_RETRY_V1, "serial_drafts": 1,
                                      "tool_choice": choice,
                                      "resubmit": READING_RESUBMIT_V6,
                                      "attention": dict(READING_ATTENTION_V3), "attention_version": 2,
                                      "review": READING_COMPOSITION_REVIEW_V8, "answer_lines": True,
                                      "editor_version": 2,
                                      "verify_decision": VERIFY_READING_V1,
                                      "scope_return": READING_SCOPE_RETURN_V1,
                                      "author_observation": READING_AUTHOR_OBSERVATION_V1,
                                      "watch_subject": READING_WATCH_SUBJECT_V1,
                                      "editor_lesson": [list(pair) for pair in READING_EDITOR_LESSON_V2],
                                      "reference_editor": {
                                          "reading_focus": 1,
                                          "review": READING_COMPOSITION_REVIEW_V10,
                                          "editor_lesson": [list(pair) for pair in READING_EDITOR_LESSON_V4],
                                          "practice": reading_review_practice_v7()},
                                      "check_targets": 1, "reading_check_carry": 1, "peer_review": 1,
                                      "linked_scope_return": 1, "case_history": 1,
                                      "linked_repair": 1, "linked_author": READING_LINKED_AUTHOR_V2,
                                      "linked_format": 2, "answer_block_omission": 1,
                                      "confirm_related": CONFIRM_RELATED_QUOTE_V1,
                                      "practice": reading_review_practice_v6()})
            from lib.domain.workflow_qa_director import DEFAULT_ANSWER_RULES
            reading = policy["goal"]["reading_composition"]
            guidance = (tuning.get("reading_guidance")
                        if recipe["qa_director"]["learning_goal"] == "document_reading" else None)
            if guidance:
                policy["goal"]["director"] += "\n\n" + guidance["planner"]
            graded = (recipe.get("guided_review") or {}).get("admission", {}).get("version") == 1
            admission = recipe.get("review_repair", {}).get("reading_admission_version")
            if admission in (1, 2):
                from lib.prompts.reading_editor import reading_editor_v3, reading_editor_v4
                selected = policy["goal"]["conversation"]["coaching"].get("logic_sources")
                recall = bool(selected) and os.getenv("DATAFORGE_READING_LOGIC_RAG", "1") != "0"
                make_editor = reading_editor_v4 if admission == 2 else reading_editor_v3
                reading["reference_editor"] = make_editor(recall=recall)
                if admission == 2 and tuning:
                    editor = tuning["reading_editor"]
                    reading["reference_editor"].update(editor_lesson=editor["dialogue"], practice=editor["practice"])
                if guidance:
                    reading["reference_editor"]["independent_reading"]["instruction"] += (
                        "\n\n" + guidance["independent_reading"])
                reading["reference_editor"]["retained_group"] = 1
                reading["numbered_direct_edit"] = 1
                reading["excerpt_position"] = 1
            elif graded:
                reading["reference_editor"] = graded_reading_editor_v1()
            if reading_author_trial is not None:
                example = author_edit_example(reading_author_trial, policy["goal"]["conversation"])
                reading["finish_example"] = {**example, "version": 1, "guidance": READING_EDIT_TRANSFER_V1}
            if writer == "independent":
                reading["independent_writer"] = {"version": 3, "instruction": READING_WRITER_V3,
                                                 "tool_text": dict(READING_WRITER_TOOL_V2)}
            elif writer == "adaptive":
                if not reading["reference_editor"].get("commands"):
                    reading["reference_editor"]["draft_review"] = READING_DRAFT_REVIEW_V1
                else:
                    reading["reference_editor"]["draft_review"] = "可查看两稿差异，按需撤销编辑。"
                if not graded:
                    reading["reference_editor"]["investigation"] = reading_investigation_v1()
            elif writer != "continue":
                raise ValueError("invalid_reading_writer")
            if recipe["qa_director"].get("answer_rules") == DEFAULT_ANSWER_RULES:
                reading["answer_rules"] = READING_ANSWER_RULES_V1
            if (recipe.get("native_answer_examples_version") == 4
                    and "sft" in recipe["native_answer_example_stages"]):
                workshop = tuning.get("reading_author") or {
                    "opening": READING_WORKSHOP_OPENING_V1, "editing": READING_EDIT_PRACTICE_V1,
                    "writing": READING_WORKSHOP_V2}
                exercises = workshop["editing" if writer == "adaptive" else "writing"]
                reading["author_practice"] = {
                    "opening": workshop["opening"],
                    "turns": [*reading_workshop(exercises, reading),
                              {"role": "system", "content": recipe["native_answer_examples"]["closing"]}],
                }
                if writer == "independent":
                    reading["independent_writer"]["practice"] = {
                        "opening": workshop["opening"],
                        "turns": [*reading_workshop(workshop["writing"], reading, final_only=True),
                                  {"role": "system", "content": recipe["native_answer_examples"]["closing"]}],
                    }
        if source_editor:
            if not policy["goal"].get("source_learning") or "sft" not in recipe["targets"]:
                raise ValueError("source_editor_requires_source_sft")
            policy["goal"]["source_editor"] = {"version": 2, "instruction": SOURCE_EDITOR_V3, "max_calls": 6,
                                               "local_observations": 1,
                                               "working_copy": SOURCE_WORKING_COPY_V2, "ordered_feedback": 1}
            if source_editor == "independent":
                policy["goal"]["source_editor"].update(instruction=SOURCE_EDITOR_V4, independent_basis=1,
                                                        recover_conflicts=1, locate_surface=1)
            policy["goal"]["conversation"]["source_edit_feedback"] = 1
            if "teacher_python" in policy["goal"]:
                policy["goal"]["teacher_python"]["working_copy"] = SOURCE_WORKING_COPY_V2
        scope = policy["goal"]["conversation"]["coaching"].get("source_route")
        if scope and (not policy["goal"].get("source_learning")
                      or scope != recipe["qa_director"]["learning_goal"]):
            raise ValueError("goal_coaching_source_route_mismatch")
        use_corrected_dialogues(recipe, policy["goal"])
        recipe["review_repair"]["goal_review"] = 1
    if policy:
        guided = recipe.get("guided_review")
        if policy.get("author_experience") and guided and not guided.get("custom"):
            # Only the complete draft reviewer can propose author experience.
            if objective:
                policy["goal"]["review"] += "\n" + REVIEW_AUTHOR_EXPERIENCE_V1
            else:
                guided["system"] += "\n" + REVIEW_AUTHOR_EXPERIENCE_V1
                if (check := guided.get("evidence_check", {})).get("decision_last"):
                    check["consolidated"] += "\n" + REVIEW_AUTHOR_EXPERIENCE_V1
                if guided.get("evidence_check", {}).get("document_basis", {}).get("version") == 1:
                    policy["author_experience"]["verified_review"] = dict(recipe["review_repair"])
        recipe["production_lead"] = policy
    sampling = workflow_sampling()
    if sampling:
        recipe["workflow_sampling"] = sampling


def workflow_sampling():
    sampling = {}
    for key in ("temperature", "top_p"):
        raw = os.getenv("DATAFORGE_WORKFLOW_" + key.upper(), "").strip()
        if raw:
            try:
                value = float(raw)
                if not (0 <= value <= 2 if key == "temperature" else 0 < value <= 1):
                    raise ValueError
            except ValueError:
                raise ValueError("invalid_workflow_" + key) from None
            sampling[key] = value
    return sampling


class CheckpointedLeadReviews:
    def __init__(self, runtime, input_size, *, reasoning_bank=None):
        self.runtime = runtime
        self.input_size = input_size
        self.reasoning_bank = reasoning_bank

    def rank_author_experience(self, question, editions, kinds, *, limit, version=1):
        """Pin local ReasoningBank ordering. Never let a later global activation change a retry."""
        from sqlite3 import DatabaseError
        from ..domain.reasoning_bank import ReasoningBankUnavailable, memory_text

        def rank():
            try:
                selected = self.reasoning_bank().retrieve("reasoning", question, limit=limit,
                                                          edition_ids=editions, context_types=kinds)
            except (DatabaseError, OSError, ReasoningBankUnavailable):
                if version == 1:
                    raise
                # A missing optional index must never be replaced by an unranked guess.
                return {"status": "unavailable", "matches": []}
            if version == 1:
                return {"status": selected["status"],
                        "keys": [digest(memory_text(match["entry"])) for match in selected["matches"]]}
            # Upstream WebArena.screening returns 100 times the normalized dot product.
            return {"status": selected["status"], "embedding": selected["receipt"]["embedding"],
                    "matches": [{"item_sha256": digest(memory_text(match["entry"])), "cosine": match["score"] / 100}
                                for match in selected["matches"]]}

        return self.runtime.checkpoint(["author_experience", version, digest(question), editions, kinds, limit], rank)

    def review_discussion(self, request_id, unit_id):
        from .run_discussion import review_discussion
        self.runtime.check_cancel()
        return review_discussion(self.runtime.path, request_id=request_id, unit_id=unit_id,
                                 retain_advice=bool(self.runtime.recipe.get("visual_review")))

    def reply_to_discussion(self, receipt, reason):
        from .run_discussion import post_lead_reply
        text = reason if len(reason) <= 3000 else reason[:2999] + "…"
        for message_id in receipt["reply_to"]:
            post_lead_reply(self.runtime.path, request_id=receipt["request_id"], unit_id=receipt["unit_id"],
                            text=text, reply_to=message_id)

    def committed_rows(self):
        """Read authenticated rounds in production order, including rejected drafts."""
        from .production_storage import ProductionCollections
        directory = self.runtime.path / "production"
        for receipt in self.runtime._production_receipts(directory):
            for target in self.runtime.recipe["targets"]:
                for row in ProductionCollections(directory, [receipt], target):
                    yield target, row

    def reading_practice_turn(self, snapshot, messages, tools):
        previous = self.runtime.stage
        try:
            self.runtime.stage = "review"
            return self._lead_tool_turn(["production_lead", "reading_practice_v2", snapshot["digest"]],
                                        messages, tools, required=True)
        finally:
            self.runtime.stage = previous

    def select_lessons(self, messages, tools):
        previous = self.runtime.stage
        try:
            self.runtime.stage = "review"
            # The transport already keys on the bound reviewer, messages and
            # tools. A follow-up on the same plan can reuse the first receipt.
            return self._lead_tool_turn(["production_lead", "select_lessons_v1", digest(messages)],
                                        messages, tools, required=True)
        except ValueError as exc:
            if str(exc) not in {"model_strict_tools_unsupported", "model_tools_unsupported",
                                "model_strict_tools_endpoint_unsupported"}:
                raise
            return None
        finally:
            self.runtime.stage = previous

    def record_lessons(self, receipt):
        from lib.infrastructure.workflow_store import atomic_json
        atomic_json(self.runtime.path / "lead-learning" / (receipt["request"] + ".json"), receipt)
        self.runtime.event("lead_lessons", route=receipt["route"], request=receipt["request"],
                           status=receipt["status"], sources=receipt["sources"], example=receipt.get("example"))

    def source_edit_turn(self, identity, messages, tools):
        version = self.runtime.recipe["production_lead"]["goal"]["source_editor"]["version"]
        return self._lead_tool_turn(["production_lead", f"source_edit_v{version}", identity],
                                    messages, tools)["assistant"]

    def _lead_tool_turn(self, key, messages, tools, *, required=False):
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        recipe = self.runtime.recipe
        role = "jev" if recipe.get("package_review", {}).get("enabled") else "generation"
        binding = recipe.get("node_models", {}).get("review", {}).get(role, {})
        options = {"max_tokens": binding.get("max_output_tokens") or 32768,
                   "temperature": recipe.get("workflow_sampling", {}).get("temperature", 1.)}
        return CheckpointedReasoningAgent(self.runtime).prepared_tool_turn(
            key, role, messages, tools,
            model_stage="review", strict=True, capture_details=True, checkpoint_incomplete=True,
            request_options=options, **({"require_tool": True} if required else {}))

    def history_capacity(self, client, role, prepared, tools, *, stage="review"):
        window = getattr(client, "context_window_tokens", None)
        if not isinstance(window, int):
            return None
        binding = self.runtime.recipe.get("node_models", {}).get(stage, {}).get(role, {})
        # The lead's tool calls reserve a completion. A normal author chat
        # with no output cap follows the provider's existing context check.
        from lib.model_protocols import ANTHROPIC_DEFAULT_MAX_TOKENS
        fallback = ANTHROPIC_DEFAULT_MAX_TOKENS if getattr(client, "api_format", None) == "anthropic" else 0
        output = binding.get("max_output_tokens") or (32768 if stage == "review" else fallback)
        return window - output - self.input_size(prepared, tools)

    def review(self, stage, rows, progress, workers):
        runtime = self.runtime
        previous = runtime.stage
        # No author worker is still running. Review must have its own stage,
        # endpoint selection, cancellation, model limits and checkpoint namespace.
        runtime.stage = "review"
        window = digest(progress)

        def inspect(row):
            runtime.check_cancel()

            def execute():
                item = {"target": stage, "record": row}
                checked, = runtime.run_item_safely("review", item, runtime._review_repair_item)
                return {key: value for key, value in checked.items() if key != "_review_target"}

            return runtime.checkpoint(["production_lead", stage, window, digest(row)], execute)

        futures = []
        try:
            for row in rows:
                futures.append(workers.submit(inspect, row))
            return [future.result() for future in futures]
        except BaseException:
            runtime._abort.set()
            for future in futures:
                future.cancel()
            wait(futures)
            raise
        finally:
            runtime.stage = previous

    def record(self, stage, count, conflicts, trial, snapshot):
        self.runtime.state["production_lead"] = snapshot
        self.runtime.event("production_window_reviewed", target=stage, candidates=count,
                           arithmetic_alerts=conflicts, applied_trial=trial, next_trial=snapshot["trial"])
