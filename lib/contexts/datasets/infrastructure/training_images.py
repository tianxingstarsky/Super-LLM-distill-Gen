"""Publish only the original images used by verified, eligible training rows."""
from contextlib import ExitStack
from itertools import zip_longest
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from lib.infrastructure.json_stream import iter_json_records
from lib.infrastructure.workflow_store import artifact_files, file_hash, read_visual_source
from lib.workspace import is_linked
from ..domain.training_images import training_image_references


def _visual_targets(visual_preference_version):
    return ("sft", "multiturn", "dpo") if visual_preference_version == 1 else ("sft", "multiturn")


def _referenced_images(folder, counts, targets, check_cancel=None):
    references = set()
    for target in targets:
        if target not in counts:
            continue
        with ExitStack() as stack:
            records = iter_json_records(folder / f"{target}.records.json")
            stack.callback(records.close)
            native = stack.enter_context((folder / f"{target}.jsonl").open("rb"))
            pair = [folder / f"{target}.{mode}.jsonl" for mode in ("with-reasoning", "answer-only")]
            paired = [stack.enter_context(path.open("rb")) for path in pair if path.is_file()]
            if len(paired) == 1:
                raise ValueError("training_view_missing")
            eligible = (row for row in records if row.get("status") == "eligible")
            total = 0
            for line, record in zip_longest(native, eligible):
                if check_cancel:
                    check_cancel()
                if not line or record is None:
                    raise ValueError("training_view_mismatch")
                references.update(training_image_references(json.loads(line), record))
                # Only the guided subset has these two extra training views.
                if record.get("guided_review"):
                    for stream in paired:
                        paired_line = stream.readline()
                        if not paired_line:
                            raise ValueError("training_view_mismatch")
                        training_image_references(json.loads(paired_line), record)
                total += 1
            if total != counts[target] or any(stream.read(1) for stream in paired):
                raise ValueError("training_view_mismatch")
    return {name: Path(name).stem for name in references}


def publish_training_images(run, folder, counts, check_cancel, *, visual_preference_version=None):
    """Copy once per reference, preserving the exact bytes and replacing stale partial exports."""
    if is_linked(folder):
        raise ValueError("artifact_integrity_error")
    references = _referenced_images(folder, counts, _visual_targets(visual_preference_version), check_cancel)
    images = folder / "images"
    if not references and not images.exists() and not images.is_symlink():
        return {}
    with TemporaryDirectory(dir=folder.parent) as temporary:
        staged = Path(temporary) / "images"
        staged.mkdir()
        for name in sorted(references):
            check_cancel()
            path = Path(temporary) / name
            path.write_bytes(read_visual_source(run, name))
        previous = Path(temporary) / "previous"
        if images.exists() or images.is_symlink():
            # Never follow links or replace unrelated files on a resumed publication.
            for name, path in artifact_files(folder):
                if name.startswith("images/") and file_hash(path) != path.stem:
                    raise ValueError("artifact_integrity_error")
            images.rename(previous)
        if references:
            try:
                staged.rename(images)
            except OSError:
                if previous.exists():
                    previous.rename(images)
                raise
    return references


def verify_training_images(folder, manifest):
    """A relocated package must stand on its own without the run's input cache."""
    hashes = manifest["sha256"]
    images = {name: sha for name, sha in hashes.items() if name.startswith("images/")}
    if manifest.get("visual_sft_version") != 1:
        raise ValueError("artifact_inventory_mismatch")
    targets = _visual_targets(manifest.get("visual_preference_version"))
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or any(
            (target in counts) != (f"{target}.jsonl" in hashes)
            or target in counts and f"{target}.records.json" not in hashes
            for target in targets):
        raise ValueError("artifact_inventory_mismatch")
    if images != _referenced_images(folder, counts, targets):
        raise ValueError("artifact_integrity_error")
