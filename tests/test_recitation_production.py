"""Final SFT supplements never replace ordinary generation or its committed receipts."""
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.execute_production import ExecuteProductionRounds
from lib.contexts.workflows.domain.production import validate_production
from lib.contexts.workflows.domain.production_rounds import ProductionProgress, build_production_state
from lib.contexts.workflows.infrastructure.execution_runtime import CheckpointedBatchRuntime
from lib.contexts.workflows.infrastructure.production_adapter import FilesystemProductionAdapter
from lib.contexts.workflows.infrastructure.production_runtime import WorkflowProduction
from lib.contexts.workflows.infrastructure.production_storage import ProductionCollections
from lib.infrastructure.workflow_rows import write_json_array, write_jsonl
from lib.infrastructure.workflow_store import file_hash


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    """Only local accounting and receipt files are exercised."""
    yield


@pytest.mark.parametrize("multi, status", [(0, "needs_attention"), (1, "completed")])
def test_recitation_cannot_satisfy_shared_batch_goal(multi, status):
    targets = {"sft": {"eligible": 2, "recitation": {"admitted": 2}}, "multiturn": {"eligible": multi}}
    runtime = SimpleNamespace(recipe={"targets": list(targets), "adaptive_sft_version": 1},
        state={"quality": {"targets": targets}, "input_summary": {"quarantined": 0, "deferred": 0}})
    outcome = CheckpointedBatchRuntime(runtime).outcome({"cpt": [], "multiturn": [], "agent": []})
    assert outcome.status == status
    assert [t.eligible for t in outcome.targets] == [0, multi]
    assert targets["sft"]["eligible"] == 2


def test_mixed_final_delivery_keeps_ordinary_loss_and_replenishment(tmp_path):
    config = validate_production({"version": 2, "quantity_policy": "bounded_replenishment",
                                  "goals": {"sft": 2}}, ["sft"])
    recipe = {"targets": ["sft"], "sources": [{}], "production": config}
    directory = tmp_path / "production"
    folder = directory / "round-000001"
    folder.mkdir(parents=True)
    (tmp_path / "artifacts").mkdir()
    originals = [{"id": name, "status": "eligible"} for name in ("a", "b")]
    write_jsonl(folder / "sft.jsonl", originals)
    receipts = [{"round": 1, "rows": {"sft": 2}, "eligible": {"sft": 2}, "attempts": {"sft": 2},
                 "attempted": 2, "sha256": {"sft.jsonl": file_hash(folder / "sft.jsonl")}}]
    production = build_production_state(recipe, config, receipts)
    progress = ProductionProgress(recipe, config, production, receipts, 2, 0, False)
    runtime = WorkflowProduction()
    runtime.path, runtime.recipe = tmp_path, recipe
    runtime.state = {"production": production, "stages": {"package": {}}}
    runtime.save = lambda: None
    runtime.event = lambda event: None

    def package(collections):
        rows = list(collections["sft"])
        rows[1]["status"] = "duplicate"
        rows.append({"id": "extra", "status": "eligible", "recitation": {"version": 1}})
        write_json_array(tmp_path / "artifacts" / "sft.records.json", rows)
        report = {"targets": {"sft": {"eligible": 2, "recitation": {"admitted": 1}}}, "package_review": {}}
        runtime._production_report(report)
        runtime.state["quality"] = report

    runtime.package = package
    adapter = FilesystemProductionAdapter(runtime, None)
    adapter._directory = directory
    adapter.begin_finalization(progress)
    state = ExecuteProductionRounds(adapter)._finalize(progress, "expectation_reached")
    assert state["quality"]["targets"]["sft"]["eligible"] == 2
    assert state["quality"]["production"]["below_expectation"] == {"sft": 1}
    assert state["production"]["counts"] == {"sft": 1}
    assert adapter.needs_replenishment()
    assert receipts[0]["eligible"] == {"sft": 1}
    assert [row["id"] for row in ProductionCollections(directory, receipts, "sft")] == ["a", "b"]
