"""Frozen prompt projection, model binding, stream journal and checkpoint adapter."""
from __future__ import annotations
import re
import threading
from lib.domain.document_parser import validate_document_parser
from lib.domain.workflow_quality import text_issue
from ..domain.reading_session import READING_PROMPTS, reading_request_messages


_READING_AUTHOR_PROMPTS = frozenset({
    "workflow.sft", "workflow.sft_styled", "workflow.sft_answer", "workflow.sft_directed",
    "workflow.multiturn_assistant", "workflow.cot_generate", "workflow.cot_rationale",
    "workflow.cot_native_answer", "workflow.trim",
})


class CheckpointedModelRequest:
    def __init__(self, runtime, hooks):
        self.runtime, self.hooks = runtime, hooks
        self.journal = None

    @property
    def recipe(self):
        return self.runtime.recipe

    @property
    def stage(self):
        return self.runtime.stage

    def checkpoint(self, key, action):
        return self.runtime.checkpoint(key, action)

    def finish_stream(self, *, interrupted):
        if self.journal is not None:
            try:
                self.journal.interrupted() if interrupted else self.journal.completed()
            except (OSError, ValueError):
                pass  # Keep the original failure or already committed checkpoint.

    def captured_result(self, value):
        from lib.model_response_details import ModelJSONResult
        return ModelJSONResult(value["data"], value["response_details"]) if isinstance(value["data"], dict) else value["data"]

    def client(self, role, *, stage=None):
        runtime = self.runtime
        digest = self.hooks["digest"]
        ChatClient = self.hooks["ChatClient"]
        load_backend = self.hooks["load_backend"]
        stage = stage or runtime.stage
        if role == "vision":
            from lib.infrastructure.document_vision import require_vision_model
            parser = validate_document_parser(runtime.recipe.get("document_parser"))
            require_vision_model(runtime.root, parser.get("assistance",parser)["binding"])
        field = {"judge": "judge", "jev": "jev", "question": "questioner"}.get(role, "generator")
        client = getattr(runtime, field)
        sampling = runtime.recipe.get("workflow_sampling")
        if client is not None and sampling and isinstance(client, ChatClient):
            # Injected clients may be reused by another run. Share the HTTP pool
            # and usage counter without changing that caller's sampling policy.
            from copy import copy
            with runtime._lock:
                copies = vars(runtime).setdefault("_sampled_clients", {})
                if id(client) not in copies:
                    copies[id(client)] = copy(client)
                client = copies[id(client)]
        if client is None:
            cache = getattr(runtime._local, "clients", None)
            if cache is None:
                cache = runtime._local.clients = {}
            cache_key = (stage, role)
            client = cache.get(cache_key)
            if client is None:
                prefix = f"{role}_" if role in {"judge", "jev"} else ""
                binding = runtime.recipe.get("node_models", {}).get(stage, {}).get(role, {})
                pins = runtime.recipe.get("endpoint_pins")
                if pins is not None and not isinstance(pins, dict):
                    raise ValueError("workflow_endpoint_pin_invalid")
                stage_pins = pins.get(stage, {}) if pins is not None else {}
                if not isinstance(stage_pins, dict):
                    raise ValueError("workflow_endpoint_pin_invalid")
                pin = stage_pins.get(role)
                if pins is not None and binding and (not isinstance(pin, dict) or
                        pin.get("backend") != binding.get("backend") or pin.get("model") != binding.get("model")):
                    raise ValueError("workflow_endpoint_pin_invalid")
                client, _ = load_backend(runtime.root, backend=binding.get("backend") or runtime.recipe.get(prefix + "backend"),
                                         model=binding.get("model") or runtime.recipe.get(prefix + "model"), role=role,
                                         allow_global_endpoint_override=not bool(binding),
                                         context_window_tokens=binding.get("context_window_tokens"),
                                         **({"reasoning": binding["reasoning"]} if "reasoning" in binding else {}),
                                         **({"additional_budget": runtime._task_budget} if runtime._task_budget is not None else {}),
                                         **({"expected_endpoint_pin": pin} if pin is not None else {}))
                cache[cache_key] = client
        if runtime._task_budget is not None and isinstance(client, ChatClient):
            client.additional_budget = runtime._task_budget
        if isinstance(client, ChatClient):
            client.cancel_check = runtime.check_cancel
            if sampling and client.api_format in {"chat", "responses"}:
                client.workflow_sampling = sampling
        endpoint_identity = str(getattr(getattr(client, "client", None), "base_url", "injected"))
        api_format = str(getattr(client, "api_format", "chat"))
        if api_format != "chat":
            endpoint_identity += "|" + api_format
        identity = {"model": getattr(client, "model", type(client).__name__),
                    "endpoint_hash": digest(endpoint_identity)}
        if sampling and isinstance(client, ChatClient) and api_format in {"chat", "responses"}:
            identity["sampling_requested"] = dict(sampling)
        model_key = f"{stage}.{role}" if runtime.recipe.get("node_models", {}).get(stage, {}).get(role) else role
        with runtime._lock:
            pinned = runtime.state.setdefault("models", {}).get(model_key)
            if pinned and pinned != identity:
                raise ValueError("model_configuration_changed_create_new_run")
            runtime.state["models"][model_key] = identity
            runtime._client_locks.setdefault(id(client), threading.Lock())
            runtime.save(force=False)
        return client

    def historical_prompt(self, prompt_id):
        """Resolve a pre-node-template recipe by its saved asset version.

        Older catalogs may omit later prompt ids. Their historical fallback
        is version 1.0.0, never the newest registered default. A saved pin must
        still match the retained version's exact template hash.
        """
        runtime = self.runtime
        digest, get = self.hooks["digest"], self.hooks["get"]
        pins = runtime.recipe.get("prompts", {})
        if not isinstance(pins, dict):
            raise ValueError("prompts_changed_create_new_run")
        pinned = pins.get(prompt_id)
        if pinned is not None and (not isinstance(pinned, dict) or set(pinned) != {"version", "sha256"}
                or not isinstance(pinned.get("version"), str)):
            raise ValueError("prompts_changed_create_new_run")
        version = pinned["version"] if pinned is not None else "1.0.0"
        try:
            spec = get(prompt_id, version=version)
        except (KeyError, TypeError) as error:
            raise ValueError("prompts_changed_create_new_run") from error
        if pinned is not None and digest(spec.template) != pinned["sha256"]:
            raise ValueError("prompts_changed_create_new_run")
        return spec

    def prompt_text(self, prompt_id, *, stage=None):
        """Resolve by node as well as step, without formatting user-owned text."""
        runtime = self.runtime
        render = self.hooks["render"]
        if runtime.recipe.get("version", 0) >= 9:
            try:
                text = runtime.recipe["node_prompt_templates"][stage or runtime.stage][prompt_id]
            except (KeyError, TypeError) as exc:
                raise ValueError("invalid_node_prompt_snapshot") from exc
            if not isinstance(text, str) or not text.strip():
                raise ValueError("invalid_node_prompt_snapshot")
            return text
        return render(runtime.historical_prompt(prompt_id))

    def messages(self, client, request, *, receipts=None):
        messages = self._workflow_messages(client, request)
        lead = getattr(self.runtime, "production_lead", None)
        if (not lead or not lead.policy.get("author_experience") or request.role != "generation"
                or request.prompt_id != "workflow.cot_native_joint" or request.reasoning_prefix
                or not messages or messages[0]["role"] != "system"):
            return messages
        # Guided revisions run in a review stage but still bind the original author.
        stage = self.runtime.stage
        if lead.policy["author_experience"].get("proactive"):
            stage = request.model_stage or stage
        selection = lead.author_experience(stage, request.data, client, messages)
        if not selection:
            return messages
        text, receipt = selection
        if receipts is not None:
            receipts["author_experience"] = receipt
        if not text:
            return messages
        return [{**messages[0], "content": messages[0]["content"] + "\n\n" + text}, *messages[1:]]

    def _workflow_messages(self, client, request):
        if (request.prompt_id == "workflow.review_reference" and isinstance(request.data, dict)
                and request.data.get("assessment") == "document_basis"):
            # Bypass the scorer, conversation examples and live agent instructions.
            from lib.domain.workflow_quality import canonical
            return [{"role": "system", "content": request.instruction},
                    {"role": "user", "content": canonical(request.data)}]
        if request.prompt_id == "workflow.visual_readback":
            from lib.domain.workflow_quality import canonical
            note = "请依次观察所附原图。"
            if request.data["landmarks"]:
                note += "候选像素位置（左上为原点，y 向下，含图例和边框，须对照原图辨认）" + canonical(request.data)
            return [{"role": "system", "content": request.instruction},
                    {"role": "user", "content": note}]
        messages = self._base_messages(client, request)
        lead = getattr(self.runtime, "production_lead", None)
        if lead and messages and messages[0]["role"] == "system":
            guidance = None
            if (request.prompt_id in {"workflow.review_score", "workflow.preference_design_check"}
                    and isinstance(request.data, dict) and "production_context" in request.data
                    and request.data.get("submission_contract") != "goal_review_v1"):
                guidance = lead.policy["review"]
            elif (request.role == "generation" and request.prompt_id in
                  (_READING_AUTHOR_PROMPTS | {"workflow.cot_native_joint"}) and not request.reasoning_prefix):
                if lead.policy.get("goal", {}).get("source_learning") == 1:
                    from ..domain.native_cot import NATIVE_CONTEXT_CONTRACT
                    data = request.data if isinstance(request.data, dict) else {}
                    contract = data.get(NATIVE_CONTEXT_CONTRACT) or data.get("qa_contract") or {}
                    guidance = lead.author_check(self.runtime.stage, learning_goal=contract.get("learning_goal"))
                else:
                    guidance = lead.author_check(self.runtime.stage)
            if guidance:
                messages = [{**messages[0], "content": messages[0]["content"] + "\n" + guidance}, *messages[1:]]
        profile = self.runtime.recipe.get("open_qa")
        if not profile:
            return messages
        from ..domain.open_qa import apply_open_qa
        prompt = request.prompt_id
        if prompt == "workflow.plan":
            role = "planner"
        elif prompt == "workflow.qa_director":
            if request.data.get("request_phase") == "next_turn":
                # This turn voices the next user. Demonstrations can have a
                # different system prefix and therefore different user indices.
                from lib.prompts.open_qa import followup_guidance
                guidance = followup_guidance(request.data.get("user_message_indices"))
                return [{**messages[0], "content": messages[0]["content"] + "\n\n" + guidance}, *messages[1:]]
            role = "director"
        elif prompt in _READING_AUTHOR_PROMPTS - {"workflow.trim"} or prompt in {
                "workflow.cot_native_joint", "workflow.review_repair"}:
            role = "author"
        elif prompt in {"workflow.review_score", "workflow.review_reference", "workflow.jev_score",
                "workflow.sft_directed_check", "workflow.multiturn_directed_check",
                "workflow.multiturn_consistency", "workflow.preference_directed_check",
                "workflow.preference_design_check"}:
            role = "reviewer"
        else:
            # In particular, a simulated user must not get a copy of the answerer's facts.
            return messages
        # Count the actual dialogue, not the few-shot demonstrations.
        history = request.data.get("learner_messages") or request.data.get("prompt") or []
        followup = role == "author" and isinstance(history, list) and any(
            isinstance(item, dict) and item.get("role") == "assistant" for item in history)
        return apply_open_qa(profile, role, messages, followup=followup)

    def _base_messages(self, client, request):
        runtime = self.runtime
        data, instruction = request.data, request.instruction
        goal = (runtime.recipe.get("production_lead") or {}).get("goal") or {}
        # Guided checks carry their own output schema. The generic scoring prompt
        # would add a conflicting verdict and demonstrations to a blind review.
        if (request.prompt_id == "workflow.review_score" and instruction
                and (runtime.recipe.get("guided_review") or {}).get("version") == 2
                and data.get("assessment") in {"guided_review", "answer_delivery"}):
            import json
            from lib.domain.workflow_quality import canonical
            guided = runtime.recipe["guided_review"]
            practice = guided.get("delivery_practice")
            prefix = [{"role": "system", "content": instruction}]
            # Preserve reading order (A1.2 before A1.10) for both independent readers.
            content = (json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                       if guided.get("evidence_check") else canonical(data))
            current = {"role": "user", "content": content}
            if data.get("assessment") == "answer_delivery" and "independent_basis" in data:
                # The legacy examples teach one binary decision per turn.
                return [*prefix, current]
            if data.get("submission_contract") == "goal_review_v1":
                from lib.contexts.review.contracts import goal_example
                for question, submission in guided["pairs"]:
                    example = goal_example(submission, track_issues=goal.get("issue_tracking") == 1)
                    prefix.extend([{"role": "user", "content": question},
                                   {"role": "assistant", "content": canonical(example)}])
                if goal.get("conversation") and (lead := getattr(runtime, "production_lead", None)):
                    prefix.extend(lead.review_dialogue(client, request.role, [*prefix, current]))
            elif data.get("joint_delivery_version") in (1, 2):
                from lib.contexts.review.contracts import joint_examples
                for question, submission in joint_examples(runtime.recipe, data):
                    prefix.extend([{"role": "user", "content": question},
                                   {"role": "assistant", "content": canonical(submission)}])
            elif practice:
                # Use the snapshot, never a later prompt or a previous grade.
                pairs = practice["pairs"] if data["assessment"] == "answer_delivery" else guided["pairs"]
                decision_last = (data.get("document_review") == "single" and
                                 (guided.get("evidence_check") or {}).get("decision_last"))
                if decision_last:
                    pairs = [*pairs, *guided["evidence_check"].get("document_pairs", [])]
                for question, submission in pairs:
                    if decision_last:
                        from lib.contexts.review.contracts import evidence_before_decision
                        content = json.dumps(evidence_before_decision(submission), ensure_ascii=False, separators=(",", ":"))
                    else:
                        content = canonical(submission)
                    prefix.extend([{"role": "user", "content": question},
                                   {"role": "assistant", "content": content}])
                prefix.append({"role": "system", "content": practice["closing"]})
            return [*prefix, current]
        if request.prompt_id in {"workflow.sft_answer", "workflow.sft_directed", "workflow.multiturn_assistant"}:
            from ..domain.dialogue_context import project_answer_context
            source = data.get("source_context")
            if not isinstance(source, dict):
                source = data.get("provenance", data)
            data = project_answer_context(data, source,
                version=runtime.recipe.get("dialogue_context_scope_version"))
        if request.prompt_id in {"workflow.conversation_reasoning", "workflow.conversation_reasoning_hints"}:
            from lib.domain.workflow_quality import canonical
            return [{"role": "system", "content": runtime.prompt_text(request.prompt_id, stage=request.prompt_stage)},
                    {"role": "user", "content": canonical(data)}]
        if request.prompt_id in READING_PROMPTS:
            return reading_request_messages(request.prompt_id, runtime.prompt_text(request.prompt_id, stage=request.prompt_stage), data, instruction)
        if request.prompt_id == "workflow.cot_native_joint":
            from lib.domain.workflow_qa_director import DEFAULT_ANSWER_RULES
            from .native_cot_messages import native_cot_messages
            stage = request.prompt_stage or runtime.stage
            author = goal.get("author") if stage in {"sft", "multiturn"} else None
            coaching = goal.get("conversation", {}).get("coaching", {})
            if goal.get("learning") and (practice := data.get("native_answer_examples")):
                lead = getattr(runtime, "production_lead", None)
                if lead and (example := lead.author_example(practice["profile"])):
                    from ..domain.native_answer_examples import extend_author_practice
                    data = extend_author_practice(data, example, runtime.recipe["native_answer_examples"]["closing"])
            question_only = (stage == "sft" and coaching.get("author_input") == "question_only"
                             and not runtime.recipe.get("open_qa")
                             and (runtime.recipe.get("qa_director") or {}).get("answer_rules") == DEFAULT_ANSWER_RULES)
            return native_cot_messages(runtime.prompt_text(request.prompt_id, stage=request.prompt_stage),
                                       data, instruction, goal_author=author, question_only=question_only)
        from ..domain.authored_task_contract import (
            task_contract_enabled, compile_task_contract, project_task_context, task_contract_instruction,
        )
        task_contract = reading_task_contract = None
        if request.role == "generation" and request.prompt_id in _READING_AUTHOR_PROMPTS:
            from ..domain.qa_learning_goal_routing import routed_reading_excerpt
            context = data.get("context") if isinstance(data.get("context"), dict) else data
            qa_contract = context.get("qa_contract") or data.get("qa_contract")
            actual = context.get("learner_messages", context.get("prompt",
                data.get("learner_messages", data.get("prompt", []))))
            if not actual and runtime.recipe.get("reading_excerpt_policy_version") == 1:
                actual = context.get("messages", [])
            excerpt = routed_reading_excerpt(runtime.recipe, qa_contract, actual)
            if excerpt is not None:
                if runtime.recipe.get("source_context_pack_version") == 1:
                    from lib.infrastructure.model_context_prefix import split_context_request
                    # Verify the original pack and selected ranges once before
                    # removing all teacher copies from the disposable request.
                    split_context_request(runtime.path, request.data,
                        protocol_version=runtime.recipe.get("source_memory_protocol_version") or 1)
                task_contract = {**compile_task_contract({"prompt": actual}),
                    "source_scope": "learner_excerpt_only", "visible_excerpts": [excerpt]}
                reading_task_contract = task_contract
        if (task_contract is None and task_contract_enabled(self.recipe) and request.prompt_id in {
                "workflow.cot_generate", "workflow.cot_rationale", "workflow.cot_native_answer"}):
            task_contract = compile_task_contract(data)
            data = project_task_context(data, task_contract)
        if runtime.recipe.get("claim_review_transport_version") == 1:
            from lib.contexts.review.contracts import project_review_window_hints
            data = project_review_window_hints(data)
        image, image_values = request.image, request.image_values
        prompt_id, prompt_stage = request.prompt_id, request.prompt_stage
        model_stage, role = request.model_stage, request.role
        canonical, render = self.hooks["canonical"], self.hooks["render"]
        base_system = (runtime.recipe["node_prompt_system"] if runtime.recipe.get("version", 0) >= 9
                       else render(runtime.historical_prompt("workflow.system")))
        pinned_prompt = (runtime.prompt_text(prompt_id, stage=prompt_stage)
            if prompt_stage is not None else runtime.prompt_text(prompt_id))
        goal_plan = (prompt_id == "workflow.qa_director" and goal.get("director")
                     and isinstance(data, dict) and data.get("goal_plan"))
        if goal_plan:
            # The planner opts in only for its own default batch template. All
            # other phases, including next-user simulation, retain their pins.
            base_system, pinned_prompt = "", goal["director"]
        advisory = (prompt_id == "workflow.review_score" and isinstance(data, dict)
                    and data.get("assessment") == "single_pass_advisory" and data.get("target") != "sft")
        examples = (runtime.recipe.get("dialogue_review_examples")
                    if advisory and data.get("target") == "multiturn" else None)
        if examples:
            if examples["version"] != 2:
                raise ValueError("invalid_dialogue_review_examples_version")
            pinned_prompt = examples["prompt"]
        elif advisory:
            pinned_prompt = runtime.recipe.get("non_sft_advisory_prompt", pinned_prompt)
        if prompt_id == "workflow.alternative" and runtime.recipe.get("preference_examples"):
            from ..domain.preference_examples import preference_examples
            examples = preference_examples(runtime.recipe, request.data)
        if (prompt_id in {"workflow.multiturn_user", "workflow.qa_director"}
                and runtime.recipe.get("dialogue_followup_examples")):
            from ..domain.native_answer_examples import dialogue_followup_examples
            examples = dialogue_followup_examples(runtime.recipe, prompt_id, request.data)
        if (not goal_plan and prompt_id == "workflow.qa_director" and isinstance(data, dict)
                and data.get("request_phase") == "batch_design" and data.get("learning_goal") == "document_reading"
                and data.get("source_line_protocol_version") == 1 and not data.get("feedback")):
            examples = runtime.recipe.get("reading_design_practice")
        system = base_system + "\n" + pinned_prompt
        stable_instruction, dynamic_review_instruction = instruction, None
        if (isinstance(data, dict) and data.get("claim_review_protocol_version") == 4
                and (runtime.recipe.get("claim_review_wire_schema_version") == 1
                     or runtime.recipe.get("claim_review_focus_version") == 1
                     or runtime.recipe.get("claim_review_condition_contract_version") == 1)
                and isinstance(instruction, str)):
            from lib.contexts.review.contracts import CLAIM_REVIEW_DYNAMIC_WIRE_HEADER
            if CLAIM_REVIEW_DYNAMIC_WIRE_HEADER in instruction:
                stable_instruction, dynamic_review_instruction = instruction.split(CLAIM_REVIEW_DYNAMIC_WIRE_HEADER, 1)
        from lib.infrastructure.workflow_node_messages import split_node_rules
        # The goal planner designs a question. The answerer's voice and legacy
        # closed-book script would contradict the planner's visibility choice.
        lean_plan = goal_plan and goal.get("version") == 2
        director = runtime.recipe.get("qa_director") or {}
        if lean_plan:
            director = {k: director[k] for k in ("question_rules", "answer_rules") if k in director}
        rule_system, request_data = split_node_rules(
            data, instruction=stable_instruction, qa_director=director,
            knowledge_application_voice_version=runtime.recipe.get("knowledge_application_voice_version"),
            recipe=runtime.recipe)
        from lib.infrastructure.document_reading_context import project_reading_context
        request_data = project_reading_context(request_data)
        if reading_task_contract is not None:
            from ..domain.qa_learning_goal_routing import project_routed_reading_request
            request_data = project_routed_reading_request(request_data, reading_task_contract)
            if runtime.recipe.get("reading_excerpt_policy_version") == 1:
                for private in ("task", "brief", "requirement"):
                    request_data.pop(private, None)
        if dynamic_review_instruction is not None:
            # Scope hashes and current ids belong after the shared
            # system/source prefix, not before its reusable memory.
            request_data["node_task_instructions"] = dynamic_review_instruction
        memory_version = runtime.recipe.get("source_memory_protocol_version")
        sealed_review_request = (memory_version in {1, 2}
                                 and (memory_version == 2 or bool(runtime.recipe.get("repair_inputs")))
                                 and isinstance(data, dict)
                                 and isinstance(data.get("source_evidence"), dict)
                                 and not data.get("learner_context_only"))
        source_pack_request = ((runtime.recipe.get("source_context_pack_version") == 1 or sealed_review_request)
                               and image is None and isinstance(data, dict)
                               and not data.get("learner_context_only"))
        memory_context = None
        if source_pack_request:
            from lib.infrastructure.model_context_prefix import serialize_context_request, split_context_request, NODE_RULE_HEADER
            if memory_version in {1, 2}:
                if sealed_review_request:
                    from lib.infrastructure.source_memory_messages import sealed_review_memory_context
                    memory_context = sealed_review_memory_context(request_data, protocol_version=memory_version)
                else:
                    memory_context = split_context_request(runtime.path, request_data, protocol_version=memory_version)
                request_text = canonical(memory_context["task_payload"])
                has_pack = bool(memory_context["teacher_context_pack"])
            else:
                request_text = serialize_context_request(runtime.path, request_data)
                has_pack = request_text.startswith('{"teacher_context_pack":')
            if has_pack:
                system = base_system + NODE_RULE_HEADER + "\n" + pinned_prompt
        else:
            request_text = canonical(request_data)
        # Procedural experience belongs to the fixed system prefix,
        # never to source facts, a user turn, or a generated answer.
        from lib.infrastructure.workflow_agent_experience import experience_system
        system += experience_system(runtime.recipe, prompt_id, goal_plan=bool(lean_plan)) + rule_system
        request_messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": request_text if image is None else [
                {"type": "text", "text": request_text},
                *[{"type": "image_url", "image_url": {"url": value}} for value in image_values]]}]
        if source_pack_request and memory_version in {1, 2}:
            from lib.infrastructure.source_memory_messages import source_memory_messages
            transport = ("system" if memory_version == 2 or prompt_id == "workflow.cot_native_answer" else
                         getattr(client, "source_memory_transport", "tool"))
            if memory_context.get("claim_review_protocol_version") in {1, 2, 3, 4}:
                transport = "system"
            request_messages = source_memory_messages(system, memory_context, transport=transport)
            if memory_context["teacher_context_pack"] or memory_context.get("claim_review_protocol_version") in {1, 2, 3, 4}:
                with runtime._lock:
                    runtime.state.setdefault("source_memory_transports", {})[
                        f"{model_stage or runtime.stage}.{role}"] = transport
        if runtime.recipe.get("qa_director", {}).get("question_separation"):
            from lib.infrastructure.dialogue_role_messages import answer_role_messages, question_role_messages
            transport = ("system" if memory_version == 2 or prompt_id == "workflow.cot_native_answer" else
                         getattr(client, "source_memory_transport", "tool"))
            if prompt_id == "workflow.question_user":
                from lib.domain.learner_context import prompt_at_least
                first_turn_version = (2 if runtime.recipe.get("authored_role_projection_version", 1) >= 3
                    and prompt_at_least(runtime.recipe, prompt_id, (1, 2, 0)) else 1)
                request_messages = question_role_messages(system, request_data, transport=transport,
                    scene_lexicon=runtime.recipe.get("qa_director", {}).get("scene_lexicon"),
                    first_turn_policy_version=first_turn_version,
                    question_brief_protocol_version=runtime.recipe.get("question_brief_protocol_version", 1),
                    **({"dialogue_style_context_version": runtime.recipe["dialogue_style_context_version"]}
                       if runtime.recipe.get("dialogue_style_context_version") is not None else {}),
                    **({"dialogue_style_context_catalog": runtime.recipe["dialogue_style_context_catalog"]}
                       if runtime.recipe.get("dialogue_style_context_version") == 1 else {}),
                    **({"expression_guide_version": 2} if runtime.recipe.get("qa_expression_version") == 2 else {}))
            elif prompt_id in {"workflow.sft_answer", "workflow.multiturn_assistant"}:
                request_messages = answer_role_messages(system, memory_context, request_data, transport=transport,
                    source_memory_protocol_version=memory_version if memory_version in {1, 2} else None,
                    answer_dispatch_protocol_version=runtime.recipe.get("answer_dispatch_protocol_version", 1))
        if (runtime.recipe.get("training_surface_protocol_version") in {1, 2}
                and prompt_id == "workflow.sft_directed"
                and isinstance(request_data, dict) and request_data.get("learner_messages")):
            from lib.infrastructure.dialogue_role_messages import answer_role_messages
            request_messages = answer_role_messages(system, memory_context, request_data,
                transport="system" if memory_version == 2 else getattr(client, "source_memory_transport", "tool"),
                include_question=True, source_memory_protocol_version=memory_version if memory_version in {1, 2} else None,
                answer_dispatch_protocol_version=runtime.recipe.get("answer_dispatch_protocol_version", 1))
        if (runtime.recipe.get("training_surface_protocol_version") in {1, 2}
                and prompt_id in {"workflow.cot_generate", "workflow.cot_rationale", "workflow.cot_native_answer", "workflow.trim"}):
            from lib.infrastructure.dialogue_role_messages import authored_role_messages
            # DeepSeek beta disallows function-call history with
            # prefix. Use its explicit private-memory transport;
            # never erase or reclassify real learner tool turns.
            transport = ("system" if memory_version == 2 or prompt_id == "workflow.cot_native_answer" else
                         getattr(client, "source_memory_transport", "tool"))
            authored_messages = authored_role_messages(system, memory_context, request_data, transport=transport,
                role_projection_version=runtime.recipe.get("authored_role_projection_version", 1),
                phase={"workflow.cot_rationale": "rationale", "workflow.cot_native_answer": "native_answer",
                       "workflow.trim": "trim"}.get(prompt_id, "combined"),
                source_memory_protocol_version=memory_version if memory_version in {1, 2} else None)
            if authored_messages is not None:
                request_messages = authored_messages
                if (type(runtime.recipe.get("authored_stage_contract_version")) is int
                        and runtime.recipe["authored_stage_contract_version"] == 1
                        and prompt_id in {"workflow.cot_generate", "workflow.cot_rationale", "workflow.cot_native_answer"}):
                    from ..domain.authored_stage_contract import authored_stage_contract
                    # Preserve the reusable source prefix and every actual
                    # learner turn. This is a production system instruction,
                    # not a new user request or a fabricated assistant draft.
                    from ..domain.authored_submission import strict_submission_enabled, submission_instruction
                    from ..domain.cot_style_transfer import style_edit_base, style_edit_instruction
                    edit_base = style_edit_base(runtime.recipe, request.data) if prompt_id == "workflow.cot_rationale" else None
                    stage_contract = (submission_instruction(answer_required=prompt_id == "workflow.cot_generate",
                        local_edit=runtime.recipe.get("authored_local_edit_version") == 1)
                        if strict_submission_enabled(runtime.recipe) and prompt_id != "workflow.cot_native_answer"
                        else authored_stage_contract(prompt_id))
                    if edit_base is not None:
                        stage_contract = style_edit_instruction(edit_base)
                    request_messages = [*request_messages, {"role": "system", "content": stage_contract}]
            if prompt_id == "workflow.cot_native_answer":
                with runtime._lock:
                    runtime.state.setdefault("source_memory_transports", {})[
                        f"{model_stage or runtime.stage}.{role}.native_answer"] = transport
        from ..domain.integrated_reflection import trailing_reflection_enabled, reflection_for_prompt
        if trailing_reflection_enabled(runtime.recipe) and prompt_id in {
                "workflow.cot_generate", "workflow.cot_rationale", "workflow.cot_native_answer"}:
            guidance = reflection_for_prompt(runtime.recipe["node_generation"]["cot"]["self_check"], prompt_id)
            if guidance:
                request_messages = [*request_messages, {"role": "system", "content": guidance}]
        if task_contract is not None:
            # Both stages get the actual delivery constraints. A bilingual
            # rationale does not authorize a different answer language.
            if runtime.recipe.get("authored_task_contract_version") in (2, 3):
                # Delivery constraints belong to the primary system contract;
                # they must not depend on being inferred from a frozen prefix.
                request_messages[0] = {**request_messages[0], "content":
                    task_contract_instruction(task_contract, version=2, phase=prompt_id)
                    + "\n" + request_messages[0]["content"]}
            else:
                request_messages = [*request_messages, {"role": "system",
                    "content": task_contract_instruction(task_contract)}]
            if (runtime.recipe.get("authored_task_contract_version") == 3
                    and prompt_id in {"workflow.cot_native_answer", "workflow.cot_generate"}):
                from ..domain.authored_task_contract import answer_language_instruction
                delivery_instruction = answer_language_instruction(task_contract)
                if delivery_instruction:
                    request_messages.append({"role": "system", "content": delivery_instruction})
        from ..domain.cot_style_transfer import style_edit_base, style_edit_instruction
        edit_base = style_edit_base(runtime.recipe, request.data) if prompt_id == "workflow.cot_rationale" else None
        if edit_base is not None:
            edit_instruction = style_edit_instruction(edit_base)
            if not any(m.get("role") == "system" and m.get("content") == edit_instruction for m in request_messages):
                request_messages.append({"role": "system", "content": edit_instruction})
        if role == "generation" and runtime.recipe.get("structured_answer_examples"):
            from ..domain.native_answer_examples import structured_draft_examples
            draft = structured_draft_examples(runtime.recipe, prompt_id, request.data,
                excerpt_only=reading_task_contract is not None)
            if draft:
                # Do not count practice as source memory, dispatch or learner history.
                request_messages[0]["content"] += "\n" + draft["opening"]
                request_messages[1:1] = draft["turns"]
        if examples:
            # Keep the real evidence and candidate together, after the private practice turns.
            practice = [{"role": "system", "content": examples["opening"]}]
            for case, decision in examples["pairs"]:
                practice.extend([{"role": "user", "content": case},
                    {"role": "assistant", "content": canonical(decision)}])
            practice.append({"role": "system", "content": examples["closing"]})
            request_messages[1:1] = practice
        return request_messages

    def invoke(self, request):
        runtime = self.runtime
        key, role, prompt_id = request.key, request.role, request.prompt_id
        if getattr(runtime, "state", {}).get("review_recovery"):
            if runtime.stage in {"ingest", "cpt", "director", "sft"}:
                raise ValueError("missing_recovery_checkpoint")
            if runtime.stage == "review" and prompt_id == "workflow.review_score":
                from .review_recovery import replay_review_text
                replay_review_text(runtime, self.hooks["digest"](["call", key]))
        model_stage, prompt_stage = request.model_stage, request.prompt_stage
        capture, allow_reasoning_fallback = request.capture, request.allow_reasoning_fallback
        reasoning_prefix, native_request_attempts = request.reasoning_prefix, request.native_request_attempts
        ChatClient, StreamJournal = self.hooks["ChatClient"], self.hooks["StreamJournal"]
        digest, chat_json = self.hooks["digest"], self.hooks["chat_json"]
        runtime.check_cancel()
        client = runtime.client(role, stage=model_stage) if model_stage is not None else runtime.client(role)
        with runtime._client_locks[id(client)]:
            runtime.check_cancel()
            before = dict(getattr(client, "usage", {}))
            runtime.event("model_started", role=role)
            try:
                binding = runtime.recipe.get("node_models", {}).get(model_stage or runtime.stage, {}).get(role, {})
                streaming = {}
                if isinstance(client, ChatClient):
                    first = key[0] if isinstance(key, (list, tuple)) and key else key
                    unit = first if isinstance(first, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", first) else digest(key)[:16]
                    # A shared generation binding can speak for the simulated user.
                    speaker = "question" if prompt_id in ("workflow.reading_user", "workflow.multiturn_user") else role
                    journal = self.journal = StreamJournal(runtime.path, stage=runtime.stage, unit=unit, role=speaker,
                                            run_attempt=runtime.state.get("attempt", 0),
                                            checkpoint=digest(["call", key]))
                    def received(event):
                        runtime.check_cancel()
                        if event.get("type") == "queued":
                            runtime.event("model_queued", role=role,
                                       **{name: event[name] for name in
                                          ("position", "active", "queued", "cooldown_seconds") if name in event})
                        journal(event)
                    streaming["on_stream"] = received
                receipts = {}
                request_messages = self.messages(client, request, receipts=receipts)
                if request.review_exchange:
                    request_messages = [*request_messages, *request.review_exchange]
                from .visual_requests import visual_messages
                outgoing = visual_messages(runtime, request_messages, role, model_stage,
                                           readback=prompt_id == "workflow.visual_readback")
                visible_only = (capture or not allow_reasoning_fallback or prompt_id in {
                    "workflow.sft_styled", "workflow.cot_generate", "workflow.style_check",
                    "workflow.cot_rationale", "workflow.cot_native_answer", "workflow.cot_prefix_check",
                    "workflow.trim", "workflow.trim_check", "workflow.trim_rules_check"})
                response_details = {}
                from ..domain.authored_submission import strict_submission_enabled, authored_submission_tool, assemble_authored_submission
                if strict_submission_enabled(runtime.recipe) and prompt_id in {"workflow.cot_generate", "workflow.cot_rationale"}:
                    answer_required = prompt_id == "workflow.cot_generate"
                    from ..domain.cot_style_transfer import style_edit_base, style_edit_tool
                    edit_base = style_edit_base(runtime.recipe, request.data) if not answer_required else None
                    submission_tools = [authored_submission_tool(answer_required=answer_required)]
                    if edit_base is not None:
                        submission_tools = [style_edit_tool()]
                    elif runtime.recipe.get("authored_local_edit_version") == 1:
                        from ..domain.authored_edits import authored_edit_tool
                        submission_tools.append(authored_edit_tool(answer_required=answer_required))
                    def submit():
                        from .authored_edit_adapter import author_session
                        details = {}
                        session = author_session(client, binding, request_messages, submission_tools,
                            stage=model_stage or runtime.stage, role=role, max_tokens=binding.get("max_output_tokens"))
                        assistant = client.tool_turn(outgoing,
                            submission_tools, strict=True,
                            max_tokens=binding.get("max_output_tokens"), temperature=0.2,
                            retries=request.structured_response_attempts or 1,
                            response_details=details, **streaming)
                        return {"assistant": assistant, "response_details": details, "author_session": session,
                                **({"edit_base": edit_base} if edit_base is not None else {})}
                    # Persist the provider submission before local projection.
                    # An invalid field must not repurchase an entire rationale on resume.
                    submission = runtime.checkpoint(["authored_submission_v1", key], submit)
                    response_details.update(submission["response_details"])
                    if edit_base is not None:
                        from ..domain.authored_edits import apply_authored_edits
                        value, patch = apply_authored_edits(edit_base, submission["assistant"], answer_required=False)
                        response_details["style_transfer_patch"] = patch
                    else:
                        value = assemble_authored_submission(submission["assistant"], answer_required=answer_required)
                elif prompt_id in {"workflow.conversation_reasoning", "workflow.conversation_reasoning_hints"}:
                    # The provider writes only explanation prose. Field names,
                    # turn identity and provenance are owned by the application.
                    visible = client.chat(outgoing, max_tokens=binding.get("max_output_tokens"),
                        allow_reasoning_fallback=False, response_details=response_details,
                        retries=native_request_attempts or 1, **streaming)
                    field = "reasoning_hints" if prompt_id == "workflow.conversation_reasoning_hints" else "reasoning_content"
                    value = {field: visible}
                elif prompt_id == "workflow.cot_native_joint" or prompt_id in READING_PROMPTS:
                    from lib.contexts.models.contracts import resolve_provider_reasoning
                    # A separate simulated user contributes only public speech.
                    needs_reasoning = not (role == "question" and prompt_id == "workflow.reading_user")
                    if needs_reasoning and resolve_provider_reasoning(getattr(client, "reasoning", None)).get("mode") == "disabled":
                        raise ValueError("native_cot_thinking_disabled")
                    visible = client.chat(outgoing, max_tokens=binding.get("max_output_tokens"),
                        allow_reasoning_fallback=False, response_details=response_details,
                        retries=native_request_attempts or 1, **streaming)
                    value = {"answer": visible, "reasoning": response_details.get("reasoning_content", "")}
                    if receipt := receipts.get("author_experience"):
                        receipt = {**receipt, "request_sha256": digest(outgoing)}
                        if receipt["status"] == "applied":
                            response_details["author_experience"] = receipt
                        elif runtime.recipe["production_lead"]["author_experience"].get("proactive"):
                            response_details["author_experience_lookup"] = receipt
                        if receipt.get("reason") != "empty":
                            runtime.event("author_experience_" + receipt["status"],
                                          checkpoint=digest(["call", key]), **receipt)
                    if (prompt_id == "workflow.cot_native_joint"
                            and runtime.recipe.get("native_author_session_version") == 1
                            and (runtime.recipe.get("knowledge_edit_version") == 1
                                 or runtime.recipe.get("native_surface_repair_version") == 1
                                 or (runtime.recipe.get("production_lead") or {}).get("goal", {}).get("preservation")
                                 or all(message.get("role") != "assistant" or "reasoning_content" in message
                                        for message in request_messages))):
                        from .authored_edit_adapter import author_session
                        response_details["author_session"] = author_session(
                            client, binding, request_messages, [], stage=model_stage or runtime.stage,
                            role=role, max_tokens=binding.get("max_output_tokens"), temperature=0.7)
                    elif prompt_id == "workflow.cot_native_joint" and request.data.get("native_answer_examples"):
                        # A follow-up omits private historical reasoning. Audit the
                        # actual request without treating it as a resumable session.
                        response_details["native_draft_request"] = request_messages
                elif prompt_id == "workflow.cot_native_answer":
                    # Prefix completion returns the real visible answer,
                    # not a model-owned JSON envelope. No text is invented
                    # or decoded from native reasoning to fill an answer.
                    visible = client.chat(outgoing, max_tokens=binding.get("max_output_tokens"),
                        reasoning_prefix=reasoning_prefix, allow_reasoning_fallback=False,
                        response_details=response_details, **streaming,
                        **({"retries": native_request_attempts} if native_request_attempts is not None else {}))
                    # Early beta recipes explicitly requested this exact
                    # one-field JSON schema. Decode their actual field,
                    # rather than double-wrap JSON as user-visible text.
                    # Current plain-text recipes retain the raw answer.
                    if '仅返回JSON：{"answer"' in runtime.prompt_text(prompt_id, stage=prompt_stage):
                        from lib.contexts.models.contracts import parse_json_robust
                        try:
                            decoded = parse_json_robust(visible)
                        except ValueError:
                            decoded = None
                        if isinstance(decoded, dict) and set(decoded) == {"answer"} and isinstance(decoded["answer"], str):
                            response_details["visible_response_envelope"] = visible
                            visible = decoded["answer"]
                    if text_issue(visible):
                        raise ValueError("native_prefill_invalid_answer")
                    value = {"answer": visible}
                elif (request.response_schema is not None and isinstance(client, ChatClient)
                      and client.buffered_structured_stream and isinstance(request.data, dict)
                      and (runtime.state.get("review_recovery") or first == "review_format_retry"
                           or request.data.get("joint_delivery_version") in (1, 2))
                      and ((prompt_id == "workflow.review_score"
                            and request.data.get("assessment") in {"guided_review", "answer_delivery"})
                           or (prompt_id == "workflow.preference_design_check"
                               and request.data.get("assessment") == "single_pass_preference"
                               and first == "single_pass_advisory_review"))):
                    from lib.bootstrap.review_evolution import stream_review_recovery
                    value = stream_review_recovery(client, outgoing, request.response_schema,
                        max_tokens=binding.get("max_output_tokens"), **streaming,
                        qwen4_sampling=(runtime.recipe.get("visual_review") or {}).get("qwen4_joint_sampling"),
                        **({"response_details": response_details} if capture else {}))
                else:
                    contract = request.structured_contract
                    if (contract is not None and isinstance(client, ChatClient)
                            and client.buffered_structured_stream):
                        streaming["response_schema"] = contract
                    value = chat_json(client, outgoing,
                        max_tokens=binding.get("max_output_tokens"), **streaming,
                        **({"retries": request.structured_response_attempts}
                           if request.structured_response_attempts is not None else {}),
                        **({"response_details": response_details} if capture and isinstance(client, ChatClient) else {}),
                        **({"reasoning_prefix": reasoning_prefix} if reasoning_prefix is not None else {}),
                        **({"allow_reasoning_fallback": False} if visible_only else {}))
                if capture:
                    # The envelope is created by the worker, outside the model's
                    # JSON. It is committed atomically with this exact answer.
                    response_details["checkpoint"] = {"stage": runtime.stage,
                        "sha256": digest(["call", key])}
                    return {"model_json_response_version": 1, "data": value,
                            "response_details": response_details}
                return value
            finally:
                after = getattr(client, "usage", {})
                with runtime._lock:
                    usage = runtime.state["usage"].setdefault(role, {})
                    for metric in ("calls", "prompt_tokens", "completion_tokens"):
                        usage[metric] = usage.get(metric, 0) + max(0, after.get(metric, 0) - before.get(metric, 0))
                    runtime.event("model_finished", role=role)
