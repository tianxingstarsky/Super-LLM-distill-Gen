"""An additional recall is tied to a delivered selection, never to file or question counts."""
import json
from types import SimpleNamespace

from lib.contexts.workflows.infrastructure import recitation
from lib.infrastructure.qa_history import QAHistory
from lib.infrastructure.workflow_qa_director import WorkflowQADirector


def test_many_questions_one_recall_only_after_delivery_and_preserve_original(tmp_path, monkeypatch):
    path = tmp_path / "workflows" / "run"
    path.mkdir(parents=True)
    text = "乾，元亨利貞。\r\n初九、潛龍勿用。\r\n九二、見龍在田。"
    (path / "input_records.json").write_text(json.dumps(
        [dict(kind="document", id="unit", source_id="book", text=text)]), encoding="utf8")
    runtime = WorkflowQADirector()
    runtime.path, runtime.state = path, {"id": "run"}
    runtime.recipe = {"qa_director": {"enabled": True, "recitation": True}, "targets": ["sft"]}
    runtime.check_cancel = lambda: None
    calls = []

    def ask(runtime, *, key, messages):
        calls.append(messages)
        return "《乾卦》的卦辞和初九原文怎么背？"

    monkeypatch.setattr(recitation, "ask_recitation_question", ask)
    focus = dict(material_id="unit", start_line=1, end_line=2, text=text[:text.index("九二")])
    rows = [{"status": "eligible", "id": str(i), "qa_contract": {
        "question": q, "source_line_focus": [focus]}} for i, q in enumerate(("乾是什么意思？", "怎么理解潜龙？"))]
    rows.append({"status": "eligible", "id": "bad", "qa_contract": {
        "question": "错字", "source_line_focus": [{**focus, "text": "非原文"}]}})
    records, training = [], []
    with recitation.prepare_recitations(runtime, {"sft": rows}) as batch, QAHistory(tmp_path / "qa-history.sqlite3") as history:
        assert len(calls) == 1 and all(r["qa_contract"]["question"] not in calls[0][1]["content"] for r in rows)
        assert focus["text"].strip() in calls[0][1]["content"] and "九二" not in calls[0][1]["content"]
        assert batch.stats["unresolved"] == 1
        batch.write(history, records, training, 1)
        assert not records
        for pos, row in enumerate(rows):
            batch.admitted("sft", pos, row)
            batch.write(history, records, training, pos)
        assert batch.stats["admitted"] == len(training) == len(records) == 1
        message = training[0]["messages"][1]
        assert message == {"role": "assistant", "content": "乾，元亨利貞。\r\n初九、潛龍勿用。"}
        receipt = records[0]["recitation"]
        assert text[receipt["start_char"]:receipt["end_char"]] == message["content"]
        assert history.add(runtime.qa_history_row(records[0], "sft"), namespace="sft")
    runtime.state["id"] = "later"
    with recitation.prepare_recitations(runtime, {"sft": rows}) as later:
        assert later.stats["already_published"] == 1 and len(calls) == 1


def test_native_follow_up_retrieves_for_the_last_user_and_keeps_excerpt_isolated():
    from lib.contexts.workflows.application.generate_native_cot import GenerateNativeCot

    lookups = []
    def lookup(unit, query):
        lookups.append(query)
        return [{"text": "后文给出的例外。"}]
    application = GenerateNativeCot(SimpleNamespace(answer_evidence=lookup), {
        "answer_retrieval_version": 1, "qa_director": {"learning_goal": "knowledge_application"}}, stage="multiturn")
    sample = {"kind": "document", "qa_contract": {"source_line_ranges": [{"material_id": "a"}]}}
    task = {"source": {"text": "前文。"}, "prompt": [{"role": "user", "content": "怎么理解？"},
            {"role": "assistant", "content": "没有例外。"}, {"role": "user", "content": "有什么例外？"}]}
    expanded, hits = application._answer_context(sample, task, {"source_scope": "available_context"})
    assert hits and expanded["source"]["text"] == "前文。\n\n后文给出的例外。"
    assert task["source"]["text"] == "前文。" and expanded["prompt"] == task["prompt"]
    assert application._answer_context(sample, task, {"source_scope": "learner_excerpt_only"}) == (task, [])
    assert lookups == ["有什么例外？"]
