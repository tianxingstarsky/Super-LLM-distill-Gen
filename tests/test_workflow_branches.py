"""Exercise the same registry and publication path as the workbench."""
import json

import pytest

from lib.bootstrap import workflow_branches as jobs
from lib.contexts.workflows.application.custom_branches import WorkflowBranch
from lib.contexts.workflows.infrastructure.branch_chat import LocalBranchChat


def test_installed_branch_resumes_with_its_response_and_publishes_once(tmp_path, monkeypatch):
    requests = []

    def stream(self, task, request, identity):
        requests.append(request)
        return "Q1：出自哪部书？\nA1：周易。\nQ2：引一句？\nA2：潛龍勿用。"

    attempts = []

    def generate(source, *, seed, options, chat):
        attempts.append((source, seed, options))
        messages = chat("passage", "出题", source, 2)
        if len(attempts) == 1:
            raise ValueError("interrupted_generation")
        yield dict(id="01", branch="example", messages=messages, metadata={})

    class Plugin:
        name = "example"

        def load(self):
            return WorkflowBranch("例子", "示例", generate, options={"limit": 2}, option_ranges={"limit": (1, 3)})

    monkeypatch.setattr(jobs, "entry_points", lambda *, group: [Plugin()] if group == "shujian.workflow_branches" else [])
    monkeypatch.setattr(LocalBranchChat, "_stream", stream)
    monkeypatch.setattr(jobs, "_start", lambda job: jobs._execute(job, jobs.Event()) or job.name)
    jobs._registry.cache_clear()
    try:
        args = dict(root=tmp_path, source="周易".encode(), branch="example", seed=19,
                    endpoint="http://127.0.0.1:8080/v1", model="local")
        with pytest.raises(ValueError, match="branch_invalid_options"):
            jobs.launch_branch(**args, options={"limit": 4})
        key = jobs.launch_branch(**args, options={"limit": 3})
        assert jobs.branch_details(tmp_path, key)["status"] == "failed"
        jobs.resume_branch(tmp_path, key)
        detail = jobs.branch_details(tmp_path, key)
        assert detail["status"] == "completed"
        assert detail["rows"] == 1 and detail["turns"] == 2
        assert attempts == [("周易", 19, {"limit": 3})] * 2 and len(requests) == 1
        assert json.loads(detail["files"]["bailian.jsonl"].read_text(encoding="utf8"))["messages"] == detail["latest"]
        assert jobs.list_branch_jobs(tmp_path)[0]["id"] == key
        with pytest.raises(ValueError, match="branch_not_resumable"):
            jobs.resume_branch(tmp_path, key)
    finally:
        jobs._registry.cache_clear()


def test_branch_questions_do_not_change_the_original_answer(tmp_path, monkeypatch):
    from lib.contexts.workflows.application.zhouyi_study import _recitation_prompts
    monkeypatch.setattr(LocalBranchChat, "_stream", lambda *args: "1|来一段\n2|把这篇全部背给我。")
    chat = LocalBranchChat(tmp_path, "http://127.0.0.1:8080/v1", "local")
    rows = [{"metadata": {"chapter_index": i}, "messages": [{"content": s} for s in ("哪篇？", "篇名", "原问", "原文\n")]}
            for i in (1, 2)]
    _recitation_prompts(rows, chat.text)
    assert rows[0]["messages"][-2]["content"] == "原问"
    assert rows[1]["messages"][-2]["content"] == "把这篇全部背给我。"
    assert rows[1]["messages"][-1]["content"] == "原文\n"
