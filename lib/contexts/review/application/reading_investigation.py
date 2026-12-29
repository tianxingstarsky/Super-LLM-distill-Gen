"""Let the lead gather evidence in its own conversation, before submitting a decision."""
import json

from jsonschema import Draft202012Validator

from lib.contexts.models.contracts import ModelJSONError
from ..domain.candidate_content import candidate_digest
from ..domain.reading_attribution import locate_reader_quote, locate_retrieved_quote, trace_claims
from ..domain.reading_commands import pending_review_calls


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _invalid(details):
    invalid = ModelJSONError(1)
    invalid.response_details = details
    return invalid


def _statement_errors(schema, statements):
    validator = Draft202012Validator(schema)
    errors = {}
    for i, statement in enumerate(statements, 1):
        issues = [e.message for e in validator.iter_errors(statement)]
        if not issues:
            issues = [field for field in ("derivation", "conclusion") if not statement[field].strip()]
        if issues:
            errors[f"S{i}"] = issues
    return errors


class ReadingInvestigation:
    def __init__(self, policy, source, python, checkpoint, check_cancel, *, recall=None):
        self.recall = recall
        self.logic = policy.get("logic_rag")
        self.logic_receipt = None
        self.tools = policy["tools"]
        self.reading = policy.get("independent_reading") or {}
        self.repair_note = policy.get("basis_repair")
        self.alignment = policy.get("alignment")
        self.probe = policy.get("alignment_probe")
        self.probe_review = policy.get("probe_review")
        self.probe_followup = policy.get("probe_followup")
        self.contrasts = []
        self.history = []
        self.draft_lines = {}
        self.search_document = None
        self.document_hits = []
        self.remaining = policy["rounds"]
        self.source = source
        self.python = python
        self.checkpoint = checkpoint
        self.check_cancel = check_cancel
        self.lessons = []
        self.allow_parallel_learning = False
        self.lesson_receipts = []
        self.schemas = {t["function"]["name"]: Draft202012Validator(t["function"]["parameters"])
                        for t in self.tools}

    def bind_draft(self, turns, *, scope, search_document=None):
        """Annotations belong to this review conversation, never to the training transcript."""
        self.search_document = search_document
        self.scope_digest = candidate_digest(scope)
        self.draft_lines = {ref: text for turn in turns for field in ("user", "reasoning", "answer")
                            for ref, text in turn[field].items()}

    def enable_editor(self, tools, payload, *, allow_parallel_learning=False):
        self.tools = [*self.tools, *tools]
        self.schemas.update({t["function"]["name"]: Draft202012Validator(t["function"]["parameters"])
                             for t in tools})
        self.editor_payload = payload
        self.allow_parallel_learning = allow_parallel_learning

    def editor_action(self, assistant):
        decisions = pending_review_calls([assistant, *self.lesson_receipts])
        if len(decisions) != 1:
            guidance = "本次没有写入。请只提交一个决定。"
            if self.editor_payload.get("edit_access", "full") == "full":
                guidance += "若要同时修正多处，用 delegate_revision 的 defect 和 also_repair 一并指定。"
            raise ValueError(guidance)
        return decisions[0]

    def establish_basis(self, payload, ask):
        """Start from a positive projection. No candidate, schema refs, coaching or old verdicts."""
        turn, = payload["candidate"]["turns"]
        lines = turn["user"]
        packet = {"assessment": "independent_reading", "user": lines, "source_access": payload["source_access"]}
        request = [{"role": "system", "content": self.reading["instruction"]},
                   {"role": "user", "content": _encode(packet)}]
        tool = self.reading["tool"]

        version = self.reading["version"]
        key = [f"independent_reading_v{version}", candidate_digest([packet, self.reading, self.tools, self.remaining])]
        basis, details, assistant = ask(key, request, tool, self._capture, consult=True)
        call_id = assistant["tool_calls"][0].get("id")
        schema = tool["function"]["parameters"]
        if version == 2:
            if not call_id or not Draft202012Validator(schema).is_valid(basis) or not basis["judgment"].strip():
                raise _invalid(details)
            recorded = {"status": "recorded", "next": "manuscript"}
            if self.recall:
                judgment = basis["judgment"]
                self.logic_receipt = self.checkpoint(
                    ["reading_logic_v1", candidate_digest([self.logic, judgment])],
                    lambda: self.recall(judgment))
                if matches := self.logic_receipt["matches"]:
                    recorded["logic_memory"] = {"purpose": self.logic["purpose"],
                                                "reflections": [m["reflection"] for m in matches]}
            self._receipt(call_id, recorded)
            return self.history
        statements = basis.get("statements") if isinstance(basis, dict) else None
        if not call_id or not isinstance(statements, list) or not statements or set(basis) != {"statements"}:
            raise _invalid(details)
        item = schema["properties"]["statements"]["items"]
        amendment = {}
        if self.repair_note and (errors := _statement_errors(item, statements)):
            amendment, details, call_id = self._amend(request[0], call_id, item, errors, ask)
            basis = {"statements": [amendment.get(f"S{i}", s) for i, s in enumerate(statements, 1)]}
        if (not call_id or not Draft202012Validator(schema).is_valid(basis)
                or any(not s["derivation"].strip() or not s["conclusion"].strip() for s in basis["statements"])):
            raise _invalid(details)
        locations = []
        for index, statement in enumerate(basis["statements"], 1):
            sources = []
            for quote in statement["quotes"]:
                source = {"reader": locate_reader_quote(lines, quote)}
                if packet["source_access"]["scope"] == "document":
                    source["document"] = self.source.citation(quote)
                sources.append(source)
            locations.append({"statement": index, "locations": sources})
        self._receipt(call_id, {"citations": locations, **({"amended": list(amendment)} if amendment else {})})
        if self.alignment:
            self._align(request[0], turn, locations, ask)
        return self.history

    def _align(self, system, turn, citations, ask):
        """Reveal only the text under review, without the author's edits or proposed verdict."""
        packet = {"assessment": "manuscript_alignment", "statement_ids": [f'S{c["statement"]}' for c in citations],
                  "manuscript": {k: turn[k] for k in ("reasoning", "answer")}}
        if self.probe:
            packet["assignment"] = self.probe
        draft = {"role": "user", "content": _encode(packet)}
        key = ["trace_reading_claims_v1", candidate_digest([self.history, draft])]
        raw, details, reply = ask(key, [system, *self.history, draft], self.alignment, self._capture,
                                  consult=bool(self.probe))
        call_id = reply["tool_calls"][0].get("id")
        if (not call_id or not Draft202012Validator(self.alignment["function"]["parameters"]).is_valid(raw)
                or not raw["claims"] or any(not c["quote"].strip() or not c["derivation"].strip() for c in raw["claims"])):
            raise _invalid(details)
        notes = trace_claims(turn, raw["claims"], citations)
        receipt = {"annotations": notes}
        if self.probe_review:
            probes = [{"claim": i, "probe": c["probe"]} for i, c in enumerate(raw["claims"], 1)
                      if c.get("probe", "").strip()]
            if probes:
                receipt.update(contrasts=probes, question=self.probe_review)
                if self.probe_followup:
                    self.contrasts = [{**p, "quote": raw["claims"][p["claim"] - 1]["quote"]} for p in probes]
        self._receipt(call_id, receipt)

    def _receipt(self, call_id, value):
        self.history.append({"role": "tool", "tool_call_id": call_id, "content": _encode(value)})

    def _amend(self, system, call_id, item, errors, ask):
        """Correct only malformed statements before the author or the verdict becomes visible."""
        self._receipt(call_id, {"invalid_items": errors})
        schema = {"type": "object", "properties": dict.fromkeys(errors, item),
                  "required": list(errors), "additionalProperties": False}
        tool = {"type": "function", "function": {"name": "amend_reading_basis", "strict": True,
                "description": self.repair_note, "parameters": schema}}
        key = ["reading_basis_amend_v1", candidate_digest(self.history)]
        patch, details, reply = ask(key, [system, *self.history], tool, self._capture)
        if not Draft202012Validator(schema).is_valid(patch):
            raise _invalid(details)
        return patch, details, reply["tool_calls"][0].get("id")

    def _capture(self, messages, reply):
        self.history = [*messages[1:], reply]

    def observe(self, call):
        """Run a registered evidence tool in the same scope as the original reader."""
        return self._observation_text(call)

    def restore_observations(self, turns):
        """Rehydrate the reader from saved receipts without executing a tool."""
        for assistant, receipt in zip(turns[::2], turns[1::2]):
            call, = assistant["tool_calls"]
            if receipt["tool_call_id"] != call["id"]:
                raise ValueError("review_receipt_mismatch")
            name = call["function"]["name"]
            if name == "search_source" and self.search_document:
                self.document_hits.extend(json.loads(receipt["content"]).get("document_hits", ()))
            if name == "learn" and json.loads(receipt["content"]).get("status") == "proposed":
                lesson = json.loads(call["function"]["arguments"])["lesson"].strip()
                if lesson not in self.lessons:
                    self.lessons = [*self.lessons, lesson]

    def _observation_text(self, call):
        name = call["function"]["name"]
        if name not in self.schemas:
            return _encode({"ok": False, "issue": "Submit the decision separately after reading the observations."})
        try:
            args = json.loads(call["function"]["arguments"])
        except (TypeError, ValueError):
            return _encode({"ok": False, "issue": "Invalid arguments", "expected": self.schemas[name].schema})
        if not self.schemas[name].is_valid(args):
            return _encode({"ok": False, "issue": "Invalid arguments", "expected": self.schemas[name].schema})

        if name == "mark_evidence":
            ref = args["ref"]
            if ref not in self.draft_lines or not args["note"].strip():
                return _encode({"ok": False, "issue": "unknown_ref_or_empty_note"})
            # A successful location is not a judgment of entailment.
            location = self.source.citation(args["quote"]) if args["quote"].strip() else None
            if location and location.get("issue") == "quote_not_found" and self.document_hits:
                location = locate_retrieved_quote(self.document_hits, args["quote"])
            if location and not location["ok"]:
                return _encode({"ref": ref, "draft": self.draft_lines[ref], "citation": location,
                                "noted": False, "decision": None,
                                "hint": "未定位到唯一出处。quote 用原文或检索命中的原话，稿件译文可放在 note。"})
            return _encode({"ref": ref, "draft": self.draft_lines[ref], "citation": location,
                            "noted": True, "decision": None})

        if name == "compare_revision":
            revisions = self.editor_payload.get("prior_revisions")
            if revisions:
                prior = revisions[-1]
                return _encode({"before": prior["draft"], "after": self.editor_payload["candidate"]["turns"],
                                "edit": prior.get("applied_edit"), "author": prior.get("author_observation")})
            return _encode({"draft_changes": self.editor_payload.get("draft_changes", {})})
        if name == "learn":
            lesson = args["lesson"].strip()
            if not lesson or "\x00" in lesson:
                return _encode({"ok": False, "issue": "empty_lesson"})
            if lesson not in self.lessons:
                # Earlier submissions keep the lessons recorded at their own turn.
                self.lessons = [*self.lessons, lesson]
            return _encode({"status": "proposed", "adopted": False})

        def execute():
            if name == "search_source":
                result = self.source.search(**args)
                if self.search_document and result["ok"] and args["mode"] == "rag":
                    result["document_hits"] = self.search_document(args["query"])
                return result
            if name == "read_source":
                return self.source.read(**args)
            if name == "check_python":
                return self.python(**args)
            raise ValueError("unknown_review_observation")

        self.check_cancel()
        identity = [self.source.source_sha256, name, candidate_digest(args)]
        if self.draft_lines:
            # A focus passage alone cannot identify the surrounding document or record.
            identity.append(self.scope_digest)
            value = self.checkpoint(["document_observation_v1", *identity], lambda: _encode(execute()))
            if name == "search_source" and self.search_document:
                self.document_hits.extend(json.loads(value).get("document_hits", ()))
            return value
        if self.reading:
            # Canonical storage reorders dictionaries. Preserve the exact tool message
            # so replay matches the next model request's checkpoint and cached prefix.
            return self.checkpoint(["reading_observation_text_v1", *identity], lambda: _encode(execute()))
        return _encode(self.checkpoint(["reading_observation_v1", *identity], execute))

    def resume_submission(self, messages):
        # A saved submission is still untrusted. Return it to the normal parser,
        # including its original lookup dialogue for any *missing* fields.
        replay = getattr(self, "recorded_submission", None)
        if replay:
            self.recorded_submission = None
            history, details = replay
            if history and history[-1].get("role") == "assistant":
                return [*messages, *history[:-1]], {"assistant": history[-1], "response_details": details}
            messages = [*messages, *history]
            self.history = history
            self.incomplete_lookup = {"assistant": {}, "response_details": details}
            self.remaining = max(0, self.remaining - sum(t["role"] == "assistant" for t in history))
        return messages, None

    def consult(self, messages, decision, request, capture):
        """Pair every call before the next turn. Never treat an observation as a verdict."""
        self.lesson_receipts = []
        actions = decision if isinstance(decision, list) else [decision]
        messages, replay = self.resume_submission(messages)
        if replay:
            return messages, replay
        while self.remaining:
            response = request(messages, [*actions, *self.tools])
            assistant = response["assistant"]
            calls = assistant.get("tool_calls", [])
            if not any(c["function"]["name"] in self.schemas for c in calls):
                return messages, response
            if self.allow_parallel_learning:
                # learn proposes a lesson without supplying evidence. Preserve the
                # provider's single assistant turn while the decision is validated.
                decisions = [c for c in calls if c["function"]["name"] != "learn"]
                if len(decisions) == 1 and decisions[0]["function"]["name"] in {
                        a["function"]["name"] for a in actions}:
                    self.lesson_receipts = [{"role": "tool", "tool_call_id": call["id"],
                                             "content": self._observation_text(call)}
                                            for call in calls if call["function"]["name"] == "learn"]
                    return messages, response
            self.remaining -= 1
            replies = [{"role": "tool", "tool_call_id": call["id"],
                        "content": self._observation_text(call)}
                       for call in calls]
            messages = [*messages, assistant, *replies]
            capture(messages[:-1], messages[-1])
        return messages, request(messages, actions)
