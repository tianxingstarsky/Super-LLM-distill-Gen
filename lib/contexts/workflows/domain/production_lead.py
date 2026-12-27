"""Run-local production evidence, distinct from instructions for individual authors."""
from copy import deepcopy

from lib.prompts.workflow_production_lead import (
    VERSION, REVIEW, AUTHOR_CHECKS, REVIEW_QUESTION, REVIEW_COMPLETION, DISCUSSION_V1, AUTHOR_EXPERIENCE_V1,
)
from .author_experience import AuthorExperience
from .tutor_assessment import statement_checks
from .native_generation import native_generation_enabled
from .targets import PREFERENCE_TARGETS
from .goal_conversation import GoalConversation


def freeze_production_lead(recipe):
    """Only move an existing review. Never opt a task into model calls."""
    if (recipe.get("review_repair") or {}).get("mode") == "auto" and not recipe.get("repair_inputs"):
        policy = {"version": VERSION, "review": REVIEW, "checks": dict(AUTHOR_CHECKS),
                  "review_question": REVIEW_QUESTION, "complete_fields": REVIEW_COMPLETION}
        if {"sft", "multiturn"}.intersection(recipe["targets"]):
            policy["discussion"] = {"version": 1, "instruction": DISCUSSION_V1}
        director = recipe.get("qa_director") or {}
        reasoning = (recipe.get("agent_experience") or {}).get("scopes", {}).get("reasoning", {})
        if (director.get("enabled") and reasoning.get("enabled")
                and (recipe.get("native_sft_review_evolution_version") == 1
                     or recipe.get("guided_review") and native_generation_enabled(recipe, "multiturn"))):
            policy["author_experience"] = {"version": 2, "instruction": AUTHOR_EXPERIENCE_V1,
                "min_cosine": 0.35,
                "learning_goal": director.get("learning_goal"), "history": 8, "limit": 2, "max_bytes": 4096}
        return policy


def can_review_early(recipe, target, active):
    """The reviewed body must still be canonical when packaging runs."""
    if target not in {"sft", "multiturn"} or (recipe.get("reasoning_trim") or {}).get("enabled"):
        return False
    if target == "sft":
        native = native_generation_enabled(recipe, target)
        if "cot" in recipe["targets"] and not native:
            return False  # A subsequent CoT author may change the SFT answer.
        if set(active) & PREFERENCE_TARGETS and not recipe.get("preference_source_review_version"):
            return False  # Preserve the configured pairing source.
        return ("sft" in active or native and "cot" in active or
                bool(set(active) & PREFERENCE_TARGETS and recipe.get("preference_source_review_version")))
    return target in active


def arithmetic_leads(target, candidate):
    """Recalculate public assertions. References, reasoning and tool results are not deliveries."""
    if target not in {"sft", "cot", "multiturn", "gsm8k"}:
        return []
    messages = candidate.get("messages") or []
    if not messages and isinstance(candidate.get("answer"), str):
        question = candidate.get("question")
        history = question if isinstance(question, list) else [{"role": "user", "content": question}]
        messages = [*history, {"role": "assistant", "content": candidate["answer"]}]
    question, turn, leads = "", 0, []
    for message in messages:
        if not isinstance(message, dict):
            continue
        text = message.get("content")
        if message.get("role") == "user":
            question = text if isinstance(text, str) else ""
        if message.get("role") != "assistant" or message.get("tool_calls"):
            continue
        turn += 1
        if not isinstance(text, str) or "=" not in text or "~~~" in text or "```" in text:
            continue
        for error in statement_checks(question, text):
            if error.get("equation") and error.get("values"):
                leads.append({"turn": turn, "equation": error["equation"], "values": error["values"]})
                if len(leads) == 4:
                    return leads
    return leads


def _repair_signal(row):
    """A low score alone or a second answer without a new approval cannot coach an author."""
    audit = row.get("guided_review") or {}
    attempts = audit.get("attempts") or []
    if audit.get("stop") != "accepted" or len(attempts) < 2:
        return None
    final = attempts[-1]["observation"]
    final_scores = (final.get("verdict") or {}).get("scores", {})
    if final.get("production_lead", {}).get("arithmetic"):
        return None
    for attempt in reversed(attempts[:-1]):
        hint = attempt.get("hint")
        if not hint:
            continue
        observed = attempt["observation"]
        defect = (observed.get("focus") or {}).get("defect", "")
        if any(lead["turn"] == hint["turn"] and lead["equation"] in defect for lead in
               observed.get("production_lead", {}).get("arithmetic", [])):
            return "arithmetic"
        scores = (observed.get("verdict") or {}).get("scores", {})
        weak = {k: score for k, score in scores.items()
                if k in AUTHOR_CHECKS and score < 4 and final_scores.get(k, 0) > score}
        if weak:
            return min(weak, key=lambda key: (weak[key], key))
    return None


def _answer_check(attempt):
    """A release is a decision by the lead, not evidence from the separate answer reader."""
    delivery = attempt.get("delivery") or {}
    if delivery.get("status") == "observed" and type(delivery.get("passed")) is bool:
        return "passed" if delivery["passed"] else "rejected"
    return "unknown"


def _reading_focus(row, audit):
    composition = (row.get("native_generation") or {}).get("reading_composition") or {}
    if composition.get("author_version") in (3, 4, 5, 6, 7):
        return _reading_revision_focus(row, audit)
    # Older frozen tasks react to review concerns before a revision has been made.
    for attempt in audit["attempts"]:
        observation = attempt["observation"]
        details = observation.get("response_details") or {}
        if details.get("reading_review_version") != 2:
            continue
        dialogue = details.get("review_dialogue") or {}
        watch = (observation.get("raw_response") or {}).get("watch", [])
        if (dialogue.get("reading_issues") or any(item.get("impact") != "style" for item in watch)
                or observation.get("action") == "repair"):
            return {"source": observation["checkpoint"]["response_sha256"],
                    "signal": "dispute" if dialogue.get("reading_issues") else "review_concern"}


def _reading_revision_focus(row, audit):
    """A real local revision identifies an area to recheck, never a fact about the next assignment."""
    first = (row.get("reviewed_first_draft") or {}).get("record")
    if not first or audit["stop"] != "accepted" or row.get("status") != "eligible":
        return None
    changed = [field for field in ("reasoning", "answer") if first.get(field) != row.get(field)]
    if not changed:
        return None
    for attempt in audit["attempts"]:
        edit = (attempt.get("revision") or {}).get("passage_edit")
        if edit and edit.get("before") != edit.get("after"):
            return {"source": attempt["observation"]["checkpoint"]["response_sha256"],
                    "signal": "both" if len(changed) == 2 else changed[0]}


def _edit_observation(row, attempts):
    """Project only operations and outcomes. Never transfer text, queries or issue quotes between tasks."""
    archive = row.get("reviewed_first_draft") or {}
    initial = archive.get("before_python") or archive.get("record") or row
    edit = (initial.get("native_generation") or {}).get("source_edit")
    if not edit or edit.get("version") != 2:
        return None, None
    before, after = edit["original"], initial["messages"][-1]
    fields = [label for key, label in (("reasoning_content", "reasoning"), ("content", "answer"))
              if before.get(key) != after.get(key)]
    result = {"changed": fields, "editor_turns": edit["turns"],
              "lookups": sum(step["action"] == "lookup" for step in edit["history"])}
    if not attempts:
        return edit, {**result, "outcome": "not_reviewed"}
    observed = attempts[0]["observation"]
    if archive.get("before_python"):
        result["teacher_also_edited"] = True
    result["first_decision"] = observed.get("action") if observed.get("status") == "observed" else None
    result["answer_check"] = _answer_check(attempts[0])
    result["outcome"] = "released" if row.get("status") == "eligible" else "withheld"
    if len(attempts) > 1:
        result["after_repair_check"] = _answer_check(attempts[-1])
    if result["first_decision"] == "repair":
        scores = (observed.get("verdict") or {}).get("scores", {})
        result["review_concerns"] = sorted(k for k in AUTHOR_CHECKS if scores.get(k, 5) < 4)
    return edit, result


class LeadProgress:
    """Small enough to reconstruct from the same ordered, authenticated row stream on resume."""

    def __init__(self, version=VERSION, *, objective=None, goals=None, conversation=None, source_learning=False,
                 reading_attention_version=None, author_experience=None):
        self.version = version
        self.targets = {}
        self.trial = None
        self.window = 0
        self.objective = objective
        self.goals = dict(goals or {})
        self.actions = {}
        self.recent = []
        self.author_experience = AuthorExperience(author_experience) if author_experience else None
        self._track_reading_attention = reading_attention_version == 2
        self._pending_reading_attention = None
        self.source_progress = {} if source_learning else None
        self.conversation = GoalConversation(conversation) if conversation else None
        self.edits = {} if (conversation or {}).get("source_edit_feedback") == 1 else None

    def edit_feedback(self, route):
        return deepcopy((self.edits or {}).get(route))

    def reading_attention(self):
        """Carry a check to the next reading assignment only, never the prior manuscript."""
        if self._track_reading_attention:
            return deepcopy(self._pending_reading_attention)
        for episode in reversed(self.recent):
            if episode.get("learning_goal") == "document_reading" and episode["target"] == "sft":
                return deepcopy(episode.get("reading_attention"))

    def _observe_reading(self, target, route, row, audit):
        if not self._track_reading_attention:
            return _reading_focus(row, audit) if audit else None
        if target != "sft" or route != "document_reading":
            return None
        if audit:
            self._pending_reading_attention = _reading_revision_focus(row, audit)
            return self._pending_reading_attention
        # An incomplete draft can have seen the reminder. A skipped assignment cannot.
        if (row.get("native_generation") or {}).get("reading_composition"):
            self._pending_reading_attention = None

    def snapshot(self):
        state = {"version": self.version, "window": self.window,
                 "targets": deepcopy(self.targets), "trial": deepcopy(self.trial)}
        if self.objective:
            remaining = {key: max(0, total - self.targets.get(key, {}).get("eligible", 0))
                         for key, total in self.goals.items()}
            state["goal"] = {"objective": self.objective, "remaining": remaining,
                             "actions": dict(self.actions), "recent": deepcopy(self.recent)}
            if self.conversation:
                state["goal"]["conversation"] = self.conversation.snapshot()
            if self.source_progress is not None:
                state["goal"]["source_progress"] = deepcopy(self.source_progress)
            if self.edits:
                state["goal"]["source_edit_observations"] = deepcopy(self.edits)
        return state

    def _record_decision(self, target, row, eligible):
        audit = row.get("guided_review") or {}
        route = (row.get("qa_contract") or {}).get("learning_goal")
        source = (self.source_progress is not None and target in {"sft", "multiturn"}
                  and route in {"document_reading", "knowledge_application"})
        counts = None
        if source and (audit.get("target") == target or not audit):
            counts = self.source_progress.setdefault(route, {
                "reviewed": 0, "released": 0, "repaired": 0, "unreviewed": 0})
            focus = self._observe_reading(target, route, row, audit)
            if self.edits is not None and target == "sft":
                edit, event = _edit_observation(row, audit.get("attempts", []))
                if event:
                    self.conversation.bind_edit(row["id"], edit, event)
                    ledger = self.edits.setdefault(route, {"seen": 0, "recent": []})
                    ledger["seen"] += 1
                    ledger["recent"] = [*ledger["recent"][-3:], event]
            if not audit:
                counts["unreviewed"] += 1
        if audit.get("target") != target:
            if (self.conversation and not audit and not eligible and target in {"sft", "multiturn"}
                    and row.get("qa_contract") and row.get("id")):
                self.conversation.report_failure(row)
            return  # An additional training format is not a fresh decision.
        path = []
        for attempt in audit["attempts"]:
            observation = attempt["observation"]
            action = observation.get("action") if observation.get("status") == "observed" else None
            if action:
                path.append(action)
                self.actions[action] = self.actions.get(action, 0) + 1
        # Keep the lead's progress summary distinct from the author's private
        # experience. No prior task text or reviewer note enters this summary.
        episode = {"target": target, "path": path, "stop": audit["stop"], "eligible": eligible}
        if counts is not None:
            episode["learning_goal"] = route
            counts["reviewed" if path else "unreviewed"] += 1
            counts["released"] += int(eligible and audit["stop"] == "accepted")
            attempts = audit["attempts"]
            if any((a["observation"].get("response_details") or {}).get("reading_editor_version") == 2
                   for a in attempts):
                counts["repaired"] += int(any(a["payload"] != b["payload"] for a, b in zip(attempts, attempts[1:])))
            else:
                counts["repaired"] += int(any(a.get("revision") for a in attempts))
            if focus:
                episode["reading_attention"] = focus
        if (row.get("review_repair") or {}).get("grade") == "B":
            episode["grade"] = "B"
        elif eligible and (signal := self._trial_signal(row)):
            episode["improved"] = signal
        self.recent = [*self.recent[-3:], episode]
        if self.conversation:
            self.conversation.remember(audit)
            final = audit["attempts"][-1]["observation"]
            if final.get("status") != "observed":
                self.conversation.report_failure(row, final)

    def _trial_signal(self, row):
        if self.edits is not None:
            attempts = (row.get("guided_review") or {}).get("attempts", [])
            if not attempts or _answer_check(attempts[-1]) != "passed":
                return None
        return _repair_signal(row)

    def observe(self, target, row):
        if self.author_experience:
            self.author_experience.observe(target, row)
        # Package files are grouped by format, not by production order. Do
        # not resurrect an already consumed trial when replaying earlier rows.
        observation = row.get("review_observation") or (row.get("reviewed_first_draft") or {}).get("observation") or {}
        window = (observation.get("production_lead") or {}).get("window", 0)
        if window > self.window:
            self.window, self.trial = window, None
        counts = self.targets.setdefault(target, dict(seen=0, eligible=0, approved=0,
            repaired_and_approved=0, revised_unassessed=0, rejected=0, unassessed=0))
        receipt = row.get("review_repair") or {}
        status = receipt.get("review_status", receipt.get("status"))
        eligible = row.get("status") == "eligible"
        if self.objective:
            self._record_decision(target, row, eligible)
        counts["seen"] += 1
        counts["eligible"] += int(eligible)
        if receipt.get("grade") == "B":
            counts["with_caveat"] = counts.get("with_caveat", 0) + 1
        elif (receipt.get("status") == "accepted" and row.get("semantic_status") != "not_assessed"
                or receipt.get("status") == "released_advisory" and status == "accepted"):
            counts["approved"] += 1
            if eligible and receipt.get("attempts"):
                counts["repaired_and_approved"] += 1
                if window == self.window and target in {"sft", "multiturn"} and (signal := self._trial_signal(row)):
                    self.trial = {"check": signal, "target": target, "source": receipt["candidate_sha256"]}
                    if self.source_progress is not None and (row.get("qa_contract") or {}).get("learning_goal"):
                        self.trial["learning_goal"] = row["qa_contract"]["learning_goal"]
        elif status in {"rejected", "delivery_rejected"} and observation.get("status") == "observed":
            counts["rejected"] += 1
        else:
            counts["unassessed"] += 1
            if (row.get("native_sft_review_evolution") or {}).get("action") == "revised":
                counts["revised_unassessed"] += 1
