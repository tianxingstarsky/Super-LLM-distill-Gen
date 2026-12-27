"""Authenticated source reads, checkpointed requests and streaming reasoning delivery."""
from __future__ import annotations
from collections.abc import Callable

from ..domain.generation import EmptyVisibleAnswer


class CheckpointedGenerationAdapter:
    def __init__(self, runtime, source_lookup=None):
        self._runtime = runtime
        self._source_lookup = source_lookup

    def generation_source_messages(self, *args):
        return self._source_lookup.messages(*args)

    def reading_attention(self):
        return self._runtime.production_lead.progress.reading_attention()

    def reading_messages(self, task, instruction):
        from lib.bootstrap.workflow_requests import workflow_request_adapter
        from ..domain.model_request import NodeModelRequest
        request = NodeModelRequest(key=[], role="generation", prompt_id="workflow.cot_native_joint",
                                   data=task, instruction=instruction, model_stage="sft", prompt_stage="sft")
        client = self._runtime.client("generation", stage="sft")
        adapter = workflow_request_adapter(self._runtime)
        return adapter.messages(client, request)

    def reading_turn(self, key, messages, tools):
        from .authored_edit_adapter import author_session
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        binding = self._runtime.recipe.get("node_models", {}).get("sft", {}).get("generation", {})
        reading = self._runtime.recipe["production_lead"]["goal"]["reading_composition"]
        session = author_session(self._runtime.client("generation", stage="sft"), binding,
                                 messages, tools, stage="sft", role="generation",
                                 max_tokens=binding.get("max_output_tokens", 32768), temperature=0.7)
        response = CheckpointedReasoningAgent(self._runtime).prepared_tool_turn(
            [*key, session["author"]], "generation", messages, tools, model_stage="sft", strict=True,
            capture_details=True, checkpoint_incomplete=True,
            **({"require_tool": True} if reading.get("tool_choice") == "required" else {}))
        return {**response, "author_session": session}

    def edit_source_draft(self, identity, messages, *, learning_goal, evidence, lookup=None, observe=None):
        return self._runtime.production_lead.edit_source_draft(
            identity, messages, learning_goal=learning_goal, evidence=evidence, lookup=lookup, observe=observe)

    def prepare_generation_context(self, context):
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        return CheckpointedReasoningAgent(self._runtime).prepare_reasoning_context(context, include_source_scope=True)

    def generation_source_turn(self, *args, **kwargs):
        return self._source_lookup.turn(*args, **kwargs)

    def search_generation_sources(self, *args):
        return self._source_lookup.search(*args)

    @property
    def current_stage(self):
        return self._runtime.stage

    def answer_evidence(self, unit, question):
        from .answer_retrieval import retrieve_answer_evidence
        return retrieve_answer_evidence(self._runtime, unit, question)

    def source_evidence(self, source):
        from lib.infrastructure.workflow_source_context import pack_evidence_text
        return pack_evidence_text(source, self._runtime.path)

    def selected_evidence_text(self, source, contract):
        from lib.infrastructure.source_memory_messages import directed_evidence_text
        return directed_evidence_text(self._runtime.path, source, contract)

    def selected_evidence_blocks(self, source, contract):
        from lib.infrastructure.source_memory_messages import directed_evidence_blocks
        return directed_evidence_blocks(self._runtime.path, source, contract)

    def source_edit_lookup(self, unit: dict) -> Callable[[str], dict] | None:
        """Bind the editor to one authenticated material, never to the whole planning pack."""
        from lib.domain.source_line_ranges import resolve_source_line_ranges
        from lib.infrastructure.workflow_source_context import load_context_pack
        from ..domain.qa_learning_goal_routing import effective_learning_goal
        from .generation_source_search import supplemental_source_lookup

        contract = unit.get("qa_contract") or {}
        ranges = contract.get("source_line_ranges")
        source_id, material_id = unit.get("source_id"), unit.get("source_line_material_id")
        if (unit.get("kind") != "document" or contract.get("learning_goal") != "knowledge_application"
                or not source_id or not material_id or not ranges or unit.get("source_line_ranges", ranges) != ranges
                or self._runtime.recipe.get("source_line_protocol_version") != 1):
            return None
        try:
            if effective_learning_goal(self._runtime.recipe, contract) != "knowledge_application":
                return None
            pack = load_context_pack(self._runtime.path, unit.get("source_context_pack"))
            material = next((m for m in pack["materials"] if m.get("material_id") == material_id), None)
            if not material or material.get("source_id") != source_id:
                return None
            selected = resolve_source_line_ranges([material], ranges)
        except ValueError:
            return None
        provided = unit.get("source_context")
        if provided is not None and (not isinstance(provided, dict) or provided.get("source_id") != source_id
                or provided.get("text") != "\n\n".join(block["text"] for block in selected)):
            return None
        return supplemental_source_lookup(material, selected)

    def prepare_source_request(self, payload, source, contract):
        from lib.infrastructure.source_memory_messages import directed_source_request
        return directed_source_request(self._runtime.recipe, payload, source, contract)

    def validate_native_prefill(self):
        from lib.model_reasoning_prefill import validate_prefill_client
        validate_prefill_client(self._runtime.client("generation"))

    def request_native_answer(self, key, payload, *, catch_empty, **options):
        from lib.contexts.models.contracts import ModelRequestError
        try:
            return self._runtime.ask(key, "generation", "workflow.cot_native_answer", payload, **options)
        except (ValueError, ModelRequestError) as error:
            empty_visible = type(error) is ValueError and str(error) == "model_visible_output_missing"
            if isinstance(error, ModelRequestError):
                empty_visible = error.kind == "invalid" and error.code == "model_visible_output_missing"
            if not catch_empty or not empty_visible:
                raise
            raise EmptyVisibleAnswer() from error

    def request(self, *args, **kwargs):
        return self._runtime.ask(*args, **kwargs)

    def continue_native_feedback(self, key, session, assistant, *, findings):
        from lib.bootstrap.node_generation import native_feedback_repairer
        return native_feedback_repairer(self._runtime).execute(key, session, assistant, findings=findings)

    def edit_knowledge_reasoning(self, key, session, messages, tools, *, require_tool=False):
        from .native_feedback_adapter import NativeFeedbackAdapter
        return NativeFeedbackAdapter(self._runtime).turn(key, session, messages, tools, strict=True, passage=True,
                                                       require_tool=require_tool)

    def check_reasoning_cancel(self):
        self._runtime.check_cancel()

    def prepare_reasoning_context(self, context):
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        return CheckpointedReasoningAgent(self._runtime).prepare_reasoning_context(context)

    def reasoning_progress(self, *args):
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        return CheckpointedReasoningAgent(self._runtime).reasoning_progress(*args)

    def reasoning_tool_turn(self, *args):
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        return CheckpointedReasoningAgent(self._runtime).reasoning_tool_turn(*args)

    def reasoning_review_identity(self):
        from .reasoning_agent_adapter import CheckpointedReasoningAgent
        return CheckpointedReasoningAgent(self._runtime).reasoning_review_identity()

    def reject(self, *args, **kwargs):
        return self._runtime.rejected(*args, **kwargs)

    def assess(self, *args, **kwargs):
        return self._runtime.judge_answer(*args, **kwargs)

    def check_style(self, *args, **kwargs):
        return self._runtime.style_check(*args, **kwargs)

    def check_adherence(self, *args, **kwargs):
        return self._runtime.adherence_check(*args, **kwargs)

    def check_contract(self, *args, **kwargs):
        return self._runtime.qa_contract_check(*args, **kwargs)

    def generation_style(self, *args, **kwargs):
        return self._runtime.generation_style(*args, **kwargs)

    def independent_cot_assessment(self, *args, **kwargs):
        return self._runtime.independent_cot_assessment(*args, **kwargs)

    def separated_questions(self, *args, **kwargs):
        return self._runtime.separated_questions(*args, **kwargs)

    def checkpoint(self, *args, **kwargs):
        return self._runtime.checkpoint(*args, **kwargs)

    def checkpoint_has(self, *args, **kwargs):
        return self._runtime.checkpoint_has(*args, **kwargs)

    def invalidate_checkpoint(self, *args, **kwargs):
        return self._runtime.invalidate_checkpoint(*args, **kwargs)

    def event(self, *args, **kwargs):
        return self._runtime.event(*args, **kwargs)

    def generate_directed_sft(self, *args, **kwargs):
        return self._runtime.directed_sft(*args, **kwargs)

    def extract_cot(self, *args, **kwargs):
        return self._runtime._cot_result(*args, **kwargs)

    def generate_styled_cot(self, *args, **kwargs):
        return self._runtime.styled_cot(*args, **kwargs)

    def generate_native_answer(self, *args, **kwargs):
        return self._runtime.native_styled_answer(*args, **kwargs)


class StreamingReasoningAdapter(CheckpointedGenerationAdapter):
    def publish_native_cot(self, collections):
        from ..domain.native_generation import native_sft_to_cot_record
        from lib.infrastructure.workflow_rows import MappedRows

        def project(record):
            self._runtime.check_cancel()
            return native_sft_to_cot_record(record)

        collections["cot"] = MappedRows(collections["sft"], project)

    def skip_trim_stage(self):
        if "trim" in self._runtime.state["stages"]:
            self._runtime.state["stages"]["trim"]["status"] = "skipped"

    def prepare_trim_stage(self):
        from ..domain.targets import STAGES
        self._runtime.state["stages"].setdefault("trim", {
            "label": STAGES["trim"], "status": "pending", "done": 0, "total": 0})

    def trim_collections(self, collections, targets):
        from lib.infrastructure.workflow_rows import WorkflowRows

        class TaggedRows:
            def __len__(self):
                return sum(len(collections[target]) for target in targets)

            def __iter__(self):
                for target in targets:
                    for sample in collections[target]:
                        yield {"target": target, "sample": sample}

        counts = {target: len(collections[target]) for target in targets}
        rows = self._runtime.stage_items("trim", TaggedRows(), self._runtime.trim_reasoning)
        for target in targets:
            collections[target] = WorkflowRows(rows.path, counts[target],
                predicate=lambda row, selected=target: row["trim_target"] == selected,
                transform=lambda row: {key: value for key, value in row.items() if key != "trim_target"})

    def apply_reasoning_trim(self, *args, **kwargs):
        return self._runtime.apply_reasoning_trim(*args, **kwargs)

    def publish_finalized_sft(self, collections):
        from lib.domain.workflow_reasoning_route import finalized_sft_rows
        from lib.infrastructure.workflow_rows import WorkflowRows, write_jsonl
        originals = collections["sft"]
        destination = self._runtime.path / "stage-results" / "sft-cot-final.jsonl"

        def checked_rows():
            for row in finalized_sft_rows(originals, collections["cot"]):
                self._runtime.check_cancel()
                yield row

        write_jsonl(destination, checked_rows())
        collections["sft"] = WorkflowRows(destination, len(originals))
