"""The ordinary document route pays for one decision and never grades an unseen revision."""
from copy import deepcopy
import json

import pytest

from lib.contexts.review.contracts import guided_publication_valid, guided_release_valid, guided_review_summary
from lib.contexts.workflows.contracts import training_record
from test_author_experience import QUESTIONS, Workshop, create, engine, task_payload
from test_guided_review import grade


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


@pytest.mark.parametrize("target", ["sft", "multiturn"])
def test_one_document_review_separates_revised_from_assessed(tmp_path, target):
    class Writer(Workshop):
        def chat(self, messages, **options):
            assert (task_payload(messages) or {}).get("assessment") != "document_basis"
            count = len(self.drafts)
            answer = super().chat(messages, **options)
            if len(self.drafts) > count and count == 0:
                return "先检查再断电。"
            return answer

        def tool_turn(self, messages, tools, **options):
            assert tools[0]["function"]["name"] == "submit_guided_review"
            result = super().tool_turn(messages, tools, **options)
            task = task_payload(messages)
            assert task["document_review"] == "single"
            if len(self.reviews) == 1:
                defect = task["candidate"]["turns"][0]["answer"]["A1.1"]
                result["tool_calls"][0]["function"]["arguments"] = json.dumps(
                    grade(False, anchor=QUESTIONS[0], defect=defect))
            return result

    multi = target == "multiturn"
    writer = Writer(dialogue=multi)
    run = create(tmp_path, guided=True, dialogue=multi, rounds=2)
    runtime = engine.Workflow(tmp_path / "out", run, tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    rows = engine.read_json(runtime.path / "artifacts" / f"{target}.records.json")
    corrected, accepted = rows
    assert len(writer.reviews) == 2
    config = runtime.recipe["review_repair"]
    corrected_body = training_record(target, corrected)
    assert corrected["semantic_status"] == "revised_unreviewed"
    assert "grade" not in corrected["review_repair"]
    assert guided_publication_valid(corrected, corrected_body, config)
    assert not guided_release_valid(corrected, corrected_body, config)
    assert guided_release_valid(accepted, training_record(target, accepted), config)
    assert guided_review_summary(rows)["revised_unreviewed"] == 1
    assert guided_review_summary(rows)["first_pass"] == 1
    altered = deepcopy(corrected)
    altered["messages"][-1]["content"] += "。"
    assert not guided_publication_valid(altered, training_record(target, altered), config)
    assert not guided_publication_valid(corrected, corrected_body, dict(config, document_review="independent"))
