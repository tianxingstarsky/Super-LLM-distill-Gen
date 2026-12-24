"""Stream tutor-release/1 examples through a local Qwen3.5 vision processor."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from lib.domain.reasoning_fields import REASONING_FIELDS, sft_training_messages
from ..domain.training_control import training_efforts_by_message


def _pair(root, row, *, adaptive=False):
    """Keep legacy answer-only releases strict. Adaptive pairs supply their own final reasoning."""
    if not isinstance(row, dict):
        raise ValueError("Expected a tutor record")
    turns = row.get("messages")
    fields = {"messages", "images"}
    if adaptive:
        fields.add("training_control")
    if (set(row) - fields or not isinstance(turns, list) or len(turns) != 2
            or any(not isinstance(turn, dict) or turn.get("role") != role
                   or not isinstance(turn.get("content"), str)
                   or not turn["content"].strip() for turn, role in zip(turns, ("user", "assistant")))):
        raise ValueError("Expected one tutor question and one final answer")
    answer_fields = {"role", "content"}
    if adaptive:
        answer_fields.update(REASONING_FIELDS)
    if set(turns[0]) != {"role", "content"} or set(turns[1]) - answer_fields:
        raise ValueError("Expected one tutor question and one final answer")
    if adaptive:
        turns = sft_training_messages(turns)
    images = row.get("images", [])
    if not isinstance(images, list) or (not adaptive and len(images) > 1):
        raise ValueError("Invalid tutor image list")
    if not images:
        return turns, []
    pixels = [_read_image(root, name) for name in images]
    content = [{"type": "text", "text": turns[0]["content"]}, *({"type": "image"} for _ in images)]
    return [{"role": "user", "content": content}, turns[1]], pixels


def _read_image(root, name):
    from PIL import Image

    if not isinstance(name, str) or not re.fullmatch(r"images/[a-f0-9]{64}\.(?:png|jpg)", name):
        raise ValueError("Expected a relative tutor image path")
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Image must stay inside the release")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != Path(name).stem:
        raise ValueError("Tutor image digest mismatch")
    with Image.open(BytesIO(raw)) as image:
        return image.convert("RGB")


def _encode(processor, turns, images):
    tokenizer = processor.tokenizer
    reasoning = turns[1].get("reasoning_content", "").strip()
    options = dict(tokenize=False, enable_thinking=bool(reasoning))
    prompt = processor.apply_chat_template(turns[:1], add_generation_prompt=True, **options)
    full = processor.apply_chat_template(turns, add_generation_prompt=False, **options)
    answer = turns[1]["content"].strip()
    if reasoning:
        opening = "<think>\n"
        if not prompt.endswith(opening):
            raise ValueError("Qwen template changed the reasoning prefix")
        prompt = prompt[:-len(opening)]
        answer = opening + reasoning + "\n</think>\n\n" + answer
    end = tokenizer.eos_token
    if not end or end in answer or full != prompt + answer + end + "\n":
        raise ValueError("Qwen template changed the answer or its ending")

    batch = processor(text=[full], images=images or None, return_tensors="pt")
    if images and ("pixel_values" not in batch or "image_grid_thw" not in batch
                   or len(batch["image_grid_thw"]) != len(images) or not batch["pixel_values"].numel()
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
    if not pixels:
        raise ValueError("Expected exactly one region image")
    return _encode(processor, turns, pixels), pixels[0]


def encode_qwen_visual_pair(root, row, processor):
    """Model input for replay of a single image transcription."""
    return qwen_visual_inputs(root, row, processor)[0]


def iter_tutor_batches(directory, processor, *, length_bands=None, on_target=None):
    """Yield one model-ready batch at a time. Never load evaluation rows or audit history."""
    root = Path(directory).resolve()
    with (root / "train.jsonl").open(encoding="utf-8") as stream:
        for number, text in enumerate(stream, 1):
            try:
                row = json.loads(text)
                turns, pixels = _pair(root, row, adaptive=length_bands is not None)
                if length_bands is not None:
                    recorded = training_efforts_by_message(row, [1], allow_missing=True)[1]
                    metadata = {**length_bands.describe(turns[1].get("reasoning_content")),
                                "recorded_effort": recorded}
                batch = _encode(processor, turns, pixels)
            except (OSError, ValueError) as exc:
                raise ValueError(f"train.jsonl line {number}: {exc}") from exc
            if length_bands is not None and on_target is not None:
                on_target(metadata)
            yield batch
