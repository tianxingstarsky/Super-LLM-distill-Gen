"""Ephemeral node-call policy; no new task or checkpoint representation."""
from dataclasses import dataclass
from typing import Any
from .reading_session import READING_PROMPTS


# Historical templates wrap just one prose field. Keep their streamed text
# and decode the envelope after completion. A plan, decision or evidence
# list, on the other hand, controls downstream work.
_TEXT_ENVELOPES = frozenset({"workflow.question_user", "workflow.corpus", "workflow.trim"})


@dataclass(frozen=True)
class NodeModelRequest:
    key: Any
    role: str
    prompt_id: str
    data: Any
    image: Any = None
    instruction: Any = None
    allow_reasoning_fallback: bool = True
    model_stage: str | None = None
    prompt_stage: str | None = None
    capture: bool = False
    reasoning_prefix: Any = None
    native_request_attempts: int | None = None
    structured_response_attempts: int | None = None
    review_exchange: tuple = ()
    response_schema: dict | None = None

    @property
    def structured_contract(self):
        """For JSON calls only. Plain answers, tool turns and prefill have their own transports."""
        if self.reasoning_prefix is not None:
            return None
        if self.response_schema is not None:
            return self.response_schema
        if (self.prompt_id == "workflow.document_vision" and isinstance(self.data, dict)
                and set(self.data) == {"source", "location"}):
            # Only plain transcription. Docling regions and visual checks have other contracts.
            return {"type": "object", "properties": {"text": {"type": "string"},
                    "uncertain": {"type": "boolean"}}, "required": ["text", "uncertain"],
                    "additionalProperties": False}
        if self.prompt_id in _TEXT_ENVELOPES:
            return None
        return {"type": "object"}

    @property
    def image_values(self):
        return ([self.image] if isinstance(self.image, str) else self.image) if self.image is not None else []

    def validate(self):
        quote_recovery = (self.prompt_id == "workflow.preference_design_check" and self.prompt_stage == "preference"
                          and isinstance(self.data, dict) and self.data.get("repair_check_version") == 1
                          and isinstance(self.key, list) and self.key[:1] == ["revision_quote_refs_v1"])
        if self.review_exchange and ((self.prompt_id != "workflow.review_score" and not quote_recovery)
                or self.model_stage != "review"
                or [m["role"] for m in self.review_exchange] != ["assistant", "system"]):
            raise ValueError("invalid_review_continuation")
        images = self.image_values
        if (not isinstance(images, list) or len(images) > 8
                or any(not isinstance(value, str) or not value for value in images)):
            raise ValueError("invalid_document_images")
        attempts = self.native_request_attempts
        if attempts is not None and (self.prompt_id not in {"workflow.cot_native_answer", "workflow.cot_native_joint", "workflow.conversation_reasoning", "workflow.conversation_reasoning_hints", *READING_PROMPTS}
                or type(attempts) is not int or not 1 <= attempts <= 10):
            raise ValueError("invalid_model_request_attempts")
        attempts = self.structured_response_attempts
        if attempts is not None and (self.prompt_id in {"workflow.cot_native_answer", "workflow.cot_native_joint", "workflow.conversation_reasoning", "workflow.conversation_reasoning_hints", *READING_PROMPTS}
                or type(attempts) is not int or not 1 <= attempts <= 10):
            raise ValueError("invalid_structured_response_attempts")


def request_role(recipe, stage, role):
    if (recipe.get("review_repair") is not None and role == "jev"
            and stage in {"sft", "multiturn", "preference", "cot", "trim"}):
        return "generation"
    return role


def validate_captured_response(value):
    if (not isinstance(value, dict) or value.get("model_json_response_version") != 1
            or set(value) != {"model_json_response_version", "data", "response_details"}
            or not isinstance(value["response_details"], dict)):
        raise ValueError("checkpoint_integrity_error")
