"""Exercise standard SFT launch and the separate historical branch controls."""

import json

import pytest
from streamlit.testing.v1 import AppTest

from lib.application.backend_service import BackendApplication
from lib.bootstrap import workflow_branches, workflows
from lib.console_jobs import Job
from lib.contexts.workflows.infrastructure.branch_chat import LocalBranchChat
from lib.workflow import read_json, run_path
from tests.test_zhouyi_source import _book
from ui_tests.test_workflow_ui import ROOT, canvas, component_key, setup_workspace


@pytest.mark.parametrize("edit", [True, False])
def test_consultations_launch_from_the_standard_workbench(tmp_path, monkeypatch, edit):
    workspace, name, source = setup_workspace(tmp_path, monkeypatch)
    source.write_bytes(_book().encode("utf-8"))
    commands = []
    monkeypatch.setattr(Job, "start", lambda job: commands.append(job.command))
    monkeypatch.setattr(workflow_branches, "document_embeddings_available", lambda: False)
    settings = tmp_path / "configs"
    settings.mkdir()
    (settings / "backends.yaml").write_text(
        "backends:\n  writer:\n    base_url: https://models.example.test/v1\n"
        "    api_format: chat\n    api_key_env: FIXTURE_ONLY_KEY\n    models: [write-v1]\n",
        encoding="utf-8",
    )
    (settings / "preferences.yaml").write_bytes((ROOT / "configs/preferences.yaml").read_bytes())
    real_application = workflows.workflow_application
    monkeypatch.setattr(
        workflows, "workflow_application", lambda root, output: real_application(tmp_path, output)
    )
    monkeypatch.setattr(
        BackendApplication,
        "list_backends",
        lambda self: {
            "default_backend": "writer",
            "default_model": "write-v1",
            "roles": {"generation": {"backend": "writer", "model": "write-v1"}},
            "backends": [{"name": "writer", "models": ["write-v1"]}],
        },
    )
    app = AppTest.from_file(str(ROOT / "lib/webapp.py"), default_timeout=20)
    app.session_state["ws"] = name
    app.session_state["nav"] = "自动工作流"
    app.session_state[f"workflow-form-draft:{name}"] = {
        f"workflow-generation-answer-mode:{name}:sft": "joint",
        f"workflow-review-repair-mode:{name}": "human",
        f"workflow-director-learning-goal:{name}": "document_reading",
        f"workflow-max-units:{name}": 1,
    }
    app.run()
    assert not app.exception
    app.segmented_control(key=f"workflow-source-mode:{name}").set_value("自定义分支").run()
    assert not app.exception
    selector = f"workflow-branch:{name}:branch"
    assert app.selectbox(key=selector).value == "document:zhouyi"
    assert any("本地向量模型" in item.value for item in app.warning)
    assert app.button(key=f"workflow-create:{name}").disabled
    assert not any(button.label == "运行分支" for button in app.button)
    app.selectbox(key=selector).set_value("zhouyi").run()
    assert not app.exception
    assert any(button.label == "运行分支" for button in app.button)
    assert not any(widget.label == "模拟占例数" for widget in app.number_input)
    monkeypatch.setattr(workflow_branches, "document_embeddings_available", lambda: True)
    app.selectbox(key=selector).set_value("document:zhouyi").run()
    assert not app.exception
    nodes = {node["id"] for node in canvas(app, f"setup-canvas:{name}")["nodes"]}
    assert {"ingest", "director", "sft", "review", "package"} <= nodes
    if not edit:
        app.session_state[component_key(app, f"setup-canvas:{name}")] = {"node": "director", "serial": "edit"}
        app.run()
        editor = app.toggle(key=f"workflow-knowledge-edit:{name}")
        assert editor.value
        editor.set_value(False).run()
    app.session_state[component_key(app, f"setup-canvas:{name}")] = {"node": "review", "serial": "tools"}
    app.run()
    tools = app.checkbox(key=f"workflow-review-repair-document-tools:{name}")
    assert not tools.value
    tools.check().run()
    app.multiselect(key=f"workflow-sources:{name}:自定义分支").set_value([str(source)])
    app.number_input(key=f"workflow-document-seed:{name}").set_value(19)
    app.number_input(key=f"workflow-count:{name}").set_value(500)
    app.number_input(key=f"workflow-turns:{name}:自定义分支").set_value(5).run()
    assert not app.exception
    assert not app.button(key=f"workflow-create:{name}").disabled
    app.button(key=f"workflow-create:{name}").click().run()
    assert not app.exception
    assert commands, [item.value for item in app.error]
    run_id = app.session_state[f"workflow-selected:{name}"]
    assert commands == [("workflow", "--action", "resume", "--run-id", run_id)]
    recipe = read_json(run_path(workspace.out(name), run_id) / "recipe.json")
    assert recipe["document_branch"] == {"id": "zhouyi", "seed": 19, "version": 1}
    # Adaptive SFT adds its continuation stage when the immutable recipe is built.
    assert set(recipe["targets"]) == {"sft", "multiturn"}
    assert recipe["adaptive_sft_version"] == 1 and recipe["conversation_turns"] == 5
    assert recipe["sample_count"] == 500 and recipe["max_units"] > 1
    assert recipe["qa_director"]["learning_goal"] == "knowledge_application"
    assert (recipe.get("knowledge_edit_version") == 1) is edit
    assert recipe["node_generation"]["sft"]["answer_mode"] == "native_joint"
    assert recipe["require_document_embeddings"] is True and recipe["review_repair"]["mode"] == "auto"
    assert recipe["review_repair"]["document_review"] == "single"
    assert recipe["review_repair"]["document_tools"] is True
    assert recipe["cpt_processing"]["mode"] == "native"
    assert recipe["node_models"]["sft"] == recipe["node_models"]["multiturn"]
    assert not workflow_branches.list_branch_jobs(workspace.out(name))


def test_old_consultations_can_resume_but_cannot_be_launched(tmp_path, monkeypatch):
    options = {"study": False, "model_questions": False, "cases": 1}
    inputs = dict(
        root=tmp_path,
        branch="zhouyi",
        seed=0,
        source=_book().encode("utf-8"),
        model="fixture",
        endpoint="http://127.0.0.1:8080/v1",
    )
    with pytest.raises(ValueError, match="branch_invalid_options"):
        workflow_branches.launch_branch(**inputs, options=options)
    assert not workflow_branches.list_branch_jobs(tmp_path)
    monkeypatch.setattr(workflow_branches, "_start", lambda job: job.name)
    key = workflow_branches.launch_branch(**inputs, options={})
    recipe_path = tmp_path / "branches" / key / "recipe.json"
    recipe = read_json(recipe_path)
    assert recipe["options"]["cases"] == 0
    # Recreate a queued version 1 recipe in this temporary workspace.
    recipe_path.write_text(json.dumps({**recipe, "options": options}), encoding="utf-8")
    monkeypatch.setattr(
        LocalBranchChat, "_stream", lambda *args: "q1：怎么做？\na1：先问问。\nq2：问谁？\na2：问老师。"
    )
    monkeypatch.setattr(
        workflow_branches,
        "_start",
        lambda job: workflow_branches._execute(job, workflow_branches.Event()) or job.name,
    )
    workflow_branches.resume_branch(tmp_path, key)
    job = workflow_branches.branch_details(tmp_path, key)
    assert job["status"] == "completed" and job["branches"] == {"consultation": 1}
