"""Row limits apply to projected records and preserve each file's dependencies."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
import pytest

from lib.contexts.datasets.domain.ark import project_ark
from lib.contexts.datasets.domain.bailian import project_bailian
from lib.contexts.datasets.domain.llamafactory import project_llamafactory
from lib.contexts.datasets.domain.ms_swift import project_ms_swift
from lib.contexts.datasets.domain.trl import project_trl
from lib.contexts.datasets.domain.vertex import project_vertex
from lib.contexts.datasets.infrastructure import bailian_files, platform_files


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


def _question(answer, image=None):
    prompt = "<image>问题" if image else "问题"
    return {"type": "sft", "messages": [{"role": "user", "content": prompt},
                                        {"role": "assistant", "content": answer}],
            "images": [image] if image else []}


@pytest.fixture
def picture():
    data = BytesIO()
    Image.new("RGB", (9, 7), "red").save(data, format="PNG")
    raw = data.getvalue()
    return f"images/{sha256(raw).hexdigest()}.png", raw


@pytest.mark.parametrize("target,project", [("bailian", project_bailian), ("ark", project_ark),
                                            ("vertex", project_vertex)])
def test_cloud_rotation_honors_both_limits_and_never_publishes_partial_rows(tmp_path, monkeypatch, target, project):
    items = [project(_question(answer))[0] for answer in ["长" * 200, "甲", "乙", "丙", "丁", "戊"]]
    limit = len(json.dumps(items[0]["record"], ensure_ascii=False, separators=(",", ":")).encode()) + 1
    if target == "bailian":
        monkeypatch.setitem(bailian_files._LIMITS, "text", limit)
    else:
        monkeypatch.setitem(platform_files._CLOUD_LIMIT, target, limit)
    with platform_files.platform_files(target, tmp_path, None, rows_per_file=2) as writer:
        writer.add(items[:2])
        with pytest.raises(ValueError, match="record_too_large"):
            writer.add(items[2:5] + project(_question("长" * 201)))
        writer.add(items[2:])
    assert [part["rows"] for part in writer.files] == [1, 2, 2, 1]
    records = []
    for part in writer.files:
        raw = (tmp_path / part["name"]).read_bytes()
        assert len(raw) <= limit
        records.extend(map(json.loads, raw.splitlines()))
    assert records == [item["record"] for item in items]


def test_bailian_row_limit_repeats_the_image_once_per_zip(tmp_path, picture):
    ref, raw = picture
    dialogue = _question("答一", ref)
    dialogue["messages"][-1]["reasoning_content"] = "推理一"
    dialogue["messages"].extend(_question("答二")["messages"])
    dialogue["messages"][-1]["reasoning_content"] = "推理二"
    dialogue["messages"].extend(_question("答三")["messages"])
    first = project_bailian(_question("答", ref))
    turns = project_bailian(dialogue)
    with platform_files.platform_files("bailian", tmp_path, {ref: raw}.__getitem__, rows_per_file=2) as writer:
        writer.add(first)
        writer.add(turns)
    assert [part["name"] for part in writer.files] == ["vision.zip", "vision-0002.zip"]
    records = []
    for part in writer.files:
        assert part["rows"] == 2 and part["images"] == 1
        with ZipFile(tmp_path / part["name"]) as archive:
            assert archive.read(Path(ref).name) == raw
            records.extend(map(json.loads, archive.read("data.jsonl").splitlines()))
    assert records == [item["record"] for item in first + turns]


@pytest.mark.parametrize("target,project", [("llamafactory", project_llamafactory),
                                            ("ms-swift", project_ms_swift), ("trl", project_trl)])
def test_trainer_zip_limit_counts_all_objectives_and_keeps_each_zip_independent(tmp_path, picture, target, project):
    ref, raw = picture
    vision = project(_question("答", ref))
    cpt = project({"type": "cpt", "text": "原文"})
    with platform_files.platform_files(target, tmp_path, {ref: raw}.__getitem__, rows_per_file=2) as writer:
        for items in (vision, vision, cpt, vision, cpt):
            writer.add(items)
    assert [entry["name"] for entry in writer.files] == [f"{target}.zip", f"{target}-0002.zip", f"{target}-0003.zip"]
    assert [entry["counts"] for entry in writer.files] == [{"vision": 2}, {"cpt": 1, "vision": 1}, {"cpt": 1}]
    for entry in writer.files:
        counts = entry["counts"]
        assert entry["rows"] == sum(counts.values())
        assert entry["images"] == int("vision" in counts)
        with ZipFile(tmp_path / entry["name"]) as archive:
            assert archive.testzip() is None
            assert archive.namelist().count(ref) == entry["images"]
            if "vision" in counts:
                assert archive.read(ref) == raw
            tables = {name for name in archive.namelist() if name.endswith(".jsonl")}
            assert tables == {f"{kind}.jsonl" for kind in counts}
            for kind, count in counts.items():
                expected = (vision if kind == "vision" else cpt)[0]["record"]
                assert list(map(json.loads, archive.read(f"{kind}.jsonl").splitlines())) == [expected] * count
            if target == "llamafactory":
                info = json.loads(archive.read("dataset_info.json"))
                assert {key: value["file_name"] for key, value in info.items()} == {
                    f"shujian_{kind}": f"{kind}.jsonl" for kind in counts}
