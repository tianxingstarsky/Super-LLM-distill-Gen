"""Checkpointed native tool turns using the node's frozen prompt and shared model admission."""
from copy import deepcopy

from ..domain.reasoning_checklist import checklist_digest


class CheckpointedReasoningAgent:
    def __init__(self, runtime):
        self.runtime = runtime

    def check_reasoning_cancel(self):
        self.runtime.check_cancel()

    def prepare_reasoning_context(self, context, *, include_source_scope=False):
        from lib.infrastructure.model_context_prefix import split_context_request
        clean = {k: deepcopy(v) for k, v in context.items() if k != "feedback"}
        clean.pop("source_import_verified", None)
        manifest = (clean.get("source") or {}).get("coverage_manifest") if isinstance(clean.get("source"), dict) else None
        if isinstance(manifest, dict):
            import hashlib
            for entry in self.runtime.recipe.get("sources", []):
                if entry.get("sha256") == manifest.get("original_sha256"):
                    snapshot = self.runtime.path / "inputs" / entry["file"]
                    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != entry["sha256"]:
                        raise ValueError("source_snapshot_changed")
                    clean["source_import_verified"] = True
                    break
        prepared = split_context_request(self.runtime.path, clean,
            protocol_version=self.runtime.recipe.get("source_memory_protocol_version", 2))
        if not prepared["teacher_context_pack"]:
            return clean
        projected = prepared["task_payload"]
        # Resolve authenticated packs and selected line scopes before advertising
        # read tools. Do not let cached focus text substitute for the actual pack.
        projected["source"] = {"materials": [
            {k: deepcopy(v) for k, v in material.items()
             if k in {"material_id", "source_id", "text", "numbered_text", "start_line", "end_line"}}
            for pack in prepared["teacher_context_pack"] for material in pack["materials"]]}
        if include_source_scope and any(pack.get("source_line_scope") == "selected" for pack in prepared["teacher_context_pack"]):
            projected["source_line_scope"] = "selected"
        projected.pop("source_context", None)
        return projected

    def reasoning_review_identity(self):
        return checklist_digest({"prompt": self.runtime.prompt_text("workflow.cot_check_agent", stage="cot"),
            "models": self.runtime.recipe.get("node_models", {}).get("cot", {}), "policy": 1})

    def reasoning_progress(self, role, tool, pending, issue):
        self.runtime.event("reasoning_agent_progress", role=role, tool=tool,
                           pending_rules=len(pending["rule_ids"]), pending_claims=len(pending["anchor_ids"]),
                           issue=issue)

    def reasoning_tool_turn(self, key, role, messages, tools):
        runtime = self.runtime
        prompt = runtime.prompt_text("workflow.cot_check_agent", stage="cot")
        identity = "独立评审：重新判断原稿，不存在可供依赖的作者通过意见。" if role == "jev" else "作者自检：优先查找能改变结论的疑点，诚实记录缺口。"
        prepared = [{"role": "system", "content": prompt + "\n" + identity}, *messages]
        return self.prepared_tool_turn(key, role, prepared, tools,
            recover_arguments=runtime.recipe.get("node_generation", {}).get("cot", {}).get("self_check", {}).get("version") in (4, 5, 6))

    def prepared_prefix_turn(self, key, role, prepared, *, reasoning_prefix,
                             request_options, model_stage, reasoning_prefix_mode="reasoning"):
        """Use the same durable request facility for a reasoning-prefix response."""
        return self.prepared_tool_turn(key, role, prepared, [], final=True,
            request_options=request_options, capture_details=True, model_stage=model_stage,
            reasoning_prefix=reasoning_prefix, reasoning_prefix_mode=reasoning_prefix_mode)

    def prepared_tool_turn(self, key, role, prepared, tools, *, recover_arguments=False, final=False, strict=False,
                           request_options=None, capture_details=False, model_stage="cot", reasoning_prefix=None,
                           reasoning_prefix_mode="reasoning", checkpoint_incomplete=False, require_tool=False,
                           guard_document=False):
        """Transport a prepared author or reviewer turn; never add role instructions here."""
        runtime = self.runtime
        call_key = [*key, checklist_digest(prepared), checklist_digest(tools)]
        if not isinstance(model_stage, str) or not model_stage:
            raise ValueError("invalid_reasoning_model_stage")
        binding = runtime.recipe.get("node_models", {}).get(model_stage, {}).get(role, {})
        if model_stage != "cot":
            # Preserve historical CoT checkpoint identities. Other nodes must
            # not reuse a response bought with a different frozen binding.
            call_key.extend(["model_stage_v1", model_stage, checklist_digest(binding)])
        if final and not strict:
            call_key.append("tools_disabled")
        if strict:
            call_key.append("strict_tools_v1")
        if require_tool:
            if not strict or not tools:
                raise ValueError("invalid_required_tool_request")
            call_key.append("required_tool_v1" if len(tools) == 1 else "required_menu_v1")
        if checkpoint_incomplete:
            call_key.append("retain_incomplete_submission_v1")
        if request_options is not None or capture_details:
            call_key.extend(["author_continuation_v1", checklist_digest(request_options), capture_details])
        if reasoning_prefix is not None:
            if tools or strict or recover_arguments or not final or not capture_details:
                raise ValueError("native_prefix_invalid_transport_options")
            call_key.extend(["native_reasoning_prefix_v1", checklist_digest(reasoning_prefix)])
            if reasoning_prefix_mode != "reasoning":
                call_key.extend(["prefix_continuation_mode", reasoning_prefix_mode])
        journal = None

        def invoke():
            nonlocal journal
            from lib.infrastructure.workflow_stream_journal import StreamJournal, interrupted_review
            from .document_review_stream import RepeatedReview, ReviewStream
            client = runtime.client(role, stage=model_stage)
            with runtime._client_locks[id(client)]:
                before = dict(getattr(client, "usage", {}))
                runtime.check_cancel()
                watch = (guard_document and strict and model_stage == "review" and capture_details
                         and "qwen4" in str(getattr(client, "model", "")).lower()
                         and getattr(client, "buffered_structured_stream", False) is True)
                if watch and runtime.state.get("attempt", 0) > 1:
                    prior = interrupted_review(runtime.path, checklist_digest(call_key))
                    if evidence := ReviewStream.evidence(prior):
                        return {"review_reasoning_loop": evidence}
                runtime.event("model_started", role=role)
                journal = StreamJournal(runtime.path, stage=runtime.stage, unit=checklist_digest(key)[:16],
                           role=role, run_attempt=runtime.state.get("attempt", 0), checkpoint=checklist_digest(call_key))
                try:
                    # tool_turn already uses ExecuteToolTurn and the model's shared concurrency/cooldown limits.
                    details = {}
                    from .visual_requests import visual_messages
                    outgoing = visual_messages(runtime, deepcopy(prepared), role, model_stage)
                    if reasoning_prefix is not None:
                        try:
                            content = client.chat(outgoing,
                                **request_options, reasoning_prefix=reasoning_prefix,
                                reasoning_prefix_mode=reasoning_prefix_mode, response_details=details,
                                allow_reasoning_fallback=False, on_stream=journal)
                        except ValueError as error:
                            from lib.contexts.models.contracts import ModelOutputLimitError
                            if ((str(error) != "model_visible_output_missing"
                                    and not isinstance(error, ModelOutputLimitError))
                                    or not getattr(error, "response_details", None)):
                                raise
                            # Persist the completed, paid response even when it
                            # cannot supply a candidate. Resume must not rebuy it.
                            details.update(deepcopy(error.response_details))
                            content = details.get("incomplete_response", {}).get("content", "")
                        assistant = {"role": "assistant", "content": content,
                            "reasoning_content": details.get("reasoning_content", "")}
                    else:
                        assistant = client.tool_turn(outgoing, deepcopy(tools),
                            **(request_options if request_options is not None else
                               {"max_tokens": binding.get("max_output_tokens", 32768)}),
                            **({"recover_arguments": True} if recover_arguments else {}),
                            **({"tool_choice": "required" if len(tools) == 1 else "required_any"} if require_tool else
                               {"tool_choice": "none"} if final and not strict else {}),
                            **({"strict": True, "retries": 1} if strict else {}),
                            **({"response_details": details} if capture_details else {}),
                            on_stream=ReviewStream(journal) if watch else journal)
                    return {"assistant": assistant, "response_details": details} if capture_details else assistant
                except RepeatedReview as loop:
                    # No terminal usage chunk is available when closing a live stream.
                    # Count the request but do not invent a token count or a vote.
                    journal.interrupted()
                    journal = None
                    with runtime._lock:
                        counts = runtime.state.setdefault("usage", {}).setdefault(role, {})
                        counts["calls"] = counts.get("calls", 0) + 1
                    runtime.check_cancel()
                    return {"review_reasoning_loop": loop.evidence}
                except ValueError as error:
                    if capture_details and details.get("incomplete_response"):
                        if strict and checkpoint_incomplete:
                            return {"assistant": {}, "response_details": deepcopy(details)}
                        # Preserve the real provider snapshot for the caller's
                        # durable invalid-response observation; never repair it.
                        error.response_details = deepcopy(details)
                    raise
                finally:
                    after = getattr(client, "usage", {})
                    with runtime._lock:
                        usage = runtime.state.setdefault("usage", {}).setdefault(role, {})
                        for metric in ("calls", "prompt_tokens", "completion_tokens"):
                            usage[metric] = usage.get(metric, 0) + max(0, after.get(metric, 0) - before.get(metric, 0))
                    runtime.event("model_finished", role=role)

        try:
            assistant = runtime.checkpoint(call_key, invoke)
            if guard_document and "review_reasoning_loop" in assistant:
                from .document_review_stream import RepeatedReview
                raise RepeatedReview(assistant["review_reasoning_loop"])
        except BaseException:
            if journal is not None:
                try:
                    journal.interrupted()
                except (OSError, ValueError):
                    pass
            raise
        if journal is not None:
            try:
                journal.completed()
            except (OSError, ValueError):
                pass
        return assistant
