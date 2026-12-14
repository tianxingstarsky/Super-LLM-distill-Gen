"""One native author per turn, with cumulative hints and isolated delivery checks."""
import json

from lib.contexts.datasets.contracts import formal_answer_record
from lib.contexts.review.contracts import (
    delivery_document, delivery_feedback, delivery_schema, grounded_revision_hint, inspect_delivery,
)
from lib.domain.workflow_quality import conversation_issue, text_issue
from lib.domain.training_surface import training_surface_issue
from lib.prompts.answer_delivery import (
    AUTHOR_DIALOGUE_V2, AUTHOR_DIALOGUE_V3, AUTHOR_V1, AUTHOR_V2, DELIVERY_V1, DELIVERY_V2, DELIVERY_V3, DELIVERY_VERSION,
    EARLIER_REPLY_BOUNDARY_V1, EARLIER_REPLY_V1, RATIONALE_V1, REVISION_V2,
    delivery_practice, practice_messages, revision_context,
)
from lib.prompts.open_qa import open_qa_system
from .open_conversation import _sample_id


FIRST_NATIVE_OPEN_VERSION = "open-qa/2/answer-delivery/1"
PRACTICE_OPEN_VERSION = "open-qa/2/answer-delivery/2"
NATIVE_OPEN_VERSION = "open-qa/2/" + DELIVERY_VERSION


def guide_open_conversation(model, facts, questions, rounds, *, version=NATIVE_OPEN_VERSION):
    if version not in (FIRST_NATIVE_OPEN_VERSION, PRACTICE_OPEN_VERSION, NATIVE_OPEN_VERSION):
        raise ValueError("invalid_open_delivery_version")
    coached = version != FIRST_NATIVE_OPEN_VERSION
    indexed = version == NATIVE_OPEN_VERSION
    examples = AUTHOR_DIALOGUE_V3 if indexed else AUTHOR_DIALOGUE_V2
    inspection_prompt = DELIVERY_V3 if indexed else DELIVERY_V2 if coached else DELIVERY_V1
    history, receipts, hints, seen = [], [], [], set()

    def result(status):
        return {"status": status, "receipts": receipts, "messages": history}

    def respond(index):
        # Never supply the next request, the old reply, or historical reasoning.
        visible = formal_answer_record({"messages": history[:index]})["messages"]
        system = open_qa_system(facts, "author", followup=index > 1) + "\n" + (AUTHOR_V2 if coached else AUTHOR_V1)
        support = [h for h in hints if h["index"] == index]
        if support:
            system += "\n" + REVISION_V2 + "\n" + revision_context(support)
        earlier = indexed and any(h.get("reconsider") for h in support)
        if earlier:
            system += "\n" + EARLIER_REPLY_BOUNDARY_V1
        practice = EARLIER_REPLY_V1 if earlier else examples
        prefix = practice_messages(system, practice) if coached else [{"role": "system", "content": system}]
        answer, key = model.native_turn([*prefix, *visible],
                                        version=version + "/chronology/1" if earlier else version)
        receipts.append({"stage": "revision" if support else "author", "turn": (index+1)//2,
                         "key": key, "hints": support})
        if answer is None:
            return "incomplete_native_answer"
        reasoning = answer.get("reasoning_content") or answer.get("reasoning")
        message = {"role": "assistant", "content": answer["content"], "reasoning_content": reasoning}
        if index == len(history):
            history.append(message)
        else:
            history[index] = message
        if text_issue(reasoning):
            return "native_reasoning_missing_or_invalid"
        if any(tag in text for text in (reasoning, answer["content"]) for tag in ("<think>", "</think>", "<|im_")):
            return "inline_control_marker"
        return conversation_issue(history) or training_surface_issue(
            reasoning, answer["content"], visible_messages=visible, protocol_version=2)

    for question in questions:
        history.append({"role": "user", "content": question})
        if issue := respond(len(history)):
            return result(issue)

    for step in range(rounds + 1):
        fingerprint = _sample_id(history)
        if fingerprint in seen:
            return result("repeated_body")
        seen.add(fingerprint)
        for reasoning in (True, False):
            record = {"messages": history} if reasoning else formal_answer_record({"messages": history})
            system = open_qa_system(facts, "reviewer") + "\n" + inspection_prompt
            if reasoning:
                system += "\n" + RATIONALE_V1
            document = delivery_document(record, reasoning=reasoning)
            prefix = (practice_messages(system, delivery_practice(reasoning=reasoning, indexed=indexed)) if coached
                      else [{"role": "system", "content": system}])
            schema = delivery_schema(reasoning=reasoning, turns=document["turns"], retain_by_id=indexed)
            review, key = model.native_turn([*prefix,
                {"role": "user", "content": json.dumps(document, ensure_ascii=False)}],
                version=version, schema=schema)
            check = {"stage": "reasoning" if reasoning else "delivery", "key": key}
            receipts.append(check)
            if review is None:
                return result("incomplete_" + check["stage"] + "_review")
            try:
                inspection = inspect_delivery(json.loads(review["content"]), record,
                                              reasoning=reasoning, retain_by_id=indexed)
            except ValueError:
                return result("invalid_" + check["stage"] + "_review")
            check.update(inspection)
            if not inspection["passed"]:
                break
        else:
            return result("accepted")
        if step == rounds:
            return result("round_limit")
        hint = grounded_revision_hint("multiturn", {"messages": history},
                                      delivery_feedback(inspection, record, retain_by_id=indexed),
                                      {}, facts=facts)
        if not hint or hint in hints:
            return result("unsubstantiated_guidance" if not hint else "repeated_guidance")
        hints.append(hint)
        if issue := respond(hint["index"]):
            return result(issue)
