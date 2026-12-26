"""Bind original images to a single workflow worker, only at model transport."""
from contextlib import contextmanager

from .visual_sources import load_visual_sources


@contextmanager
def visual_scope(runtime, images):
    """Keep media out of text checkpoints, coaching history and other workers."""
    previous = getattr(runtime._local, "visual_inputs", None)
    runtime._local.visual_inputs = (tuple(images), load_visual_sources(runtime.path, images))
    try:
        yield
    finally:
        runtime._local.visual_inputs = previous


def visual_item(runtime, stage, item, action):
    record = item.get("record", item)
    images = record.get("images")
    if not images:
        return action(item)
    contract = record.get("qa_contract") or {}
    if contract.get("visual_images", images) != images:
        raise ValueError("training_image_binding_mismatch")
    with visual_scope(runtime, images):
        rows = action(item)
    if stage in {"sft", "multiturn"}:
        for row in rows:
            row["images"] = list(images)
    return rows


def visual_messages(runtime, messages, role, stage, *, readback=False):
    """Place pixels beside their user turn. Never mutate archived text messages."""
    active = getattr(getattr(runtime, "_local", None), "visual_inputs", None)
    if not active:
        return messages
    from lib.infrastructure.document_vision import require_vision_model
    references, urls = active
    stage = stage or runtime.stage
    prefix = f"{role}_" if role in {"judge", "jev"} else ""
    binding = runtime.recipe.get("node_models", {}).get(stage, {}).get(role, {})
    try:
        require_vision_model(runtime.root, {
            key: binding.get(key) or runtime.recipe.get(prefix + key) for key in ("backend", "model")})
    except ValueError as exc:
        if str(exc) == "document_model_vision_not_confirmed":
            raise ValueError("visual_sft_vision_required") from exc
        raise
    # Planner/reviewer requests may encode a task as a JSON envelope. Find
    # the actual image question first; otherwise attach to the current request.
    users = [i for i, m in enumerate(messages) if m["role"] == "user"]
    if not users:
        raise ValueError("visual_sft_user_message_missing")
    marker = "<image>\n" * len(urls)
    index = next((i for i in reversed(users) if isinstance(messages[i]["content"], str)
                  and messages[i]["content"].startswith(marker)), users[-1])
    content = messages[index]["content"]
    blocks = [{"type": "image_url", "image_url": {"url": uri}} for uri in urls]
    if isinstance(content, str):
        blocks.append({"type": "text", "text": content.removeprefix(marker)})
    else:
        blocks.extend(content)
    sent = list(messages)
    sent[index] = {**messages[index], "content": blocks}
    from lib.prompts.visual_dialogue import DIRECTOR_V1, REVIEW_V1
    note = None
    if stage == "director" and role == "generation":
        note = DIRECTOR_V1
    elif not readback and (stage == "review" or role in {"judge", "jev"}):
        note = runtime.recipe.get("visual_review", {}).get("verify", REVIEW_V1)
    if note and sent[0]["role"] == "system" and isinstance(sent[0]["content"], str):
        sent[0] = {**sent[0], "content": sent[0]["content"] + "\n" + note}
    runtime.event("visual_input", role=role, model_stage=stage, images=list(references))
    return sent
