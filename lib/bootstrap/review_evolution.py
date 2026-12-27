"""Reuse the shared strict-tool transport for one review with guidance outputs."""

from functools import lru_cache
from pathlib import Path


def stream_review_recovery(*args, **kwargs):
    """Select the review context's transport without exposing its internal adapter."""
    from lib.contexts.review.infrastructure.review_evolution_request import stream_review_recovery as submit
    return submit(*args, **kwargs)


def review_evolution_tool_transport(runtime):
    from lib.contexts.workflows.infrastructure.reasoning_agent_adapter import CheckpointedReasoningAgent
    return CheckpointedReasoningAgent(runtime)


@lru_cache(maxsize=1)
def _reader_encoder(cache):
    # Share only the offline encoder. Texts, vectors and tool receipts are run-local.
    from lib.contexts.workflows.infrastructure.reasoning_bank import FastEmbedReasoningEmbedder
    return FastEmbedReasoningEmbedder(cache)


def reading_logic_recall(runtime, policy):
    from lib.bootstrap.reasoning_bank import reasoning_bank_application
    conversation = runtime.recipe["production_lead"]["goal"]["conversation"]

    def recall(judgment):
        bank = reasoning_bank_application(
            root=runtime.path / "cache" / "reading-logic", user_key="reading-lead",
            embedder=_reader_encoder(Path.home() / ".shujian-cube" / "cache" / "reasoning-bank"))
        return bank.reading_logic(conversation, judgment, limit=policy["limit"])

    return recall


def make_review_source(text):
    from lib.contexts.documents.api import ReviewSource
    return ReviewSource(text)


def reading_source_text(runtime, row, excerpt):
    from lib.contexts.workflows.infrastructure.reading_library import reading_source_text
    return reading_source_text(runtime, row, excerpt)


def document_review_lookup(runtime, row):
    """Reuse the author's verified document index without importing the author's claims."""
    from lib.contexts.workflows.infrastructure.answer_retrieval import retrieve_answer_evidence

    if row.get("qa_contract", {}).get("learning_goal") != "knowledge_application":
        return None
    source = row.get("source_context") or {}
    if (source.get("kind") != "document" or not row.get("source_id")
            or source.get("source_id") != row["source_id"] or source.get("images")):
        return None
    if not any(s.get("sha256") == row["source_id"] for s in runtime.recipe.get("sources", ())):
        return None
    return lambda query: retrieve_answer_evidence(runtime, source, query)


def run_review_python(code: str) -> dict:
    """Bind one review observation to the exact cell in the original tool call."""
    from hashlib import sha256
    from lib.contexts.workflows.infrastructure.tutor_notebook import (
        NOTEBOOK_ENGINE, NotebookUnavailable, make_notebook,
    )

    receipt = {"engine": NOTEBOOK_ENGINE}
    try:
        if isinstance(code, str):
            receipt["code_sha256"] = sha256(code.encode("utf-8")).hexdigest()
        output = make_notebook()(code)
    except NotebookUnavailable as error:
        return {**receipt, "status": "unavailable", "error": str(error)}
    except ValueError as error:
        return {**receipt, "status": "failed", "error": str(error)}
    return {**receipt, "status": "executed", "output": output}


def record_review_memory(runtime, target, original, observation):
    """Archive the same-call general proposal without loading or calling a model."""
    if runtime.state.get("review_recovery"):
        from lib.contexts.workflows.infrastructure.review_recovery import prior_review_memory
        if previous := prior_review_memory(runtime, observation):
            return previous
    from copy import deepcopy
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.contexts.workflows.domain.experience_evolution import digest
    from lib.contexts.workflows.infrastructure.review_memory_proposals import record_review_memory_proposal
    if observation.get("status") != "observed" or "memory_proposal" not in observation:
        return {"version": 1, "origin": "same_review_call", "status": "not_proposed",
            "reason": "review_not_observed", "review_observation_sha256": digest(observation),
            "new_model_calls": 0, "adopted": False}
    proposal = observation.get("memory_proposal", {"status": "no_update", "memory_items": []})
    app = google_reasoning_bank_application()
    source = {"kind": "single_review_evolution", "run_id": runtime.state["id"], "target": target,
        "candidate_id": original["id"], "first_draft_sha256": digest(original),
        "review_observation_sha256": digest(observation), "review_checkpoint": deepcopy(observation.get("checkpoint", {})),
        "recipe_sha256": runtime.state.get("recipe_hash"),
        "base_experience_sha256": runtime.recipe.get("agent_experience", {}).get("sha256")}
    episode = {"id": original["id"], "conversation": {"messages": deepcopy(original.get("messages", []))},
        "review_observation": deepcopy(observation), "assessment_source": {
            "kind": "single_review_model_observation", "independently_verified": False}}
    base_text = runtime.recipe.get("agent_experience", {}).get("scopes", {}).get("reasoning", {}).get("text", "")
    return record_review_memory_proposal(app.repository, app.bank, proposal,
        source_receipt=source, base_text=base_text, episode=episode)
