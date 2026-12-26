"""Exercise workbench drafts without storage or paid model calls."""
import pytest
from streamlit.testing.v1 import AppTest


def test_next_upload_does_not_reselect_removed_material(monkeypatch):
    from types import SimpleNamespace
    from lib.presentation.streamlit import workflow_page as page

    key = "workflow-sources:fixture:文档资料"
    state = {key: ["library.pdf"]}
    monkeypatch.setattr(page.st, "session_state", state)
    cache = SimpleNamespace(store=lambda uploads: [{"path": name} for name, _ in uploads])
    for name in ("old.pdf", "new.pdf"):
        uploader = page._uploader_key("fixture", "文档资料")
        assert uploader not in state
        state[uploader] = [SimpleNamespace(name=name, getvalue=lambda: b"page")]
        page._cache_source_uploads(cache, "fixture", "文档资料")
        assert state[key] == ["library.pdf", name]
        if name == "old.pdf":
            page._select_batch_sources("fixture", key, ["library.pdf"])
    page._select_batch_sources("fixture", key, state["latest-upload:fixture:文档资料"])
    assert state["workflow-form-draft:fixture"][key] == ["new.pdf"]


SCRIPT = '''
import streamlit as st
from unittest.mock import patch
from lib.presentation.streamlit import workflow_page as page
from lib.application.workflow_node_models_service import WorkflowNodeModelsApplication
st.session_state.setdefault('ws','fixture')
# Preserve the saved conventional workflow fixture. A separate default test
# covers a genuinely empty draft with question/answer separation enabled.
st.session_state.setdefault('workflow-director-enabled:fixture', False)
class Sources:
    def default_sft_output_style(self): return 'separated'
    def source_files(self,*args,**kwargs):
        return [] if st.session_state.get('fixture-remove-source') else [{'path':'fixture.txt','label':'Fixture source'}]
    def task_runs(self): return []
    def agent_replay_capabilities(self): return {}
    def web_research_capabilities(self):
        import os
        return {'brave_configured': bool(os.environ.get('DATAFORGE_BRAVE_SEARCH_API_KEY'))}
class Inventory:
    def list_backends(self):
        return {'default_backend':'local','default_model':'writer','roles':{},
                'backends':[{'name':'local','models':['writer','judge']}]}
def select_node(key,node):
    st.session_state[key]=node
def canvas(spec,selection_key,**kwargs):
    for node in spec['nodes']:
        st.button(node['id'],key='fixture-node:'+node['id'],on_click=select_node,args=(selection_key,node['id']))
st.checkbox('Show workbench',value=True,key='fixture-show')
if st.session_state['fixture-show']:
    with patch.object(page,'render_canvas',canvas):
        page.render_workbench(Sources(),lambda args:None,WorkflowNodeModelsApplication(Inventory()))
'''

SCRIPT=SCRIPT.encode('ascii','backslashreplace').decode('ascii')

def test_large_run_inputs_survive_node_selection():
    ui=AppTest.from_string(SCRIPT).run()
    assert not ui.exception


def test_training_targets_are_visible_multi_select_choices():
    from lib.domain.workflow_targets import TARGETS
    from lib.presentation.streamlit.workflow_page import TARGET_LABELS
    from streamlit.proto.ButtonGroup_pb2 import ButtonGroup

    ui = AppTest.from_string(SCRIPT).run()
    assert not ui.exception
    picker = ui.pills(key='workflow-targets:fixture:自动推荐')
    # New work uses CoT inside the answering node; legacy CoT remains readable.
    assert picker.options == [TARGET_LABELS[target] for target in TARGETS if target not in {'cot', 'multiturn', 'agent'}]
    assert picker.proto.click_mode == ButtonGroup.MULTI_SELECT
    assert not any(widget.key.startswith('workflow-targets:') for widget in ui.multiselect)
    picker.set_value(['cpt', 'dpo', 'sft']).run()
    assert ui.pills(key='workflow-targets:fixture:自动推荐').value == ['cpt', 'dpo', 'sft']
    ui.pills(key='workflow-targets:fixture:自动推荐').unselect('dpo').run()
    assert ui.pills(key='workflow-targets:fixture:自动推荐').value == ['cpt', 'sft']
    assert ui.session_state['workflow-form-draft:fixture']['workflow-targets:fixture:自动推荐'] == ['cpt', 'sft']
    assert not ui.exception

    legacy = AppTest.from_string(SCRIPT)
    legacy.session_state['workflow-form-draft:fixture'] = {
        'workflow-targets:fixture:自动推荐': ['sft', 'cot'],
        'workflow-generation-answer-mode:fixture:sft': 'joint',
    }
    legacy.run()
    assert not legacy.exception
    assert TARGET_LABELS['cot'] in legacy.pills(key='workflow-targets:fixture:自动推荐').options
    assert legacy.pills(key='workflow-targets:fixture:自动推荐').value == ['sft', 'cot']
    assert any(button.key == 'fixture-node:cot' for button in legacy.button)


def test_each_direct_entry_selects_only_its_target_and_changes_source_only_when_needed():
    from lib.domain.workflow_targets import TARGETS

    ui = AppTest.from_string(SCRIPT).run()
    for target in TARGETS:
        ui.session_state['workflow-source-mode:fixture'] = '开放需求'
        ui.session_state['workflow-entry-target:fixture'] = target
        ui.run()
        assert not ui.exception
        assert ui.pills(key='workflow-targets:fixture:自选目标').value == ['sft' if target == 'multiturn' else target]
        expected_source = ('文档资料' if target == 'cpt' else
                           'Agent 上下文' if target == 'agent' else '开放需求')
        assert ui.segmented_control(key='workflow-source-mode:fixture').value == expected_source
        assert 'workflow-entry-target:fixture' not in ui.session_state


@pytest.mark.parametrize('old_targets', [[], ['sft']])
def test_home_cpt_entry_overrides_stale_target_choice_and_keeps_bulk_draft(old_targets):
    code = SCRIPT.replace(
        "st.checkbox('Show workbench',value=True,key='fixture-show')\n"
        "if st.session_state['fixture-show']:",
        """from lib.presentation.streamlit.home_page import render_overview
class Home:
    def task_runs(self): return []
    def list_releases(self): return []
def navigate(page): st.session_state['nav'] = page
if st.session_state.get('nav', 'home') == 'home':
    render_overview(Home(), 'fixture', [], 0, 0, 'input', 'output',
                    navigate=navigate, job_status=lambda: None)
else:""",
    )
    ui = AppTest.from_string(code)
    prior = {
        'workflow-name:fixture': 'Keep this unfinished task',
        'workflow-count:fixture': 50000,
        'workflow-batch-size:fixture': 250,
        'workflow-source-mode:fixture': 'Agent 上下文',
        'workflow-sources:fixture:文档资料': ['fixture.txt'],
        'workflow-targets:fixture:预训练语料': old_targets,
    }
    ui.session_state['workflow-form-draft:fixture'] = prior
    ui.run()
    ui.button(key='overview-target:cpt').click().run()
    assert not ui.exception
    assert ui.selectbox(key='workflow-preset:fixture').value == '自选目标'
    assert ui.pills(key='workflow-targets:fixture:自选目标').value == ['cpt']
    assert ui.segmented_control(key='workflow-source-mode:fixture').value == '文档资料'
    assert ui.text_input(key='workflow-name:fixture').value == prior['workflow-name:fixture']
    assert ui.session_state['workflow-form-draft:fixture']['workflow-count:fixture'] == 50000
    assert ui.number_input(key='workflow-batch-size:fixture').value == 250
    assert ui.multiselect(key='workflow-sources:fixture:文档资料').value == ['fixture.txt']
    assert 'workflow-entry-target:fixture' not in ui.session_state
    # A subsequent user edit remains authoritative; the shortcut is consumed once.
    ui.pills(key='workflow-targets:fixture:自选目标').set_value(['sft']).run()
    assert ui.pills(key='workflow-targets:fixture:自选目标').value == ['sft']
    assert not ui.exception


def test_sft_output_style_is_visible_across_nodes_and_kept_for_this_workspace():
    ui = AppTest.from_string(SCRIPT).run()
    key = 'workflow-sft-output-style:fixture'
    assert ui.selectbox(key=key).value == 'separated'
    ui.selectbox(key=key).set_value('drop').run()
    ui.button(key='fixture-node:ingest').click().run()
    assert ui.session_state['workflow-sft-output-style-draft:fixture'] == 'drop'
    assert ui.selectbox(key=key).value == 'drop'
    ui.button(key='fixture-node:sft').click().run()
    assert ui.selectbox(key=key).value == 'drop'
    assert any('只保留答案' in item.proto.body for item in ui.get('html'))
    ui.session_state['ws'] = 'other'
    ui.run()
    assert ui.selectbox(key='workflow-sft-output-style:other').value == 'separated'


def test_selected_goals_and_sources_survive_navigation_and_missing_file():
    ui = AppTest.from_string(SCRIPT).run()
    targets = 'workflow-targets:fixture:自动推荐'
    sources = 'workflow-sources:fixture:文档资料'
    ui.pills(key=targets).set_value(['orpo', 'rlaif']).run()
    ui.multiselect(key=sources).set_value(['fixture.txt']).run()
    ui.checkbox(key='fixture-show').uncheck().run()
    ui.checkbox(key='fixture-show').check().run()
    assert ui.pills(key=targets).value == ['orpo', 'rlaif']
    assert ui.multiselect(key=sources).value == ['fixture.txt']
    ui.selectbox(key='workflow-preset:fixture').set_value('常用组合').run()
    ui.selectbox(key='workflow-preset:fixture').set_value('自动推荐').run()
    assert ui.pills(key=targets).value == ['orpo', 'rlaif']
    ui.session_state['fixture-remove-source'] = True
    ui.run()
    assert not any(item.key == sources for item in ui.multiselect)
    assert ui.session_state['workflow-form-draft:fixture'][sources] == []
    assert not ui.exception
    ui.number_input(key='workflow-count:fixture').set_value(50000).run()
    ui.number_input(key='workflow-batch-size:fixture').set_value(250).run()
    ui.number_input(key='workflow-concurrency:fixture').set_value(8).run()
    ui.text_input(key='workflow-name:fixture').set_value('Bulk run').run()
    ui.button(key='fixture-node:preference').click().run()
    assert not ui.exception
    assert ui.number_input(key='workflow-count:fixture').value==50000
    assert ui.number_input(key='workflow-batch-size:fixture').value==250
    assert ui.number_input(key='workflow-concurrency:fixture').value==8
    assert ui.text_input(key='workflow-name:fixture').value=='Bulk run'
    assert ui.session_state['workflow-production-enabled:fixture'] is True
    assert not any(item.key == 'workflow-production-enabled:fixture' for item in ui.toggle)


def test_conditional_settings_survive_goal_and_source_changes():
    ui=AppTest.from_string(SCRIPT).run()
    turns = ui.number_input(key='workflow-turns:fixture')
    assert (turns.min, turns.max) == (1, 10)
    ui.number_input(key='workflow-turns:fixture').set_value(6).run()
    ui.number_input(key='workflow-chunk-chars:fixture').set_value(4800).run()
    ui.selectbox(key='workflow-preset:fixture').set_value('ORPO 数据生成').run()
    ui.segmented_control(key='workflow-source-mode:fixture').set_value('开放需求').run()
    ui.selectbox(key='workflow-preset:fixture').set_value('自动推荐').run()
    ui.segmented_control(key='workflow-source-mode:fixture').set_value('文档资料').run()
    assert not ui.exception
    assert ui.number_input(key='workflow-turns:fixture').value==6
    assert ui.number_input(key='workflow-chunk-chars:fixture').value==4800


def test_draft_survives_leaving_page_and_stays_workspace_scoped():
    ui=AppTest.from_string(SCRIPT).run()
    ui.number_input(key='workflow-count:fixture').set_value(50000).run()
    ui.text_input(key='workflow-name:fixture').set_value('Bulk run').run()
    ui.checkbox(key='fixture-show').uncheck().run()
    ui.checkbox(key='fixture-show').check().run()
    assert not ui.exception
    assert ui.number_input(key='workflow-count:fixture').value==50000
    assert ui.text_input(key='workflow-name:fixture').value=='Bulk run'
    ui.session_state['ws']='other'
    ui.run()
    assert ui.number_input(key='workflow-count:other').value==1000
    ui.session_state['ws']='fixture'
    ui.run()
    assert ui.number_input(key='workflow-count:fixture').value==50000
    assert ui.text_input(key='workflow-name:fixture').value=='Bulk run'


def test_clearing_numeric_input_restores_last_valid_value():
    ui=AppTest.from_string(SCRIPT).run()
    ui.number_input(key='workflow-count:fixture').set_value(50000).run()
    ui.number_input(key='workflow-count:fixture').set_value(None).run()
    assert not ui.exception
    assert ui.number_input(key='workflow-count:fixture').value==50000


def test_briefs_survive_source_changes_navigation_and_workspace_switch():
    ui = AppTest.from_string(SCRIPT).run()
    source = 'workflow-source-mode:fixture'
    ui.text_area(key='workflow-source-brief:fixture:文档资料').set_value('Document requirements').run()
    ui.segmented_control(key=source).set_value('开放需求').run()
    ui.text_area(key='workflow-open-brief:fixture').set_value('Generate 50K maintenance tasks').run()
    ui.segmented_control(key=source).set_value('Agent 上下文').run()
    ui.text_area(key='workflow-source-brief:fixture:Agent 上下文').set_value('Preserve tool evidence').run()
    ui.segmented_control(key=source).set_value('开放需求').run()
    assert ui.text_area(key='workflow-open-brief:fixture').value == 'Generate 50K maintenance tasks'
    ui.checkbox(key='fixture-show').uncheck().run()
    ui.checkbox(key='fixture-show').check().run()
    assert ui.text_area(key='workflow-open-brief:fixture').value == 'Generate 50K maintenance tasks'
    ui.session_state['ws'] = 'other'
    ui.run()
    assert ui.segmented_control(key='workflow-source-mode:other').value == '文档资料'
    ui.segmented_control(key='workflow-source-mode:other').set_value('开放需求').run()
    assert ui.text_area(key='workflow-open-brief:other').value == ''
    ui.session_state['ws'] = 'fixture'
    ui.run()
    ui.segmented_control(key=source).set_value('文档资料').run()
    assert ui.text_area(key='workflow-source-brief:fixture:文档资料').value == 'Document requirements'
    ui.segmented_control(key=source).set_value('Agent 上下文').run()
    assert ui.text_area(key='workflow-source-brief:fixture:Agent 上下文').value == 'Preserve tool evidence'
    ui.text_area(key='workflow-source-brief:fixture:Agent 上下文').set_value('').run()
    ui.segmented_control(key=source).set_value('文档资料').run()
    ui.segmented_control(key=source).set_value('Agent 上下文').run()
    assert ui.text_area(key='workflow-source-brief:fixture:Agent 上下文').value == ''
    assert not ui.exception


def test_quick_size_persists_and_open_brief_batch_count_respects_limit():
    ui = AppTest.from_string(SCRIPT).run()
    ui.button(key='workflow-count-preset:fixture:50000').click().run()
    assert ui.number_input(key='workflow-count:fixture').value == 50000
    ui.segmented_control(key='workflow-source-mode:fixture').set_value('开放需求').run()
    ui.number_input(key='workflow-max-units:fixture').set_value(1200).run()
    assert ui.number_input(key='workflow-max-units:fixture').value == 1200
    assert not any('处理上限低于候选规模' in item.value for item in ui.warning)
    ui.checkbox(key='fixture-show').uncheck().run()
    ui.checkbox(key='fixture-show').check().run()
    assert ui.number_input(key='workflow-count:fixture').value == 50000
    ui.button(key='workflow-count-preset:fixture:1000').click().run()
    assert ui.number_input(key='workflow-count:fixture').value == 1000
    assert not any('处理上限低于候选规模' in item.value for item in ui.warning)
    assert not ui.exception


def test_public_web_search_requires_explicit_query_and_configured_key(monkeypatch):
    monkeypatch.delenv('DATAFORGE_BRAVE_SEARCH_API_KEY', raising=False)
    ui = AppTest.from_string(SCRIPT).run()
    assert not any(widget.key == 'workflow-web-research-enabled:fixture' for widget in ui.checkbox)
    ui.segmented_control(key='workflow-source-mode:fixture').set_value('开放需求').run()
    enabled = 'workflow-web-research-enabled:fixture'
    ui.checkbox(key=enabled).check().run()
    assert ui.text_input(key='workflow-web-research-query:fixture').value == ''
    assert ui.button(key='workflow-create:fixture').disabled
    ui.text_input(key='workflow-web-research-query:fixture').set_value('设备维护安全规范').run()
    ui.number_input(key='workflow-web-research-count:fixture').set_value(5).run()
    assert any('保存 Brave Search 密钥' in warning.value for warning in ui.warning)
    monkeypatch.setenv('DATAFORGE_BRAVE_SEARCH_API_KEY', 'fixture-only')
    ui.run()
    assert not any('保存 Brave Search 密钥' in warning.value for warning in ui.warning)
    assert ui.checkbox(key=enabled).value is True
    assert ui.text_input(key='workflow-web-research-query:fixture').value == '设备维护安全规范'
    assert ui.number_input(key='workflow-web-research-count:fixture').value == 5
    assert not ui.exception


def test_public_search_topics_are_optional_but_bounded(monkeypatch):
    monkeypatch.setenv('DATAFORGE_BRAVE_SEARCH_API_KEY', 'fixture-only')
    ui = AppTest.from_string(SCRIPT).run()
    ui.segmented_control(key='workflow-source-mode:fixture').set_value('开放需求').run()
    ui.text_area(key='workflow-open-brief:fixture').set_value('Generate maintenance exercises').run()
    ui.checkbox(key='workflow-web-research-enabled:fixture').check().run()
    ui.text_input(key='workflow-web-research-query:fixture').set_value('设备维护安全规范').run()
    extra = 'workflow-web-research-more:fixture'
    ui.text_area(key=extra).set_value('设备检修风险\n维护记录质量规范').run()
    assert not any('补充公开主题最多' in warning.value for warning in ui.warning)
    assert ui.text_area(key=extra).value == '设备检修风险\n维护记录质量规范'
    ui.text_area(key=extra).set_value('主题一\n主题二\n主题三\n主题四\n主题五').run()
    assert any('补充公开主题最多' in warning.value for warning in ui.warning)
    assert ui.button(key='workflow-create:fixture').disabled
    assert not ui.exception


def test_web_search_explains_private_query_and_agent_only_goal(monkeypatch):
    monkeypatch.setenv('DATAFORGE_BRAVE_SEARCH_API_KEY', 'fixture-only')
    ui = AppTest.from_string(SCRIPT).run()
    ui.segmented_control(key='workflow-source-mode:fixture').set_value('开放需求').run()
    ui.text_area(key='workflow-open-brief:fixture').set_value('生成设备维护训练题').run()
    ui.checkbox(key='workflow-web-research-enabled:fixture').check().run()
    ui.text_input(key='workflow-web-research-query:fixture').set_value('person@example.org').run()
    assert any('检索词疑似包含私有信息' in warning.value for warning in ui.warning)
    assert ui.button(key='workflow-create:fixture').disabled
    ui.text_input(key='workflow-web-research-query:fixture').set_value('设备维护安全规范').run()
    # New open briefs cannot select Agent. Existing incompatible drafts must
    # keep their data and offer a repair instead of running a different job.
    assert "Agent 轨迹" not in ui.pills(key="workflow-targets:fixture:自动推荐").options
    draft = ui.session_state["workflow-form-draft:fixture"]
    ui = AppTest.from_string(SCRIPT)
    ui.session_state["workflow-form-draft:fixture"] = {**draft, "workflow-targets:fixture:自动推荐": ["agent"]}
    ui.run()
    # A reloaded draft requires fresh consent for web searches.
    ui.checkbox(key='workflow-web-research-enabled:fixture').check().run()
    assert any('联网检索只为开放任务规划提供线索' in warning.value for warning in ui.warning)
    assert ui.button(key="launch-compatible:fixture").label == "改用 SFT 指令对话"
    assert ui.button(key='workflow-create:fixture').disabled
    assert not ui.exception


def test_new_task_name_and_sources_survive_switch_to_existing_task():
    ui = AppTest.from_string(SCRIPT.replace("def task_runs(self): return []",
        "def task_runs(self): return [{'name': 'Daily'}, {'name': 'Daily '}, "
        "{'name':'Daily', 'is_review_recovery': True}]")).run()
    ui.text_input(key="workflow-name:fixture").set_value("New batch").run()
    sources = "workflow-sources:fixture:文档资料"
    ui.multiselect(key=sources).select("fixture.txt").run()
    selector = "launch-task:fixture"
    assert ui.selectbox(key=selector).options == ["新增任务", "Daily"]
    ui.selectbox(key=selector).set_value("Daily").run()
    assert ui.session_state["workflow-form-draft:fixture"]["workflow-name:fixture"] == "Daily"
    assert any("已有 2 个批次 · 1 次评审续跑" in caption.value for caption in ui.caption)
    ui.selectbox(key=selector).set_value("").run()
    assert ui.text_input(key="workflow-name:fixture").value == "New batch"
    assert ui.multiselect(key=sources).value == ["fixture.txt"]
    assert not ui.exception


def test_revision_workflow_repairs_conflicts_without_changing_other_draft_fields():
    ui = AppTest.from_string(SCRIPT)
    key = "workflow-targets:fixture:自动推荐"
    ui.session_state["workflow-form-draft:fixture"] = {
        "workflow-name:fixture": "Daily", "workflow-review-repair-guided:fixture": False,
        "workflow-trim-enabled:fixture": True, key: ["sft", "agent", "cpt"],
    }
    ui.run()
    assert ui.button(key="workflow-create:fixture").disabled
    ui.button(key="launch-reset:fixture").click().run()
    assert ui.pills(key=key).value == ["sft"]
    ui.selectbox(key="workflow-preset:fixture").set_value("问答与返修偏好").run()
    assert ui.button(key="workflow-create:fixture").disabled
    ui.button(key="launch-repair:fixture").click().run()
    assert not ui.exception
    draft = ui.session_state["workflow-form-draft:fixture"]
    assert draft["workflow-name:fixture"] == "Daily"
    assert draft["workflow-review-repair-guided:fixture"]
    # Verified-only is local to this workflow. Other presets retain their own negative design.
    assert not draft.get("workflow-preference-reviewed-only:fixture")
    ui.button(key="fixture-node:preference").click().run()
    assert any("此工作流只使用真实返修" in caption.value for caption in ui.caption)
    assert not ui.exception
    assert not draft["workflow-trim-enabled:fixture"]
    assert not any(button.key == "launch-repair:fixture" for button in ui.button)
    assert ui.pills(key="workflow-targets:fixture:问答与返修偏好").value == ["sft", "dpo"]
