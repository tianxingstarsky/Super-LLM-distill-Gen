"""Give existing reviewers a batch view and route bounded interventions during production."""
from copy import deepcopy

from lib.contexts.review.contracts import project_tool_ids, review_document

from .edit_source_draft import EditSourceDraft
from .lead_learning import consult_lead
from .lead_coaching import (
    propose_lead_coaching as propose_lead_coaching, propose_reading_practice,
    source_goal_coaching as source_goal_coaching,
)
from ..domain.goal_conversation import coaching_messages
from ..domain.draft_calculations import calculator_context
from ..domain.production_lead import LeadProgress, arithmetic_leads, can_review_early
from ..domain.production_goal import supports_goal_plan
from ..domain.reasoning_bank import MAX_RETRIEVAL


class LeadProduction:
    def __init__(self, recipe, port, *, teacher_check=None):
        self.recipe = recipe
        self.teacher_check = teacher_check
        self.policy = recipe["production_lead"]
        self.port = port
        self.reset_committed()
        self.begin_window(recipe["targets"])

    def reading_practice(self, snapshot, *, reading_findings=None):
        """Build a shadow trial after a commit, without changing this run's lead or author."""
        def submit(messages, tools):
            return self.port.reading_practice_turn(snapshot, messages, tools)

        return propose_reading_practice(self.recipe, self.port.committed_rows(), snapshot, submit,
                                        reading_findings=reading_findings)

    def begin_window(self, active):
        # No mutable dashboard, preview or interrupted batch counts as prior evidence.
        self.active = tuple(active)
        self.progress = deepcopy(self.committed)
        self.pending = None
        self._teaching = {}
        self._review_route = None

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

    def review_discussion(self, request_id, unit_id):
        notes = self.port.review_discussion(request_id, unit_id)
        if notes:
            return {**self.policy["discussion"], "messages": notes}

    def answer_discussion(self, observation):
        """Publish the lead's submitted assessment, never a workflow outcome or private reasoning."""
        receipt = observation.get("discussion")
        reason = (observation.get("verdict") or {}).get("reason")
        if receipt and observation["status"] == "observed" and isinstance(reason, str) and reason.strip():
            self.port.reply_to_discussion(receipt, reason)

    def _new_progress(self):
        goal = self.policy.get("goal") or {}
        return LeadProgress(self.policy["version"],
            author_experience=self.policy.get("author_experience"),
            objective=goal.get("objective") if goal.get("version") == 2 else None,
            conversation=goal.get("conversation"),
            reading_attention_version=(goal.get("reading_composition") or {}).get("attention_version"),
            source_learning=goal.get("source_learning") == 1,
            goals=(self.recipe.get("production") or {}).get("goals"))

    def review_dialogue(self, client, role, prepared, tools=(), *, prior_attempts=()):
        if self.progress.conversation:
            from ..domain.goal_conversation import review_history_messages
            current = review_history_messages(prior_attempts)
            lesson = self._teaching.get(self._review_route, ([], None))[0]
            available = self.port.history_capacity(client, role, [*prepared, *lesson, *current], tools)
            if lesson and available is not None and available < 0:
                lesson = []
                available = self.port.history_capacity(client, role, [*prepared, *current], tools)
            goal = self.policy["goal"]
            reading = goal.get("reading_composition") or {}
            history = self.progress.conversation.messages(goal["conversation"], available=available,
                reading_history=reading.get("case_history") == 1,
                hide_grades=bool(reading.get("reference_editor", {}).get("independent_reading")))
            return [*deepcopy(lesson), *history, *current]
        return []

    def delivery(self, *, final=False):
        # Rebuild final coverage per output format. A projected CoT may share
        # one review with SFT, so these counts must not be summed as calls.
        pending = self._new_progress() if final else deepcopy(self.committed)
        pending.trial = None
        return pending

    def review_context(self, target, candidate, *, initial_draft=None, fragment_version=1):
        goal = self.policy.get("goal", {})
        context = {"role": "production_reviewer",
                   "active": list(self.active), **self.progress.snapshot(),
                   **({"goal": self.goal_context()} if goal.get("version") == 1 else {}),
                   **({"pending": self.pending} if self.pending else {}),
                   "arithmetic": arithmetic_leads(target, candidate)}
        # Only the full-draft reader sees R/A evidence. The independent delivery
        # check and the author's session never inherit this context.
        if goal.get("calculator") in (1, 2) and target in {"sft", "multiturn"}:
            document = review_document(candidate["messages"], version=fragment_version)
            observation = calculator_context(document, version=goal["calculator"])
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

    def author_experience(self, stage, task, client, messages):
        memory = self.progress.author_experience
        if not memory or stage not in {"sft", "multiturn"}:
            return
        proactive = memory.policy.get("proactive")
        if not proactive and (task.get("guided_instruction") or task.get("previous_candidate")
                              or task.get("revision_feedback")):
            return
        candidates = memory.candidates(self.recipe, task)
        if not candidates:
            return
        if not candidates["items"]:
            status = "unavailable" if memory.policy.get("workspace_unavailable") else "empty"
            return memory.select(candidates, {"status": status}, available=None)
        available = self.port.history_capacity(client, "generation", messages, [], stage=stage)
        if available is not None:
            available -= 2  # Separating newlines in the private system instruction.
        question = candidates["question"]
        indexed = [item["source"]["edition_id"] for item in candidates["items"].values() if item["indexed"]]
        valid = len(question) <= 32000 and "\x00" not in question
        if memory.policy["version"] == 1:
            ranking = {"status": "dialogue_context", "keys": []}
            if len(indexed) > memory.policy["limit"] and valid:
                ranking = self.port.rank_author_experience(question, indexed, candidates["context_types"],
                                                            limit=memory.policy["limit"])
        elif not indexed:
            ranking = {"status": "not_indexed"}
        elif not valid:
            ranking = {"status": "invalid_query"}
        elif available is not None and available <= len(memory.policy["instruction"].encode("utf-8")):
            ranking = {"status": "capacity"}
        else:
            # The injection limit applies after scoring and the byte budget, even for one candidate.
            ranking = self.port.rank_author_experience(
                question, sorted(set(indexed)), candidates["context_types"],
                limit=min(len(indexed), MAX_RETRIEVAL), version=2)
        existing = messages[0]["content"] if proactive else ""
        return memory.select(candidates, ranking, available=available, existing=existing)

    def author_groups(self, stage, batch):
        """Review a route before its next edit, keeping independent assignments together in input order."""
        self._prepare_teaching(stage, batch)
        editor = self.policy.get("goal", {}).get("source_editor", {})
        if (self.progress.author_experience and not editor and
                can_review_early(self.recipe, stage, self.active)):
            # Keep the configured workers busy. A subsequent wave can learn only
            # after the prior authors and their reviews have completed in order.
            width = self.recipe.get("concurrency", 1)
            for start in range(0, len(batch), width):
                yield range(start, min(start + width, len(batch)))
            return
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

    def _prepare_teaching(self, stage, batch):
        # Planning precedes the workers. The lead sees user questions, not the
        # draft, reference judgments, or the simulated user's next utterance.
        self._teaching = {}
        policy = self.policy.get("goal", {}).get("learning")
        if stage not in {"sft", "multiturn"} or not policy or not policy["pool"]:
            return
        groups = {}
        for unit in batch:
            contract = unit.get("qa_contract") or {}
            route = contract.get("learning_goal")
            if route in policy["pool"] and contract.get("question"):
                groups.setdefault(route, []).append(contract["question"])
        for route, questions in groups.items():
            receipt, lesson, example = consult_lead(policy, route, questions,
                examples=stage in self.recipe.get("native_answer_example_stages", ()),
                submit=self.port.select_lessons)
            self.port.record_lessons(receipt)
            self._teaching[route] = lesson, example

    def author_example(self, route):
        return self._teaching.get(route, ([], None))[1]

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
        if len(order) == 1:
            self._review_route = (rows[order[0]].get("qa_contract") or {}).get("learning_goal")
        try:
            reviewed = self.port.review(stage, (rows[i] for i in order),
                {**self.progress.snapshot(), "pending": self.pending}, workers)
        finally:
            self.pending = None
            self._review_route = None
        trial = self.progress.trial
        self.progress.trial = None
        for i, completed in zip(order, reviewed, strict=True):
            rows[i] = completed
        for i in positions:
            self.progress.observe(stage, rows[i])
        self.port.record(stage, len(positions), len(conflicts), trial, self.progress.snapshot())
