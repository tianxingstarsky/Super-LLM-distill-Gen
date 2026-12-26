"""End-to-end export, detached conversion and integrity failures, with no generator."""
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from lib.bootstrap.datasets import dataset_application, open_training_bundle
from lib.infrastructure.workflow_store import file_hash, verify_artifacts


RUN = "e" * 32
GUIDE = {"role": "system", "content": "<working_principles>\nGenerated guidance\n</working_principles>"}
QUESTION = {"role": "user", "content": "Question"}
ANSWER = {"role": "assistant", "content": "Answer", "reasoning_content": "Derivation"}


def _run(output, **records):
    run = output / "workflows" / RUN
    folder = run / "artifacts"
    folder.mkdir(parents=True)
    (run / "state.json").write_text('{"status":"completed"}')
    (run / "recipe.json").write_text("{}")
    for kind, rows in records.items():
        (folder / f"{kind}.jsonl").write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in rows))
    for extra in ("quality.json", "sft.records.json", "sft.answer-only.jsonl", "trl_sft.jsonl", "agent.negative.jsonl"):
        (folder / extra).write_text('{"private":"audit"}')
    manifest = {"run_id": RUN, "status": "complete", "counts": {k: len(v) for k, v in records.items()},
                "sha256": {f.name: file_hash(f) for f in folder.iterdir()}}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return run


def _download(app, receipt, file=None):
    info = file or receipt["files"][0]
    return app.training_file(receipt["key"], info["name"], info["sha256"])


def test_repack_from_only_the_downloaded_bytes_with_no_project_state(tmp_path):
    dialogue = [GUIDE, QUESTION, ANSWER, QUESTION, {**ANSWER, "reasoning_content": "Updated derivation"}]
    run = _run(tmp_path, multiturn=[{"messages": dialogue}])
    original = verify_artifacts(run)
    app = dataset_application(tmp_path, tmp_path)
    exported = app.prepare_training_package(run_id=RUN, target="bailian")
    payload = _download(app, exported["portable"])
    with ZipFile(BytesIO(payload)) as z:
        assert sorted(z.namelist()) == ["manifest.json", "records.jsonl"]
    with open_training_bundle(BytesIO(payload)) as bundle:
        record, = bundle.records()
        assert record["messages"] == dialogue
        assert record["metadata"]["internal_system_indices"] == [0]
    fresh = dataset_application(tmp_path, tmp_path / "fresh")
    converted = fresh.prepare_training_package(source=BytesIO(payload), target="bailian")
    assert converted["files"] == exported["files"]
    assert converted["removed_system_messages"] == 1
    first, second = map(json.loads, _download(fresh, converted).splitlines())
    assert first["messages"][-1]["content"] == "<think>\nDerivation\n</think>\n\nAnswer"
    assert second["messages"][1] == {"role": "assistant", "content": "Answer"}
    assert second["messages"][-1]["content"] == "<think>\nUpdated derivation\n</think>\n\nAnswer"
    direct = fresh.prepare_training_package(source=BytesIO(payload), target="bailian",
                                            reasoning="answer_only", system_policy="preserve")
    assert direct["key"] != converted["key"]
    assert json.loads(_download(fresh, direct))["messages"] == [
        {k: v for k, v in m.items() if k != "reasoning_content"} for m in dialogue]
    assert verify_artifacts(run) == original


def test_quarantine_incompatible_source_and_report_original_line(tmp_path):
    _run(tmp_path, sft=[{"messages": [QUESTION, ANSWER]},
                        {"messages": [QUESTION, {"role": "system", "content": "business"}, ANSWER]}])
    app = dataset_application(tmp_path, tmp_path)
    result = app.prepare_training_package(run_id=RUN, target="bailian")
    assert result["accepted"] == result["excluded"] == 1
    assert result["files"][0]["rows"] == 1
    issue = json.loads(_download(app, result, result["files"][1]))
    assert issue["line"] == 2 and issue["id"].endswith("/sft/2")
    assert issue["code"] == "bailian_invalid_system_position"
    assert result["portable"]["accepted"] == 2


def test_duplicate_platform_views_do_not_duplicate_the_preference_pair(tmp_path):
    pair = {"prompt": [QUESTION], "chosen": [ANSWER], "rejected": [{**ANSWER, "content": "Other"}]}
    _run(tmp_path, dpo=[pair], orpo=[pair])
    app = dataset_application(tmp_path, tmp_path)
    result = app.prepare_training_package(run_id=RUN, target="bailian")
    assert result["duplicate_projections"] == 1
    assert result["accepted"] == 2 and result["files"][0]["rows"] == 1
    assert json.loads(_download(app, result))["chosen"]["content"].endswith("Answer")


def test_changed_bytes_are_rejected_at_each_boundary(tmp_path):
    run = _run(tmp_path, cpt=[{"text": "source"}])
    app = dataset_application(tmp_path, tmp_path)
    master = app.prepare_training_package(run_id=RUN)
    damaged = BytesIO()
    with ZipFile(BytesIO(_download(app, master))) as original, ZipFile(damaged, "w") as forged:
        forged.writestr("manifest.json", original.read("manifest.json"))
        forged.writestr("records.jsonl", b"{}\n")
    with pytest.raises(ValueError, match="archive_integrity_error"):
        app.prepare_training_package(target="bailian", source=damaged)
    assert [p.name for p in (tmp_path / "training-packages").iterdir() if p.is_dir()] == [master["key"]]
    (Path(master["directory"]) / master["files"][0]["name"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="archive_integrity_error"):
        _download(app, master)
    (run / "artifacts" / "cpt.jsonl").write_bytes(b"changed")
    with pytest.raises(ValueError, match="artifact_integrity_error"):
        app.prepare_training_package(run_id=RUN)
