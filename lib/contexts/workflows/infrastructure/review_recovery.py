"""Continue a sealed SFT batch after a malformed review without reopening its delivery."""
from contextlib import closing, contextmanager
import hashlib
from itertools import chain
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from filelock import FileLock

from lib.infrastructure.workflow_store import (
    atomic_json, digest, file_hash, now, read_json, read_visual_source, run_path, verify_artifacts,
)
from ..domain.execution import FORMAT_FAILURES, recoverable_reviews, revision_recheck_reason


def _copy_inputs(parent, child, *, with_history=True):
    for name in (("inputs", "images", "source-context", "checkpoints") if with_history else ("inputs",)):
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


@contextmanager
def _snapshot_database(parent, child, name):
    source = parent / name
    if source.is_symlink() or not source.is_file() or source.resolve() != source.absolute():
        raise ValueError("invalid_recovery_source")
    try:
        # Use SQLite's snapshot, including committed WAL pages. Never run a
        # delete or a migration against the sealed parent's file.
        with closing(sqlite3.connect(child / name)) as db, db:
            with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as original:
                original.backup(db)
            yield db
    except sqlite3.Error as exc:
        raise ValueError("checkpoint_integrity_error") from exc


def _copy_discussion(parent, child, recipe_hash, failed_slots):
    if not (parent / "discussion.sqlite3").exists():
        if failed_slots:
            raise ValueError("control_discussion_unavailable")
        return
    with _snapshot_database(parent, child, "discussion.sqlite3") as db:
        if db.execute("SELECT run_id,recipe_hash FROM owner").fetchall() != [(parent.name, recipe_hash)]:
            raise ValueError("control_discussion_owner_mismatch")
        db.execute("UPDATE owner SET run_id=?", (child.name,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operations'").fetchone():
            db.execute("DELETE FROM operations")
        # An empty submission never answered its assigned notes. Restore them
        # alongside follow-ups that arrived after the failed review began.
        for slot in failed_slots:
            db.execute("""UPDATE messages SET claimed_by=NULL WHERE claimed_by=? AND speaker!='lead'
                          AND NOT EXISTS (SELECT 1 FROM messages reply WHERE reply.speaker='lead'
                                          AND reply.reply_to=messages.id)""", (slot,))
            db.execute("DELETE FROM reviews WHERE request_id=?", (slot,))


def _verify_first_round(parent, manifest):
    directory = parent / "production"
    path = directory / "round-000001" / "receipt.json"
    if (list(directory.glob("round-*/receipt.json")) != [path] or path.resolve() != path.absolute()
            or manifest["production"].get("round") != 1 or manifest["production"].get("attempted") != 1
            or any(manifest["counts"].values())):
        raise ValueError("invalid_recovery_source")
    receipt = read_json(path)
    if (receipt["round"] != 1 or receipt["attempted"] != 1 or receipt["eligible"] != manifest["counts"]
            or set(receipt["rows"]) != set(manifest["counts"])):
        raise ValueError("production_round_integrity_error")
    for name, expected in receipt["sha256"].items():
        source = path.parent / name
        if Path(name).name != name or source.is_symlink() or file_hash(source) != expected:
            raise ValueError("production_round_integrity_error")
    return digest(receipt)


def _review_slots(parent, child, production):
    if production:
        with _snapshot_database(parent, child, "production-checkpoints.sqlite3") as db:
            # The round receipt itself is intentionally *not* copied. The
            # scheduler rebuilds its counters from the reused author results.
            removed, drafts, failed = [], set(), set()
            for stage, key, payload, sha in db.execute("SELECT stage,key,payload,sha256 FROM checkpoints"):
                if hashlib.sha256(payload.encode("utf-8")).hexdigest() != sha:
                    raise ValueError("checkpoint_integrity_error")
                if stage not in {"sft", "multiturn", "review"}:
                    continue
                data = json.loads(payload)
                for row in data if isinstance(data, list) else [data]:
                    if not isinstance(row, dict) or not row.get("id"):
                        continue
                    if stage != "review" and row.get("messages") and row.get("status") == "eligible":
                        drafts.add(row["id"])
                        for reference in row.get("images", []):
                            read_visual_source(child, reference)
                    elif stage == "review" and row.get("reason") in FORMAT_FAILURES:
                        failed.add(row["id"])
                if stage == "review":
                    if isinstance(data, dict) and data.get("derived_snapshot") and data.get("task_identity"):
                        revised = data.get("record") or {}
                        if revised.get("messages") and revised.get("status") == "eligible":
                            drafts.add(revised["id"])
                            for reference in revised.get("images", []):
                                read_visual_source(child, reference)
                    yield data, lambda key=key: removed.append((key,))
            if not failed or not failed <= drafts:
                raise ValueError("missing_recovery_checkpoint")
            db.executemany("DELETE FROM checkpoints WHERE stage='review' AND key=?", removed)
        return
    for path in (child / "checkpoints" / "review").glob("*.json"):
        saved = read_json(path)
        data = saved["data"]
        if digest(data) != saved["sha256"]:
            raise ValueError("checkpoint_integrity_error")
        yield data, path.unlink


def _reopen_review_slots(parent, child, production):
    # Keep the successful reviewer calls, including the delivery JSON that
    # may only need a singleton wrapped. Re-evaluate the dependent decisions.
    invalid_calls, discussions, format_retries, truncated = set(), {}, {}, set()
    review = child / "checkpoints" / "review"
    for data, remove in _review_slots(parent, child, production):
        if (isinstance(data, dict) and data.get("status") == "invalid"
                and data.get("error") in {"model_json_invalid", "model_output_limit"}):
            key = data.get("request_key")
            if not isinstance(key, list) or key[:1] != ["single_pass_advisory_review"]:
                continue
            call = digest(["call", key])
            invalid_calls.add(call)
            if data["error"] == "model_output_limit":
                # Never interpret an incomplete stream as a vote. Reopen even
                # an empty inbox so late supervisor notes reach this draft.
                truncated.add(call)
                if (parent / "discussion.sqlite3").is_file() and len(key) == 3:
                    discussions[call] = key[2]
            recovery = data.get("response_details", {}).get("review_format_recovery", {})
            retry = recovery.get("key")
            if (isinstance(retry, list) and retry[:2] == ["review_format_retry", key]
                    and recovery.get("replacement_text") and recovery.get("original_text")):
                format_retries[call] = (digest(["call", retry]), recovery)
            if discussion := data.get("discussion"):
                discussions[call] = discussion["request_id"]
            remove()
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
            remove()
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
        if (call in invalid_calls and call not in truncated and not (review / f"{call}.json").exists()
                and stream.get("stage") == "review" and isinstance(text, str) and text.strip()
                and len(text) == stream.get("text_chars")):
            receipts.setdefault(call, []).append(text)
    for call, texts in receipts.items():
        if len(texts) == 1:
            atomic_json(child / "review-receipts" / f"{call}.json",
                        {"text": texts[0], "sha256": digest(texts[0])})
            if call in format_retries:
                retry, record = format_retries[call]
                # Re-run the original transaction, including its conflict check.
                # A different prompt cannot consume the old follow-up.
                if record["original_text"] == texts[0]:
                    text = record["replacement_text"]
                    atomic_json(child / "review-receipts" / f"{retry}.json",
                                {"text": text, "sha256": digest(text)})
            discussions.pop(call, None)
    return len(invalid_calls), set(discussions.values())


def _revision_inputs(output, parent, manifest, expected, reason):
    """Pair the immutable package body with its separately authenticated checkpoint."""
    from lib.bootstrap.automatic_review import reviewed_checkpoint_input
    from lib.contexts.review.contracts import validate_reviewed_failure_pair
    from lib.infrastructure.json_stream import iter_json_records
    from lib.contexts.review.contracts import validate_repair_inputs

    if not 1 <= expected <= 200 or "dpo.records.json" not in manifest["sha256"]:
        raise ValueError("invalid_recovery_source")
    inputs = []
    for row in iter_json_records(parent / "artifacts" / "dpo.records.json"):
        if row.get("reason") != reason or row.get("status") != "quarantined":
            continue
        item = reviewed_checkpoint_input(output, parent.name, "dpo", row["id"])
        if (item["record"] != row or row.get("preference_negative_source", {}).get("version") != 3
                or not validate_reviewed_failure_pair(row)):
            raise ValueError("checkpoint_review_candidate_changed")
        inputs.append(item)
    if len(inputs) != expected:
        raise ValueError("missing_recovery_checkpoint")
    return validate_repair_inputs(inputs, read_json(parent / "recipe.json")["review_repair"])


def _restore_pair_calls(parent, child, inputs):
    """Restore exact wire replies, never a previous admission or a tie-break score."""
    from lib.contexts.review.contracts import comparison_body

    source = parent / "production-checkpoints.sqlite3"
    if source.exists() and (source.is_symlink() or source.resolve() != source.absolute()):
        raise ValueError("invalid_recovery_source")
    connection = sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True) if source.exists() else None

    def restore(key, value):
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("checkpoint_integrity_error")
        if connection:
            row = connection.execute("SELECT payload,sha256 FROM checkpoints WHERE stage='review' AND key=?",
                                     (key,)).fetchone()
            if not row:
                return
            cached = {"data": json.loads(row[0]), "sha256": row[1]}
        else:
            path = parent / "checkpoints" / "review" / f"{key}.json"
            if not path.exists():
                return
            if path.is_symlink() or path.resolve() != path.absolute():
                raise ValueError("invalid_recovery_source")
            cached = read_json(path)
        if cached.get("sha256") != digest(value) or digest(cached.get("data")) != digest(value):
            raise ValueError("checkpoint_integrity_error")
        atomic_json(child / "checkpoints" / "review" / f"{key}.json", cached)

    try:
        for item in inputs:
            row = item["record"]
            observation = row.get("review_observation") or {}
            image = observation.get("independent_image_read")
            if image and image.get("images") == row.get("images"):
                restore(image["checkpoint_sha256"], {k: image[k] for k in ("observations", "limits")})
            if row.get("reason") != "preference_review_invalid" or observation.get("status") != "invalid":
                continue
            raw = observation.get("raw_response")
            try:
                body = comparison_body(raw)
            except ValueError:
                continue
            if body is raw or set(body) != {"A", "B", "preferred", "reason", "contrast", "repair_check"}:
                continue
            stamp = observation["checkpoint"]
            call = ["single_pass_advisory_review", "dpo", stamp["request_sha256"]]
            key = digest(["call", call])
            if (stamp["key"] != call or stamp["checkpoint_sha256"] != key
                    or stamp["response_sha256"] != digest(raw)):
                raise ValueError("checkpoint_integrity_error")
            restore(key, raw)
    finally:
        if connection:
            connection.close()


def _recheck_pairs(output, parent, state, recipe, reason):
    from lib.prompts.visual_dialogue import PAIR_V2
    count = state["quality"]["targets"]["dpo"]["reasons"][reason]
    manifest = verify_artifacts(parent)
    if manifest["run_id"] != parent.name or manifest["recipe_hash"] != state["recipe_hash"]:
        raise ValueError("artifact_integrity_error")
    child_id = digest(["revision_recheck_v1", parent.name, digest(manifest)])[:32]
    destination = run_path(output, child_id)
    with FileLock(str(parent / ".revision-recheck.lock"), timeout=0):
        if destination.exists():
            if read_json(destination / "state.json").get("review_recovery", {}).get("parent") != parent.name:
                raise ValueError("invalid_recovery_source")
            return child_id
        # The normal repair branch authenticates these exact inputs again before
        # running. No director, author, old scores or accepted SFT are replayed.
        inputs = _revision_inputs(output, parent, manifest, count, reason)
        recipe = {**recipe, "targets": ["dpo"], "repair_inputs": inputs, "revision_recheck_version": 1,
                  "revision_preference": {**recipe["revision_preference"], "instruction": PAIR_V2}}
        recipe.pop("production", None)
        queued = {"id": child_id, "name": state["name"], "created_at": now(), "updated_at": now(),
                  "targets": ["dpo"], "status": "queued", "recipe_hash": digest(recipe),
                  "attempt": 0, "events": [], "usage": {},
                  "review_recovery": {"parent": parent.name, "manifest_sha256": digest(manifest),
                                      "revision_pairs": count, "receipt_version": 2},
                  "stages": {key: {"label": value["label"], "status": "pending", "done": 0, "total": 0}
                             for key, value in state["stages"].items()}}
        with TemporaryDirectory(dir=parent.parent) as temp:
            child = Path(temp) / child_id
            child.mkdir()
            _copy_inputs(parent, child, with_history=False)
            _restore_pair_calls(parent, child, inputs)
            atomic_json(child / "recipe.json", recipe)
            atomic_json(child / "state.json", queued)
            child.rename(destination)
    return child_id


def create_review_recovery(output, run_id):
    """Atomically publish a reusable branch. Repeated clicks open the same run."""
    parent = run_path(output, run_id)
    # reviewed_checkpoint_input obtains the parent lock itself.
    state, recipe = read_json(parent / "state.json"), read_json(parent / "recipe.json")
    if (reason := revision_recheck_reason(state, recipe)) and not recoverable_reviews(state, recipe):
        if state["id"] != run_id or state["recipe_hash"] != digest(recipe):
            raise ValueError("recipe_changed_create_new_run")
        return _recheck_pairs(output, parent, state, recipe, reason)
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
            provenance = {"parent": run_id, "manifest_sha256": digest(manifest), "receipt_version": 2}
            # The immediate parent changes after each retry, but completed
            # author drafts are keyed by the original optimizer's run id.
            previous = state.get("review_recovery") or {}
            provenance["author_run"] = previous.get("author_run") or previous.get("parent", run_id)
            provenance["assessed_drafts"] = sum(
                row.get("guided_review", {}).get("assessed_drafts", 0)
                for row in state["quality"]["targets"].values()
            )
            production = bool(recipe.get("production"))
            if production:
                provenance["round_sha256"] = _verify_first_round(parent, manifest)
            count, failed_slots = _reopen_review_slots(parent, child, production)
            _copy_discussion(parent, child, state["recipe_hash"], failed_slots)
            queued = {k: state[k] for k in ("targets", "recipe_hash", "reasoning_trim_enabled",
                      "package_review_enabled", "qa_director_enabled", "human_augmentation_enabled") if k in state}
            queued.update(id=child_id, name=state["name"], created_at=now(),
                          updated_at=now(), status="queued", attempt=0, events=[], usage={},
                          review_recovery={**provenance, "invalid_reviews": count},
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
        if not data["text"].strip():
            return
        error = ModelJSONError(1)
        error.visible_output = data["text"]
        raise error
