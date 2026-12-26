"""A task can span runs and a run can mix sources. Only admitted rows belong in a pack."""
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from lib.bootstrap.datasets import dataset_application, open_training_bundle
from lib.infrastructure.workflow_store import file_hash


def _release(out, letter, samples, date="2026-01-01T18:00:00Z"):
    run_id = letter * 32
    run = out / "workflows" / run_id
    folder = run / "artifacts"
    folder.mkdir(parents=True)
    (run / "state.json").write_text(json.dumps(dict(
        id=run_id, name="My course", status="completed", created_at=date, targets=["sft"])))
    (run / "recipe.json").write_text("{}")
    rows = [{"messages": [{"role": "user", "content": question},
                          {"role": "assistant", "content": "Answer", "reasoning_content": "Reason"}]}
            for question, _ in samples]
    (folder / "sft.jsonl").write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    ledger = [{"status": "quarantined", "source_name": "ignore"}]
    ledger.extend(dict(row, status="eligible", source_id=source * 64, source_name="docs/" + source + ".pdf")
                  for row, (_, source) in zip(rows, samples))
    (folder / "sft.records.json").write_text(json.dumps(ledger))
    manifest = dict(run_id=run_id, status="complete", counts={"sft": len(rows)},
                    sha256={f.name: file_hash(f) for f in folder.iterdir()})
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return run_id


def _payload(app, result, index=0):
    f = result["files"][index]
    return app.training_file(result["key"], f["name"], f["sha256"])


def test_merge_runs_filter_rows_and_split_without_losing_origin(tmp_path):
    one = _release(tmp_path, "1", [("Q1", "a"), ("Q2", "b")])
    two = _release(tmp_path, "2", [("Q3", "a")])
    app = dataset_application(tmp_path, tmp_path)
    assert sum(r["training_summary"]["counts"]["sft"] for r in app.task_runs()) == 3
    assert app.training_sources([one])[one][0]["name"] == "a.pdf"
    opts = dict(run_ids=[two, one, two], source_keys=["a" * 64])
    whole = app.prepare_training_package(**opts, target="jsonl")
    assert whole["accepted"] == 2 and len(whole["files"]) == 1
    assert whole["key"] == app.prepare_training_package(
        run_ids=[one, two], source_keys=opts["source_keys"], target="jsonl")["key"]
    with open_training_bundle(BytesIO(_payload(app, whole["portable"]))) as dataset:
        first, second = dataset.records()
        assert first["messages"][-1]["reasoning_content"] == "Reason"
        assert first["metadata"]["origin"]["run_id"] == one
        assert second["id"].endswith("/sft/2")
        assert second["metadata"]["origin"]["line"] == 1
        assert [r["messages"][0]["content"] for r in (first, second)] == ["Q1", "Q3"]
    parts = app.prepare_training_package(**opts, target="jsonl", rows_per_file=1)
    assert len(parts["files"]) == 2 and parts["key"] != whole["key"]
    assert _payload(app, parts) + _payload(app, parts, 1) == _payload(app, whole)
    assert app.prepare_training_package(run_ids=[one, two], target="bailian")["files"][0]["rows"] == 3
    with pytest.raises(ValueError, match="archive_source_changed"):
        app.prepare_training_package(**opts, expected_versions={})
    with pytest.raises(ValueError, match="selection_changed"):
        app.prepare_training_package(run_ids=[one], source_keys=["c" * 64])
    with pytest.raises(ValueError, match="invalid_training_export_options"):
        app.prepare_training_package(**opts, rows_per_file=0, target="jsonl")


def test_stale_source_ledger_is_not_attributed_to_wrong_row(tmp_path):
    one = _release(tmp_path, "1", [("Q1", "a"), ("Q2", "b")])
    folder = tmp_path / "workflows" / one / "artifacts"
    ledger = folder / "sft.records.json"
    ledger.write_text(json.dumps(json.loads(ledger.read_text())[::-1]))
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["sha256"][ledger.name] = file_hash(ledger)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    app = dataset_application(tmp_path, tmp_path)
    source, = app.training_sources([one])[one]
    assert source["name"] == "未标注来源" and source["counts"] == {"sft": 2}
    with pytest.raises(ValueError, match="selection_changed"):
        app.prepare_training_package(run_ids=[one], source_keys=["a" * 64])
    packed = app.prepare_training_package(run_ids=[one], source_keys=[source["key"]])
    with ZipFile(BytesIO(_payload(app, packed))) as z:
        assert len(z.read("records.jsonl").splitlines()) == 2
