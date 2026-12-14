"""Freeze inspected training rows and lazily materialize one multimodal batch per fetch."""
from array import array
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryFile

from lib.contexts.datasets.contracts import visual_latex_prompt, visual_readability


def qwen_processed_image(batch, image_processor):
    """Invert Qwen2VLImageProcessor.patchify for a single still RGB image."""
    import torch
    from PIL import Image
    from transformers import Qwen2VLImageProcessor

    if not isinstance(image_processor, Qwen2VLImageProcessor):
        raise ValueError("Unsupported visual processor patch layout")
    patch, merge = image_processor.patch_size, image_processor.merge_size
    repeat = image_processor.temporal_patch_size
    frames, height, width = batch["image_grid_thw"][0].tolist()
    values = batch["pixel_values"]
    if (frames != 1 or repeat <= 0 or height % merge or width % merge
            or values.shape != (height * width, 3 * repeat * patch**2)):
        raise ValueError("Invalid Qwen still image patch dimensions")
    # Spatial merge groups come first, then offsets inside each group. Within
    # each patch the channel precedes the repeated still frames and pixel axes.
    blocks = values.reshape(height // merge, width // merge, merge, merge, 3, repeat, patch, patch)
    still = blocks.select(5, 0)
    if not torch.equal(blocks, still.unsqueeze(5).expand_as(blocks)):
        raise ValueError("Expected repeated Qwen still image pixels")
    rgb = still.permute(0, 2, 5, 1, 3, 6, 4).reshape(height * patch, width * patch, 3).float()
    if image_processor.do_normalize:
        rgb = rgb * rgb.new_tensor(image_processor.image_std) + rgb.new_tensor(image_processor.image_mean)
    if image_processor.do_rescale:
        rgb = rgb / image_processor.rescale_factor
    if not torch.isfinite(rgb).all() or rgb.min() < -0.5 or rgb.max() > 255.5:
        raise ValueError("Invalid Qwen RGB normalization")
    return Image.fromarray(rgb.round().clamp(0, 255).to(torch.uint8).cpu().numpy())


def _processor_readability(image, batch, processor, *, text_only=False):
    # Qwen's grid describes spatial patches before token merging. A larger merge
    # factor reduces token count, not the pixel dimensions of the processed image.
    patch = processor.image_processor.patch_size
    merge = processor.image_processor.merge_size
    grid = batch["image_grid_thw"][0].tolist()
    tokens = int((batch["input_ids"] == processor.image_token_id).sum())
    if (len(grid) != 3 or grid[0] != 1 or any(type(n) is not int or n <= 0 for n in (*grid, patch, merge))
            or grid[1] % merge or grid[2] % merge or grid[1] * grid[2] != tokens * merge**2
            or grid[1] * grid[2] != batch["pixel_values"].shape[0]):
        raise ValueError("Image grid does not match visual patches and tokens")
    size = grid[2] * patch, grid[1] * patch
    quality = visual_readability(image, rendered_size=size, text_only=text_only)
    quality["original_size"] = quality.pop("size")
    processed = qwen_processed_image(batch, processor.image_processor)
    measured = visual_readability(processed, text_only=text_only)
    measured["rgb_sha256"] = sha256(processed.tobytes()).hexdigest()
    quality["processed"] = measured
    if measured["status"] != "clear":
        quality["status"] = "review"
        quality["issues"].extend(f"processed_{issue}" for issue in measured["issues"])
    return dict(quality, image_grid_thw=grid, patch_size=patch, image_tokens=tokens)


def _record_readability(audit, entry):
    status = "clear" if entry["status"] == "clear" else "review"
    audit[status] += 1
    # Limit retained detail for large releases, reserving space for actual issues.
    if audit[status] <= 16:
        audit["examples"].append(entry)
    height = entry.get("effective_glyph_height")
    minimum = audit["minimum_effective_glyph_height"]
    if height is not None and (minimum is None or height < minimum):
        audit["minimum_effective_glyph_height"] = height


class _IndexedCrops:
    def __init__(self, stream, encode):
        self.stream = stream
        self.encode = encode
        self.offsets = array("Q")

    def append(self, line):
        self.offsets.append(self.stream.tell())
        self.stream.write(line)

    def __len__(self):
        return len(self.offsets)

    def __getitem__(self, index):
        self.stream.seek(self.offsets[index])
        return self.encode(json.loads(self.stream.readline()))


@contextmanager
def prepare_visual_latex(release, model, summary, max_length, *, encode_pair, output=None):
    model, root = Path(model).resolve(), Path(release).resolve()
    if output is not None:
        run = Path(output).resolve()
        if any(run.is_relative_to(path) or path.is_relative_to(run) for path in (model, root)):
            raise ValueError("Use an output directory separate from the model and release")
    from transformers import AutoProcessor

    config = json.loads((model / "config.json").read_bytes())
    if config.get("model_type") != "qwen3_5" or not config.get("vision_config"):
        raise ValueError("Require a local multimodal Qwen3.5 checkpoint")
    limit = config["text_config"]["max_position_embeddings"]
    if max_length is not None and max_length > limit:
        raise ValueError("Length exceeds the model's native context")
    limit = max_length or limit
    processor = AutoProcessor.from_pretrained(model, local_files_only=True, trust_remote_code=False)

    def encode(row):
        batch, pixels = encode_pair(root, row, processor)
        if batch["input_ids"].numel() > limit:
            raise ValueError("Complete visual sequence exceeds max length; truncation disabled")
        return batch, pixels

    report = {"status": "preflight_passed", "release": summary, "splits": {}, "readability": {}, "max_length": limit,
              "processor_sha256": sha256((model / "preprocessor_config.json").read_bytes()).hexdigest()}
    with TemporaryFile() as spool:
        train = _IndexedCrops(spool, lambda row: encode(row)[0])
        for split in ("train", "validation"):
            stats = dict(rows=0, input_tokens=0, supervised_tokens=0, image_tokens=0, maximum_input_tokens=0)
            audit = dict(clear=0, review=0, minimum_effective_glyph_height=None, examples=[])
            name = f"{split}.jsonl"
            digest = sha256()
            with (root / name).open("rb") as rows:
                for number, line in enumerate(rows, 1):
                    digest.update(line)
                    try:
                        row = json.loads(line)
                        batch, pixels = encode(row)
                        prose = row["messages"][0]["content"] == visual_latex_prompt("paragraph")
                        entry = _processor_readability(pixels, batch, processor, text_only=prose)
                        _record_readability(audit, dict(entry, line=number, image=row["images"][0]))
                    except (ValueError, OSError) as exc:
                        raise ValueError(f"{name} line {number}: {exc}") from exc
                    size = batch["input_ids"].numel()
                    stats["rows"] += 1
                    stats["input_tokens"] += size
                    stats["supervised_tokens"] += int((batch["labels"] != -100).sum())
                    stats["image_tokens"] += entry["image_tokens"]
                    stats["maximum_input_tokens"] = max(stats["maximum_input_tokens"], size)
                    if entry["status"] != "clear":
                        report["status"] = "preflight_blocked"
                    elif split == "train":
                        train.append(line)
            if digest.hexdigest() != summary["sha256"][name] or stats["rows"] != summary["counts"][split]:
                raise ValueError(f"{name} changed during preflight")
            report["splits"][split] = stats
            report["readability"][split] = audit
        yield report, train if report["status"] == "preflight_passed" else None
