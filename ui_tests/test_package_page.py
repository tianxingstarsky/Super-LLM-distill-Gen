"""Exercise the output package flow through Streamlit widgets."""
from __future__ import annotations

import hashlib
import io
import json
import re
import time
from pathlib import Path
import zipfile

import pytest
from streamlit.testing.v1 import AppTest


ROOT = Path(__file__).resolve().parent.parent


def test_current_human_release_is_shown_before_the_original_candidate_package():
    from tests.test_review_navigation import PACKAGE_SCRIPT
    script = PACKAGE_SCRIPT.replace("def list_releases(self): return []", '''def list_releases(self):
        return [dict(id=identity, name='approved-v0001', kind='review', run_id=run,
                     path='/local/' + identity, created_at='2026-10-24', verified=True,
                     target='orpo', counts=dict(approved=1, rejected=1), unverified_files=[],
                     files=[dict(name='review.json',path='/local/review.json',bytes=100,sha256='a'*64),
                            dict(name='orpo.jsonl',path='/local/orpo.jsonl',bytes=20,sha256='b'*64)])
                for identity,run in [('chosen-release','chosen-run'),('other-release','other-run')]]
    def release_file(self, release_id, filename): return b'{}' ''')
    ui = AppTest.from_string(script).run()
    assert not ui.exception
    picker = ui.selectbox(key="package-release:fixture")
    assert picker.value == "chosen-release"
    assert len(set(picker.options)) == 2
    assert ui.selectbox(key="package-release-file:fixture:chosen-release").value == "orpo.jsonl"
    assert any("自动质检包保留审核前的候选" in item.value for item in ui.info)
    markup = "\n".join(str(item.value) for item in ui.get("html"))
    assert markup.index("已有本地发布版本") < markup.index("交付包与所含文件")
    assert any(item.label == "校验并下载文件" for item in ui.download_button)


def wait_for_package(app, run_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        app.run()
        assert not app.exception
        if f"verified-package:{run_id}" in app.session_state:
            return
        time.sleep(0.05)
    raise AssertionError("Background package did not finish")


def test_active_package_poll_does_not_load_large_artifacts(tmp_path, monkeypatch):
    from filelock import FileLock
    from lib import workspace as ws
    from lib.infrastructure import review_release_jobs as jobs
    from lib.contexts.datasets.infrastructure.driver import FilesystemDatasetDriver
    from lib.infrastructure.training_workflow import Workflow, create_run

    monkeypatch.setattr(ws, "ROOT", tmp_path)
    monkeypatch.setattr(ws, "SEEDS_DIR", tmp_path / "data/seeds")
    monkeypatch.setattr(ws, "REGISTRY_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(ws, "WORKSPACES_DIR", tmp_path / "legacy")
    monkeypatch.setattr(ws, "CURRENT_PATH", tmp_path / "current.json")
    source = tmp_path / "data/seeds"
    source.mkdir(parents=True)
    guide = source / "guide.txt"
    guide.write_text("Disconnect power before checking wiring.", encoding="utf-8")
    name = ws.DEFAULT
    run_id = create_run(ws.out(name), sources=[guide], targets=["cpt"], name="Background package")
    Workflow(ws.out(name), run_id, ROOT).execute()
    driver = FilesystemDatasetDriver(ROOT, ws.out(name))
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *args, **kwargs: None)
    job = driver.start_bundle(run_id)
    path = jobs._paths(ws.out(name), run_id, "workflow")
    jobs.atomic_json(path, {**job, "status": "running", "phase": "archive", "done": 1024, "total": 4096})

    def no_artifact_load(*args):
        raise AssertionError("Polling must not scan large artifacts")

    monkeypatch.setattr(FilesystemDatasetDriver, "package_contents", no_artifact_load)
    app = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    app.session_state["ws"] = name
    app.session_state["nav"] = "输出打包"
    app.session_state["ui_language"] = "en"
    with FileLock(str(path) + ".active.lock", timeout=0):
        app.run()
        assert not app.exception
        app.run()
        assert not app.exception
        assert any(button.label == "Stop packaging" for button in app.button)
        assert any(progress.value == 25 for progress in app.get("progress"))
        markup = "".join(str(item.value) for item in app.get("html"))
        visible = re.sub(r"<style\b[^>]*>.*?</style>", "", markup, flags=re.S)
        visible = re.sub(r"<[^>]*>", "", visible)
        assert not re.search(r"[\u4e00-\u9fff]", visible), visible


def test_review_entry_only_exposes_supported_nonempty_artifacts():
    from lib.presentation.streamlit.package_page import _review_choices

    state = {"targets": ["orpo", "cpt", "dpo", "sft"]}
    manifest = {"counts": {"orpo": 3, "cpt": 0, "dpo": 2, "sft": 1}}
    assert _review_choices(state, manifest) == [
        ("sft", "SFT 数据调整"), ("dpo", "DPO 偏好优化"),
        ("orpo", "ORPO 偏好优化")]


def test_empty_workflow_state_shows_real_local_release(tmp_path, monkeypatch):
    from lib import workspace as ws
    from lib.infrastructure.training_workflow import create_run

    monkeypatch.setattr(ws, "ROOT", tmp_path)
    monkeypatch.setattr(ws, "SEEDS_DIR", tmp_path / "data/seeds")
    monkeypatch.setattr(ws, "REGISTRY_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(ws, "WORKSPACES_DIR", tmp_path / "legacy")
    monkeypatch.setattr(ws, "CURRENT_PATH", tmp_path / "current.json")
    source = tmp_path / "data/seeds"
    source.mkdir(parents=True)
    workspace_id = ws.DEFAULT
    folder = ws.out(workspace_id) / "export" / "published-one"
    folder.mkdir(parents=True)
    data = b'{"messages":[]}\n'
    (folder / "sft.jsonl").write_bytes(data)
    (folder / "quality.json").write_text('{"reviewed":1}', encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({
        "status": "complete", "format": "chat", "created_at": "2026-09-23T00:00:00+00:00",
        "sha256": {"sft.jsonl": hashlib.sha256(data).hexdigest()},
    }), encoding="utf-8")
    guide = source / "guide.txt"
    guide.write_text("Disconnect power before checking wiring.", encoding="utf-8")
    create_run(ws.out(workspace_id), sources=[guide], targets=["cpt"], name="Unfinished workflow")

    app = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    app.session_state["ws"] = workspace_id
    app.session_state["nav"] = "输出打包"
    app.run()

    assert not app.exception
    page = "\n".join(str(item.value) for item in app.get("html"))
    assert any(item.value == "暂无新的工作流训练包" for item in app.info)
    assert "已有本地发布版本" in page
    assert "published-one" in page
    assert "准备第一个训练数据包" not in page
    assert any(str(folder.resolve()) in str(item.value) for item in app.code)
    assert any(item.label == "校验并下载文件" for item in app.download_button)
    elements = list(app.main)
    release_position = next(index for index, item in enumerate(elements)
                            if item.type == "html" and "已有本地发布版本" in str(item.value))
    notice_position = next(index for index, item in enumerate(elements)
                           if item.type == "info" and item.value == "暂无新的工作流训练包")
    assert release_position < notice_position
    visible = re.sub(r"<style\b[^>]*>.*?</style>", "", page, flags=re.S)
    assert not any(label in visible for label in ("支持的训练目标", "导出前检查", "最近工作流"))
    app.button(key="package-empty-history").click().run()
    assert not app.exception and app.session_state["nav"] == "任务管理"


def test_post_bundle_check_rejects_changed_or_extra_files():
    from lib.infrastructure.workflow_archive import verify_archive as _verify_archive

    content = b'{"text":"verified"}\n'
    manifest = {"sha256": {"cpt.jsonl": hashlib.sha256(content).hexdigest()},
                "status": "complete"}

    def package(payload: bytes, extra: bool = False) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("cpt.jsonl", payload)
            if extra:
                archive.writestr("unlisted.txt", b"unexpected")
        return buffer.getvalue()

    _verify_archive(package(content), manifest)
    with pytest.raises(ValueError, match="archive_integrity_error"):
        _verify_archive(package(b"tampered"), manifest)
    with pytest.raises(ValueError, match="archive_inventory_mismatch"):
        _verify_archive(package(content, extra=True), manifest)


def test_verified_workflow_outputs_can_be_prepared_for_download(tmp_path, monkeypatch):
    from lib import workspace as ws

    monkeypatch.setattr(ws, "ROOT", tmp_path)
    monkeypatch.setattr(ws, "SEEDS_DIR", tmp_path / "data/seeds")
    monkeypatch.setattr(ws, "REGISTRY_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(ws, "WORKSPACES_DIR", tmp_path / "legacy")
    monkeypatch.setattr(ws, "CURRENT_PATH", tmp_path / "current.json")
    source = tmp_path / "data/seeds"
    source.mkdir(parents=True)
    name = ws.DEFAULT
    run_id = "c" * 32
    run = ws.out(name) / "workflows" / run_id
    artifacts = run / "artifacts"
    artifacts.mkdir(parents=True)
    data = artifacts / "cpt.jsonl"
    quality = artifacts / "quality.json"
    data.write_text('{"text":"设备检查前应先断电。"}\n', encoding="utf-8")
    quality.write_text(json.dumps({"targets": {"cpt": {"eligible": 1, "total": 1, "reasons": {}}}}), encoding="utf-8")
    (run / "state.json").write_text(json.dumps({
        "id": run_id, "name": "CPT 输出验收", "status": "completed", "targets": ["cpt"],
        "created_at": "2026-09-23T00:00:00+00:00", "updated_at": "2026-09-23T00:00:00+00:00",
        # State is not the verified quality source. The page must read quality.json.
        "quality": {"targets": {"cpt": {"eligible": 1, "total": 100, "reasons": {}}}}, "usage": {},
    }), encoding="utf-8")
    (artifacts / "manifest.json").write_text(json.dumps({
        "status": "complete", "run_id": run_id, "release_kind": "automatically_checked_candidate",
        "created_at": "2026-09-23T00:00:00+00:00", "sources": [], "counts": {"cpt": 1},
        "sha256": {"cpt.jsonl": hashlib.sha256(data.read_bytes()).hexdigest(),
                   "quality.json": hashlib.sha256(quality.read_bytes()).hexdigest()},
    }), encoding="utf-8")

    app = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    app.session_state["ws"] = name
    app.session_state["nav"] = "输出打包"
    app.run()
    assert not app.exception
    assert any(item.value == "输出打包" for item in app.title)
    assert any("包内容预览" in str(item.value) for item in app.get("html"))
    assert any("设备检查前应先断电" in str(item.value) for item in app.get("html"))
    assert any("入库率" in str(item.value) and "100%" in str(item.value) and "1 / 1 候选" in str(item.value)
               for item in app.get("html"))
    assert any('data-kind="zip"' in str(item.value) and "原生 JSONL" in str(item.value)
               for item in app.get("html"))
    assert any('data-ready="false"' in str(item.value) for item in app.get("html"))

    next(button for button in app.button if button.label == "生成并校验完整 ZIP").click().run()
    wait_for_package(app, run_id)
    assert not app.exception
    reference = app.session_state[f"verified-package:{run_id}"]
    assert isinstance(reference["bytes"], int)
    assert all(not isinstance(value, bytes) for value in reference.values())
    with zipfile.ZipFile(reference["path"]) as archive:
        assert {"cpt.jsonl", "quality.json", "manifest.json"} <= set(archive.namelist())
    assert any("已完成 · 产物校验通过" in str(item.value) for item in app.get("html"))
    assert any('data-ready="true"' in str(item.value) for item in app.get("html"))
    rebuild = app.button(key=f"prepare-package:{run_id}")
    assert rebuild.label == "重新生成并校验 ZIP" and rebuild.proto.type == "secondary"
    download = next(item for item in app.get("download_button") if item.proto.label == "下载完整训练数据 ZIP")
    assert download.proto.type == "primary"
    english = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    english.session_state["ws"] = name
    english.session_state["nav"] = "输出打包"
    english.session_state["ui_language"] = "en"
    english.run()
    assert not english.exception
    markup = "".join(str(item.value) for item in english.get("html"))
    visible = re.sub(r"<style\b[^>]*>.*?</style>", "", markup, flags=re.S)
    visible = re.sub(r"<[^>]*>", "", visible)
    # Names and training content are user data and retain their original language.
    assert "设备检查前应先断电。" in visible
    visible = visible.replace("设备检查前应先断电。", "").replace("CPT 输出验收", "")
    assert not re.search(r"[\u4e00-\u9fff]", visible), visible
    assert any(button.label == "Review this task" for button in english.button)
    assert english.session_state[f"verified-package:{run_id}"] == reference
    next(button for button in app.button if button.label == "进入当前任务的人工审核").click().run()
    assert not app.exception
    assert app.session_state["nav"] == "人工审核"
    assert app.session_state[f"review-mode:{name}"] == "CPT 语料审核"
    assert app.session_state["corpus-review-run"] == run_id

    state_path = run / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["status"] = "needs_attention"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    app.session_state["nav"] = "输出打包"
    app.run()
    assert not app.exception
    assert any('data-attention="true"' in str(item.value) for item in app.get("html"))
    assert any("文件完整，质量需检查" in str(item.value) for item in app.get("html"))
    app.session_state[f"task-return:{name}:package:{run_id}"] = {
        "run_id": run_id, "view": "样本报告", "target": "cpt"}
    app.button(key="package-back").click().run()
    assert not app.exception
    assert app.session_state["nav"] == "任务管理"
    assert app.session_state[f"task-center-run:{name}"] == run_id
    assert app.session_state[f"workflow-result-view:{run_id}"] == "样本报告"


def test_orpo_package_opens_its_own_human_review_queue(tmp_path, monkeypatch):
    from lib import workspace as ws

    monkeypatch.setattr(ws, "ROOT", tmp_path)
    monkeypatch.setattr(ws, "SEEDS_DIR", tmp_path / "data/seeds")
    monkeypatch.setattr(ws, "REGISTRY_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(ws, "WORKSPACES_DIR", tmp_path / "legacy")
    monkeypatch.setattr(ws, "CURRENT_PATH", tmp_path / "current.json")
    source = tmp_path / "data/seeds"
    source.mkdir(parents=True)
    name = ws.DEFAULT
    run_id = "e" * 32
    run = ws.out(name) / "workflows" / run_id
    artifacts = run / "artifacts"
    artifacts.mkdir(parents=True)
    pair = {
        "prompt": [{"role": "user", "content": "怎样安全检查设备？"}],
        "chosen": [{"role": "assistant", "content": "先断电并确认隔离。"}],
        "rejected": [{"role": "assistant", "content": "直接拆开检查。"}],
        "tools": [],
    }
    native = artifacts / "orpo.jsonl"
    quality = artifacts / "quality.json"
    native.write_text(json.dumps(pair, ensure_ascii=False) + "\n", encoding="utf-8")
    quality.write_text(json.dumps({"targets": {"orpo": {"eligible": 1, "total": 1}}}), encoding="utf-8")
    (run / "state.json").write_text(json.dumps({
        "id": run_id, "name": "ORPO 输出验收", "status": "completed", "targets": ["orpo"],
        "created_at": "2026-09-23T00:00:00+00:00", "updated_at": "2026-09-23T00:00:00+00:00",
    }), encoding="utf-8")
    (artifacts / "manifest.json").write_text(json.dumps({
        "status": "complete", "run_id": run_id, "counts": {"orpo": 1},
        "sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in (native, quality)},
    }), encoding="utf-8")

    app = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    app.session_state["ws"] = name
    app.session_state["nav"] = "输出打包"
    app.run()
    assert not app.exception
    assert any("ORPO 偏好优化" in str(item.value) for item in app.get("html"))
    next(button for button in app.button if button.label == "进入当前任务的人工审核").click().run()
    assert not app.exception
    assert app.session_state["nav"] == "人工审核"
    assert app.session_state[f"review-mode:{name}"] == "ORPO 偏好优化"
    assert app.session_state["preference-review-run:orpo"] == run_id
    assert any("偏好对比" in str(item.value) for item in app.get("html"))


def test_trl_sidecar_and_cached_zip_follow_verified_manifest(tmp_path, monkeypatch):
    from lib import workspace as ws
    from lib.infrastructure.workflow_archive import artifact_bytes

    monkeypatch.setattr(ws, "ROOT", tmp_path)
    monkeypatch.setattr(ws, "SEEDS_DIR", tmp_path / "data/seeds")
    monkeypatch.setattr(ws, "REGISTRY_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(ws, "WORKSPACES_DIR", tmp_path / "legacy")
    monkeypatch.setattr(ws, "CURRENT_PATH", tmp_path / "current.json")
    source = tmp_path / "data/seeds"
    source.mkdir(parents=True)
    name = ws.DEFAULT
    run_id = "d" * 32
    run = ws.out(name) / "workflows" / run_id
    artifacts = run / "artifacts"
    artifacts.mkdir(parents=True)
    native = artifacts / "sft.jsonl"
    trainer = artifacts / "trl_sft.jsonl"
    quality = artifacts / "quality.json"
    sample = {"messages": [{"role": "user", "content": "请解释<unsafe>设备步骤"},
                           {"role": "assistant", "content": "先断电。"}]}
    native.write_text(json.dumps(sample, ensure_ascii=False) + "\n", encoding="utf-8")
    trainer.write_text(json.dumps(sample, ensure_ascii=False) + "\n", encoding="utf-8")
    report = {"targets": {"sft": {"eligible": 1, "total": 1, "reasons": {}}},
              "trainer_exports": {"sft": {"status": "ready", "file": "trl_sft.jsonl",
                                          "summary": {"compatible": 1, "total": 1, "reasons": {}}}}}
    quality.write_text(json.dumps(report), encoding="utf-8")
    (run / "state.json").write_text(json.dumps({
        "id": run_id, "name": "SFT 输出验收", "status": "completed", "targets": ["sft"],
        "created_at": "2026-09-23T00:00:00+00:00", "updated_at": "2026-09-23T00:00:00+00:00",
        "quality": report,
    }), encoding="utf-8")
    manifest_file = artifacts / "manifest.json"

    def write_manifest(created_at: str):
        manifest = {"status": "complete", "run_id": run_id,
                    "created_at": created_at, "release_kind": "automatically_checked_candidate",
                    "sources": [], "counts": {"sft": 1}, "trainer_counts": {"sft": 1},
                    "sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (native, trainer, quality)}}
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        return manifest

    manifest = write_manifest("2026-09-23T00:00:00+00:00")
    app = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    app.session_state["ws"] = name
    app.session_state["nav"] = "输出打包"
    app.run()
    assert not app.exception
    assert any("TRL 训练器兼容性" in str(item.value) for item in app.get("html"))
    assert any("&lt;unsafe&gt;" in str(item.value) for item in app.get("html"))
    assert any("先断电" in str(item.value) for item in app.get("html"))

    next(button for button in app.button if button.label == "生成并校验完整 ZIP").click().run()
    wait_for_package(app, run_id)
    assert not app.exception
    key = f"verified-package:{run_id}"
    package = app.session_state[key]
    assert isinstance(package["bytes"], int)
    assert artifact_bytes(run, "trl_sft.jsonl", 1024 * 1024) == trainer.read_bytes()

    fresh = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=15)
    fresh.session_state["ws"] = name
    fresh.session_state["nav"] = "输出打包"
    fresh.session_state["ui_language"] = "en"
    fresh.run()
    assert not fresh.exception
    assert fresh.session_state[key] == package
    markup = [str(item.value) for item in fresh.get("html")]
    trainer_markup = next(value for value in markup if 'class="df-pack-trainer"' in value)
    assert "Compatible" in trainer_markup and "1 / 1 records" in trainer_markup
    assert not re.search(r"[\u4e00-\u9fff]", trainer_markup)
    assert any("TRL-compatible training file" in value for value in markup)

    # A new valid manifest invalidates previously prepared bytes.
    native.write_text(json.dumps(sample, ensure_ascii=False) + "\n\n", encoding="utf-8")
    write_manifest("2026-09-23T00:01:00+00:00")
    app.run()
    assert not app.exception
    assert key not in app.session_state

    # A tampered file without a corresponding manifest update blocks the page and download.
    next(button for button in app.button if button.label == "生成并校验完整 ZIP").click().run()
    wait_for_package(app, run_id)
    assert key in app.session_state
    native.write_text("tampered\n", encoding="utf-8")
    app.run()
    assert key not in app.session_state
    assert any("无法读取或校验任务产物" in str(error.value) for error in app.error)
