"""The first learner turn and its ordered, content-addressed training images."""
from lib.contexts.workflows.contracts import MAX_VISUAL_IMAGES, PREFERENCE_TARGETS, valid_visual_reference


def unsupported_visual_derivative(target, row, recipe):
    """CoT and preference projections cannot carry a visual learner prompt."""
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
    messages = payload.get("messages")
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError("invalid_training_image_record")
    first_user = next((m for m in messages if m.get("role") == "user"), None)
    if images and first_user is None:
        raise ValueError("training_image_placeholder_mismatch")
    for message in messages:
        content = message.get("content") or ""
        count = len(images) if message is first_user else 0
        if not isinstance(content, str) or content.count("<image>") != count:
            raise ValueError("training_image_placeholder_mismatch")
    return images
