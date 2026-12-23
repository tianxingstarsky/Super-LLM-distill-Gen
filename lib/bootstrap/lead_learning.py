"""Bind a workspace's independent leader memory to new source QA goals."""
import os

from lib.contexts.workflows.application.lead_learning import freeze_learning, remember_coaching
from lib.contexts.workflows.application.lead_coaching import propose_lead_coaching
from lib.contexts.workflows.infrastructure.lead_lessons import LeadLessonStore, committed_proposals, verified_delivery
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


def collect_lead_lessons(runtime):
    policy = runtime.recipe.get("production_lead", {}).get("goal", {}).get("learning")
    if not policy or runtime.state["status"] not in {"completed", "needs_attention"}:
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
