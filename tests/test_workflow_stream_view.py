"""Node-open streaming, safe selections, and bounded incremental transport."""
import json
from copy import deepcopy

import pytest

from streamlit.testing.v1 import AppTest

from lib.presentation.streamlit.workflow_stream_view import accept_receipt, accept_selection, stream_spec


SCRIPT = '''
import streamlit as st
from lib.presentation.streamlit.workflow_stream_view import render_stream_output
from lib.presentation.streamlit.i18n import install_streamlit_localization
install_streamlit_localization()
st.session_state.setdefault('canvas-open:live-canvas:fixture', True)
class Application:
    def read_streams(self, run_id, *, stage=None):
        st.session_state['reads'] = st.session_state.get('reads', 0) + 1
        if st.session_state.get('read-failed'):
            raise ValueError('untrusted raw provider error')
        st.session_state['read-scope'] = (run_id, stage)
        return st.session_state.get('rows', [])
    def read_stream_delta(self, run_id, request_id, *, stage=None, offset=0):
        st.session_state['delta-reads'] = st.session_state.get('delta-reads', 0) + 1
        st.session_state['delta-scope'] = (run_id, request_id, stage, offset)
        if st.session_state.get('missing-request'):
            raise ValueError('model_stream_request_not_found')
        return {'id': request_id, 'stage': stage, 'status':'active', 'offset':offset,
                'next_offset':offset+10, 'events':[{'channel':'text','text':'<script>literal</script>'}],
                'done':False, 'truncated':False, 'legacy':False, 'text':'', 'reasoning':''}
from unittest.mock import patch
from lib.presentation.streamlit import workflow_stream_view
original_output = workflow_stream_view._output
def output(**kwargs):
    value = original_output(**kwargs)
    return st.session_state.get('component-event', value)
with patch.object(workflow_stream_view, '_output', side_effect=output):
    if st.session_state.get('monitor-request'):
        workflow_stream_view.render_monitor_request(Application(), 'fixture', 'sft', st.session_state['monitor-request'])
    else:
        render_stream_output(Application(), 'fixture', 'sft',
                             reader_height=st.session_state.get('reader-height'))
'''


def row(request_id, **values):
    return dict(id=request_id, stage='sft', unit='unit-1', role='generation', status='active',
                text='A stored preview tail', reasoning='', updated_at='2026-10-07T08:30:00+00:00',
                started_at='2026-10-07T08:29:00+00:00', **values)


def component_spec(ui):
    return json.loads(ui.get('component_instance')[0].proto.json_args)['spec']


def _pinned_stream_app():
    ui = AppTest.from_string(SCRIPT)
    ui.session_state['workflow-stage:fixture'] = 'sft'
    ui.session_state['rows'] = [row('active-1'), dict(row('manual-1'), status='completed')]
    ui.session_state['workflow-token-view:fixture:sft'] = {
        'follow': False, 'id': 'manual-1', 'serial': 'manual-selection'}
    ui.session_state['workflow-token-cursor:fixture:sft'] = {'id': 'manual-1', 'offset': 20}
    ui.session_state['workflow-token-offer:fixture:sft'] = {
        'id': 'manual-1', 'stage': 'sft', 'status': 'completed', 'offset': 20,
        'next_offset': 30, 'events': [{'channel': 'text', 'text': 'Pending suffix'}],
        'done': True, 'truncated': False, 'legacy': False, 'text': '', 'reasoning': ''}
    return ui


def _saved_stream_state(ui):
    return {key: deepcopy(ui.session_state[f'workflow-token-{key}:fixture:sft'])
            for key in ('view', 'cursor', 'offer')}


def _monitor_app():
    ui = _pinned_stream_app()
    ui.session_state['ws'] = 'local'
    ui.session_state['nav'] = '工作监看'
    ui.session_state['monitor-request'] = 'manual-1'
    ui.session_state['monitor-detail:local'] = ('fixture', 'sft', 'manual-1')
    return ui


def test_monitor_loads_the_exact_request_from_the_start_without_changing_the_node_reader():
    ui = _monitor_app()
    before = _saved_stream_state(ui)
    ui.run()
    assert not ui.exception and 'reads' not in ui.session_state
    spec = component_spec(ui)
    assert spec['monitor_request'] and not spec['follow_latest']
    assert [r['id'] for r in spec['rows']] == [spec['selected_id']] == ['manual-1']
    assert ui.session_state['delta-scope'] == ('fixture', 'manual-1', 'sft', 0)
    context = spec['context']
    receipt = {'request_id': 'manual-1', 'receipt': True, 'next_offset': 10,
               'selection_serial': None, 'serial': 'received'}
    ui.session_state['component-event'] = dict(receipt, context='fixture:sft')
    ui.run()
    ui.session_state['component-event'] = {'context': context, 'request_id': None,
                                           'follow_latest': True, 'serial': 'unpin'}
    ui.run()
    assert ui.session_state['delta-reads'] == 1
    ui.session_state['component-event'] = dict(receipt, context=context)
    ui.run()
    ui.run()
    assert ui.session_state['delta-scope'] == ('fixture', 'manual-1', 'sft', 10)
    assert not component_spec(ui)['follow_latest']
    ui.session_state['component-event'] = {'context': context, 'request_id': 'manual-1',
                                           'follow_latest': False, 'serial': 'remount', 'reset': True}
    ui.run()
    ui.run()
    assert component_spec(ui)['ack_serial'] == 'remount'
    assert ui.session_state['delta-scope'][-1] == 0
    assert _saved_stream_state(ui) == before


@pytest.mark.parametrize('key, value', [
    ('nav', '任务管理'), ('ws', 'elsewhere'), ('monitor-detail:local', None),
    ('monitor-detail:local', ('fixture', 'sft', 'other')),
    ('monitor-detail:local', ('fixture', '', '')),
])
def test_stale_monitor_does_not_read_after_leaving_the_request(key, value):
    ui = _monitor_app()
    ui.session_state[key] = value
    ui.run()
    assert not ui.exception and not ui.get('component_instance')
    assert 'delta-reads' not in ui.session_state and 'reads' not in ui.session_state


@pytest.mark.parametrize('language, hint', [('zh', '返回工作监看'), ('en', 'Return to the monitor')])
def test_missing_monitor_request_never_falls_back_to_another_live_request(language, hint):
    ui = _monitor_app()
    ui.session_state['ui_language'] = language
    ui.session_state['missing-request'] = True
    ui.run()
    assert not ui.exception and not ui.get('component_instance')
    assert hint in ui.info[0].value


@pytest.mark.parametrize('rows', [[], [dict(row('other-stage'), stage='cpt')]])
def test_empty_selected_node_keeps_a_short_caption_without_a_reader_or_transport_reset(rows):
    ui = _pinned_stream_app()
    ui.session_state['rows'] = rows
    ui.session_state['component-event'] = {'receipt': True, 'context': 'fixture:sft',
        'request_id': 'manual-1', 'selection_serial': 'manual-selection',
        'next_offset': 30, 'serial': 'late-empty-receipt'}
    before = _saved_stream_state(ui)
    ui.run()
    assert not ui.exception
    assert not ui.get('component_instance')
    assert any('暂无模型输出' in item.value for item in ui.caption)
    assert ui.session_state['reads'] == 1
    assert 'delta-reads' not in ui.session_state
    assert _saved_stream_state(ui) == before


@pytest.mark.parametrize('reader_height', [160, 220, 380, 600])
def test_reader_height_is_a_bounded_presentation_option(reader_height):
    rows = [row('request')]
    before = deepcopy(rows)
    default = stream_spec(rows, 'run-a', 'sft', 'en')
    resized = stream_spec(rows, 'run-a', 'sft', 'en', reader_height=reader_height)
    assert 'reader_height' not in default
    assert resized == {**default, 'reader_height': reader_height}
    assert rows == before


@pytest.mark.parametrize('reader_height', [None, True, False, 159, 601, 220.0, '220', {}, []])
def test_invalid_reader_height_keeps_the_default_component_contract(reader_height):
    default = stream_spec([row('request')], 'run-a', 'sft', 'en')
    assert stream_spec([row('request')], 'run-a', 'sft', 'en',
                       reader_height=reader_height) == default


def test_resizing_an_open_reader_preserves_pinned_request_cursor_and_pending_offer():
    ui = _pinned_stream_app()
    ui.session_state['reader-height'] = 220
    before = _saved_stream_state(ui)
    ui.run()
    assert not ui.exception
    first = component_spec(ui)
    assert first['reader_height'] == 220
    assert first['selected_id'] == 'manual-1' and first['follow_latest'] is False
    assert first['ack_serial'] == 'manual-selection' and first['delta']['offset'] == 20
    assert _saved_stream_state(ui) == before
    assert 'delta-reads' not in ui.session_state  # Keep the unconfirmed bounded page.

    for height in (380, '220', None):
        ui.session_state['reader-height'] = height
        ui.run()
        assert not ui.exception
        expected = {key: value for key, value in first.items() if key != 'reader_height'}
        if height == 380:
            expected['reader_height'] = height
        assert component_spec(ui) == expected
        assert _saved_stream_state(ui) == before
        assert 'delta-reads' not in ui.session_state


@pytest.mark.parametrize('block', ['closed', 'old-stage'])
def test_closed_or_old_node_fragment_preserves_transport_and_never_reads(block):
    ui = _pinned_stream_app().run()
    assert not ui.exception and component_spec(ui)['selected_id'] == 'manual-1'
    before = _saved_stream_state(ui)
    reads = ui.session_state['reads']
    scope = ui.session_state['read-scope']
    # This receipt would consume the pending offer if the stale fragment ran.
    ui.session_state['component-event'] = {
        'context': 'fixture:sft', 'request_id': 'manual-1', 'receipt': True,
        'selection_serial': 'manual-selection', 'next_offset': 30, 'serial': 'late-receipt'}
    if block == 'closed':
        ui.session_state['canvas-open:live-canvas:fixture'] = False
    else:
        ui.session_state['workflow-stage:fixture'] = 'preference'
    ui.run()
    assert not ui.exception and not ui.get('component_instance')
    assert ui.session_state['reads'] == reads and ui.session_state['read-scope'] == scope
    assert 'delta-reads' not in ui.session_state
    assert _saved_stream_state(ui) == before

    ui.session_state['component-event'] = None
    ui.session_state['canvas-open:live-canvas:fixture'] = True
    ui.session_state['workflow-stage:fixture'] = 'sft'
    ui.run()
    assert not ui.exception
    assert ui.session_state['reads'] == reads + 1
    assert component_spec(ui)['selected_id'] == 'manual-1'
    assert component_spec(ui)['delta'] == before['offer']
    assert _saved_stream_state(ui) == before


def test_closed_node_never_reads_or_renders_model_output():
    ui = AppTest.from_string(SCRIPT)
    ui.session_state['canvas-open:live-canvas:fixture'] = False
    ui.session_state['rows'] = [row('active-1')]
    ui.run()
    assert not ui.exception and not ui.get('component_instance')
    assert 'reads' not in ui.session_state


@pytest.mark.parametrize('route, area', [
    ('总览', None), ('数据管理', None), ('系统设置', None), ('输出打包', None),
    ('任务管理', '人工增强工作'), ('任务管理', '命令管线'), ('工作管理', '运行日志'),
])
def test_leaving_workflow_route_or_task_view_stops_old_fragment_reads(route, area):
    ui = _pinned_stream_app()
    ui.session_state['ws'] = 'selected-folder'
    ui.session_state['nav'] = '任务管理'
    ui.session_state['task-view:selected-folder'] = '数据工作流'
    ui.run()
    assert not ui.exception and component_spec(ui)['selected_id'] == 'manual-1'
    before = _saved_stream_state(ui)
    reads = ui.session_state['reads']
    ui.session_state['nav'] = route
    if area is not None:
        ui.session_state['task-view:selected-folder'] = area
    # A queued receipt from the removed iframe must not advance its saved
    # cursor while another page is open, or perform another file read.
    ui.session_state['component-event'] = {
        'context': 'fixture:sft', 'request_id': 'manual-1', 'receipt': True,
        'selection_serial': 'manual-selection', 'next_offset': 30, 'serial': 'late-route-receipt'}
    ui.run()
    assert not ui.exception and not ui.get('component_instance')
    assert ui.session_state['reads'] == reads
    assert 'delta-reads' not in ui.session_state
    assert _saved_stream_state(ui) == before

    ui.session_state['component-event'] = None
    ui.session_state['nav'] = '任务管理'
    ui.session_state['task-view:selected-folder'] = '数据工作流'
    ui.run()
    assert not ui.exception and component_spec(ui)['selected_id'] == 'manual-1'
    assert ui.session_state['reads'] == reads + 1
    assert _saved_stream_state(ui) == before


@pytest.mark.parametrize('route, area', [
    (None, None), ('任务管理', None), ('工作管理', '数据工作流'),
    ('自动工作流', '命令管线'), ('数据生成', '运行日志'), ('人工问答增强', '人工增强工作'),
])
def test_current_workflow_routes_read_streams_and_ignore_other_pages_task_view(route, area):
    ui = _pinned_stream_app()
    ui.session_state['ws'] = 'selected-folder'
    if route is not None:
        ui.session_state['nav'] = route
    if area is not None:
        ui.session_state['task-view:selected-folder'] = area
    ui.run()
    assert not ui.exception
    assert component_spec(ui)['selected_id'] == 'manual-1'
    assert ui.session_state['reads'] == 1
    assert 'delta-reads' not in ui.session_state


def test_open_node_uses_real_incremental_data_and_filters_other_nodes():
    ui = AppTest.from_string(SCRIPT)
    ui.session_state['rows'] = [row('active-1'), dict(row('other'), stage='preference', text='OTHER NODE')]
    ui.run()
    assert not ui.exception
    spec = component_spec(ui)
    assert spec['context'] == 'fixture:sft'
    assert [item['id'] for item in spec['rows']] == ['active-1']
    assert spec['rows'][0]['text'] == ''  # Full snapshots are never broadcast on every tick.
    assert spec['delta']['events'][0]['text'] == '<script>literal</script>'
    assert ui.session_state['delta-scope'] == ('fixture', 'active-1', 'sft', 0)
    ui.run()
    assert ui.session_state['delta-scope'][-1] == 0
    assert component_spec(ui)['delta'] == spec['delta']  # Unconfirmed page is retransmitted intact.
    ui.session_state['component-event'] = {
        'context':'fixture:sft', 'request_id':'active-1', 'receipt':True,
        'selection_serial':None, 'next_offset':10, 'serial':'received-1'}
    ui.run()
    assert ui.session_state['workflow-token-cursor:fixture:sft']['offset'] == 10
    ui.run()
    assert ui.session_state['delta-scope'][-1] == 10
    assert component_spec(ui)['delta']['offset'] == 10


def test_selected_request_can_stay_fixed_while_other_request_streams():
    ui = AppTest.from_string(SCRIPT)
    ui.session_state['rows'] = [row('active-2'), dict(row('done-1'), status='completed')]
    ui.session_state['workflow-token-view:fixture:sft'] = {'follow':False, 'id':'done-1', 'serial':'picked'}
    ui.run()
    assert not ui.exception
    assert ui.session_state['delta-scope'][1] == 'done-1'
    assert component_spec(ui)['ack_serial'] == 'picked'
    ui.session_state['rows'] = [row('active-2')]
    ui.run()
    assert not ui.exception and component_spec(ui)['selected_id'] is None
    assert component_spec(ui)['rows'][0]['text'] == ''


def test_selection_of_same_request_starts_again_without_accepting_old_epoch_receipt():
    ui = AppTest.from_string(SCRIPT)
    ui.session_state['rows'] = [row('active-1')]
    ui.run()
    ui.session_state['component-event'] = {
        'context':'fixture:sft', 'request_id':'active-1', 'receipt':True,
        'selection_serial':None, 'next_offset':10, 'serial':'received-1'}
    ui.run()
    ui.session_state['component-event'] = {
        'context':'fixture:sft', 'request_id':'active-1', 'follow_latest':False, 'serial':'picked'}
    ui.run()
    assert 'workflow-token-cursor:fixture:sft' not in ui.session_state
    ui.session_state['component-event'] = {
        'context':'fixture:sft', 'request_id':'active-1', 'receipt':True,
        'selection_serial':None, 'next_offset':10, 'serial':'old-receipt'}
    ui.run()
    assert component_spec(ui)['delta']['offset'] == 0
    assert component_spec(ui)['ack_serial'] == 'picked'
    assert 'workflow-token-cursor:fixture:sft' not in ui.session_state


def test_receipt_belongs_to_exact_offer_request_node_and_selection_epoch():
    offer = {'id':'request', 'offset':10, 'next_offset':20}
    event = {'context':'run:sft', 'request_id':'request', 'receipt':True,
             'selection_serial':'selection', 'next_offset':20, 'serial':'received'}
    assert accept_receipt(event, 'run:sft', 'request', 'selection', offer) == 20
    for change in ({'context':'other:sft'}, {'request_id':'other'}, {'receipt':1},
                   {'selection_serial':'old'}, {'next_offset':True}, {'next_offset':19},
                   {'next_offset':21}, {'serial':''}, {'serial':[]}):
        assert accept_receipt({**event, **change}, 'run:sft', 'request', 'selection', offer) is None
    assert accept_receipt(event, 'run:sft', 'request', 'selection', None) is None


def test_stream_spec_preserves_literal_text_and_excludes_internal_fields():
    original = dict(row('request'), checkpoint='PRIVATE PATH', secret='PRIVATE KEY')
    original['text'] = '<img src=x onerror=alert(1)>'
    spec = stream_spec([original, dict(row('other'), stage='agent')], 'run-a', 'sft', 'en')
    assert spec['rows'][0]['text'] == original['text']
    assert len(spec['rows']) == 1 and spec['language'] == 'en'
    assert 'PRIVATE' not in json.dumps(spec)
    assert original['checkpoint'] == 'PRIVATE PATH'


def test_selection_requires_exact_node_and_known_request_and_unique_serial():
    valid = {'context':'run:sft', 'request_id':'request', 'follow_latest':False, 'serial':'one'}
    assert accept_selection(valid, 'run:sft', {'request'}, None)['id'] == 'request'
    assert accept_selection(valid, 'run:sft', {'request'}, 'one') is None
    for change in ({'context':'other:sft'}, {'request_id':'other'}, {'request_id':[]}, {'follow_latest':1},
                   {'serial':''}, {'serial':'x'*129}, {'reset':'yes'}):
        assert accept_selection({**valid, **change}, 'run:sft', {'request'}, None) is None
    latest = {**valid, 'request_id':None, 'follow_latest':True, 'reset':True}
    assert accept_selection(latest, 'run:sft', {'request'}, None)['reset'] is True


def test_read_failure_removes_stale_output_without_leaking_provider_errors():
    ui = AppTest.from_string(SCRIPT)
    ui.session_state['rows'] = [row('active-1')]
    ui.session_state['ui_language'] = 'en'
    ui.run()
    assert not ui.exception and component_spec(ui)['language'] == 'en'
    ui.session_state['read-failed'] = True
    ui.run()
    assert not ui.exception and not ui.get('component_instance')
    assert ui.caption[0].value.startswith('Live output is temporarily unavailable.')
    assert 'untrusted raw' not in ui.caption[0].value
