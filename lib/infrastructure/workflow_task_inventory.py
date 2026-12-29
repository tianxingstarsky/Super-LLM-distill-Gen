"""Compact history cached only while persisted state and recipe files match."""
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from lib.contexts.workflows.domain.execution import FORMAT_FAILURES
from lib.domain.workflow_graph import execution_graph
from lib.infrastructure.workflow_store import read_json


_REVIEW_FORMAT_ERRORS = FORMAT_FAILURES | {
    "preference_review_invalid", "cot_original_review_invalid", "review_invalid", "delivery_invalid",
    "review_repair_invalid_schema",
}


def _positive(value):
    return type(value) is int and value > 0


def _attention_kind(state):
    """Classify only persisted outcome counters, never user text or event messages."""
    if state.get("status") != "needs_attention":
        return ""
    production = state.get("production")
    counts = production.get("counts") if isinstance(production, dict) else None
    if isinstance(counts, dict) and any(map(_positive, counts.values())):
        return "partial"
    quality = state.get("quality")
    targets = quality.get("targets") if isinstance(quality, dict) else None
    reasons = set()
    if isinstance(targets, dict):
        for target in targets.values():
            if not isinstance(target, dict):
                continue
            if _positive(target.get("eligible")):
                return "partial"
            issues = target.get("reasons")
            if isinstance(issues, dict):
                reasons.update(code for code, count in issues.items() if _positive(count))
    inputs = state.get("input_summary")
    if isinstance(inputs, dict) and _positive(inputs.get("quarantined")):
        return "input"
    if "manual_review_required" in reasons:
        return "manual"
    return "review" if reasons & _REVIEW_FORMAT_ERRORS else "quality"


def _recovery_link(state, recipe):
    """Return the direct parent and any pinned parent recipe. None marks an invalid link."""
    batch = state.get("recovery_batch")
    review = state.get("review_recovery")
    if batch is None and review is None:
        return "", None
    if batch is not None:
        if review is not None or (isinstance(recipe, dict) and recipe.get("recovery_batch", batch) != batch):
            return None, None
        link = batch
    else:
        link = review
    if not isinstance(link, dict) or not isinstance(link.get("parent"), str) or not link["parent"]:
        return None, None
    return link["parent"], link.get("parent_recipe")


def _assign_task_groups(rows):
    """Resolve against this workspace snapshot, including ancestors excluded by later UI filters."""
    by_id = {row["id"]: row for row in rows}
    groups = {}
    for row in rows:
        current = row
        chain = set()
        group = ""
        while current["id"] not in chain:
            key = current["id"]
            if key in groups:
                group = groups[key]
                break
            chain.add(key)
            parent_id, expected = current["_recovery_link"]
            if parent_id == "":
                group = current["task_group"]
                break
            current = by_id.get(parent_id)
            if current is None or (expected is not None and expected != current["_recipe_hash"]):
                break
        groups.update(dict.fromkeys(chain, group))
    for row in rows:
        parent, _ = row.pop("_recovery_link")
        row.pop("_recipe_hash")
        group = groups[row["id"]]
        row["parent_run_id"] = parent if group else ""
        if group:
            row["task_group"] = group


def _identity(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino


def _recipe_identity(path):
    """Unavailable recipes must not remove otherwise readable task history."""
    try:
        return _identity(path)
    except OSError:
        return None


def _source_summary(recipe):
    unknown = {"source_mode": "unknown", "source_names": [], "source_brief": ""}
    if not isinstance(recipe, dict):
        return unknown
    sources = recipe.get("sources", [])
    if not isinstance(sources, list) or any(not isinstance(source, dict) for source in sources):
        return unknown
    names = [source.get("name") or source.get("file") for source in sources[:200]]
    if any(not isinstance(name, str) or not name.strip() for name in names):
        return unknown
    brief = recipe.get("brief", "")
    if not isinstance(brief, str):
        return unknown
    if sources:
        # Older recipes predate the explicit UI mode. JSON/JSONL are the
        # context formats accepted by the Agent source control.
        formats = [source.get("file") or name for source, name in zip(sources[:200], names)]
        mode = "agent" if all(isinstance(value, str) and
                              Path(value).suffix.casefold() in {".json", ".jsonl"}
                              for value in formats) else "document"
    elif (recipe.get("sft_reanswer_version") == 1
          and isinstance(recipe.get("repair_inputs"), list) and recipe["repair_inputs"]):
        mode = "planned_sft"
    elif (recipe.get("arithmetic_seed_protocol_version") == 1
          and isinstance(recipe.get("targets"), list)
          and recipe["targets"] and all(target == "gsm8k" for target in recipe["targets"])):
        mode = "arithmetic"
    elif brief.strip():
        mode = "brief"
    else:
        return unknown
    saved_mode = recipe.get("source_mode")
    modes = {"document": "document", "agent": "agent", "brief": "brief",
             "文档资料": "document", "Agent 上下文": "agent", "开放需求": "brief"}
    mode = modes.get(saved_mode, mode) if isinstance(saved_mode, str) else mode
    return {"source_mode": mode, "source_names": names, "source_brief": brief.strip()[:120]}


@lru_cache(maxsize=2048)
def _summary(path, identity, recipe_identity):
    state = read_json(Path(path))
    recipe_path = Path(path).with_name("recipe.json")
    try:
        recipe = read_json(recipe_path) if recipe_identity is not None else None
    except (OSError, ValueError, TypeError):
        recipe = None
    if (_identity(Path(path)) != identity or
            _recipe_identity(recipe_path) != recipe_identity):
        raise ValueError("task_state_changed_during_read")
    sources = _source_summary(recipe)
    scheduled = None
    if isinstance(recipe, dict) and isinstance(recipe.get("targets"), list):
        try:
            scheduled, _ = execution_graph(recipe["targets"],
                sft_reanswer_version=recipe.get("sft_reanswer_version", 0),
                node_generation=recipe.get("node_generation"),
                native_generation_version=recipe.get("native_generation_version", 0),
                reasoning_trim=bool((recipe.get("reasoning_trim") or {}).get("enabled")),
                qa_director=recipe.get("qa_director"), package_review=recipe.get("package_review"),
                recipe_version=recipe.get("version", 0), repair_only=bool(recipe.get("repair_inputs")),
                source_cleaning=recipe.get("source_cleaning", False), review_repair=recipe.get("review_repair"),
                arithmetic_seed_protocol_version=recipe.get("arithmetic_seed_protocol_version", 0),
                cpt_review_policy_version=recipe.get("cpt_review_policy_version", 0))
        except (ValueError, TypeError, AttributeError):
            pass
    library = state.get("source_library") or {}
    inputs = state.get("input_summary")
    lead = recipe.get("production_lead") if isinstance(recipe, dict) else None
    current = next((row for row in reversed(library.get("sources") or [])
                    if row.get("status") == "parsing"), None)
    return {**{key: state[key] for key in
               ("id", "name", "status", "created_at", "updated_at", "targets") if key in state},
            **sources,
            "task_group": state["name"].strip() if isinstance(state.get("name"), str) else "",
            "_recipe_hash": state.get("recipe_hash"),
            "_recovery_link": _recovery_link(state, recipe),
            "attention_kind": _attention_kind(state),
            "is_review_recovery": bool(state.get("review_recovery")),
            "adaptive_sft_version": recipe.get("adaptive_sft_version", 0) if isinstance(recipe, dict) else 0,
            "accepts_discussion": isinstance(lead, dict) and bool(lead.get("discussion")),
            "inputs_blocked": isinstance(inputs, dict) and inputs.get("ready") == 0 and bool(inputs.get("quarantined")),
            "production": state.get("production"),
            **_recovery_preview(state),
            "qa_director_enabled": state.get("qa_director_enabled", False),
            "reasoning_trim_enabled": state.get("reasoning_trim_enabled", False),
            "arithmetic_seed_protocol_version": (recipe.get("arithmetic_seed_protocol_version", 0)
                                                  if isinstance(recipe, dict) else 0),
            "cpt_review_policy_version": (recipe.get("cpt_review_policy_version", 0)
                                           if isinstance(recipe, dict) else 0),
            "scheduled_stages": list(scheduled) if scheduled is not None else None,
            "usage": {role: {"calls": value.get("calls")} for role, value in (state.get("usage") or {}).items()
                      if isinstance(value, dict)},
            "source_library": {**{key: library[key] for key in ("parts", "text_chars") if key in library},
                               "sources": [{key: current[key] for key in ("name", "status") if key in current}]
                                          if current else []},
            "recipe_readable": (sources["source_mode"] != "unknown" and
                                isinstance(recipe.get("targets"), list) and
                                all(isinstance(target, str) for target in recipe["targets"])),
            "stages": {key: {field: value for field, value in stage.items()
                             if field in {"label", "status", "done", "total", "parsed_parts", "input_chars",
                                          "parsed_sources", "cached_sources", "current_source"}}
                       for key, stage in state.get("stages", {}).items()},
            "events": state.get("events", [])[-3:]}


def _recovery_preview(state):
    queue = state.get("round_recovery")
    pending = queue.get("pending") if isinstance(queue, dict) else None
    if isinstance(pending, list) and pending and all(type(n) is int and n > 0 for n in pending):
        return {"round_recovery": {"pending": pending}}
    return {}


def task_runs(output):
    rows = []
    # Resolve the workspace once. Resolving every file on every fragment tick
    # traverses the entire parent chain for every past run on Windows.
    for path in (Path(output) / "workflows").resolve().glob("*/state.json"):
        for attempt in range(3):
            try:
                row = _summary(str(path), _identity(path),
                               _recipe_identity(path.with_name("recipe.json")))
                if "created_at" in row and isinstance(row.get("id"), str) and row["id"] == path.parent.name:
                    rows.append(deepcopy(row))
                break
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    _assign_task_groups(rows)
    return sorted(rows, key=lambda row: row["created_at"], reverse=True)
