"""End-to-end export, detached conversion and integrity failures, with no generator."""
import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image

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


def test_repack_same_portable_zip_for_all_platforms_without_changing_it(tmp_path):
    pair = {"prompt": [QUESTION], "chosen": [ANSWER], "rejected": [{**ANSWER, "content": "Other"}]}
    _run(tmp_path, multiturn=[{"messages": [GUIDE, QUESTION, ANSWER, QUESTION, ANSWER]}],
         dpo=[pair], orpo=[pair], cpt=[{"text": "Corpus"}])
    app = dataset_application(tmp_path, tmp_path)
    payload = _download(app, app.prepare_training_package(run_id=RUN))
    source = BytesIO(payload)
    keys = set()
    for target in ("bailian", "ark", "llamafactory", "ms-swift", "trl"):
        result = app.prepare_training_package(source=source, target=target)
        assert result["key"] not in keys and result["format"] == f"{target}/v1"
        keys.add(result["key"])
        assert result["accepted"] == 4 and result["duplicate_projections"] == 1
        assert result["excluded"] == 0 and result["removed_system_messages"] == 1
        if target in ("ark", "bailian"):
            assert {f["kind"]: f["rows"] for f in result["files"]} == {"text": 2, "cpt": 1, "dpo": 1}
            continue
        with ZipFile(BytesIO(_download(app, result))) as archive:
            assert result["files"][0]["counts"] == {"text": 1, "cpt": 1, "dpo": 1}
            if target == "llamafactory":
                assert json.loads(archive.read("dataset_info.json"))["shujian_dpo"]["ranking"]
            assert archive.read("text.jsonl").count(b"Derivation") == 2
            assert archive.read("dpo.jsonl").count(b"Derivation") == 2
        direct = app.prepare_training_package(source=source, target=target, reasoning="answer_only")
        with ZipFile(BytesIO(_download(app, direct))) as archive:
            assert not any(b"Derivation" in archive.read(f) for f in archive.namelist())
    blocked = app.prepare_training_package(source=source, target="vertex")
    assert blocked["issues"] == {"vertex_reasoning_unsupported": 1, "vertex_unsupported_record_type": 3}
    assert [f["name"] for f in blocked["files"]] == ["issues.jsonl"]
    direct = app.prepare_training_package(source=source, target="vertex", reasoning="answer_only")
    assert direct["accepted"] == 1 and direct["excluded"] == 3
    assert len(json.loads(_download(app, direct))["contents"]) == 4
    assert source.getvalue() == payload


def test_original_image_in_local_archives_and_inline_in_ark(tmp_path):
    image = BytesIO()
    Image.new("RGB", (1100, 80), "red").save(image, format="PNG")
    raw = image.getvalue()
    digest = sha256(raw).hexdigest()
    ref = f"images/{digest}.png"
    question = {**QUESTION, "content": "<image>Compare<image>"}
    run = _run(tmp_path, multiturn=[{"messages": [question, ANSWER, QUESTION, ANSWER], "images": [ref, ref]}])
    folder = run / "artifacts"
    (folder / "images").mkdir()
    (folder / ref).write_bytes(raw)
    records = folder / "multiturn.records.json"
    records.write_text(json.dumps([{"status": "eligible", "images": [ref, ref]}]))
    manifest = json.loads((folder / "manifest.json").read_bytes())
    manifest["visual_sft_version"] = 1
    manifest["sha256"][records.name] = file_hash(records)
    manifest["sha256"][ref] = digest
    (folder / "manifest.json").write_text(json.dumps(manifest))
    app = dataset_application(tmp_path, tmp_path)
    for target in ("llamafactory", "ms-swift", "trl"):
        result = app.prepare_training_package(run_id=RUN, target=target)
        with ZipFile(BytesIO(_download(app, result))) as archive:
            assert archive.namelist().count(ref) == 1 and archive.read(ref) == raw
            assert json.loads(archive.read("vision.jsonl"))["images"] == [ref, ref]
    result = app.prepare_training_package(run_id=RUN, target="ark")
    first, second = map(json.loads, _download(app, result).splitlines())
    blocks = first["messages"][0]["content"]
    assert second["messages"][0]["content"] == blocks
    assert blocks[0] == blocks[2] and blocks[1]["text"] == "Compare"
    assert base64.b64decode(blocks[0]["image_url"]["url"].split(",")[1]) == raw


def test_bailian_text_and_image_subsets_follow_the_turn_that_introduced_the_image(tmp_path):
    image = BytesIO()
    Image.new("RGB", (16, 8), "red").save(image, format="PNG")
    raw = image.getvalue()
    digest = sha256(raw).hexdigest()
    ref = f"images/{digest}.png"
    mixed = {"messages": [QUESTION, ANSWER, {**QUESTION, "content": "<image>Compare"}, ANSWER], "images": [ref]}
    run = _run(tmp_path, multiturn=[mixed], cpt=[{"text": "Document"}])
    folder = run / "artifacts"
    (folder / "images").mkdir()
    (folder / ref).write_bytes(raw)
    records = folder / "multiturn.records.json"
    records.write_text(json.dumps([{"status": "eligible", **mixed}]))
    manifest = json.loads((folder / "manifest.json").read_bytes())
    manifest["visual_sft_version"] = 1
    manifest["sha256"].update({records.name: file_hash(records), ref: digest})
    (folder / "manifest.json").write_text(json.dumps(manifest))
    app = dataset_application(tmp_path, tmp_path)
    text, vision, empty = (app.prepare_training_package(run_id=RUN, target="bailian", bailian_kind=kind)
                           for kind in ("text", "vision", "dpo"))
    assert len({r["key"] for r in (text, vision, empty)}) == 3
    assert text["portable"]["key"] == vision["portable"]["key"]
    assert [f["name"] for f in text["files"]] == ["text.jsonl"]
    assert len(json.loads(_download(app, text))["messages"]) == 2
    assert [f["name"] for f in vision["files"]] == ["vision.zip"]
    assert text["skipped"] == vision["skipped"] == 1
    assert empty["skipped"] == 2 and not empty["files"] and not empty["excluded"]
    with ZipFile(BytesIO(_download(app, vision))) as archive:
        messages = json.loads(archive.read("data.jsonl"))["messages"]
        assert len(messages) == 4 and messages[0]["content"] == [{"text": "Question"}]
        assert archive.read(messages[2]["content"][0]["image"]) == raw
