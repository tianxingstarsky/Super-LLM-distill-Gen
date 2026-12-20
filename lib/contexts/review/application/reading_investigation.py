"""Let the lead gather evidence in its own conversation, before submitting a decision."""
import json

from jsonschema import Draft202012Validator

from ..domain.candidate_content import candidate_digest


class ReadingInvestigation:
    def __init__(self, policy, source, python, checkpoint, check_cancel):
        self.tools = policy["tools"]
        self.remaining = policy["rounds"]
        self.source = source
        self.python = python
        self.checkpoint = checkpoint
        self.check_cancel = check_cancel
        self.schemas = {t["function"]["name"]: Draft202012Validator(t["function"]["parameters"])
                        for t in self.tools}

    def _observe(self, call):
        name = call["function"]["name"]
        if name not in self.schemas:
            return {"ok": False, "issue": "Submit the decision separately after reading the observations."}
        args = json.loads(call["function"]["arguments"])
        if not self.schemas[name].is_valid(args):
            return {"ok": False, "issue": "Invalid arguments", "expected": self.schemas[name].schema}

        def execute():
            if name == "search_source":
                return self.source.search(**args)
            if name == "read_source":
                return self.source.read(**args)
            if name == "check_python":
                return self.python(**args)
            raise ValueError("unknown_review_observation")

        self.check_cancel()
        key = ["reading_observation_v1", self.source.source_sha256, name, candidate_digest(args)]
        return self.checkpoint(key, execute)

    def consult(self, messages, decision, request, capture):
        """Pair every call before the next turn. Never treat an observation as a verdict."""
        while self.remaining:
            response = request(messages, [decision, *self.tools])
            assistant = response["assistant"]
            calls = assistant.get("tool_calls", [])
            if not any(c["function"]["name"] in self.schemas for c in calls):
                return messages, response
            self.remaining -= 1
            replies = [{"role": "tool", "tool_call_id": call["id"],
                        "content": json.dumps(self._observe(call), ensure_ascii=False, separators=(",", ":"))}
                       for call in calls]
            messages = [*messages, assistant, *replies]
            capture(messages[:-1], messages[-1])
        return messages, request(messages, [decision])
