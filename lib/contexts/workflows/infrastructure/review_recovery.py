"""Continue a sealed SFT batch after a malformed review without reopening its delivery."""
from itertools import chain
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from filelock import FileLock

from lib.infrastructure.workflow_store import (
    atomic_json, digest, file_hash, now, read_json, run_path, verify_artifacts,
)
from ..domain.execution import FORMAT_FAILURES, recoverable_reviews


def _copy_inputs(parent, child):
    for name in ("inputs", "images", "source-context", "checkpoints"):
        root = parent / name
        if not root.exists():
            continue
        for source in chain((root,), root.rglob("*")):
            if source.is_symlink() or source.resolve() != source.absolute():
                raise ValueError("invalid_recovery_source")
            dest = child / source.relative_to(parent)
            if source.is_dir():
                dest.mkdir(exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)


def _reopen_review_slots(parent, child):
    # Keep the successful reviewer calls, including the delivery JSON that
    # may only need a singleton wrapped. Re-evaluate the dependent decisions.
    invalid_calls = set()
    review = child / "checkpoints" / "review"
    for path in review.glob("*.json"):
        saved = read_json(path)
        data = saved["data"]
        if digest(data) != saved["sha256"]:
            raise ValueError("checkpoint_integrity_error")
        if isinstance(data, dict) and data.get("status") == "invalid" and data.get("error") == "model_json_invalid":
            key = data.get("request_key")
            if not isinstance(key, list) or key[:1] != ["single_pass_advisory_review"]:
                continue
            invalid_calls.add(digest(["call", key]))
            path.unlink()
        elif any(isinstance(row, dict) and row.get("status") == "quarantined"
                 and row.get("reason") in FORMAT_FAILURES
                 for row in (data if isinstance(data, list) else [data])):
            # A corrected answer may have passed before the delivery check failed.
            # Keep its experience identity, otherwise it would be authored twice.
            if isinstance(data, dict):
                for attempt in data.get("guided_review", {}).get("attempts", []):
                    if attempt.get("memory") and attempt.get("observation"):
                        identifier = digest(attempt["observation"])
                        atomic_json(child / "review-receipts" / f"memory-{identifier}.json", attempt["memory"])
            path.unlink()
    if not invalid_calls:
        raise ValueError("no_recoverable_review")
    # Old clients discarded malformed JSON before the request checkpoint.
    # A truncated reasoning preview is harmless only if the entire *visible*
    # response is present. Match by request digest, never by question or time.
    receipts = {}
    for path in (parent / "streams").glob("review.*.interrupted.json"):
        stream = read_json(path)
        call = stream.get("checkpoint")
        text = stream.get("text")
        if (call in invalid_calls and not (review / f"{call}.json").exists()
                and stream.get("stage") == "review" and isinstance(text, str)
                and len(text) == stream.get("text_chars")):
            receipts.setdefault(call, []).append(text)
    for call, texts in receipts.items():
        if len(texts) == 1:
            atomic_json(child / "review-receipts" / f"{call}.json",
                        {"text": texts[0], "sha256": digest(texts[0])})
    return len(invalid_calls)


def create_review_recovery(output, run_id):
    """Atomically publish a reusable branch. Repeated clicks open the same run."""
    parent = run_path(output, run_id)
    with FileLock(str(parent / ".run.lock"), timeout=0):
        state = read_json(parent / "state.json")
        recipe = read_json(parent / "recipe.json")
        if state["id"] != run_id or state["recipe_hash"] != digest(recipe):
            raise ValueError("recipe_changed_create_new_run")
        if not recoverable_reviews(state, recipe):
            raise ValueError("no_recoverable_review")
        manifest = verify_artifacts(parent)
        if manifest["run_id"] != run_id or manifest["recipe_hash"] != state["recipe_hash"]:
            raise ValueError("artifact_integrity_error")
        child_id = digest(["review_recovery_v1", run_id, digest(manifest)])[:32]
        destination = run_path(output, child_id)
        if destination.exists():
            existing = read_json(destination / "state.json")
            if existing.get("review_recovery", {}).get("parent") != run_id:
                raise ValueError("invalid_recovery_source")
            return child_id
        with TemporaryDirectory(dir=parent.parent) as temp:
            child = Path(temp) / child_id
            child.mkdir()
            _copy_inputs(parent, child)
            for source in recipe["sources"]:
                if file_hash(child / "inputs" / source["file"]) != source["sha256"]:
                    raise ValueError("source_snapshot_changed")
            count = _reopen_review_slots(parent, child)
            queued = {k: state[k] for k in ("targets", "recipe_hash", "reasoning_trim_enabled",
                      "package_review_enabled", "qa_director_enabled", "human_augmentation_enabled") if k in state}
            queued.update(id=child_id, name=state["name"][:90] + " · 评审续跑", created_at=now(),
                          updated_at=now(), status="queued", attempt=0, events=[], usage={},
                          review_recovery={"parent": run_id, "manifest_sha256": digest(manifest),
                                           "invalid_reviews": count},
                          stages={key: {"label": value["label"], "status": "pending", "done": 0, "total": 0}
                                  for key, value in state["stages"].items()})
            atomic_json(child / "recipe.json", recipe)
            atomic_json(child / "state.json", queued)
            child.rename(destination)
    return child_id


def prior_review_memory(runtime, observation):
    receipt = runtime.path / "review-receipts" / f"memory-{digest(observation)}.json"
    if receipt.is_file():
        from ..domain.experience_evolution import digest as memory_digest
        memory = read_json(receipt)
        if memory_digest({k: v for k, v in memory.items() if k != "sha256"}) != memory.get("sha256"):
            raise ValueError("review_memory_proposal_receipt_changed")
        return memory


def replay_review_text(runtime, call):
    """Send the original wire text through the normal parser and full review checks."""
    receipt = runtime.path / "review-receipts" / f"{call}.json"
    if receipt.is_file():
        from lib.model_request_reliability import ModelJSONError
        data = read_json(receipt)
        if digest(data["text"]) != data["sha256"]:
            raise ValueError("checkpoint_integrity_error")
        error = ModelJSONError(1)
        error.visible_output = data["text"]
        raise error
