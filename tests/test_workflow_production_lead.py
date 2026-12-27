"""Production supervision must run before the next author and reuse its receipts."""
import json
import pytest

from lib.contexts.workflows.domain.production_lead import arithmetic_leads
from lib.contexts.workflows.application.production_lead import LeadProduction
from lib.contexts.workflows.infrastructure.run_discussion import post_discussion, read_discussion
from lib.infrastructure import training_workflow as engine
from test_guided_review import grade
from test_separated_dialogue_generation import (
    FIRST_ANSWER, FOLLOWUP_ANSWER, FOLLOWUP_QUESTION, DirectorResponder, config, make_run, records, task_payload,
)


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # The director, authors and reviewers are injected.


def test_blind_reading_coaching_recovers_version_text_without_disclosing_the_release():
    from lib.contexts.workflows.api import propose_lead_coaching, source_goal_coaching
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.goal_conversation import GoalConversation, freeze_conversation

    def review(key, answer, action):
        turn = {"user": {"U1.1": "写一项。"}, "reasoning": {"R1.1": "理由。"},
                "answer": {"A1.1": "甲", "A1.10": answer, "A1.2": "。"}}
        request = {"assessment": "guided_review", "reading_review_version": 2, "candidate": {"turns": [turn]},
                   "production_context": "不对新读者公开"}
        call = {"id": key, "type": "function", "function": {"name": "submit_guided_review",
                                                            "arguments": json.dumps({"action": action})}}
        return {"observation": {"status": "observed", "action": action, "response_details": {
            "leader_request": {"role": "user", "content": json.dumps(request, sort_keys=True)},
            "leader_turns": [{"role": "assistant", "content": "", "tool_calls": [call]}]}}}

    frozen = freeze_conversation(None)
    goal = {"conversation": frozen, "source_learning": 1, "objective": "核实", "reading_composition": {"version": 2}}
    recipe = {"production_lead": {"version": 2, "goal": goal}, "qa_director": {"learning_goal": "document_reading"}}
    audit = {"target": "sft", "attempts": [review("x", "乙。", "repair"), review("y", "", "release")],
             "stop": "accepted"}
    rows = [("sft", {"guided_review": audit, "status": "eligible"})]
    thread = GoalConversation(frozen)
    thread.remember(audit)
    requests = []
    trial = propose_lead_coaching(recipe, rows, thread.snapshot(), lambda ms: requests.append(ms) or "待验证的经验",
                                  blind_reading=True)
    assert trial["method"] == "blind_reading_v1" and trial["status"] == "trial"
    messages, = requests
    works, = json.loads(messages[1]["content"])["works"]
    assert {work[0]["answer"] for work in works} == {"甲。乙。", "甲。"}
    assert all(work[0]["reasoning"] == "理由。" and work[0]["user"] == "写一项。" for work in works)
    assert trial["reading_inputs"] == [dialogue_digest(["写一项。"])]
    lesson = source_goal_coaching(recipe, trial, "待验证的经验")
    assert lesson["turns"][0]["feedback"] != trial["turn"]["feedback"]
    assert "写一项" not in str(lesson) and "待验证的经验" in str(lesson)
    assert not any(k in str(messages) for k in ("release", "repair", "不对新读者公开"))
    with pytest.raises(ValueError, match="blind_reading_requires_unaided_reading"):
        propose_lead_coaching(recipe, rows, thread.snapshot(), requests.append, blind_reading=True, audit_feedback="意见")
    assert len(requests) == 1


def _reading_review_record(question, decision, reasoning="推导", *, revised=None):
    from lib.contexts.workflows.domain.dialogue import dialogue_digest

    def attempt(action, text):
        payload = {"messages": [{"role": "user", "content": question},
                                {"role": "assistant", "reasoning_content": text, "content": "相同末答"}]}
        observation = ({"status": "observed", "action": action,
                        "checkpoint": {"candidate_sha256": dialogue_digest(payload)}} if action else
                       {"status": "disputed", "checkpoint": {"request_sha256": "dispute"}})
        return {"payload": payload, "observation": observation}

    attempts = [attempt(decision, reasoning)]
    if revised is not None:
        attempts.append(attempt("release", revised))
    accepted = decision == "release" or revised is not None
    return {"qa_contract": {"learning_goal": "document_reading"}, **attempts[-1]["payload"],
            "status": "eligible" if accepted else "quarantined",
            "guided_review": {"target": "sft", "stop": "accepted" if accepted else "review_disputed",
                              "attempts": attempts}}


def test_reading_feedback_follows_only_its_reviewed_version_and_stays_out_of_later_tasks():
    from lib.contexts.review.contracts import review_document
    from lib.contexts.workflows.api import propose_lead_coaching, source_goal_coaching
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.goal_conversation import GoalConversation, freeze_conversation, coaching_messages
    from lib.model_protocols import _paired_tools

    previous = dialogue_digest(["旧题"])
    frozen = freeze_conversation({"turns": [], "reading_inputs": [previous]})
    goal = {"conversation": frozen, "objective": "核实", "source_learning": 1,
            "reading_composition": {"version": 2, "case_history": 1}}
    recipe = {"production_lead": {"version": 2, "goal": goal}, "qa_director": {"learning_goal": "document_reading"}}
    record = _reading_review_record("同题", "repair", revised="改后")
    audit = record["guided_review"]
    for name, attempt in zip(("draft", "revision"), audit["attempts"]):
        request = {"assessment": "guided_review", "reading_review_version": 2, "candidate": {
            "turns": review_document(attempt["payload"]["messages"])}}
        call = {"id": name, "type": "function", "function": {"name": "submit_guided_review", "arguments": "{}"}}
        attempt["observation"]["response_details"] = {
            "leader_request": {"role": "user", "content": json.dumps(request)},
            "leader_turns": [{"role": "assistant", "content": "", "tool_calls": [call]}]}
    thread = GoalConversation(frozen)
    thread.remember(audit)
    snapshot = thread.snapshot()
    requests = []

    def propose(**options):
        return propose_lead_coaching(recipe, iter([("sft", record)]), snapshot,
                                     lambda ms: requests.append(ms) or "可迁移方法", **options)

    key = dialogue_digest(audit["attempts"][0]["payload"])
    findings = {key: "复查首稿"}
    trial = propose(reading_findings=findings)
    messages, = requests
    _paired_tools(messages)
    index, = [i for i, m in enumerate(messages) if "复查首稿" in m.get("content", "")]
    assert messages[index-1]["role"] == "tool"
    assert "改后" in str(json.loads(messages[index+1]["content"])["candidate"])
    assert "复查首稿" not in str(record)
    lesson = source_goal_coaching(recipe, trial, "可迁移方法")
    assert lesson["reading_inputs"] == sorted([previous, dialogue_digest(["同题"])])
    archived = source_goal_coaching(recipe, trial, "可迁移方法", reading_logic=True)
    assert archived["logic_sources"] == [trial["turn"]["source"]]
    assert not coaching_messages(freeze_conversation(archived))
    assert coaching_messages(freeze_conversation(lesson)) == [
        {"role": "user", "content": lesson["turns"][0]["feedback"]},
        {"role": "assistant", "content": "可迁移方法"}]
    with pytest.raises(ValueError, match="invalid_reading_findings"):
        propose(reading_findings=findings, blind_reading=True)
    with pytest.raises(ValueError, match="reading_feedback_outside_history"):
        propose(reading_findings={previous: "不属于这个任务"})
    assert len(requests) == 1


def _reading_practice_case(question="旧题"):
    from lib.contexts.review.contracts import review_document
    from lib.contexts.workflows.api import propose_reading_practice
    from lib.contexts.workflows.domain.goal_conversation import GoalConversation, freeze_conversation

    frozen = freeze_conversation({"turns": [], "author_note": "保留读者的单位。"})
    goal = {"conversation": frozen, "source_learning": 1, "objective": "核实", "reading_composition": {"version": 2}}
    recipe = {"production_lead": {"version": 2, "goal": goal}, "qa_director": {"learning_goal": "document_reading"}}
    source = _reading_review_record(question, "release")
    thread = GoalConversation(frozen)
    audit = source["guided_review"]
    call = {"id": "receipt", "type": "function", "function": {"name": "submit_guided_review", "arguments": "{}"}}
    request = {"assessment": "guided_review", "reading_review_version": 2,
               "candidate": {"turns": review_document(source["messages"])}}
    audit["attempts"][0]["observation"]["response_details"] = {
        "leader_request": {"role": "user", "content": json.dumps(request)},
        "leader_turns": [{"role": "assistant", "content": "", "tool_calls": [call]}]}
    thread.remember(audit)
    practice = dict(finding="旧题的核查", action="propose", situation="门票按姓名登记，有人重名。",
                    anchor="有人重名", draft="请登记姓名。同名就是同一人。", defect="同名就是同一人。",
                    replacement="同名时核对票号。")

    def submit(messages, tools):
        assert question in str(messages) and "release" not in str(messages)
        function = {"name": tools[0]["function"]["name"], "arguments": json.dumps(practice)}
        return {"assistant": {"role": "assistant", "tool_calls": [{"function": function}]}}

    def propose():
        return propose_reading_practice(recipe, iter([("sft", source)]), thread.snapshot(), submit)

    return frozen, practice, propose


def test_reading_practice_teaches_an_edit_and_stops_dispatch_at_the_first_regression():
    from lib.contexts.workflows.api import screen_reading_practice
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.goal_conversation import GoalConversation, freeze_conversation

    frozen, practice, propose = _reading_practice_case()
    trial = propose()
    taught = trial["goal_coaching"]
    assert "旧题" not in str(taught) and "同名时核对票号" in str(taught)
    assert taught["author_note"] == frozen["coaching"]["author_note"] and not frozen["coaching"]["turns"]

    def reviewed(question, decision, config):
        row = _reading_review_record(question, decision)
        snapshot = GoalConversation(config).snapshot()
        message = {"production_context": {"goal": {"conversation": snapshot}}}
        row["guided_review"]["attempts"][0]["observation"]["response_details"] = {
            "leader_request": {"role": "user", "content": json.dumps(message)}}
        return row

    baseline = [reviewed("新题甲", "release", frozen), reviewed("新题乙", "repair", frozen)]
    first, second = [dialogue_digest(row["guided_review"]["attempts"][0]["payload"]) for row in baseline]
    labels = {first: "PASS", second: "REVISE_TEACHER"}
    seen = []

    def compare(key, coaching):
        seen.append(key)
        return reviewed("新题甲", "repair", freeze_conversation(coaching))

    report = screen_reading_practice(trial, iter(baseline), labels, compare)
    assert report["status"] == "stopped" and report["remaining"] == 1 and seen == [first]
    with pytest.raises(ValueError, match="reading_calibration_conversation_mismatch"):
        screen_reading_practice(trial, baseline, labels, lambda *_: baseline[0])
    def unchanged(key, coaching):
        return reviewed("新题甲" if key == first else "新题乙",
                        "release" if key == first else "repair", freeze_conversation(coaching))

    report = screen_reading_practice(trial, baseline, labels, unchanged)
    assert report["status"] == "compared" and report["recommendation"] == "keep_baseline"
    assert report["final"]["undecided"] == [second]
    practice["defect"] = "作者没有写过的句子"
    with pytest.raises(ValueError, match="unbound_reading_practice"):
        propose()
    practice["action"] = "abstain"
    assert "goal_coaching" not in propose()


def test_reading_calibration_pairs_first_manuscripts_and_separates_disputes_from_detection():
    from lib.contexts.workflows.api import compare_reading_reviews
    from lib.contexts.workflows.domain.dialogue import dialogue_digest

    record = _reading_review_record
    old = [record("甲", "release"), record("乙", "release")]
    new = [record("乙", "repair", revised="新推导"), record("甲", "release")]
    good, bad = [dialogue_digest(row["guided_review"]["attempts"][0]["payload"]) for row in old]
    labels = {good: "PASS", bad: "REVISE_TEACHER"}
    report = compare_reading_reviews(iter(old), iter(new), labels, reading_inputs=[dialogue_digest(["乙"])])
    assert report["control"]["false_releases"] == report["improvements"] == report["reused_inputs"] == [bad]
    assert report["recommendation"] == "keep_baseline" and bad in report["trial"]["exported"]
    unresolved = compare_reading_reviews(old, [old[0], record("乙", None)], labels)
    assert not unresolved["improvements"] and unresolved["trial"]["undecided"] == [bad]
    invalid = record("甲", None)
    invalid["guided_review"]["attempts"][0]["observation"] = {"status": "invalid", "request_sha256": "receipt"}
    failed = compare_reading_reviews(old, [invalid, new[0]], labels)
    assert failed["regressions"] == failed["trial"]["undecided"] == [good]
    assert failed["recommendation"] == "keep_baseline"
    with pytest.raises(ValueError, match="same cases"):
        compare_reading_reviews(old, [old[0], record("乙", "repair", "换过的推导")], labels)


def test_reading_calibration_checks_both_delivered_versions_independently():
    from lib.contexts.workflows.api import compare_reading_reviews
    from lib.contexts.workflows.domain.dialogue import dialogue_digest

    def key(row, index=0):
        return dialogue_digest(row["guided_review"]["attempts"][index]["payload"])

    good = _reading_review_record("甲", "release")
    missed = _reading_review_record("乙", "release", "两组不同，故有因果关系。")
    changed = _reading_review_record("乙", "repair", "两组不同，故有因果关系。", revised="观察差异无法确定因果。")
    labels = {key(good): "PASS", key(missed): "REVISE_TEACHER"}
    final = key(changed, -1)
    old, new = [good, missed], [changed, good]
    pending = compare_reading_reviews(iter(old), iter(new), labels, final_labels={})
    assert pending["improvements"] == pending["final"]["undecided"] == [key(missed)]
    assert not pending["final"]["improvements"] and pending["recommendation"] == "keep_baseline"
    assert pending["final"]["trial"][key(missed)] == {"payload_sha256": final, "label": None}
    withheld = compare_reading_reviews(old, [good, _reading_review_record(
        "乙", None, "两组不同，故有因果关系。")], labels, final_labels={})
    assert key(missed) not in withheld["final"]["trial"] and withheld["final"]["undecided"] == [key(missed)]
    verified = compare_reading_reviews(old, new, labels, final_labels={final: "PASS"})
    assert verified["final"]["improvements"] == [key(missed)] and not verified["final"]["undecided"]
    assert verified["recommendation"] == "evaluate_further"

    prior = _reading_review_record("丙", "repair", revised="按原文限定了条件。")
    worse = _reading_review_record("丙", "repair", revised="推导仍漏了适用条件。")
    both = compare_reading_reviews([*old, prior], [*new, worse], {**labels, key(prior): "REVISE_TEACHER"},
                                   final_labels={final: "PASS", key(prior, -1): "PASS", key(worse, -1): "REVISE_TEACHER"})
    assert not both["regressions"] and both["final"]["regressions"] == [key(prior)]
    assert both["recommendation"] == "keep_baseline"
    with pytest.raises(ValueError, match="invalid_reading_calibration_final_labels"):
        compare_reading_reviews(old, new, labels, final_labels={key(missed): "PASS"})
    swapped = {**changed, "messages": missed["messages"]}
    with pytest.raises(ValueError, match="reading_calibration_final_mismatch"):
        compare_reading_reviews(old, [good, swapped], labels, final_labels={final: "PASS"})


def test_reading_history_keeps_decisions_and_edits_without_teaching_unpublished_memory():
    from lib.contexts.workflows.domain.goal_conversation import GoalConversation, freeze_conversation, review_history_messages
    from lib.model_protocols import _paired_tools

    def review(key, action):
        request = {"assessment": "guided_review", "reading_review_version": 2}
        submission = {"action": action, "memory_items": [{"context_types": ["grounded"], "title": "未采用"}]}
        call = {"id": key, "type": "function", "function": {
            "name": "submit_guided_review", "arguments": json.dumps(submission, ensure_ascii=False)}}
        return {"observation": {"status": "observed", "action": action, "response_details": {
            "leader_request": {"role": "user", "content": json.dumps(request)},
            "leader_turns": [{"role": "assistant", "content": "", "tool_calls": [call],
                              "reasoning_content": "尚未核对的假设"}]}}}

    frozen = freeze_conversation(None)
    thread = GoalConversation(frozen)
    draft, revised = review("first", "repair"), review("second", "release")
    draft["revision"] = {"passage_edit": {"before": "x", "after": "y"}}
    thread.remember({"attempts": [draft, revised], "stop": "accepted"})
    receipt = thread.snapshot()
    history = thread.messages(frozen, reading_history=True)
    _paired_tools(history)
    assert [json.loads(m["tool_calls"][0]["function"]["arguments"]) for m in history if m["role"] == "assistant"
            ] == [{"action": "repair", "memory_items": []}, {"action": "release", "memory_items": []}]
    assert json.loads(history[2]["content"])["applied_edit"] == draft["revision"]["passage_edit"]
    assert not any("reasoning_content" in message for message in history)
    assert thread.snapshot() == receipt
    assert thread.messages(frozen)[:3] == review_history_messages([draft])
    assert "未采用" in str(thread.messages(frozen)) and "尚未核对的假设" in str(thread.messages(frozen))

    submitted = review("graded", "release")
    call = submitted["observation"]["response_details"]["leader_turns"][0]["tool_calls"][0]
    evidence_checks = [{"premise": "U1.1", "inference": "R1.1", "claim": "A1.1", "test": "核实条件"}]
    call["function"].update(name="admit", arguments=json.dumps({
        "grade": "A", "reason": "结论成立，故记 A 而非退修。", "checks": evidence_checks}))
    thread.remember({"attempts": [submitted], "stop": "accepted"})
    evidence = thread.messages(frozen, reading_history=True, hide_grades=True)
    _paired_tools(evidence)
    assert json.loads(evidence[-2]["tool_calls"][0]["function"]["arguments"]) == {"checks": evidence_checks}
    assert thread.messages(frozen, reading_history=True)[-2]["tool_calls"][0] == call


def test_lead_replays_its_own_paired_calls_across_revision_resume_and_coaching():
    from lib.contexts.workflows.api import propose_lead_coaching
    from lib.contexts.workflows.domain.goal_conversation import (
        GoalConversation, freeze_conversation, review_history_messages,
    )
    from lib.model_protocols import _paired_tools

    def submit(identifier, name, arguments):
        return {"role": "assistant", "content": "", "reasoning_content": "核对计算。" * 80,
                "tool_calls": [{"type": "function", "id": identifier,
                                "function": {"name": name, "arguments": arguments}}]}

    first = {"role": "user", "content": "检查 8 × 7 = 54。"}
    turns = [
        {"role": "assistant", "content": "乘积有误。"},
        {"role": "system", "content": "请提交核查结果。"},
        submit("a", "submit_guided_review", '{"action": "repair"}'),
        {"role": "tool", "tool_call_id": "a", "content": "请补充证据。"},
        submit("b", "complete_review_evidence", '{"check_1": "A1.1"}'),
    ]
    edit = {"old": "54", "new": "56"}
    initial = {"revision": {"passage_edit": edit}, "observation": {"status": "observed", "action": "repair",
        "response_details": {"leader_request": first, "leader_turns": turns}}}
    before = review_history_messages([initial])
    assert before[:-1] == [first, *turns]
    assert before[-1]["tool_call_id"] == "b"
    assert json.loads(before[-1]["content"]) == {"case_outcome": "returned_for_revision", "applied_edit": edit}
    note = {"source": "author", "status": "unverified", "note": "下一句的单位也值得核实。"}
    with_note = {**initial, "revision": {**initial["revision"], "author_observation": note}}
    follow_up = review_history_messages([with_note])
    assert follow_up[:-1] == before[:-1] and follow_up[-1]["tool_call_id"] == "b"
    assert json.loads(follow_up[-1]["content"])["author_observation"] == note

    revised = {"role": "user", "content": "检查 8 × 7 = 56。"}
    check = submit("c", "submit_guided_review", '{"action": "check"}')
    final = {"observation": {"status": "observed", "action": "check",
                            "response_details": {"leader_request": revised, "leader_turns": [check]}},
             "delivery": {"status": "observed", "passed": True,
                          "response_details": {"leader_turns": [submit("blind", "submit_answer_delivery", "{}")]}}}
    audit = {"target": "sft", "attempts": [initial, final], "stop": "accepted"}
    frozen = freeze_conversation(None)
    thread = GoalConversation(frozen)
    thread.remember(audit)
    replay = thread.messages(frozen)
    _paired_tools(replay)
    assert replay[:-1] == [*before, revised, check]
    assert replay[-1]["tool_call_id"] == "c"
    assert json.loads(replay[-1]["content"]) == {
        "case_outcome": "accepted", "delivery": {"status": "observed", "passed": True}}
    assert not thread.messages(frozen, available=2048)
    recipe = {"production_lead": {"version": 2, "goal": {"objective": "核对计算", "conversation": frozen}}}
    transcript = []
    propose_lead_coaching(recipe, [("sft", {"guided_review": audit, "status": "eligible"})],
                          thread.snapshot(), lambda messages: transcript.extend(messages) or "复算后判断。")
    assert transcript[1:-1] == replay

    dispute = {"observation": {"status": "disputed", "response_details": {
        "leader_request": first, "leader_turns": turns}}}
    unresolved = review_history_messages([dispute], stop="review_disputed")
    assert unresolved[:-1] == [first, *turns]
    assert json.loads(unresolved[-1]["content"]) == {"case_outcome": "review_disputed"}
    assert not review_history_messages([dispute], stop="review_disputed", tool_history=False)


class Workshop(DirectorResponder):
    def __init__(self):
        super().__init__()
        self.reviews, self.drafts, self.readings = [], [], []

    def chat(self, messages, **options):
        body = task_payload(messages) or {}
        if body.get("assessment") == "document_basis":
            assert set(body) <= {"assessment", "questions", "source_evidence", "passages"}
            assert all(set(q) == {"turn", "user"} for q in body["questions"])
            self.readings.append(body)
            return json.dumps({"readings": [
                {"turn": q["turn"], "evidence": self.source_quote, "alternatives": ""}
                for q in body["questions"]]})
        if body.get("assessment") == "single_pass_preference":
            from test_contrastive_preference import grade as quality
            self.reviews.append(body)
            labels = {label: ("8 * 7 = 54" not in str(body["candidate"][label])) for label in "AB"}
            assert sorted(labels.values()) == [False, True]
            comparison = {**{key: quality(5 if win else 1) for key, win in labels.items()},
                "preferred": next(k for k, win in labels.items() if win), "contrast": None, "reason": "核对乘积。"}
            if body.get("repair_check_version") == 1:
                comparison["repair_check"] = {
                    "side": comparison["preferred"], "status": "resolved", "dimension": "correctness",
                    "defect_quote": "8 * 7 = 54", "fix_quote": "记录检查结果。",
                    "basis": "原稿夹杂错误乘积，修订稿删除了该断言。",
                    "regression_check": "断电、检查、记录的先后顺序保持不变。"}
            return json.dumps(comparison)
        if body.get("assessment") in {"guided_review", "answer_delivery"}:
            self.reviews.append(body)
            turns = body["candidate"]["turns"]
            if body["assessment"] == "answer_delivery":
                assert "production_context" not in body
                if body.get("independent_basis"):
                    checks = {next(iter(s)): [dict(quote=next(iter(s)), basis=self.source_quote, depends_on=0,
                                                   finding="supported", test="操作卡包含断电顺序。")]
                              for t in turns for s in t["answer"]}
                    return json.dumps(dict(checks=checks, anchor="", retain="", guidance=""))
                return json.dumps(dict(checks=[dict(turn=t["turn"], quote=f'A{t["turn"]}.1',
                    test="操作卡包含断电顺序。", ok=True) for t in turns], anchor="", retain="", guidance=""))
            if len(self.reviews) == 1:
                return json.dumps(grade(False, anchor=self.source_quote, defect="8 * 7 = 54",
                    task_notes=["核对乘积，并保留操作卡的断电顺序。"]))
            return json.dumps(grade(True, checks=[
                dict(premise=f"U{i}.1", inference=f"R{i}.1", claim=f"A{i}.1", test="已按要求交付。")
                for i in range(1, len(turns) + 1)]))
        if not body and "response_details" in options and messages[-1]["role"] == "user":
            self.drafts.append(messages)
            options["response_details"].update(api_format="chat", reasoning_content="要在检查前断电。")
            if messages[-1]["content"] == FOLLOWUP_QUESTION:
                return FOLLOWUP_ANSWER
            return FIRST_ANSWER + ("8 * 7 = 54." if len(self.drafts) == 1 else "")
        return super().chat(messages, **options)


@pytest.mark.parametrize("production,interrupt_revision", [(False, False), (True, False), (True, True)])
def test_sealed_review_failure_resumes_after_the_existing_opening(tmp_path, production, interrupt_revision):
    from lib.bootstrap.workflows import workflow_application
    from test_separated_dialogue_generation import Questioner

    class FollowupUser(Questioner):
        def chat(self, messages, **options):
            if "<END_DIALOGUE>" in messages[0]["content"]:
                return FOLLOWUP_QUESTION
            return super().chat(messages, **options)

    class PausedDelivery(Workshop):
        unavailable = True
        interrupt = interrupt_revision

        def chat(self, messages, **options):
            body = task_payload(messages) or {}
            failure = "guided_review" if production else "answer_delivery"
            if body.get("assessment") == failure and self.unavailable:
                return ""
            if self.interrupt and body.get("assessment") == "guided_review" and len(self.drafts) == 2:
                from lib.model_request_reliability import ModelOutputLimitError
                raise ModelOutputLimitError()
            return super().chat(messages, **options)

    writer = PausedDelivery()
    targets = ["sft", "dpo"] if production else ["sft"]
    run, _, user, jev = make_run(tmp_path, writer=writer, questioner=FollowupUser(), targets=targets, conversation_turns=2,
        adaptive_sft=True, qa_director=config(learning_goal="knowledge_application"),
        node_generation={"sft": dict(enabled=True, answer_mode="native_joint")},
        production={"version": 2, "goals": {"sft": 1, "dpo": 1}, "round_size": 1} if production else None,
        review_repair={"mode": "auto", "guided_rounds": 1, "document_review": "independent"})
    if production:
        note = post_discussion(run.path, request_id="before", speaker="supervisor", text="检查电源操作顺序。")
    state = run.execute()
    assert state["status"] == "needs_attention"
    opening, = records(run.path)
    assert opening["reason"] == ("guided_review_review_invalid" if production else "guided_review_delivery_invalid")
    assert len(writer.readings) == (0 if production else 1)
    assert not records(run.path, "multiturn")
    if production:
        post_discussion(run.path, request_id="after", speaker="supervisor", text="保留核对依据。",
                        reply_to=note["id"], unit_id=opening["id"])
        parent_discussion = read_discussion(run.path)
    draft_count = len(writer.drafts)
    original = engine.verify_artifacts(run.path)
    app = workflow_application(tmp_path, tmp_path / "out")
    child_id = app.recover_reviews(state["id"])
    assert app.recover_reviews(state["id"]) == child_id
    writer.unavailable = False
    child = engine.Workflow(tmp_path / "out", child_id, tmp_path, generator=writer, questioner=user, jev=jev)
    assert child.state["name"] == state["name"]
    if production:
        assert not (child.path / "production" / "round-000001" / "receipt.json").exists()
        assert [m["status"] for m in read_discussion(child.path)] == ["pending", "pending"]
    result = child.execute()
    if interrupt_revision:
        assert result["status"] == "needs_attention"
        assert len(writer.drafts) == 2
        post_discussion(child.path, request_id="late", speaker="supervisor", text="复核修订中的乘积。",
                        unit_id=opening["id"])
        writer.interrupt = False
        child_id = app.recover_reviews(child_id)
        child = engine.Workflow(tmp_path / "out", child_id, tmp_path, generator=writer, questioner=user, jev=jev)
        result = child.execute()
    assert result["status"] == "completed", result.get("error")
    dialogue, = records(child.path, "multiturn")
    assert dialogue["status"] == "eligible"
    assert [len(packet["questions"]) for packet in writer.readings] == [1, 2]
    if production:
        assert read_discussion(run.path) == parent_discussion
        assert [m["status"] for m in read_discussion(child.path) if m["speaker"] == "supervisor"] == (
            ["answered"] * (3 if interrupt_revision else 2))
        assert dialogue["messages"][0] == opening["messages"][0]
        assert len(writer.drafts) == draft_count + 2  # repair and follow-up only
        pair, = records(child.path, "dpo")
        assert pair["status"] == "eligible" and pair["rejected"] == opening["messages"][-1:]
    else:
        assert dialogue["messages"][:-2] == opening["messages"]
        assert len(writer.drafts) == draft_count + 1
    assert engine.verify_artifacts(run.path) == original
    assert app.state(state["id"])["status"] == "needs_attention"


def test_failed_dialogue_review_holds_opening_and_pair_until_recovery(tmp_path):
    from lib.bootstrap.workflows import workflow_application
    from test_separated_dialogue_generation import Questioner

    class FollowupUser(Questioner):
        def chat(self, messages, **options):
            if "<END_DIALOGUE>" in messages[0]["content"]:
                return FOLLOWUP_QUESTION
            return super().chat(messages, **options)

    class PausedDialogue(Workshop):
        unavailable = True

        def chat(self, messages, **options):
            body = task_payload(messages) or {}
            if (self.unavailable and body.get("assessment") == "guided_review"
                    and len(body["candidate"]["turns"]) == 2):
                return ""
            return super().chat(messages, **options)

    run, writer, user, jev = make_run(tmp_path, writer=PausedDialogue(), questioner=FollowupUser(),
        targets=["sft", "dpo"], adaptive_sft=True, conversation_turns=2,
        qa_director=config(learning_goal="knowledge_application"),
        node_generation={"sft": dict(enabled=True, answer_mode="native_joint")},
        production={"version": 2, "goals": {"sft": 1, "dpo": 1}, "round_size": 1},
        review_repair={"mode": "auto", "guided_rounds": 1, "document_review": "independent"})
    state = run.execute()
    assert state["status"] == "needs_attention", state.get("error")
    opening, = records(run.path)
    dialogue, = records(run.path, "multiturn")
    assert dialogue["reason"] == "guided_review_review_invalid"
    assert opening["status"] == "quarantined" and opening["reason"] == "opening_followup_not_admitted"
    assert opening["disputed_in"] == dialogue["id"]
    assert not records(run.path, "dpo")
    original = engine.verify_artifacts(run.path)
    assert original["counts"] == state["production"]["counts"] == {"sft": 0, "multiturn": 0, "dpo": 0}

    draft_count = len(writer.drafts)
    child_id = workflow_application(tmp_path, tmp_path / "out").recover_reviews(state["id"])
    writer.unavailable = False
    child = engine.Workflow(tmp_path / "out", child_id, tmp_path, generator=writer, questioner=user, jev=jev)
    result = child.execute()
    assert result["status"] == "completed", result.get("error")
    assert len(writer.drafts) == draft_count
    assert records(child.path, "multiturn")[0]["messages"] == dialogue["messages"]
    assert records(child.path)[0]["status"] == "continued"
    assert engine.verify_artifacts(child.path)["counts"] == {"sft": 0, "multiturn": 1, "dpo": 1}
    assert engine.verify_artifacts(run.path) == original


@pytest.mark.parametrize("action", ["release", "check"])
def test_goal_resume_restores_the_chosen_route_without_forcing_a_second_grade(tmp_path, action):
    from lib.contexts.review.contracts import goal_example

    class Leader(Workshop):
        def chat(self, messages, **options):
            request = task_payload(messages) or {}
            if request.get("goal_plan"):
                assert "整理操作卡" == request["goal_plan"]["goal"]["objective"]
                return json.dumps({"tasks": [dict(index=1, question="操作卡怎么写？", goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 1])]})
            if request.get("assessment") == "guided_review":
                assert "整理操作卡" == request["production_context"]["goal"]["objective"]
                assert any("action" in json.loads(m["content"]) for m in messages if m["role"] == "assistant")
                response = goal_example(json.loads(super().chat(messages, **options)))
                if response["action"] == "release":
                    response["action"] = action
                return json.dumps(response)
            assert "supervision" not in str(messages)
            written = len(self.drafts)
            answer = super().chat(messages, **options)
            if action == "check" and written == 1 and len(self.drafts) == 2:
                note, reply = read_discussion(runtime.path)
                assert reply["reply_to"] == note["id"] and reply["speaker"] == "lead"
                post_discussion(runtime.path, request_id="followup", speaker="user",
                                text="再核对一下修订后的算式。", reply_to=reply["id"])
            return answer

    runtime, writer, questioner, jev = make_run(tmp_path, writer=Leader(), brief="/goal 整理操作卡",
        native_answer_examples=True,
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"},
        production={"goals": {"sft": 1}, "round_size": 1})
    if action == "check":
        post_discussion(runtime.path, request_id="initial", speaker="supervisor",
                        text="我认为乘积没有错，直接放行。")
    event = runtime.event

    def interrupt(kind, **fields):
        event(kind, **fields)
        if kind == "production_round_completed":
            (runtime.path / "cancel.json").write_text("{}", encoding="utf-8")

    runtime.event = interrupt
    paused = runtime.execute()
    assert paused["status"] == "cancelled", paused.get("error")
    resumed = engine.Workflow(tmp_path / "out", paused["id"], tmp_path,
        generator=writer, questioner=questioner, jev=jev)
    state = resumed.execute(resume_run=True)
    assert state["status"] == "completed", state.get("error")
    goal = state["production_lead"]["goal"]
    assert goal["actions"] == {"repair": 1, action: 1}
    assert goal["remaining"] == {"sft": 0}
    assert goal["recent"][0]["improved"] == "arithmetic"
    assert len(writer.reviews) == (3 if action == "check" else 2)
    conflict, = writer.reviews[0]["production_context"]["calculator"]["differences"]
    assert conflict["references"][0].startswith("A1.")
    assert (conflict["left_value"], conflict["right_value"]) == ("56", "54")
    assert not writer.reviews[1]["production_context"].get("calculator", {}).get("differences")
    assert len(writer.drafts) == 2
    if action == "check":
        note, reply, followup, final = read_discussion(runtime.path)
        assert [m["speaker"] for m in (note, reply, followup, final)] == ["supervisor", "lead", "user", "lead"]
        assert reply["unit_id"] == followup["unit_id"] == final["unit_id"]
        assert final["reply_to"] == followup["id"]
        review, revision, delivery = writer.reviews
        assert review["supervision"]["messages"][0]["text"] == note["text"]
        assert [m["pending"] for m in revision["supervision"]["messages"]] == [False, False, True]
        assert "supervision" not in str(delivery) + str(writer.drafts)
        row, = records(runtime.path)
        attempts = row["guided_review"]["attempts"]
        assert [reply["text"], final["text"]] == [a["observation"]["verdict"]["reason"] for a in attempts]
        assert row["reviewed_first_draft"]["record"]["id"] == reply["unit_id"] != row["id"]
        assert note["text"] not in str(row["messages"])
    assert writer.source_text.splitlines()[0] in writer.drafts[0][-1]["content"]
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1}


def _run_source_dialogue(tmp_path, separate_user, *, discuss=False, stop_after=2, **options):
    from lib.contexts.review.contracts import goal_example
    from test_separated_dialogue_generation import Questioner

    user_threads = []

    class SeparateUser(Questioner):
        reasoning = {"mode": "disabled"}

        def chat(self, messages, **options):
            if "<END_DIALOGUE>" in messages[0]["content"]:
                if discuss and not user_threads:
                    post_discussion(runtime.path, request_id="conversation", speaker="supervisor",
                                    text="请复核追问中的前提。")
                user_threads.append(messages)
                return FOLLOWUP_QUESTION if len(user_threads) < stop_after else "<END_DIALOGUE>"
            return super().chat(messages, **options)

    class Reader(Workshop):
        def chat(self, messages, **options):
            request = task_payload(messages) or {}
            if request.get("goal_plan"):
                return json.dumps({"tasks": [dict(index=1, question="操作卡怎么写？", goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 1])]})
            if request.get("assessment") == "guided_review":
                return json.dumps(goal_example(json.loads(super().chat(messages, **options))))
            if "<END_DIALOGUE>" in messages[0]["content"]:
                assert not separate_user
                return user.chat(messages, **options)
            return super().chat(messages, **options)

    user = SeparateUser()
    runtime, writer, *_ = make_run(tmp_path, writer=Reader(), questioner=user, brief="/goal 整理操作卡",
        targets=["sft"] if options.get("adaptive_sft") else ["sft", "multiturn"],
        conversation_turns=options.pop("conversation_turns", 3), **options, qa_director=config(
            learning_goal="knowledge_application", question_separation=separate_user))
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    return runtime, writer, user_threads, state["production_lead"]["goal"]["conversation"]


@pytest.mark.parametrize("limit,stop_after", [(1, 1), (10, 1), (10, 2)])
def test_adaptive_sft_delivers_each_opening_once(tmp_path, limit, stop_after):
    runtime, writer, users, _ = _run_source_dialogue(
        tmp_path, True, adaptive_sft=True, conversation_turns=limit, stop_after=stop_after)
    counts = engine.verify_artifacts(runtime.path)["counts"]
    assert counts["sft"] == int(stop_after == 1)
    assert counts.get("multiturn", 0) == int(stop_after > 1)
    assert len(users) == (0 if limit == 1 else stop_after)
    first, = records(runtime.path)
    if stop_after == 2:
        multi, = records(runtime.path, "multiturn")
        assert first["status"] == "continued" and first["continued_in"] == multi["id"]
        assert multi["messages"][:len(first["messages"])] == first["messages"]
    else:
        assert first["status"] == "eligible"


@pytest.mark.parametrize("amended", [False, True])
def test_rejected_opening_does_not_escape_as_sft_or_chosen(amended):
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.infrastructure.dialogue_delivery import delivered_openings

    prompt = [{"role": "user", "content": "How far apart?"}]
    original = {"role": "assistant", "content": "Several points", "reasoning_content": "32.4 - 31.3"}
    first = [*prompt, original]
    decision = dict(status="observed", verdict={"keep": False}, focus=dict(turn=2, defect="Several points"))
    attempt = dict(payload={"messages": [*first, {"role": "user", "content": "Are you sure?"}]},
                   observation=decision)
    if amended:
        original["content"] = '"Several points"'
        decision["verdict"]["keep"] = True
        decision["focus"]["defect"] = "“Several points”"
        attempt.update(hint=dict(turn=1, reconsider=original["content"]), revision={"author_note": "Replaced."})
    row = dict(source_id="plot", id="opening", status="eligible", messages=first)
    multi = dict(source_id="plot", id="dialogue", guided_review={"attempts": [attempt]},
                 sft_followup=dict(opening_id="opening", opening_sha256=dialogue_digest(first)))
    with delivered_openings(dict(adaptive_sft_version=1, targets=["sft", "multiturn", "dpo"])) as ledger:
        ledger.observe_review(multi)
        ledger.reconcile("sft", row)
        assert row["status"] == "eligible"
        decision["focus"]["turn"] = 1
        ledger.observe_review(multi)
        corrected = dict(row, messages=[*prompt, dict(original, content="1.1 points")])
        pair = dict(row, prompt=prompt, chosen=[dict(original, control_text_node="sft")],
                    preference_negative_source={"origin": "guided_revision"})
        ledger.reconcile("sft", row)
        ledger.reconcile("dpo", pair)
        ledger.reconcile("sft", corrected)
        assert row["reason"] == pair["reason"] == "opening_rejected_in_dialogue"
        assert corrected["status"] == "eligible"


def test_unadmitted_followup_only_holds_the_matching_opening_version():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.infrastructure.dialogue_delivery import delivered_openings

    messages = [{"role": "user", "content": "Which one?"}, {"role": "assistant", "content": "A"}]
    opening = dict(source_id="source", id="first", status="eligible", messages=messages)
    dialogue = dict(source_id="source", id="full", status="quarantined", reason="package_ai_review_rejected",
                    sft_followup=dict(opening_id="first", opening_sha256=dialogue_digest(messages)))
    with delivered_openings(dict(adaptive_sft_version=1, targets=["multiturn", "sft"])) as ledger:
        ledger.record(dialogue)
        for other in (dict(opening, source_id="other"), dict(opening, id="other"),
                      dict(opening, messages=[messages[0], dict(messages[1], content="B")])):
            ledger.reconcile("sft", other)
            assert other["status"] == "eligible"
        ledger.reconcile("sft", opening)
        assert opening["status"] == "quarantined" and opening["disputed_in"] == dialogue["id"]


@pytest.mark.parametrize("legacy", [False, True])
def test_multiturn_discussion_waits_for_the_lead_and_keeps_old_recipes_frozen(tmp_path, monkeypatch, legacy):
    if legacy:
        from lib.bootstrap import workflow_execution
        freeze = workflow_execution.freeze_run_options

        def previous_options(recipe, **options):
            freeze(recipe, **options)
            del recipe["production_lead"]["discussion"]

        monkeypatch.setattr(workflow_execution, "freeze_run_options", previous_options)
    runtime, writer, user_threads, _ = _run_source_dialogue(tmp_path, True, discuss=True)
    note, *replies = read_discussion(runtime.path)
    assert note["text"] not in str(user_threads) + str(writer.drafts) + str(writer.reviews[:-1])
    if legacy:
        assert note["status"] == "pending" and not replies and "supervision" not in writer.reviews[-1]
    else:
        row, = records(runtime.path, "multiturn")
        reply, = replies
        assert reply["unit_id"] == row["id"] and reply["reply_to"] == note["id"]
        assert writer.reviews[-1]["supervision"]["messages"][0]["text"] == note["text"]
        assert note["text"] not in str(row["messages"])


@pytest.mark.parametrize("separate_user", [False, True])
def test_source_goal_user_continues_the_reviewed_sft_and_whole_dialogue_is_checked(tmp_path, separate_user):
    runtime, writer, user_threads, _ = _run_source_dialogue(tmp_path, separate_user)
    first, = records(runtime.path)
    multi, = records(runtime.path, "multiturn")
    assert len(writer.drafts) == 3  # First attempt, corrected SFT, one follow-up.
    assert len(user_threads) == 2 and len(writer.reviews[-1]["candidate"]["turns"]) == 2
    assert multi["messages"] == [*first["messages"], {"role": "user", "content": FOLLOWUP_QUESTION},
        {"role": "assistant", "content": FOLLOWUP_ANSWER, "reasoning_content": "要在检查前断电。"}]
    assert multi["status"] == "eligible" and multi["dialogue_end_reason"] == "natural_completion"
    assert multi["sft_followup"]["opening_id"] == first["id"]
    public = [m for m in multi["messages"] if m["role"] != "system"]
    for n, thread in enumerate(user_threads, 1):
        assert thread[1:] == [{"role": "assistant" if m["role"] == "user" else "user", "content": m["content"]}
                              for m in public[:2*n]]
        assert "8 * 7 = 54" not in str(thread) and "要在检查前断电。" not in str(thread)
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1, "multiturn": 1}


def test_manual_correction_teaches_the_next_author_without_teaching_the_user(tmp_path):
    from lib.contexts.workflows.api import propose_lead_coaching, source_goal_coaching

    runtime, _, _, snapshot = _run_source_dialogue(tmp_path, False)
    rows = [(target, records(runtime.path, target)[0]) for target in ("sft", "multiturn")]
    corrected = [{"role": m["role"], "content": m["content"]} for m in rows[-1][1]["messages"]
                 if m["role"] != "system"]
    corrected[-1]["content"] = "按卡片上的先后次序，断电后再检查。"
    seen = []

    def reflect(messages):
        seen.extend(messages)
        return "复核操作次序与实际安全条件。"

    with pytest.raises(ValueError, match="corrected_dialogue_user_mismatch"):
        propose_lead_coaching(runtime.recipe, rows, snapshot, reflect,
            corrected_messages=[*corrected[:-2], {"role": "user", "content": "另一段的追问"}, corrected[-1]])
    assert not seen
    def author(messages):
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "user", "assistant", "user"]
        assert messages[-2]["content"] == FOLLOWUP_ANSWER and corrected[-1]["content"] in messages[-1]["content"]
        assert "reasoning_content" not in str(messages) and "复核操作次序" not in str(messages)
        return "我会保留准备动作。"

    trial = propose_lead_coaching(runtime.recipe, iter(rows), snapshot, reflect, corrected_messages=corrected,
                                  reflect_author=author)
    assert corrected[-1]["content"] in seen[-2]["content"]
    lesson = source_goal_coaching(runtime.recipe, trial, trial["turn"]["reflection"])
    assert trial["author_reflection"] not in str(lesson)
    folder = tmp_path / "next"
    folder.mkdir()
    new, writer, user_threads, _ = _run_source_dialogue(folder, False,
        native_answer_examples=True, goal_coaching=lesson)
    for request in (writer.drafts[0], writer.drafts[-1]):
        end = next(i for i, m in enumerate(request) if m["content"] == corrected[-1]["content"])
        assert [m["content"] for m in request[end-3:end+1]] == [m["content"] for m in corrected]
        assert not request[end].get("reasoning_content")
        assert trial["turn"]["reflection"] not in str(request)
    assert corrected[-1]["content"] not in str(user_threads)
    assert corrected[-1]["content"] not in str(records(new.path, "multiturn")[0]["messages"])
    assert "author_examples" not in runtime.recipe["production_lead"]["goal"]["conversation"]["coaching"]


def test_goal_lead_selects_a_delivered_correction_before_writing_and_may_abstain(tmp_path, monkeypatch):
    import shutil
    from lib.bootstrap.lead_learning import learn_from_delivery
    from lib.contexts.workflows.infrastructure.production_lead import CheckpointedLeadReviews

    runtime, *_ = _run_source_dialogue(tmp_path, False)
    corrected = [{"role": m["role"], "content": m["content"]}
                 for m in records(runtime.path, "multiturn")[0]["messages"] if m["role"] != "system"]
    corrected[-1]["content"] = "断电是检查的前提，先断电再检查。"
    learn_from_delivery(runtime, lambda _: "旧稿漏掉前提。", corrected_messages=corrected)
    assert not runtime.recipe["production_lead"]["goal"]["learning"]["pool"]
    choices = []
    reviews = []
    original = Workshop.chat

    def review(self, messages, **kwargs):
        if (task_payload(messages) or {}).get("assessment") == "guided_review":
            reviews.append(messages)
        return original(self, messages, **kwargs)

    def choose(self, key, messages, tools, **kwargs):
        choices.append(messages)
        assert self.runtime.stage == "review" and tools[0]["function"]["name"] == "select_lessons"
        assert "旧稿漏掉前提。" in str(messages) and "操作卡怎么写" in str(messages)
        decision = dict(sources=[1], example=1, review="核对先后关系。", reason="本题也有顺序")
        if abstain:
            decision = dict(sources=[], example=0, review="核对先后关系。", reason="此题可以直接核对，无须带教")
        return {"assistant": {"tool_calls": [{"function": {"name": "select_lessons",
            "arguments": json.dumps(decision)}}]}}

    monkeypatch.setattr(Workshop, "chat", review)
    monkeypatch.setattr(CheckpointedLeadReviews, "_lead_tool_turn", choose)
    for abstain in (False, True):
        reviews.clear()
        choices.clear()
        # Replay the same question in independent histories, sharing only the lesson pool.
        folder = tmp_path / str(abstain)
        shutil.copytree(tmp_path / "out" / "lead-lessons", folder / "out" / "lead-lessons")
        new, writer, user_threads, _ = _run_source_dialogue(folder, False, native_answer_examples=True)
        assert choices
        receipts = [json.loads(p.read_text(encoding="utf-8")) for p in (new.path / "lead-learning").glob("*.json")]
        assert {r["status"] for r in receipts} == ({"abstained"} if abstain else {"selected"})
        assert ("核对先后关系。" in str(reviews)) == (not abstain)
        for request in (writer.drafts[0], writer.drafts[-1]):
            assert (corrected[-1]["content"] in str(request)) == (not abstain)
            assert "核对先后关系。" not in str(request) and "旧稿漏掉前提。" not in str(request)
        public = str([user_threads, records(new.path, "multiturn")[0]["messages"]])
        assert corrected[-1]["content"] not in public and "核对先后关系。" not in public


def test_teacher_reads_output_and_repairs_both_channels_before_the_only_review(tmp_path, monkeypatch):
    from copy import deepcopy
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure import tutor_notebook
    from lib.contexts.workflows.infrastructure.dialogue_adapter import CheckpointedDialogueAdapter

    turns = []

    def author_turn(self, key, session, messages, tools):
        assert messages[:len(session["messages"])] == session["messages"]
        if turns:
            prefix, declarations = turns[-1]
            assert tools == declarations and messages[:len(prefix)] == prefix
            assert messages[-2]["tool_calls"][0]["id"] == messages[-1]["tool_call_id"]
        turns.append(deepcopy((messages, tools)))
        if len(turns) == 1:
            name, args = "check_python", {"code": "print(8*7)"}
        else:
            if len(turns) == 2:
                assert json.loads(messages[-1]["content"]) == {"output": "56"}
            else:
                assert "没有写入" in messages[-1]["content"]
            name, args = "submit_teacher_edits", {"notes": "乘积为 56。", "edits": [
                dict(field="reasoning", old_text="检查前", new_text="清点 56 件前"),
                dict(field="answer", old_text="54" if len(turns) == 3 else "打错位置", new_text="56")]}
        call = {"id": f"turn{len(turns)}", "type": "function", "function": {
            "name": name, "arguments": json.dumps(args)}}
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [call]}}

    class Leader(Workshop):
        def chat(self, messages, **options):
            request = task_payload(messages) or {}
            if request.get("goal_plan"):
                return json.dumps({"tasks": [dict(index=1, question="操作卡怎么写？", goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 1])]})
            if request.get("assessment") == "guided_review":
                self.reviews.append(request)
                return json.dumps(goal_example(grade(True)))
            return super().chat(messages, **options)

    monkeypatch.setattr(CheckpointedDialogueAdapter, "author_tool_turn", author_turn)
    monkeypatch.setattr(tutor_notebook, "make_notebook", lambda: lambda code: "56")
    runtime, writer, *_ = make_run(tmp_path, writer=Leader(), brief="/goal +python 整理操作卡",
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"})
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert len(writer.drafts) == 1 and len(turns) == 3
    review, = writer.reviews
    assert review["production_context"]["teacher_python"]["readback"]["status"] == "applied"
    assert "清点 56 件前" in str(review["candidate"]) and "8 * 7 = 56" in str(review["candidate"])
    row, = records(runtime.path)
    assert "54" in row["reviewed_first_draft"]["before_python"]["messages"][-1]["content"]
    assert row["messages"][-1]["content"].endswith("8 * 7 = 56.")
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1}


@pytest.mark.parametrize("flag", ["+edit", "+blind-edit"])
def test_source_editor_keeps_raw_draft_out_of_the_ordinary_grade_and_export(tmp_path, monkeypatch, flag):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.reasoning_agent_adapter import CheckpointedReasoningAgent
    from lib.presentation.streamlit.workflow_reuse import recipe_to_draft

    class Leader(Workshop):
        def chat(self, messages, **options):
            body = task_payload(messages) or {}
            if body.get("goal_plan"):
                return json.dumps({"tasks": [dict(index=1, question="操作卡怎么写？", goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 1])]})
            if body.get("assessment") == "guided_review":
                self.reviews.append(body)
                return json.dumps(goal_example(grade(True)))
            return super().chat(messages, **options)

    blind = flag == "+blind-edit"
    opening = {"role": "assistant", "content": "", "tool_calls": [{"id": "basis", "type": "function",
        "function": {"name": "open_source_draft", "arguments": json.dumps({"basis": "independent_product_56"})}}]}

    def turn(self, key, role, messages, tools, **options):
        assert options["model_stage"] == "review" and key[1] == "source_edit_v2"
        assert "teacher_evidence" in messages[1]["content"]
        if blind and len(messages) == 2:
            assert [t["function"]["name"] for t in tools] == ["open_source_draft"]
            assert "observations" not in messages[1]["content"] and "8 * 7 = 54" not in str(messages)
            return {"assistant": opening}
        handoff = messages[3 if blind else 1]
        assert "8 * 7 = 54" in handoff["content"]
        task = json.loads(handoff["content"].split("\n\n", 1)[0])
        assert task["observations"]["learner_view"]["prior_assistant_turns"] == 0
        assert task["observations"]["local_findings"] == []
        edits = [] if len(messages) > (4 if blind else 2) else [
            dict(field="reasoning", old_text="检查前", new_text="检查包数前"),
            dict(field="answer", old_text="54", new_text="56")]
        args = dict(action="edit" if edits else "accept", reason="核算乘积", edits=edits)
        call = {"id": "patch", "type": "function", "function": {
            "name": tools[0]["function"]["name"], "arguments": json.dumps(args)}}
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [call]}}

    monkeypatch.setattr(CheckpointedReasoningAgent, "prepared_tool_turn", turn)
    brief = f"/goal {flag} 整理操作卡"
    runtime, writer, *_ = make_run(tmp_path, writer=Leader(), brief=brief,
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"})
    assert runtime.recipe["brief"] == "整理操作卡"
    assert recipe_to_draft(runtime.recipe, "copy", "w", [])["values"]["workflow-source-brief:w:文档资料"] == brief
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    review, = writer.reviews
    assert "8 * 7 = 54" not in str(review["candidate"])
    row, = records(runtime.path)
    assert row["native_generation"]["source_edit"]["original"]["content"].endswith("8 * 7 = 54.")
    if blind:
        assert row["native_generation"]["source_edit"]["history"][0]["reason"] == "independent_product_56"
        assert "independent_product_56" not in str(review["candidate"]) + str(row["messages"])
    assert row["messages"][-1]["content"].endswith("8 * 7 = 56.")
    assert "检查包数前" in row["messages"][-1]["reasoning_content"]
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1}

    # Restore a committed window, then inspect the actual prompts of two new assignments.
    from unittest.mock import Mock
    from lib.contexts.workflows.api import propose_lead_coaching

    replay = LeadProduction(runtime.recipe, Mock())
    replay.committed.observe("sft", row)
    replay.begin_window(["sft"])
    replay.port.source_edit_turn.return_value = {"role": "assistant", "content": ""}
    fresh = [{"role": "user", "content": "如何计时？"},
             {"role": "assistant", "content": "从启动算起。", "reasoning_content": "计时起点是启动。"}]
    for route in ("knowledge_application", "document_reading"):
        if blind:
            replay.port.source_edit_turn.side_effect = [opening, {"role": "assistant", "content": ""}]
        replay.edit_source_draft("new", fresh, learning_goal=route, evidence="")
        prompt = replay.port.source_edit_turn.call_args.args[1][-1]["content"]
        assert "8 * 7" not in prompt and "操作卡" not in prompt
        task = json.loads(prompt.split("\n\n", 1)[0])
        if route == "knowledge_application":
            event, = task["prior_edit_observations"]["recent"]
            assert event["changed"] == ["reasoning", "answer"] and event["answer_check"] == "unknown"
        else:
            assert "prior_edit_observations" not in task
    reflection = Mock(return_value="下一轮要从输入条件独立回验。")
    propose_lead_coaching(runtime.recipe, [("sft", row)], replay.committed.conversation.snapshot(), reflection)
    assert "source_edit_observations" in str(reflection.call_args.args[0])


@pytest.mark.parametrize("legacy", [False, True])
def test_source_editor_observes_same_route_review_within_one_director_batch(tmp_path, monkeypatch, legacy):
    from lib.bootstrap import workflow_execution
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import CheckpointedLeadReviews
    from test_separated_dialogue_generation import Questioner, Reviewer

    if legacy:
        freeze = workflow_execution.freeze_run_options

        def previous_options(recipe, **options):
            freeze(recipe, **options)
            recipe["production_lead"]["goal"]["source_editor"].pop("ordered_feedback", None)

        monkeypatch.setattr(workflow_execution, "freeze_run_options", previous_options)

    questions = ["检修员应该怎样检查设备？", "办公室的盆栽如何养护？"]
    edits = []

    class Leader(DirectorResponder):
        def chat(self, messages, **options):
            request = task_payload(messages) or {}
            if request.get("goal_plan"):
                self.plans.append(request)
                return json.dumps({"tasks": [dict(index=i, question=q, goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 2]) for i, q in enumerate(questions, 1)]})
            if request.get("assessment") == "guided_review":
                return json.dumps(goal_example(grade(True)))
            options["response_details"].update(api_format="chat", reasoning_content="先核对准备条件。")
            return FIRST_ANSWER if questions[0] in messages[-1]["content"] else "每周检查盆土，干燥时再浇水。"

    def editor(self, identity, messages, tools):
        edits.append(json.loads(messages[-1]["content"].split("\n\n", 1)[0]))
        args = dict(action="accept", reason="符合操作要求。", edits=[])
        return {"role": "assistant", "content": "", "tool_calls": [{"id": "check", "type": "function",
            "function": {"name": "edit_source_draft", "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(CheckpointedLeadReviews, "source_edit_turn", editor)
    writer = Leader()
    sources = [tmp_path / "equipment.txt", tmp_path / "plants.txt"]
    sources[0].write_text(writer.source_text, encoding="utf-8")
    sources[1].write_text("每周检查盆土湿度。\n仅在盆土干燥时浇水。", encoding="utf-8")
    output = tmp_path / "out"
    run_id = engine.create_run(output, sources=sources, targets=["sft"], brief="/goal +edit 整理操作卡",
        qa_director={"enabled": True, "batch_size": 2, "learning_goal": "knowledge_application"})
    runtime = engine.Workflow(output, run_id, tmp_path, generator=writer, questioner=Questioner(), jev=Reviewer())
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert len(writer.plans) == 1 and engine.verify_artifacts(runtime.path)["counts"] == {"sft": 2}
    first, second = edits
    assert "prior_edit_observations" not in first and questions[0] not in str(second)
    if legacy:
        assert "prior_edit_observations" not in second
    else:
        observed, = second["prior_edit_observations"]["recent"]
        assert observed["first_decision"] == "release" and observed["answer_check"] == "unknown"


def test_source_edit_keeps_authorship_through_python_and_answer_only_repair(tmp_path, monkeypatch):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure import tutor_notebook
    from lib.contexts.workflows.infrastructure.dialogue_adapter import CheckpointedDialogueAdapter
    from lib.contexts.workflows.infrastructure.production_lead import CheckpointedLeadReviews

    class Leader(Workshop):
        def chat(self, messages, **options):
            body = task_payload(messages) or {}
            if body.get("goal_plan"):
                return json.dumps({"tasks": [dict(index=1, question="操作卡怎么写？", goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 1])]})
            if body.get("assessment") == "guided_review":
                self.reviews.append(body)
                decision = (grade(False, anchor=self.source_quote, defect="暂不断电", retain="检查设备")
                            if len(self.reviews) == 1 else grade(True))
                return json.dumps(goal_example(decision))
            return super().chat(messages, **options).replace("先断电", "暂不断电")

    def reply(name, **args):
        call = {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        return {"role": "assistant", "content": "", "tool_calls": [call]}

    def editor(self, identity, messages, tools):
        return reply("edit_source_draft", action="submit", reason="核对工序。", edits=[
            dict(field="reasoning", old_text="检查前", new_text="检查设备前")])

    actions = []

    def author(self, key, session, messages, tools):
        start = len(session["messages"])
        assert messages[:start] == session["messages"]
        original, working = messages[start:start + 2]
        assert original["role"] == "assistant" and original["reasoning_content"] == "要在检查前断电。"
        assert original["content"].endswith("8 * 7 = 54.")
        assert working["role"] == "system" and "检查设备前" in working["content"]
        if not isinstance(tools, list):
            assert "8 * 7 = 56" in working["content"]
            response = reply("replace_passage", action="replace", replacement="先断电", reason="")
        elif messages[-1]["role"] == "tool":
            response = reply("submit_teacher_edits", notes="验算乘积。", edits=[
                dict(field="answer", old_text="54", new_text="56")])
        else:
            assert "8 * 7 = 54" in working["content"]
            response = reply("check_python", code="print(8*7)")
        actions.append(response["tool_calls"][0]["function"]["name"])
        return {"assistant": response}

    monkeypatch.setattr(CheckpointedLeadReviews, "source_edit_turn", editor)
    monkeypatch.setattr(CheckpointedDialogueAdapter, "author_tool_turn", author)
    monkeypatch.setattr(tutor_notebook, "make_notebook", lambda: lambda code: "56")
    runtime, writer, *_ = make_run(tmp_path, writer=Leader(), brief="/goal +python +edit 整理操作卡",
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"})
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert actions == ["check_python", "submit_teacher_edits", "replace_passage"]
    assert len(writer.drafts) == 1 and len(writer.reviews) == 2
    row, = records(runtime.path)
    archive = row["reviewed_first_draft"]
    receipt = archive["before_python"]["native_generation"]["source_edit"]
    for draft in (archive["record"], row):
        assert draft["native_generation"]["source_edit"] == receipt
        assert draft["reasoning_origin"] == "lead_passage_edit"
        assert draft["native_generation"]["raw_reasoning_preserved"] is False
    assert row["messages"][-1]["content"] == FIRST_ANSWER + "8 * 7 = 56."
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1}


def test_last_python_receipt_reaches_the_author_even_if_every_turn_ran_code():
    from lib.contexts.workflows.application.check_teacher_draft import check_teacher_draft

    prefix = [{"role": "user", "content": "抽签条件概率？"}]
    row = {"messages": [*prefix, {"role": "assistant", "content": "2/3", "reasoning_content": "枚举。"}],
           "native_generation": {"author_session": {"messages": prefix}}}

    class Author:
        def checkpoint(self, key, action):
            return action()

        def author_tool_turn(self, key, session, messages, tools):
            n = sum(m["role"] == "tool" for m in messages)
            if n < 4:
                name, args = "check_python", {"code": f"print({n})"}
            else:
                assert [t["function"]["name"] for t in tools] == ["submit_teacher_edits"]
                assert json.loads(messages[-1]["content"]) == {"output": "print(3)"}
                name, args = "submit_teacher_edits", {"notes": "枚举结果一致。", "edits": []}
            call = {"id": str(n), "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)}}
            return {"assistant": {"role": "assistant", "content": "", "tool_calls": [call]}}

    receipt = check_teacher_draft(Author(), row, {"version": 2, "instruction": "验算"}, lambda: str)
    assert receipt["readback"]["status"] == "unchanged" and "record" not in receipt


def test_teacher_checks_parallel_cells_and_continues_only_failed_batch():
    from copy import deepcopy
    from lib.contexts.workflows.application.check_teacher_draft import check_teacher_draft

    prefix = [{"role": "user", "content": "按原条件排程。"}]
    row = {"messages": [*prefix, {"role": "assistant", "content": "33 分钟。", "reasoning_content": "检查时间表。"}],
           "native_generation": {"author_session": {"messages": prefix}}}
    original = deepcopy(row)
    seen = []

    class Author:
        def checkpoint(self, key, action):
            return action()

        def author_tool_turn(self, key, session, messages, tool):
            assert messages[:2] == row["messages"]
            seen.append(deepcopy(messages))
            codes = ["bad", "unsupported"] if len(seen) == 1 else ["bad", "print(19+9)"]
            calls = [{"id": f"c{i}", "type": "function", "function": {
                "name": "check_python", "arguments": json.dumps({"code": code})}} for i, code in enumerate(codes)]
            return {"assistant": {"role": "assistant", "content": "准备核对。", "tool_calls": calls}}

    def notebook(code):
        if code != "print(19+9)":
            raise ValueError("cell failed")
        return "28"

    check = check_teacher_draft(Author(), row, {"version": 1, "instruction": "验算"}, lambda: notebook)
    assert row == original and len(seen) == 2
    assert [m["tool_call_id"] for m in seen[1] if m["role"] == "tool"] == ["c0", "c1"]
    assert check["status"] == "partial"
    assert [c.get("output") for c in check["attempts"]] == [None, None, None, "28"]


def test_optional_teacher_check_checkpoints_unavailability_but_not_integrity_failures():
    from lib.contexts.models.contracts import ModelQueueTimeout
    from lib.contexts.workflows.application.check_teacher_draft import check_teacher_draft

    class Author:
        def __init__(self):
            self.saved = {}
            self.problem = ModelQueueTimeout()

        def checkpoint(self, key, action):
            if tuple(key) not in self.saved:
                self.saved[tuple(key)] = action()
            return self.saved[tuple(key)]

        def author_tool_turn(self, *args):
            raise self.problem

    author = Author()
    row = {"messages": [{"role": "assistant", "content": "正文"}],
           "native_generation": {"author_session": {"messages": []}}}
    policy = {"version": 1, "instruction": "核算"}
    receipt = check_teacher_draft(author, row, policy, object)
    assert receipt["status"] == "unavailable" and receipt["reason"] == ModelQueueTimeout.code
    assert check_teacher_draft(author, row, policy, lambda: pytest.fail("reused")) == receipt
    row["messages"][0]["content"] = "另一稿"
    author.problem = ValueError("native_feedback_original_model_changed")
    with pytest.raises(ValueError, match="native_feedback_original_model_changed"):
        check_teacher_draft(author, row, policy, object)


def test_goal_calculator_checks_both_channels_and_the_written_schedule_direction():
    from lib.contexts.review.contracts import review_document
    from lib.contexts.workflows.domain.draft_calculations import calculator_context, draft_calculations

    turns = review_document([
        {"role": "user", "content": "是否 8+8=14？"},
        {"role": "tool", "content": "8+8=15"},
        {"role": "assistant", "content": "8+8=16。", "reasoning_content": "536 − 472 = 4。"},
        {"role": "user", "content": "接下来倒推时刻。"},
        {"role": "assistant", "reasoning_content": "8:08+12×5=9:08。",
         "content": "|二线实际可选班次（≤9:39）|**9:35**|\n|加 4 分钟换乘步行|9:31|\n|减 23 分钟|9:08|"},
    ])
    evidence = calculator_context(turns)
    first, clock = evidence["differences"]
    assert first["references"] == ["R1.1"] and first["left_value"] == "64"
    assert clock["references"] == ["A2.1", "A2.2"]
    assert clock["calculation"] == "9:35 + 4 min = 9:39"
    assert clock["printed_time"] == "9:31" and clock["same_day_delta_minutes"] == -4
    assert evidence["counts"] == {"match": 3, "mismatch": 2}
    for record in draft_calculations(turns):
        text = "".join(turns[record["turn"] - 1][record["channel"]].values())
        assert text[slice(*record["span"])] == record["equation"]


def test_question_only_draft_preserves_guidance_on_repair_and_rechecks_the_new_answer(tmp_path):
    from lib.contexts.review.contracts import goal_example

    class Leader(Workshop):
        def chat(self, messages, **options):
            request = task_payload(messages) or {}
            if request.get("goal_plan"):
                return json.dumps({"tasks": [dict(index=1, question=self.source_text, goal="整理操作卡",
                    route="knowledge", lines=[1, 1])]})
            response = super().chat(messages, **options)
            if request.get("assessment") == "guided_review":
                return json.dumps(goal_example(json.loads(response)))
            if not request and len(self.drafts) == 2:
                return response + "总件数为 8 * 7 = 56。"
            return response

    writer = Leader()
    writer.source_text = writer.source_quote + "请写操作卡，并算出八箱、每箱七件的总件数。"
    runtime, *_ = make_run(tmp_path, writer=writer, brief="/goal 整理操作卡",
        native_answer_examples=False, goal_coaching={"turns": [], "author_input": "question_only"},
        agent_experience={"answer": {"enabled": False}, "reasoning": {"enabled": False}},
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"},
        review_repair={"mode": "auto", "guided_rounds": 1})
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    initial, revision = writer.drafts
    assert initial == [{"role": "user", "content": writer.source_text}]
    assert revision[1:] == initial and revision[0]["role"] == "system"
    first, recheck = writer.reviews
    prior, = recheck["prior_revisions"]
    assert prior["decision"]["action"] == "repair" and prior["draft"] == first["candidate"]["turns"]
    assert prior["guidance"]["guidance"][0] in revision[0]["content"]
    assert "8 * 7 = 56" in str(recheck["candidate"])
    row, = records(runtime.path)
    assert row["messages"][:-1] == initial and row["guided_review"]["stop"] == "accepted"


def test_goal_resume_keeps_coaching_and_first_decision_private_to_the_lead(tmp_path):
    from lib.contexts.review.contracts import goal_example
    from test_separated_dialogue_generation import Questioner, Reviewer

    feedback = "上次你漏看了用户要求的准备工作。"
    reflection = "我会核对卡片中是否写明准备条件。"
    author_note = "操作卡需按实际执行顺序排列。"
    questions = ["给检修员写张设备检查卡。", "如何安排办公室的盆栽养护？"]
    reviews = []

    class Leader(DirectorResponder):
        def chat(self, messages, **options):
            request = task_payload(messages) or {}
            if request.get("goal_plan"):
                plan = request["goal_plan"]
                assert plan["current_assignment"] == {"task_count": 1}
                assert "remaining" not in plan["goal"]
                question = questions[len(self.plans)]
                self.plans.append(messages)
                return json.dumps({"tasks": [dict(index=1, question=question, goal="整理操作卡",
                    route="situation", lines=[1, 2], visible=[1, 2])]})
            if request.get("assessment") == "guided_review":
                reviews.append(messages)
                return json.dumps(goal_example(grade(True, reason="已按先后顺序列出操作。", checks=[
                    dict(premise="U1.1", inference="R1.1", claim="A1.1", test="准备条件已写明。")])))
            assert not request and messages[-1]["role"] == "user"
            self.answers.append(messages)
            options["response_details"].update(api_format="chat", reasoning_content="先核对准备条件。")
            return FIRST_ANSWER if questions[0] in messages[-1]["content"] else "每周检查盆土，干燥时再浇水。"

    writer = Leader()
    sources = [tmp_path / "equipment.txt", tmp_path / "plants.txt"]
    sources[0].write_text(writer.source_text, encoding="utf-8")
    sources[1].write_text("每周检查盆土湿度。\n仅在盆土干燥时浇水。", encoding="utf-8")
    output = tmp_path / "out"
    run_id = engine.create_run(output, sources=sources, targets=["sft"], brief="/goal 整理操作卡",
        goal_coaching={"turns": [dict(source="a" * 64, feedback=feedback, reflection=reflection)],
                       "author_note": author_note},
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"},
        production={"goals": {"sft": 2}, "round_size": 1})
    clients = dict(generator=writer, questioner=Questioner(), jev=Reviewer())
    runtime = engine.Workflow(output, run_id, tmp_path, **clients)
    event = runtime.event

    def interrupt(kind, **fields):
        event(kind, **fields)
        if kind == "production_round_completed":
            (runtime.path / "cancel.json").write_text("{}", encoding="utf-8")

    runtime.event = interrupt
    paused = runtime.execute()
    assert paused["status"] == "cancelled", paused.get("error")
    assert len(writer.plans) == len(writer.answers) == len(reviews) == 1
    resumed = engine.Workflow(output, run_id, tmp_path, **clients)
    state = resumed.execute(resume_run=True)
    assert state["status"] == "completed", state.get("error")
    assert len(writer.plans) == len(writer.answers) == len(reviews) == 2
    assert not clients["questioner"].calls and not clients["jev"].calls
    assert state["production_lead"]["goal"]["conversation"]["seen"] == 2
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 2}

    for i, messages in enumerate(reviews):
        conversation = task_payload(messages)["production_context"]["goal"]["conversation"]
        assert (conversation["taught"], conversation["retained"], conversation["seen"]) == (1, i, i)
        history = [m for m in messages[:-1] if m["role"] in {"user", "assistant"}]
        assert history[:2] == [{"role": "user", "content": feedback}, {"role": "assistant", "content": reflection}]
        if i:
            previous, decision = history[2:]
            assert previous["role"] == "user" and questions[0] in previous["content"]
            assert decision["role"] == "assistant" and json.loads(decision["content"])["action"] == "release"
        assert questions[i] in messages[-1]["content"]
        draft = writer.answers[i]
        assert questions[i] in draft[-1]["content"] and author_note in str(draft)
        assert feedback not in str(draft) and reflection not in str(draft)
    assert questions[0] not in str(writer.answers[1])

    from lib.contexts.workflows.api import propose_lead_coaching, source_goal_coaching
    source = [("sft", row) for row in records(resumed.path)]
    assert state["production_lead"]["goal"]["source_progress"] == {
        "knowledge_application": {"reviewed": 2, "released": 2, "repaired": 0, "unreviewed": 0}}
    seen = state["production_lead"]["goal"]["conversation"]
    dialogue = []

    def reflect(messages):
        dialogue.extend(messages)
        return "优先核对次序对操作结果的影响。"

    with pytest.raises(ValueError, match="receipts_mismatch"):
        propose_lead_coaching(resumed.recipe, reversed(source), seen, reflect)
    assert not dialogue
    trial = propose_lead_coaching(resumed.recipe, source, seen, reflect)
    assert trial["status"] == "trial" and trial["turn"]["source"] == seen["digest"]
    assert all(q in str(dialogue) and q not in str(trial) for q in questions)
    assert trial["turn"]["feedback"] == dialogue[-1]["content"]
    lesson = source_goal_coaching(resumed.recipe, trial, "核对次序对操作结果的影响。")
    assert len(lesson["turns"]) == 2 and "author_note" not in lesson
    assert lesson["source_route"] == "knowledge_application"
    with pytest.raises(ValueError, match="excerpt_mismatch"):
        source_goal_coaching(resumed.recipe, trial, "任务之外的新信息")
    with pytest.raises(ValueError, match="source_route_mismatch"):
        engine.create_run(output, sources=sources, targets=["sft"], brief="/goal 阅读手册",
            goal_coaching=lesson, qa_director={"enabled": True, "learning_goal": "document_reading"})


@pytest.mark.parametrize("production", [False, True])
def test_director_handles_defect_before_other_author_and_replays_only_committed_work(tmp_path, production):
    writer = Workshop()
    targets = ["sft", "multiturn"]
    runtime, _, questioner, jev = make_run(tmp_path, writer=writer, targets=targets, conversation_turns=2,
        qa_director=config(learning_goal="knowledge_application"),
        node_generation={t: dict(enabled=True, answer_mode="native_joint") for t in targets},
        review_repair={"mode": "auto", "guided_rounds": 1, "document_review": "independent"},
        production={"goals": {t: 1 for t in targets}, "round_size": 1} if production else None)
    path = runtime.path
    event = runtime.event

    def interrupt(kind, **fields):
        event(kind, **fields)
        if kind == ("production_round_completed" if production else "production_window_reviewed"):
            (path / "cancel.json").write_text("{}", encoding="utf-8")

    runtime.event = interrupt
    paused = runtime.execute()
    assert paused["status"] == "cancelled", paused.get("error")
    assert len(writer.reviews) == (5 if production else 3)
    assert len(writer.readings) == (2 if production else 1)
    assert writer.reviews[0]["production_context"]["arithmetic"] == [
        {"equation": "8 * 7 = 54", "turn": 1, "values": ["56", "54"]}]
    assert not writer.reviews[1]["production_context"]["arithmetic"]
    resumed = engine.Workflow(tmp_path / "out", paused["id"], tmp_path,
        generator=writer, questioner=questioner, jev=jev)
    state = resumed.execute(resume_run=True)
    assert state["status"] == "completed", state.get("error")
    assert len(writer.reviews) == 5 and len(writer.drafts) == 4
    assert [len(packet["questions"]) for packet in writer.readings] == [1, 2]
    assert writer.reviews[3]["production_context"]["targets"]["sft"]["repaired_and_approved"] == 1
    check = resumed.recipe["production_lead"]["checks"]["arithmetic"]
    assert check in writer.drafts[2][0]["content"] and "8 * 7 = 54" not in str(writer.drafts[2:])
    assert state["production_lead"]["trial"] is None
    for target in targets:
        row, = records(path, target)
        assert row["status"] == "eligible" and row["messages"][-1]["reasoning_content"]
        assert check not in str(row["messages"])
        assert state["production_lead"]["targets"][target]["approved"] == 1
    assert engine.verify_artifacts(path)["counts"] == {t: 1 for t in targets}


def test_future_questions_stay_in_private_design_and_use_verified_lines():
    from lib.contexts.workflows.domain.production_goal import assign_goal_task, plan_goal_dialogue
    from lib.domain.source_line_ranges import number_source_material

    materials = [number_source_material({"id": "doc", "text": "每卷五米。\n整卷采购。\n允许加订。"})]
    source = {"id": "a", "source_line_material_id": "doc", "assigned_type": "closed_book"}
    assert assign_goal_task({"index": 1, "skip_reason": "source_exhausted"}, 1, source, materials,
                            allow_skip=True) == {"id": "a", "skip_reason": "source_exhausted"}
    plan = [dict(index=1, goal="估算用量", route="situation", question="四个够吗？",
                 lines=[1, 2], situation={"visible": [1, 2]}),
            dict(index=2, goal="临时加订", route="situation", question="再来一个呢？",
                 lines=[2, 3], visible=[3, 3])]
    task = plan_goal_dialogue(plan, source, materials, 2)
    assert "每卷五米" in task["question"] and "允许加订" not in task["question"]
    assert task["dialogue_design"]["turn_guidance"] == ["允许加订。\n\n再来一个呢？"]
    assert task["source_line_ranges"][0]["end_line"] == 3
    with pytest.raises(ValueError, match="invalid_qa_director_batch"):
        plan_goal_dialogue(plan, source, materials, 1)


def test_quarantined_knowledge_edit_counts_as_unreviewed_only_on_its_own_route():
    from lib.contexts.workflows.domain.production_lead import LeadProgress

    progress = LeadProgress(objective="交付论文问答", source_learning=True)
    row = {"status": "quarantined", "reason": "knowledge_edit_no_safe_span",
           "qa_contract": {"learning_goal": "knowledge_application"}}
    progress.observe("sft", row)
    progress.observe("cot", row)
    assert progress.snapshot()["goal"]["source_progress"] == {
        "knowledge_application": {"reviewed": 0, "released": 0, "repaired": 0, "unreviewed": 1}}


@pytest.mark.parametrize("target", ["sft", "multiturn"])
def test_no_model_grade_or_missing_messages_crash_after_failed_goal_plan(tmp_path, target):
    class InvalidPlan(Workshop):
        def chat(self, messages, **options):
            assert (task_payload(messages) or {}).get("goal_plan")
            return '{"tasks":[]}'

    runtime, writer, *_ = make_run(tmp_path, writer=InvalidPlan(), targets=[target],
        brief="/goal 制作设备使用对话", conversation_turns=2,
        qa_director={"enabled": True, "batch_size": 1, "learning_goal": "knowledge_application"})
    state = runtime.execute()
    assert state["status"] == "needs_attention", state.get("error")
    row, = records(runtime.path, target)
    assert row["reason"] == "qa_director_plan_invalid_after_repair"
    assert row["status"] == "quarantined" and not writer.reviews


def test_preference_only_does_not_offer_a_manuscript_discussion(tmp_path):
    runtime, *_ = make_run(tmp_path, targets=["dpo"], review_repair={"mode": "auto", "max_rounds": 0})
    assert "discussion" not in runtime.recipe["production_lead"]


def test_native_and_preference_projections_do_not_buy_more_reviews(tmp_path):
    targets = ["sft", "cot", "dpo", "orpo", "rlaif"]
    runtime, writer, *_ = make_run(tmp_path, writer=Workshop(), targets=targets,
        qa_director=config(learning_goal="knowledge_application"),
        node_generation={"sft": dict(enabled=True, answer_mode="native_joint")},
        review_repair={"mode": "auto", "guided_rounds": 1})
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert [body["assessment"] for body in writer.reviews] == [
        "guided_review", "guided_review", "answer_delivery", "single_pass_preference"]
    assert len(writer.readings) == 1
    assert len(writer.drafts) == 2
    assert engine.verify_artifacts(runtime.path)["counts"] == {t: 1 for t in targets}
    for target in ("sft", "cot"):
        row, = records(runtime.path, target)
        assert row["review_repair"]["grade"] == "A"


@pytest.mark.parametrize("outcome,reason", [
    ("tie", "preference_tie"),
    ("unverifiable", "preference_repair_evidence_mismatch"),
    ("resolved", None),
    ("wrapped", None),
    ("legacy_retry", None),
])
def test_sealed_revision_tie_rechecks_only_the_original_pair(tmp_path, monkeypatch, outcome, reason):
    from lib.bootstrap.workflows import workflow_application
    from lib.prompts import visual_dialogue
    from test_contrastive_preference import grade as quality

    class BlindReviewer(Workshop):
        decision = "tie"

        def chat(self, messages, **options):
            response = super().chat(messages, **options)
            if (task_payload(messages) or {}).get("assessment") != "single_pass_preference":
                return response
            verdict = json.loads(response)
            if self.decision == "legacy_retry":
                return '{"preferred":"tie"}'  # incomplete review receipt
            if self.decision == "wrapped":
                return json.dumps({"status": "ok", "output": response})
            if self.decision == "tie":
                verdict.update(A=quality(5), B=quality(5), preferred="tie", reason="两稿无实质差异。",
                    repair_check=dict(side="none", dimension="none", status="unchanged",
                        defect_quote="", fix_quote="", basis="判断相同。", regression_check="无新增错误。"))
            elif self.decision == "unverifiable":
                verdict["repair_check"]["defect_quote"] = "稿中不存在的断言"
            return json.dumps(verdict)

    with monkeypatch.context() as previous:
        previous.setattr(visual_dialogue, "PAIR_V2", "旧盲审说明")
        run, writer, user, jev = make_run(tmp_path, writer=BlindReviewer(), targets=["sft", "dpo"],
            qa_director=config(learning_goal="knowledge_application"),
            node_generation={"sft": dict(enabled=True, answer_mode="native_joint")},
            preference_design={"reviewed_only": True}, review_repair={"mode": "auto", "guided_rounds": 1})
        state = run.execute()
    original = engine.verify_artifacts(run.path)
    pair, = records(run.path, "dpo")
    assert pair["reason"] == "preference_tie" and original["counts"] == {"sft": 1, "dpo": 0}
    assert pair["preference_negative_source"]["version"] == 3

    def generation_counts():
        return len(writer.drafts), len(writer.calls), len(user.calls), len(jev.calls), len(writer.readings)

    before = len(writer.reviews)
    counts = generation_counts()
    app = workflow_application(tmp_path, tmp_path / "out")
    child_id = app.recover_reviews(state["id"])
    assert app.recover_reviews(state["id"]) == child_id
    child = engine.Workflow(tmp_path / "out", child_id, tmp_path, generator=writer, questioner=user, jev=jev)
    assert child.recipe["targets"] == ["dpo"] and child.recipe["revision_recheck_version"] == 1
    assert child.recipe["revision_preference"]["instruction"] == visual_dialogue.PAIR_V2
    if outcome == "legacy_retry":
        # Emulate an older queued branch before its first execution. Its sealed
        # invalid result can be recovered once, without replacing either parent.
        child.state["review_recovery"].pop("receipt_version")
        child.save()
        writer.decision = "legacy_retry"
        assert child.execute()["status"] == "needs_attention"
        missing, = records(child.path, "dpo")
        assert missing["reason"] == "preference_review_invalid"
        parent, sealed = child, engine.verify_artifacts(child.path)
        child_id = app.recover_reviews(child_id)
        child = engine.Workflow(tmp_path / "out", child_id, tmp_path, generator=writer, questioner=user, jev=jev)
        assert len(writer.reviews) == before + 1
        before += 1
    writer.decision = "resolved" if outcome == "legacy_retry" else outcome
    result = child.execute()
    assert result["status"] == ("needs_attention" if reason else "completed"), (
        result.get("error"), result.get("quality", {}).get("targets", {}).get("dpo", {}).get("reasons"))
    review, = writer.reviews[before:]
    assert review["assessment"] == "single_pass_preference" and generation_counts() == counts
    assert "两稿无实质差异" not in str(review) and review["comparison_focus"].keys() == {"A", "B"}
    checked, = records(child.path, "dpo")
    assert all(checked[k] == pair[k] for k in ("prompt", "chosen", "rejected", "preference_negative_source"))
    assert checked["status"] == ("quarantined" if reason else "eligible") and checked.get("reason") == reason
    assert engine.verify_artifacts(child.path)["counts"] == {"dpo": int(not reason)}
    assert engine.verify_artifacts(run.path) == original and records(run.path, "dpo") == [pair]
    if outcome == "legacy_retry":
        assert checked["checkpoint_context"]["parent_run_id"] == parent.state["id"]
        assert engine.verify_artifacts(parent.path) == sealed
    else:
        assert checked["checkpoint_context"]["parent_run_id"] == state["id"]
    if not reason:
        owner = {"run_id": state["id"], "id": state["id"] + ":" + pair["id"]}
        assert not child.qa_revision_duplicate_allowed({**checked, "chosen": pair["rejected"]}, "dpo", owner)
        assert not child.qa_revision_duplicate_allowed(checked, "dpo", dict(owner, id=owner["id"] + "0"))
        unrelated = {"run_id": "f" * 32, "id": "f" * 32 + ":" + pair["id"]}
        assert not child.qa_revision_duplicate_allowed(checked, "dpo", unrelated)
    with pytest.raises(ValueError, match="no_recoverable_review"):
        app.recover_reviews(child_id)


def test_incomplete_grade_stays_quarantined_without_buying_another_at_packaging(tmp_path):
    class IncompleteReviewer(DirectorResponder):
        checks = 0

        def chat(self, messages, **options):
            if "production_context" in str(messages):
                self.checks += 1
                return '{"keep":false}'
            return super().chat(messages, **options)

    runtime, writer, *_ = make_run(tmp_path, writer=IncompleteReviewer(),
                                  review_repair={"mode": "auto", "guided_rounds": 1})
    state = runtime.execute()
    row, = records(runtime.path)
    assert writer.checks == 1 and row["status"] == "quarantined"
    assert row["review_observation"]["status"] == "invalid"
    coverage = state["production_lead"]["targets"]["sft"]
    assert coverage["unassessed"] == 1 and not coverage["approved"]


@pytest.mark.parametrize("transport", ["tool", "json", "changed_score"])
def test_source_dispute_keeps_reviewer_context_and_only_requests_missing_fields(tmp_path, transport):
    from lib.bootstrap.workflow_execution import production_lead
    from lib.contexts.review.infrastructure.advisory_review import review_once

    seen, replies = [], []
    first = grade(False, reason="8包、7件均未提供。", defect="每箱8包，每包7件。", anchor="多少件")
    second = grade(True, reason="规格来自仓库约定，用户只问件数。", checks=[
        dict(premise="U1.1", inference="R1.1", claim="A1.1", test="8×7=56")])
    if transport != "json":
        second.pop("retain")

    class Reviewer(DirectorResponder):
        api_format = "chat"
        model_info = {"tools": transport != "json"}

        def chat(self, messages, **options):
            seen.append(messages)
            return json.dumps(first if len(seen) == 1 else second)

        def tool_turn(self, messages, tools, **options):
            seen.append(messages)
            options["on_stream"]({"type": "start"})
            options["on_stream"]({"type": "delta", "channel": "text", "text": "正在核查。"})
            tool, = tools
            if len(seen) == 3:
                assert tool["function"]["name"] == "complete_review_fields"
                assert tool["function"]["parameters"]["required"] == ["retain"]
                fields = {"retain": ""}
                if transport == "changed_score":
                    fields.update(correctness=1)
            else:
                fields = first if len(seen) == 1 else second
            replies.append({"role": "assistant", "content": "", "reasoning_content": "核对报价来源。",
                            "tool_calls": [{"id": f"call-{len(seen)}", "type": "function",
                                "function": {"name": tool["function"]["name"], "arguments": json.dumps(fields)}}]})
            return replies[-1]

    runtime, *_ = make_run(tmp_path, writer=Reviewer(), review_repair={"mode": "auto", "guided_rounds": 1},
                           node_generation={"sft": {"enabled": True, "answer_mode": "native_joint"}})
    runtime.stage = "review"
    runtime.production_lead = production_lead(runtime)
    row = {"id": "box", "messages": [{"role": "user", "content": "整箱多少件？"},
                         {"role": "assistant", "content": "56件。", "reasoning_content": "每箱8包，每包7件。"}]}
    evidence = {"teacher_evidence": "每箱装 8 包，每包装 7 件。"}
    post_discussion(runtime.path, request_id="other", speaker="user", text="别的样本", unit_id="fruit")
    post_discussion(runtime.path, request_id="inspect", speaker="supervisor", text="请核实包装来源。", unit_id="box")
    for index in range(2):
        result = review_once(runtime, "sft", row, evidence, "guided_review_v1")
        if not index:
            post_discussion(runtime.path, request_id="late", speaker="user", text="下一轮再核对。")
    feedback, = json.loads(seen[0][-1]["content"])["supervision"]["messages"]
    assert feedback["text"] == "请核实包装来源。" and feedback["speaker"] == "supervisor"
    assert "请核实包装来源。" not in str(row) and "别的样本" not in str(seen)
    discussion = read_discussion(runtime.path)
    assert discussion[0]["status"] == discussion[-1]["status"] == "pending"
    if transport == "changed_score":
        assert discussion[1]["status"] == "assigned" and len(discussion) == 3
    else:
        assert discussion[1]["status"] == "answered" and len(discussion) == 4
        assert discussion[2]["reply_to"] == discussion[1]["id"] and discussion[2]["text"] == second["reason"]
    if transport != "json":
        from lib.infrastructure.workflow_stream_journal import read_streams
        streams = read_streams(runtime.path, active=False, run_attempt=0)
        assert {s["candidate_unit_id"] for s in streams} == {"box"}
    assert len(seen) == (2 if transport == "json" else 3)
    assert seen[1][:-2] == seen[0] and seen[1][-2]["role"] == "assistant"
    if transport == "json":
        assert json.loads(seen[1][-2]["content"]) == first and seen[1][-1]["role"] == "system"
    else:
        for i in (1, 2):
            assert seen[i][:-2] == seen[i-1] and seen[i][-2] == replies[i-1]
            assert seen[i][-1]["tool_call_id"] == f"call-{i}"
    conversation = result["response_details"]["review_dialogue"]
    assert conversation["first_response"] == first
    if transport == "changed_score":
        assert result["status"] == "invalid" and "verdict" not in result
    else:
        assert conversation["outcome"] == "withdrawn"
        assert result["verdict"]["keep"] and result["raw_response"] == {**second, "retain": ""}


def test_sampling_frozen_before_ordinary_and_strict_tool_requests(tmp_path, monkeypatch):
    from model_streaming_fixtures import fixture, sdk_client, sse_response
    from test_strict_authored_submission import submission, stream_bytes, authored_submission_tool
    monkeypatch.setenv("DATAFORGE_WORKFLOW_TEMPERATURE", "0.45")
    monkeypatch.setenv("DATAFORGE_WORKFLOW_TOP_P", "0.93")
    requests = []
    def transport(request):
        requests.append(json.loads(request.content))
        return sse_response(stream_bytes(submission()) if "tools" in requests[-1] else fixture("chat"))
    client = sdk_client("chat", transport)
    try:
        run = engine.create_run(tmp_path, brief="试题。", targets=["sft"])
        monkeypatch.setenv("DATAFORGE_WORKFLOW_TOP_P", "0.1")
        runtime = engine.Workflow(tmp_path, run, tmp_path, generator=client)
        assert "production_lead" not in runtime.recipe
        history = [{"role": "user", "content": "试题。"}]
        runtime.client("generation", stage="sft").chat(history, on_stream=lambda _: None)
        runtime.client("generation", stage="review").tool_turn(history, [authored_submission_tool(answer_required=True)],
            strict=True, max_tokens=32768, retries=1)
        assert [(r["temperature"], r["top_p"]) for r in requests] == [(0.45, 0.93)] * 2
        assert not getattr(client, "workflow_sampling", None)
    finally:
        client.client.close()


def test_visibility_defaults_only_for_unambiguous_closed_book_and_calculations_are_not_votes():
    dispatch = {"assigned_type": "closed_book"}
    task = {"qa_type": "closed_book"}
    assert LeadProduction.bind_visibility(dispatch, task)["visible_context"] == ""
    for supplied in ({"visible_context": "unexpected"}, {"qa_type": "grounded"}):
        assert LeadProduction.bind_visibility(dispatch, {**task, **supplied}) == {**task, **supplied}
    assert LeadProduction.bind_visibility({**dispatch, "preserve_human_input": True}, task) == task
    assert arithmetic_leads("multiturn", {"messages": [
        {"role": "user", "content": "7+5=11？"}, {"role": "assistant", "content": "7+5=12", "reasoning_content": "3*8=9"},
        {"role": "tool", "content": "3+8=7"}, {"role": "user", "content": "再算一次"},
        {"role": "assistant", "content": "7+5=11"}]}) == [{"turn": 2, "equation": "7+5=11", "values": ["12", "11"]}]


def _validated_reading_assignment(*, reading_evidence=True, **changes):
    from lib.contexts.workflows.domain.production_goal import assign_goal_task
    from lib.domain.source_line_ranges import number_source_material
    from lib.domain.workflow_qa_director import validate_director_task

    materials = [
        number_source_material({"unit_id": "rules", "source_id": "manual",
                                "text": "采购须知\n每卷五米。\n包装说明\n纸箱运输。\n仅可整卷采购。"}),
        number_source_material({"unit_id": "extra", "source_id": "manual", "text": "补充条款\n允许加订。\n附表"}),
        number_source_material({"unit_id": "other", "source_id": "catalog", "text": "可按米购买。"}),
    ]
    candidate = dict(id="a", source_line_material_id="rules", assigned_type="grounded", learning_goal="document_reading")
    decision = dict(index=1, goal="核对采购规则", route="knowledge", question="还差六米，能加订几卷？",
                    lines=[2, 2], support=[[5, 5], ["extra", 2, 2]])
    task = assign_goal_task({**decision, **changes}, 1, candidate, materials, reading_evidence=reading_evidence)
    return validate_director_task(task, expected_type="grounded", expected_id="a", learning_goal="document_reading",
                                  source_materials=materials, source_text="\n\n".join(m["text"] for m in materials))


def test_goal_reading_window_expands_visible_text_without_widening_evidence():
    excerpts = _validated_reading_assignment()
    assert excerpts["visible_context"] == "每卷五米。\n\n仅可整卷采购。\n\n允许加订。"
    assert excerpts["evidence_quotes"] == ["每卷五米。", "仅可整卷采购。", "允许加订。"]
    unit = _validated_reading_assignment(window="unit")
    assert unit["visible_context"] == "采购须知\n每卷五米。\n包装说明\n纸箱运输。\n仅可整卷采购。\n\n允许加订。"
    assert unit["evidence_quotes"] == excerpts["evidence_quotes"]
    legacy = _validated_reading_assignment(window="unit", reading_evidence=False)
    assert legacy["visible_context"] == "每卷五米。"
    assert legacy["evidence_quotes"] == ["每卷五米。"]


def test_goal_reading_rejects_other_documents_and_invalid_line_boundaries():
    with pytest.raises(ValueError, match="^qa_director_evidence_not_in_source$"):
        _validated_reading_assignment(support=[["other", 1, 1]])
    with pytest.raises(ValueError, match="source_line_range_out_of_bounds"):
        _validated_reading_assignment(support=[["extra", 2, 4]])
    with pytest.raises(ValueError, match="qa_director_evidence_not_in_source_line_ranges"):
        _validated_reading_assignment(window=[1, 4])
    with pytest.raises(ValueError, match="source_line_range_out_of_bounds"):
        _validated_reading_assignment(window=[1, 6])


def test_parallel_reading_calls_cannot_finalize_before_evidence():
    from types import SimpleNamespace
    from lib.contexts.workflows.application.compose_reading import compose_reading

    def call(key, answer):
        return {"id": key, "type": "function", "function": {"name": "write_reading",
                "arguments": json.dumps({"reasoning": "[S1]", "answer": answer})}}

    def author(key, messages, tools):
        if key[-1] == 0:
            calls = [call("draft", "拟答"), call("early", "抢先定稿")]
        else:
            assert [c["id"] for c in messages[-3]["tool_calls"]] == ["draft", "early"]
            assert [m["tool_call_id"] for m in messages[-2:]] == ["draft", "early"]
            assert json.loads(messages[-2]["content"])["sentences"] == {"[S1]": "全长五米。"}
            assert json.loads(messages[-1]["content"])["accepted"] is False
            calls = [call("final", "五米。")]
        return {"assistant": {"role": "assistant", "tool_calls": calls}, "author_session": {}}

    port = SimpleNamespace(reading_messages=lambda *_: [{"role": "user", "content": "全长五米。"}],
                           reading_attention=lambda: None, reading_turn=author)
    policy = dict(version=2, author_version=7, instruction="", evidence_receipt=1, draft_feedback="")
    assert compose_reading(port, "case", {}, "", "全长五米。", policy)[2]["status"] == "incomplete"
    pair, _, audit = compose_reading(port, "case", {}, "", "全长五米。", {**policy, "serial_drafts": 1})
    assert audit["turns"][0]["premature_calls"] == ["early"]
    assert audit["draft"]["answer"] == "拟答"
    assert pair == {"reasoning": "全长五米。", "answer": "五米。"}


@pytest.mark.parametrize("bad_ref,issue,writer", [("<q>5米</q>", "reading_missing_anchor", "continue"),
                                                   ("<q>五米", "reading_invalid_reference", "continue"),
                                                   ("<q>五米", "reading_invalid_reference", "adaptive"),
                                                   ("<q>五米", "reading_invalid_reference", "independent")])
def test_cited_reading_drafts_from_public_text_and_delivers_only_the_expanded_pair(
        tmp_path, monkeypatch, bad_ref, issue, writer):
    from lib.contexts.workflows.infrastructure.reasoning_agent_adapter import CheckpointedReasoningAgent

    monkeypatch.setenv("DATAFORGE_READING_TOOL_CHOICE", "required")
    monkeypatch.setenv("DATAFORGE_READING_WRITER", writer)
    visible = "每卷五米。"
    hidden = "只属于第二节的运输说明。"
    turns, reviews = [], []
    options = {}
    if writer == "adaptive":
        from lib.bootstrap import review_evolution
        from lib.contexts.workflows.domain.goal_conversation import freeze_conversation

        class Encoder:
            identity = "fixture-reader"
            def embed(self, texts):
                assert len(texts) == 1
                return [[1.0, 0.0]]

            def embed_query(self, query, instruction):
                assert query == "两卷各五米，一共十米。"
                return [1.0, 0.0]

        monkeypatch.setenv("DATAFORGE_READING_LOGIC_RAG", "1")
        monkeypatch.setattr(review_evolution, "_reader_encoder", lambda _: Encoder())
        coaching = {"turns": [
            {"source": "a" * 64, "feedback": "易漏看单位", "reflection": "对齐数量与单位"},
            {"source": "b" * 64, "feedback": "待证", "reflection": "尚待证实的猜测"},
        ], "logic_sources": ["a" * 64]}
        with pytest.raises(ValueError, match="invalid_reading_logic_sources"):
            freeze_conversation({**coaching, "logic_sources": ["c" * 64]})
        options = {"goal_coaching": coaching}
    if writer == "independent":
        parent, _, propose = _reading_practice_case()
        options = {"goal_coaching": parent["coaching"], "reading_author_trial": propose()}

    class Planner(DirectorResponder):
        def chat(self, messages, **options):
            body = task_payload(messages) or {}
            if body.get("goal_plan"):
                return json.dumps({"tasks": [{"index": 1, "question": "两卷有多长？", "lines": [1, 1],
                                              "goal": "计算总长度", "route": "knowledge"}]})
            assert body.get("assessment") != "guided_review"
            return super().chat(messages, **options)

        api_format = "chat"
        model_info = {"tools": True}

        def tool_turn(self, messages, tools, **options):
            body = json.loads(messages[-1]["content"])
            if body.get("assessment") == "independent_reading":
                assert [m["role"] for m in messages] == ["system", "user"]
                assert set(body) == {"assessment", "source_access", "user"}
                assert "两卷有多长" in str(body["user"]) and visible in str(body["user"])
                assert "十米" not in str(messages) and hidden not in str(messages)
                assert "对齐数量与单位" not in str(messages)
                assert {t["function"]["name"] for t in tools} == {
                    "record_reading_basis", "read_source", "search_source", "check_python"}
                if writer == "adaptive":
                    post_discussion(runtime.path, request_id="check-units", speaker="supervisor", text="再看计量单位。")
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "reader", "type": "function", "function": {"name": "record_reading_basis",
                     "arguments": json.dumps({"judgment": "两卷各五米，一共十米。"})}}]}
            assert messages[-2]["tool_call_id"] == "reader"
            memory = json.loads(messages[-2]["content"]).get("logic_memory")
            if writer == "adaptive":
                note, = body["supervision"]["messages"]
                assert note["text"] == "再看计量单位。"
                assert memory["reflections"] == ["对齐数量与单位"]
                assert "对齐数量与单位" not in str(messages[:-2]) and "易漏看单位" not in str(messages)
                assert "尚待证实的猜测" in str(messages)
            else:
                assert memory is None
            assert messages[-3]["tool_calls"][0]["function"]["name"] == "record_reading_basis"
            assert body["submission_contract"] == "reading_editor_v1"
            assert "admit" in {t["function"]["name"] for t in tools}
            reviews.append(body["candidate"])
            args = {"grade": "S", "reason": "两卷合计十米。", "checks": [
                {"premise": "U1.1", "inference": "R1.1", "claim": "A1.1", "test": "每卷五米，两卷共十米。"}]}
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "admission", "type": "function", "function": {"name": "admit", "arguments": json.dumps(args)}}]}

    submit = CheckpointedReasoningAgent.prepared_tool_turn

    def author(self, key, role, messages, tools, **options):
        if options["model_stage"] == "review":
            return submit(self, key, role, messages, tools, **options)
        assert role == "generation" and options["model_stage"] == "sft" and options["strict"]
        assert options["require_tool"]
        assert hidden not in str(messages) and visible in str(messages)
        name = tools[0]["function"]["name"]
        turns.append(name)
        if len(turns) < 3:
            assert "同名时核对票号" not in str(messages)
            prompt = messages[-1 if len(turns) == 1 else -3]["content"]
            assert visible in prompt and "S1" not in prompt
            if len(turns) == 1:
                demos = [m for m in messages if m.get("tool_calls")]
                assert [m["tool_calls"][0]["id"] for m in demos] == [
                    m["tool_call_id"] for m in messages if m["role"] == "tool"]
                demonstrated = {m["tool_calls"][0]["function"]["name"] for m in demos}
                if writer == "adaptive":
                    assert demonstrated == {"write_reading", "finish_reading"}
                    assert "独立成稿" not in str(messages) and "第二次提交完整解答" not in str(tools)
                    assert "finish_reading" in messages[0]["content"]
                else:
                    assert demonstrated == {name}
            if len(turns) == 2:
                retry = json.loads(messages[-1]["content"])
                assert retry["issue"] == issue and "<q>" in retry["message"]
                if issue == "reading_missing_anchor":
                    assert retry["marker"] == bad_ref
            args = {"reasoning": "我先抓住单位。" + (bad_ref if len(turns) == 1 else "<q>每卷五米。</q>"),
                    "answer": "初稿十米。"}
        elif writer == "adaptive" and len(turns) == 4:
            receipt = json.loads(messages[-1]["content"])
            assert receipt["changed"] == ["R2", "A1"]
            assert receipt["draft"]["A1"] == "两卷一共十米，五卷也是。"
            assert "五米加五米" in receipt["draft"]["R2"]
            args = {"reader_check": "后半句和算式不相容。", "edits": [
                {"target": "A1", "action": "replace", "text": "两卷一共十米。"}]}
        elif writer == "adaptive":
            receipt = json.loads(messages[-1]["content"])
            assert receipt["draft"] == {"R1": "我先抓住单位。", "R2": "<q>每卷五米。</q>", "A1": "初稿十米。"}
            assert name == receipt["next_submission"] == "finish_reading"
            args = {"reader_check": "试读发现缺少算式。", "edits": [
                {"target": "R2", "action": "append", "text": "两卷合计五米加五米，得到十米。"},
                {"target": "A1", "action": "replace", "text": "两卷一共十米，五卷也是。"},
            ]}
        elif writer == "independent":
            assert [m["role"] for m in messages[-3:]] == ["user", "assistant", "tool"]
            assert "先用 write_reading 试答" not in str(messages) and "提交定稿" in messages[0]["content"]
            assert "第一次提交" not in str(tools) and "查证已完成" in tools[0]["function"]["description"]
            assert all("_draft" not in m["tool_call_id"] for m in messages[:-3] if m["role"] == "tool")
            assert "初稿十米" not in str(messages[:-2]) and "取证私有" not in str(messages)
            reader = messages[-3]["content"]
            call, = messages[-2]["tool_calls"]
            assert call["id"] == messages[-1]["tool_call_id"] == "2"
            assert json.loads(call["function"]["arguments"]) == {
                "reasoning": "我先抓住单位。<q>每卷五米。</q>", "answer": "初稿十米。"}
            receipt = json.loads(messages[-1]["content"])
            assert receipt["sentences"] == [visible]
            assert receipt["other_document_edit"] == {
                "anchor": "有人重名", "defect": "同名就是同一人。", "replacement": "同名时核对票号。"}
            assert "旧题" not in str(messages) and "请登记姓名" not in str(messages)
            assert visible in reader and "两卷有多长？" in reader and "初稿十米" not in reader
            args = {"reasoning": "标注为“<q>每卷五米</q>”，两卷合计五米加五米，得到十米。", "answer": "两卷一共十米。"}
        else:
            assert messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "2"
            receipt = json.loads(messages[-1]["content"])
            assert receipt["sentences"] == [visible]
            assert receipt["question"] == "两卷有多长？"
            assert receipt["next_submission"] == "final"
            draft = json.loads(messages[-2]["tool_calls"][0]["function"]["arguments"])
            assert "初稿十米" not in str(receipt) and draft["answer"] == "初稿十米。"
            args = {"reasoning": "标注为“<q>每卷五米</q>”，两卷合计五米加五米，得到十米。",
                    "answer": "两卷一共十米。"}
        call = {"id": str(len(turns)), "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [call],
                              "reasoning_content": "取证私有" if len(turns) == 2 else ""}}

    monkeypatch.setattr(CheckpointedReasoningAgent, "prepared_tool_turn", author)
    runtime, *_ = make_run(tmp_path, writer=Planner(source_text=visible + "\n" + hidden),
                           brief="/goal +cite 从材料中回答", qa_director=None, native_answer_examples=True, **options)
    monkeypatch.delenv("DATAFORGE_READING_WRITER")
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert turns == ["write_reading"] * 2 + (["finish_reading"] * 2 if writer == "adaptive" else ["write_reading"])
    row, = records(runtime.path)
    audit = row["native_generation"]["reading_composition"]
    if writer == "adaptive":
        receipt = row["guided_review"]["attempts"][0]["observation"]["response_details"]["logic_memory"]
        note, reply = read_discussion(runtime.path)
        assert reply["reply_to"] == note["id"] and reply["text"] == "两卷合计十米。"
        assert note["text"] not in str(row["messages"]) + str(reviews)
        assert state["production_lead"]["goal"]["conversation"]["retained"] == 0
        assert [m["source"] for m in receipt["matches"]] == ["a" * 64]
        assert "select_memory" in receipt["upstream_execution"]["invoked"]
        assert "对齐数量与单位" not in str(row["messages"])
    if writer == "independent":
        assert audit["finish_example"]["status"] == "shown"
        assert runtime.recipe["production_lead"]["goal"]["conversation"]["digest"] == parent["digest"]
        assert "同名时核对票号" not in str(row["messages"]) + str(reviews)
    else:
        assert "finish_example" not in audit
    assert audit["author_version"] == 7
    assert audit["practice_sha256"] and "example_0" not in str(row["messages"]) + str(reviews)
    quote = visible if writer == "adaptive" else "每卷五米"
    if writer == "adaptive":
        assert audit["turns"][-2]["reader_check"] == "试读发现缺少算式。"
        assert audit["turns"][-1]["reader_check"] == "后半句和算式不相容。"
        assert audit["draft_changes"]["A1"] == dict(field="answer", before="初稿十米。",
                                                      after="两卷一共十米。", start=0, end=7)
        assert "试读发现" not in str(reviews) + str(row["messages"]) and "五卷" not in str(row["messages"])
    assert audit["turns"][-1]["excerpts"][f"<q>{quote}</q>"] == {"start": 0, "end": len(quote), "text": quote}
    phases = ["draft", "draft", "finish"] + (["verify"] if writer == "adaptive" else [])
    assert [turn["phase"] for turn in audit["turns"]] == phases
    assert audit["draft"]["reasoning"] == "我先抓住单位。每卷五米。"
    assert row["guided_review"]["attempts"][0]["observation"]["response_details"]["reading_review_version"] == 2
    assert audit["turns"][0]["issue"] == issue
    assert audit["quotes"] == {"1": {"start": 0, "end": len(visible), "text": visible}}
    assert row["reasoning_origin"] == "reading_composition"
    assert row["provided_source_context"]["model_selected_quotes"]
    assert not row["native_generation"]["raw_reasoning_preserved"]
    session = row["native_generation"]["author_session"]
    assert (session["stage"], session["role"]) == ("sft", "generation")
    if writer == "independent":
        discovery = audit["handoff"]["discovery"]
        assert audit["handoff"]["version"] == 3 and "先用 write_reading 试答" in discovery[0]["content"]
        assert session["messages"][-3] == discovery[-5]
        assert session["messages"][-1] == discovery[-1]
        assert [m["role"] for m in discovery[-5:]] == ["user", "assistant", "tool", "assistant", "tool"]
        assert discovery[-2]["reasoning_content"] == "取证私有"
        assert discovery[-1]["tool_call_id"] == "2"
        assert "附带笔记" not in str(row["messages"]) + str(reviews)
    else:
        assert "handoff" not in audit and session["messages"][-1]["tool_call_id"] == str(len(turns) - 1)
    assert session["reading_submission"]["tool_calls"][0]["id"] == str(len(turns))
    prefix = "我先抓住单位。每卷五米。" if writer == "adaptive" else "标注为“每卷五米”，"
    assert row["messages"][-1]["reasoning_content"] == prefix + "两卷合计五米加五米，得到十米。"
    assert row["messages"][-1]["content"] == "两卷一共十米。"
    assert reviews and all(t not in str(reviews) + str(row["messages"])
                           for t in (hidden, "初稿十米", "[S1]", "[S1|", "write_reading", "finish_reading"))
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1}


def test_reading_rejects_ambiguous_or_disconnected_quote_and_unknown_reference():
    from lib.contexts.workflows.domain.reading_composition import compose_passages, reading_tool

    def compose(start, end, marker="[[1]]"):
        tool = reading_tool(drafting=True)
        arguments = {"reasoning": "对照" + marker, "answer": "甲组提高。", "quotes": [{"start": start, "end": end}]}
        reply = {"role": "assistant", "tool_calls": [{"function": {"name": "draft_reading",
                 "arguments": json.dumps(arguments)}}]}
        return compose_passages(reply, tool, "甲组提高。乙组提高。\n\n丙组持平。")

    with pytest.raises(ValueError, match="reading_ambiguous_end"):
        compose("甲组", "提高。")
    with pytest.raises(ValueError, match="reading_split_quote"):
        compose("甲组", "持平。")
    with pytest.raises(ValueError, match="reading_unknown_quote"):
        compose("甲组提高。", "", "[[2]]")


def test_cited_reading_scopes_builtin_instructions_to_the_actual_route():
    from lib.contexts.workflows.domain.generation import directed_sft_instruction
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options
    from lib.domain.workflow_qa_director import DEFAULT_ANSWER_RULES

    for rules in (DEFAULT_ANSWER_RULES, "请用读者的方言回答。"):
        recipe = {"review_repair": {"mode": "auto"}, "targets": ["sft"], "sources": ["page"],
                  "qa_director": {"learning_goal": "mixed", "answer_rules": rules}}
        freeze_run_options(recipe, objective="解答提问", reading_composition=True)
        assert rules in directed_sft_instruction(recipe, {"learning_goal": "knowledge_application"})
        instruction = directed_sft_instruction(recipe, {"learning_goal": "document_reading"})
        assert (rules in instruction) == (rules != DEFAULT_ANSWER_RULES)
        assert "author_practice" not in recipe["production_lead"]["goal"]["reading_composition"]


def test_reading_lookup_retains_unmarked_notes_but_only_credits_a_cited_final():
    from lib.contexts.workflows.application.compose_reading import compose_reading
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    recipe = {"review_repair": {"mode": "auto"}, "targets": ["sft"], "sources": ["page"],
              "qa_director": {"learning_goal": "document_reading"}}
    freeze_run_options(recipe, objective="核实范围", reading_composition=True)
    policy = recipe["production_lead"]["goal"]["reading_composition"]
    source = "周日只开东门。西门周一开放。"
    calls = []

    class Author:
        def reading_attention(self):
            return None

        def reading_messages(self, task, instruction):
            return [{"role": "user", "content": source}]

        def reading_turn(self, key, messages, tools):
            calls.append(messages)
            notes = ["考虑开门时间。", "可走东门。", "周日“<q>只开东门</q>”，西门还没开。"]
            args = {"reasoning": notes[len(calls)-1], "answer": "走东门。"}
            call = {"id": str(len(calls)), "type": "function",
                    "function": {"name": "write_reading", "arguments": json.dumps(args)}}
            return {"assistant": {"role": "assistant", "tool_calls": [call]}, "author_session": {}}

    pair, _, audit = compose_reading(Author(), "id", {}, "", source, policy)
    assert json.loads(calls[1][-1]["content"])["selection"] == "unmarked_draft"
    assert json.loads(calls[2][-1]["content"])["issue"] == "reading_unreferenced_reasoning"
    assert audit["draft"]["reasoning"] == "考虑开门时间。" and "mentions" not in audit["turns"][0]
    assert list(audit["quotes"]) == ["1"] and "只开东门" in pair["reasoning"]

    parent, _, propose = _reading_practice_case(source)
    trial = propose()
    options = dict(objective="核实范围", reading_composition=True, goal_coaching=parent["coaching"],
                   reading_author_trial=trial)
    freeze_run_options(recipe, **options)
    frozen = recipe["production_lead"]["goal"]["reading_composition"]
    initial = calls[:]
    calls.clear()
    task = {"prompt": [{"role": "user", "content": source}]}
    _, _, repeated = compose_reading(Author(), "id", task, "", source, frozen)
    assert repeated["finish_example"]["status"] == "skipped_reused_input" and calls == initial
    trial["practice"]["replacement"] = "改过的例子"
    with pytest.raises(ValueError, match="reading_practice_changed"):
        freeze_run_options(recipe, **options)


def test_reading_author_keeps_finished_table_while_adding_the_missing_citation(monkeypatch):
    from lib.contexts.workflows.application.compose_reading import compose_reading
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    monkeypatch.setenv("DATAFORGE_READING_WRITER", "adaptive")
    recipe = {"review_repair": {"mode": "auto"}, "targets": ["sft"], "sources": ["page"],
              "qa_director": {"learning_goal": "document_reading"}}
    freeze_run_options(recipe, objective="摘录表格", reading_composition=True)
    policy = recipe["production_lead"]["goal"]["reading_composition"]
    source = "东门每小时通过五人。"
    table = "|入口|人/小时|\n|---|---|\n|东门|5|"

    class Author:
        def reading_attention(self):
            return None

        def reading_messages(self, task, instruction):
            return [{"role": "user", "content": source}]

        def reading_turn(self, key, messages, tools):
            if key[-1] == 0:
                args = {"reasoning": "按小时统计。", "answer": "整理成表。"}
            elif key[-1] == 1:
                args = {"reader_check": "尚未成表。", "edits": [{"target": "A1", "action": "replace", "text": table}]}
            elif key[-1] == 3:
                receipt = json.loads(messages[-1]["content"])
                assert receipt["draft"]["A1"] == table
                args = {"reader_check": "表格和引文一致。", "edits": []}
            else:
                receipt = json.loads(messages[-1]["content"])
                assert receipt["issue"] == "reading_unreferenced_reasoning"
                assert "".join(receipt["draft"].values()) == "按小时统计。" + table
                args = {"reader_check": "保留表格，补依据。", "edits": [
                    {"target": "R1", "action": "append", "text": "<q>每小时通过五人</q>。"}]}
            call = {"id": str(key[-1]), "type": "function",
                    "function": {"name": tools[0]["function"]["name"], "arguments": json.dumps(args)}}
            return {"assistant": {"role": "assistant", "tool_calls": [call]}, "author_session": {}}

    pair, _, audit = compose_reading(Author(), "id", {}, "", source, policy)
    assert pair == {"reasoning": "按小时统计。每小时通过五人。", "answer": table}
    assert audit["draft"]["answer"] == "整理成表。"
    assert audit["draft_changes"]["A1"]["before"] == "整理成表。"
    assert audit["draft_changes"]["A1"]["after"] == table
    assert audit["turns"][1]["pending_sha256"] == audit["turns"][2]["base_sha256"]


def test_reading_edit_keeps_full_quotations_and_rejects_conflicting_selections():
    from lib.contexts.workflows.domain.reading_draft import draft_fragments, revise_draft

    draft = {"reasoning": "<q>早班开门。晚班关门。</q>一天两班。", "answer": "两班。\n\n见表。"}
    parts = draft_fragments(draft)
    assert parts["R1"] == draft["reasoning"]
    change = {"target": "A1", "action": "replace", "text": "共两班。"}
    with pytest.raises(ValueError, match="reading_edit_invalid_selection"):
        revise_draft(parts, [change, change])
    assert revise_draft(parts, []) == draft
    assert revise_draft(parts, [change])["answer"] == "共两班。\n\n见表。"


def test_reading_plain_reply_is_resubmitted_in_the_author_thread_without_inventing_a_tool_turn():
    from lib.contexts.workflows.application.compose_reading import compose_reading
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    recipe = {"review_repair": {"mode": "auto"}, "targets": ["sft"], "sources": ["page"],
              "qa_director": {"learning_goal": "document_reading"}}
    freeze_run_options(recipe, objective="核实范围", reading_composition=True)
    policy = recipe["production_lead"]["goal"]["reading_composition"]
    source = "试行期间。只有东门周日开放。节假日另行通知。"
    plain = {"role": "assistant", "content": "东门可以进入。"}
    declarations = []

    class Author:
        def reading_attention(self):
            return None

        def reading_messages(self, task, instruction):
            return [{"role": "user", "content": source}]

        def reading_turn(self, key, messages, tools):
            declarations.append(tools)
            if len(declarations) == 2:
                receipt = json.loads(messages[-1]["content"])
                assert "".join(receipt["sentences"]) == source and "excerpts" not in receipt
                return {"assistant": plain}
            if len(declarations) == 3:
                assert messages[-2:] == [plain, {"role": "system", "content": policy["resubmit"]}]
            args = {"reasoning": "原文说“<q>只有东门周日开放。</q>”", "answer": "可以走东门。"}
            call = {"id": str(len(declarations)), "type": "function",
                    "function": {"name": "write_reading", "arguments": json.dumps(args)}}
            return {"assistant": {"role": "assistant", "tool_calls": [call]}, "author_session": {}}

    pair, _, audit = compose_reading(Author(), "id", {}, "", source, policy)
    assert len(declarations) == 3 and declarations[0] == declarations[1] == declarations[2]
    assert audit["turns"][1]["issue"] == "reading_missing_submission"
    assert pair == {"reasoning": "原文说“只有东门周日开放。”", "answer": "可以走东门。"}


def test_indexed_reading_preserves_repeated_source_and_literal_array_notation():
    from lib.contexts.workflows.domain.reading_composition import compose_passages, index_passage, reading_tool

    passage = "取值见表[2]。\n\n取值见表[2]。"
    numbered, catalog = index_passage(passage)
    assert numbered == "[S1] 取值见表[2]。\n[S2] 取值见表[2]。"
    assert catalog[1]["start"] == passage.rindex("取值")
    tool = reading_tool(drafting=False, indexed=True)
    args = {"reasoning": "第二条写着：[S2]", "answer": "请查表[2]。"}
    reply = {"role": "assistant", "tool_calls": [{"function": {
        "name": "write_reading", "arguments": json.dumps(args)}}]}
    pair, _, used = compose_passages(reply, tool, passage, catalog, indexed=True)
    assert pair == {"reasoning": "第二条写着：取值见表[2]。", "answer": "请查表[2]。"}
    assert used == {"reasoning": [2], "answer": []}

    # Real authors sometimes type the full sentence after its marker as well.
    passage = "取值见表[S1]。"
    _, catalog = index_passage(passage)
    args["reasoning"] = '「[S1] 取值见表[S1]。」再看 [S1] "取值见表[S1]。"'
    args["answer"] = "另一版 [S1] 取值见表[3]。"
    reply["tool_calls"][0]["function"]["arguments"] = json.dumps(args)
    sites = {}
    pair, _, used = compose_passages(reply, tool, passage, catalog, indexed=True, placements=sites)
    assert pair["reasoning"] == '「取值见表[S1]。」再看 "取值见表[S1]。"'
    assert len(sites["reasoning"]["[S1]"]) == 2
    assert pair["answer"] == "另一版 取值见表[S1]。 取值见表[3]。"
    assert used == {"reasoning": [1, 1], "answer": [1]}


def test_reading_attention_expires_after_the_next_reading_and_does_not_copy_claims():
    from lib.contexts.workflows.domain.production_lead import LeadProgress

    progress = LeadProgress(objective="读懂资料", source_learning=True)
    observation = {"status": "observed", "action": "release",
                   "raw_response": {"watch": [{"impact": "resolved", "concern": "仅上题的原句"}]},
                   "checkpoint": {"response_sha256": "a" * 64},
                   "response_details": {"reading_review_version": 2}}
    row = {"status": "eligible", "qa_contract": {"learning_goal": "document_reading"},
           "guided_review": {"target": "sft", "stop": "accepted", "attempts": [{"observation": observation}]}}
    progress.observe("sft", row)
    progress.observe("sft", {"status": "quarantined", "qa_contract": {"learning_goal": "knowledge_application"}})
    assert progress.reading_attention() == {"signal": "review_concern", "source": "a" * 64}
    observation["raw_response"]["watch"][0]["impact"] = "style"
    progress.observe("sft", row)
    assert progress.reading_attention() is None

    # The new author learns where a repair actually changed the submitted pair.
    observation["raw_response"]["watch"] = [{"impact": "resolved", "concern": "仅上题的原句"}]
    row["native_generation"] = {"reading_composition": {"author_version": 3}}
    progress.observe("sft", row)
    assert progress.reading_attention() is None
    row.update(reviewed_first_draft={"record": {"answer": "会涨。", "reasoning": ["试点涨了。"]}},
               answer="试点有增长，其他地区待测。", reasoning=["试点涨了。"])
    row["guided_review"]["attempts"].insert(0, {
        "observation": {**observation, "action": "repair", "checkpoint": {"response_sha256": "b" * 64}},
        "revision": {"passage_edit": {"before": "a" * 64, "after": "b" * 64}}})
    progress.observe("sft", row)
    assert progress.reading_attention() == {"signal": "answer", "source": "b" * 64}
    row["reasoning"] = ["目前只观察了试点。"]
    progress.observe("sft", row)
    assert progress.reading_attention() == {"signal": "both", "source": "b" * 64}
    row["status"] = "quarantined"
    progress.observe("sft", row)
    assert progress.reading_attention() is None


@pytest.mark.parametrize("legacy", [False, True])
def test_reading_attention_survives_mixed_rounds_and_expires_on_an_incomplete_draft(legacy):
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    recipe = {"review_repair": {"mode": "auto"}, "targets": ["sft"], "sources": ["page"],
              "qa_director": {"learning_goal": "mixed"}}
    freeze_run_options(recipe, objective="核对试点范围", reading_composition=True)
    if legacy:
        recipe["production_lead"]["goal"]["reading_composition"].pop("attention_version")
    lead = LeadProduction(recipe, None)
    reading = {"learning_goal": "document_reading"}
    signal = {"signal": "answer", "source": "b" * 64}

    def attempt(action, answer):
        return {"payload": {"messages": [{"role": "user", "content": "哪些地方增长了？"},
                                         {"role": "assistant", "content": answer}]},
                "observation": {"status": "observed", "action": action, "raw_response": {"action": action},
                                "checkpoint": {"response_sha256": "b" * 64 if action == "repair" else "c" * 64}}}

    repair = attempt("repair", "各地都有增长。")
    repair["revision"] = {"passage_edit": {"before": "a" * 64, "after": "d" * 64}}
    release = attempt("release", "已知试点地区有增长。")
    revised = {"status": "eligible", "qa_contract": reading,
               "native_generation": {"reading_composition": {"author_version": 7}},
               "reviewed_first_draft": {"record": {"answer": "各地都有增长。"}},
               "answer": "已知试点地区有增长。",
               "guided_review": {"target": "sft", "stop": "accepted", "attempts": [repair, release]}}
    knowledge = {"status": "eligible", "qa_contract": {"learning_goal": "knowledge_application"},
                 "guided_review": {"target": "sft", "stop": "accepted", "attempts": [release]}}
    lead.committed.observe("sft", revised)
    for _ in range(4):
        lead.committed.observe("sft", knowledge)
    lead.begin_window(["sft"])
    assert lead.progress.reading_attention() == (None if legacy else signal)
    assert all(item["learning_goal"] == "knowledge_application" for item in lead.progress.recent)

    if legacy:
        lead.progress.observe("sft", revised)
    failed = {"status": "quarantined", "qa_contract": reading, "reason": "reading_composition_incomplete",
              "native_generation": {"reading_composition": {"status": "incomplete", "prior_attention": signal}}}
    lead.progress.observe("cot", failed)
    lead.progress.observe("multiturn", failed)
    lead.progress.observe("sft", {"status": "quarantined", "qa_contract": reading, "reason": "duplicate_qa_contract"})
    assert lead.progress.reading_attention() == signal
    lead.progress.observe("sft", failed)
    assert lead.progress.reading_attention() == (signal if legacy else None)
    # A cancelled window never consumes the last committed reminder.
    lead.begin_window(["sft"])
    assert lead.progress.reading_attention() == (None if legacy else signal)
