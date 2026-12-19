"""One SFT author writes a working draft and develops it using authenticated quotations."""
from copy import deepcopy
import json

from ..domain.dialogue import dialogue_digest
from ..domain.reading_composition import compose_passages, reading_tool


def compose_reading(port, identity, task, guidance, passage, policy):
    if policy["version"] != 1:
        raise ValueError("unsupported_reading_composition")
    messages = port.reading_messages(task, guidance + "\n" + policy["instruction"])
    thread = deepcopy(messages)
    audit = {"version": 1, "source_sha256": dialogue_digest(passage),
             "status": "incomplete", "turns": [], "semantic_support": "not_assessed"}
    quotes = None
    seen = set()
    details = {}
    # Two successful calls, with one shared opportunity to correct a tool argument.
    for turn in range(3):
        tool = reading_tool(drafting=quotes is None)
        response = port.reading_turn([identity, "reading_composition_v1", turn], deepcopy(thread), [tool])
        reply = response["assistant"]
        details = response.get("response_details") or {}
        calls = reply.get("tool_calls") or []
        record = {"tool": tool["function"]["name"], "request_sha256": dialogue_digest(thread),
                  "response_sha256": dialogue_digest(reply)}
        audit["turns"].append(record)
        if (details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls")
                or not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict)
                or not isinstance(calls[0].get("id"), str) or not calls[0]["id"] or calls[0]["id"] in seen):
            record["issue"] = "reading_invalid_tool_turn"
            break
        call_id = calls[0]["id"]
        seen.add(call_id)
        thread.append(reply)
        try:
            pair, located, usage = compose_passages(reply, tool, passage, quotes)
        except ValueError as error:
            record["issue"] = str(error)
            feedback = {"issue": str(error), "message": (
                "草稿未写入。用原文中唯一的连续片段作 start，结尾不明确可把完整引文填入 start 并留空 end。跨段分开引用，推导内用 [[1]] 等标明位置。"
                if quotes is None else "终稿未写入。请使用草稿回执中存在的编号，保留推导里的实文依据和完整答复。")}
        else:
            record["mentions"] = usage
            if quotes is not None:
                audit.update(status="composed", content_sha256=dialogue_digest([pair["reasoning"], pair["answer"]]))
                # The provider submitted a function call, never an assistant utterance with the composed text.
                details = {**details, "author_session": {**response["author_session"],
                                                         "reading_submission": deepcopy(reply)}}
                return pair, details, audit
            quotes = located
            audit.update(draft=pair, quotes=quotes)
            feedback = {"draft": pair, "quotes": {i: q["text"] for i, q in enumerate(quotes, 1)},
                        "message": "引文按原文写入。对照实际含义，展开推导并完成答复。"}
        thread.append({"role": "tool", "tool_call_id": call_id,
                       "content": json.dumps(feedback, ensure_ascii=False)})
    return {"reasoning": "", "answer": ""}, details, audit
