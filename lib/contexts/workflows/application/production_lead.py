"""Give existing reviewers a batch view and route bounded interventions during production."""
from copy import deepcopy
import json
from lib.contexts.review.contracts import project_tool_ids, review_document

from lib.prompts.workflow_goal_review import (
    LEAD_RETROSPECTIVE_V1, LEAD_TRANSFER_V1, READING_COMPARISON_V1, READING_FEEDBACK_V1,
    READING_LESSON_RECALL_V1, READING_TRANSFER_V1,
)
from .edit_source_draft import EditSourceDraft
from ..domain.dialogue import dialogue_digest
from ..domain.goal_conversation import attach_reading_feedback, coaching_messages, reading_feedback_targets
from ..domain.draft_calculations import calculator_context
from ..domain.production_lead import LeadProgress, arithmetic_leads, can_review_early
from ..domain.production_goal import supports_goal_plan


def propose_lead_coaching(recipe, committed_rows, snapshot, reflect, *, audit_feedback=None, blind_reading=False,
                          reading_findings=None):
    """Distill one optional trial from ordered, authenticated production receipts."""
    policy = recipe["production_lead"]
    goal = policy.get("goal") or {}
    frozen = goal.get("conversation")
    if not frozen:
        raise ValueError("missing_goal_conversation")
    reading = goal.get("reading_composition") or {}
    if reading_findings is not None and (
            not reading or not goal.get("source_learning") or blind_reading or audit_feedback
            or not isinstance(reading_findings, dict) or not reading_findings
            or any(not isinstance(note, str) or not note.strip() for note in reading_findings.values())):
        raise ValueError("invalid_reading_findings")
    targets = {}
    progress = LeadProgress(policy["version"], objective=goal["objective"], conversation=frozen,
                            reading_attention_version=(goal.get("reading_composition") or {}).get("attention_version"),
                            source_learning=goal.get("source_learning") == 1)
    for target, record in committed_rows:
        progress.observe(target, record)
        if reading_findings and target == "sft":
            for key, candidate in reading_feedback_targets(record, reading_findings):
                if candidate in targets:
                    raise ValueError("ambiguous_reading_feedback")
                targets[candidate] = key
    thread = progress.conversation
    if not (thread.history or progress.edits) or thread.snapshot() != snapshot:
        raise ValueError("goal_conversation_receipts_mismatch")
    transfer = LEAD_TRANSFER_V1
    works = thread.reading_contrasts() if reading else ()
    if blind_reading:
        if audit_feedback or not reading or not goal.get("source_learning"):
            raise ValueError("blind_reading_requires_unaided_reading")
        if not works:
            raise ValueError("missing_reading_contrasts")
        transfer = READING_TRANSFER_V1
        messages = [{"role": "system", "content": READING_COMPARISON_V1},
                    {"role": "user", "content": json.dumps({"works": works}, ensure_ascii=False)}]
    else:
        history = thread.messages(frozen, reading_history=reading.get("case_history") == 1)
        instruction = LEAD_RETROSPECTIVE_V1
        if reading_findings:
            attach_reading_feedback(history, targets, reading_findings)
            instruction += "\n" + READING_FEEDBACK_V1
        messages = [{"role": "system", "content": instruction}, *history]
    if progress.edits and not blind_reading:
        messages.append({"role": "user", "content": json.dumps(
            {"source_edit_observations": progress.edits}, ensure_ascii=False, sort_keys=True)})
    if audit_feedback:
        # Batch-specific evidence stays in the retrospective, never in future user turns.
        messages.append({"role": "user", "content": "交付后的核查意见，结合原记录重新判断。\n" + audit_feedback})
    messages.append({"role": "user", "content": transfer})
    response = reflect(project_tool_ids(messages))
    if not isinstance(response, str) or not response.strip():
        raise ValueError("empty_lead_coaching")
    trial = {"version": 1, "status": "trial", "parent": frozen["digest"],
             "turn": {"source": snapshot["digest"], "feedback": transfer, "reflection": response}}
    if blind_reading:
        trial["method"] = "blind_reading_v1"
    if reading_findings:
        trial["method"] = "reading_feedback_v1"
        trial["findings_sha256"] = dialogue_digest(reading_findings)
    if works:
        trial["reading_inputs"] = sorted({dialogue_digest([turn["user"] for turn in work])
                                          for group in works for work in group})
    if goal.get("source_learning") == 1:
        trial["source_route"] = recipe["qa_director"]["learning_goal"]
    return trial


def source_goal_coaching(recipe, trial, excerpt, *, author_note=""):
    """Select a transferable passage. A full retrospective can include old questions and answers."""
    goal = recipe["production_lead"]["goal"]
    frozen = goal["conversation"]
    route = recipe["qa_director"]["learning_goal"]
    if (goal.get("source_learning") != 1 or trial.get("source_route") != route
            or trial.get("status") != "trial" or trial.get("parent") != frozen["digest"]):
        raise ValueError("goal_coaching_source_mismatch")
    turn = trial["turn"]
    if not isinstance(excerpt, str) or not excerpt.strip() or excerpt not in turn["reflection"]:
        raise ValueError("goal_coaching_excerpt_mismatch")
    # The original evidence and review remain with the parent. Author instructions
    # are independently selected and never inferred from a reviewer's private notes.
    # The next task receives no comparison packet. A question about "these works"
    # would invite it to invent context that only existed in the retrospective.
    reading = trial.get("method") in ("blind_reading_v1", "reading_feedback_v1")
    feedback = READING_LESSON_RECALL_V1 if reading else turn["feedback"]
    inputs = sorted(set(frozen["coaching"].get("reading_inputs", ())).union(trial.get("reading_inputs", ())))
    return {"source_route": route, "turns": [*deepcopy(frozen["coaching"]["turns"]),
                                            {**turn, "feedback": feedback, "reflection": excerpt}],
            **({"reading_inputs": inputs} if inputs else {}),
            **({"author_note": author_note} if author_note else {})}


class LeadProduction:
    def __init__(self, recipe, port, *, teacher_check=None):
        self.recipe = recipe
        self.teacher_check = teacher_check
        self.policy = recipe["production_lead"]
        self.port = port
        self.reset_committed()
        self.begin_window(recipe["targets"])

    def begin_window(self, active):
        # No mutable dashboard, preview or interrupted batch counts as prior evidence.
        self.active = tuple(active)
        self.progress = deepcopy(self.committed)
        self.pending = None

    def edit_source_draft(self, identity, messages, *, learning_goal, evidence, lookup=None, observe=None):
        """Keep this candidate's receipts in one conversation, separate from delivery reviews."""
        policy = self.policy["goal"]["source_editor"]

        def turn(thread, tools):
            return self.port.source_edit_turn(identity, project_tool_ids(thread), tools)

        options = {}
        if policy["version"] == 2:
            frozen = self.policy["goal"]["conversation"]
            lessons = coaching_messages(frozen) if frozen["coaching"].get("source_route") in (
                "mixed", learning_goal) else []
            options.update(learning=lessons, feedback=self.progress.edit_feedback(learning_goal), lookup=lookup)
            if policy.get("local_observations") == 1:
                options["observe"] = observe
            if policy.get("independent_basis") == 1:
                options["independent_basis"] = True
            if policy.get("recover_conflicts") == 1:
                options["recover_conflicts"] = True
        return EditSourceDraft(turn, instruction=policy["instruction"], max_calls=policy["max_calls"],
                               version=policy["version"]).execute(
            messages, learning_goal=learning_goal, evidence=evidence, **options)

    def reset_committed(self):
        self.committed = self._new_progress()

    def _new_progress(self):
        goal = self.policy.get("goal") or {}
        return LeadProgress(self.policy["version"],
            objective=goal.get("objective") if goal.get("version") == 2 else None,
            conversation=goal.get("conversation"),
            reading_attention_version=(goal.get("reading_composition") or {}).get("attention_version"),
            source_learning=goal.get("source_learning") == 1,
            goals=(self.recipe.get("production") or {}).get("goals"))

    def review_dialogue(self, client, role, prepared, tools=(), *, prior_attempts=()):
        if self.progress.conversation:
            from ..domain.goal_conversation import review_history_messages
            current = review_history_messages(prior_attempts)
            available = self.port.history_capacity(client, role, [*prepared, *current], tools)
            goal = self.policy["goal"]
            reading = goal.get("reading_composition") or {}
            history = self.progress.conversation.messages(goal["conversation"], available=available,
                                                          reading_history=reading.get("case_history") == 1)
            return [*history, *current]
        return []

    def delivery(self, *, final=False):
        # Rebuild final coverage per output format. A projected CoT may share
        # one review with SFT, so these counts must not be summed as calls.
        pending = self._new_progress() if final else deepcopy(self.committed)
        pending.trial = None
        return pending

    def review_context(self, target, candidate, *, initial_draft=None):
        goal = self.policy.get("goal", {})
        context = {"role": "production_reviewer",
                   "active": list(self.active), **self.progress.snapshot(),
                   **({"goal": self.goal_context()} if goal.get("version") == 1 else {}),
                   **({"pending": self.pending} if self.pending else {}),
                   "arithmetic": arithmetic_leads(target, candidate)}
        # Only the full-draft reader sees R/A evidence. The independent delivery
        # check and the author's session never inherit this context.
        if goal.get("calculator") == 1 and target in {"sft", "multiturn"}:
            observation = calculator_context(review_document(candidate["messages"]))
            if observation:
                context["calculator"] = observation
        if initial_draft is not None and self.teacher_check:
            context["teacher_python"] = self.teacher_check(target, initial_draft)
        return context

    def goal_context(self):
        if self.progress.objective:
            return self.progress.snapshot()
        return {"objective": self.policy["goal"]["objective"],
                "progress": self.progress.snapshot()}

    def plan_context(self, inputs):
        if self.policy.get("goal") and supports_goal_plan(self.recipe, inputs):
            context = self.goal_context()
            if self.policy["goal"].get("source_learning") == 1:
                # Run-wide demand is for the scheduler, not the size of this assignment.
                context["goal"].pop("remaining", None)
                context["current_assignment"] = {"task_count": len(inputs["candidates"])}
            return context

    @staticmethod
    def bind_visibility(candidate, task):
        # Closed-book visibility is already fixed by the dispatch. Never
        # overwrite a contradictory field, supplied human input or a reading task.
        if (candidate.get("assigned_type") == task.get("qa_type") == "closed_book"
                and "visible_context" not in task and not candidate.get("preserve_human_input")
                and candidate.get("learning_goal") != "document_reading"):
            return {**task, "visible_context": ""}
        return task

    def author_check(self, stage, *, learning_goal=None):
        if stage not in {"sft", "multiturn"}:
            return
        conversation = self.policy.get("goal", {}).get("conversation", {})
        note = conversation.get("coaching", {}).get("author_note")
        trial = self.progress.trial
        if trial and trial.get("learning_goal") and trial["learning_goal"] != learning_goal:
            trial = None
        check = self.policy["checks"][trial["check"]] if trial else None
        return "\n".join(filter(None, (note, check))) or None

    def author_groups(self, stage, batch):
        """Review a route before its next edit, keeping independent assignments together in input order."""
        editor = self.policy.get("goal", {}).get("source_editor", {})
        if (stage != "sft" or editor.get("ordered_feedback") != 1
                or not can_review_early(self.recipe, stage, self.active)):
            yield range(len(batch))
            return
        start, routes = 0, set()
        for index, unit in enumerate(batch):
            route = (unit.get("qa_contract") or {}).get("learning_goal")
            if route not in {"knowledge_application", "document_reading"}:
                continue
            if route in routes:
                yield range(start, index)
                start = index
                routes.clear()
            routes.add(route)
        yield range(start, len(batch))

    def supervise(self, stage, rows, workers):
        """The director has already deduplicated a bounded group. Finish it before planning more."""
        if not can_review_early(self.recipe, stage, self.active):
            return rows
        # A coached lead works in order even when planning or writing a larger group.
        # Other jobs keep their configured parallelism.
        conversation = self.policy.get("goal", {}).get("conversation", {})
        if conversation.get("coaching", {}).get("turns") or self.policy.get("goal", {}).get("source_learning") == 1:
            for i, row in enumerate(rows):
                if row.get("status") == "eligible" and row.get("qa_contract") and not row.get("review_repair"):
                    self._review_window(stage, rows, [i], workers)
                elif row.get("qa_contract") and not row.get("review_repair"):
                    self.progress.observe(stage, row)
            return rows
        positions = [i for i, row in enumerate(rows) if row.get("status") == "eligible"
                     and row.get("qa_contract") and not row.get("review_repair")]
        if positions:
            self._review_window(stage, rows, positions, workers)
        return rows

    def _review_window(self, stage, rows, positions, workers):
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
