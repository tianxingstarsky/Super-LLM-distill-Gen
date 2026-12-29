from lib.infrastructure import workflow_task_inventory as inventory
from lib.infrastructure.training_workflow import atomic_json, create_run, read_json, run_path
import pytest


def test_inventory_reuses_unchanged_summary_and_refreshes_atomic_state(tmp_path, monkeypatch):
    source = tmp_path / "guide.txt"
    source.write_text("Inspect the source.", encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    path = run_path(output, rid) / "state.json"
    state = read_json(path)
    state["events"] = [{"kind": f"event-{index}"} for index in range(100)]
    state["quality"] = {"large": "x" * 100000}
    atomic_json(path, state)
    calls = []
    def counted(path):
        calls.append(path)
        return read_json(path)
    monkeypatch.setattr(inventory, "read_json", counted)
    first = inventory.task_runs(output)
    assert len(calls) == 2
    assert "quality" not in first[0]
    assert [event["kind"] for event in first[0]["events"]] == ["event-97", "event-98", "event-99"]
    first[0]["name"] = "caller mutation"
    second = inventory.task_runs(output)
    assert len(calls) == 2 and second[0]["name"] == state["name"]
    state["status"] = "running"
    atomic_json(path, state)
    assert inventory.task_runs(output)[0]["status"] == "running"
    assert len(calls) == 4


def test_inventory_retries_state_replacement_and_ignores_broken_entries(tmp_path, monkeypatch):
    source = tmp_path / "guide.txt"
    source.write_text("Inspect the source.", encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    path = run_path(output, rid) / "state.json"
    reads = []
    def replaced(path):
        state = read_json(path)
        reads.append(path)
        if len(reads) == 1:
            atomic_json(path, {**state, "status": "completed"})
        return state
    monkeypatch.setattr(inventory, "read_json", replaced)
    assert inventory.task_runs(output)[0]["status"] == "completed"
    assert len([path for path in reads if path.name == "state.json"]) == 2
    broken = output / "workflows" / ("f" * 32) / "state.json"
    broken.parent.mkdir()
    broken.write_text("{", encoding="utf-8")
    assert [row["id"] for row in inventory.task_runs(output)] == [rid]


def test_recipe_changes_refresh_source_summary_without_hiding_history(tmp_path):
    source = tmp_path / "original.txt"
    source.write_text("Persistent input.", encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    recipe_path = run_path(output, rid) / "recipe.json"
    state_bytes = recipe_path.with_name("state.json").read_bytes()
    assert inventory.task_runs(output)[0]["source_names"] == ["original.txt"]

    recipe = read_json(recipe_path)
    recipe["sources"][0]["name"] = "updated.jsonl"
    recipe["sources"][0]["file"] = "0000.jsonl"
    atomic_json(recipe_path, recipe)
    changed = inventory.task_runs(output)[0]
    assert changed["source_names"] == ["updated.jsonl"]
    assert changed["source_mode"] == "agent"
    assert recipe_path.with_name("state.json").read_bytes() == state_bytes

    recipe_path.write_text("{", encoding="utf-8")
    broken = inventory.task_runs(output)
    assert [row["id"] for row in broken] == [rid]
    assert broken[0]["source_mode"] == "unknown" and broken[0]["source_names"] == []
    recipe_path.unlink()
    assert inventory.task_runs(output)[0]["id"] == rid

    atomic_json(recipe_path, {"sources": [], "brief": "Find a new maintenance workflow."})
    repaired = inventory.task_runs(output)[0]
    assert repaired["source_mode"] == "brief"
    assert repaired["source_brief"] == "Find a new maintenance workflow."


def test_inventory_retries_recipe_replacement_instead_of_caching_old_names(tmp_path, monkeypatch):
    source = tmp_path / "original.txt"
    source.write_text("Persistent input.", encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    recipe_path = run_path(output, rid) / "recipe.json"
    replaced = []

    def replace_after_read(path):
        value = read_json(path)
        if path == recipe_path and not replaced:
            replaced.append(True)
            atomic_json(path, {**value, "sources": [{"name": "replacement.txt"}]})
        return value

    monkeypatch.setattr(inventory, "read_json", replace_after_read)
    summary = inventory.task_runs(output)[0]
    assert replaced == [True]
    assert summary["id"] == rid and summary["source_names"] == ["replacement.txt"]
    assert inventory.task_runs(output)[0]["source_names"] == ["replacement.txt"]


def test_saved_source_mode_overrides_legacy_extension_inference(tmp_path):
    source = tmp_path / "conversation.jsonl"
    source.write_text('{"messages": []}\n', encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    recipe_path = run_path(output, rid) / "recipe.json"
    recipe = read_json(recipe_path)
    atomic_json(recipe_path, {**recipe, "source_mode": "document"})
    assert inventory.task_runs(output)[0]["source_mode"] == "document"


def test_independent_arithmetic_without_source_or_brief_is_readable_and_counts_real_stages(tmp_path):
    output = tmp_path / "out"
    rid = create_run(output, brief="Arithmetic", targets=["gsm8k"])
    recipe_path = run_path(output, rid) / "recipe.json"
    recipe = read_json(recipe_path)
    atomic_json(recipe_path, {**recipe, "brief": "", "arithmetic_seed_protocol_version": 1})
    summary = inventory.task_runs(output)[0]
    assert summary["source_mode"] == "arithmetic"
    assert summary["source_names"] == [] and summary["source_brief"] == ""
    assert summary["recipe_readable"] is True
    assert summary["arithmetic_seed_protocol_version"] == 1
    assert summary["scheduled_stages"] == ["gsm8k", "package"]

    atomic_json(recipe_path, {**recipe, "arithmetic_seed_protocol_version": 0})
    historical = inventory.task_runs(output)[0]
    assert historical["source_mode"] == "brief"
    assert historical["scheduled_stages"] == ["ingest", "gsm8k", "package"]


def test_cpt_review_policy_counts_only_scheduled_stages_without_rewriting_history(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("A reusable source with local checks.", encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    recipe_path = run_path(output, rid) / "recipe.json"
    recipe = {**read_json(recipe_path), "version": 20, "review_repair": {"mode": "auto"},
              "package_review": {"enabled": True, "node": "jev"}, "cpt_review_policy_version": 1}
    atomic_json(recipe_path, recipe)
    summary = inventory.task_runs(output)[0]
    assert summary["cpt_review_policy_version"] == 1
    assert summary["scheduled_stages"] == ["ingest", "cpt", "package"]
    recipe.pop("cpt_review_policy_version")
    atomic_json(recipe_path, recipe)
    legacy = inventory.task_runs(output)[0]
    assert legacy["cpt_review_policy_version"] == 0
    assert legacy["scheduled_stages"] == ["ingest", "cpt", "review", "package"]


@pytest.mark.parametrize("recipe", [[], {}, {"sources": "invalid", "targets": ["cpt"]},
                                   {"sources": [1], "targets": ["cpt"]},
                                   {"sources": [], "brief": 1, "targets": ["cpt"]}])
def test_malformed_recipe_keeps_task_and_disables_unreadable_detail(tmp_path, recipe):
    source = tmp_path / "guide.txt"
    source.write_text("Keep this history.", encoding="utf-8")
    output = tmp_path / "out"
    rid = create_run(output, sources=[source], targets=["cpt"])
    atomic_json(run_path(output, rid) / "recipe.json", recipe)
    rows = inventory.task_runs(output)
    assert [row["id"] for row in rows] == [rid]
    assert rows[0]["source_mode"] == "unknown"
    assert rows[0]["recipe_readable"] is False


def _history(output, rid, name, **fields):
    path = output / "workflows" / rid / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {"id": rid, "created_at": "2026-01-01", "name": name, "status": "completed", **fields})
    return path


def test_task_groups_follow_recovery_ancestry_and_refresh_cached_descendants(tmp_path):
    root, other, batch, review, historical = [c * 32 for c in "abcde"]
    link = {"parent": root, "parent_recipe": "1" * 64, "rounds": [7]}
    _history(tmp_path, root, "  Research  ", recipe_hash=link["parent_recipe"], status="running")
    _history(tmp_path, other, "Research")
    path = _history(tmp_path, batch, "Recovered 7", recovery_batch=link)
    atomic_json(path.with_name("recipe.json"), {"recovery_batch": link})
    _history(tmp_path, review, "Old review", review_recovery={"parent": batch})
    _history(tmp_path, historical, "research")

    rows = {r["id"]: r for r in inventory.task_runs(tmp_path)}
    assert {rid for rid, row in rows.items() if row["task_group"] == "Research"} == {root, other, batch, review}
    assert rows[other]["parent_run_id"] == rows[historical]["parent_run_id"] == ""
    assert rows[batch]["parent_run_id"] == root
    assert rows[review]["parent_run_id"] == batch
    assert rows[review]["name"] == "Old review" and rows[review]["is_review_recovery"]
    assert all(not {"_recipe_hash", "_recovery_link", "recovery_batch", "review_recovery"} & row.keys()
               for row in rows.values())

    _history(tmp_path, root, "Renamed", recipe_hash=link["parent_recipe"])
    updated = {r["id"]: r for r in inventory.task_runs(tmp_path)}
    assert updated[review]["task_group"] == updated[batch]["task_group"] == "Renamed"
    assert updated[other]["task_group"] == "Research"


def test_broken_recovery_links_never_merge_unrelated_runs(tmp_path):
    a, b, c, d, e, f = [key * 32 for key in "abcdef"]
    _history(tmp_path, a, "A", review_recovery={"parent": b})
    _history(tmp_path, b, "B", review_recovery={"parent": a})
    _history(tmp_path, c, "C", recovery_batch={"parent": a})
    _history(tmp_path, d, "D", review_recovery={"parent": "0" * 32})
    _history(tmp_path, e, "E", recipe_hash="1" * 64)
    _history(tmp_path, f, "F", recovery_batch={"parent": e, "parent_recipe": "2" * 64})
    rows = inventory.task_runs(tmp_path)
    assert len(rows) == 6
    assert all(row["task_group"] == row["name"] and row["parent_run_id"] == "" for row in rows)


@pytest.mark.parametrize("status,eligible,quarantined,reasons,expected", [
    ("completed", 1, 1, {"manual_review_required": 1}, ""),
    ("needs_attention", 1, 1, {"manual_review_required": 1}, "partial"),
    ("needs_attention", 0, 1, {"manual_review_required": 1}, "input"),
    ("needs_attention", 0, 0, {"guided_review_review_invalid": 1, "manual_review_required": 1}, "manual"),
    ("needs_attention", 0, 0, {"guided_review_delivery_invalid": 1}, "review"),
    ("needs_attention", 0, 0, {"preference_review_invalid": 1}, "review"),
    ("needs_attention", 0, 0, {"manual_review_required": 0, "preference_tie": 1}, "quality"),
])
def test_attention_kind_uses_only_outcome_counts(tmp_path, status, eligible, quarantined, reasons, expected):
    quality = {"targets": {"sft": {"reasons": reasons}, "multiturn": {"eligible": eligible}}}
    _history(tmp_path, "a" * 32, "manual_review_required", status=status, quality=quality,
             input_summary={"ready": 1, "quarantined": quarantined})
    row, = inventory.task_runs(tmp_path)
    assert row["attention_kind"] == expected
    assert "quality" not in row and "reasons" not in row


def test_attention_kind_retains_history_with_incomplete_quality(tmp_path):
    _history(tmp_path, "a" * 32, "Incomplete", status="needs_attention", quality={"targets": {"sft": None}})
    _history(tmp_path, "b" * 32, "Counted", status="needs_attention", production={"counts": {"sft": 2}})
    rows = {r["name"]: r["attention_kind"] for r in inventory.task_runs(tmp_path)}
    assert rows == {"Incomplete": "quality", "Counted": "partial"}
