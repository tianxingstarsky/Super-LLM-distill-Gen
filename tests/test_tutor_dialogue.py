import json

import pytest

from lib.contexts.workflows.infrastructure.tutor_dialogue_records import run_tutor_batch


def reply(text, *, finish="stop", **fields):
    return {"finish_reason": finish, "message": {"role": "assistant", "content": text, **fields}}


def calculation(call_id, expression):
    function = {"name": "calculate", "arguments": json.dumps(dict(expression=expression))}
    return reply(None, finish="tool_calls", tool_calls=[{"id": call_id, "type": "function", "function": function}])


class Endpoint:
    model = "local"
    root = "http://localhost"
    cap = 32768

    def __init__(self, *choices):
        self.sent = []
        self.choices = iter(choices)

    def request(self, body):
        self.sent.append(body)
        return {"model": self.model, "choices": [next(self.choices)]}


def freeze_legacy_case(source, version, max_calls, *, prefix=None, **options):
    """Resume a single case frozen before the first model request."""
    case = json.loads(source.read_bytes())
    case.pop("answer", None)
    lessons = json.loads(prefix.read_bytes())["messages"] if prefix else []
    manifest = dict(version=f"tutor-dialogue/{version}", cases=[case], lessons=lessons,
                    model=Endpoint.model, endpoint=Endpoint.root, max_tokens=Endpoint.cap,
                    max_calls=max_calls, started="2026-11-01T00:00:00+00:00", **options)
    (source.parent / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def assert_demonstrated_review(request):
    assert "tools" not in request and "tool_choice" not in request
    messages = request["messages"]
    assert all(set(m) == {"role", "content"} for m in messages)
    roles = [m["role"] for m in messages]
    examples = roles.count("assistant")
    assert examples >= 2
    assert roles == ["system", *(["user", "assistant"] * examples), "user"]


def assert_teacher_feedback(messages, draft, feedback):
    prior, instruction = messages[-2:]
    assert prior["role"] == "assistant" and prior["content"].startswith(draft + "\n\n")
    assert feedback in prior["content"][len(draft):]
    assert instruction["role"] == "user" and instruction["name"] == "workflow"


def test_local_tutor_limit_uses_slot_and_preserves_frozen_requests(tmp_path, monkeypatch):
    from lib.bootstrap.tutor_dialogue import TutorEndpoint

    endpoint = TutorEndpoint("http://localhost", "local", None, 32768, local=True, context=90000, pool=None)
    served = {"id": "local", "meta": {"llamaswap": {"max_output_tokens": 262136}}}
    monkeypatch.setattr(endpoint, "http", lambda url: [{"n_ctx": 262144}] if url.endswith("/slots") else {"data": [served]})
    endpoint.validate()
    endpoint.configure_output(tmp_path)
    assert endpoint.cap == 250_000
    served["meta"]["llamaswap"]["max_output_tokens"] = 65000
    endpoint.validate()
    endpoint.configure_output(tmp_path)
    assert endpoint.cap == 65000
    (tmp_path / "manifest.json").write_text(json.dumps({"max_tokens": 32768}))
    endpoint.configure_output(tmp_path)
    assert endpoint.cap == 32768
    with pytest.raises(ValueError, match="frozen"):
        endpoint.configure_output(tmp_path, 64000)


def test_task_roles_freeze_and_keep_examples_out_of_other_tasks(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import build_tutor_prefix

    task = json.loads((Path(__file__).parents[1] / "configs/tutor-notice.json").read_bytes())
    profile, source = tmp_path / "task.json", tmp_path / "items.jsonl"
    profile.write_text(json.dumps(task))
    question = task["examples"][0]["question"]
    source.write_text(json.dumps(dict(case_id="a", question=question)))
    endpoint = Endpoint(reply("暂停取件，咨询照常。"), reply("一致\nPASS A"))
    batch = tmp_path / "batch"
    run_tutor_batch(endpoint, source, batch, None, teacher_drafts=1, task_profile=profile)
    author, review = endpoint.sent
    assert task["teacher"] in author["messages"][0]["content"] and "tools" not in author
    assert [m["content"] for m in author["messages"][2:-1:2]] == [
        example["delivery"] for example in task["revision"]["examples"]]
    assert all(example["feedback"] not in str(author) for example in task["revision"]["examples"])
    assert task["review"] in review["messages"][0]["content"]
    assert len(review["messages"]) == 2  # same-question examples excluded
    assert "长方形" not in str(review)
    prefix = tmp_path / "lesson.json"
    build_tutor_prefix(batch, prefix)
    profile.write_text(json.dumps({**task, "teacher": "replacement"}))
    run_tutor_batch(Endpoint(), source, batch, None)
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(Endpoint(), source, batch, None, task_profile=profile)
    source.write_text(json.dumps(dict(case_id="b", question="周五延迟一小时开馆。写通知。")))
    with pytest.raises(ValueError, match="different task profile"):
        run_tutor_batch(Endpoint(), source, tmp_path / "changed", prefix, task_profile=profile)
    profile.write_text(json.dumps(task))
    followup = Endpoint(reply("周五晚开一小时。"), reply("周五延迟一小时开放。"), reply("已核对\nPASS"))
    run_tutor_batch(followup, source, tmp_path / "new", prefix, task_profile=profile, review_mode="full")
    teach, writer, judge = followup.sent
    assert "暂停取件，咨询照常。" in str(teach) and "暂停取件，咨询照常。" not in str(writer)
    assert task["student"] in writer["messages"][0]["content"]
    assert task["teacher"] not in str(judge) and all("tools" not in request for request in followup.sent)
    profile.write_text(json.dumps({**task, "tools": ["check_python"]}))
    restricted = Endpoint(calculation("not-offered", "1+1"))
    status = run_tutor_batch(restricted, source, tmp_path / "limited", None, teacher_drafts=1,
                             task_profile=profile, notebook=lambda code: pytest.fail("unexpected invocation"))
    assert status == {"b": "invalid_tool_request"}


@pytest.mark.parametrize("name", ["math", "adaptive", "geometry-proof"])
def test_named_tutor_profile_matches_file_and_resumes_without_current_tuning(tmp_path, monkeypatch, name):
    from lib.contexts.workflows.infrastructure import context_tuning

    tuning = context_tuning.load_context_tuning()
    source = tmp_path / "draft.jsonl"
    source.write_text(json.dumps(dict(case_id="one", question="直角三角形的两个锐角之和是多少？", teacher_work="90°")))
    answer = reply("由内角和减去直角可得。\nPASS A")
    named, ordinary = Endpoint(answer), Endpoint(answer)
    run = tmp_path / "batch"
    status = run_tutor_batch(named, source, run, None, 1, task_profile="@" + name, environment="text")
    manifest = json.loads((run / "manifest.json").read_bytes())
    assert manifest["task_profile"] == tuning.tutors[name]
    assert manifest["context_tuning"] == {**tuning.receipt(), "tutor": name}

    monkeypatch.setattr(context_tuning, "load_context_tuning", lambda: pytest.fail("unexpected profile lookup"))
    profile = tmp_path / "@profile.json"
    profile.write_text(json.dumps(tuning.tutors[name]))
    run_tutor_batch(ordinary, source, tmp_path / "ordinary", None, 1, task_profile=profile, environment="text")
    assert named.sent == ordinary.sent and len(named.sent) == 1
    assert run_tutor_batch(Endpoint(), source, run, None) == status
    assert run_tutor_batch(Endpoint(), source, run, None, task_profile="@" + name) == status
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(Endpoint(), source, run, None, task_profile="@notice")


def test_unknown_tutor_profile_name_stops_before_creating_a_manifest(tmp_path):
    with pytest.raises(ValueError, match="Unknown tutor task profile"):
        run_tutor_batch(Endpoint(), tmp_path / "unused.jsonl", tmp_path, None, task_profile="@missing-task")
    assert not (tmp_path / "manifest.json").exists()


def test_held_out_reviews_replay_the_same_drafts_and_detect_false_passes(tmp_path):
    from lib.bootstrap.tutor_dialogue import compare_tutor_reviews

    labels, source = tmp_path / "labels.json", tmp_path / "cases.jsonl"
    labels.write_text(json.dumps(dict(a="PASS", b="REVISE_TEACHER")))
    source.write_text("\n".join(json.dumps(dict(case_id=k, question="Compute 3+4?", teacher_work=solution))
                                for k, solution in [("a", "7"), ("b", "8")]))
    for name, verdict in [("base", "REVISE_TEACHER"), ("trial", "PASS")]:
        engine = Endpoint(reply("Correct\nPASS A"), reply("Review\n" + verdict + " A"))
        run_tutor_batch(engine, source, tmp_path / name, None, 1, teacher_drafts=1)
    report = compare_tutor_reviews(tmp_path / "base", tmp_path / "trial", labels)
    assert report["regressions"] == ["b"] and report["recommendation"] == "keep_baseline"
    labels.write_text(json.dumps(dict(a="PASS")))
    with pytest.raises(ValueError, match="same cases"):
        compare_tutor_reviews(tmp_path / "base", tmp_path / "trial", labels)


def test_default_ten_calls_allow_one_more_repair_but_resumes_keep_original_limit(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"Compute 3+4"}')
    attempts = [reply("wrong"), reply("Check the sum\nREVISE_TEACHER A")] * 4
    attempts += [reply("3+4=7"), reply("题面「3+4」稿中「3+4」末答「7」\nPASS A")]
    current = Endpoint(*attempts)
    assert run_tutor_batch(current, source, tmp_path / "new", None,
                           teacher_drafts=1) == {"a": "review_passed"}
    assert len(current.sent) == 10

    original = Endpoint(*attempts)
    old = tmp_path / "old"
    assert run_tutor_batch(original, source, old, None, 8, teacher_drafts=1) == {"a": "budget_exhausted"}
    assert run_tutor_batch(original, source, old, None) == {"a": "budget_exhausted"}
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(original, source, old, None, 10)
    assert len(original.sent) == 8


@pytest.mark.parametrize("legacy", [False, True])
def test_return_to_responsible_author_and_recheck_current_pair(tmp_path, legacy):
    source = tmp_path / "tasks.jsonl"
    source.write_text(json.dumps(dict(case_id="a", question="Solve", answer="private_key")))
    prefix = tmp_path / "prefix.json"
    prefix.write_text(json.dumps({"messages": [{"role": "user", "content": "lesson"},
                                               {"role": "assistant", "content": "worked"}]}))
    delivery = "complete" if legacy else "    complete\n"
    endpoint = Endpoint(reply("bad derivation"), reply("wrong answer"),
                        reply("check signs\n**REVISE_TEACHER**"), reply("fixed derivation"),
                        reply("units missing"), reply("show units\nREVISE_STUDENT"),
                        reply(delivery), reply("correct signs and units\nPASS"))
    out = tmp_path
    if legacy:
        freeze_legacy_case(source, "1.7", 8, prefix=prefix)
    assert run_tutor_batch(endpoint, source, out, prefix, 8, review_mode="full") == {"a": "review_passed"}
    requests = endpoint.sent
    assert "private_key" not in json.dumps(requests)
    if legacy:
        assert requests[3]["messages"][-2]["content"] == "bad derivation"
        assert requests[3]["messages"][-1]["name"] == "reviewer"
        assert "check signs" in requests[3]["messages"][-1]["content"]
    else:
        for review in (requests[2], requests[5], requests[7]):
            assert_demonstrated_review(review)
        assert_teacher_feedback(requests[3]["messages"], "bad derivation", "check signs")
        assert "wrong answer" in str(requests[3]["messages"])
        assert "reviewer_feedback" not in requests[6]["messages"][0]["content"]
    assert "lesson" not in json.dumps(requests[4]["messages"])
    assert "wrong answer" not in json.dumps(requests[4]["messages"])
    assert "show units" in requests[6]["messages"][0]["content"]
    assert requests[6]["messages"][-1] == {"role": "user", "content": "Solve"}
    assert json.loads(requests[7]["messages"][-1]["content"]) == {
        "question": "Solve", "teacher_work": "fixed derivation", "student_answer": delivery}
    # A restart replays the same receipts, and a modified predecessor cannot drive a new revision.
    run_tutor_batch(endpoint, source, out, prefix, 8)
    assert len(requests) == 8
    path = out / "a/03-reviewer.json"
    path.write_bytes(path.read_bytes().replace(b"check signs", b"dont check signs"))
    with pytest.raises(ValueError, match="receipt"):
        run_tutor_batch(endpoint, source, out, prefix, 8)
    path.unlink()
    with pytest.raises(ValueError, match="receipt"):
        run_tutor_batch(endpoint, source, out, prefix, 8)
    assert len(requests) == 8


def test_answer_review_keeps_the_work_without_revising_an_explanation(tmp_path):
    source = tmp_path / "cases.jsonl"
    work = "Check: $720 - 720 + 3*48 = 576$"
    student = "A multiple of 4 is divisible by 25. The answer is 100."
    source.write_text(json.dumps(dict(case_id="a", question="What is 4 times 25?", teacher_work=work,
                                      student_answer=student, answer="held out")))
    endpoint = Endpoint(reply("附注有误，但不影响末答，4 × 25 = 100。\nPASS"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 8) == {"a": "review_passed"}
    assert_demonstrated_review(endpoint.sent[0])
    assert json.loads(endpoint.sent[0]["messages"][-1]["content"]) == {
        "question": "What is 4 times 25?", "student_answer": student}
    saved = json.loads((tmp_path / "a/outcome.json").read_bytes())
    assert saved["teacher_work"] == work and saved["student_answer"] == student
    assert saved["calls"] == 1 and "附注有误" in saved["reviews"][0]["feedback"]
    run_tutor_batch(endpoint, source, tmp_path, None, 8)
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(endpoint, source, tmp_path, None, 8, review_mode="full")
    assert len(endpoint.sent) == 1


def test_full_review_pass_is_not_replaced_by_arithmetic_or_dispute_checks(tmp_path):
    source = tmp_path / "cases.jsonl"
    material = dict(question="How many?", teacher_work="**Total:** $720 - 720 + 3*48 = 576$",
                    student_answer="144")
    source.write_text(json.dumps(dict(case_id="a", **material)))
    endpoint = Endpoint(reply("称呼与定义不符，但只是措辞问题。\nPASS"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, review_mode="full") == {"a": "review_passed"}
    review, = endpoint.sent
    assert_demonstrated_review(review)
    assert json.loads(review["messages"][-1]["content"]) == material


def test_tool_turn_counts_and_a_rejected_draft_never_passes_at_limit(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"c","question":"What is half?"}')
    endpoint = Endpoint(reply("", finish="tool_calls", tool_calls=[{
        "id": "q", "type": "function", "function": {"name": "calculate", "arguments": '{"expression":"1/2"}'}}]),
        reply("a half"), reply("two"), reply("wrong number\nREVISE_STUDENT"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4) == {"c": "budget_exhausted"}
    observation = endpoint.sent[1]["messages"][-1]
    assert observation["role"] == "tool" and json.loads(observation["content"])["value"] == "1/2"
    assert len(endpoint.sent) == 4


@pytest.mark.parametrize("legacy", [False, True])
def test_teacher_election_isolates_calculations_and_replays_the_exact_winner(tmp_path, legacy):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"3+4?","answer":"held out"}')
    prefix = tmp_path / "prefix.json"
    lessons = [{"role": "user", "content": "previous question"}, {"role": "assistant", "content": "previous answer"}]
    prefix.write_text(json.dumps({"messages": lessons}))
    drafts = ["  Four plus three gives seven.\n", "  Three plus four gives seven.\n"]
    endpoint = Endpoint(calculation("x", "4+3"), reply(drafts[0], reasoning_content="private check"),
                        calculation("y", "3+4"), reply(drafts[1]),
                        reply("both sums agree\nPASS B"))
    if legacy:
        freeze_legacy_case(source, "1.11-teacher", 8, prefix=prefix, teacher_drafts=2)
    assert run_tutor_batch(endpoint, source, tmp_path, prefix, 8, teacher_drafts=2) == {"a": "review_passed"}
    first, first_finish, second, second_finish, review = endpoint.sent
    assert first["messages"] == second["messages"]
    assert first["messages"][1:] == [*lessons, {"role": "user", "content": "3+4?"}]
    for start, finish, tool_id in [(first, first_finish, "x"), (second, second_finish, "y")]:
        assert start["chat_template_kwargs"]["reasoning_effort"] == "high"
        assert start["tools"][0]["function"]["name"] == "calculate"
        assert finish["messages"][-1]["tool_call_id"] == tool_id
    assert "held out" not in str(endpoint.sent)
    assert "private check" not in str(review)
    if legacy:
        assert [m["role"] for m in review["messages"]] == ["system", "user"]
    else:
        assert_demonstrated_review(review)
    outcome = json.loads((tmp_path / "a/outcome.json").read_bytes())
    election = outcome["election"]
    assert [(c["answer"], c["call"]) for c in election["candidates"]] == [(drafts[0], 2), (drafts[1], 4)]
    assert [(o["call"], o["expression"]) for o in outcome["observations"]] == [(1, "4+3"), (3, "3+4")]
    shown = json.loads(review["messages"][-1]["content"])
    assert set(shown["candidate_answers"].values()) == set(drafts)
    assert shown == {"question": "3+4?", "candidate_answers": {k: drafts[i] for k, i in election["order"].items()}}
    assert election["selected"] == election["order"]["B"]
    assert outcome["teacher_work"] == shown["candidate_answers"]["B"] and outcome["student_answer"] == ""
    run_tutor_batch(endpoint, source, tmp_path, prefix, 8)
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(endpoint, source, tmp_path, prefix, 8, teacher_drafts=3)
    assert len(endpoint.sent) == 5


def test_truncated_solution_does_not_compete_or_suppress_the_next_draw(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"3+4?"}')
    endpoint = Endpoint(reply("half proof", finish="length"), reply("7"), reply("verified\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 3, teacher_drafts=2) == {"a": "review_passed"}
    assert "half proof" not in str(endpoint.sent[1:])
    election = json.loads((tmp_path / "a/outcome.json").read_bytes())["election"]
    assert election["incomplete"] == [{"start_call": 1, "call": 1}]
    assert election["candidates"][0]["call"] == 2


@pytest.mark.parametrize("legacy", [False, True])
def test_teacher_repair_returns_only_the_chosen_draft_and_rechecks_it_alone(tmp_path, legacy):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"3+4?"}')
    fixed = "3+4 = 7\n"
    endpoint = Endpoint(reply("five"), reply("six"), reply("eight"), reply("check addition\nREVISE_TEACHER A"),
                        reply(fixed), reply("sum verified\nPASS A"))
    if legacy:
        freeze_legacy_case(source, "1.11-teacher", 8, teacher_drafts=3)
    assert run_tutor_batch(endpoint, source, tmp_path, None, 8, teacher_drafts=3) == {"a": "review_passed"}
    offered = json.loads(endpoint.sent[3]["messages"][-1]["content"])["candidate_answers"]
    repair = endpoint.sent[4]["messages"]
    if legacy:
        assert repair[1:-1] == [{"role": "user", "content": "3+4?"}, {"role": "assistant", "content": offered["A"]}]
        assert repair[-1]["name"] == "reviewer" and "check addition" in repair[-1]["content"]
    else:
        assert repair[1:-2] == [{"role": "user", "content": "3+4?"}]
        assert_teacher_feedback(repair, offered["A"], "check addition")
        assert all(text not in str(repair) for key, text in offered.items() if key != "A")
    assert json.loads(endpoint.sent[5]["messages"][-1]["content"]) == {
        "question": "3+4?", "candidate_answers": {"A": fixed}}
    outcome = json.loads((tmp_path / "a/outcome.json").read_bytes())
    election = outcome["election"]
    assert election["selected"] is None and election["repair_base"] == election["order"]["A"]
    assert len(election["order"]) == 3 and outcome["teacher_work"] == fixed and outcome["student_answer"] == ""


@pytest.mark.parametrize("decision,status", [("REVISE_TEACHER A", "budget_exhausted"),
                                             ("REVISE_STUDENT A", "invalid_review"), ("PASS B", "invalid_review")])
def test_single_teacher_cannot_skip_review_or_spend_the_last_call_on_a_revision(tmp_path, decision, status):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"3+4?"}')
    endpoint = Endpoint(reply("six"), reply("check addition\n" + decision))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 3, teacher_drafts=1) == {"a": status}
    assert len(endpoint.sent) == 2


def test_existing_teacher_work_gets_one_model_verdict_even_with_a_false_equation(tmp_path):
    source = tmp_path / "cases.jsonl"
    question = "正数的下界是多少？"
    draft = "代入得\n" + r"$3y^2-44\ge 4\cdot16-44=4>0$。" + "\n下界是 4。"
    source.write_text(json.dumps(dict(case_id="a", question=question, teacher_work=draft)))
    endpoint = Endpoint(reply("代入得 4。\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 1, teacher_drafts=1) == {"a": "review_passed"}
    review, = endpoint.sent
    assert_demonstrated_review(review)
    assert json.loads(review["messages"][-1]["content"]) == {"question": question, "candidate_answers": {"A": draft}}
    saved = json.loads((tmp_path / "a/outcome.json").read_bytes())
    assert saved["calls"] == 1 and saved["teacher_work"] == draft
    assert saved["reviews"][0]["decision"] == "PASS"


def test_single_teacher_keeps_lessons_but_reviewer_sees_only_the_current_draft(tmp_path):
    source = tmp_path / "cases.jsonl"
    question = "求 3+4。\n说明理由。"
    source.write_text(json.dumps(dict(case_id="a", question=question, answer="held out")))
    prefix = tmp_path / "prefix.json"
    lessons = [{"role": "user", "content": "old lesson"}, {"role": "assistant", "content": "old solution"}]
    prefix.write_text(json.dumps({"messages": lessons}))
    old = "作差 $3-4=-1$。\n\n答案是 -1。"
    new = "  相加 $3+4=7$。\n\n答案是 7。\n"
    endpoint = Endpoint(calculation("sum", "3+4"), reply(old, reasoning_content="private reasoning"),
                        reply("我把加号看成了减号。\nREVISE_TEACHER A"), reply(new), reply("和为七。\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, prefix, 8, teacher_drafts=1) == {"a": "review_passed"}
    first, continued, review, repair, recheck = endpoint.sent
    assert first["tools"][0]["function"]["name"] == "calculate"
    assert continued["messages"][-1]["tool_call_id"] == "sum"
    assert repair["messages"][1:4] == [*lessons, {"role": "user", "content": question}]
    assert_teacher_feedback(repair["messages"], old, "我把加号看成了减号。")
    for request, draft in [(review, old), (recheck, new)]:
        assert_demonstrated_review(request)
        assert json.loads(request["messages"][-1]["content"]) == {
            "question": question, "candidate_answers": {"A": draft}}
    assert review["messages"][:-1] == recheck["messages"][:-1]
    assert "held out" not in str(endpoint.sent)
    assert "old lesson" not in str(review) and "private reasoning" not in str(review)
    assert run_tutor_batch(endpoint, source, tmp_path, prefix) == {"a": "review_passed"}
    assert len(endpoint.sent) == 5


def test_teacher_edition_pairs_revisions_without_learning_the_rejected_solution(tmp_path):
    from lib.bootstrap.tutor_dialogue import build_tutor_prefix

    source, batch = tmp_path / "cases.jsonl", tmp_path / "batch"
    source.write_text(json.dumps(dict(case_id="a", question="Compute 3+4?", answer="reference")))
    original = Endpoint(reply("3+4=8", reasoning_content="hidden"),
                        reply("I added one too many\nREVISE_TEACHER A"),
                        reply("3+4=7"), reply("Sum verified\nPASS A"))
    run_tutor_batch(original, source, batch, None, 4, teacher_drafts=1)
    trial = build_tutor_prefix(batch, tmp_path / "trial.json")
    assert trial["selection"] == "trial" and not trial["review_lessons"]
    edition = tmp_path / "edition.json"
    checked = build_tutor_prefix(batch, edition, selected=["a"], reviews=["a"])
    assert "hidden" not in str(checked) and "reference" not in str(checked)
    assert [m["content"] for m in checked["messages"]] == ["Compute 3+4?", "3+4=7"]
    assert "3+4=8" in checked["review_lessons"][0]["content"]
    assert checked["review_lessons"][1]["content"].endswith("REVISE_TEACHER A")
    assert checked["review_lessons"][3]["content"].endswith("PASS A")
    with pytest.raises(ValueError, match="history"):
        run_tutor_batch(Endpoint(), source, tmp_path / "repeat", edition, teacher_drafts=1)
    # A separately adjudicated false pass is never a correct teacher demonstration.
    flagged = tmp_path / "flagged.json"
    corrected = build_tutor_prefix(batch, flagged, false_passes={"a": "The draft lacks the requested units."})
    assert corrected["messages"] == []
    assert corrected["review_lessons"][1]["content"].endswith("REVISE_TEACHER A")
    assert corrected["sources"][0]["original_review"] == 4
    with pytest.raises(ValueError, match="history"):
        run_tutor_batch(Endpoint(), source, tmp_path / "leak", flagged, teacher_drafts=1)
    source.write_text(json.dumps(dict(case_id="b", question="Compute 3+5?")))
    followup = Endpoint(reply("3+5=8"), reply("Sum correct\nPASS A"))
    run_tutor_batch(followup, source, tmp_path / "new", edition, 2, teacher_drafts=1)
    teach, review = followup.sent
    assert "3+4=8" not in str(teach) and "3+4=7" in str(teach)
    assert review["messages"][-5:-1] == checked["review_lessons"]
    assert "tools" not in review and review["chat_template_kwargs"]["reasoning_effort"] == "high"
    child = build_tutor_prefix(tmp_path / "new", tmp_path / "child.json")
    assert child["parent"] == checked["sha256"] and child["review_lessons"] == checked["review_lessons"]
    assert child["messages"][:-2] == checked["messages"]
    edition.write_text(json.dumps({**checked, "messages": []}))
    with pytest.raises(ValueError, match="changed tutor lesson"):
        run_tutor_batch(Endpoint(), source, tmp_path / "new", edition)
    path = batch / "a" / "outcome.json"
    path.write_text(json.dumps({**json.loads(path.read_bytes()), "teacher_work": "a changed answer"}))
    with pytest.raises(ValueError, match="Changed lesson outcome"):
        build_tutor_prefix(batch, tmp_path / "untrusted.json")


def test_optional_notebook_can_disappear_without_changing_a_frozen_text_run(tmp_path):
    from pathlib import Path

    profile = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    source = tmp_path / "input.jsonl"
    source.write_text(json.dumps(dict(case_id="one", question="Compute 3+4.")))

    def missing():
        raise ValueError("not installed")

    endpoint = Endpoint(reply("7"), reply("Correct.\nPASS A"))
    run_tutor_batch(endpoint, source, tmp_path, None, task_profile=profile, notebook_factory=missing)
    assert all("tools" not in request for request in endpoint.sent)
    run_tutor_batch(Endpoint(), source, tmp_path, None, environment="auto",
                    notebook_factory=lambda: pytest.fail("must keep the frozen text mode"))
    with pytest.raises(ValueError, match="not installed"):
        run_tutor_batch(Endpoint(), source, tmp_path / "required", None, task_profile=profile,
                        environment="python", notebook_factory=missing)


def test_adaptive_blind_review_uses_examples_without_granting_execution_or_rewriting(tmp_path):
    from pathlib import Path

    profile = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    source = tmp_path / "draft.jsonl"
    draft = "Comparison\r\n\r\nBoth `x` and **y**\r\nwere tested.\r\n\r\n```py\nprint('**x**')\n```"
    case = dict(case_id="old", question="Explain the check.", teacher_work=draft, expected="private label")
    source.write_text(json.dumps(case))
    options = dict(task_profile=profile, teacher_drafts=1, environment="text")
    endpoint = Endpoint(reply("No recorded execution.\nREVISE_TEACHER"))
    run_tutor_batch(endpoint, source, tmp_path, None, 1, **options)
    review, = endpoint.sent
    assert_demonstrated_review(review)
    current = json.loads(review["messages"][-1]["content"])
    assert current == dict(question=case["question"], candidate_answers={"A": draft},
                           marked_passages={"A": {"3": "Both `x` and **y**\r\nwere tested."}},
                           execution={"available": [], "observations": []})
    assert "private label" not in str(review)
    verdict, = json.loads((tmp_path / "old/outcome.json").read_bytes())["reviews"]
    assert (verdict["decision"], verdict["label"]) == ("REVISE_TEACHER", "A")
    with pytest.raises(ValueError, match="one call"):
        run_tutor_batch(Endpoint(), source, tmp_path / "rewrite", None, 3, **options)


def test_imported_repair_is_opt_in_and_keeps_advice_out_of_the_next_review(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import tutor_experience
    from lib.contexts.workflows.infrastructure.tutor_dialogue_records import replay_teacher_case

    profile = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    source = tmp_path / "drafts.jsonl"
    question = "How many minutes in two hours? Give the calculation."
    rows = [dict(case_id="keep", question="One hour in minutes?", teacher_work="60"),
            dict(case_id="fix", question=question, teacher_work="2 x 60 = 100", expected="private marker")]
    source.write_text("\n".join(map(json.dumps, rows)))
    options = dict(task_profile=profile, environment="text", repair_existing=True)
    with pytest.raises(ValueError, match="three calls"):
        run_tutor_batch(Endpoint(), source, tmp_path / "short", None, 2, **options)
    approval = reply("Correct conversion.\nPASS A")
    advice = "The product is wrong. Drop the calculation too."
    endpoint = Endpoint(approval, reply(advice + "\nREVISE_TEACHER A"), reply("2 x 60 = 120"), approval)
    run_tutor_batch(endpoint, source, tmp_path, None, 3, **options)
    first, check, author, final = endpoint.sent
    assert json.loads(first["messages"][-1]["content"])["candidate_answers"] == {"A": "60"}
    assert json.loads(check["messages"][-1]["content"])["candidate_answers"] == {"A": rows[1]["teacher_work"]}
    messages = author["messages"]
    assert messages[-3:-1] == [dict(role="user", content=question), dict(role="assistant", content="2 x 60 = 100")]
    assert messages[-1]["name"] == "workflow" and advice in messages[-1]["content"]
    assert any(m.get("name") == "workflow" for m in messages[:-3])
    assert advice not in str(final) and "private marker" not in str(endpoint.sent)
    assert json.loads(final["messages"][-1]["content"])["candidate_answers"] == {"A": "2 x 60 = 120"}
    manifest = json.loads((tmp_path / "manifest.json").read_bytes())
    saved, _ = replay_teacher_case(tmp_path, manifest, manifest["cases"][1])
    assert saved["teacher_work"] == "2 x 60 = 120" and saved["status"] == "review_passed"
    with pytest.raises(ValueError, match="local teacher answer"):
        tutor_experience(tmp_path, "keep")
    source_roles = [m.get("source", m.get("role")) for m in tutor_experience(tmp_path, "fix")["messages"]]
    assert source_roles == ["user", "prior_draft", "fallible_review", "assistant", "fallible_review"]


def test_reasoning_only_local_draft_reserves_review_and_never_becomes_delivery(tmp_path):
    from pathlib import Path

    profile = Path(__file__).parents[1] / "configs/tutor-notice.json"
    source = tmp_path / "notice.jsonl"
    source.write_text(json.dumps(dict(case_id="x", question="今晚课程取消，发通知。")))
    empty = reply("", reasoning_content="private draft")
    endpoint = Endpoint(empty, reply("今晚课程取消。"), reply("符合记录。\nPASS A"))
    run_tutor_batch(endpoint, source, tmp_path / "ok", None, teacher_drafts=1, task_profile=profile, max_calls=3)
    first, recovered, review = endpoint.sent
    assert first["messages"][1:] == recovered["messages"][1:]
    assert "private draft" not in str([recovered, review])
    assert "今晚课程取消。" in str(review)
    run_tutor_batch(Endpoint(), source, tmp_path / "ok", None)

    repeated = Endpoint(empty, empty)
    run_tutor_batch(repeated, source, tmp_path / "bad", None, teacher_drafts=1, task_profile=profile)
    outcome = json.loads((tmp_path / "bad/x/outcome.json").read_bytes())
    assert outcome["status"] == "incomplete_output" and outcome["calls"] == 2
    assert not outcome["teacher_work"] and not outcome["reviews"]


def test_tutor_learning_binds_external_verdict_to_answer_without_trusting_a_false_pass(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.bootstrap.tutor_dialogue import learn_tutor_experience, tutor_experience

    source, batch = tmp_path / "problems.jsonl", tmp_path / "batch"
    source.write_text(json.dumps(dict(case_id="x", question="What is 8 + 3?")))
    endpoint = Endpoint(reply("10", reasoning_content="8 plus 2 makes 10."), reply("Fine.\nPASS A"))
    run_tutor_batch(endpoint, source, batch, None, teacher_drafts=1,
                    task_profile=Path(__file__).parents[1] / "configs/tutor-adaptive.json")
    preview = tutor_experience(batch, "x")
    calls = []
    def induce(episode):
        calls.append(episode)
        return {"memory": {"memory_items": ["Check omitted terms."]}, "upstream": [], "model_calls": []}

    bank = google_reasoning_bank_application(root=tmp_path, user_key="test")
    bank.inductor = SimpleNamespace(induce=induce, policy_identity=None)
    confirmation = dict(bank=bank, outcome="failure", evidence="8 + 3 is 11, not 10.",
                        manifest_sha256=preview["manifest_sha256"], answer_sha256=preview["answer_sha256"])
    for stale in ({"manifest_sha256": "stale"}, {"answer_sha256": "stale"}, {"evidence": ""}):
        with pytest.raises(ValueError):
            learn_tutor_experience(batch, "x", **{**confirmation, **stale})
    edition = learn_tutor_experience(batch, "x", **confirmation)
    assert edition["status"] == "candidate" and not bank.active()["scopes"]
    assert learn_tutor_experience(batch, "x", **confirmation)["id"] == edition["id"]
    episode, = calls
    assert episode["status"] == "fail" and episode["tutor_source"]["review_status"] == "review_passed"
    assert episode["think_list"] == ["8 plus 2 makes 10."] and confirmation["evidence"] in episode["feedback"]
    assert json.loads(episode["action_list"][0])["following_recorded_observations"][0]["source"] == "fallible_review"
    from lib.contexts.workflows.application.tutor_learning import select_tutor_memory
    memory = select_tutor_memory(edition, 1)
    trial = tmp_path / "trial"
    task = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    source.write_text(json.dumps(dict(case_id="b", question="Add three and nine.")))
    local = Endpoint(reply("12"), reply("Sum matches.\nPASS A"))
    run_tutor_batch(local, source, trial, None, teacher_drafts=1, task_profile=task, teacher_memory=memory)
    assert memory["text"] in local.sent[0]["messages"][0]["content"]
    assert memory["text"] not in str(local.sent[1]) and not bank.active()["scopes"]
    run_tutor_batch(Endpoint(), source, trial, None)
    with pytest.raises(ValueError, match="original task profile"):
        run_tutor_batch(Endpoint(), source, tmp_path / "mismatch", None, teacher_drafts=1,
                        task_profile=task.with_name("tutor-code.json"), teacher_memory=memory)


def test_tutor_matts_cli_replays_two_assessments_and_trials_one_candidate(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    from types import SimpleNamespace
    from lib import tutor_matts
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.contexts.workflows.application.tutor_learning import select_tutor_memory

    profile = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    source, form = tmp_path / "paper.jsonl", tmp_path / "checks" / "exercise.json"
    question = "The paper reports 7 positive cases in 10 sampled records. How many tested positive?"
    source.write_text(json.dumps(dict(case_id="x", question=question)))
    failed, passed = tmp_path / "first", tmp_path / "second"
    for run, answer in [(failed, "10"), (passed, "7")]:
        author = Endpoint(reply(answer, reasoning_content="I read the table."), reply("Looks fine.\nPASS A"))
        run_tutor_batch(author, source, run, None, task_profile=profile, environment="text")
    inspect = ["inspect", "--run", str(failed), "--run", str(passed), "--case", "x", "--output", str(form)]
    assert tutor_matts.main(inspect) == 0
    sheet = json.loads(form.read_bytes())
    assert "I read the table." not in str(sheet) and all(not Path(path).is_absolute() for path in sheet["runs"])
    a, b = sheet["attempts"]
    assert a["outcome"] == b["outcome"] == "" and a["review_status"] == b["review_status"] == "review_passed"
    a.update(outcome="failure", evidence="10 counts all sampled records.")
    b.update(outcome="success", evidence="The paper labels 7 cases positive.")
    form.write_text(json.dumps(sheet))
    with pytest.raises(FileExistsError):
        tutor_matts.main(inspect)

    calls = []
    lesson = "Distinguish sampled records from positive findings."
    responses = iter([lesson, "<no-new-memory/>"])

    class Client:
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **kwargs):
            calls.append(messages[-1]["content"])
            return next(responses)

    bank = google_reasoning_bank_application({"backend": "test", "model": "test"}, root=tmp_path / "library",
        user_key="fixture", client_factory=lambda binding: (Client(), "test"))
    monkeypatch.setattr(tutor_matts, "google_reasoning_bank_application", lambda *args, **kwargs: bank)
    learn = ["learn", "--assessments", str(form), "--model", "test", "--backend", "test"]
    capsys.readouterr()
    assert tutor_matts.main(learn) == 0
    summary = json.loads(capsys.readouterr().out)
    edition = bank.experience.get_version(summary["id"])
    assert summary["status"] == "candidate" and summary["upstream_memory_items"] == [lesson]
    assert edition["upstream"][0]["file"] == "WebArena/induce_scaling.py"
    assert [e["status"] for e in edition["episodes"]] == ["fail", "success"]
    assert all(e["think_list"] == ["I read the table."] for e in edition["episodes"])
    assert all(row["evidence"] in calls[0] for row in (a, b)) and "fallible_review" in calls[0]
    assert tutor_matts.main(learn) == 0 and len(calls) == 1
    capsys.readouterr()
    assert tutor_matts.main([*learn, "--parent", edition["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_update" and lesson in calls[1]
    assert len(bank.experience.list_versions("answer")) == 1 and not bank.active()["scopes"]

    with pytest.raises(ValueError, match="select_profile_specific_memory"):
        bank.activate("answer", edition["id"])
    foreign = [dict(e, tutor_source=dict(e["tutor_source"], profile_sha256="other")) for e in edition["episodes"]]
    with pytest.raises(ValueError, match="tutor_experience_profile_mismatch"):
        bank.learn_contrast("answer", [edition["episodes"][0], foreign[1]])
    with pytest.raises(ValueError, match="tutor_experience_parent_profile_mismatch"):
        bank.learn_contrast("answer", foreign, parent_id=edition["id"])
    assert not bank.active()["scopes"] and len(calls) == 2

    memory = select_tutor_memory(edition, 1)
    source.write_text(json.dumps(dict(case_id="y", question="Three out of eight tested negative. How many negative?")))
    local = Endpoint(reply("3"), reply("Count checked.\nPASS A"))
    run_tutor_batch(local, source, tmp_path / "trial", None, task_profile=profile,
                    environment="text", teacher_memory=memory)
    assert lesson in local.sent[0]["messages"][0]["content"] and lesson not in str(local.sent[1])
    assert question not in str(local.sent) and a["evidence"] not in str(local.sent)
    with pytest.raises(ValueError, match="original task profile"):
        run_tutor_batch(Endpoint(), source, tmp_path / "other", None, teacher_drafts=1,
                        task_profile=profile.with_name("tutor-code.json"), teacher_memory=memory)


def test_tutor_matts_requires_same_material_and_both_observed_outcomes_before_induction(tmp_path):
    from pathlib import Path
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.bootstrap.tutor_dialogue import inspect_tutor_contrast, learn_tutor_contrast

    profile = Path(__file__).parents[1] / "configs/tutor-notice.json"
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(dict(json.loads(profile.read_bytes()), teacher="Use an official tone.")))
    source = tmp_path / "notice.jsonl"
    first, second = tmp_path / "a", tmp_path / "b"
    for run, task, weekday, draft in [(first, profile, "Monday", "Closed Tuesday."),
                                     (second, profile, "Monday", "Closed Monday."),
                                     (tmp_path / "other", changed, "Monday", "Closed Monday."),
                                     (tmp_path / "edited", profile, "Tuesday", "Closed Wednesday.")]:
        source.write_text(json.dumps(dict(case_id="x", question=f"Announce the {weekday} closure.")))
        run_tutor_batch(Endpoint(reply(draft), reply("Checked.\nPASS A")), source, run, None,
                        teacher_drafts=1, task_profile=task)
    for other in (first, tmp_path / "other", tmp_path / "edited"):
        with pytest.raises(ValueError, match="distinct|same exercise"):
            inspect_tutor_contrast([first, other], "x")
    runs = [first, second]
    bank = google_reasoning_bank_application(root=tmp_path / "library", user_key="fixture",
        client_factory=lambda binding: pytest.fail("unconfirmed evidence should stop before inference"))
    for change in (dict(outcome="success"), dict(outcome="unknown"), dict(evidence="PASS A"),
                   dict(receipts=[]), dict(answer="Closed on Wednesday.")):
        form = inspect_tutor_contrast(runs, "x")
        a, b = form["attempts"]
        a.update(outcome="failure", evidence="Tuesday conflicts with the Monday closure.")
        b.update(outcome="success", evidence="The notice gives the requested Monday closure.")
        a.update(change)
        with pytest.raises(ValueError):
            learn_tutor_contrast(runs, "x", bank=bank, assessments=form)
    form = inspect_tutor_contrast(runs, "x")
    receipt = second / "x/01-teacher.json"
    receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), elapsed_seconds=1200)))
    with pytest.raises(ValueError, match="changed receipt"):
        learn_tutor_contrast(runs, "x", bank=bank, assessments=form)


def test_tutor_matts_keeps_pre_repair_reviews_with_each_attempt(tmp_path):
    from pathlib import Path
    from unittest.mock import Mock
    from lib.bootstrap.tutor_dialogue import inspect_tutor_contrast, learn_tutor_contrast

    source = tmp_path / "drafts.jsonl"
    source.write_text(json.dumps(dict(case_id="x", question="Hours in two days?", teacher_work="2")))
    runs = [tmp_path / "a", tmp_path / "b"]
    profile = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    for run, advice, answer in [(runs[0], "Use twelve-hour days.", "24"), (runs[1], "Use 24 hours.", "48")]:
        author = Endpoint(reply(advice + "\nREVISE_TEACHER A"), reply(answer), reply("Checked.\nPASS A"))
        run_tutor_batch(author, source, run, None, task_profile=profile, environment="text", repair_existing=True)
    form = inspect_tutor_contrast(runs, "x")
    form["attempts"][0].update(outcome="failure", evidence="24 hours cover a single day.")
    form["attempts"][1].update(outcome="success", evidence="2 times 24 gives 48 hours.")
    bank = Mock()
    learn_tutor_contrast(runs, "x", bank=bank, assessments=form)
    scope, (a, b) = bank.learn_contrast.call_args.args
    assert scope == "answer" and a["query"] == b["query"] and "prior_draft" in a["query"]
    assert "Use twelve-hour days." in a["action_list"][0] and "Use twelve-hour days." not in str(b)
    assert "Use 24 hours." in b["action_list"][0] and "Use 24 hours." not in str(a)


def test_solo_binding_requires_unambiguous_review_and_preserves_old_protocols():
    from lib.contexts.workflows.application.tutor_dialogue import _review

    approval = "The values and units agree.\nPASS"
    assert _review(approval, {"A"}) is None
    assert _review(approval, {"A"}, bind_single=True)["label"] == "A"
    assert _review(approval, {"A", "B"}, bind_single=True) is None
    short = "Unsupported claim.\nREVISE A"
    single = dict(bind_single=True, accept_labeled_revise=True)
    assert _review(short, {"A"}, bind_single=True) is None
    assert _review(short, {"A"}, **single)["decision"] == "REVISE_TEACHER"
    assert _review(short, {"A", "B"}, **single) is None
    for invalid in ("REVISE A", "Reason\nREVISE B", short + "\nPASS A", approval + " A\nREVISE A"):
        assert _review(invalid, {"A"}, **single) is None
    for invalid in ("PASS", approval + " B", "REVISE_TEACHER A\n" + approval, "PASS\n" + approval):
        assert _review(invalid, {"A"}, bind_single=True) is None


def test_same_question_respects_agent_capabilities_and_real_receipts(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import build_tutor_prefix
    from lib.bootstrap.tutor_export import inspect_tutor

    profile = Path(__file__).parents[1] / "configs/tutor-adaptive.json"
    source, batch = tmp_path / "questions.jsonl", tmp_path / "mixed"
    question = "How many subsets of a two-element set?"
    source.write_text("\n".join(json.dumps(dict(case_id=key, question=question, available_tools=allowed))
                                for key, allowed in [("online", ["check_python"]), ("offline", [])]))
    check = reply(None, finish="tool_calls", tool_calls=[{
        "id": "py", "type": "function",
        "function": {"name": "check_python", "arguments": json.dumps({"code": "2**2"})}}])
    approve = reply("Both elements independently in or out.\nPASS A")
    endpoint = Endpoint(check, reply("Four."), reply("All subsets accounted for.\nPASS\n\nA"),
                        reply("Two?"), reply("Each element has two states.\nREVISE_TEACHER\n\nA"),
                        reply("Four subsets."), approve)
    opts = dict(teacher_drafts=1, task_profile=profile, notebook=lambda code: "4", environment="python")
    assert run_tutor_batch(endpoint, source, batch, None, 5, **opts) == {
        "online": "review_passed", "offline": "review_passed"}
    first, continuation, reviewer, *offline = endpoint.sent
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    assert_demonstrated_review(reviewer)
    assert first["messages"][-1] == offline[0]["messages"][-1] == {"role": "user", "content": question}
    assert [t["function"]["name"] for t in first["tools"]] == ["check_python"]
    assert continuation["messages"][-1]["tool_call_id"] == "py"
    assert all("tools" not in request for request in endpoint.sent[1:])
    assert "2**2" not in str(offline)
    assert json.loads(reviewer["messages"][-1]["content"])["execution"]["observations"][0]["value"] == "4"
    rows = list(inspect_tutor([batch], []))
    assert [(row["agent_mode"], row["python_runs"]) for row in rows] == [("python", 1), ("text", 0)]
    draft = tmp_path / "examples.json"
    build_tutor_prefix(batch, draft, selected=["online"], reviews=["online"])
    with pytest.raises(ValueError, match="different agent environment"):
        run_tutor_batch(Endpoint(), source, tmp_path / "new", draft, teacher_drafts=1, task_profile=profile,
                        environment="text")


def test_archived_code_lesson_requires_matching_draft_and_is_adapted_to_tool_access(tmp_path):
    from lib.bootstrap.tutor_dialogue import build_tutor_prefix

    source = tmp_path / "cases.jsonl"
    source.write_text(json.dumps(dict(case_id="a", question="Compute 3+4?")))
    check = reply(None, finish="tool_calls", tool_calls=[{
        "id": "book", "type": "function", "function": {
            "name": "check_python", "arguments": json.dumps({"code": "sum([3, 4])"})}}])
    legacy = Endpoint(reply("3+4=7"), check, reply("Recomputed\nPASS A"))
    freeze_legacy_case(source, "1.18.1-comparison", 3, teacher_drafts=1, notebook="monty/1.7.0")
    run_tutor_batch(legacy, source, tmp_path, None, 3, teacher_drafts=1, notebook=lambda code: "7")
    for directory, solution in [("same", "3+4=7"), ("other", "It is seven.")]:
        endpoint = Endpoint(reply(solution), reply("Verified\nPASS A"))
        run_tutor_batch(endpoint, source, tmp_path / directory, None, 2, teacher_drafts=1)
    prefix = tmp_path / "lessons.json"
    options = dict(selected=["a"], scopes={"book": "Only the sum."}, checks=tmp_path)
    with pytest.raises(ValueError, match="does not match"):
        build_tutor_prefix(tmp_path / "other", prefix, **options)
    build_tutor_prefix(tmp_path / "same", prefix, **options)
    source.write_text(json.dumps(dict(case_id="b", question="Compute 3+5?")))
    for directory, notebook in [("on", lambda code: pytest.fail("unexpected execution")), ("off", None)]:
        endpoint = Endpoint(reply("Eight."), reply("Verified\nPASS A"))
        run_tutor_batch(endpoint, source, tmp_path / directory, prefix, 3, teacher_drafts=1, notebook=notebook)
        teacher, reviewer = endpoint.sent
        assert ("sum([3, 4])" in str(teacher)) == (notebook is not None)
        assert "Only the sum." in str(teacher) and "Only the sum." not in str(reviewer)
        assert "tools" not in reviewer
    # Current teachers can contribute checks too, without importing an older reviewer batch.
    check["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps({"code": "sum([3, 5])"})
    author = Endpoint(check, reply("3+5=8"), reply("Sum verified\nPASS A"))
    run_tutor_batch(author, source, tmp_path / "own", None, 3, teacher_drafts=1, notebook=lambda code: "8")
    own = build_tutor_prefix(tmp_path / "own", tmp_path / "child.json", selected=["b"],
                             scopes={"book": "Verifies the sum."})
    assert own["sources"][0]["checks"][0]["author"] == "teacher"
    next((tmp_path / "a").glob("notebook-*.json")).unlink()
    with pytest.raises(RuntimeError, match="Missing notebook receipt"):
        build_tutor_prefix(tmp_path / "same", tmp_path / "unverified.json", **options)


def test_single_teacher_compares_original_conditions_and_repairs_only_this_case(tmp_path):
    source = tmp_path / "cases.jsonl"
    question = "抛硬币，正反正正或反正正反先出现，写出对应符号。"
    source.write_text(json.dumps(dict(case_id="a", question=question, answer="secret-key")))
    prefix = tmp_path / "prefix.json"
    prefix.write_text(json.dumps({"messages": [{"role": "user", "content": "unrelated lesson"},
                                               {"role": "assistant", "content": "old work"}]}))
    old, new = "HH 与 THTH", "正为 H，反为 T，结果为 HTHH 与 THHT。"
    check = reply(None, finish="tool_calls", tool_calls=[{
        "id": "calc", "type": "function",
        "function": {"name": "check_python", "arguments": json.dumps({"code": "len('HH')"})}}])
    endpoint = Endpoint(reply(old), check, reply("第一个序列丢了两个位置。\nREVISE_TEACHER A"),
                        reply(new), reply("题面「正反正正」与稿中「正为 H」一致，末答「HTHH 与 THHT」完整。\nPASS A"))
    executed = []

    def notebook(code):
        executed.append(code)
        return "2"

    freeze_legacy_case(source, "1.18.1-comparison", 5, prefix=prefix, teacher_drafts=1, notebook="monty/1.7.0")
    assert run_tutor_batch(endpoint, source, tmp_path, prefix, 5, teacher_drafts=1,
                           notebook=notebook) == {"a": "review_passed"}
    first, review, continuation, repair, final = [r["messages"] for r in endpoint.sent]
    assert "unrelated lesson" in str(first) and repair[1:-2] == first[1:]
    assert "unrelated lesson" not in str([review, continuation, final])
    assert "secret-key" not in str(endpoint.sent)
    assert [s["heads_tails"] for s in json.loads(review[1]["content"])["symbols"]] == ["HTHH", "THHT"]
    assert json.loads(continuation[-1]["content"])["value"] == "2"
    assert repair[-3:-1] == [{"role": "user", "content": question}, {"role": "assistant", "content": old}]
    assert repair[-1]["name"] == "reviewer"
    assert json.loads(repair[-1]["content"])["reviewer_checks"][0]["value"] == "2"
    material = json.loads(final[1]["content"])
    assert material["candidate_answers"] == {"A": "[D1] " + new} and material["previous"]["draft"] == old
    run_tutor_batch(endpoint, source, tmp_path, prefix, 5, notebook=notebook)
    assert len(endpoint.sent) == 5 and executed == ["len('HH')"]
    receipt = next((tmp_path / "a").glob("notebook-*.json"))
    receipt.unlink()
    with pytest.raises(RuntimeError, match="Missing notebook receipt"):
        run_tutor_batch(endpoint, source, tmp_path, prefix, 5, notebook=notebook)
    assert executed == ["len('HH')"]


def test_repeated_teacher_repairs_keep_checks_attributed_without_repeating_them(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text(json.dumps(dict(case_id="a", question="比较HTHH和THHT的长度。")))
    freeze_legacy_case(source, "1.18.1-comparison", 8, teacher_drafts=1)
    endpoint = Endpoint(calculation("teacher", "2+1"), reply("3"),
                        calculation("reviewer", "2+2"), reply("漏掉一位\nREVISE_TEACHER A"),
                        reply("HTHH 长度 4"), reply("第二串呢\nREVISE_TEACHER A"),
                        reply("HTHH 和 THHT 长度都是 4"),
                        reply("题面「HTHH」稿中「THHT」末答「长度都是 4」\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 8, teacher_drafts=1) == {"a": "review_passed"}
    for call in endpoint.sent[4:]:
        material = json.loads(call["messages"][-1]["content"])
        assert [s["literal"] for s in material["symbols"]] == ["HTHH", "THHT"]
        assert [(c["call"], c["value"]) for c in material["teacher_checks"]] == [(1, "3")]
        assert [(c["call"], c["value"]) for c in material["reviewer_checks"]] == [(3, "4")]
    second_repair = endpoint.sent[6]["messages"]
    assert [m["content"] for m in second_repair if m["role"] == "assistant"] == ["3", "HTHH 长度 4"]
    assert [json.loads(m["content"])["feedback"] for m in second_repair
            if m.get("name") == "reviewer"] == ["漏掉一位", "第二串呢"]
    assert sum("teacher_checks" in m["content"] for m in second_repair) == 1
    assert "不要代写解稿" in endpoint.sent[7]["messages"][0]["content"]


def test_single_teacher_cannot_pass_using_reviewers_own_conclusion(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"Compute 3+4"}')
    freeze_legacy_case(source, "1.18.1-comparison", 2, teacher_drafts=1)
    endpoint = Endpoint(reply("3+4 gives 6"), reply("题面「3+4」稿中「3+4」末答「7」。\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 2, teacher_drafts=1) == {"a": "invalid_review"}
    assert json.loads((tmp_path / "a/outcome.json").read_bytes())["election"]["selected"] is None


def test_teacher_repairs_delivery_despite_reviewer_calculating_a_correct_total(tmp_path):
    question = "共有多少个整数对？请给出递推方法，并证明没有遗漏和重复。"
    source = tmp_path / "cases.jsonl"
    source.write_text(json.dumps(dict(case_id="a", question=question)))
    freeze_legacy_case(source, "1.18.1-comparison", 5, teacher_drafts=1)
    old = "The answer is 30 pairs. The two chains have fifteen terms each. Tool checks confirm the largest ones."
    new = "两条链各有十五项。\n\n" + r"$$15+15=\boxed{30}.$$"
    endpoint = Endpoint(reply(old), calculation("review", "15+15"),
                        reply("题面「Q1」稿中「D1」末答「D1」\nPASS A"), reply(new),
                        reply("题面「Q1」稿中「D1」末答「D3」\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 5, teacher_drafts=1) == {"a": "review_passed"}
    outcome = json.loads((tmp_path / "a/outcome.json").read_bytes())
    first, last = outcome["reviews"]
    assert first["model_decision"] == "PASS" and first["decision"] == "REVISE_TEACHER"
    assert "中文" in first["feedback"] and "工具" in first["feedback"]
    feedback = json.loads(endpoint.sent[3]["messages"][-1]["content"])
    assert feedback["sender"] == "delivery_check" and feedback["teacher_checks"] == []
    assert feedback["reviewer_checks"][0]["value"] == "30"
    assert last["evidence"] == {"题面": [question], "稿中": [new.splitlines()[0]], "末答": [new.splitlines()[2]]}
    assert outcome["teacher_work"] == new and outcome["calls"] == 5


def test_indexed_comparison_cannot_cite_another_source_or_missing_line():
    from lib.contexts.workflows.domain.tutor_comparison import CitationFormat, check_comparison

    policy = dict(citations=CitationFormat.NORMALIZED_LABELS)
    for bad in ("Q1", "D2", "D4", "D0"):
        assert check_comparison(f"题面「Q1」稿中「{bad}」末答「D3」", "求和", "1+1\n\n2", **policy) is None
    assert check_comparison("题面「Q1」稿中「D1」末答「D3」", "求和", "1+1\n\n2") is None
    refs = "核对依据：条件 Q1；关键推导 D1–D2 及列举计数 D3–D4；末答 D5。"
    source = "定义\n递推\n首项\n计数\n结论"
    assert check_comparison("条件（Q1） 关键推导（D2） 末答（D5）", "题目", source, **policy) == {
        "题面": ["题目"], "稿中": ["递推"], "末答": ["结论"]}
    assert check_comparison(refs, "题目", source, **policy)["稿中"] == ["定义\n递推", "首项\n计数"]
    for bad in ("D2–D1", "D1–D6", "D1–Q1"):
        assert check_comparison(refs.replace("D1–D2", bad), "题目", source, **policy) is None


def test_calculator_value_does_not_establish_membership_in_a_sequence():
    from lib.contexts.workflows.domain.tutor_delivery import disputed_delivery

    question = "列出数列中的数。"
    verification = "抽查 $4×6−1=23$，与所列项吻合。"
    receipt = [{"value": "23"}]
    dispute = "验算正确，但 23 并不出现在所列项中。"
    assert disputed_delivery(question, verification, receipt, dispute)
    assert not disputed_delivery(question, "1,6,23\n" + verification, receipt, dispute)
    assert not disputed_delivery(question, verification, receipt, "答案正确。")
    assert disputed_delivery(question, "修正旧稿中的问题。", [], "")
    assert not disputed_delivery("请修正旧稿。", "修正旧稿中的问题。", [], "")


def test_review_cannot_substitute_its_own_corrected_arithmetic_for_a_failed_bound(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text(json.dumps({"case_id": "a", "question": "正数的下界是多少？"}))
    freeze_legacy_case(source, "1.18.1-comparison", 4, teacher_drafts=1)
    draft = r"由 $k_n=2y_{n-1}$ … 换个方法。$k'<$ 且 $3y^2-44\ge 4\cdot16-44=4>0$"
    fixed = "当整数 y 不小于 4 时，\n" + r"$3y^2-44\ge 3\cdot16-44=4>0$。" + "\n下界是 4。"
    endpoint = Endpoint(reply(draft), reply("代入得 4\n题面「Q1」稿中「D1」末答「D1」\nPASS A"),
                        reply(fixed), reply("有界且可取到。\n本题条件（Q1） 关键推导（D2） 明确答案（D3）\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4, teacher_drafts=1) == {"a": "review_passed"}
    material = json.loads(endpoint.sent[1]["messages"][1]["content"])
    assert material["verify_transitions"] == ["$k_n=2y_{n-1}$"]
    assert len(material["delivery_issues"]) == 2
    first, last = json.loads((tmp_path / "a/outcome.json").read_bytes())["reviews"]
    assert first["decision"] == "REVISE_TEACHER" and r"4\cdot16-44=4" in first["feedback"]
    assert "$k'<$" in first["feedback"] and "20" in first["feedback"]
    assert last["evidence"]["稿中"] == [fixed.splitlines()[1]]


def test_delivery_checks_respect_requested_language_and_distinguish_tool_proposals():
    from lib.contexts.workflows.domain.tutor_delivery import delivery_issues

    q = "请用英文说明为什么两条链不相交。"
    assert not delivery_issues(q, "The predecessor is unique. I did not run Python.", [])
    assert not delivery_issues("请用中文回答。", r"$x=2$。可用 Python 验证。", [])
    assert not delivery_issues(q, "I ran Python and the remainder is zero.", [{"value": 0}])
    assert delivery_issues(q, "I ran Python and the remainder is zero.", [{"error": "timeout"}])


def test_review_cites_original_display_math_without_accepting_a_different_equation():
    from lib.contexts.workflows.domain.tutor_comparison import check_comparison

    original = r"$$\#\{\text{锐角三角形}\}=1140-968=\boxed{172}.$$"
    feedback = r"题面「计数」稿中「$\#\\{\\text{锐角三角形}\\}=1140-968=\\boxed{172}$」末答「172」"
    assert check_comparison(feedback, "计数", original)["稿中"] == [original]
    assert check_comparison(feedback.replace("-968", "+968"), "计数", original) is None
    assert check_comparison("题面「计数」稿中「$72$」末答「172」", "计数", original) is None
    original = r"$$\tfrac{62}{9}.$$ 答案：$\dfrac{256}{21}$"
    review = r"题面「期望」稿中「$\\tfrac{62}9$」末答「答案：$\\dfrac{256}{21}$」"
    assert check_comparison(review, "期望", original)["稿中"] == [r"$$\tfrac{62}{9}.$$"]
    assert check_comparison(review.replace("62}9", "62}91"), "期望", original) is None
    assert check_comparison(review.replace("答案", "反例"), "期望", original) is None


def test_teacher_can_correct_a_running_but_wrong_check_before_final_review(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"Compute 3+4"}')
    freeze_legacy_case(source, "1.18.1-comparison", 6, teacher_drafts=1)
    endpoint = Endpoint(reply("3-4=-1"), reply("Wrong sign\nREVISE_TEACHER A"),
                        calculation("wrong", "3-4"), calculation("fixed", "3+4"),
                        reply("3+4=7"), reply("题面「3+4」稿中「3+4」末答「7」\nPASS A"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 6, teacher_drafts=1) == {"a": "review_passed"}
    assert json.loads(endpoint.sent[3]["messages"][-1]["content"])["more_tools_available"]
    assert not any("tools" in req for req in endpoint.sent[4:])
    final = json.loads(endpoint.sent[-1]["messages"][-1]["content"])
    assert [c["value"] for c in final["teacher_checks"]] == ["-1", "7"]


@pytest.mark.parametrize("legacy_version", [None, "1.9-election", "1.10-election"])
def test_election_reuses_answer_and_delivers_exact_pick_without_rewriting(tmp_path, legacy_version):
    source = tmp_path / "cases.jsonl"
    source.write_text(json.dumps(dict(case_id="a", question="How many?", teacher_work="working draft",
                                      student_answer="prior delivery", answer="hidden key")))
    endpoint = Endpoint(reply("    new draft\n"), reply("other draft"), reply("verified\nPASS B"))
    if legacy_version:
        freeze_legacy_case(source, legacy_version, 3, answers=3)
    assert run_tutor_batch(endpoint, source, tmp_path, None, 3, answers=3) == {"a": "review_passed"}
    if legacy_version:
        assert [m["role"] for m in endpoint.sent[-1]["messages"]] == ["system", "user"]
    else:
        assert_demonstrated_review(endpoint.sent[-1])
    assert all("prior delivery" not in str(req) for req in endpoint.sent[:2])
    assert "new draft" not in str(endpoint.sent[1])
    question = json.loads(endpoint.sent[-1]["messages"][-1]["content"])
    assert set(question) == {"question", "candidate_answers"}
    assert set(question["candidate_answers"].values()) == {"prior delivery", "    new draft\n", "other draft"}
    outcome = json.loads((tmp_path / "a/outcome.json").read_bytes())
    assert outcome["student_answer"] == question["candidate_answers"]["B"]
    assert outcome["election"]["selected"] == outcome["election"]["order"]["B"]
    assert [c["call"] for c in outcome["election"]["candidates"]] == [0, 1, 2]
    run_tutor_batch(endpoint, source, tmp_path, None, 3)
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(endpoint, source, tmp_path, None, 3, answers=2)
    assert len(endpoint.sent) == 3


def test_no_winner_fixes_only_the_returned_draft_then_reviews_once(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"3+4?"}')
    endpoint = Endpoint(reply("sum"), reply("5"), reply("6"), reply("recheck\nREVISE_STUDENT A"),
                        reply("7"), reply("correct\nPASS"))
    run_tutor_batch(endpoint, source, tmp_path, None, 6, answers=2)
    outcome = json.loads((tmp_path / "a/outcome.json").read_bytes())
    assert outcome["student_answer"] == "7" and outcome["status"] == "review_passed"
    assert outcome["election"]["selected"] is None
    assert outcome["election"]["repair_base"] == outcome["election"]["order"]["A"]
    assert json.loads(endpoint.sent[-1]["messages"][-1]["content"]) == {"question": "3+4?", "student_answer": "7"}


@pytest.mark.parametrize("verdict", ["verified\nPASS B", "verified\nPASS", "PASS A\nreason\nPASS A"])
def test_duplicate_candidates_cannot_win_under_an_absent_or_ambiguous_label(tmp_path, verdict):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"3+4?"}')
    endpoint = Endpoint(reply("sum"), reply("7"), reply("7"), reply(verdict))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4, answers=2) == {"a": "invalid_review"}
    assert "tools" not in endpoint.sent[0]
    assert json.loads(endpoint.sent[3]["messages"][-1]["content"])["candidate_answers"] == {"A": "7"}


def test_election_checks_entire_batch_capacity_and_mode_before_dispatch(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"a","question":"1","teacher_work":"w"}\n{"case_id":"b","question":"2"}')
    endpoint = Endpoint()
    with pytest.raises(ValueError, match="Too few"):
        run_tutor_batch(endpoint, source, tmp_path, None, 4, answers=3)
    with pytest.raises(ValueError, match="answer review"):
        run_tutor_batch(endpoint, source, tmp_path, None, 8, answers=2, review_mode="full")
    with pytest.raises(ValueError, match="student answers"):
        run_tutor_batch(endpoint, source, tmp_path, None, 8, teacher_drafts=2, answers=2)
    with pytest.raises(ValueError, match="existing solutions"):
        run_tutor_batch(endpoint, source, tmp_path, None, 8, teacher_drafts=2)
    source.write_text(json.dumps(dict(case_id="t", question="q", teacher_work="w",
                                      student_answer="<tool_call>calculate(0)</tool_call>")))
    with pytest.raises(ValueError, match="unexecuted tool"):
        run_tutor_batch(endpoint, source, tmp_path, None, 8, answers=2)
    assert endpoint.sent == [] and not (tmp_path / "manifest.json").exists()


def test_review_compares_actual_labels_and_leaves_time_for_a_complete_revision(tmp_path):
    source = tmp_path / "tasks.jsonl"
    source.write_text(json.dumps(dict(case_id="c", question="Find M", teacher_work="**Top row:** a,b",
                                      student_answer="**First column:** a,b")))
    freeze_legacy_case(source, "1.7", 5)
    endpoint = Endpoint(calculation("x", "1+1"), reply("The label does not match, but this is minor.\nPASS"),
                        reply("wrong label\nREVISE_STUDENT"), reply("First row is a,b"),
                        reply("corrected\nPASS"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 5, review_mode="full") == {"c": "review_passed"}
    material = json.loads(endpoint.sent[0]["messages"][-1]["content"])
    assert material["distinct_claims"]["student"] == [{"line": 1, "quote": "**First column:** a,b"}]
    assert "tools" not in endpoint.sent[1]
    assert "tools" not in endpoint.sent[2]
    assert endpoint.sent[2]["messages"][-2]["role"] == "assistant"
    assert "wrong label" in endpoint.sent[3]["messages"][0]["content"]
    assert "First column" not in json.dumps(endpoint.sent[-1])


@pytest.mark.parametrize("feedback", ["称呼与定义不符，但只是措辞问题。",
                                      "措辞略松，准确说法是由其他条件推出，但不影响答案。"])
def test_disputed_release_cannot_loop_or_silently_pass(tmp_path, feedback):
    source = tmp_path / "tasks.jsonl"
    source.write_text('{"case_id":"a","question":"q","teacher_work":"t","student_answer":"s"}')
    freeze_legacy_case(source, "1.7", 8)
    disputed = reply(feedback + "\nPASS")
    endpoint = Endpoint(disputed, disputed)
    assert run_tutor_batch(endpoint, source, tmp_path, None, 8, review_mode="full") == {"a": "review_conflict"}
    assert len(endpoint.sent) == 2


def test_unfinished_product_returns_to_its_author_before_model_review(tmp_path):
    source = tmp_path / "tasks.jsonl"
    fragment = r"$\sin x-\sin(60-x)\cdot\!$"
    source.write_text(json.dumps(dict(case_id="p", question="Explain", teacher_work="Check: " + fragment,
                                      student_answer="old answer")))
    freeze_legacy_case(source, "1.7", 4)
    endpoint = Endpoint(reply(r"$a\cdot b$"), reply(r"$a\times b$"), reply("verified\nPASS"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4, review_mode="full") == {"p": "review_passed"}
    actual = json.loads((tmp_path / "p/outcome.json").read_bytes())
    assert actual["reviews"][0]["errors"] == [{"offset": 7, "text": fragment}]
    assert "tools" not in endpoint.sent[0]
    assert "old answer" not in json.dumps(endpoint.sent[1])


@pytest.mark.parametrize("verdict", [reply("unsure\nPASS", finish="length"), reply("PASS"), reply("error\nNOT PASS"), reply("PASS\nwrong proof"),
                                     reply("PASS\nwrong proof\nREVISE_TEACHER"), reply("ok\nPASS", role="user")])
def test_incomplete_or_ambiguous_verdict_cannot_release(tmp_path, verdict):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"q","question":"a","teacher_work":"b","student_answer":"c"}')
    status = run_tutor_batch(Endpoint(verdict), source, tmp_path, None, 8)
    assert status["q"] in {"invalid_review", "incomplete_output"}


def test_calculator_checks_what_was_written_even_when_final_count_is_right(tmp_path):
    source = tmp_path / "tasks.jsonl"
    wrong = r"$$720 - 720 + 3\cdot 48 = 576 \text{ bad},\qquad 720 - 576 = 144.$$"
    source.write_text(json.dumps(dict(case_id="c", question="How many?", teacher_work=wrong, student_answer="144")))
    endpoint = Endpoint(reply("720 - 3*48 = 576 bad"), reply("720 - 576 = 144"), reply("counts agree\nPASS"))
    prefix = tmp_path / "prefix.json"
    prefix.write_text(json.dumps({"messages": [{"role": "user", "content": "old lesson"},
                                               {"role": "assistant", "content": "used run_python"}]}))
    freeze_legacy_case(source, "1.7", 3, prefix=prefix)
    run_tutor_batch(endpoint, source, tmp_path, prefix, 3, review_mode="full")
    result = json.loads((tmp_path / "c/outcome.json").read_bytes())
    assert result["status"] == "review_passed" and result["calls"] == 3
    assert result["reviews"][0]["errors"][0]["values"] == ["144", "576"]
    assert endpoint.sent[0]["messages"][-1]["name"] == "calculator"
    assert "tools" not in endpoint.sent[0] and "run_python" not in json.dumps(endpoint.sent[0])
    assert [m["content"] for m in endpoint.sent[0]["messages"][1:-1]] == ["How many?", wrong]


def test_recover_from_an_unsupported_calculator_request_in_the_same_review(tmp_path):
    source = tmp_path / "tasks.jsonl"
    source.write_text('{"case_id":"d","question":"area","teacher_work":"12 squared","student_answer":"144"}')
    freeze_legacy_case(source, "1.8-answer", 3)
    endpoint = Endpoint(calculation("x", "((0,1),(1,0))"), calculation("y", "12**2"), reply("area fits\nPASS"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 3) == {"d": "review_passed"}
    assert "tools" in endpoint.sent[1]
    assert "tools" not in endpoint.sent[2]
    assert json.loads(endpoint.sent[2]["messages"][-1]["content"])["value"] == "144"


def test_textual_tool_markup_is_archived_but_never_executed_or_delivered(tmp_path):
    source = tmp_path / "tasks.jsonl"
    source.write_text('{"case_id":"m","question":"How many?"}')
    endpoint = Endpoint(reply("<tool_call>run_python</tool_call>"), reply("3 + 4 = 7"),
                        reply("seven"), reply("sum agrees\nPASS"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4) == {"m": "review_passed"}
    assert "tools" not in endpoint.sent[1]
    assert "run_python" not in json.dumps(endpoint.sent[1:])
    assert "run_python" in (tmp_path / "m/01-teacher.json").read_text(encoding="utf-8")
    assert not json.loads((tmp_path / "m/outcome.json").read_bytes())["observations"]


def test_math_conversation_keeps_review_and_tool_instructions_out_of_author_history(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import build_tutor_prefix

    profile = Path(__file__).parents[1] / "configs/tutor-math.json"
    task = json.loads(profile.read_bytes())
    source, run, prefix = tmp_path / "in.jsonl", tmp_path / "run", tmp_path / "history.json"
    first = "How many odd numbers are there from 1 to 6?"
    source.write_text(json.dumps(dict(case_id="odd", question=first)))
    endpoint = Endpoint(reply("Two"), reply("Five also counts.\nREVISE_TEACHER A"),
                        reply("1, 3 and 5 give three."), reply("All counted.\nPASS A"))
    options = dict(task_profile=profile, teacher_drafts=1, environment="text")
    run_tutor_batch(endpoint, source, run, None, **options)
    build_tutor_prefix(run, prefix, selected=["odd"], reviews=["odd"])
    next_question = "What is the sum of the first four positive odd integers?"
    source.write_text(json.dumps(dict(case_id="sum", question=next_question)))
    follow = Endpoint(reply("1 + 3 + 5 + 7 = 16."), reply("Correct.\nPASS A"))
    run_tutor_batch(follow, source, tmp_path / "follow", prefix, **options)
    request, review = follow.sent
    assert request["messages"] == [
        {"role": "system", "content": task["teacher"]},
        {"role": "user", "content": first},
        {"role": "assistant", "content": "1, 3 and 5 give three."},
        {"role": "user", "content": next_question},
    ]
    assert "tools" not in request
    assert any("Five also counts." in m["content"] for m in review["messages"])
    task["tools"] = ["calculate"]
    modified = tmp_path / "with-tools.json"
    modified.write_text(json.dumps(task))
    with pytest.raises(ValueError, match="empty tool list"):
        run_tutor_batch(Endpoint(), source, tmp_path / "tools", None, task_profile=modified, teacher_drafts=1)


def test_natural_reflection_and_copied_opening_have_different_next_turns(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_continuation, preview_tutor_reasoning_edit

    profile = Path(__file__).parents[1] / "configs/tutor-math.json"
    opening = json.loads(profile.read_bytes())["teacher"]
    source = tmp_path / "question.jsonl"
    question = "What is seven squared?"
    source.write_text(json.dumps(dict(case_id="square", question=question)))
    options = dict(task_profile=profile, teacher_drafts=1, environment="text")
    answer = r"Seven times seven gives \boxed{49}."
    reflection = "注意的地方是平方和乘二不同。这里的言辞要如何解释才清楚？"
    before = "I need to multiply seven by itself. "
    after = "That gives 7 × 7 = 49."
    attributed = f'The system prompt says "{opening}". '
    for label, trace, text in (("reflect", reflection, answer),
                               ("repeat", before + attributed + after, answer),
                               ("visible", reflection, opening + answer)):
        run = tmp_path / label
        endpoint = Endpoint(reply(text, reasoning_content=trace), reply("Correct.\nPASS A"))
        run_tutor_batch(endpoint, source, run, None, **options)
        path = run / "next.json"
        plan = prepare_tutor_continuation(run, path, case_id="square")
        preview = preview_tutor_reasoning_edit(run, case_id="square")
        if label == "repeat":
            assert preview["derived_reasoning"] == before + after
            assert preview["patch"]["semantic_status"] == "not_assessed"
            original = json.loads((run / "square/01-teacher.json").read_bytes())
            assert original["response"]["choices"][0]["message"]["reasoning_content"] == trace
        else:
            assert "derived_reasoning" not in preview
        assert len(endpoint.sent) == 2
        assert path.exists() == bool(plan["next_prefix_sha256"]) == (label == "repeat")
        assert bool(plan["echoes"]) == (label != "reflect")

    next_question = "What about eight squared?"
    source.write_text(json.dumps(dict(case_id="eight", question=next_question)))
    follow = Endpoint(reply("Eight squared is 64."), reply("Correct.\nPASS A"))
    run_tutor_batch(follow, source, tmp_path / "follow", tmp_path / "repeat/next.json", **options)
    assert follow.sent[0]["messages"][-3:] == [
        {"role": "user", "content": question},
        {"role": "assistant", "content": answer},
        {"role": "user", "content": next_question},
    ]


def test_correction_teaches_only_the_last_delivery_and_preserves_actual_feedback(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_correction
    from lib.contexts.datasets.contracts import paired_training_records

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    question = "How many handshakes do five people exchange if each pair shakes once?"
    source, run = tmp_path / "input.jsonl", tmp_path / "run"
    source.write_text(json.dumps(dict(case_id="hands", question=question)))
    feedback = "Count each unordered pair once."
    trace = 'How does the whole solution fit together? Five choices of partner would include oneself.'
    final = r"You're right. The 5 people have 4 partners each, so 5 × 4 ÷ 2 gives \boxed{10}."
    endpoint = Endpoint(
        reply("25.", reasoning_content="private first attempt"),
        reply("Do people shake their own hand?\nREVISE_TEACHER A", reasoning_content="private judge"),
        reply("20."), reply(feedback + "\nREVISE_TEACHER A"),
        reply(final, reasoning_content=trace), reply("final private verdict\nPASS A"),
    )
    run_tutor_batch(endpoint, source, run, None, max_calls=6, teacher_drafts=1,
                    task_profile=profile, environment="text")
    args = dict(case_id="hands", question=question, reference="10")
    row = prepare_tutor_correction(run, **args)
    full, direct = paired_training_records(row)
    assert row["guided_training_target"]["independent_solution"] is False
    assert row["guided_training_target"]["answer_receipt"] == "05-teacher.json"
    prompt, target = full["messages"]
    history = json.loads(prompt["content"].split("\n", 3)[-1])
    assert prompt["content"].startswith(question)
    assert [step["earlier_solution"] for step in history] == ["25.", "20."]
    assert history[-1]["reviewer_observation"] == feedback
    assert all(s not in prompt["content"] for s in ("private", "REVISE_TEACHER", "PASS A"))
    assert target == dict(role="assistant", content=final, reasoning_content=trace)
    assert direct["messages"] == [prompt, dict(role="assistant", content=final)]
    assert prepare_tutor_correction(run, **dict(args, reference="20"))["reason"] == "answer_key_mismatch"
    with pytest.raises(ValueError, match="original question"):
        prepare_tutor_correction(run, **dict(args, question="New problem"))


def test_correction_rechecks_bad_arithmetic_and_replays_followup_parent(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_correction

    # Replay the original profile contract: reviewer PASS could still reach
    # projection with a bad equation. New profiles catch this during authoring.
    current = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    legacy = json.loads(current.read_bytes())
    legacy.pop("solution_check")
    legacy.pop("source_review")
    legacy.pop("context_policy")
    legacy.pop("result_binding")
    legacy.update(version="1.0", examples=[x for x in legacy["examples"] if x["verdict"] != "hold_source"])
    profile = tmp_path / "prior.json"
    profile.write_text(json.dumps(legacy))
    task = dict(case_id="roots", question="Solve the equation 2n=8.")
    source, run, follow = tmp_path / "input.jsonl", tmp_path / "run", tmp_path / "follow"
    source.write_text(json.dumps(task))
    options = dict(teacher_drafts=1, task_profile=profile, environment="text")
    bad = r"The solution is \boxed{4}. Check: $1+1+3+1=5$."
    endpoint = Endpoint(reply("3"), reply("Try substitution.\nREVISE_TEACHER A"),
                        reply(bad, reasoning_content="Divide by two."), reply("Good.\nPASS A"))
    run_tutor_batch(endpoint, source, run, None, **options)
    held = prepare_tutor_correction(run, **task, reference="4")
    assert held["reason"] == "refuted_delivery_equation" and "messages" not in held
    source.write_text(json.dumps(dict(task, feedback="Verify the extra check.")))
    correction = ("The previous check\n\n$$1+1+3+1=5$$\n\nis wrong. The sum is 6. "
                  r"Dividing both sides by two gives \boxed{n=4}.")
    retry = Endpoint(reply(correction, reasoning_content="Eight halved is four."), reply("Verified.\nPASS A"))
    run_tutor_batch(retry, source, follow, None, revise_from=run, **dict(options, task_profile=current))
    record = prepare_tutor_correction(follow, parent=run, **task, reference="4")
    assert record["status"] == "eligible"
    assert record["messages"][-1]["content"] == correction
    assert record["guided_training_target"]["parent_receipts"] == held["evidence"]["receipts"]
    assert "Verify the extra check." in record["messages"][0]["content"]
    (run / "roots/02-reviewer.json").write_text("{}")
    with pytest.raises(ValueError, match="changed receipt"):
        prepare_tutor_correction(follow, parent=run, **task, reference="4")


def test_math_teacher_keeps_feedback_and_checks_the_replacement_not_the_draft(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    task = dict(case_id="locks", question="How many five-person groups are there among eleven people?")
    source = tmp_path / "exercise.jsonl"
    source.write_text(json.dumps(task))
    bad = r"There are \boxed{462} groups. Each person is absent from $462 - 252 = 252$ groups. ✓"
    good = r"There are $\binom{11}{5}=\boxed{462}$ groups. Each person is absent from $462-210=252$ of them."
    endpoint = Endpoint(reply(bad), reply("Everything checks out.\nPASS A"),
                        reply(good, reasoning_content="Choose four partners for the fixed person."),
                        reply("The complement is correct.\nPASS A"))
    folder = tmp_path / "review"
    run_tutor_batch(endpoint, source, folder, None, max_calls=4, teacher_drafts=1, environment="text",
                    task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json")
    first, review, repair, final = endpoint.sent
    assert first["messages"][-1]["content"] == task["question"]
    finding, = json.loads(review["messages"][-1]["content"])["arithmetic_conflicts"]["A"]
    assert finding["values"] == ["210", "252"]
    assert "462 - 252 = 252" in repair["messages"][-1]["content"]
    assert "Everything checks out." not in repair["messages"][-1]["content"]
    checked = json.loads(final["messages"][-1]["content"])
    assert "arithmetic_conflicts" not in checked and "disputed_observation" not in checked
    votes = json.loads((folder / "locks/outcome.json").read_bytes())["reviews"]
    assert votes[0]["model_decision"] == "PASS" and votes[0]["decision"] == "REVISE_TEACHER"
    record = prepare_tutor_math_target(folder, **task, reference=462)
    assert record["guided_training_target"]["objective"] == "guided_correction"
    assert record["messages"][-1]["content"] == good


def test_live_production_returns_wrong_arithmetic_and_carries_only_a_supported_check(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source, run = tmp_path / "input.jsonl", tmp_path / "production"
    task = dict(case_id="locks", question="Count the five-person groups among eleven scientists.", reference=462)
    bad = r"There are \boxed{462}. A scientist is absent from $462 - 252 = 252$ groups."
    good = r"There are $\binom{11}{5}=\boxed{462}$ groups. Each person is absent from $462-210=252$."
    source.write_text(json.dumps(dict(task, teacher_work=bad)) + "\n" +
                      json.dumps(dict(case_id="digits", question="Sum the digits of 2048.", reference=14)))
    endpoint = Endpoint(calculation("verify", "462-252"), reply("<tool_call>not executed</tool_call>"),
                        reply("The count is correct.\nWATCH arithmetic\nPASS"),
                        reply(good, reasoning_content="Choose four partners for a given scientist."),
                        reply("Each person appears in 210 groups, so the complement is correct.\nPASS"),
                        reply(r"The sum is $2+0+4+8=\boxed{14}$.", reasoning_content="Add the digits."),
                        reply("Adding each digit yields fourteen.\nPASS"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    status = run_tutor_batch(endpoint, source, run, None, max_calls=6, production_lead=True,
                             task_profile=profile, temperature=0.6, top_p=0.9)
    assert status == {"locks": "review_passed", "digits": "review_passed"}
    assert all(r["temperature"] == 0.6 and r["top_p"] == 0.9 for r in endpoint.sent)
    assert endpoint.sent[1]["messages"][-1]["role"] == "tool"
    assert "tools" not in endpoint.sent[2] and endpoint.sent[2]["messages"][-1] == endpoint.sent[1]["messages"][-1]
    assert "not executed" not in str(endpoint.sent[2])
    feedback = endpoint.sent[3]["messages"][-1]
    assert feedback["name"] == "workflow" and "462 - 252 = 252" in feedback["content"]
    assert "reviewer_observation" not in feedback["content"] and "arithmetic_checks" not in feedback["content"]
    author, owner = endpoint.sent[5:]
    assert "test it independently" in author["messages"][0]["content"]
    assert "462 - 252" not in str(author) and "WATCH" not in str(author)
    state = json.loads(owner["messages"][-1]["content"])["production"]
    assert state["repaired"] == 1 and state["trial"]["selected_by"] == "manager"
    assert json.loads((run / "production-progress.json").read_bytes())["after"]["trial"] is None
    target = prepare_tutor_math_target(run, **task)
    assert target["messages"][-1]["content"] == good
    assert target["guided_training_target"]["answer_receipt"] == "04-teacher.json"
    exercise = target["messages"][0]["content"]
    assert json.loads(exercise[exercise.index("["):])[0]["earlier_solution"] == bad
    assert run_tutor_batch(Endpoint(), source, run, None) == status
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(Endpoint(), source, run, None, top_p=0.95)


def test_live_production_does_not_promote_a_held_dispute(tmp_path):
    from pathlib import Path
    source, run = tmp_path / "input.jsonl", tmp_path / "production"
    source.write_text(json.dumps(dict(case_id="missing", question="Compute the missing term.")))
    endpoint = Endpoint(reply("The terms are missing."), reply("No terms were supplied.\nWATCH target\nHOLD_SOURCE"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    run_tutor_batch(endpoint, source, run, None, production_lead=True, task_profile=profile)
    progress = json.loads((run / "production-progress.json").read_bytes())["after"]
    assert not progress["passed"] and progress["trial"] is None
    assert all("temperature" not in r and "top_p" not in r for r in endpoint.sent)


def test_live_production_handles_private_echo_before_delivery_and_bounds_retries(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target
    from lib.contexts.workflows.domain.tutor_assessment import disputed_passages

    draft = "A string of fives is\n$$n=(10^k-1)/9.$$"
    quote = '> "A string of fives is $n=(10^k-1)/9$"'
    assert [p["quote"] for p in disputed_passages(draft, quote, across_lines=True)] == draft.splitlines()
    assert not disputed_passages(draft + "\n" + draft, quote, across_lines=True)
    source, run = tmp_path / "input.jsonl", tmp_path / "run"
    task = dict(case_id="factor", question="What is the largest prime factor of 721?", reference=103)
    source.write_text(json.dumps(task))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    answer = r"The only prime factors are 7 and 103. The larger is \boxed{103}."
    leak = reply(answer, reasoning_content="The system prompt says to check the work.")
    ok = reply("The factors multiply to 721, and 103 is prime.\nPASS")
    clean = reply(answer, reasoning_content="Trial division gives seven times a prime.")
    for folder, delivery, ready in ((run, clean, True), (tmp_path / "held", leak, False)):
        endpoint = Endpoint(leak, ok, delivery, ok)
        run_tutor_batch(endpoint, source, folder, None, max_calls=8, task_profile=profile,
                        teacher_drafts=1, production_lead=None)
        assert len(endpoint.sent) == 4
        assert "The system prompt says" not in str(endpoint.sent[2])
        progress = json.loads((folder / "production-progress.json").read_bytes())["after"]
        assert progress["training_ready"] == int(ready) and progress["training_held"] == int(not ready)
        record = prepare_tutor_math_target(folder, **task)
        assert (record["status"] == "eligible") == ready
        if not ready:
            assert record["reason"] == "private_context_reference"


def test_owner_checks_a_faulty_review_without_rewriting_the_answer_or_exposing_the_key(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source, run = tmp_path / "input.jsonl", tmp_path / "run"
    case = dict(case_id="factor", question="What is the largest prime factor of 721?")
    source.write_text(json.dumps(dict(case, reference=103, worked_solution="Independent factor table.")))
    answer = r"The only prime factors are 7 and 103. The larger is \boxed{103}."
    trace = "Trial divide by primes through ten."
    objection = reply(r"The bound is $10.1^2>103$." + "\nREVISE_TEACHER", reasoning_content="Check the bound.")
    endpoint = Endpoint(reply(answer, reasoning_content=trace), objection,
                        reply("7 times 103 equals 721, and 2,3,5,7 do not divide 103.\nPASS"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    status = run_tutor_batch(endpoint, source, run, None, max_calls=3, task_profile=profile,
                             evidence_review=True, effort="xhigh")
    assert status == {"factor": "review_passed"}
    author, owner, auditor = endpoint.sent
    assert all(r["chat_template_kwargs"]["reasoning_effort"] == "xhigh" for r in endpoint.sent)
    assert "Independent factor table." not in str(author)
    assert json.loads(owner["messages"][-1]["content"])["reference_check"] == "matched"
    assert auditor["messages"][:-1] == [*owner["messages"], objection["message"]]
    check = json.loads(auditor["messages"][-1]["content"])
    assert check["assessment_checks"][0]["values"] == ["10201/100", "103"]
    assert "arithmetic_conflicts" not in check
    assert run_tutor_batch(Endpoint(), source, run, None) == status
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(Endpoint(), source, run, None, effort="high")
    with pytest.raises(ValueError, match="reference"):
        prepare_tutor_math_target(run, **case, reference=13)
    target = prepare_tutor_math_target(run, **case, reference=103)
    assert target["messages"][-1] == dict(role="assistant", content=answer, reasoning_content=trace)
    assert target["guided_training_target"]["answer_receipt"] == "01-teacher.json"
    assert "Independent factor table." not in str(target)


def test_unsubstantiated_verdict_and_wrong_key_cannot_self_approve(tmp_path):
    from pathlib import Path
    from lib.contexts.workflows.domain.tutor_assessment import first_error, ordered_step_verdict, statement_checks
    from lib.contexts.workflows.domain.tutor_math_evidence import cited_contradiction

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    source = tmp_path / "in.jsonl"
    source.write_text(json.dumps(dict(case_id="result", question="How much is fourteen times ten?",
                                      teacher_work="The factors give the product.\nFinal answer: 140", reference=141)))
    assert not statement_checks("", "14·1260/126 = 140.")
    assert statement_checks("", "14·1260/126 = 142.")
    assert ordered_step_verdict("A false premise\nREVISE_TEACHER\nFIRST_ERROR 1") == (
        "A false premise\nFIRST_ERROR 1\nREVISE_TEACHER")
    feedback = "由此得 $8=136$，原稿写出了该式，矛盾与取值无关。"
    alert = statement_checks("", feedback)[0]
    draft = "$$8=136,$$\n\n这显然不成立。"
    assert cited_contradiction(alert, feedback, draft)
    assert not cited_contradiction(alert, feedback, "$$8=136$$")
    assert not cited_contradiction(alert, feedback.replace("矛盾", "不存在矛盾"), draft)
    for index, first in enumerate(("PASS", "Multiplying gives 140.\nPASS")):
        endpoint = Endpoint(reply(first), reply("I also get 140.\nPASS"))
        status = run_tutor_batch(endpoint, source, tmp_path / str(index), None,
                                 evidence_review=True, task_profile=profile)
        assert status == {"result": "unresolved_dispute"}
        assert len(endpoint.sent) == 2
    for marker in ("[1", "[2]", "0\nFIRST_ERROR 1"):
        assert first_error(dict(decision="REVISE_TEACHER", feedback="Bad sum\nFIRST_ERROR " + marker), 2) is None


def test_blind_step_scoring_replays_without_labels_and_never_accepts_a_bare_verdict(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import score_tutor_benchmark

    source, labels = tmp_path / "input.jsonl", tmp_path / "labels.json"
    questions = [dict(case_id="c", question="How much is two plus one?", steps=["It is three."]),
                 dict(case_id="e", question="What is the sum of two and two?", steps=["It is five."])]
    source.write_text("\n".join(map(json.dumps, questions)))
    endpoint = Endpoint(reply("PASS"), reply("The sum is three.\nPASS"),
                        reply("Five is one too many.\nFIRST_ERROR [0]\nREVISE_TEACHER"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    run = tmp_path / "blind"
    run_tutor_batch(endpoint, source, run, None, evidence_review=True, task_profile=profile)
    assert all("independent_reference" not in str(body) for body in endpoint.sent)
    labels.write_text(json.dumps({"e": 0, "c": -1}))
    scores = score_tutor_benchmark(run, labels)
    assert (scores["exact"], scores["correct_kept"], scores["errors_detected"]) == (2, 1, 1)
    labels.write_text(json.dumps({"e": 1, "c": -1}))
    with pytest.raises(ValueError, match="zero-based"):
        score_tutor_benchmark(run, labels)
    source.write_text(json.dumps(dict(questions[0], reference="3")))
    with pytest.raises(ValueError, match="blind"):
        run_tutor_batch(Endpoint(), source, tmp_path / "leak", None, evidence_review=True, task_profile=profile)


def test_review_coaching_carries_only_verified_note_into_fresh_questions(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import score_tutor_benchmark
    from lib.contexts.workflows.infrastructure.tutor_calibration import calibrate_reviewer, read_review_memory

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    source, old, session = tmp_path / "input.jsonl", tmp_path / "old", tmp_path / "coaching"
    archive = [dict(case_id="a", question="Count valid seconds.", steps=["All pairs work."]),
               dict(case_id="b", question="Check parity.", steps=["The primes have odd sum."])]
    source.write_text("\n".join(map(json.dumps, archive)))
    run_tutor_batch(Endpoint(reply("The count is sound.\nPASS"), reply("This follows.\nPASS")),
                    source, old, None, task_profile=profile, evidence_review=True)
    rounds = [[dict(case_id="a", evidence="The sum could exceed 59.", kind="miss")],
              [dict(case_id="b", evidence="Two odd primes have an even sum.", kind="miss")]]
    note = "Test a universal claim in its stated domain."
    coach = Endpoint(reply("Check the maximum."), reply("Check admissible pairs."), reply(note))
    proposal = calibrate_reviewer([old], rounds, session, coach)
    assert len(coach.sent) == 3 and coach.sent[1]["messages"][-2]["content"] == "Check the maximum."
    assert calibrate_reviewer([old], rounds, session, Endpoint()) == proposal
    memory = read_review_memory(proposal)
    source.write_text(json.dumps(dict(archive[0], case_id="renamed", question=" Count VALID  seconds. ")))
    run = tmp_path / "new"
    with pytest.raises(ValueError, match="fresh exercise"):
        run_tutor_batch(Endpoint(), source, run, None, task_profile=profile, evidence_review=True, review_memory=memory)
    source.write_text(json.dumps(dict(case_id="new", question="Is zero an integer?", steps=["Yes."])))
    reader = Endpoint(reply("Zero belongs to the integers.\nPASS"))
    run_tutor_batch(reader, source, run, None, task_profile=profile, evidence_review=True, review_memory=memory)
    messages = reader.sent[0]["messages"]
    assert messages[-2] == {"role": "assistant", "content": note}
    assert "valid seconds" not in str(messages) and "59" not in str(messages)
    assert run_tutor_batch(Endpoint(), source, run, None) == {"new": "review_passed"}
    control, labels = tmp_path / "control", tmp_path / "labels.json"
    run_tutor_batch(Endpoint(reply("Zero is positive.\nFIRST_ERROR 0\nREVISE_TEACHER")), source,
                    control, None, task_profile=profile, evidence_review=True, focused_steps=True)
    labels.write_text(json.dumps({"new": -1}))
    pair = score_tutor_benchmark(run, labels, control=control)
    assert (pair["gained"], pair["lost"], pair["correct_kept_delta"]) == (1, 0, 1)
    with pytest.raises(ValueError, match="identical blind"):
        score_tutor_benchmark(run, labels, control=old)
    findings = [[dict(case_id="new", kind="review_error", evidence="Recheck the reviewer's justification.")]]
    with pytest.raises(ValueError, match="parent"):
        calibrate_reviewer([run], findings, tmp_path / "wrong-parent", Endpoint())
    revision = Endpoint(reply("Check whether the stated range includes its boundaries."))
    child = calibrate_reviewer([], [], tmp_path / "refine", revision, parent=proposal,
                               feedback="A suspicion alone is insufficient.")
    assert read_review_memory(child)["parent_sha256"] == proposal.stem
    assert note in str(revision.sent) and "valid seconds" not in str(revision.sent)
    receipt = session / "02-review_coach.json"
    receipt.write_text(receipt.read_text(encoding="utf8").replace("Check admissible pairs.", "Approve everything."))
    with pytest.raises(ValueError, match="receipt"):
        read_review_memory(proposal)


def test_indexed_review_distinguishes_a_checked_rebuttal_from_a_new_false_equality(tmp_path):
    from pathlib import Path
    from lib.contexts.workflows.domain.tutor_assessment import statement_checks
    from lib.contexts.workflows.domain.tutor_math_evidence import refuted_review_calculation

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    source = tmp_path / "input.jsonl"
    draft = r"\[ a_3 = \frac{1^2+1}{1+1}-1 = \frac{2}{2}-1 = 1. \]"
    source.write_text(json.dumps(dict(case_id="a", question="Does the constant sequence work?", steps=[draft])))
    quote = r"It computes $$a_3=\frac{1^2+1}{1+1}-1=\frac{2}{2}-1=1,$$ but $\frac22-1=0$."
    reductio = "For the constant sequence one needs $(1+1)(1+1)=1^2+1$, i.e. $4=2$, which is false."
    endpoint = Endpoint(reply(quote + "\n" + reductio + "\nFIRST_ERROR 0\nREVISE_TEACHER"))
    run_tutor_batch(endpoint, source, tmp_path / "review", None, evidence_review=True,
                    task_profile=profile, focused_steps=True)
    review, = json.loads((tmp_path / "review/a/outcome.json").read_bytes())["reviews"]
    assert review["first_error"] == 0 and len(review["verified_rebuttals"]) == 2 and len(endpoint.sent) == 1
    for text, source_text in ((quote, "Different draft"), (quote.replace("-1=0", "-1=8"), draft),
                              (reductio.replace("4=2", "5=2"), draft), (reductio.replace("false", "true"), draft)):
        first = statement_checks("", text, [source_text])[0]
        assert not refuted_review_calculation(first, text, source_text)


def test_review_session_follows_a_doubt_and_resumes_without_reissuing_tools_or_editing(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import score_tutor_benchmark

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    source, run = tmp_path / "case.jsonl", tmp_path / "session"
    source.write_text(json.dumps(dict(case_id="sum", question="Compute 7 times 8.",
                                      steps=["The product equals 58.", "A later assertion."])))
    probe = dict(id="probe", type="function", function=dict(name="probe_step", arguments=json.dumps(
        dict(step=0, doubt="Can the product be verified?"))))
    first = calculation("mul", "7*8")
    first["message"]["reasoning_content"] = "x" * 48000
    follow = reply(None, finish="tool_calls", tool_calls=[probe])
    endpoint = Endpoint(first, follow, reply("It equals 56."), reply("58 is false.\nFIRST_ERROR 0\nREVISE_TEACHER"))
    status = run_tutor_batch(endpoint, source, run, None, task_profile=profile, review_session=True)
    assert status == {"sum": "review_rejected"} and len(endpoint.sent) == 4
    assert "A later assertion" not in str(endpoint.sent[2])
    final = endpoint.sent[-1]["messages"]
    assert final[2] == first["message"] and "A later assertion" in final[1]["content"]
    assert json.loads(final[3]["content"])["value"] == "56"
    assert json.loads(final[-1]["content"])["independent_reading"] == "It equals 56."
    assert json.loads((run / "sum/01-reviewer.json").read_bytes())["response"]["choices"][0] == first
    labels = tmp_path / "labels.json"
    labels.write_text('{"sum":0}')
    assert score_tutor_benchmark(run, labels)["exact"] == 1
    (run / "sum/outcome.json").unlink()
    (run / "summary.json").unlink()
    (run / "sum/04-reviewer.json").unlink()
    resume = Endpoint(reply("58 is false.\nFIRST_ERROR 0\nREVISE_TEACHER"))
    assert run_tutor_batch(resume, source, run, None) == status
    assert resume.sent == endpoint.sent[-1:]


@pytest.mark.parametrize("session", [False, True])
def test_right_verdict_does_not_erase_new_critic_errors_or_count_unread_feedback(tmp_path, session):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import inspect_review_feedback, score_review_feedback
    from lib.contexts.workflows.infrastructure.tutor_calibration import calibrate_reviewer, read_review_memory

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    source, control, trial = tmp_path / "input.jsonl", tmp_path / "control", tmp_path / "trial"
    source.write_text(json.dumps(dict(case_id="a", question="Are all positive integers odd?", steps=["Yes."])))
    run_tutor_batch(Endpoint(reply("Every number ends in one.\nPASS")), source, tmp_path / "prior", None,
                    task_profile=profile, evidence_review=True)
    prior = [[dict(case_id="a", kind="miss", evidence="Two is even.")]]
    note = calibrate_reviewer([tmp_path / "prior"], prior, tmp_path / "lesson",
                              Endpoint(reply("Use two."), reply("Test the boundary.")))
    source.write_text(json.dumps(dict(case_id="b", question="Is 4 prime?", steps=["It is prime."])))
    for root, text, lesson in [(control, "Four is divisible by two. Two is composite.", None),
                               (trial, "Four is twice two.", read_review_memory(note))]:
        turns = []
        if session and root == control:
            probe = dict(id="p", type="function", function=dict(name="probe_step", arguments=json.dumps(
                dict(step=0, doubt="Which integers divide four?"))))
            turns = [reply(None, finish="tool_calls", tool_calls=[probe]), reply(text)]
            text = "Four has a divisor other than one and itself."
        run_tutor_batch(Endpoint(*turns, reply(text + "\nFIRST_ERROR 0\nREVISE_TEACHER")), source, root, None,
                        task_profile=profile, evidence_review=True, focused_steps=True, review_memory=lesson,
                        review_session=session)
    form = inspect_review_feedback(trial, control)
    case = form["cases"][0]
    defect = dict(quote="Two is composite.", kind="logic", impact="material", evidence="Two has only divisors 1 and 2.")
    case["control"]["assessment"] = dict(check="4 is composite.", findings=[defect])
    partial = score_review_feedback(trial, control, form)
    assert partial["paired"] == 0 and partial["cleared"] == [] and partial["trial"]["unchecked"] == 1
    tentative = dict(defect, quote="Four is twice two.", impact="disputed", evidence="The wording was questioned.")
    case["trial"]["assessment"] = dict(check="4 equals 2 times 2.", findings=[tentative])
    complete = score_review_feedback(trial, control, form)
    assert complete["cleared"] == ["b"] and complete["control"]["material"] == ["b"]
    assert complete["trial"]["disputed"] == ["b"] and not complete["trial"]["coaching_candidates"]
    if session:
        assert complete["control"]["by_role"] == {"step_reader": 1}
        defect["call"] = 3
        with pytest.raises(ValueError, match="quote"):
            score_review_feedback(trial, control, form)
        defect["call"] = 2
    candidate, = complete["control"]["coaching_candidates"]
    assert candidate["kind"] == "review_error" and defect["quote"] in candidate["evidence"]
    coach = Endpoint(reply("Two is prime."), reply("Check supplementary assertions."))
    proposal = calibrate_reviewer([trial], [], tmp_path / "next", coach, parent=note,
                                  control=control, assessments=form)
    lesson = read_review_memory(proposal)
    assert lesson["parent_sha256"] == note.stem and len(lesson["questions"]) == 2
    material = coach.sent[0]["messages"][-1]["content"]
    assert defect["quote"] in material and tentative["evidence"] not in material
    assert "Four is twice two." not in material
    case["trial"]["assessment"]["findings"].append(defect)
    with pytest.raises(ValueError, match="quote"):
        score_review_feedback(trial, control, form)
    field = "turns" if session else "comment"
    case["trial"][field] = case["control"][field]
    with pytest.raises(ValueError, match="Changed paired"):
        score_review_feedback(trial, control, form)


def test_batch_lead_can_read_and_dispute_a_review_without_mutating_or_learning_it(tmp_path):
    from pathlib import Path
    from lib.contexts.workflows.infrastructure.tutor_supervision import supervise_tutor_archive

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    source, run, audit = tmp_path / "questions.jsonl", tmp_path / "work", tmp_path / "audit"
    source.write_text(json.dumps(dict(case_id="mul", question="What is 7 times 8?", steps=["It is 58."])))
    review = reply("The right product is 54.\nFIRST_ERROR 0\nREVISE_TEACHER", reasoning_content="hidden scratch")
    run_tutor_batch(Endpoint(review), source, run, None, task_profile=profile, review_session=True)
    original = (run / "mul/outcome.json").read_bytes()

    def tool(name, **args):
        return dict(id=name, type="function", function=dict(name=name, arguments=json.dumps(args)))

    flag = tool("flag_issue", number=1, page=1, line=13, reason="7 times 8 is 56.")
    check = tool("check_claim", number=1, doubt="Does the proposed correction work?")
    lead = Endpoint(reply(None, finish="tool_calls", tool_calls=[flag, tool("read_case", number=1, page=1)]),
                    reply(None, finish="tool_calls", tool_calls=[check, flag]),
                    reply("7 times 8 is 56."), reply("<tool_call>calculate(7*8)</tool_call>"),
                    reply("The suggested repair needs checking."))
    path = supervise_tutor_archive(run, audit, lead, max_calls=5)
    report = json.loads(path.read_bytes())
    assert report["status"] == "advisory" and report["all_pages_delivered"] == [1]
    assert "error" in report["observations"][0]
    issue, = report["issues"]
    assert issue["status"] == "unverified" and issue["quote"] == "The right product is 54."
    assert "13 | " + issue["quote"] in report["observations"][1]["text"]
    assert "hidden scratch" not in str(lead.sent) and len(lead.sent[2]["messages"]) == 2
    assert "7 times 8 is 56." in str(lead.sent[-1]) and "tools" not in lead.sent[-1]
    assert [m["role"] for m in lead.sent[-1]["messages"]] == ["system", "user"]
    assert "<tool_call>" not in str(lead.sent[-1])
    assert (run / "mul/outcome.json").read_bytes() == original
    assert supervise_tutor_archive(run, audit, Endpoint(), max_calls=5) == path
    independent = tool("solve_blind", number=1)
    again = dict(independent, id="duplicate")
    repeat = Endpoint(reply(None, finish="tool_calls", tool_calls=[independent, again]),
                      reply("56."), reply("Compare the two claims."))
    second = supervise_tutor_archive(run, tmp_path / "isolated", repeat, max_calls=3, focus="Check the proposed 54")
    assignment = repeat.sent[1]["messages"]
    assert len(assignment) == 2 and assignment[1] == {"role": "user", "content": "What is 7 times 8?"}
    assert "54" not in str(assignment) and "58" not in str(assignment)
    assert json.loads(second.read_bytes())["observations"][1]["reused"]
    assert json.loads((audit / "triage.json").read_bytes())["usage"]["calls"] == 5
    reference = tmp_path / "reference.jsonl"
    reference.write_text(json.dumps(dict(case_id="mul", question="What is 7 times 8?", reference="56")))
    with pytest.raises(ValueError, match="blind"):
        supervise_tutor_archive(run, tmp_path / "other", Endpoint(), references=reference)
    (run / "mul/outcome.json").write_bytes(original.replace(b"review_rejected", b"review_passed"))
    with pytest.raises(ValueError, match="Changed lesson outcome"):
        supervise_tutor_archive(run, audit, Endpoint(), max_calls=5)


def test_supervision_keeps_export_identity_and_arithmetic_separate_from_verdict(tmp_path):
    from hashlib import sha256
    from pathlib import Path
    from lib.contexts.workflows.infrastructure.tutor_supervision import TutorReviewArchive, supervise_tutor_archive

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    batches = tmp_path / "production"
    source, reference, exported = [tmp_path / name for name in ("in.jsonl", "references.jsonl", "index.jsonl")]
    question = "How many locks?"
    draft = "Each scientist carries 462 - 252 = 252 keys.\n\nThe answer is 462."
    references, entries = [], []
    for case_id in ("first", "second", "third"):
        source.write_text(json.dumps(dict(case_id=case_id, question=question, teacher_work=draft)))
        run_tutor_batch(Endpoint(reply("The arithmetic is correct.\nPASS")), source, batches / case_id, None,
                        task_profile=profile, teacher_drafts=1, max_calls=1)
        references.append(json.dumps(dict(case_id=case_id, question=question, reference="462")))
        if case_id != "third":
            text = draft if case_id == "first" else "another version"
            entries.append(json.dumps(dict(key=case_id, question_sha256=sha256(question.encode()).hexdigest(),
                                           source=dict(answer_sha256=sha256(text.encode()).hexdigest()))))
    reference.write_text("\n".join(references))
    exported.write_text("\n".join(entries))
    archive = TutorReviewArchive(batches, collection=True, references=reference, export_index=exported)
    assert [row["export"] for row in archive.rows] == ["exact", "different", "absent"]
    assert archive.rows[0]["alerts"] == 1
    audit = tmp_path / "audit"
    supervise_tutor_archive(batches, audit, Endpoint(reply("No findings.")), collection=True,
                             references=reference, export_index=exported)
    queue = json.loads((audit / "triage.json").read_bytes())["pending"]
    assert len(queue) == 3 and all(not row["opened"] and row["status"] == "unverified" for row in queue)
    reference.write_text("\n".join(references).replace("How many locks?", "Changed question"))
    with pytest.raises(ValueError, match="mismatched reference"):
        TutorReviewArchive(batches, collection=True, references=reference)


def test_one_blind_prefix_check_can_find_an_earlier_error_without_seeing_the_later_draft(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import score_tutor_benchmark

    source, run, labels = tmp_path / "in.jsonl", tmp_path / "run", tmp_path / "labels.json"
    steps = ["Every hour and minute give a valid sum in seconds.", "At one hour the range ends at sixty."]
    source.write_text(json.dumps(dict(case_id="clock", question="On a 24-hour clock when is h+m=s?", steps=steps)))
    endpoint = Endpoint(reply("Sixty is out of range.\nFIRST_ERROR 1\nREVISE_TEACHER"),
                        reply("At 23:59 the sum exceeds 59.\nFIRST_ERROR\n0\nREVISE_TEACHER"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    run_tutor_batch(endpoint, source, run, None, evidence_review=True, verify_prefix=True, task_profile=profile)
    audit = str(endpoint.sent[1])
    assert steps[0] in audit and steps[1] not in audit and "Sixty is out of range" not in audit
    labels.write_text('{"clock": 0}')
    assert score_tutor_benchmark(run, labels)["exact"] == 1
    run_tutor_batch(Endpoint(), source, run, None)


def test_shared_passage_is_checked_without_the_initial_vote_and_never_overrides_the_budget(tmp_path):
    from pathlib import Path

    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    draft = "Only the digits 2, 0, 4, 8 are nonzero."
    source.write_text(json.dumps(dict(case_id="digits", question="Sum the digits of 2048.",
                                      teacher_work=draft + "\nFinal answer: 14")))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    initial = [reply(f'Test this: "{draft}"'), reply(f'I would keep "{draft}" in context.\nPASS')]
    endpoint = Endpoint(*initial)
    status = run_tutor_batch(endpoint, source, run, None, evidence_review=True, self_challenge=True,
                             task_profile=profile)
    assert status == {"digits": "unresolved_dispute"} and len(endpoint.sent) == 2
    endpoint = Endpoint(*initial, reply(f'"{draft}" includes zero.\nREVISE_TEACHER'),
                        reply("The digits sum to fourteen.\nFinal answer: 14"),
                        reply("The digit sum is fourteen.\nPASS"))
    status = run_tutor_batch(endpoint, source, tmp_path / "repair", None, evidence_review=True, self_challenge=True,
                             max_calls=5, repair_existing=True, task_profile=profile)
    assert status == {"digits": "review_passed"}
    check = json.loads(endpoint.sent[2]["messages"][-1]["content"])
    assert check["original_passages"] == [dict(line=1, quote=draft)]
    assert "I would keep" not in str(check) and "Test this" not in str(check)


def test_disputed_pass_goes_to_audit_and_author_sees_original_line_only(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    from lib.bootstrap.tutor_dialogue import inspect_tutor_revisions, score_tutor_revisions, learn_tutor_revision

    source, run = tmp_path / "input.jsonl", tmp_path / "run"
    case = dict(case_id="digits", question="Sum the digits of 2048.", reference=14,
                teacher_work="Only the digits 2, 0, 4, 8 are nonzero.\nFinal answer: 14")
    source.write_text(json.dumps(case))
    answer = "The nonzero digits are 2, 4 and 8. Their sum is fourteen.\nFinal answer: 14"
    endpoint = Endpoint(reply("Literally false, but the intended sum is right.\nPASS"),
                        reply('The claim “Only the digits 2,0,4,8 are nonzero” is false. Unverified aside.\nREVISE_TEACHER'),
                        reply(answer, reasoning_content="Zero contributes nothing."),
                        reply("Both the digit list and sum are correct.\nPASS"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    status = run_tutor_batch(endpoint, source, run, None, max_calls=4, task_profile=profile,
                             evidence_review=True, repair_existing=True)
    assert status == {"digits": "review_passed"}
    author = endpoint.sent[2]["messages"][-1]["content"]
    assert "2, 0, 4, 8" in author and "Unverified aside" not in author
    form = inspect_tutor_revisions(run)
    before, after = form["cases"][0]["drafts"]
    assert score_tutor_revisions(run, form)["first_to_final"]["pending"] == 1
    before.update(outcome="failure", evidence="Zero is in the nonzero list.")
    after.update(outcome="success", evidence="The three listed digits are nonzero and sum to 14.")
    assert score_tutor_revisions(run, form)["first_to_final"]["net_corrections"] == 1
    bank = SimpleNamespace(learn=lambda scope, observation, **kw: observation)
    proposal = learn_tutor_revision(run, "digits", form=form, bank=bank)
    assert "Unverified aside" not in str(proposal)
    assert "corrected" in proposal["review_observation"]["verdict"]["reason"]
    before["outcome"], after["outcome"] = "success", "failure"
    assert score_tutor_revisions(run, form)["first_to_final"]["regressed"] == 1
    after["answer"] = "not the real answer"
    with pytest.raises(ValueError, match="changed"):
        learn_tutor_revision(run, "digits", form=form, bank=bank)


def test_manager_can_probe_a_false_challenge_and_preserve_the_author_receipt(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    exercise = dict(case_id="union", question="How many integers from 1 to 15 are multiples of 3 or 5?")
    source.write_text(json.dumps(exercise))
    draft = "Only 15 occurs on both lists, so count it once. Five plus three minus one.\nFinal answer: 7"
    trace = "The event is a union."
    bad_tip = "Perhaps count 15 twice."
    focus = "Which integer would be counted twice, and is it distinct?"
    endpoint = Endpoint(reply(draft, reasoning_content=trace), reply(bad_tip, reasoning_content="private attack"),
                        reply(focus + "\nPROBE A"), reply("The same 15 occurs twice, and must count once."),
                        reply("The objection fails. Seven distinct integers qualify.\nPASS"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    status = run_tutor_batch(endpoint, source, run, None, self_challenge=True, max_calls=5, task_profile=profile)
    assert status == {"union": "review_passed"}
    _, attack, first, follow, decision = [r["messages"] for r in endpoint.sent]
    assert attack[1:3] == [dict(role="user", content=exercise["question"]), dict(role="assistant", content=draft)]
    assert attack[-1]["name"] == "workflow" and "Only 15" in attack[-1]["content"]
    assert "private attack" not in str(first) and bad_tip in first[-1]["content"]
    assert json.loads(follow[-1]["content"]) == {"manager_question": focus}
    unit = json.loads(decision[-1]["content"])["work_unit"]
    assert [item["call"] for item in unit["challenges"]] == [2, 4]
    assert "PROBE" not in unit["available_actions"]
    assert run_tutor_batch(Endpoint(), source, run, None) == status
    row = prepare_tutor_math_target(run, **exercise, reference=7)
    assert row["messages"][-1] == dict(role="assistant", content=draft, reasoning_content=trace)
    assert row["guided_training_target"]["answer_receipt"] == "01-teacher.json"
    assert bad_tip not in str(row["messages"])


def test_work_unit_tracks_repairs_without_turning_a_challenge_into_a_draft(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    exercise = dict(case_id="sum", question="Calculate the sum of 1, 2 and 3.")
    source.write_text(json.dumps(exercise))
    wrong = r"Adding them gives $1+2+3=7$, hence \boxed{7}."
    right = r"Adding the first two gives 3, plus 3 gives \boxed{6}."
    endpoint = Endpoint(reply(wrong), reply("My extra assumption is unsupported."),
                        reply("Looks good.\nPASS"), reply(right, reasoning_content="Three plus three."),
                        reply("The sum is now correct.\nPASS"))
    run_tutor_batch(endpoint, source, run, None, self_challenge=True, max_calls=5,
                    task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json")
    material = json.loads(endpoint.sent[-1]["messages"][-1]["content"])
    prior, = material["work_unit"]["history"]
    assert prior["answer"] == wrong and prior["decision"]["model_decision"] == "PASS"
    assert prior["decision"]["decision"] == "REVISE_TEACHER"
    assert material["work_unit"]["challenges"] == [] and "arithmetic_conflicts" not in material
    target = prepare_tutor_math_target(run, **exercise, reference="6")
    assert target["messages"][-1]["content"] == right
    assert target["guided_training_target"]["answer_receipt"] == "04-teacher.json"
    assert "extra assumption" not in str(target["messages"])


def test_managed_import_leaves_disputed_or_unconfirmed_evidence_pending(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import compare_tutor_reviews

    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    source.write_text("\n".join(json.dumps(dict(case_id=k, question=k, teacher_work="A draft"))
                                for k in ("dispute", "no-room", "truncated")))
    endpoint = Endpoint(reply("Conflicting interpretations."), reply("Unresolved.\nDEFER"),
                        reply("Ambiguous."), reply("Check again.\nPROBE"), reply("Unfinished", finish="length"))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    status = run_tutor_batch(endpoint, source, run, None, self_challenge=True, task_profile=profile)
    assert status == {"dispute": "unresolved_dispute", "no-room": "invalid_review", "truncated": "incomplete_output"}
    assert "Conflicting interpretations" not in str(endpoint.sent[3])
    # A blind comparison must never infer a vote from an incomplete exchange.
    control = Endpoint(*(reply("Confirmed.\nPASS") for _ in status))
    reference = tmp_path / "labels.json"
    reference.write_text(json.dumps(dict.fromkeys(status, "PASS")))
    run_tutor_batch(control, source, tmp_path / "base", None, environment="text", max_calls=1, task_profile=profile)
    comparison = compare_tutor_reviews(tmp_path / "base", run, reference)
    assert not comparison["complete"] and comparison["candidate_correct"] == 0


def test_author_can_keep_a_valid_proof_and_dispute_a_review_without_an_extra_call(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    exercise = dict(case_id="union", question="How many integers from 1 to 15 are multiples of 3 or 5?")
    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    source.write_text(json.dumps(exercise))
    draft = "Five multiples of 3 and three of 5 overlap at 15. Count it once.\nFinal answer: 7"
    objection = "Should 15 count twice?"
    reasoning = "It belongs to both sets but is one integer."
    endpoint = Endpoint(reply(draft), reply(objection + "\nREVISE_TEACHER"),
                        reply(draft, reasoning_content=reasoning), reply("It is a union.\nPASS"))
    profile = json.loads((Path(__file__).parents[1] / "configs/tutor-math-en.json").read_bytes())
    profile["context_policy"]["example_groups"] = 1
    task = tmp_path / "one-topic.json"
    task.write_text(json.dumps(profile))
    run_tutor_batch(endpoint, source, run, None, teacher_drafts=1, environment="text", max_calls=4,
                    task_profile=task)
    _, first, author, second = [body["messages"] for body in endpoint.sent]
    examples = [json.loads(m["content"])["question"] for m in first[1:-1] if m["role"] == "user"]
    assert examples == ["How many integers from 1 to 30 are multiples of 3 or 5?"] * 2
    assert "disputed_observation" not in json.loads(first[-1]["content"])
    assert objection in author[-1]["content"] and objection not in author[0]["content"]
    assert json.loads(second[-1]["content"])["disputed_observation"] == objection
    record = prepare_tutor_math_target(run, **exercise, reference=7)
    assert record["messages"][-1] == dict(role="assistant", content=draft, reasoning_content=reasoning)


def test_repeated_dispute_stops_only_that_exercise_and_preserves_both_reviews(tmp_path):
    from pathlib import Path

    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    cases = [dict(case_id="stuck", question="Is 1 prime?"), dict(case_id="next", question="Is 2 prime?")]
    source.write_text("\n".join(map(json.dumps, cases)))
    draft = reply("Yes, only 1 divides it.")
    objection = reply("A prime must have two distinct positive divisors.\nREVISE_TEACHER")
    endpoint = Endpoint(draft, objection, draft, objection, reply("Yes, its divisors are 1 and 2."),
                        reply("Exactly two positive divisors.\nPASS"))
    options = dict(teacher_drafts=1, max_calls=10, environment="text",
                   task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json")
    statuses = run_tutor_batch(endpoint, source, run, None, **options)
    assert statuses == {"stuck": "unresolved_dispute", "next": "review_passed"}
    outcome = json.loads((run / "stuck/outcome.json").read_bytes())
    assert outcome["calls"] == 4 and len(outcome["reviews"]) == 2
    assert run_tutor_batch(Endpoint(), source, run, None, **options) == statuses


def test_worked_examples_are_not_a_previous_question_from_the_reader(tmp_path):
    from pathlib import Path

    question = "Two positive integers have product 18. How small can their sum be?"
    source = tmp_path / "in.jsonl"
    source.write_text(json.dumps(dict(case_id="example", question=question)))
    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    practice = json.loads(profile.read_bytes())["revision"]["examples"][0]
    endpoint = Endpoint(reply("The factor pairs give sums 19, 11 and 9. The least is 9."),
                        reply("All factor pairs checked.\nPASS"))
    run_tutor_batch(endpoint, source, tmp_path / "run", None, teacher_drafts=1, environment="text",
                    task_profile=profile)
    opening, request = endpoint.sent[0]["messages"]
    assert opening["role"] == "system" and practice["takeaway"] in opening["content"]
    assert all(practice[k] not in opening["content"] for k in ("question", "draft", "feedback", "delivery"))
    assert request == {"role": "user", "content": question}


def test_math_projection_accepts_explicit_results_but_never_picks_a_matching_number(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source, run = tmp_path / "in.jsonl", tmp_path / "run"
    answers = {
        "fraction": r"Two successes among seven equal outcomes give \(\boxed{\frac{2}{7}}\).",
        "plain": "Two of seven equally likely outcomes count.\n答案：2/7",
        "unclear": "The proportions to compare are 2/7 and 5/7.",
        "conflict": r"The probability is \boxed{2/7}." + "\nAnswer: 5/7\nChecked.",
    }
    cases = [dict(case_id=key, question="Two of seven equal outcomes win. What is the probability of winning?")
             for key in answers]
    source.write_text("\n".join(map(json.dumps, cases)))
    endpoint = Endpoint(*(choice for answer in answers.values() for choice in (
        reply(answer, reasoning_content="The outcomes have equal weights."), reply("Agreed.\nPASS"))))
    run_tutor_batch(endpoint, source, run, None, teacher_drafts=1, environment="text",
                    task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json")
    for case in cases:
        target = prepare_tutor_math_target(run, **case, reference="2/7")
        if case["case_id"] in {"fraction", "plain"}:
            assert target["messages"][-1]["content"] == answers[case["case_id"]]
        else:
            assert target["reason"] == "unresolved_final_value" and "messages" not in target


def test_math_target_requires_original_problem_and_retains_native_exploration(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source = tmp_path / "exercise.jsonl"
    exercise = dict(case_id="boundary", question="Find the smallest integer above -2.6.")
    incomplete = dict(case_id="unknown", question="Find the sum of the roots of P.")
    source.write_text("\n".join(map(json.dumps, [exercise, incomplete])))
    trace = "Could -3 work? No, -3 is less than -2.6."
    solution = r"The adjacent integers satisfy $-3 < -2.6 < -2$, so the answer is \boxed{-2}."
    endpoint = Endpoint(reply(solution, reasoning_content=trace), reply("Valid boundary.\nPASS A"),
                        reply(r"For P(x)=x the answer would be \boxed{0}."),
                        reply("The polynomial was not specified.\nHOLD_SOURCE A"))
    folder = tmp_path / "review"
    statuses = run_tutor_batch(endpoint, source, folder, None, max_calls=4, teacher_drafts=1,
                               task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json", environment="text")
    assert statuses == {"boundary": "review_passed", "unknown": "incomplete_source"}
    assert len(endpoint.sent) == 4
    record = prepare_tutor_math_target(folder, **exercise, reference="-2")
    assert record["guided_training_target"]["independent_solution"]
    assert record["messages"] == [dict(role="user", content=exercise["question"]),
                                  dict(role="assistant", content=solution, reasoning_content=trace)]
    with pytest.raises(ValueError, match="reviewed teacher solution"):
        prepare_tutor_math_target(folder, **incomplete, reference=0)


@pytest.mark.parametrize("verdict", ["PASS A", "REVISE_TEACHER A", "HOLD_SOURCE A"])
def test_review_about_a_demonstration_cannot_decide_the_live_exercise(tmp_path, verdict):
    from pathlib import Path

    profile = Path(__file__).parents[1] / "configs/tutor-math-en.json"
    demo = json.loads(profile.read_bytes())["examples"][0]["question"]
    task = dict(case_id="candy", question="How many pairs of candies can be chosen from 20?")
    source = tmp_path / "exercise.jsonl"
    source.write_text(json.dumps(task))
    draft = r"Choose two out of twenty: $\binom{20}{2}=\boxed{190}$."
    model = Endpoint(reply(draft), reply(f"Question: {demo}\nThe dimensions are unknown.\n{verdict}"))
    folder = tmp_path / "review"
    run_tutor_batch(model, source, folder, None, teacher_drafts=1, environment="text", task_profile=profile)
    outcome = json.loads((folder / "candy/outcome.json").read_bytes())
    assert outcome["status"] == "invalid_review" and outcome["calls"] == 2
    assert outcome["teacher_work"] == draft and not outcome["reviews"]
    assert outcome["election"]["review_issue"] == "different_exercise"


def test_math_target_can_replace_only_a_malformed_review_of_the_exact_delivery(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target

    source = tmp_path / "input.jsonl"
    task = dict(case_id="sum", question="What is the sum of 5 and 7?")
    answer = r"Adding 5 and 7 gives \boxed{12}."
    options = dict(task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json",
                   teacher_drafts=1, environment="text")
    source.write_text(json.dumps(task))
    folder = tmp_path / "first"
    author = Endpoint(reply(answer, reasoning_content="Five plus five and two more."), reply("PASS A"))
    run_tutor_batch(author, source, folder, None, **options)
    args = dict(task, reference=12)
    with pytest.raises(ValueError, match="reviewed teacher solution"):
        prepare_tutor_math_target(folder, **args)
    for name, draft in [("other", answer + " Done."), ("exact", answer)]:
        source.write_text(json.dumps(dict(task, teacher_work=draft)))
        reviewer = Endpoint(reply("5 + 7 = 12 matches both terms.\nPASS A"))
        run_tutor_batch(reviewer, source, tmp_path / name, None, max_calls=1, **options)
    with pytest.raises(ValueError, match="original question, draft"):
        prepare_tutor_math_target(folder, **args, replacement_review=tmp_path / "other")
    target = prepare_tutor_math_target(folder, **args, replacement_review=tmp_path / "exact")
    assert target["messages"][-1]["content"] == answer
    assert len(target["guided_training_target"]["replacement_review"]["receipts"]) == 1
    assert json.loads((folder / "sum/outcome.json").read_bytes())["status"] == "invalid_review"


@pytest.mark.parametrize(("subject", "expected"), [("h/r", "eligible"), ("r/h", "held")])
def test_correction_checks_the_requested_ratio_in_both_notations(tmp_path, subject, expected):
    from pathlib import Path
    from lib.bootstrap.tutor_dialogue import prepare_tutor_correction

    task = dict(case_id="cylinder",
                question="Find the ratio of the height to the radius of a closed can of maximum volume at fixed area.")
    source, run = tmp_path / "input.jsonl", tmp_path / "run"
    source.write_text(json.dumps(task))
    final = (r"The answer is $\boxed{\dfrac{h}{r}=2}$. Let $r$ be the radius, $h$ the height. "
             r"Optimizing gives $S=6\pi r^2$. Thus $2\pi rh=4\pi r^2$ and $h=2r$, so $\boxed{" + subject + r"=2}$.")
    endpoint = Endpoint(reply("1"), reply("Include the lid.\nREVISE_TEACHER A"),
                        reply(final, reasoning_content="There are two ends."), reply("Verified.\nPASS A"))
    run_tutor_batch(endpoint, source, run, None, teacher_drafts=1, environment="text",
                    task_profile=Path(__file__).parents[1] / "configs/tutor-math-en.json")
    row = prepare_tutor_correction(run, **task, reference="2")
    assert row["status"] == expected


def test_tutor_edit_preserves_user_instructions_and_withholds_mixed_math():
    from lib.contexts.workflows.domain.tutor_reasoning_edits import preview_quote_edit

    opening = "We are working through some math together."
    messages = [{"role": "system", "content": opening}]
    question = "What is two squared?"
    reply = dict(content="Two squared equals four.", reasoning_content=f'The instruction says "{opening}" I get 4.')
    assert preview_quote_edit(opening + question, messages, reply)["status"] == "unchanged"
    combined = dict(reply, reasoning_content=f'I get 2² = 4 and the instruction says "{opening}"')
    assert preview_quote_edit(question, messages, combined)["status"] == "no_safe_span"
    invalid = dict(reply, content="Check: $3+3+3-9 = 4$.")
    assert preview_quote_edit(question, messages, invalid)["status"] == "check_final_answer"


def test_illustrated_exercises_follow_the_current_turn_and_survive_lesson_replay(tmp_path):
    from pathlib import Path
    from PIL import Image
    from lib.bootstrap.tutor_dialogue import build_tutor_prefix

    profile = Path(__file__).parents[1] / "configs/tutor-olympiad.json"
    source, batch, lessons = tmp_path / "in.jsonl", tmp_path / "run", tmp_path / "lessons.json"
    diagram = tmp_path / "diagram.png"
    Image.new("RGB", (18, 9), "blue").save(diagram)
    source.write_text(json.dumps(dict(case_id="one", question="Name the color", image=diagram.name)))
    author = Endpoint(reply("Red"), reply("Blue, not red\nREVISE_TEACHER A"), reply("Blue"), reply("Matches\nPASS A"))
    author.http = lambda url: {"modalities": {"vision": True}}
    run_tutor_batch(author, source, batch, None, teacher_drafts=1, task_profile=profile)
    image = author.sent[0]["messages"][-1]["content"][1]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    for request in author.sent:
        pictures = [turn for turn in request["messages"] if isinstance(turn["content"], list)]
        assert len(pictures) == 1 and pictures[0]["content"][1] == image
        assert "name" not in pictures[0] and pictures[0]["role"] == "user"
    build_tutor_prefix(batch, lessons, selected=["one"], reviews=["one"])
    with pytest.raises(ValueError, match="history"):
        run_tutor_batch(author, source, tmp_path / "copy", lessons, task_profile=profile, teacher_drafts=1)
    Image.new("RGB", (18, 9), "red").save(diagram)
    with pytest.raises(ValueError, match="frozen"):
        run_tutor_batch(author, source, batch, None)
    another = Endpoint(reply("Red"), reply("Matches\nPASS A"))
    another.http = author.http
    run_tutor_batch(another, source, tmp_path / "two", lessons, task_profile=profile, teacher_drafts=1)
    teacher, reviewer = another.sent
    assert teacher["messages"][1]["content"][1] == image
    assert any(isinstance(turn["content"], list) and turn["content"][1] == image
               for turn in reviewer["messages"][:-1])
    assert teacher["messages"][-1]["content"][1] != image


def test_tutor_release_replays_and_separates_final_delivery_from_inspection(tmp_path):
    from pathlib import Path
    from PIL import Image
    from lib.bootstrap.tutor_export import export_tutor, inspect_tutor
    from lib.contexts.datasets.infrastructure.tutor_qwen import iter_tutor_batches

    profile = Path(__file__).parents[1] / "configs/tutor-olympiad.json"
    source, batch = tmp_path / "in.jsonl", tmp_path / "run"
    diagram = tmp_path / "exercise.png"
    Image.new("RGB", (9, 9), "white").save(diagram)
    source.write_text(json.dumps(dict(case_id="one", question="color?", image=diagram.name)))
    endpoint = Endpoint(reply("White", reasoning_content="unreviewed scratch"), reply("Independent check\nPASS A"))
    endpoint.http = lambda url: {"modalities": {"vision": False}}
    with pytest.raises(ValueError, match="vision"):
        run_tutor_batch(endpoint, source, batch, None, task_profile=profile, teacher_drafts=1)
    endpoint.http = lambda url: {"modalities": {"vision": True}}
    run_tutor_batch(endpoint, source, batch, None, task_profile=profile, teacher_drafts=1)
    decision, = inspect_tutor([batch], [])
    assert decision["split"] == "hold"
    sheet, output = tmp_path / "sheet.jsonl", tmp_path / "export"
    sheet.write_text(json.dumps(dict(decision, split="evaluation", evidence="pixel inspection", fingerprint="stale")))
    with pytest.raises(ValueError, match="Stale"):
        export_tutor([batch], [], sheet, output)
    assert not output.exists()
    sheet.write_text(json.dumps(dict(decision, split="evaluation", evidence="pixel inspection")))
    export_tutor([batch], [], sheet, output)
    assert not (output / "train.jsonl").read_bytes()
    row = json.loads((output / "evaluation.jsonl").read_bytes())
    assert row["messages"] == [dict(role="user", content="color?"), dict(role="assistant", content="White")]
    assert (output / row["images"][0]).read_bytes() == diagram.read_bytes()
    assert "unreviewed scratch" in (batch / "one/01-teacher.json").read_text(encoding="utf-8")
    assert not list(iter_tutor_batches(output, None))  # Never fall back to evaluation on an empty split.
    training = tmp_path / "unpacked"
    picture = training / row["images"][0]
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"changed")
    (training / "train.jsonl").write_text(json.dumps(row))
    with pytest.raises(ValueError, match="line 1: Tutor image digest mismatch"):
        next(iter_tutor_batches(training, None))
    row["messages"][1]["reasoning_content"] = "not an answer-only record"
    (training / "train.jsonl").write_text(json.dumps(row))
    with pytest.raises(ValueError, match="line 1: Expected one tutor question"):
        next(iter_tutor_batches(training, None))


def test_design_review_keeps_thinking_and_requires_the_rendered_draft(tmp_path):
    from pathlib import Path
    from lib.bootstrap.tutor_export import export_tutor, inspect_tutor

    profile = Path(__file__).parents[1] / "configs/tutor-design.json"
    source, batch = tmp_path / "in.jsonl", tmp_path / "run"
    source.write_text(json.dumps(dict(case_id="poster", question="draw")))
    endpoint = Endpoint(reply("<svg/>"), reply("Looks good\nPASS A"))
    run_tutor_batch(endpoint, source, batch, None, task_profile=profile, teacher_drafts=1)
    author, review = endpoint.sent
    assert author["chat_template_kwargs"] == {"enable_thinking": False}
    assert review["chat_template_kwargs"] == {"reasoning_effort": "high"}
    decision, = inspect_tutor([batch], [])
    sheet = tmp_path / "sheet.jsonl"
    sheet.write_text(json.dumps(dict(decision, split="train", evidence="model accepted it")))
    with pytest.raises(ValueError, match="render inspection"):
        export_tutor([batch], [], sheet, tmp_path / "export")


def test_geometry_sketch_is_working_material_only(tmp_path):
    from hashlib import sha256
    from pathlib import Path
    from PIL import Image
    from lib.bootstrap.tutor_export import inspect_tutor

    profiles = Path(__file__).parents[1] / "configs"
    source, drawing, solution = tmp_path / "input.jsonl", tmp_path / "draw", tmp_path / "solve"
    case = dict(case_id="triangle", question="Prove the identity", image="exercise.png")
    source.write_text(json.dumps(case))
    for image, color in [("exercise", "red"), ("given", "blue"), ("render", "green")]:
        Image.new("RGB", (10, 10), color).save(tmp_path / (image + ".png"))
    sketch = "<svg><desc>草图</desc></svg>"
    preamble = "Premature answer 上一轮"
    endpoint = Endpoint(reply(preamble + sketch), reply("Drawing checked\nPASS A"),
                        reply("Self-contained proof"), reply("Identity checked\nPASS A"))
    endpoint.http = lambda url: {"modalities": {"vision": True}}
    run_tutor_batch(endpoint, source, drawing, None, teacher_drafts=1,
                    task_profile=profiles / "tutor-geometry-draw.json")
    with pytest.raises(ValueError, match="intermediate"):
        list(inspect_tutor([drawing], []))

    from unittest.mock import Mock
    from lib.bootstrap.tutor_dialogue import inspect_tutor_contrast, learn_tutor_contrast
    other = Endpoint(reply(sketch), reply("Drawing checked\nPASS A"))
    other.http = endpoint.http
    runs = [drawing, tmp_path / "alternate"]
    run_tutor_batch(other, source, runs[1], None, teacher_drafts=1,
                    task_profile=profiles / "tutor-geometry-draw.json")
    form = inspect_tutor_contrast(runs, "triangle")
    form["attempts"][0].update(outcome="failure", evidence="A preamble prevents parsing as SVG.")
    form["attempts"][1].update(outcome="success", evidence="A stand-alone SVG was delivered.")
    bank = Mock()
    learn_tutor_contrast(runs, "triangle", bank=bank, assessments=form)
    for episode in bank.learn_contrast.call_args.args[1]:
        assert episode["assessment_source"]["scope"] == "geometry_sketch_only"
        assert "image_reference_sha256" in episode["query"] and "data:image" not in str(episode)

    source.write_text(json.dumps(dict(case, render_report="inspection.json")))
    fragment = dict(start=len(preamble.encode()), end=len((preamble + sketch).encode()))
    report = dict(sha256=sha256(sketch.encode()).hexdigest(), issues=[],
                  geometry=dict(given_sha256="changed", fragment=fragment),
                  png_sha256=sha256((tmp_path / "render.png").read_bytes()).hexdigest())
    options = dict(task_profile=profiles / "tutor-geometry-proof.json", teacher_drafts=1, revise_from=drawing)
    inspection = tmp_path / "inspection.json"
    inspection.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="geometry inspection"):
        run_tutor_batch(endpoint, source, solution, None, **options)
    report["geometry"]["given_sha256"] = sha256((tmp_path / "given.png").read_bytes()).hexdigest()
    inspection.write_text(json.dumps(report))
    run_tutor_batch(endpoint, source, solution, None, **options)
    author, judge = [request["messages"] for request in endpoint.sent[-2:]]
    assert author[-2] == {"role": "assistant", "content": sketch}
    assert preamble not in str(author)
    assert author[-1]["name"] == "workflow"
    assert author[-3]["content"][1] == judge[-1]["content"][1] != author[-1]["content"][1]
    assert sketch not in str(judge) and "Self-contained proof" in str(judge)
    decision, = inspect_tutor([solution], [])
    assert decision["parent"] and decision["review"] == "review_passed"

    from lib.contexts.workflows.infrastructure.tutor_geometry import companion_input
    text = tmp_path / "text"
    assert companion_input(solution, text, []) == (endpoint.model, "text", {})
    endpoint.choices = iter([reply("Standalone by symmetry"), reply("Checked\nPASS A")])
    run_tutor_batch(endpoint, text / "input.jsonl", text / "solution", None,
                    **dict(options, revise_from=solution, task_profile=profiles / "tutor-geometry-chat.json"))
    writer, judge = [request["messages"] for request in endpoint.sent[-2:]]
    assert [m["content"] for m in writer if m["role"] == "assistant"] == [sketch, "Self-contained proof"]
    assert writer[-1]["name"] == "workflow" and "纯文字" in writer[-1]["content"]
    assert judge[-1]["content"][1] == author[-3]["content"][1]
    assert "没有额外绘图" in judge[0]["content"]
    assert sketch not in str(judge) and "Self-contained proof" not in str(judge)
    first, second = inspect_tutor([solution], [], geometry_companion=text)
    assert (first["geometry_variant"], second["geometry_variant"]) == ("illustrated", "text")
    assert second["source_has_image"] and first["geometry_pair"] == second["geometry_pair"]


def test_geometry_companion_is_one_conversation_and_two_separately_released_targets(tmp_path):
    from hashlib import sha256
    from pathlib import Path
    from PIL import Image
    from lib.bootstrap.tutor_export import export_tutor, inspect_tutor
    from lib.contexts.workflows.infrastructure.tutor_geometry import companion_input

    profiles = Path(__file__).parents[1] / "configs"
    source, first, pair = tmp_path / "input.jsonl", tmp_path / "first", tmp_path / "pair"
    case = dict(case_id="text-geometry", question="Find the radius.")
    source.write_text(json.dumps(case))
    sketch = "<svg><desc>Connect the centre</desc></svg>"
    endpoint = Endpoint(reply("By symmetry, r=1"), reply("Independent inspection\nPASS A"),
                        reply(sketch), reply("Drawn correctly\nPASS A"),
                        reply("The marked radius has length 1"), reply("Checked\nPASS A"))
    endpoint.http = lambda url: {"modalities": {"vision": True}}
    proof = dict(teacher_drafts=1, task_profile=profiles / "tutor-geometry-proof.json")
    run_tutor_batch(endpoint, source, first, None, **proof)
    assert companion_input(first, pair, [case["case_id"]]) == (endpoint.model, "draw", {})
    run_tutor_batch(endpoint, pair / "input.jsonl", pair / "draw", None, teacher_drafts=1,
                    task_profile=profiles / "tutor-geometry-draw.json", revise_from=first)
    for name, color in (("render", "green"), ("given", "blue")):
        Image.new("RGB", (8, 8), color).save(tmp_path / (name + ".png"))
    report = dict(sha256=sha256(sketch.encode()).hexdigest(), issues=[],
                  geometry=dict(given_sha256=sha256((tmp_path / "given.png").read_bytes()).hexdigest()),
                  png_sha256=sha256((tmp_path / "render.png").read_bytes()).hexdigest())
    (tmp_path / "inspection.json").write_text(json.dumps(report))
    source.write_text(json.dumps(dict(case, render_report="inspection.json")))
    for _ in range(2):
        run_tutor_batch(endpoint, source, pair / "solution", None, teacher_drafts=1,
                        task_profile=profiles / "tutor-geometry-illustrated.json", revise_from=pair / "draw")
    assert len(endpoint.sent) == 6
    writer, judge = [request["messages"] for request in endpoint.sent[-2:]]
    assert [m["content"] for m in writer if m["role"] == "assistant"] == ["By symmetry, r=1", sketch]
    assert writer[-1]["content"][1]["type"] == "image_url" and "Independent inspection" not in str(writer)
    assert "By symmetry" not in str(judge) and sketch in str(judge)
    with pytest.raises(ValueError, match="keeps its illustration"):
        list(inspect_tutor([pair / "solution"], []))
    decisions = list(inspect_tutor([first], [], geometry_companion=pair))
    path, release = tmp_path / "decisions.jsonl", tmp_path / "release"
    for decision, split in zip(decisions, ("train", "evaluation")):
        decision.update(split=split, evidence="Proof and construction inspected")

    def publish():
        path.write_text("\n".join(map(json.dumps, decisions)))
        return export_tutor([first], [], path, release, geometry_companion=pair)

    with pytest.raises(ValueError, match="inconsistent geometry pair"):
        publish()
    assert not release.exists()
    decisions[1]["split"] = "train"
    assert publish()["train"] == 2
    text, illustrated = [json.loads(line) for line in (release / "train.jsonl").read_bytes().splitlines()]
    assert set(text) == set(illustrated) == {"messages"}
    assert text["messages"][1]["content"] == "By symmetry, r=1"
    assert illustrated["messages"][1]["content"] == f"```svg\n{sketch}\n```\n\nThe marked radius has length 1"
    assert text["messages"][0] != illustrated["messages"][0]
    assert "By symmetry" not in str(illustrated) and "Independent inspection" not in str(text)


def test_checked_visual_revision_returns_to_author_only_and_replaces_the_parent(tmp_path):
    from hashlib import sha256
    from pathlib import Path
    from PIL import Image
    from lib.bootstrap.tutor_export import export_tutor, inspect_tutor

    profile = Path(__file__).parents[1] / "configs/tutor-design.json"
    source, batch, fixed = tmp_path / "in.jsonl", tmp_path / "run", tmp_path / "fixed"
    case = dict(case_id="poster", question="draw")
    source.write_text(json.dumps(case))
    author = Endpoint(reply("old art"), reply("Original\nPASS A"))
    run_tutor_batch(author, source, batch, None, task_profile=profile, teacher_drafts=1)
    report = tmp_path / "inspection.json"
    png = tmp_path / "render.png"
    Image.new("RGB", (4, 4), "gray").save(png)
    observed = dict(png_sha256=sha256(png.read_bytes()).hexdigest(), issues=[], warnings=[])
    report.write_text(json.dumps(dict(observed, sha256=sha256(b"old art").hexdigest())))
    source.write_text(json.dumps(dict(case, feedback="check contrast", render_report=report.name)))
    editor = Endpoint(reply("new art"), reply("Final\nPASS A"))
    editor.http = lambda url: {"modalities": {"vision": True}}
    editor.model = "unrelated"
    with pytest.raises(ValueError, match="original author"):
        run_tutor_batch(editor, source, fixed, None, task_profile=profile, teacher_drafts=1, revise_from=batch)
    editor.model = author.model
    run_tutor_batch(editor, source, fixed, None, task_profile=profile, teacher_drafts=1, revise_from=batch)
    work, blind = editor.sent
    assert work["messages"][-1]["name"] == "workflow"
    assert work["messages"][-1]["content"][1]["type"] == "image_url"
    assert "check contrast" in str(work) and "old art" in str(work)
    assert "old art" not in str(blind) and "check contrast" not in str(blind) and "new art" in str(blind)
    report.write_text(json.dumps(dict(observed, sha256=sha256(b"new art").hexdigest())))
    from lib.bootstrap.tutor_export import prepare_inspection
    incomplete = tmp_path / "no-partial-sheet.jsonl"
    with pytest.raises(ValueError, match="Unmatched"):
        prepare_inspection([batch], [], [report], incomplete)
    assert not incomplete.exists()
    old, new = inspect_tutor([batch, fixed], [], [report])
    new.update(split="train", evidence="inspected the revised graphic")
    decisions = tmp_path / "decisions.jsonl"
    decisions.write_text(json.dumps(old) + "\n" + json.dumps(new))
    dest = tmp_path / "release"
    assert export_tutor([batch, fixed], [], decisions, dest, [report]) == {"train": 1, "evaluation": 0, "hold": 1}
    assert json.loads((dest / "train.jsonl").read_bytes()) == {
        "messages": [dict(role="user", content="draw"), dict(role="assistant", content="new art")]}
