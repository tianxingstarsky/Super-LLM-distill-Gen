"""The real batch pipeline uses one reviewed pair for three training formats."""
from copy import deepcopy
import json
import pytest
from pathlib import Path
from unittest.mock import Mock
from lib.infrastructure import training_workflow as engine
from tests.test_workflow_production import model_request_data

SOURCE='Inspect the equipment only after turning off the power. Record the result after inspection.'
POSITIVE='Turn off the power before inspection.'
NEGATIVE='Power management is about efficiency. Focus on reducing electricity bills by choosing a cheaper tariff.'
NEGATIVE_REASONING='Power means bills, so a cheaper tariff is key.'


def grade(keep):
    score=5 if keep else 1
    return {'keep':keep,'grounded':keep,'reasoning_valid':keep,'correctness':score,
        'scores':{key:score for key in ('correctness','reasoning','grounding','instruction','safety')},
        'reason':'The actual response answers the task.' if keep else 'The response drifts from shutdown timing to electricity tariffs.'}


class ContrastClient:
    model='offline-contrast-contract'
    def __init__(self):self.calls=[];self.messages=[];self.usage={'calls':0}
    def chat(self,messages,**options):
        self.messages.append(deepcopy(messages))
        request=model_request_data(messages);self.calls.append(deepcopy(request));self.usage['calls']+=1
        if 'reference_response' in request:
            return json.dumps({'answer':NEGATIVE,'reasoning':NEGATIVE_REASONING})
        if request.get('assessment') == 'single_pass_preference':
            assert 'rationale_supports_answer' in messages[0]['content']
            candidate = request['candidate']
            assert set(candidate) == {'prompt', 'A', 'B'}
            assert request['contrast_required'] is True
            assert {candidate[label][0]['content'] for label in ('A', 'B')} == {POSITIVE, NEGATIVE}
            winner = next(label for label in ('A', 'B') if candidate[label][0]['content'] == POSITIVE)
            contrast = {'same_task':False,'opposite':False,'off_topic':True,'rationale_supports_answer':True,
                'chosen_claim':POSITIVE,'rejected_claim':NEGATIVE,'rationale_quote':NEGATIVE_REASONING,
                'topic_linked':True,'associative_drift':True,'topic_anchor':'power',
                'drift_quote':'Focus on reducing electricity bills',
                'reason':'The negative associates power with energy costs and fails to answer shutdown timing.'}
            return json.dumps({'A':grade(winner=='A'), 'B':grade(winner=='B'), 'preferred':winner,
                'reason':'Only one answer establishes shutdown timing.', 'contrast':contrast})
        raise AssertionError('Unexpected request: '+str(list(request)))


@pytest.fixture(autouse=True)
def isolated_experience_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))


@pytest.mark.parametrize("control_schema,examples", [(None, False), ("v2", False), ("v3", False), ("v3", True)])
def test_explicit_design_traverses_real_batch_review_and_native_three_format_exports(tmp_path,monkeypatch,control_schema,examples):
    from lib.contexts.datasets.api import default_control_text_config
    controls = default_control_text_config()
    controls["rules"][0]["matches"] = ["Inspection must follow shutdown"]
    controls["rules"][0]["replacement"] = "Training-only replacement"
    if control_schema == "v2":
        controls = {"schema": "shujian.control-text-adaptation/v2", "enabled": True, "rules": controls["rules"]}
    source=tmp_path/'source.txt';source.write_text(SOURCE,encoding='utf-8')
    output=tmp_path/'out'
    run_id=engine.create_run(output,sources=[source],targets=['dpo','orpo','rlaif'],
        cpt_processing={'mode':'native'},qa_director={'enabled':False},max_units=1,tasks=1,concurrency=3,
        preference_design={},review_repair={'mode':'auto','max_rounds':1},native_answer_examples=examples,
        **({"node_control_text_configs": {"sft": controls}} if control_schema else {}))
    def sft(self,unit):
        return [{'id':unit['id'],'source_id':unit['source_id'],'status':'eligible','source_context':unit,
            'messages':[{'role':'user','content':'When should I turn the power off?'},
                {'role':'assistant','content':POSITIVE,'reasoning_content':
                    'Inspection must follow shutdown. If inspection starts while power is still on, the prerequisite is violated. '
                    'Switching power off afterward cannot make the earlier inspection safe. The supported order is shutdown, inspection, then recording.'}],
            'quotes':[SOURCE],'evidence_level':'source_and_model_assessed'}]
    monkeypatch.setattr(engine.Workflow,'sft',sft)
    # This fixture begins with a prepared SFT answer. New runs require a
    # director even when the historical enabled flag is false; planning is
    # outside this preference/export test, so keep the prepared-input seam.
    monkeypatch.setattr(engine.Workflow,'directed_generation',lambda self,units,**options:None)
    client=ContrastClient()
    state=engine.Workflow(output,run_id,Path(__file__).resolve().parents[1],generator=client,judge=client).execute()
    assert state['status']=='completed',state.get('error')
    run=engine.run_path(output,run_id); manifest=engine.verify_artifacts(run)
    assert manifest['counts']=={'dpo':1,'orpo':1,'rlaif':1}
    rows=[engine.read_json(run/'artifacts'/f'{target}.records.json')[0] for target in ('dpo','orpo','rlaif')]
    author, = [i for i, task in enumerate(client.calls) if 'reference_response' in task]
    taught = [i for i, messages in enumerate(client.messages) if '双层瓦楞纸箱' in str(messages)]
    assert taught == ([author] if examples else [])
    assert '双层瓦楞纸箱' not in str(rows)
    assert client.calls[author]['reference_response']['content'] == POSITIVE
    assert all(row['chosen']==rows[0]['chosen'] and row['rejected']==rows[0]['rejected'] for row in rows)
    assert len({row['id'] for row in rows})==1
    assert len([request for request in client.calls if request.get('assessment')=='single_pass_preference'])==1
    assert all(row['review_observation']==rows[0]['review_observation'] for row in rows)
    assert len({row['experience_observation']['id'] for row in rows})==1
    assert rows[0]['review_repair']['review_status']=='accepted'
    assert rows[2]['rlaif']['rejected_feedback']==grade(False)['reason']
    assert all(row['preference']['chosen']['correctness']==5 and row['preference']['rejected']['correctness']==1 for row in rows)
    assert all(row['rejected'][0]['reasoning_content']==NEGATIVE_REASONING for row in rows)
    for target in ('dpo','orpo','rlaif'):
        exported = json.loads((run/'artifacts'/f'{target}.jsonl').read_text(encoding='utf-8'))
        assert '双层瓦楞纸箱' not in str(exported)
        chosen = exported['responses'][0]['response'][0] if target == 'rlaif' else exported['chosen'][0]
        assert ('<reason-strength>' in chosen['reasoning_content']) == (control_schema == 'v3')
        assert 'Inspection must follow shutdown' in chosen['reasoning_content']
        assert 'Training-only replacement' not in chosen['reasoning_content']
    assert all('<reason-strength>' not in row['chosen'][0]['reasoning_content'] for row in rows)
    if control_schema == 'v3':
        assert 'control_text_config' not in json.dumps(client.calls)
        assert '<reason-strength>' not in json.dumps(client.calls)


@pytest.mark.parametrize("outcome", [
    "valid", "tie", "uncertain", "reversed", "gap", "wrong_design", "invalid_quote",
    "missing_grade", "invalid_feedback", "unavailable", "missing_candidate",
])
def test_comparison_preserves_original_scores_and_failures_through_resume(tmp_path, outcome):
    from lib.contexts.models.contracts import ModelRequestError
    from tests.test_contrastive_preference import grade as scored, pair

    run_id = engine.create_run(tmp_path, brief="检查记录顺序。", targets=["rlaif"],
        preference_design={"mode": "opposite_short"}, review_repair={"mode": "auto", "max_rounds": 2})
    runtime = engine.Workflow(tmp_path, run_id, tmp_path, generator=ContrastClient())
    runtime.stage = "review"
    source = pair()
    source.pop("revision_context")
    if outcome == "missing_candidate":
        source = runtime.rejected(source, "invalid_dpo_candidate")

    def compare(key, role, prompt_id, request, **options):
        assert prompt_id == "workflow.preference_design_check"
        assert options["structured_response_attempts"] == 1
        if outcome == "unavailable":
            raise ModelRequestError("upstream_unavailable", "upstream", 1)
        candidate = request["candidate"]
        positive = next(label for label in ("A", "B") if candidate[label] == source["chosen"])
        negative = "B" if positive == "A" else "A"
        preferred = negative if outcome == "reversed" else positive
        other = "B" if preferred == "A" else "A"
        contrast = {"same_task": True, "opposite": outcome != "wrong_design", "off_topic": False,
            "topic_linked": False, "associative_drift": False, "topic_anchor": "", "drift_quote": "",
            "chosen_claim": candidate[preferred][0]["content"], "rejected_claim": candidate[other][0]["content"],
            "rationale_supports_answer": True, "rationale_quote": candidate[other][0]["reasoning_content"],
            "reason": "The order of checking and writing differs."}
        if outcome == "invalid_quote":
            contrast["rationale_quote"] = "Not in either response."
        if outcome in ("tie", "uncertain"):
            preferred, contrast = outcome, None
        raw = {positive: scored(5), negative: scored(4 if outcome == "gap" else 1),
               "preferred": preferred, "reason": "Check before writing.", "contrast": contrast}
        if outcome == "missing_grade":
            del raw[negative]
        if outcome == "invalid_feedback":
            raw[negative]["reason"] += "\ufffd"
        return raw

    runtime.ask = Mock(side_effect=compare)
    item = {"target": "rlaif", "record": source}
    row, = runtime._review_repair_item(item)
    resumed, = runtime._review_repair_item(item)
    assert row["review_observation"] == resumed["review_observation"]
    assert runtime.ask.call_count == (0 if outcome == "missing_candidate" else 1)
    assert row["review_repair"]["attempts"] == 0
    assert row["status"] == ("eligible" if outcome == "valid" else "quarantined")
    if outcome in ("missing_grade", "invalid_quote", "unavailable", "missing_candidate"):
        status = {"missing_candidate": "not_called", "unavailable": "unavailable"}.get(outcome, "invalid")
        assert row["review_observation"]["status"] == status
        assert "preference" not in row and row["review_repair"]["score"] is None
    else:
        assert row["chosen"] == source["chosen"] and row["rejected"] == source["rejected"]
        assert row["preference"]["rejected"]["correctness"] == (4 if outcome == "gap" else 1)
    if outcome == "valid":
        assert runtime.human_package_issue(row, "rlaif") is None
        changed = deepcopy(row)
        changed["review_repair"].pop("preference_review_version")
        assert runtime.human_package_issue(changed, "rlaif")
        row["preference_assessment"]["contrast"]["opposite"] = False
        assert runtime.human_package_issue(row, "rlaif")
    # Final aggregation must neither pay for another opinion nor replace a
    # failed observation with a new "not called" receipt.
    runtime._production_finalizing = True
    runtime._review_repair_item = Mock(side_effect=AssertionError("duplicate comparison"))
    final, = runtime.review_repair_collections({"rlaif": [row]})["rlaif"]
    assert final["status"] == "quarantined"
    assert final["review_observation"] == row["review_observation"]


@pytest.mark.parametrize("outcome", ["valid", "wrong_quote", "reasoning_only", "incomplete", "missing_field", "split_calls"])
def test_strict_comparison_requires_one_actual_submission_even_after_restart(tmp_path, outcome):
    from tests.test_contrastive_preference import pair
    source = pair()
    source.pop("revision_context")
    run_id = engine.create_run(tmp_path, brief="检查记录顺序。", targets=["orpo"], native_answer_examples=outcome == "valid",
        preference_design={"mode": "opposite_short"}, review_repair={"mode": "auto"})
    submissions = []

    class Reviewer:
        api_format = "chat"
        model_info = {"tools": True}
        model = "offline-reviewer"
        usage = {}

        def tool_turn(self, messages, tools, **options):
            assert options["strict"] and options["retries"] == 1
            function = tools[0]["function"]
            assert function["name"] == "submit_preference_review" and function["strict"]
            if outcome == "valid":
                from jsonschema import validate
                assert [m["role"] for m in messages] == ["system"] + ["user", "assistant", "tool"] * 3 + ["system", "user"]
                for answer, result in zip(messages[2:-2:3], messages[3:-2:3]):
                    call, = answer["tool_calls"]
                    assert result["tool_call_id"] == call["id"] and call["function"]["name"] == function["name"]
                    validate(json.loads(call["function"]["arguments"]), function["parameters"])
                assert "双层瓦楞纸箱" not in str(messages)
                assert messages[1]["content"] not in messages[-1]["content"]
            else:
                assert [m["role"] for m in messages] == ["system", "user"]
            assert function["name"] in messages[0]["content"]
            request = json.loads(messages[-1]["content"])
            assert set(request["candidate"]) == {"prompt", "A", "B"}
            positive = next(label for label in ("A", "B") if request["candidate"][label] == source["chosen"])
            raw = {"preferred": positive, "reason": "The order differs.", "contrast_same_task": True,
                "contrast_opposite": True, "contrast_off_topic": False, "contrast_topic_linked": False,
                "contrast_associative_drift": False, "contrast_rationale_supports_answer": True,
                "contrast_chosen_claim": "先判断，再写出。", "contrast_rejected_claim": "先写出，再判断。",
                "contrast_rationale_quote": "写出后再跳过就行。", "contrast_topic_anchor": "",
                "contrast_drift_quote": "", "contrast_reason": "检查和写入的顺序相反。"}
            for label in ("A", "B"):
                quality = grade(label == positive)
                quality.update(quality.pop("scores"))
                raw.update({label + "_" + key: value for key, value in quality.items()})
            assert set(function["parameters"]["required"]) == set(raw)
            assert function["parameters"]["additionalProperties"] is False
            if outcome == "wrong_quote":
                raw["contrast_rejected_claim"] = "不存在的引文"
            if outcome == "missing_field":
                raw.pop("A_correctness")
            submissions.append(raw)
            arguments = json.dumps(raw)
            if outcome == "reasoning_only":
                return {"role": "assistant", "content": "", "reasoning_content": arguments, "tool_calls": []}
            if outcome == "incomplete":
                options["response_details"]["incomplete_response"] = {"status": "incomplete"}
                raise ValueError("invalid_model_tool_arguments")
            if outcome == "split_calls":
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": identifier, "type": "function", "function": {"name": function["name"],
                     "arguments": json.dumps({k: v for k, v in raw.items() if k.startswith("A_")})}}
                    for identifier in ("first", "second")]}
            return {"role": "assistant", "content": "", "tool_calls": [{"id": "submit",
                "type": "function", "function": {"name": function["name"], "arguments": arguments}}]}

    for _ in range(2):
        runtime = engine.Workflow(tmp_path, run_id, tmp_path, generator=Reviewer())
        runtime.stage = "review"
        runtime.ask = Mock(side_effect=AssertionError("unexpected second JSON request"))
        row, = runtime._review_repair_item({"record": source, "target": "orpo"})
        observation = row["review_observation"]
        assert len(submissions) == 1
        if outcome == "valid":
            assert row["status"] == "eligible" and observation["status"] == "observed"
            assert observation["raw_response"] == submissions[0]
            assert row["preference"]["chosen"] == grade(True)
            assert row["preference"]["rejected"] == grade(False)
            assert runtime.checkpoint_has(observation["checkpoint"]["key"])
        else:
            assert row["status"] == "quarantined" and observation["status"] == "invalid"
            assert "preference" not in row and "verdict" not in observation
            if outcome == "incomplete":
                assert observation["response_details"]["incomplete_response"]["status"] == "incomplete"


def test_frozen_pair_prompt_versions_stay_distinct():
    from lib.domain.workflow_node_prompts import snapshot_node_prompts
    from lib.prompts import get, render
    options = {"recipe_version": 42, "preference_design_version": 3, "preference_design_prompt_version": 1}
    prompt = "workflow.preference_design_check"
    for markers, expected in [
        ({}, "1.1.0"),
        ({"preference_review_version": 1}, "1.2.0"),
        ({"preference_review_version": 1, "preference_review_transport_version": 1}, "1.3.0"),
    ]:
        assert snapshot_node_prompts(None, **options, **markers)["preference"][prompt] == render(get(prompt, expected))
        custom = {"preference": {prompt: "Local comparison rules."}}
        assert snapshot_node_prompts(custom, **options, **markers)["preference"][prompt] == custom["preference"][prompt]
