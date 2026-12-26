"""Exercise the ordinary workflow publisher and both downloadable training ZIPs."""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest
from PIL import Image

from lib.bootstrap.datasets import dataset_application, write_paired_answer_files
from lib.contexts.datasets.contracts import paired_training_records
from lib.infrastructure import training_workflow as engine
from lib.infrastructure.workflow_rows import write_jsonl
from lib.infrastructure.workflow_store import file_hash, verify_artifacts
from lib.io_utils import atomic_json


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # No generation or model transport in these packaging tests.


def _workflow(root, *, visual=True, targets=("sft", "multiturn"), visual_dpo=False):
    run_id = engine.create_run(root, brief="Explain the observation.", targets=list(targets),
                               package_review={"enabled": False})
    path = engine.run_path(root, run_id)
    recipe = engine.read_json(path / "recipe.json")
    if visual:
        recipe["visual_sft_version"] = 1
    else:
        recipe.pop("visual_sft_version", None)
    if visual_dpo:
        recipe["visual_preference_version"] = 1
    atomic_json(path / "recipe.json", recipe)
    state = engine.read_json(path / "state.json")
    atomic_json(path / "state.json", {**state, "recipe_hash": engine.digest(recipe)})
    atomic_json(path / "input_records.json", [])
    return engine.Workflow(root, run_id, root)


def _original(worker, color, suffix="png"):
    raw = BytesIO()
    Image.new("RGB", (9, 7), color).save(raw, format="JPEG" if suffix in {"jpg", "jpeg"} else suffix.upper())
    payload = raw.getvalue()
    name = f"images/{sha256(payload).hexdigest()}.{suffix}"
    (worker.path / "images").mkdir(exist_ok=True)
    (worker.path / name).write_bytes(payload)
    return name, payload


def _row(key, *images, grade=None):
    row = {"status": "eligible", "source_id": "source", "id": key, "messages": [
        {"role": "user", "content": "<image>\n" * len(images) + f"What color is {key}?"},
        {"role": "assistant", "content": "Red.", "reasoning_content": "It is red."}]}
    if images:
        row.update(images=list(images), source_context={"images": list(images)})
    if grade:
        row["review_repair"] = {"grade": grade}
    return row


def _publish(worker, sft, multiturn=()):
    worker.package({"sft": sft, "multiturn": multiturn})
    atomic_json(worker.path / "state.json", {**worker.state, "status": "completed"})


def test_native_images_survive_relocation_preview_and_filtered_zip(tmp_path):
    worker = _workflow(tmp_path)
    first, red = _original(worker, "red")
    second, blue = _original(worker, "blue", "jpeg")
    third, black = _original(worker, "black", "webp")
    unused, _ = _original(worker, "gray", "jpg")
    dialogue = _row("dialogue", first)
    dialogue["messages"][0]["content"] = "<image>"
    dialogue["messages"].extend([{"role": "user", "content": "How many?"}, {"role": "assistant", "content": "One."}])
    _publish(worker, [_row("text"), _row("pair", first, second), _row("discard", first, third, grade="B"),
                      {**_row("unused", unused), "status": "quarantined"}], [dialogue])
    run_id = worker.path.name
    app = dataset_application(tmp_path, tmp_path)
    # The delivery must resolve its files from artifacts alone.
    (worker.path / "images").rename(worker.path / "private-inputs")
    contents = app.package_contents(run_id)
    assert contents["manifest"]["counts"] == {"sft": 3, "multiturn": 1}
    assert contents["manifest"]["visual_sft_version"] == 1
    assert {item["name"] for item in contents["files"]} == set(contents["manifest"]["sha256"])
    assert app.artifact_preview(run_id, "sft")[1]["images"] == [first, second]
    assert app.artifact_file(run_id, second) == blue
    assert app.artifact_image(run_id, first) == red
    assert contents["quality"]["trainer_exports"]["sft"]["status"] == "incompatible"
    with ZipFile(BytesIO(app.bundle(run_id))) as archive:
        names = archive.namelist()
        assert names.count(first) == 1 and unused not in names and "trl_sft.jsonl" not in names
        assert archive.read(first) == red and archive.read(second) == blue and archive.read(third) == black
        assert json.loads(archive.read("multiturn.jsonl"))["images"] == [first]
        archive.extractall(tmp_path / "moved" / "artifacts")
    assert verify_artifacts(tmp_path / "moved") == contents["manifest"]
    result = app.export_without_grade_b(run_id)
    with ZipFile(BytesIO(app.download_without_grade_b(run_id, result["sha256"]))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["counts"] == {"sft": 2, "multiturn": 1}
        assert archive.namelist().count(first) == 1 and third not in archive.namelist()
        assert archive.read(first) == red and archive.read(second) == blue
        assert manifest["sha256"][second] == sha256(blue).hexdigest()


@pytest.mark.parametrize("fault", ["missing", "wrong", "reference", "placeholder", "binding", "contract", "mime"])
def test_missing_or_mismatched_original_cannot_publish(tmp_path, fault):
    worker = _workflow(tmp_path)
    name, raw = _original(worker, "red")
    row = _row("sample", name)
    if fault == "missing":
        (worker.path / name).unlink()
    elif fault == "wrong":
        (worker.path / name).write_bytes(_original(worker, "blue")[1])
    elif fault == "reference":
        row = _row("sample", "images/../" + name)
    elif fault == "placeholder":
        row["messages"][0]["content"] = "What color?"
    elif fault == "binding":
        row["source_context"]["images"] = [_original(worker, "blue")[0]]
    elif fault == "contract":
        row["source_context"]["qa_contract"] = {"visual_images": [_original(worker, "blue")[0]]}
    elif fault == "mime":
        fake = name.replace(".png", ".jpg")
        (worker.path / fake).write_bytes(raw)
        row = _row("sample", fake)
    with pytest.raises(ValueError, match="visual_source|training_image"):
        _publish(worker, [row])
    assert not (worker.path / "artifacts/manifest.json").exists()


@pytest.mark.parametrize("fault", ["changed", "omitted", "unlisted", "renamed", "swapped"])
def test_download_rechecks_references_even_with_cached_zip(tmp_path, fault):
    worker = _workflow(tmp_path)
    name, _ = _original(worker, "red")
    other, blue = _original(worker, "blue")
    _publish(worker, [_row("sample", name, other)])
    run_id, folder = worker.path.name, worker.path / "artifacts"
    app = dataset_application(tmp_path, tmp_path)
    manifest = app.package_contents(run_id)["manifest"]
    app.prepare_bundle(run_id)
    if fault in {"changed", "renamed"}:
        (folder / name).write_bytes(blue)
        if fault == "renamed":
            manifest["sha256"][name] = sha256(blue).hexdigest()
    elif fault == "omitted":
        (folder / name).unlink()
        del manifest["sha256"][name]
    elif fault == "unlisted":
        spare, payload = _original(worker, "white")
        (folder / spare).write_bytes(payload)
    else:
        file = folder / "sft.jsonl"
        data = json.loads(file.read_bytes())
        data["images"].reverse()
        file.write_text(json.dumps(data) + "\n", encoding="utf8")
        manifest["sha256"][file.name] = file_hash(file)
    atomic_json(folder / "manifest.json", manifest)
    for action in (app.package_contents, app.bundle, app.export_without_grade_b):
        with pytest.raises(ValueError, match="artifact_|training_image_"):
            action(run_id)


def test_image_bytes_undergo_the_same_export_credential_scan(tmp_path, monkeypatch):
    worker = _workflow(tmp_path)
    _, raw = _original(worker, "red")
    secret = "test-export-credential-123456789"
    payload = raw + secret.encode()
    reference = f"images/{sha256(payload).hexdigest()}.png"
    (worker.path / reference).write_bytes(payload)
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    with pytest.raises(ValueError, match="export_contains_configured_credential"):
        _publish(worker, [_row("sample", reference)])
    assert not (worker.path / "artifacts/manifest.json").exists()


def test_hard_link_cannot_substitute_for_a_portable_copy(tmp_path):
    worker = _workflow(tmp_path)
    name, _ = _original(worker, "red")
    _publish(worker, [_row("sample", name)])
    exported = worker.path / "artifacts" / name
    exported.unlink()
    exported.hardlink_to(worker.path / name)
    with pytest.raises(ValueError, match="invalid_visual_source"):
        verify_artifacts(worker.path)


@pytest.mark.parametrize("target", ["sft", "multiturn"])
def test_both_reasoning_views_require_the_reviewed_images(tmp_path, target):
    worker = _workflow(tmp_path)
    run, folder = worker.path, worker.path / "artifacts"
    first, red = _original(worker, "red", "jpg")
    second, _ = _original(worker, "blue")
    graded = [{**_row(key, name, grade=grade), "guided_review": {"version": 2}}
              for key, name, grade in [("keep", first, "A"), ("remove", second, "B")]]
    rows = [_row("ungraded"), *graded]
    _publish(worker, rows if target == "sft" else [], rows if target == "multiturn" else [])
    manifest = verify_artifacts(run)
    recipe = {**worker.recipe, "guided_review": {"version": 2}, "review_repair": {"paired_answers": True}}
    atomic_json(run / "recipe.json", recipe)
    manifest["recipe_hash"] = engine.digest(recipe)
    # Recreate the two guided views of this native dataset without calling a reviewer.
    views = [paired_training_records(row) for row in graded]
    files = [f"{target}.{mode}.jsonl" for mode in ("with-reasoning", "answer-only")]
    for name, values in zip(files, zip(*views)):
        write_jsonl(folder / name, values)
        manifest["sha256"][name] = file_hash(folder / name)
    atomic_json(folder / "manifest.json", manifest)
    app = dataset_application(tmp_path, tmp_path)
    receipt = app.export_without_grade_b(run.name)
    with ZipFile(receipt["path"]) as archive:
        assert archive.read(first) == red and second not in archive.namelist()
        for name in files:
            assert json.loads(archive.read(name))["images"] == [first]
    direct = folder / files[1]
    broken = [dict(pair[1]) for pair in views]
    del broken[0]["images"]
    write_jsonl(direct, broken)
    manifest["sha256"][direct.name] = file_hash(direct)
    atomic_json(folder / "manifest.json", manifest)
    with pytest.raises(ValueError, match="training_image_binding_mismatch"):
        app.bundle(run.name)
    write_paired_answer_files(folder, target, [], recipe)
    assert not any((folder / name).exists() for name in files)


def test_resume_refreshes_only_images_needed_by_new_selection(tmp_path):
    worker = _workflow(tmp_path)
    first, _ = _original(worker, "red")
    second, blue = _original(worker, "blue")
    _publish(worker, [_row("one", first)])
    _publish(worker, [_row("two", second)])
    manifest = verify_artifacts(worker.path)
    assert first not in manifest["sha256"] and not (worker.path / "artifacts" / first).exists()
    assert (worker.path / "artifacts" / second).read_bytes() == blue
    _publish(worker, [_row("text")])
    assert not (worker.path / "artifacts/images").exists()


def test_unversioned_text_task_retains_legacy_zip_and_trl(tmp_path):
    worker = _workflow(tmp_path, visual=False)
    _publish(worker, [_row("legacy")])
    manifest = verify_artifacts(worker.path)
    assert "visual_sft_version" not in manifest
    assert "trl_sft.jsonl" in manifest["sha256"]
    assert not (worker.path / "artifacts/images").exists()


def test_visual_dpo_preserves_originals_when_sft_is_filtered_and_checks_prompt_turns(tmp_path):
    worker = _workflow(tmp_path, targets=("sft", "dpo"), visual_dpo=True)
    first, red = _original(worker, "red")
    second, _ = _original(worker, "blue")

    def verdict(score):
        return {"keep": score >= 4, "grounded": True, "reasoning_valid": True,
                "correctness": score, "reason": "Checked the figure.",
                "scores": dict.fromkeys(("correctness", "reasoning", "grounding", "instruction", "safety"), score)}

    def pair(key, ref, grade):
        row = _row(key, ref, grade=grade)
        question, answer = row.pop("messages")
        return {**row, "prompt": [{"role": "user", "content": "Ready?"}, {"role": "assistant", "content": "Yes."},
                                   question], "chosen": [answer], "rejected": [{"role": "assistant", "content": "Gray."}],
                "preference": {"dimension": "correctness", "minimum_gap": 2,
                               "chosen": verdict(5), "rejected": verdict(1)}}

    worker.package({"sft": [_row("sft", first, grade="B")],
                    "dpo": [pair("keep", first, "A"), pair("remove", second, "B")]})
    atomic_json(worker.path / "state.json", {**worker.state, "status": "completed"})
    (worker.path / "images").rename(worker.path / "private-inputs")
    folder = worker.path / "artifacts"
    manifest = verify_artifacts(worker.path)
    assert manifest["counts"] == {"sft": 1, "dpo": 2} and manifest["visual_preference_version"] == 1
    assert manifest["sha256"][first] == sha256(red).hexdigest() and second in manifest["sha256"]
    assert "trl_dpo.jsonl" not in manifest["sha256"]
    report = engine.read_json(folder / "quality.json")["trainer_exports"]["dpo"]
    assert report["summary"]["reasons"] == {"trl_multimodal_content_unsupported": 2}
    app = dataset_application(tmp_path, tmp_path)
    with ZipFile(app.export_without_grade_b(worker.path.name)["path"]) as archive:
        subset = json.loads(archive.read("manifest.json"))
        assert subset["counts"] == {"sft": 0, "dpo": 1} and subset["visual_preference_version"] == 1
        assert archive.read(first) == red and second not in archive.namelist()
        assert json.loads(archive.read("dpo.jsonl"))["images"] == [first]

    data = folder / "dpo.jsonl"
    kept, removed = map(json.loads, data.read_bytes().splitlines())
    kept["prompt"][0]["content"] = "<image>Ready?"
    kept["prompt"][-1]["content"] = "What color?"
    write_jsonl(data, [kept, removed])
    manifest["sha256"][data.name] = file_hash(data)
    atomic_json(folder / "manifest.json", manifest)
    with pytest.raises(ValueError, match="training_image_binding_mismatch"):
        verify_artifacts(worker.path)


def test_visual_derivatives_are_isolated_without_losing_the_sft_or_text_rows(tmp_path):
    worker = _workflow(tmp_path, targets=("sft", "cot", "dpo", "orpo", "rlaif"))
    name, _ = _original(worker, "red")
    sample = _row("picture", name)
    prompt = sample["messages"][:-1]
    base = {"id": "picture", "source_id": "source", "status": "eligible"}
    pair = {**base, "prompt": prompt, "chosen": [sample["messages"][-1]],
            "rejected": [{"role": "assistant", "content": "Blue."}]}
    cot = {**base, "question": prompt, "reasoning": ["It is red."], "answer": "Red."}
    text = {**cot, "id": "text", "question": "Which color is a ripe tomato?"}
    worker.package({"sft": [sample], "cot": [cot, text, {**cot, "question": "<image>\nColor?"}],
                    "dpo": [pair], "orpo": [pair], "rlaif": [pair]})
    folder = worker.path / "artifacts"
    manifest = verify_artifacts(worker.path)
    assert manifest["counts"] == {"sft": 1, "cot": 1, "dpo": 0, "orpo": 0, "rlaif": 0}
    assert json.loads((folder / "cot.jsonl").read_bytes())["question"] == text["question"]
    assert json.loads((folder / "sft.jsonl").read_bytes())["images"] == [name]
    quality = engine.read_json(folder / "quality.json")
    for target in ("cot", "dpo", "orpo", "rlaif"):
        assert quality["targets"][target]["reasons"] == {
            "visual_training_target_unsupported": 2 if target == "cot" else 1}
        first = engine.read_json(folder / f"{target}.records.json")[0]
        assert first["status"] == "quarantined"
