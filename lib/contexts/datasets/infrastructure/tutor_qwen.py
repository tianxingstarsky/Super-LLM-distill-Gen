"""Stream tutor-release/1 examples through a local Qwen3.5 vision processor."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re


def _pair(root, row):
    """The tutor writer emits one question, its optional picture and a single final answer."""
    if not isinstance(row, dict):
        raise ValueError("Expected a tutor record")
    turns = row.get("messages")
    if (set(row) - {"messages", "images"} or not isinstance(turns, list) or len(turns) != 2
            or any(not isinstance(turn, dict) or set(turn) != {"role", "content"}
                   or turn["role"] != role or not isinstance(turn["content"], str)
                   or not turn["content"].strip() for turn, role in zip(turns, ("user", "assistant")))):
        raise ValueError("Expected one tutor question and one final answer")
    images = row.get("images", [])
    if not isinstance(images, list) or len(images) > 1:
        raise ValueError("Expected at most one tutor image")
    if not images:
        return turns, None

    from PIL import Image

    name = images[0]
    if not isinstance(name, str) or not re.fullmatch(r"images/[a-f0-9]{64}\.(?:png|jpg)", name):
        raise ValueError("Expected a relative tutor image path")
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Image must stay inside the release")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != Path(name).stem:
        raise ValueError("Tutor image digest mismatch")
    with Image.open(BytesIO(raw)) as image:
        pixels = image.convert("RGB")
    content = [{"type": "text", "text": turns[0]["content"]}, {"type": "image"}]
    return [{"role": "user", "content": content}, turns[1]], pixels


def _encode(processor, turns, image):
    tokenizer = processor.tokenizer
    options = dict(tokenize=False, enable_thinking=False)
    prompt = processor.apply_chat_template(turns[:1], add_generation_prompt=True, **options)
    full = processor.apply_chat_template(turns, add_generation_prompt=False, **options)
    answer = turns[1]["content"].strip()
    end = tokenizer.eos_token
    if not end or end in answer or full != prompt + answer + end + "\n":
        raise ValueError("Qwen template changed the answer or its ending")

    batch = processor(text=[full], images=[image] if image is not None else None, return_tensors="pt")
    if image is not None and ("pixel_values" not in batch or "image_grid_thw" not in batch
                              or len(batch["image_grid_thw"]) != 1 or not batch["pixel_values"].numel()
                              or not (batch["input_ids"] == processor.image_token_id).any()):
        raise ValueError("Qwen processor dropped the exercise image")
    # Expansion of a picture changes the prefix length. Locate the checked target at the
    # end of the actual sequence, without preprocessing the same image a second time.
    target = tokenizer.encode(answer + end + "\n", add_special_tokens=False)
    ids = batch["input_ids"]
    if (tokenizer.decode(target, skip_special_tokens=False) != answer + end + "\n"
            or ids[0, -len(target):].tolist() != target or target.count(tokenizer.eos_token_id) != 1):
        raise ValueError("Qwen target token mismatch")
    start = ids.shape[1] - len(target)
    stop = start + target.index(tokenizer.eos_token_id) + 1
    labels = ids.new_full(ids.shape, -100)
    labels[:, start:stop] = ids[:, start:stop]
    batch["labels"] = labels
    return batch


def qwen_visual_inputs(root, row, processor):
    """Return the actual RGB input alongside the batch, without decoding the file twice."""
    turns, pixels = _pair(root, row)
    if pixels is None:
        raise ValueError("Expected exactly one region image")
    return _encode(processor, turns, pixels), pixels


def encode_qwen_visual_pair(root, row, processor):
    """Model input for replay of a single image transcription."""
    return qwen_visual_inputs(root, row, processor)[0]


def iter_tutor_batches(directory, processor):
    """Yield one model-ready batch at a time. Never load evaluation rows or audit history."""
    root = Path(directory).resolve()
    with (root / "train.jsonl").open(encoding="utf-8") as stream:
        for number, text in enumerate(stream, 1):
            try:
                turns, pixels = _pair(root, json.loads(text))
                batch = _encode(processor, turns, pixels)
            except (OSError, ValueError) as exc:
                raise ValueError(f"train.jsonl line {number}: {exc}") from exc
            yield batch
