"""Bind content-addressed training images to their original user turns."""
from lib.contexts.workflows.contracts import MAX_VISUAL_IMAGES, PREFERENCE_TARGETS, valid_visual_reference


def unsupported_visual_derivative(target, row, recipe):
    """Only versioned DPO pairs can reuse the original visual learner prompt."""
    if target == "dpo" and row.get("images"):
        return recipe.get("visual_sft_version") != 1 or recipe.get("visual_preference_version") != 1
    if recipe.get("visual_sft_version") != 1 or (target != "cot" and target not in PREFERENCE_TARGETS):
        return False
    contract = row.get("qa_contract")
    if row.get("images") or (isinstance(contract, dict) and contract.get("visual_images")):
        return True
    prompt = row.get("question" if target == "cot" else "prompt")
    if isinstance(prompt, str):
        return "<image>" in prompt
    return isinstance(prompt, list) and any(
        isinstance(turn, dict) and turn.get("role") == "user"
        and isinstance(turn.get("content"), str) and "<image>" in turn["content"]
        for turn in prompt)


def _user_image_counts(messages):
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError("invalid_training_image_record")
    counts = []
    for message in messages:
        content = message.get("content") or ""
        if not isinstance(content, str):
            raise ValueError("training_image_placeholder_mismatch")
        n = content.count("<image>")
        if message.get("role") == "user":
            counts.append(n)
        elif n:
            raise ValueError("training_image_placeholder_mismatch")
    return counts


def _prompt_counts(value):
    if isinstance(value, str):
        return [value.count("<image>")]
    return _user_image_counts(value)


def training_image_references(payload, record):
    """Check the exported view against the candidate and any upstream bindings."""
    if not isinstance(payload, dict):
        raise ValueError("invalid_training_image_record")
    images = payload.get("images", [])
    if (not isinstance(images, list) or len(images) > MAX_VISUAL_IMAGES
            or any(not valid_visual_reference(name) for name in images)):
        raise ValueError("invalid_training_image_reference")
    source = record.get("source_context") or {}
    if (not isinstance(source, dict) or images != record.get("images", [])
            or images != source.get("images", images)):
        raise ValueError("training_image_binding_mismatch")
    for contract in (record.get("qa_contract"), source.get("qa_contract")):
        if contract and (not isinstance(contract, dict) or contract.get("visual_images", images) != images):
            raise ValueError("training_image_binding_mismatch")
    if "prompt" in payload:
        counts = _prompt_counts(payload["prompt"])
        for side in ("chosen", "rejected"):
            # Only the shared prompt can refer to the original images.
            if any(_prompt_counts(payload.get(side))):
                raise ValueError("training_image_placeholder_mismatch")
    else:
        counts = _user_image_counts(payload.get("messages"))
    if sum(counts) != len(images):
        raise ValueError("training_image_placeholder_mismatch")
    # Never move images across turns. Older ledgers without messages bound
    # all images to the first user turn.
    if images and record is not payload:
        if "prompt" in payload:
            expected = _prompt_counts(record.get("prompt"))
        else:
            expected = (_user_image_counts(record["messages"]) if "messages" in record
                        else [len(images)] + [0] * (len(counts) - 1))
        if counts != expected:
            raise ValueError("training_image_binding_mismatch")
    return images
