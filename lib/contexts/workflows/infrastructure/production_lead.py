"""Coordinate a bounded director window with the usual review checkpoints and model pool."""
from concurrent.futures import wait
import os

from ..domain.production_lead import freeze_production_lead
from ..domain.production_goal import freeze_goal
from lib.infrastructure.workflow_store import digest


def freeze_run_options(recipe, *, objective=None, goal_coaching=None):
    policy = freeze_production_lead(recipe)
    if objective:
        policy["goal"] = freeze_goal(objective, goal_coaching)
        recipe["review_repair"]["goal_review"] = 1
    if policy:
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
    def __init__(self, runtime, input_size):
        self.runtime = runtime
        self.input_size = input_size

    def history_capacity(self, client, role, prepared, tools):
        window = getattr(client, "context_window_tokens", None)
        if not isinstance(window, int):
            return None
        binding = self.runtime.recipe.get("node_models", {}).get("review", {}).get(role, {})
        output = binding.get("max_output_tokens") or 32768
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
