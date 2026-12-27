"""Bind a workspace's independent leader memory to new source QA goals."""
import os

from lib.contexts.workflows.application.lead_learning import ROUTES, freeze_learning, remember_coaching
from lib.contexts.workflows.application.lead_coaching import propose_lead_coaching
from lib.contexts.workflows.infrastructure.lead_lessons import (
    AuthorMethodStore, LeadLessonStore, committed_proposals, verified_delivery,
)
from lib.infrastructure.json_stream import iter_json_records


def learn_from_delivery(runtime, reflect, *, corrected_messages, audit_feedback=None, reflect_author=None):
    """Rebuild the delivered conversation and archive its correction for the next goal."""
    verified_delivery(runtime)
    records = ((target, row) for target in runtime.recipe["targets"]
               for row in iter_json_records(runtime.path / "artifacts" / f"{target}.records.json"))
    snapshot = runtime.state["production_lead"]["goal"]["conversation"]
    trial = propose_lead_coaching(runtime.recipe, records, snapshot, reflect, corrected_messages=corrected_messages,
                                  audit_feedback=audit_feedback, reflect_author=reflect_author)
    remember_coaching(LeadLessonStore(runtime.path.parent.parent), runtime.recipe, trial)
    return trial


def freeze_lead_learning(recipe, output):
    goal = recipe.get("production_lead", {}).get("goal", {})
    if (goal.get("source_learning") == 1 and not recipe.get("repair_inputs")
            and os.environ.get("DATAFORGE_LEAD_LEARNING", "1") != "0"):
        freeze_learning(recipe, LeadLessonStore(output))


def _author_store(output):
    from .google_reasoning_bank import google_reasoning_bank_application

    return AuthorMethodStore(google_reasoning_bank_application().repository, output)


def freeze_author_learning(recipe, output):
    """Bind completed methods once. Each new question gets its own semantic lookup."""
    policy = recipe.get("production_lead", {}).get("author_experience", {})
    if not policy.get("verified_review") or os.environ.get("DATAFORGE_LEAD_LEARNING", "1") == "0":
        return
    policy["proactive"] = 1
    director = recipe["qa_director"]
    routes = ROUTES if director.get("learning_goal_mix") else (director.get("learning_goal"),)
    policy.pop("workspace_unavailable", None)
    try:
        policy["workspace_methods"] = list(_author_store(output).methods(routes))
    except (OSError, ValueError, KeyError, TypeError):
        policy["workspace_methods"] = []
        policy["workspace_unavailable"] = True


def _collect_author_methods(runtime):
    memory = getattr(getattr(runtime, "pending_lead_delivery", None), "author_experience", None)
    if (not memory or not memory.policy.get("proactive") or not memory.policy.get("verified_review")
            or (runtime.state.get("production") or {}).get("partial_export")):
        return
    refs = list(memory.delivered_sources())
    if not refs:
        return
    try:
        verified_delivery(runtime)
        _author_store(runtime.path.parent.parent).remember(refs, memory.policy["history"])
        runtime.event("author_methods_saved", count=len(refs))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        runtime.event("author_learning_deferred", reason=type(exc).__name__)


def collect_lead_lessons(runtime):
    if runtime.state["status"] not in {"completed", "needs_attention"}:
        return
    _collect_author_methods(runtime)
    policy = runtime.recipe.get("production_lead", {}).get("goal", {}).get("learning")
    if not policy:
        return
    library = LeadLessonStore(runtime.path.parent.parent)
    try:
        for route, source, items in committed_proposals(runtime):
            key = library.save({"version": 1, "route": route, "origin": "proposal", "source": source,
                                "parent": policy["digest"], "reflection": "\n\n".join(items)})
            runtime.event("lead_lesson_proposed", route=route, proposal=key, source=source)
    except (OSError, ValueError) as exc:
        # A separate, optional memory update cannot invalidate a signed delivery.
        runtime.event("lead_learning_deferred", reason=type(exc).__name__)
