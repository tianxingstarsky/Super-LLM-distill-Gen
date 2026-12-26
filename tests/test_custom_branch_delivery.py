"""Exercise the real text projector and writer without starting an inference server."""
import json

import pytest

from lib.contexts.datasets.infrastructure.custom_branch_delivery import write_branch_dataset


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


def _row(key="a", branch="解读", last="上九。"):
    return {"id": key, "branch": branch, "metadata": {"source": "周易", "page": 7},
            "messages": [{"role": "user", "content": "乾卦第一爻？"},
                         {"role": "assistant", "content": "初九。", "reasoning_content": "第一爻为初爻。"},
                         {"role": "user", "content": "最后呢？"},
                         {"role": "assistant", "content": last}]}


def test_one_training_row_per_dialogue_and_corresponding_lossless_original(tmp_path):
    rows = [_row(), _row("b", "诵读", "上九，亢龙有悔。\n这是上爻。")]
    rows[1]["messages"].insert(0, {"role": "system", "content": "用中文回答。"})
    folder = tmp_path / "published"
    receipt = write_branch_dataset(folder, iter(rows))
    assert receipt["branches"] == {"解读": 1, "诵读": 1}
    assert receipt["turns"] == 4 and receipt["rows"] == 2
    for file in receipt["files"]:
        assert file["rows"] == 2 and file["bytes"] == (folder / file["name"]).stat().st_size
    assert list(map(json.loads, (folder / "records.jsonl").read_bytes().splitlines())) == rows
    before = (folder / "bailian.jsonl").read_bytes()
    assert list(map(json.loads, before.splitlines())) == [
        {"messages": [{"role": m["role"], "content": m["content"]} for m in row["messages"]]}
        for row in rows]
    with pytest.raises(FileExistsError):
        write_branch_dataset(folder, [_row(last="改写")])
    assert (folder / "bailian.jsonl").read_bytes() == before


@pytest.mark.parametrize("other,code", [
    (_row(last="不同"), "branch_duplicate_id"),
    (_row("b", "诵读", " 上九。 "), "branch_duplicate_dialogue"),
    ({**_row("b"), "messages": _row()["messages"][:2]}, "branch_multiturn_text_required"),
    ({**_row("b"), "messages": _row()["messages"][:-1]}, "portable_missing_final_answer"),
])
def test_bad_late_record_never_publishes_a_partial_delivery(tmp_path, other, code):
    with pytest.raises(ValueError, match=code):
        write_branch_dataset(tmp_path / "published", [_row(), other])
    assert list(tmp_path.iterdir()) == []
