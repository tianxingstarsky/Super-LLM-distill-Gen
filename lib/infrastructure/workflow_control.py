"""Filesystem details of the generic local control protocol; no agent SDK."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from time import monotonic, sleep
import uuid

from filelock import FileLock

from lib.domain.control_protocol import ACTIONS, MAX_SUPERVISED_RUNS, MUTATIONS, PROTOCOL, VERSION
from lib.infrastructure.workflow_store import atomic_json, digest, read_json, run_path


def public_state(state):
    fields = ("id", "name", "status", "created_at", "updated_at", "targets", "attempt", "stages",
              "usage", "delivery", "source_library", "production")
    result = {key: state[key] for key in fields if key in state}
    # Sources and producer events are deliberately read through bounded views.
    library = result.get("source_library")
    if isinstance(library, dict):
        result["source_library"] = {key: library[key] for key in ("parts", "text_chars", "cached_sources") if key in library}
    result["events"] = state.get("events", [])[-5:]
    return result


def _fields(record, *keys):
    return {key: record[key] for key in keys if key in record}


def _progress(state):
    """Keep control metadata separate from source material, drafts and private agent history."""
    stages = {name: _fields(stage, "status", "done", "total", "outputs", "eligible", "quarantined",
                            "batches_done", "batches_total", "error")
              for name, stage in state["stages"].items() if stage.get("status") != "pending"}
    events = state.get("events", [])
    recent = [_fields(event, "at", "stage", "kind", "role", "tool", "result_sha256", "unit_id",
                      "position", "queued", "cooldown_seconds", "error", "issue", "pending_rules",
                      "pending_claims", "target", "round", "batch", "learning_goal")
              for event in events[-5:]]
    summary = {**_fields(state, "name", "attempt", "targets", "updated_at", "recipe_hash", "error"),
               "status": state["status"], "stages": stages, "events": recent,
               "usage": {role: _fields(usage, "calls", "prompt_tokens", "completion_tokens")
                         for role, usage in state.get("usage", {}).items()}}
    if tool := next((event for event in reversed(events) if event.get("tool")), None):
        summary["last_tool_event"] = _fields(tool, "at", "stage", "kind", "role", "tool", "result_sha256",
                                             "issue", "pending_rules", "pending_claims")
    # Selection and learning are different events. Keep both visible after
    # packaging, without forwarding the examples or the lead's private notes.
    for event in reversed(events):
        kind = event.get("kind")
        if kind == "lead_lessons" and "last_lesson_choice" not in summary:
            summary["last_lesson_choice"] = _fields(event, "at", "stage", "route", "request", "status",
                                                     "sources", "example")
        elif kind in {"lead_lesson_proposed", "lead_learning_deferred"} and "last_learning_update" not in summary:
            summary["last_learning_update"] = _fields(event, "at", "kind", "route", "proposal", "source", "reason")
    if knowledge := state.get("qa_director", {}).get("knowledge_context"):
        summary["knowledge_context"] = _fields(knowledge, "mode", "session_id", "knowledge_id", "tool_calls",
                                                "last_tool", "retained_messages")
    if production := state.get("production"):
        summary["production"] = _fields(production, "round", "attempted", "goals", "status", "stop_reason")
    if lead := state.get("production_lead"):
        goal = lead.get("goal", {})
        summary["production_lead"] = {**_fields(lead, "window", "targets"),
                                      **_fields(goal, "remaining", "actions", "source_progress"),
                                      **_fields(goal.get("conversation", {}), "recent_failures")}
    return summary


def _live_row(row):
    """Never pass the raw stage row through this pre-publication view."""
    summary = _fields(row, "id", "source_id", "parent_id", "family_id", "status", "reason")
    if contract := row.get("qa_contract"):
        summary.update(_fields(contract, "qa_type", "learning_goal"))
    if review := row.get("review_repair") or row.get("package_review"):
        summary["review"] = _fields(review, "status", "review_status", "grade", "candidate_sha256")
    if audit := row.get("guided_review"):
        summary["review_stop"] = audit.get("stop")
    return summary


def read_events(output, run_id, *, offset=0, limit=50):
    path = run_path(output, run_id) / "events.jsonl"
    if not (path.parent / "state.json").is_file():
        raise ValueError("control_run_not_found")
    if not path.exists():
        if offset:
            raise ValueError("invalid_event_cursor")
        return {"items": [], "next_offset": 0, "has_more": False, "incomplete": False}
    if path.is_symlink():
        raise ValueError("invalid_event_file")
    items, total, incomplete = [], 0, False
    with path.open("rb") as handle:
        size = path.stat().st_size
        if offset > size:
            raise ValueError("invalid_event_cursor")
        if offset:
            handle.seek(offset - 1)
            if handle.read(1) != b"\n":
                raise ValueError("invalid_event_cursor")
        handle.seek(offset)
        while len(items) < limit and total < 65536:
            start = handle.tell()
            raw = handle.readline(65537)
            if not raw:
                break
            if len(raw) > 65536:
                raise ValueError("control_event_too_large")
            if not raw.endswith(b"\n"):
                handle.seek(start)
                incomplete = True
                break
            if total and total + len(raw) > 65536:
                handle.seek(start)
                break
            event = json.loads(raw.decode("utf-8"))
            if not isinstance(event, dict):
                raise ValueError("invalid_control_event")
            items.append(event)
            total += len(raw)
        cursor = handle.tell()
    return {"items": items, "next_offset": cursor, "has_more": cursor < size, "incomplete": incomplete}


class WorkflowControl:
    def __init__(self, workflows, backends, output):
        self.workflows, self.backends, self.output = workflows, backends, Path(output)

    def _supervise(self, run_id):
        """A missing workflow or a damaged preview must not hide the other assignments."""
        app = self.workflows
        item = {"run_id": run_id, "ok": False}
        run = run_path(self.output, run_id)
        try:
            state = app.state(run_id)
            if state["id"] != run_id:
                return {**item, "error": "control_run_id_mismatch"}
            if state["recipe_hash"] != digest(app.recipe(run_id)):
                return {**item, "error": "recipe_changed_create_new_run"}
            item.update(_progress(state), active=app.is_active(run_id),
                        cancellation_requested=(run / "cancel.json").exists(), ok=True)
        except FileNotFoundError:
            return {**item, "error": "control_run_incomplete" if run.exists() else "control_run_not_found"}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {**item, "error": "control_run_unreadable"}
        try:
            streams = app.read_streams(run_id)
            item["streams"] = [{"request_id": stream["id"],
                                **_fields(stream, "stage", "unit", "candidate_unit_id", "role", "status", "run_attempt",
                                          "updated_at", "text_chars", "reasoning_chars", "delta_version")}
                               for stream in streams[:3]]
        except (OSError, ValueError):
            item["stream_error"] = "control_streams_unavailable"
        return item

    def _watch_changed(self, item):
        # The stream journal advances per token. Poll only the much smaller state file.
        run_id = item["run_id"]
        try:
            state = self.workflows.state(run_id)
            return (state.get("updated_at") != item.get("updated_at")
                    or state["status"] != item["status"]
                    or not self.workflows.is_active(run_id)
                    or (run_path(self.output, run_id) / "cancel.json").exists())
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return True  # Refresh through _supervise to return a per-run error.

    def _watch(self, run_ids, wait_seconds):
        """Keep a named supervisor visible while waiting for a real workflow transition."""
        items = [self._supervise(run_id) for run_id in run_ids]
        if not wait_seconds or not all(item.get("active") and not item["cancellation_requested"] for item in items):
            return items

        deadline = monotonic() + wait_seconds
        while (remaining := deadline - monotonic()) > 0:
            sleep(min(remaining, 1))
            if any(self._watch_changed(item) for item in items):
                break
        return [self._supervise(run_id) for run_id in run_ids]

    def _create(self, request):
        """Retry a confirmed create; never repeat an ambiguous interrupted create."""
        key = hashlib.sha256(request["request_id"].encode()).hexdigest()
        folder = self.output / ".control-requests"
        folder.mkdir(parents=True, exist_ok=True)
        receipt = folder / (key + ".json")
        payload_hash = hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False,
                                                 separators=(",", ":")).encode()).hexdigest()
        with FileLock(str(receipt) + ".lock", timeout=5):
            if receipt.exists():
                previous = read_json(receipt)
                if previous.get("request_sha256") != payload_hash:
                    raise ValueError("control_request_id_conflict")
                if previous.get("status") == "created":
                    return {"run_id": previous["run_id"], "created": True, "replayed": True}
                reserved_id = previous["run_id"]
                run = run_path(self.output, reserved_id)
                if (run / "state.json").is_file() and (run / "recipe.json").is_file():
                    state, frozen = read_json(run / "state.json"), read_json(run / "recipe.json")
                    if state.get("id") != reserved_id or state.get("recipe_hash") != digest(frozen):
                        raise ValueError("control_create_outcome_unconfirmed")
                    atomic_json(receipt, {**previous, "status": "created"})
                    return {"run_id": reserved_id, "created": True, "replayed": True}
                if run.exists():
                    raise ValueError("control_create_outcome_unconfirmed")
            else:
                reserved_id = uuid.uuid4().hex
            recipe = dict(request["params"]["recipe"])
            for name in ("sources", "evaluation_sources"):
                if name in recipe:
                    if not isinstance(recipe[name], list) or any(not isinstance(p, str) for p in recipe[name]):
                        raise ValueError("invalid_control_recipe")
                    recipe[name] = [Path(p) for p in recipe[name]]
            atomic_json(receipt, {"status": "creating", "request_sha256": payload_hash, "run_id": reserved_id})
            try:
                run_id = self.workflows.create_run(**recipe, run_id=reserved_id)
            except (ValueError, FileNotFoundError):
                # Validation failure may still leave an incomplete directory;
                # retaining the receipt avoids inventing an exactly-once claim.
                raise
            atomic_json(receipt, {"status": "created", "request_sha256": payload_hash, "run_id": run_id})
            return {"run_id": run_id, "created": True, "replayed": False}

    def handle(self, request, *, actor="", parent_actor=""):
        action, params = request["action"], request["params"]
        app = self.workflows
        if action == "capabilities":
            return {"protocol": PROTOCOL, "version": VERSION, "actions": sorted(ACTIONS),
                    "mutations": sorted(MUTATIONS), "execution": "foreground_checkpointed",
                    "events_cursor": "utf8_byte_offset", "max_page_items": 100,
                    "requires_only_run": ["runs.advise"],
                    "max_supervised_runs": MAX_SUPERVISED_RUNS, "max_live_items": 20,
                    "model_admission": "shared_across_runs_nodes_and_roles"}
        if action == "runs.supervise":
            return {"items": self._watch(params["run_ids"], params.get("wait_seconds", 0))}
        if action == "runs.activity":
            run_id = params["run_id"]
            return {"run_id": run_id, "items": app.activity(run_id)}
        if action == "runs.discussion":
            run_id = params["run_id"]
            return {"run_id": run_id, "items": app.discussion(run_id, limit=params.get("limit", 80))}
        if action == "runs.advise":
            run_id = params["run_id"]
            message = app.advise(run_id, request_id=request["request_id"], speaker="supervisor",
                                 text=params["text"], reply_to=params.get("reply_to", ""),
                                 unit_id=params.get("unit_id", ""), actor=actor, parent_actor=parent_actor)
            return {"run_id": run_id, "message": message}
        if action == "runs.live":
            live = app.live_artifacts(**params)
            return {"run_id": params["run_id"], **_fields(live, "updated_at", "selected_stage", "source_kind",
                                                         "stages", "finalized"),
                    "items": [_live_row(row) for row in live["rows"]]}
        if action == "runs.create":
            return self._create(request)
        if action == "runs.list":
            rows = app.task_runs()
            offset, limit = params.get("offset", 0), params.get("limit", 50)
            return {"items": rows[offset:offset + limit], "total": len(rows),
                    "next_offset": min(len(rows), offset + limit)}
        if action == "runs.inspect":
            run_id = params["run_id"]
            state, recipe = app.state(run_id), app.recipe(run_id)
            summary = {"state": public_state(state), "active": app.is_active(run_id),
                       "node_models": recipe.get("node_models", {})}
            if "node_control_text_configs" in recipe:
                # Expose only the explicit, authenticated node snapshot; never
                # expand inspection into source material or the full recipe.
                if state.get("recipe_hash") != digest(recipe):
                    raise ValueError("recipe_changed_create_new_run")
                summary["node_control_text_configs"] = recipe["node_control_text_configs"]
            return summary
        if action == "runs.execute":
            return {"state": public_state(app.resume(params["run_id"]))}
        if action == "runs.cancel":
            app.cancel(params["run_id"])
            return {"run_id": params["run_id"], "cancellation_requested": True,
                    "active": app.is_active(params["run_id"])}
        if action == "runs.events":
            return read_events(self.output, **params)
        if action == "runs.streams":
            return {"items": app.read_streams(**params)}
        if action == "runs.stream_delta":
            return app.read_stream_delta(**params)
        if action == "runs.preview":
            return {"items": app.artifact_preview(**params)}
        if action == "runs.quality":
            return app.package_contents(params["run_id"])
        if action == "models.status":
            return self.backends.get_model_scheduling(**params)
        if action == "models.list":
            inventory = self.backends.list_backends()
            return {"default_backend": inventory["default_backend"], "default_model": inventory["default_model"],
                    "items": [{"backend": item["name"], "api_format": item["api_format"],
                               "models": list(dict.fromkeys([*item.get("models", []), *item.get("discovered_models", []),
                                                               *item.get("model_capabilities", {})]))}
                              for item in inventory["backends"]]}
        if action == "models.limit":
            return self.backends.save_model_scheduling(**params)
        raise ValueError("unknown_control_action")
