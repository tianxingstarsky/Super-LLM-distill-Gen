"""Transport one review conversation, retaining the model's raw tool receipts."""
from copy import deepcopy

from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from ..domain.candidate_content import candidate_digest
from ..domain.document_submission import misplaced_document_lookup
from ..domain.review_dialogue import project_tool_ids


_RESUBMIT = ("上次调用未完整提交，只有已收到工具回执的操作才执行过。沿用已有查证结果，"
             "尚有必要的查阅或批注请通过工具重新提交，核实完毕后单独调用 submit_guided_review。")


def _options(recipe, role, tools, *, document, investigation, require_tool, retain_incomplete):
    goal = (recipe.get("production_lead") or {}).get("goal") or {}
    editor = (goal.get("reading_composition") or {}).get("reference_editor") or {}
    menu = document or (investigation and editor.get("require_menu") == 1)
    options = {}
    if document:
        binding = recipe.get("node_models", {}).get("review", {}).get(role, {})
        options["request_options"] = {"temperature": 0.2, "max_tokens": binding.get("max_output_tokens", 32768)}
        options["guard_document"] = True
    if require_tool and (len(tools) == 1 or menu):
        options["require_tool"] = True
    if retain_incomplete:
        options["checkpoint_incomplete"] = True
    return options


def exchange_review_tools(runtime, key, role, prepared, tool, *, retain_incomplete, capture,
                          require_tool, investigation, document):
    """Pair observations in the original conversation. Only the caller may interpret a vote."""
    from lib.bootstrap.review_evolution import review_evolution_tool_transport

    if (getattr(runtime, "recipe", {}).get("review_agent_runtime") == "codex_cli"
            and tool["function"]["name"] != "submit_preference_review"):
        from .codex_review import exchange_codex_review
        return exchange_codex_review(runtime, key, role, prepared, [tool], investigation, capture)

    recovery = {}

    def request(messages, tools):
        wire = project_tool_ids(messages) if capture else messages
        options = _options(getattr(runtime, "recipe", {}), role, tools, document=document,
                           investigation=investigation, require_tool=require_tool,
                           retain_incomplete=retain_incomplete)

        def submit(outgoing):
            return review_evolution_tool_transport(runtime).prepared_tool_turn(
                key, role, outgoing, tools, model_stage="review", strict=True, capture_details=True, **options)

        saved = getattr(investigation, "incomplete_lookup", None)
        if saved:
            investigation.incomplete_lookup = None
        try:
            response = saved if saved and document and misplaced_document_lookup(saved) else submit(wire)
        except ModelStreamError as error:
            if not document or str(error) != "review_reasoning_loop":
                raise
            # Changed sampling has its own checkpoint even on replay.
            runtime.check_cancel()
            options["request_options"].update(temperature=1.0, repetition_penalty=1.05, penalty_last_n=512)
            response = submit(wire)
            details = {**response["response_details"], "review_loop_recovery": error.evidence}
            return {**response, "response_details": details}
        if (document and not recovery and tool["function"]["name"] == "submit_guided_review"
                and any(t["function"]["name"] == "search_source" for t in tools)
                and misplaced_document_lookup(response)):
            # This allowance is shared by the entire investigation, not reset on every lookup.
            runtime.check_cancel()
            recovery["document_tool_recovery"] = {"original": response["response_details"],
                                                   "instruction": _RESUBMIT, "request_sha256": candidate_digest(wire)}
            system = {**wire[0], "content": wire[0]["content"] + "\n" + _RESUBMIT}
            response = submit([system, *wire[1:]])
        return response

    try:
        if investigation:
            prepared, response = investigation.consult(prepared, tool, request, capture)
        else:
            response = request(prepared, [tool])
    except (ValueError, ModelJSONError, ModelRequestError, ModelQueueTimeout, BudgetExceeded) as error:
        details = getattr(error, "response_details", {})
        if recovery:
            error.response_details = details = {**details, **recovery}
        if str(error) != "invalid_model_tool_arguments" or not details.get("incomplete_response"):
            raise
        invalid = ModelJSONError(1)
        invalid.response_details = deepcopy(details)
        raise invalid from error
    if recovery:
        response = {**response, "response_details": {**response.get("response_details", {}), **recovery}}
    return prepared, response
