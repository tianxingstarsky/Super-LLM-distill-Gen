"""Public reading context and private user simulation; no I/O or model calls."""
from copy import deepcopy
import re
from .dialogue import dialogue_digest

READING_PROMPTS = ("workflow.reading_scene", "workflow.reading_user", "workflow.reading_answer")
END_DIALOGUE = "<END_DIALOGUE>"


def has_public_reading_context(row):
    receipt = row.get("reading_session", {})
    messages = row.get("messages", [])
    if receipt.get("version") != 1 or not messages or messages[0].get("role") != "system":
        return False
    system = messages[0]
    prefix, marker, material = system.get("content", "").partition("\n\n<reading_material>\n")
    suffix = "\n</reading_material>"
    return bool(marker and prefix and material.endswith(suffix) and material[:-len(suffix)].strip()
        and dialogue_digest(system) == receipt.get("public_context_sha256")
        and dialogue_digest(material[:-len(suffix)]) == receipt.get("source_sha256"))


def reading_session_enabled(recipe):
    config = recipe.get("node_generation", {}).get("multiturn", {})
    return config.get("enabled") is True and config.get("reading_session") is True


def reading_source(unit, prepared):
    """A directed visibility boundary wins over the larger teacher source."""
    contract = unit.get("qa_contract")
    if contract is not None:
        if contract.get("qa_type") == "closed_book" or not contract.get("visible_context", "").strip():
            raise ValueError("reading_session_requires_visible_material")
        return contract["visible_context"]
    source = prepared.evidence_text if prepared.evidence_text is not None else unit.get("text")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("reading_session_requires_document")
    return source


def reading_context(template, source, instruction=""):
    # This exact system message is both generated against and exported.
    return [{"role": "system", "content": template + ("\n\n" + instruction if instruction else "")
             + "\n\n<reading_material>\n" + source + "\n</reading_material>"}]


def reviewed_opening(unit, rows, review_config):
    """Reuse only the current batch's reviewed, delivered SFT text, including any edits."""
    from lib.contexts.review.contracts import guided_release_valid
    from .native_answer_examples import dialogue_turn_audit
    from .targets import training_record
    if len(rows) != 1 or rows[0].get("status") != "eligible":
        return None
    row = rows[0]
    messages = row["messages"]
    if ((row.get("guided_review") or {}).get("target") != "sft"
            or not guided_release_valid(row, training_record("sft", row), review_config)
            or row["source_id"] != unit["source_id"] or row["qa_contract"] != unit["qa_contract"]
            or [m["role"] for m in messages if m["role"] != "system"] != ["user", "assistant"]
            or messages[-1]["role"] != "assistant" or not messages[-1].get("reasoning_content")):
        raise ValueError("sft_followup_opening_mismatch")
    audit = {"turn": 1, "end_message_index": len(messages) - 1, "repair_attempts": row["review_repair"]["attempts"],
             "native_generation": dialogue_turn_audit(row["native_generation"]),
             **{key: deepcopy(row[key]) for key in ("reasoning_origin", "reasoning_call", "reasoning_api_format",
                "provided_source_context", "generation_control") if key in row}}
    return deepcopy(messages), audit


def adaptive_opening(unit, rows, recipe):
    """Accept the current SFT author's actual first exchange, never an earlier draft."""
    from lib.contexts.review.contracts import guided_publication_valid
    from .native_answer_examples import dialogue_turn_audit
    from .targets import training_record

    if not rows or len(rows) != 1 or rows[0].get("status") != "eligible":
        return None
    row = rows[0]
    if row.get("guided_review") and row.get("semantic_status") != "revised_unreviewed":
        return reviewed_opening(unit, rows, recipe["review_repair"])
    # This is a continuation of the same task. The complete exchange will
    # receive its own review, without claiming approval of an ungraded edit.
    matches_unit = row.get("id") == unit["id"]
    if row.get("semantic_status") == "revised_unreviewed":
        if ((row.get("guided_review") or {}).get("target") != "sft"
                or not guided_publication_valid(row, training_record("sft", row), recipe["review_repair"])):
            raise ValueError("sft_followup_opening_mismatch")
        # A document patch gets its own candidate ID. Link it back to the
        # director's unit through both the parent and the authenticated draft.
        first = row["reviewed_first_draft"]["record"]
        matches_unit = matches_unit or row.get("parent_id") == first.get("id") == unit["id"]
    messages = row.get("messages", [])
    if (not matches_unit or row.get("source_id") != unit["source_id"]
            or row.get("qa_contract") != unit["qa_contract"]
            or [m["role"] for m in messages if m["role"] != "system"] != ["user", "assistant"]
            or messages[-1]["role"] != "assistant" or not messages[-1].get("content", "").strip()):
        raise ValueError("sft_followup_opening_mismatch")
    audit = {"turn": 1, "end_message_index": len(messages) - 1,
             "repair_attempts": (row.get("review_repair") or {}).get("attempts", 0),
             **{key: deepcopy(row[key]) for key in ("judge", "reasoning_origin", "reasoning_call",
                 "reasoning_api_format", "provided_source_context", "generation_control") if key in row}}
    if "native_generation" in row:
        audit["native_generation"] = dialogue_turn_audit(row["native_generation"])
    return deepcopy(messages), audit


def participant_history(messages, *, shared_images=0):
    """The simulated reader can see utterances, never an answerer's private fields."""
    history = [{"role": "assistant" if m["role"] == "user" else "user", "content": m["content"]}
               for m in messages if m["role"] in {"user", "assistant"}]
    if shared_images and history and history[0]["role"] == "assistant":
        # Flipping the speakers would otherwise put a literal image token on
        # the simulator's line and the pixels on the *answerer's* latest reply.
        marker = "<image>\n" * shared_images
        history[0]["content"] = history[0]["content"].removeprefix(marker)
        history.insert(0, {"role": "user", "content": marker +
            "这是双方正在看的图。你是带着自己的需求来问的人。接下来是你已经发过的话和对方的回答。"})
    return history


def simulator_messages(template, scene, source, messages, *, protocol_version=1):
    """Flip conversational roles as in tau2's user simulator; never share CoT."""
    system = template + "\n\n<scenario>\n" + scene + "\n</scenario>\n\n<reading_material>\n" + source + "\n</reading_material>"
    if protocol_version == 2:
        # The story planner read the document. The actor knows only the
        # selected situation, rather than becoming an all-document expert.
        system = "<scenario>\n" + scene + "\n</scenario>\n\n" + template
    history = participant_history(messages)
    if not history:
        history = [{"role": "user", "content": "对话开始。"}]
    return [{"role": "system", "content": system}, *history]


def reading_request_messages(prompt_id, template, task, instruction=None):
    if prompt_id == "workflow.reading_scene":
        return [{"role": "system", "content": template + ("\n\n" + task["experience"] if task.get("experience") else "")},
                {"role": "user", "content": task["material"] + "\n\n场景需求：\n" + task.get("brief", "")}]
    # The application has already assembled the exact public learner context
    # or isolated simulator history. Do not append private workflow metadata.
    return deepcopy(task["messages"])


def utterance_advisories(text):
    """Diagnostics, not a length-based quality certificate or hard quota."""
    issues = []
    if re.match(r"\s*(?:用户|User|Human)\s*[:：]", text, re.I):
        issues.append("simulator_role_label")
    if re.match(r"\s*(?:\d+[.)、]|第[一二三四五]+[题问])", text):
        issues.append("simulator_numbered_opening")
    return issues
