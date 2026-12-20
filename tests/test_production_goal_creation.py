"""Exercise new goal recipes through the CLI and direct workflow entry point."""
from copy import deepcopy

import pytest

from lib.bootstrap import workflows
from lib.infrastructure import training_workflow as engine
from lib.infrastructure.workflow_store import digest, read_json, run_path
from lib.presentation.streamlit.workflow_reuse import recipe_to_draft


@pytest.mark.parametrize("target", [None, "sft", "multiturn", "sft,multiturn"])
def test_cli_goal_freezes_native_review_and_restores_command(tmp_path, monkeypatch, target):
    from lib import cli
    from lib.prompts.workflow_goal_review import GOAL_DELIVERY_V1, GOAL_SUBMIT_V1

    output = tmp_path / "output"
    application = workflows.workflow_application(cli.ROOT, output)
    created = []

    def inspect_run(run_id):
        created.append(run_path(output, run_id))
        return {"status": "completed"}

    monkeypatch.setattr(workflows, "workflow_application", lambda *_: application)
    monkeypatch.setattr(application, "execute", inspect_run)
    brief = "/goal 核对每次预约的计时规则"
    command = ["workflow", "--brief", brief]
    if target:
        source = tmp_path / "timing.txt"
        source.write_text("每次预约单独计时。", encoding="utf-8")
        command.extend(["--targets", target, "--input", str(source)])
    args = cli.build_parser().parse_args(command)
    assert args.func(args) == 0
    path, = created
    recipe = read_json(path / "recipe.json")
    assert read_json(path / "state.json")["recipe_hash"] == digest(recipe)
    assert recipe["brief"] == recipe["production_lead"]["goal"]["objective"] == brief.removeprefix("/goal ")
    assert recipe["production_lead"]["goal"]["delivery"] == GOAL_DELIVERY_V1
    assert recipe["production_lead"]["goal"]["submit"] == GOAL_SUBMIT_V1
    assert recipe["qa_director"]["enabled"]
    assert recipe["qa_director"]["learning_goal_mix"]["document_reading_probability"] == .2
    weights = recipe["qa_director"]["type_weights"]
    assert {kind for kind, weight in weights.items() if weight} == {"grounded", "closed_book"}
    for stage in set(recipe["targets"]) & {"sft", "multiturn"}:
        assert recipe["node_generation"][stage]["answer_mode"] == "native_joint"
    if "sft" in recipe["targets"]:
        assert recipe["native_sft_review_evolution_version"] == 1
    assert recipe["review_repair"]["goal_review"] == 1
    assert recipe["review_repair"]["paired_answers"] is True
    assert recipe["review_repair"]["admission_version"] == recipe["guided_review"]["admission"]["version"] == 1
    assert recipe["guided_review"]["version"] == 2
    values = recipe_to_draft(recipe, "copy", "w", [])["values"]
    assert values["workflow-source-brief:w:文档资料" if target else "workflow-open-brief:w"] == brief
    assert values["workflow-review-repair-guided:w"] is True
    assert read_json(path / "state.json")["recipe_hash"] == digest(recipe)


def test_document_goal_examples_do_not_assign_a_user_format_or_change_other_runs(tmp_path):
    source = tmp_path / "paper.txt"
    source.write_text("只对夜间开启的缓存做了观察。", encoding="utf-8")

    def examples(brief):
        rid = engine.create_run(tmp_path, sources=[source], targets=["sft"], brief=brief,
            native_answer_examples=True, node_generation={"sft": {"enabled": True, "answer_mode": "native_joint"}})
        return read_json(run_path(tmp_path, rid) / "recipe.json")["native_answer_examples"]

    ordinary = examples("用日常问题说明实验条件")
    scoped = examples("/goal 用日常问题说明实验条件")
    assert "格式" not in scoped["closing"]
    assert scoped["sft"]["knowledge_application"] != ordinary["sft"]["knowledge_application"]
    assert scoped["sft"]["document_reading"] == ordinary["sft"]["document_reading"]
    assert examples("另一批材料") == ordinary


def test_notebook_is_a_goal_option_not_part_of_the_task(tmp_path, monkeypatch):
    monkeypatch.delenv("DATAFORGE_GOAL_PYTHON", raising=False)
    brief = "/goal +python 核对每条论证"
    run_id = engine.create_run(tmp_path, targets=["sft"], brief=brief)
    recipe = read_json(run_path(tmp_path, run_id) / "recipe.json")
    goal = recipe["production_lead"]["goal"]
    assert goal["teacher_python"]["version"] == 2
    assert goal["objective"] == recipe["brief"] == "核对每条论证"
    assert recipe_to_draft(recipe, "copy", "w", [])["values"]["workflow-open-brief:w"] == brief


def test_goal_preserves_explicit_settings_and_only_fills_missing_nodes(tmp_path):
    options = dict(targets=["sft", "multiturn"], brief="goal/ 独立解答并处理追问",
                   qa_director={"enabled": True, "batch_size": 3, "question_separation": True,
                                "learning_goal": "knowledge_application", "answer_rules": "按用户需求解释。"},
                   node_generation={"sft": {"enabled": True, "answer_mode": "native_joint",
                                             "instruction": "还要核对边界。"}},
                   review_repair={"mode": "auto", "guided_rounds": 0, "score_threshold": .9})
    original = deepcopy(options)
    run_id = engine.create_run(tmp_path, **options)
    recipe = read_json(run_path(tmp_path, run_id) / "recipe.json")
    assert options == original
    for key in ("qa_director", "review_repair"):
        assert options[key].items() <= recipe[key].items()
    assert recipe["node_generation"]["sft"]["instruction"] == "还要核对边界。"
    assert recipe["node_generation"]["multiturn"]["answer_mode"] == "native_joint"


def test_goal_preserves_explicit_question_separation_without_director_file(tmp_path):
    run_id = engine.create_run(tmp_path, targets=["sft"], brief="/goal 独立出题",
                               open_dialogue_question_mode="separated")
    recipe = read_json(run_path(tmp_path, run_id) / "recipe.json")
    assert recipe["qa_director"]["question_separation"] is True
    assert recipe["native_sft_review_evolution_version"] == 1


@pytest.mark.parametrize("options", [
    {"qa_director": {"enabled": False}},
    {"node_generation": {"sft": {"enabled": False}}},
    {"review_repair": {"mode": "human"}},
    {"review_repair": {"mode": "auto", "max_rounds": 0}},
])
def test_incompatible_goal_does_not_override_user_choices_or_create_run(tmp_path, options):
    with pytest.raises(ValueError, match="production_goal_requires_native_guided_review"):
        workflows.workflow_application(tmp_path, tmp_path).create_run(
            brief="/goal 分析给定任务", targets=["sft"], **options)
    assert not list(tmp_path.rglob("recipe.json"))
