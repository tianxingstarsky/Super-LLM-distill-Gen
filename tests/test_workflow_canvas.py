"""Exercise the real canvas script with browser-style selection events."""
from pathlib import Path
from itertools import combinations
import json
import os
import re
import shutil
import subprocess
import pytest


def test_same_question_reanswer_graph_shows_sft_without_replanning():
    from lib.domain.workflow_graph import execution_graph
    from lib.presentation.streamlit.workflow_canvas import canvas_spec
    from lib.presentation.streamlit.workflow_page import GRAPH_LABELS, STAGE_GLYPHS
    options = dict(recipe_version=42, repair_only=True,
                   review_repair={"mode": "auto", "max_rounds": 0}, sft_reanswer_version=1)
    nodes, edges = execution_graph(["sft"], **options)
    assert nodes == ("ingest", "sft", "review", "package")
    assert edges == (("ingest", "sft"), ("sft", "review"), ("review", "package"))
    view = canvas_spec(["sft"], {}, "sft", GRAPH_LABELS, STAGE_GLYPHS,
                       review_advisory_policy_version=1, **options)
    assert next(node for node in view["nodes"] if node["id"] == "ingest")["label"] == "复用原计划"
    assert len({node["x"] for node in view["nodes"]}) == 4
    assert "director" not in nodes
    legacy, _ = execution_graph(["sft"], recipe_version=42, repair_only=True)
    assert legacy == ("ingest", "review", "package")

ROOT = Path(__file__).resolve().parents[1]


def test_adaptive_sft_and_revision_pairing_match_the_chosen_review_mode():
    from lib.presentation.streamlit.workflow_canvas import canvas_spec
    options = dict(recipe_version=42, qa_director={"enabled": True, "learning_goal": "document_reading"},
                   review_advisory_policy_version=1, review_repair={"mode": "auto", "guided_rounds": 2},
                   preference_design={"reuse_reviewed_failures": True, "reviewed_only": True})
    view = canvas_spec(["sft", "dpo"], {}, "sft", {}, {}, adaptive_turns=4, **options)
    nodes = {node["id"]: node for node in view["nodes"]}
    assert nodes["sft"]["label"] == "SFT · 1～4 轮" and "multiturn" not in nodes
    assert ["sft", "review"] in view["bypass_edges"]
    assert ["sft", "preference"] not in view["bypass_edges"]
    assert "资料问答" in nodes["director"]["label"] and "qa_routes" not in view
    assert "仅真实返修" in nodes["preference"]["label"] and "原图" in nodes["preference"]["description"]
    assert "保留 SFT 原评级" in view["labels"]["lineage"]
    archived = canvas_spec(["dpo"], {"review": {"status": "skipped"}}, "review", {}, {},
                           live=True, language="en", revision_preference_version=0, **options)
    nodes = {node["id"]: node for node in archived["nodes"]}
    assert "Real edits" not in nodes["preference"]["label"]
    assert nodes["review"]["label"] == "Preference review"
    assert nodes["review"]["subtitle"].startswith("Skipped")
    assert "revisions" not in archived["labels"]["lineage"]


def test_new_advisory_canvas_has_one_review_and_no_repair_loop():
    from lib.presentation.streamlit.workflow_canvas import canvas_spec
    from lib.domain.workflow_graph import execution_graph
    config = {"mode": "auto", "max_rounds": 0, "score_threshold": .8}
    nodes, _ = execution_graph(["sft"], recipe_version=42, review_repair=config)
    labels = {key: key for key in nodes}
    spec = canvas_spec(["sft"], {}, "review", labels, labels, recipe_version=42,
        review_repair=config, review_advisory_policy_version=1)
    assert next(node for node in spec["nodes"] if node["id"] == "review")["label"] == "一次建议评审"
    assert not spec.get("control_edges")
    assert "不自动回流" in spec["labels"]["lineage"]

def _spec(targets, *, reasoning_trim=False, package_review=None):
    from lib.domain.workflow_graph import execution_graph
    from lib.presentation.streamlit.workflow_canvas import canvas_spec

    labels = {key: key for key in execution_graph(targets, reasoning_trim=reasoning_trim, package_review=package_review)[0]}
    return canvas_spec(targets, {}, "package", labels, labels, language="en",
                       reasoning_trim=reasoning_trim, package_review=package_review)


def test_all_target_combinations_fit_without_overlapping_nodes():
    from lib.domain.workflow_targets import TARGETS

    targets = tuple(TARGETS)
    for count in range(len(targets) + 1):
        for selected in combinations(targets, count):
            spec = _spec(selected)
            columns = {}
            for node in spec["nodes"]:
                assert 0 <= node["x"] <= spec["width"] - 218, selected
                assert 0 <= node["y"] <= spec["height"] - 78, selected
                columns.setdefault(node["x"], []).append(node["y"])
            for column in columns.values():
                positions = sorted(column)
                assert all(after - before >= 78 for before, after in zip(positions, positions[1:])), selected

    assert _spec(["cpt"])["height"] < 200
    assert _spec(["dpo", "cot"])["height"] > _spec(["dpo"])["height"]


def test_canvas_node_navigation_and_dependency_highlight():
    node = shutil.which('node')
    if not node or not (ROOT / 'node_modules/jsdom').is_dir():
        pytest.skip('Node and jsdom are required')
    from lib.domain.workflow_targets import TARGETS

    specs = [_spec(targets, reasoning_trim=trim) for trim in (False, True)
             for targets in ([], ["cpt"], ["sft"], ["dpo", "cot"],
                             ["sft", "dpo", "cot"], list(TARGETS))]
    specs.extend(_spec(targets, reasoning_trim=trim, package_review={"enabled": True, "node": "jev"})
                 for trim in (False, True) for targets in (["cpt"], ["sft", "cot"], list(TARGETS)))
    for language, probability, targets in (("zh", .2, ["sft"]), ("zh", .2, ["sft", "dpo"]),
                                           ("en", 0, ["sft", "multiturn"]),
                                           ("zh", 1, ["multiturn"])):
        from lib.presentation.streamlit.workflow_canvas import canvas_spec
        director = {"enabled": True, "learning_goal": "mixed", "learning_goal_mix": {
            "version": 1, "document_reading_probability": probability}}
        labels = {key: key for key in ("ingest", "cpt", "director", "sft", "multiturn", "review", "package")}
        specs.append(canvas_spec(targets, {}, "director", labels, labels, language=language,
            recipe_version=42, source_cleaning=True, qa_director=director,
            review_repair={"mode": "auto"}, review_advisory_policy_version=1))
    result = subprocess.run([node, str(ROOT / 'tests/workflow_canvas_harness.mjs'), '--check-specs'],
                            input=json.dumps(specs), cwd=ROOT, capture_output=True,
                            text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_mixed_qa_routes_share_real_generation_nodes_and_keep_legacy_graphs():
    from lib.domain.workflow_graph import execution_graph
    from lib.presentation.streamlit.workflow_canvas import canvas_spec

    labels = {key: key for key in ("ingest", "cpt", "director", "sft", "multiturn", "review", "package")}
    for probability, targets, advisory in ((.2, ["sft"], True), (0, ["sft", "multiturn"], False),
                                         (1, ["multiturn"], True)):
        director = {"enabled": True, "learning_goal": "mixed", "learning_goal_mix": {
            "version": 1, "document_reading_probability": probability}}
        options = dict(recipe_version=42, source_cleaning=True, qa_director=director,
                       review_repair={"mode": "auto"})
        actual_nodes, actual_edges = execution_graph(targets, **options)
        view = canvas_spec(targets, {}, "director", labels, labels,
            review_advisory_policy_version=1 if advisory else None, **options)
        assert [node["id"] for node in view["nodes"]] == list(actual_nodes)
        assert view["edges"] == actual_edges
        assert view["qa_routes"]["targets"] == [key for key in ("sft", "multiturn") if key in targets]
        routes = view["qa_routes"]["nodes"]
        assert [route["label"] for route in routes] == ["知识问答", "资料问答"]
        assert all(route["select_node"] == "director" and "models" not in route for route in routes)
        assert [route["enabled"] for route in routes] == [probability < 1, probability > 0]
        if probability == .2:
            assert routes[0]["subtitle"].startswith("约 80%")
            assert routes[1]["subtitle"].startswith("约 20%")
        for node in [*view["nodes"], *routes, *view.get("control_nodes", ())]:
            assert 0 <= node["x"] <= view["width"] - 218
            assert 0 <= node["y"] <= view["height"] - 78
        if not advisory:
            assert view["feedback_branch"]["group"]["x"] + 246 <= view["width"]
        for old_goal in ("knowledge_application", "document_reading"):
            legacy = canvas_spec(targets, {}, "director", labels, labels,
                **{**options, "qa_director": {"enabled": True, "learning_goal": old_goal}})
            assert "qa_routes" not in legacy and legacy["edges"] == actual_edges


def test_mixed_route_click_opens_director_settings_without_resetting_normal_node_tabs():
    from streamlit.testing.v1 import AppTest

    script = '''
import streamlit as st
from unittest.mock import patch
from lib.presentation.streamlit import workflow_canvas as canvas
st.session_state.setdefault('workflow-node-tabs:fixture:director', '提示词与风格')
st.session_state.setdefault('workflow-node-tabs:fixture:sft', '提示词与风格')
labels = {key:key for key in ('ingest','cpt','director','sft','package')}
director = {'enabled':True,'learning_goal':'mixed','learning_goal_mix':{'version':1,'document_reading_probability':.2}}
spec = canvas.canvas_spec(['sft'], {}, 'director', labels, labels, recipe_version=42, qa_director=director)
with patch.object(canvas, '_canvas', lambda **kw: st.session_state.get('event')):
    canvas.render_canvas(spec, 'workflow-setup-node:fixture', key='mixed-route-fixture', inspector_key='fixture-inspector')
'''
    ui = AppTest.from_string(script).run()
    assert not ui.exception
    ui.session_state['event'] = {'node': 'director', 'qa_route': 'qa_document', 'tab': 'settings', 'serial': 1}
    ui.run()
    assert not ui.exception
    assert ui.session_state['workflow-node-tabs:fixture:director'] == '节点设置'
    assert ui.session_state['workflow-node-tabs:fixture:sft'] == '提示词与风格'
    ui.session_state['workflow-node-tabs:fixture:director'] = '提示词与风格'
    ui.session_state['event'] = {'node': 'director', 'serial': 2}
    ui.run()
    assert ui.session_state['workflow-node-tabs:fixture:director'] == '提示词与风格'
    ui.session_state['event'] = {'node': 'director', 'qa_route': 'not-a-configured-route', 'tab': 'settings', 'serial': 3}
    ui.run()
    assert ui.session_state['workflow-node-tabs:fixture:director'] == '提示词与风格'


def test_v18_score_repair_branch_fits_every_target_combination():
    from lib.domain.workflow_graph import execution_graph
    from lib.domain.workflow_targets import TARGETS
    from lib.presentation.streamlit.workflow_canvas import canvas_spec, extend_feedback_branch
    for count in range(len(TARGETS) + 1):
        for selected in combinations(TARGETS, count):
            for trim in (False, True):
                keys, _ = execution_graph(selected, recipe_version=18, reasoning_trim=trim)
                labels = {key: key for key in keys}
                spec = canvas_spec(selected, {}, "review", labels, labels, recipe_version=18,
                                   review_repair={"mode": "auto"}, reasoning_trim=trim)
                review = next(node for node in spec["nodes"] if node["id"] == "review")
                group = spec["feedback_branch"]["group"]
                assert group["x"] <= review["x"] and group["y"] <= review["y"]
                assert group["x"] + group["width"] <= spec["width"]
                assert group["y"] + group["height"] <= spec["height"]
                assert all(0 <= node["x"] <= spec["width"] - 218 for node in spec["nodes"])
                assert not any(edge["to"] == "sft" for edge in spec["control_edges"])
                refreshed = extend_feedback_branch(spec, {"phase": "reviewing", "mode": "auto"})
                assert refreshed["height"] == spec["height"], "refresh must not grow the repair lane"
                assert [(node["x"], node["y"]) for node in refreshed["nodes"]] == [
                    (node["x"], node["y"]) for node in spec["nodes"]]


def test_clicking_a_live_node_opens_its_output_and_pauses_automatic_following():
    from streamlit.testing.v1 import AppTest

    script = '''
import streamlit as st
from unittest.mock import patch
from lib.presentation.streamlit import workflow_canvas as canvas
labels = {key:key for key in ('ingest','sft','package')}
spec = canvas.canvas_spec(['sft'], {}, 'ingest', labels, labels, live=True)
with patch.object(canvas, '_canvas', lambda **kw: st.session_state.get('event')):
    canvas.render_canvas(spec, 'workflow-stage:run', key='live-canvas:run', follow_key='workflow-follow:run')
'''
    ui = AppTest.from_string(script).run()
    assert not ui.exception and 'canvas-open:live-canvas:run' not in ui.session_state
    ui.session_state['event'] = {'node':'sft', 'serial':1}
    ui.run()
    assert not ui.exception
    assert ui.session_state['workflow-stage:run'] == 'sft'
    assert ui.session_state['canvas-open:live-canvas:run'] is True
    assert ui.session_state['canvas-pause:workflow-follow:run'] is True
    # Closing must stay closed on a later refresh of the same canvas event.
    ui.session_state['canvas-open:live-canvas:run'] = False
    ui.run()
    assert not ui.exception and ui.session_state['canvas-open:live-canvas:run'] is False
    ui.session_state['event'] = {'node':'sft', 'serial':2}
    ui.run()
    assert ui.session_state['canvas-open:live-canvas:run'] is True


def _inspector_app(*, live=False, expanded=False, reveal_target_key=None):
    from streamlit.testing.v1 import AppTest

    reveal_options = {'reveal_key': 'fixture-reveal'}
    if reveal_target_key is not None:
        reveal_options['reveal_target_key'] = reveal_target_key
    script = f'''
from copy import deepcopy
import streamlit as st
from unittest.mock import patch
from lib.presentation.streamlit import workflow_canvas as canvas
st.session_state.setdefault('selected-node', 'ingest')
st.session_state.setdefault('workflow-node-bindings:fixture', {{'sft': {{}}}})
st.session_state.setdefault('workflow-form-draft:fixture', {{'prompt': 'Keep my unsaved prompt'}})
labels = {{key:key for key in ('ingest','sft','package')}}
spec = canvas.canvas_spec(['sft'], {{'sft': {{'status': 'configuration_required'}}}},
                         st.session_state['selected-node'], labels, labels,
                         st.session_state['workflow-node-bindings:fixture'], live={live!r})
def component(**kwargs):
    st.session_state['captured-spec'] = deepcopy(kwargs['spec'])
    st.session_state['captured-component-key'] = kwargs['key']
    return st.session_state.get('event')
with patch.object(canvas, '_canvas', component):
    canvas.render_canvas(spec, 'selected-node', key='fixture-canvas',
                         follow_key={'workflow-follow:fixture' if live else None!r},
                         inspector_key='fixture-inspector', expanded={expanded!r},
                         **{reveal_options!r})
'''
    return AppTest.from_string(script).run()


def _assert_node_drafts_preserved(ui):
    assert ui.session_state['workflow-node-bindings:fixture'] == {'sft': {}}
    assert ui.session_state['workflow-form-draft:fixture'] == {'prompt': 'Keep my unsaved prompt'}


def test_canvas_asset_revision_caches_reads_but_uses_content_for_identity(tmp_path, monkeypatch):
    from lib.presentation.streamlit import workflow_canvas as canvas

    asset = tmp_path / 'index.html'
    asset.write_bytes(b'first frontend')
    monkeypatch.setattr(canvas, '_CANVAS_ASSET', asset)
    original_read = Path.read_bytes
    reads = []

    def read_bytes(path):
        if path == asset:
            reads.append(path)
        return original_read(path)

    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    first = canvas._canvas_asset_revision()
    assert canvas._canvas_asset_revision() == first
    assert len(reads) == 1, 'timed refreshes must not reread unchanged frontend assets'

    metadata = asset.stat()
    os.utime(asset, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1_000_000))
    assert canvas._canvas_asset_revision() == first, 'touching unchanged bytes must not remount the iframe'
    assert len(reads) == 2

    asset.write_bytes(b'other frontend')
    os.utime(asset, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 2_000_000))
    assert canvas._canvas_asset_revision() != first, 'same-sized frontend edits must invalidate the cached revision'
    assert len(reads) == 3


def test_canvas_asset_changes_remount_only_the_iframe_and_preserve_logical_state(tmp_path, monkeypatch):
    from lib.presentation.streamlit import workflow_canvas as canvas

    asset = tmp_path / 'index.html'
    asset.write_bytes(b'first frontend')
    monkeypatch.setattr(canvas, '_CANVAS_ASSET', asset)
    ui = _inspector_app(live=True)
    first = ui.session_state['captured-component-key']
    ui.run()
    assert not ui.exception
    assert ui.session_state['captured-component-key'] == first

    # A changed selection/panel spec is a normal update, not an asset reload.
    ui.session_state['selected-node'] = 'sft'
    ui.session_state['canvas-open:fixture-canvas'] = True
    ui.session_state['canvas-wide:fixture-canvas'] = True
    ui.session_state['workflow-follow:fixture'] = False
    ui.session_state['canvas-event:fixture-canvas'] = 'already-consumed'
    ui.session_state['fixture-reveal'] = {'node': 'sft', 'serial': 7}
    ui.run()
    assert not ui.exception
    assert ui.session_state['captured-component-key'] == first

    asset.write_bytes(b'updated frontend code')
    ui.run()
    assert not ui.exception
    updated = ui.session_state['captured-component-key']
    assert updated != first
    assert ui.session_state['selected-node'] == 'sft'
    assert ui.session_state['canvas-open:fixture-canvas'] is True
    assert ui.session_state['canvas-wide:fixture-canvas'] is True
    assert ui.session_state['workflow-follow:fixture'] is False
    assert ui.session_state['canvas-event:fixture-canvas'] == 'already-consumed'
    assert ui.session_state['fixture-reveal'] == {'node': 'sft', 'serial': 7}
    assert ui.session_state['captured-spec']['inspector'] == {
        'key': 'fixture-inspector', 'open': True, 'wide': True}
    _assert_node_drafts_preserved(ui)

    ui.run()
    assert not ui.exception and ui.session_state['captured-component-key'] == updated


@pytest.mark.parametrize('expanded', [False, True])
def test_setup_canvas_passes_inspector_state_and_opens_incomplete_node(expanded):
    ui = _inspector_app(expanded=expanded)
    assert not ui.exception
    assert ui.session_state['captured-spec']['inspector'] == {'key': 'fixture-inspector', 'open': False, 'wide': False}
    assert ui.session_state['captured-spec'].get('expanded', False) is expanded
    assert 'canvas-open:fixture-canvas' not in ui.session_state

    ui.session_state['event'] = {'node': 'sft', 'serial': 'click-1'}
    ui.run()
    assert not ui.exception
    assert ui.session_state['selected-node'] == 'sft'
    assert ui.session_state['canvas-open:fixture-canvas'] is True
    assert ui.session_state['captured-spec']['inspector'] == {'key': 'fixture-inspector', 'open': True, 'wide': False}
    assert 'canvas-pause:workflow-follow:fixture' not in ui.session_state
    _assert_node_drafts_preserved(ui)


@pytest.mark.parametrize('paused', [False, True])
def test_closing_inspector_preserves_selection_following_and_node_drafts(paused):
    ui = _inspector_app(live=True, expanded=True)
    ui.session_state['event'] = {'node': 'sft', 'serial': 1}
    ui.run()
    assert not ui.exception
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is True

    ui.session_state['canvas-pause:workflow-follow:fixture'] = paused
    ui.session_state['event'] = {'action': 'close', 'node': 'sft', 'serial': 2}
    ui.run()
    assert not ui.exception
    assert ui.session_state['canvas-open:fixture-canvas'] is False
    assert ui.session_state['selected-node'] == 'sft'
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is paused
    assert ui.session_state['captured-spec']['inspector']['open'] is False
    _assert_node_drafts_preserved(ui)

    # A refresh, including a replayed selection with the close event's serial,
    # must leave the inspector closed. Only a new click can reopen it.
    ui.run()
    ui.session_state['event'] = {'node': 'sft', 'serial': 2}
    ui.run()
    assert not ui.exception
    assert ui.session_state['canvas-open:fixture-canvas'] is False
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is paused
    ui.session_state['event'] = {'node': 'sft', 'serial': 3}
    ui.run()
    assert not ui.exception
    assert ui.session_state['canvas-open:fixture-canvas'] is True
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is True
    _assert_node_drafts_preserved(ui)


@pytest.mark.parametrize('event', [
    {'action': 'close', 'node': 'unknown', 'serial': 2},
    {'action': 'close', 'node': 'ingest', 'serial': 2},
    {'action': 'close', 'serial': 2},
    {'action': 'close', 'node': 'sft'},
    {'action': 'close', 'node': 'sft', 'serial': None},
    {'action': 'close', 'node': 'sft', 'serial': ''},
    {'action': 'close', 'node': 'sft', 'serial': []},
    {'action': 'close', 'node': 'sft', 'serial': {}},
])
def test_invalid_close_event_does_not_consume_or_change_node_state(event):
    ui = _inspector_app(live=True)
    ui.session_state['event'] = {'node': 'sft', 'serial': 1}
    ui.run()
    ui.session_state['canvas-pause:workflow-follow:fixture'] = False
    ui.session_state['event'] = event
    ui.run()
    assert not ui.exception
    assert ui.session_state['canvas-open:fixture-canvas'] is True
    assert ui.session_state['selected-node'] == 'sft'
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is False
    assert ui.session_state['canvas-event:fixture-canvas'] == 1
    _assert_node_drafts_preserved(ui)


def test_runtime_panel_selectors_are_safe_stable_and_distinct_for_arbitrary_run_ids():
    from lib.presentation.streamlit.workflow_page import _run_panel_keys

    run_ids = ('run:one', 'run/one', 'run-one', '运行 一', 'run.one', 'run_one', '', '☷/节点:1')
    seen = set()
    for run_id in run_ids:
        keys = _run_panel_keys(run_id)
        assert keys == _run_panel_keys(run_id), 'refreshes must target the same mounted native panels'
        assert set(keys) == {'canvas', 'node', 'header'}
        assert len(set(keys.values())) == 3
        assert all(re.fullmatch(r'[A-Za-z0-9_-]+', value) for value in keys.values())
        assert not seen.intersection(keys.values()), 'distinct run IDs must not alias after selector sanitization'
        seen.update(keys.values())


@pytest.mark.parametrize('target_key', [None, 'workflow-run-canvas-runtime-hash'])
def test_reveal_uses_the_default_or_custom_runtime_canvas_target_without_changing_the_node(target_key):
    ui = _inspector_app(live=True, expanded=True, reveal_target_key=target_key)
    ui.session_state['selected-node'] = 'sft'
    ui.session_state['canvas-open:fixture-canvas'] = True
    ui.session_state['canvas-wide:fixture-canvas'] = True
    ui.session_state['canvas-pause:workflow-follow:fixture'] = False
    ui.session_state['fixture-reveal'] = {'node': 'sft', 'serial': 1}
    ui.run()
    assert not ui.exception
    assert ui.session_state['captured-spec']['reveal'] == {
        'node': 'sft', 'serial': 1, 'key': target_key or 'workbench-canvas-panel'}
    assert ui.session_state['captured-spec']['inspector'] == {
        'key': 'fixture-inspector', 'open': True, 'wide': True}
    assert ui.session_state['captured-spec']['expanded'] is True
    ui.run()
    assert not ui.exception and ui.session_state['fixture-reveal'] == {'node': 'sft', 'serial': 1}
    assert ui.session_state['selected-node'] == 'sft'
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is False
    _assert_node_drafts_preserved(ui)


@pytest.mark.parametrize('outcome', ['completed', 'cancelled'])
@pytest.mark.parametrize('request_serial,receipt_serial,accepted', [
    (1, 1, True),
    (1, True, False),
    (1, 1.0, False),
    (1, '1', False),
    (1, 0, False),
    ('1', '1', True),
    ('1', 1, False),
])
def test_reveal_receipt_requires_the_exact_nonce_type_and_preserves_live_inspector_state(
        request_serial, receipt_serial, accepted, outcome):
    ui = _inspector_app(live=True, expanded=True,
                        reveal_target_key='workflow-run-canvas-runtime-hash')
    request = {'node': 'sft', 'serial': request_serial}
    ui.session_state['selected-node'] = 'sft'
    ui.session_state['canvas-open:fixture-canvas'] = True
    ui.session_state['canvas-wide:fixture-canvas'] = True
    ui.session_state['canvas-pause:workflow-follow:fixture'] = False
    ui.session_state['fixture-reveal'] = request
    ui.session_state['event'] = {'action': 'reveal', 'node': 'sft', 'request_serial': receipt_serial,
                                 'outcome': outcome, 'serial': 'bridge-ack'}
    ui.run()
    assert not ui.exception
    if accepted:
        assert 'fixture-reveal' not in ui.session_state
        ui.run()
        assert not ui.exception and 'reveal' not in ui.session_state['captured-spec']
    else:
        assert ui.session_state['fixture-reveal'] == request
        assert ui.session_state['captured-spec']['reveal'] == {
            **request, 'key': 'workflow-run-canvas-runtime-hash'}
    assert ui.session_state['selected-node'] == 'sft'
    assert ui.session_state['canvas-open:fixture-canvas'] is True
    assert ui.session_state['canvas-wide:fixture-canvas'] is True
    assert ui.session_state['canvas-pause:workflow-follow:fixture'] is False
    assert 'canvas-event:fixture-canvas' not in ui.session_state
    _assert_node_drafts_preserved(ui)
