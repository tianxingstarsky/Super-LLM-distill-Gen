"""Carry a production lead's dialogue between windows without copying it into training rows."""
from collections import deque
from copy import deepcopy
from hashlib import sha256
import json
import re

from lib.contexts.review.contracts import pending_review_calls, review_document
from lib.prompts.workflow_goal_review import (
    COMPLETE_REASON_V1, CONFIRM_PASSAGE_V1, CONFIRM_REPAIR_V1, REPAIR_QUOTES_V1,
)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return sha256(_encode(value).encode()).hexdigest()


def freeze_conversation(coaching):
    """Keep selected author demonstrations separate from the lead's lessons."""
    if coaching is None:
        coaching = {"turns": []}
    if (not isinstance(coaching, dict)
            or coaching.keys() - {"turns", "author_note", "author_input", "author_examples", "source_route",
                                  "reading_inputs", "logic_sources"}
            or coaching.get("source_route", "mixed") not in ("mixed", "document_reading", "knowledge_application")
            or not isinstance(coaching.get("turns"), list)
            or coaching.get("author_input", "guided") not in ("guided", "question_only")
            or coaching.get("author_input") == "question_only" and coaching.get("author_note")
            or not isinstance(coaching.get("author_note", ""), str)):
        raise ValueError("invalid_goal_coaching")
    inputs = coaching.get("reading_inputs", [])
    if (not isinstance(inputs, list)
            or any(not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) for key in inputs)
            or inputs != sorted(set(inputs))):
        raise ValueError("invalid_reading_coaching_inputs")
    sources = set()
    for turn in coaching["turns"]:
        if (not isinstance(turn, dict) or turn.keys() != {"source", "feedback", "reflection"}
                or not all(isinstance(v, str) and v.strip() for v in turn.values())
                or not re.fullmatch("[0-9a-f]{64}", turn["source"]) or turn["source"] in sources):
            raise ValueError("invalid_goal_coaching_turn")
        sources.add(turn["source"])
    examples = coaching.get("author_examples", {})
    if not isinstance(examples, dict) or examples and coaching.get("author_input") == "question_only":
        raise ValueError("invalid_goal_author_examples")
    for route, example in examples.items():
        if (route not in {"document_reading", "knowledge_application"}
                or coaching.get("source_route") not in ("mixed", route)
                or not isinstance(example, dict) or example.keys() != {"version", "source", "candidate", "route", "pairs"}
                or example["version"] != 1 or example["route"] != route or example["source"] not in sources
                or not isinstance(example["candidate"], str) or not re.fullmatch("[0-9a-f]{64}", example["candidate"])
                or not isinstance(example["pairs"], list) or not example["pairs"]
                or any(not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(s, str) and s.strip() for s in pair)
                       for pair in example["pairs"])):
            raise ValueError("invalid_goal_author_example")
    selected = coaching.get("logic_sources", [])
    if (not isinstance(selected, list) or not all(isinstance(k, str) and k in sources for k in selected)
            or selected != sorted(set(selected))):
        raise ValueError("invalid_reading_logic_sources")
    return {"version": 2, "tool_history": 1, "coaching": deepcopy(coaching), "digest": _digest(coaching),
            "complete_reason": COMPLETE_REASON_V1, "confirm_repair": CONFIRM_REPAIR_V1,
            "repair_quotes": REPAIR_QUOTES_V1, "confirm_passage": CONFIRM_PASSAGE_V1}


def _pair(question, reply):
    return ({"role": "user", "content": question}, {"role": "assistant", "content": reply})


def coaching_messages(frozen):
    # Archived lessons are available to the reader by retrieval only. Replaying
    # them here would expose every lesson even with lookup switched off.
    coaching = frozen["coaching"]
    archived = set(coaching.get("logic_sources", ()))
    return [message for turn in coaching["turns"] if turn["source"] not in archived
            for message in _pair(turn["feedback"], turn["reflection"])]


def _outcome(attempt, revised, stop):
    if instruction := attempt.get("scope_return"):
        revision = attempt["revision"]
        return {"case_outcome": "assignment_not_applied", "feedback": instruction,
                "source": "author" if revision["issue"] == "author_deferred" else "editor",
                "issue": revision["issue"], "reason": revision["reason"]}
    result = {"case_outcome": "returned_for_revision" if revised else stop}
    if revised and (edit := attempt.get("revision", {}).get("passage_edit")):
        result["applied_edit"] = edit
        if observation := attempt["revision"].get("author_observation"):
            result["author_observation"] = observation
    if delivery := attempt.get("delivery"):
        # This observation came from a separate blind check, not a call by the lead.
        result["delivery"] = {key: delivery[key] for key in ("status", "passed", "raw_response")
                              if key in delivery}
    return result


def review_history_messages(attempts, *, stop=None, version=2, tool_history=True):
    """Replay the lead's own turns. Without a stop the next revision is awaiting review."""
    messages = []
    for index, attempt in enumerate(attempts):
        observation = attempt["observation"]
        details = observation.get("response_details") or {}
        native = tool_history and "leader_turns" in details
        # A dispute can have both real submissions but no adopted action. Keep the
        # exchange and its unresolved outcome, never turn it into an approval.
        submitted = observation.get("status") == "observed" and observation.get("action")
        disputed = native and observation.get("status") == "disputed" and stop is not None
        if not (submitted or disputed):
            continue
        revised = stop is None or index + 1 < len(attempts)
        outcome = _outcome(attempt, revised, stop)
        if not native:
            # Keep frozen dialogue snapshots byte-compatible. JSON-only reviewers also
            # answered in text and have no tool ids to replay.
            dialogue = [m for m in attempt["payload"]["messages"] if m["role"] in {"user", "assistant"}]
            if version < 2:
                prior = {"previous_candidate": dialogue, "case_outcome": stop}
            else:
                prior = {"previous_candidate": review_document(dialogue), **outcome}
                if "applied_edit" in prior and stop is not None:
                    prior["subsequent_outcome"] = stop
            messages.extend(_pair(_encode(prior), _encode(observation["raw_response"])))
            continue
        turns = details["leader_turns"]
        calls = pending_review_calls(turns)
        if not calls or len(calls) != 1 or not calls[0].get("id"):
            continue
        # A simultaneous learn already has its own receipt. Only the editor's
        # decision still awaits the workflow outcome.
        # The blind solution is case-local. Replay the paired calls on a revision,
        # but never teach the next reader a previous case's independent solution.
        if stop is None and details.get("reading_basis_history"):
            messages.extend(deepcopy(details["reading_basis_history"]))
        messages.append(deepcopy(details["leader_request"]))
        messages.extend(deepcopy(turns))
        messages.append({"role": "tool", "tool_call_id": calls[0]["id"], "content": _encode(outcome)})
    return messages


def _reader_turn(turn):
    # Checkpoints can sort object keys lexically. R1.10 must follow R1.9.
    visible = {"context": deepcopy(turn["context"])} if turn.get("context") else {}
    for field in ("user", "reasoning", "answer"):
        parts = turn[field]
        refs = sorted(parts, key=lambda key: int(key.rsplit(".", 1)[1]))
        visible[field] = "".join(parts[ref] for ref in refs)
    return visible


def reading_feedback_targets(row, findings):
    """Match a finding to the reviewed content, not an ordinal or a mutable final answer."""
    audit = row.get("guided_review") or {}
    if audit.get("target") != "sft" or (row.get("qa_contract") or {}).get("learning_goal") != "document_reading":
        return
    for attempt in audit["attempts"]:
        key = attempt["observation"].get("checkpoint", {}).get("candidate_sha256")
        if key not in findings:
            continue
        payload = attempt["payload"]
        if key != _digest(payload):
            raise ValueError("reading_feedback_candidate_changed")
        version = attempt["observation"].get("response_details", {}).get("fragment_version", 1)
        candidate = {"turns": review_document(payload["messages"], version=version)}
        if payload.get("tools"):
            candidate["tools"] = payload["tools"]
        yield key, _digest(candidate)


def _reading_candidate(message):
    if message["role"] != "user":
        return None
    try:
        request = json.loads(message["content"])
    except (TypeError, json.JSONDecodeError):
        return None
    if (isinstance(request, dict) and request.get("assessment") == "guided_review"
            and request.get("reading_review_version") == 2):
        return request.get("candidate")
    return None


def attach_reading_feedback(messages, targets, findings):
    """Add notes after the paired calls, bound to the particular draft the lead actually saw."""
    attached = {}
    for index, message in enumerate(messages):
        candidate = _reading_candidate(message)
        if not candidate:
            continue
        key = targets.get(_digest(candidate))
        if key:
            if key in attached:
                raise ValueError("ambiguous_reading_feedback")
            attached[key] = index
    if attached.keys() != findings.keys():
        raise ValueError("reading_feedback_outside_history")
    # Keep the original question, checks and paired tool receipts together.
    for key, index in reversed(attached.items()):
        end = index + 1
        while end < len(messages) and messages[end]["role"] != "user":
            end += 1
        messages.insert(end, {"role": "user", "content": _encode({"subsequent_reader_feedback": findings[key]})})


def _reading_history(exchange, *, hide_grades=False):
    """Project a closed reading case for a different task, never for a retry.

    Keep the actual reviewed texts, checks, decisions, edits and paired tool
    IDs. Proposed lessons live in the experience store, where they may be
    withheld. They are not examples to teach by replaying raw tool arguments.
    """
    if not exchange or exchange[0]["role"] != "user":
        return exchange
    try:
        request = json.loads(exchange[0]["content"])
    except (TypeError, json.JSONDecodeError):
        return exchange
    if (not isinstance(request, dict) or request.get("assessment") != "guided_review"
            or request.get("reading_review_version") != 2):
        return exchange
    projected = deepcopy(exchange)
    for message in projected:
        if message["role"] != "assistant":
            continue
        message.pop("reasoning_content", None)
        for call in message.get("tool_calls") or ():
            function = call["function"]
            if function["name"] == "learn":
                # Retain the call and its paired receipt, not an unadopted lesson.
                function["arguments"] = _encode({"lesson": "[pending]"})
                continue
            admission = hide_grades and function["name"] == "admit"
            if not admission and function["name"] != "submit_guided_review":
                continue
            try:
                fields = json.loads(function["arguments"])
            except (TypeError, json.JSONDecodeError):
                # An opaque submission cannot be separated safely. Never split
                # its call and receipt or remove it from the original journal.
                return []
            if not isinstance(fields, dict):
                return []
            if admission:
                # Include checks from failed submissions too, without teaching
                # the next task the model's own, unverified grade distribution.
                # A verdict's prose can repeat a grade even when its grade
                # field is absent. The paired evidence lives in checks.
                function["arguments"] = _encode({"checks": fields.get("checks", [])})
            elif fields.get("memory_items"):
                function["arguments"] = _encode({**fields, "memory_items": []})
    return projected


class GoalConversation:
    """One lead thread per goal, rebuilt from ordered receipts. Never nest production_context."""

    def __init__(self, frozen):
        self.version = frozen["version"]
        self.tool_history = frozen.get("tool_history") == 1
        self.seed = frozen["digest"]
        self.taught = len(frozen["coaching"]["turns"])
        self.seen = self.size = 0
        self.history = deque()
        self.failures = deque(maxlen=4)
        self.edit_digest = None

    def bind_edit(self, identity, edit, observation):
        """Include rejected and evicted edit outcomes in the identity of a later retrospective."""
        self.edit_digest = _digest([self.edit_digest, identity, edit["thread_sha256"], observation])

    def report_failure(self, row, observation=None):
        """Failures without a usable submission are events, never simulated leader replies."""
        if self.version < 2:
            return
        event = {"id": row["id"], "reason": row.get("reason") or "unassessed"}
        if observation:
            event["submission"] = observation.get("error") or observation["status"]
        self.failures.append(event)

    def remember(self, audit):
        # A supervised manuscript stays available for re-review in its own
        # thread. Even the lead's tool arguments can quote the private notes.
        if any(a["observation"].get("discussion") for a in audit["attempts"]):
            return
        exchange = review_history_messages(audit["attempts"], stop=audit["stop"],
                                           version=self.version, tool_history=self.tool_history)
        if not exchange:
            return
        if self.tool_history:
            # Include native reasoning, provider state and function arguments in the window.
            size = len(json.dumps(exchange, ensure_ascii=False).encode())
        else:
            size = sum(len(message["content"].encode()) for message in exchange)
        self.seen += 1
        self.history.append((size, _digest(exchange), exchange))
        self.size += size
        # Bound working memory in long runs. Evict only entire cases, including all revisions.
        # Original messages and decisions remain in the authenticated review receipts.
        while self.size > 256 * 1024:
            self.size -= self.history.popleft()[0]

    def snapshot(self):
        journal = [self.seed, *(key for _, key, _ in self.history)]
        if self.edit_digest:
            journal.append(self.edit_digest)
        return {"taught": self.taught, "seen": self.seen, "retained": len(self.history),
                **({"recent_failures": list(self.failures)} if self.failures else {}),
                "digest": _digest(journal)}

    def reading_contrasts(self):
        """Project only the reader's task and the compared works from retained, paired calls."""
        groups = []
        for _, _, exchange in self.history:
            versions = {}
            for message in exchange:
                candidate = _reading_candidate(message)
                if not candidate:
                    continue
                work = [_reader_turn(turn) for turn in candidate["turns"]]
                versions[_digest(work)] = work
            if versions:
                groups.append([versions[key] for key in sorted(versions)])
        return groups

    def messages(self, frozen, *, available=None, reading_history=False, hide_grades=False):
        messages = coaching_messages(frozen)
        if available is not None:
            available -= sum(len(m["content"].encode()) for m in messages)
        retained = []
        accounted_tools = False
        for size, _, exchange in reversed(self.history):
            if reading_history:
                view = _reading_history(exchange, hide_grades=hide_grades)
                if not view:
                    continue
                if view is not exchange:
                    exchange = view
                    size = len(json.dumps(exchange, ensure_ascii=False).encode())
            if available is not None:
                if self.tool_history and not accounted_tools and any(m["role"] == "tool" for m in exchange):
                    available -= 1024
                    accounted_tools = True
                # Account for the continuity object of each tool message too.
                available -= size + 3 * len(exchange)
                if available < 0:
                    break
            retained.append(exchange)
        for exchange in reversed(retained):
            messages.extend(deepcopy(exchange))
        return messages
