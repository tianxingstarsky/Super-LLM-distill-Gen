"""Compact history cached only while persisted state and recipe files match."""
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from lib.infrastructure.workflow_store import read_json
from lib.domain.workflow_graph import execution_graph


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
            "is_review_recovery": bool(state.get("review_recovery")),
            "adaptive_sft_version": recipe.get("adaptive_sft_version", 0) if isinstance(recipe, dict) else 0,
            "accepts_discussion": isinstance(lead, dict) and bool(lead.get("discussion")),
            "inputs_blocked": isinstance(inputs, dict) and inputs.get("ready") == 0 and bool(inputs.get("quarantined")),
            "production": state.get("production"),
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


def task_runs(output):
    rows = []
    # Resolve the workspace once. Resolving every file on every fragment tick
    # traverses the entire parent chain for every past run on Windows.
    for path in (Path(output) / "workflows").resolve().glob("*/state.json"):
        for attempt in range(3):
            try:
                row = _summary(str(path), _identity(path),
                               _recipe_identity(path.with_name("recipe.json")))
                if "created_at" in row and "id" in row:
                    rows.append(deepcopy(row))
                break
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return sorted(rows, key=lambda row: row["created_at"], reverse=True)
