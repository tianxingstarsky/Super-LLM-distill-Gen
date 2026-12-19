"""One SFT author writes a working draft and develops it using authenticated quotations."""
from copy import deepcopy
import json

from ..domain.dialogue import dialogue_digest
from ..domain.reading_composition import compose_passages, index_passage, reading_tool


def compose_reading(port, identity, task, guidance, passage, policy):
    version = policy["version"]
    if version not in (1, 2):
        raise ValueError("unsupported_reading_composition")
    indexed = version == 2
    audit = {"version": version, "source_sha256": dialogue_digest(passage),
             "status": "incomplete", "turns": [], "semantic_support": "not_assessed"}
    author_v3 = indexed and policy.get("author_version") == 3
    instruction = guidance + "\n" + policy["instruction"]
    if author_v3:
        audit["author_version"] = 3
        signal = port.reading_attention()
        if signal and (note := policy["attention"].get(signal["signal"])):
            audit["prior_attention"] = signal
            instruction += "\n" + note
    thread = deepcopy(port.reading_messages(task, instruction))
    quotes = None
    if indexed:
        numbered, quotes = index_passage(passage, segmenter=policy.get("segmenter"))
        if segmenter := policy.get("segmenter"):
            audit.update(segmenter=segmenter, catalog_sha256=dialogue_digest(quotes))
        message = next((m for m in reversed(thread) if m["role"] == "user"), None)
        if not message or passage not in message["content"]:
            audit["issue"] = "reading_source_not_visible"
            return {"reasoning": "", "answer": ""}, {}, audit
        message["content"] = message["content"].replace(passage, numbered, 1)
        audit["passage_count"] = len(quotes)
        audit["quotes"] = {}
    seen = set()
    details = {}
    # Two successful calls, with one shared opportunity to correct a tool argument.
    for turn in range(3):
        drafting = "draft" not in audit
        tool = reading_tool(drafting=drafting, indexed=indexed)
        response = port.reading_turn([identity, f"reading_composition_v{version}", turn], deepcopy(thread), [tool])
        reply = response["assistant"]
        details = response.get("response_details") or {}
        calls = reply.get("tool_calls") or []
        record = {"tool": tool["function"]["name"], "request_sha256": dialogue_digest(thread),
                  "response_sha256": dialogue_digest(reply)}
        if indexed:
            record["phase"] = "draft" if drafting else "finish"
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
            placements = {} if drafting and policy.get("preview_insertions") else None
            pair, located, usage = compose_passages(reply, tool, passage, quotes, indexed=indexed,
                                                   placements=placements)
        except ValueError as error:
            record["issue"] = str(error)
            feedback = {"issue": str(error), "message": (
                f"没有写入。请提交 reasoning 和 answer 两个正文。推导里用选段中的标记嵌入原句，可用标记为 [S1] 到 [S{len(quotes)}]。"
                if indexed else
                "草稿未写入。用原文中唯一的连续片段作 start，结尾不明确可把完整引文填入 start 并留空 end。跨段分开引用，推导内用 [[1]] 等标明位置。"
                if quotes is None else "终稿未写入。请使用草稿回执中存在的编号，保留推导里的实文依据和完整答复。")}
        else:
            record["mentions"] = usage
            if indexed:
                for index in usage["reasoning"] + usage["answer"]:
                    audit["quotes"][str(index)] = located[index - 1]
            if not drafting:
                audit.update(status="composed", content_sha256=dialogue_digest([pair["reasoning"], pair["answer"]]))
                # The provider submitted a function call, never an assistant utterance with the composed text.
                details = {**details, "author_session": {**response["author_session"],
                                                         "reading_submission": deepcopy(reply)}}
                return pair, details, audit
            quotes = located
            audit["draft"] = pair
            if not indexed:
                audit["quotes"] = quotes
                feedback = {"draft": pair, "quotes": {i: q["text"] for i, q in enumerate(quotes, 1)},
                            "message": "引文按原文写入。对照实际含义，展开推导并完成答复。"}
            else:
                # The numbered passage stays in the author's request. Return just the selected originals.
                feedback = {"quotes": {f"[S{k}]": q["text"] for k, q in audit["quotes"].items()}}
                notes = [policy["draft_feedback"]]
                if set(usage["reasoning"]).intersection(usage["answer"]):
                    notes.append(policy["reuse_feedback"])
                if placements:
                    feedback["draft_links"] = placements
                    if any(len(seq) > len(set(seq)) for seq in usage.values()):
                        notes.append(policy["repeat_feedback"])
                if not author_v3 and (signal := port.reading_attention()):
                    audit["prior_attention"] = signal
                    notes.append(policy["scope_feedback"])
                feedback["message"] = "\n".join(notes)
        thread.append({"role": "tool", "tool_call_id": call_id,
                       "content": json.dumps(feedback, ensure_ascii=False)})
    return {"reasoning": "", "answer": ""}, details, audit
