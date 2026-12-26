"""Original pixels cross the real director/author/reviewer request boundary."""
import base64
import hashlib
import json

import pytest

from lib.contexts.workflows.domain.training_identity import actual_qa_input_identity
from lib.contexts.workflows.infrastructure.visual_requests import visual_messages, visual_scope
from lib.infrastructure import training_workflow as engine
from tests.test_document_vision import config, image, parser
from tests.test_workflow_qa_director_engine import SOURCE, Reviewer, Writer, config as director


class ModelWithVision:
    def __init__(self, model):
        self.delegate = model
        self.model = "writer"
        self.usage = model.usage
        self.seen = []

    def chat(self, messages, **options):
        text_messages, media = [], []
        for message in messages:
            content = message["content"]
            if isinstance(content, list):
                assert message["role"] == "user"
                media.extend(base64.b64decode(block["image_url"]["url"].split(",")[1])
                             for block in content if block["type"] == "image_url")
                if content[-1]["type"] == "image_url":
                    return json.dumps({"text": SOURCE, "uncertain": False})
                message = {**message, "content": content[-1]["text"]}
            text_messages.append(message)
        self.seen.append(media)
        return self.delegate.chat(text_messages, **options)


def test_end_to_end_image_is_the_task_and_is_not_model_output(tmp_path):
    config(tmp_path)
    original = image(tmp_path, "task.png")
    output = tmp_path / "out"
    run = engine.create_run(output, sources=[original], targets=["sft"], settings_root=tmp_path,
        backend="vision", model="writer", jev_backend="vision", jev_model="writer",
        document_parser=parser(), qa_director=director("grounded"))
    writer, reviewer = ModelWithVision(Writer()), ModelWithVision(Reviewer())
    worker = engine.Workflow(output, run, tmp_path, generator=writer, jev=reviewer)
    state = worker.execute()
    assert state["status"] == "completed", state.get("error")
    assert len(writer.seen) >= 2 and reviewer.seen
    assert all(media == [original.read_bytes()] for media in writer.seen + reviewer.seen)
    row, = engine.read_json(worker.path / "artifacts/sft.records.json")
    ref = "images/" + hashlib.sha256(original.read_bytes()).hexdigest() + ".png"
    assert row["images"] == row["qa_contract"]["visual_images"] == [ref]
    assert row["messages"][0]["content"] == "<image>\n" + row["qa_contract"]["question"]
    assert (worker.path / "artifacts" / ref).read_bytes() == original.read_bytes()
    assert actual_qa_input_identity(row) != actual_qa_input_identity({**row, "images": ["different"]})
    assert all(b"data:image/" not in p.read_bytes() for p in (worker.path / "artifacts").glob("*.json*"))


def test_image_stays_on_opening_and_does_not_leak_across_workers(tmp_path):
    from tests.test_visual_sources import prepare, workflow
    worker = workflow(tmp_path, [image(tmp_path, "task.png")], backend="vision", model="writer")
    unit, = prepare(worker)
    chat = [{"role": "user", "content": "example"}, {"role": "assistant", "content": "example"},
            {"role": "user", "content": "<image>\nWhich region?"}, {"role": "assistant", "content": "D"},
            {"role": "user", "content": "Why?"}]
    with visual_scope(worker, unit["images"]):
        sent = visual_messages(worker, chat, "generation", "multiturn")
        assert sent[2]["content"][0]["type"] == "image_url"
        assert sent[2]["content"][1]["text"] == "Which region?"
        assert sent[:2] == chat[:2] and sent[3:] == chat[3:]
        assert chat[2]["content"].startswith("<image>")
        from lib.contexts.workflows.domain.reading_session import participant_history
        actor = participant_history([chat[2], {**chat[3], "reasoning_content": "private"}], shared_images=1)
        wire = visual_messages(worker, actor, "generation", "multiturn")
        assert wire[0]["content"][0]["type"] == "image_url"
        assert wire[1:] == [{"role": "assistant", "content": "Which region?"}, {"role": "user", "content": "D"}]
        assert chat[2]["content"].startswith("<image>")
        worker.recipe["node_models"]["review"] = {"judge": {"backend": "vision", "model": "text-only"}}
        with pytest.raises(ValueError, match="visual_sft_vision_required"):
            visual_messages(worker, chat, "judge", "review")
    assert visual_messages(worker, chat, "generation", "sft") == chat
