"""Checkpointed model requests and authenticated source memory for dialogue use cases."""
from __future__ import annotations
from copy import deepcopy
from ..domain.dialogue import DialogueSource


class CheckpointedDialogueAdapter:
    def __init__(self, runtime, *, model_stage=None):
        self._runtime = runtime
        self._model_stage = model_stage

    def answer_evidence(self, unit, question):
        from .answer_retrieval import retrieve_answer_evidence
        return retrieve_answer_evidence(self._runtime, unit, question)

    def source_evidence(self, source):
        from lib.infrastructure.workflow_source_context import pack_evidence_text
        return pack_evidence_text(source, self._runtime.path)

    def prepare_source(self, unit, style):
        runtime = self._runtime
        provenance = {"source_id": unit["source_id"], "source_name": unit.get("source_name"),
                      "location": unit.get("location"), "source_location": unit.get("source_location"),
                      "kind": unit["kind"]}
        if runtime.recipe.get("dialogue_context_scope_version") == 1:
            provenance.update(synthetic=unit.get("synthetic") is True,
                              human_provided=bool(unit.get("human_provided")))
        source_context = {"provenance": provenance, "task": unit.get("text"),
                          "brief": runtime.recipe.get("brief", ""), "tools": unit.get("tools", [])}
        from ..domain.dialogue_context import project_answer_context
        answer_scope = project_answer_context({}, unit,
            version=runtime.recipe.get("dialogue_context_scope_version")).get("answer_context_scope")
        if answer_scope is not None:
            source_context["answer_context_scope"] = answer_scope
        if style is not None:
            source_context["generation_style"] = deepcopy(style)
        pack_evidence = None
        selected_evidence_blocks = None
        if runtime.recipe.get("source_context_pack_version") == 1 and unit.get("source_context_pack"):
            source_context["source_context_pack"] = deepcopy(unit["source_context_pack"])
        contract = unit.get("qa_contract")
        if contract is not None:
            source_context.update(qa_contract=contract,
                question_rules=runtime.recipe["qa_director"]["question_rules"],
                answer_rules=runtime.recipe["qa_director"]["answer_rules"],
                teacher_evidence_not_learner_context=True)
            from lib.infrastructure.source_memory_messages import directed_source_request, directed_evidence_blocks
            source_context = directed_source_request(runtime.recipe, source_context, unit, contract)
            if source_context.get("source_line_scope") == "selected":
                source_context.pop("task", None)
                selected_evidence_blocks = directed_evidence_blocks(runtime.path, unit, contract)
                pack_evidence = "\n\n".join(selected_evidence_blocks)
        if selected_evidence_blocks is None and source_context.get("source_context_pack"):
            pack_evidence = self.source_evidence(unit)
        if runtime.recipe.get("source_memory_protocol_version") in {1, 2} and source_context.get("source_context_pack"):
            source_context.pop("task", None)
        return DialogueSource(source_context, pack_evidence, selected_evidence_blocks)

    def learner_prompt(self, contract):
        from lib.infrastructure.workflow_qa_director import learner_prompt
        return learner_prompt(contract)

    def prompt_text(self, prompt_id):
        return self._runtime.prompt_text(prompt_id, **({"stage": self._model_stage} if self._model_stage else {}))

    def generation_style(self, *args, **kwargs):
        return self._runtime.generation_style(*args, **kwargs)

    def reject(self, *args, **kwargs):
        return self._runtime.rejected(*args, **kwargs)

    def assess(self, *args, **kwargs):
        return self._runtime.judge_answer(*args, **self._node_options(kwargs))

    def next_dialogue_step(self, *args, **kwargs):
        return self._runtime.next_dialogue_step(*args, **kwargs)

    def request(self, *args, **kwargs):
        return self._runtime.ask(*args, **self._node_options(kwargs))

    def checkpoint(self, key, action):
        return self._runtime.checkpoint(key, action)

    def continue_native_feedback(self, key, session, assistant, *, findings):
        from lib.bootstrap.node_generation import native_feedback_repairer
        return native_feedback_repairer(self._runtime).execute(key, session, assistant, findings=findings)

    def edit_knowledge_reasoning(self, key, session, messages, tools, *, require_tool=False):
        from .native_feedback_adapter import NativeFeedbackAdapter
        return NativeFeedbackAdapter(self._runtime).turn(key, session, messages, tools, strict=True, passage=True,
                                                       require_tool=require_tool)

    def edit_passage(self, key, session, messages, tool):
        return self.author_tool_turn(key, session, messages, tool)

    def recall_document_reasoning(self, fragments, queries):
        from ..domain.dialogue import dialogue_digest
        from .document_search import related_reasoning
        return self.checkpoint(["document_reasoning_lookup_v1", dialogue_digest([fragments, queries])],
                               lambda: related_reasoning(fragments, queries))

    def edit_document(self, key, session, messages, tool, *, opening):
        # Adaptive dialogues reuse the SFT author's opening. Route that turn
        # back through its original node, including its model identity check.
        port = self
        if (opening and self._model_stage == "multiturn" and session.get("stage") == "sft"
                and self._runtime.recipe.get("adaptive_sft_version") == 1):
            port = CheckpointedDialogueAdapter(self._runtime, model_stage="sft")
        return port.author_tool_turn(key, session, messages, tool, require_tool=True)

    def author_tool_turn(self, key, session, messages, tool, *, require_tool=False):
        from .native_feedback_adapter import NativeFeedbackAdapter
        if session.get("stage") != self._model_stage:
            raise ValueError("passage_author_stage_changed")
        return NativeFeedbackAdapter(self._runtime).turn(
            key, session, messages, tool if isinstance(tool, list) else [tool], strict=True, passage=True,
            require_tool=require_tool)

    def recover_edit_session(self, call, expected):
        """Resolve a redacted dialogue prefix only from its original, verified model checkpoint."""
        from re import fullmatch
        from lib.infrastructure.workflow_store import digest, read_json
        stage, key = call.get("stage"), call.get("sha256")
        if stage not in ("sft", "multiturn", "review") or not fullmatch("[0-9a-f]{64}", key or ""):
            return None
        runtime = self._runtime
        if runtime._production_checkpoints is not None:
            _, value = runtime._production_checkpoints.get(stage, key)
        else:
            path = runtime.path / "checkpoints" / stage / f"{key}.json"
            if not path.is_file():
                return None
            saved = read_json(path)
            value = saved["data"]
            if digest(value) != saved["sha256"]:
                raise ValueError("checkpoint_integrity_error")
        details = (value or {}).get("response_details", {})
        session = details.get("author_session")
        if session and details.get("checkpoint") == call and digest(session) == expected:
            return session

    def authorize_native_sft_optimization(self, original):
        from .authored_edit_adapter import author_identity
        session = (original.get("native_generation") or {}).get("author_session")
        if (not isinstance(session, dict) or session.get("stage") != "sft"
                or session.get("role") != "generation" or not isinstance(session.get("messages"), list)):
            raise ValueError("native_sft_optimization_author_session_required")
        binding = self._runtime.recipe.get("node_models", {}).get("sft", {}).get("generation", {})
        client = self._runtime.client("generation", stage="sft")
        if author_identity(client, binding) != session.get("author"):
            raise ValueError("native_sft_optimization_author_changed")

    def _node_options(self, options):
        """Keep the authenticated dialogue node while a repair owns the stage."""
        if self._model_stage:
            options.setdefault("model_stage", self._model_stage)
            options.setdefault("prompt_stage", self._model_stage)
        return options

    def check_contract(self, *args, **kwargs):
        return self._runtime.qa_contract_check(*args, **self._node_options(kwargs))

    def check_style(self, *args, **kwargs):
        return self._runtime.style_check(*args, **self._node_options(kwargs))

    def separated_questions(self, *args, **kwargs):
        return self._runtime.separated_questions(*args, **kwargs)
