"""Give existing reviewers a batch view and route bounded interventions during production."""
from copy import deepcopy

from ..domain.production_lead import LeadProgress, arithmetic_leads, can_review_early
from ..domain.production_goal import supports_goal_plan


class LeadProduction:
    def __init__(self, recipe, port):
        self.recipe = recipe
        self.policy = recipe["production_lead"]
        self.port = port
        self.reset_committed()
        self.begin_window(recipe["targets"])

    def begin_window(self, active):
        # No mutable dashboard, preview or interrupted batch counts as prior evidence.
        self.active = tuple(active)
        self.progress = deepcopy(self.committed)
        self.pending = None

    def reset_committed(self):
        self.committed = self._new_progress()

    def _new_progress(self):
        goal = self.policy.get("goal") or {}
        return LeadProgress(self.policy["version"],
            objective=goal.get("objective") if goal.get("version") == 2 else None,
            goals=(self.recipe.get("production") or {}).get("goals"))

    def delivery(self, *, final=False):
        # Rebuild final coverage per output format. A projected CoT may share
        # one review with SFT, so these counts must not be summed as calls.
        pending = self._new_progress() if final else deepcopy(self.committed)
        pending.trial = None
        return pending

    def review_context(self, target, candidate):
        return {"role": "production_reviewer",
                "active": list(self.active), **self.progress.snapshot(),
                **({"goal": self.goal_context()} if self.policy.get("goal", {}).get("version") == 1 else {}),
                **({"pending": self.pending} if self.pending else {}),
                "arithmetic": arithmetic_leads(target, candidate)}

    def goal_context(self):
        if self.progress.objective:
            return self.progress.snapshot()
        return {"objective": self.policy["goal"]["objective"],
                "progress": self.progress.snapshot()}

    def plan_context(self, inputs):
        if self.policy.get("goal") and supports_goal_plan(self.recipe, inputs):
            return self.goal_context()

    @staticmethod
    def bind_visibility(candidate, task):
        # Closed-book visibility is already fixed by the dispatch. Never
        # overwrite a contradictory field, supplied human input or a reading task.
        if (candidate.get("assigned_type") == task.get("qa_type") == "closed_book"
                and "visible_context" not in task and not candidate.get("preserve_human_input")
                and candidate.get("learning_goal") != "document_reading"):
            return {**task, "visible_context": ""}
        return task

    def author_check(self, stage):
        trial = self.progress.trial
        if trial and stage in {"sft", "multiturn"}:
            return self.policy["checks"][trial["check"]]

    def supervise(self, stage, rows, workers):
        """The director has already deduplicated a bounded group. Finish it before planning more."""
        if not can_review_early(self.recipe, stage, self.active):
            return rows
        positions = [i for i, row in enumerate(rows) if row.get("status") == "eligible"
                     and row.get("qa_contract") and not row.get("review_repair")]
        if not positions:
            return rows
        # Reconciliation may take several calls. Start those cases first, but commit in input order.
        conflicts = {i for i in positions if arithmetic_leads(stage, rows[i])}
        order = sorted(positions, key=lambda i: i not in conflicts)
        self.progress.window += 1
        self.pending = {"target": stage, "candidates": len(order), "arithmetic_alerts": len(conflicts)}
        try:
            reviewed = self.port.review(stage, (rows[i] for i in order),
                {**self.progress.snapshot(), "pending": self.pending}, workers)
        finally:
            self.pending = None
        trial = self.progress.trial
        self.progress.trial = None
        for i, completed in zip(order, reviewed, strict=True):
            rows[i] = completed
        for i in positions:
            self.progress.observe(stage, rows[i])
        self.port.record(stage, len(positions), len(conflicts), trial, self.progress.snapshot())
        return rows
