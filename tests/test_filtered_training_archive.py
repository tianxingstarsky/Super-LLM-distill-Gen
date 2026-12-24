"""Excluding grade B affects only the derived training files."""
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from lib.bootstrap.datasets import dataset_application
from lib.contexts.datasets.contracts import admitted_questions, paired_training_records
from lib.contexts.datasets.domain.trainer_formats import to_trl_sft
from lib.infrastructure.export_credentials import ExportCredentialGuard
from lib.infrastructure.workflow_rows import write_json_array, write_jsonl
from lib.infrastructure.workflow_store import digest, file_hash, verify_artifacts
from lib.io_utils import atomic_json


def test_admission_preserves_quoted_labels_later_turns_and_frozen_inputs():
    passage = "Conversation:\n\nUser message:\nWhich option?"
    question = "What does the user mean?\n\nExplain the word “user”."
    wrapped = f"Source material:\n{passage}\n\nUser message:\n{question}"
    candidate = {"qa_contract": {"visible_context": passage, "question": question}}
    transcript = {"messages": [{"role": "system", "content": "Read the dialogue."},
                               {"role": "user", "content": wrapped},
                               {"role": "assistant", "content": "User message:", "reasoning_content": "用户消息："},
                               {"role": "user", "content": "用户说的第二个选项呢？"}]}
    recipe = {"training_question_version": 1}
    projected = admitted_questions("multiturn", candidate, transcript, recipe)
    assert projected["messages"][1] == {"role": "user", "content": f"Source material:\n{passage}\n\n{question}"}
    assert projected["messages"][2:] == transcript["messages"][2:]
    assert transcript["messages"][1]["content"] == wrapped
    assert admitted_questions("multiturn", candidate, transcript, {}) == transcript
    assert admitted_questions("sft", {}, transcript, recipe) == transcript


def _version(root, target, *, swapped=False):
    run = root / "workflows" / ("a" * 32)
    folder = run / "artifacts"
    folder.mkdir(parents=True)
    recipe = {"guided_review": {"version": 2}, "review_repair": {"paired_answers": True}}
    atomic_json(run / "recipe.json", recipe)
    atomic_json(run / "state.json", {"status": "completed"})
    atomic_json(folder / "quality.json", {"audit": "private evidence"})

    def dialogue(text):
        return {"messages": [{"role": "user", "content": "Question"},
                             {"role": "assistant", "content": text, "reasoning_content": "Work " + text}]}

    ungraded, second, third = map(dialogue, ("legacy", "remove", "keep"))
    graded = [{"status": "eligible", "review_repair": {"grade": grade}, "guided_review": {"version": 2}}
              for grade in ("B", "A")]
    write_json_array(folder / f"{target}.records.json", [
        {"status": "quarantined"}, {**ungraded, "status": "eligible"},
        {**second, **graded[0]}, {"status": "duplicate"}, {**third, **graded[1]}])
    write_jsonl(folder / f"{target}.jsonl", [ungraded, second, third])
    write_jsonl(folder / f"trl_{target}.jsonl", map(to_trl_sft, [ungraded, second, third]))
    for mode, rows in zip(("with-reasoning", "answer-only"),
                          zip(paired_training_records(second), paired_training_records(third))):
        write_jsonl(folder / f"{target}.{mode}.jsonl", rows[::-1] if swapped else rows)
    cot = {"question": "Q", "answer": "remove", "reasoning": ["R"]}
    write_json_array(folder / "cot.records.json", [{**cot, **graded[0]}])
    write_jsonl(folder / "cot.jsonl", [cot])
    atomic_json(folder / "manifest.json", {"run_id": run.name, "recipe_hash": digest(recipe),
        "status": "complete", "counts": {target: 3, "cot": 1},
        "sha256": {path.name: file_hash(path) for path in folder.iterdir()}})
    return run


@pytest.mark.parametrize("target", ["sft", "multiturn"])
def test_exclude_b_preserves_ungraded_and_aligns_the_paired_subset(tmp_path, target):
    run = _version(tmp_path, target)
    source = verify_artifacts(run)
    app = dataset_application(tmp_path, tmp_path)
    receipt = app.export_without_grade_b(run.name)
    payload = app.download_without_grade_b(run.name, receipt["sha256"])
    assert payload == Path(receipt["path"]).read_bytes()
    assert receipt["bytes"] == len(payload)
    assert receipt["counts"] == {target: 2, "cot": 0}
    assert receipt["excluded_counts"] == {target: 1, "cot": 1}
    with ZipFile(io.BytesIO(payload)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["counts"] == receipt["counts"]
        selected = {f"{target}.jsonl": (0, 2), f"trl_{target}.jsonl": (0, 2), "cot.jsonl": (),
                    f"{target}.with-reasoning.jsonl": (1,), f"{target}.answer-only.jsonl": (1,)}
        assert set(archive.namelist()) == {*selected, "manifest.json"}
        for name, positions in selected.items():
            lines = (run / "artifacts" / name).read_bytes().splitlines(keepends=True)
            content = archive.read(name)
            assert content == b"".join(lines[i] for i in positions)
            assert manifest["sha256"][name] == hashlib.sha256(content).hexdigest()
            assert manifest["file_counts"][name] == len(positions)
    assert verify_artifacts(run) == source
    (run / "artifacts" / "cot.records.json").write_bytes(b"[]")
    with pytest.raises(ValueError, match="artifact_integrity_error"):
        app.download_without_grade_b(run.name, receipt["sha256"])


def test_reordered_pair_cannot_exclude_the_wrong_row(tmp_path):
    run = _version(tmp_path, "sft", swapped=True)
    with pytest.raises(ValueError, match="training_view_mismatch"):
        dataset_application(tmp_path, tmp_path).export_without_grade_b(run.name)
    assert not list((run / "delivery").glob("*.zip"))


def test_default_credential_guard_also_checks_omitted_evidence(tmp_path, monkeypatch):
    run = _version(tmp_path, "sft")
    app = dataset_application(tmp_path, tmp_path)
    receipt = app.export_without_grade_b(run.name)
    monkeypatch.setattr(ExportCredentialGuard, "from_root", classmethod(
        lambda cls, root=None: cls(["private evidence"] if root is None else [])))
    with pytest.raises(ValueError, match="export_contains_configured_credential"):
        app.export_without_grade_b(run.name)
    with pytest.raises(ValueError, match="export_contains_configured_credential"):
        app.download_without_grade_b(run.name, receipt["sha256"])
