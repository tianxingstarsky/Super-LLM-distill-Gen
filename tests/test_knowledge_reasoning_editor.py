"""Dedicated editor protocol, atomic patches and explicit non-approval."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from lib.contexts.workflows.domain.knowledge_reasoning_editor import (
    EDIT_KNOWLEDGE_REASONING, EDIT_KNOWLEDGE_REASONING_SEGMENTS,
    apply_edits, apply_local_edits, knowledge_reasoning_editor_tool, apply_segment_edits,
    reasoning_segments, knowledge_reasoning_segment_editor_tool, prepare_self_edit_messages,
)
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.application.edit_knowledge_reasoning import EditKnowledgeReasoning


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


def submission(status, edits=(), issues=()):
    return {"role": "assistant", "content": "", "tool_calls": [{"id": "editor-1", "type": "function",
        "function": {"name": EDIT_KNOWLEDGE_REASONING,
            "arguments": json.dumps({"status": status, "edits": list(edits), "issues": list(issues)}, ensure_ascii=False)}}]}


def test_multiturn_author_tool_keeps_real_history_and_all_claims(tmp_path):
    from threading import Lock
    from types import SimpleNamespace
    from lib.contexts.workflows.infrastructure.authored_edit_adapter import author_session
    from lib.contexts.workflows.infrastructure.dialogue_adapter import CheckpointedDialogueAdapter

    reasoning = "资料显示，印费恰好 36 元。\n只有超过 36 元才免加急费。"
    answer = "不免。"
    history = [{"role": "user", "content": "印费多少？"}, {"role": "assistant", "content": "36 元。"},
               {"role": "user", "content": "能免加急吗？"}]
    prefix = [{"role": "system", "content": "合同原文。"}, *history]
    calls, checkpoints = [], {}

    def submit(messages, tools, **options):
        assert options["strict"] and options["retries"] == 1
        assert tools == [knowledge_reasoning_editor_tool()]
        assert messages[:-2] == prefix and messages[-1]["role"] == "system"
        assert messages[-2] == {"role": "assistant", "reasoning_content": reasoning, "content": answer}
        calls.append(messages)
        return submission("edited", [dict(old_text="资料显示，", new_text="")])

    def checkpoint(key, action):
        name = dialogue_digest(key)
        if name not in checkpoints:
            checkpoints[name] = action()
        return checkpoints[name]

    client = SimpleNamespace(model="author", api_format="chat", reasoning={"mode": "enabled"}, tool_turn=submit)
    runtime = SimpleNamespace(path=tmp_path, stage="multiturn", recipe={}, state={}, client=lambda *a, **kw: client,
        _client_locks={id(client): Lock()}, check_cancel=lambda: None, _lock=Lock(), event=lambda *a, **kw: None,
        checkpoint=checkpoint)
    session = author_session(client, {}, prefix, [], stage="multiturn", role="generation", max_tokens=32000)
    row = dict(id="m", question=history, reasoning=[reasoning], answer=answer, qa_contract={"qa_type": "closed_book"},
        native_generation=dict(author_session=session, content_sha256=dialogue_digest([reasoning, answer])))
    snapshot = deepcopy(row)
    edit = EditKnowledgeReasoning(CheckpointedDialogueAdapter(runtime))
    assert edit.execute(row, learning_goal="document_reading", stage="multiturn") is None
    for _ in range(2):
        receipt = edit.execute(row, learning_goal="knowledge_application", stage="multiturn")
        assert receipt["status"] == "edited" and receipt["semantic_status"] == "not_assessed"
        assert receipt["derived_reasoning"] == "印费恰好 36 元。\n只有超过 36 元才免加急费。"
        assert row == snapshot
    client.model = "other"
    issue = edit.execute(row, learning_goal="knowledge_application", stage="multiturn")
    assert issue["status"] == "needs_review" and len(calls) == 1
    client.model = "author"

    def interrupted(messages, tools, **options):
        calls.append(messages)
        options["response_details"]["incomplete_response"] = {"status": "incomplete"}
        raise ValueError("invalid_model_tool_arguments")

    client.tool_turn = interrupted
    for _ in range(2):
        incomplete = edit.execute({**row, "id": "another"}, learning_goal="knowledge_application", stage="multiturn")
        assert incomplete["reason"] == "knowledge_edit_incomplete_response"
    assert len(calls) == 2


def test_local_edit_cannot_change_conditions_or_trigger_for_legitimate_subject():
    from types import SimpleNamespace
    from lib.contexts.workflows.domain.knowledge_edit_scope import knowledge_edit_scope
    prompt = [{"role": "user", "content": "帮忙解释‘资料显示’的含义。"}]
    assert knowledge_edit_scope("‘资料显示’的意思是陈述资料内容。", prompt, {}) == (None, [])
    assert knowledge_edit_scope("Python 文档显示这一用法受支持。", prompt, {}) == (None, [])
    assert knowledge_edit_scope("从上下文判断这里指的是文件。", prompt, {}) == (None, [])
    prompt = [{"role": "user", "content": "这单要加收多少？"}]
    original = "资料显示，未满 30 元要加收。\n此单是 29 元。"
    wrong = submission("edited", [dict(old_text="资料显示，未满 30 元", new_text="超过 30 元")])
    editor = EditKnowledgeReasoning(SimpleNamespace(edit_knowledge_reasoning=lambda *a: {
        "assistant": wrong, "author_continuation": {}}))
    row = dict(id="n", question=prompt, reasoning=[original], answer="要加收。",
        native_generation=dict(author_session=dict(stage="sft", messages=prompt),
                               content_sha256=dialogue_digest([original, "要加收。"])))
    receipt = editor.execute(row, learning_goal="knowledge_application", stage="sft")
    assert receipt["status"] == "needs_review" and "derived_reasoning" not in receipt
    assert receipt["reason"] == "knowledge_edit_claim_changed"


@pytest.mark.parametrize("aside", ['注意不要说"根据材料"。直接讲易学知识。', '不要说"根据材料"之类。直接讲。'])
def test_author_can_distinguish_repeated_retrieval_cues_without_touching_classic_or_answer(aside):
    from types import SimpleNamespace

    prompt = [{"role": "user", "content": "乾卦两爻怎么理解？"}]
    quote = "《周易》原文记载：「亢龍，有悔。」"
    text = '关键材料：\n材料中提到《乾》。' + quote + '\n' + aside + '\n材料中提到《文言》。'
    answer = "《文言》有「貴而无位，高而无民」。"
    native = dict(content_sha256=dialogue_digest([text, answer]), author_session=dict(stage="sft", messages=prompt))
    row = dict(id="reading", question=prompt, reasoning=[text], answer=answer, native_generation=native,
               qa_contract={"qa_type": "closed_book"})
    calls = []

    def submit(key, session, messages, tools, *, require_tool):
        assert require_tool and session == native["author_session"]
        assert messages[:-2] == prompt and messages[-2]["content"] == answer
        anchors = json.loads(messages[-1]["content"].splitlines()[-1])
        assert [a["target"] for a in anchors] == ["关键材料：\n", "材料中提到", aside, "材料中提到"]
        calls.append(key)
        return dict(assistant=submission("edited", [a["patch"] for a in anchors]), author_continuation={})

    editor = EditKnowledgeReasoning(SimpleNamespace(edit_knowledge_reasoning=submit))
    options = dict(stage="sft", learning_goal="knowledge_application", version=2)
    assert not editor.execute({**row, "qa_contract": {"visible_context": text}}, **options)
    for real_text in (quote, "如果在材料里写道“甲为乙”，结论才有依据。", "在材料里只有少量水分。"):
        assert not editor.execute({**row, "reasoning": [real_text]}, **options)
    receipt = editor.execute(row, **options)
    assert receipt["status"] == "edited" and len(calls) == 1
    assert receipt["derived_reasoning"] == "《乾》。" + quote + "\n\n《文言》。"
    assert row["reasoning"] == [text] and row["answer"] == answer


def test_teacher_edits_recheck_closed_book_attribution_without_another_model_call():
    from types import SimpleNamespace
    from lib.contexts.workflows.application.generate_native_cot import GenerateNativeCot

    recipe = dict(node_generation={"sft": {}}, native_context_contract_version=1, knowledge_edit_version=1,
                  qa_director={"learning_goal": "knowledge_application"})
    prompt = [{"role": "user", "content": "这单要加收多少？"}]
    sample = dict(id="n", source_id="fees", messages=prompt, qa_contract={"qa_type": "closed_book"})
    port = SimpleNamespace(reject=lambda _, reason: {"status": "quarantined", "reason": reason})
    node = GenerateNativeCot(port, recipe, stage="sft")

    def revise(field, replacement):
        response = dict(reasoning="未满 30 元要加收。此单是 29 元。", answer="要加收。")
        old = "未满" if field == "reasoning" else "要加收"
        response[field] = response[field].replace(old, replacement)
        patch = dict(field="reasoning_content" if field == "reasoning" else "content",
                     changes=[dict(field=field, old_text=old, new_text=replacement)])
        details = dict(reasoning_origin="knowledge_local_edit", author_session=dict(stage="sft", messages=prompt))
        row, = node.execute(sample, {}, authored_edit=dict(**response, passage_edit=patch, details=details))
        return row

    assert revise("answer", "根据你给的资料，要加收")["reason"] == "knowledge_answer_false_attribution"
    assert revise("reasoning", "资料显示，未满")["reason"] == "knowledge_source_attribution"
    revised = revise("answer", "需要加收费用")
    assert revised["status"] == "eligible" and revised["reasoning_origin"] == "knowledge_local_edit"
    assert revised["native_generation"]["raw_reasoning_preserved"] is False


def run_author_edits(reasoning, replacements, *, issues=(), answer="爻位有别。", evidence=()):
    from lib.contexts.workflows.application.generate_native_cot import GenerateNativeCot
    from lib.model_response_details import ModelJSONResult

    prompt = [{"role": "user", "content": "两爻如何区分？"}]
    session = dict(stage="sft", messages=prompt)
    contract = dict(qa_type="closed_book", learning_goal="knowledge_application", evidence_quotes=list(evidence))
    sample = dict(id="edit", source_id="text", messages=prompt, qa_contract=contract)
    recipe = dict(node_generation={"sft": {}}, native_context_contract_version=1, knowledge_edit_version=1,
                  knowledge_attribution_version=2, knowledge_application_voice_version=3,
                  native_surface_repair_version=1, qa_director={"learning_goal": "knowledge_application"})
    seen = []

    class Port:
        def request(self, *args, **kwargs):
            return ModelJSONResult(dict(reasoning=reasoning, answer=answer), dict(author_session=session))

        def reject(self, _, reason):
            return dict(status="quarantined", reason=reason)

        def edit_knowledge_reasoning(self, key, recorded, messages, tools, *, require_tool):
            assert require_tool and recorded == session and messages[-2]["content"] == answer
            material = json.loads(messages[-1]["content"].splitlines()[-1])
            if key[2] == "knowledge_self_edit_v2":
                assistant = submission("edited", [a["patch"] for a in material], issues)
            else:
                number, = material["editable"]
                replacement = replacements[len(seen)]
                seen.append(material["editable"][number])
                edits = [dict(number=int(number), replacement=replacement)] if replacement else []
                assistant = {"role": "assistant", "tool_calls": [{"function": {
                    "name": "repair_draft_surface", "arguments": json.dumps(dict(edits=edits))}}]}
            return dict(assistant=assistant, author_continuation={})

    row, = GenerateNativeCot(Port(), recipe, stage="sft").execute(sample, {}, draft=True)
    assert row["answer"] == answer
    return row, seen


def test_v2_cached_selection_keeps_exact_separators_and_rejects_a_changed_claim():
    marker = "注意不要说「根据材料」。"
    original = "爻位有别。" + marker + "\r\n不得推断结果。"
    candidates = [dict(old_text=marker, new_text="")]
    for suffix in ("\n", "\r\n", "\n\n"):
        turn = submission("edited", [dict(old_text=marker + suffix, new_text="")])
        edited, patch = apply_local_edits(original, turn, candidates=candidates, final_answer="有别。")
        assert edited == "爻位有别。\r\n不得推断结果。"
        assert patch["selected_numbers"] == [1] and patch["edits"] == candidates
    with pytest.raises(ValueError, match="stale_edit"):
        apply_local_edits(original, submission("edited", [dict(old_text=marker + "\n不", new_text="")]),
                          candidates=candidates, final_answer="有别。")


@pytest.mark.parametrize("replacement", ["该句尚未核实。", ""])
def test_checked_partial_patch_and_sentence_commit_together(replacement):
    raw = "爻位有别。注意不要说「根据材料」。资料里没有给出原句。"
    row, seen = run_author_edits(raw, [replacement])
    native = row["native_generation"]
    assert seen == ["资料里没有给出原句。"]
    if replacement:
        assert row["status"] == "eligible" and row["reasoning"] == ["爻位有别。" + replacement]
        assert native["knowledge_edit"]["original_reasoning"] == raw
        assert native["surface_repair"]["original"]["reasoning_content"] == "爻位有别。资料里没有给出原句。"
        assert native["raw_reasoning_preserved"] is False
    else:
        assert row["status"] == "quarantined" and row["reasoning"] == [raw]
        assert native["knowledge_edit"]["status"] == "needs_review" and native["raw_reasoning_preserved"]


def test_narrow_author_findings_and_quoted_locators_remain_bound():
    lead = "原文说什么？注意不要说「根据材料」。"
    quote = '出自《placeholder》"乾元用九"那一段'
    raw = lead + quote + "，另有一解。"
    report = [dict(quote=quote, reason="书名疑为占位。")]
    corrected = '出自"乾元用九"那一段'
    row, seen = run_author_edits(raw, [corrected], issues=report, evidence=["乾元「用九」、天下治也。"])
    assert seen == [quote] and row["reasoning"] == ["原文说什么？" + corrected + "，另有一解。"]
    for evidence, replacements in [([], []), (["乾元用九"], ["出自《其他》。"])]:
        row, _ = run_author_edits(raw, replacements, issues=report, evidence=evidence)
        assert row["status"] == "quarantined" and row["reasoning"] == [raw]
    label = "关于《需》卦卦辞在提供的资料里："
    row, seen = run_author_edits(lead + label + "有孚。", ["《需》卦卦辞为："],
                                 issues=[dict(quote=label, reason="来源旁白。")])
    assert seen == [label] and row["reasoning"] == ["原文说什么？《需》卦卦辞为：有孚。"]


def test_wording_aside_with_a_comma_is_offered_as_one_patch_without_the_citation():
    raw = '爻位有别。注意：不要说"根据提供的材料"，直接把知识用起来。应对照「有孚」。'
    row, seen = run_author_edits(raw, [])
    assert row["reasoning"] == ["爻位有别。应对照「有孚」。"]
    assert row["native_generation"]["knowledge_edit"]["original_reasoning"] == raw
    assert not seen


def test_author_edits_only_the_private_lead_in_before_a_named_quotation():
    raw = '逐字比对。In the given text: 《象》曰：「噬膚滅鼻」、乘剛也。'
    row, seen = run_author_edits(raw, [])
    assert row["reasoning"] == [raw.replace("In the given text: ", "")]
    assert not seen


@pytest.mark.parametrize("last", ["爻位的不同支持这个区分。", "这里也是内部证据。"])
def test_translated_leak_returns_once_to_the_author_and_is_rechecked(last):
    raw = "爻位有别。Great internal evidence."
    first = "此处属于内部证据，需核对其是否足以支持当前结论。"
    row, seen = run_author_edits(raw, [first, last])
    assert seen == ["Great internal evidence.", first]
    receipt = row["native_generation"]["surface_repair"]
    assert receipt["followup"]["patch"]["edits"][0]["old_text"] == first
    if "内部证据" in last:
        assert row["status"] == "quarantined" and row["reasoning"] == [raw]
    else:
        assert row["reasoning"] == ["爻位有别。" + last]
        assert receipt["original"]["reasoning_content"] == raw


def test_private_wording_removable_but_protected_quotation_must_survive_retry():
    from lib.contexts.workflows.domain.knowledge_edit_scope import preserves_quoted_text
    cue = '不要说"根据给出的材料"。'
    assert preserves_quoted_text(cue, "核实爻位。")
    assert not preserves_quoted_text(cue, "核实爻位。", visible="根据给出的材料")
    assert not preserves_quoted_text(cue + "《需》", "《乾》")
    assert preserves_quoted_text('"使用教师资料支持的必要事实."', "核对原文。", instructions="使用教师资料支持的必要事实。")
    raw = "爻位有别。资料里没有给出「有孚」的注解。"
    row, seen = run_author_edits(raw, ["注解尚未核实。", "「有孚」的注解尚未核实。"])
    assert seen == [raw.split("。")[1] + "。"] * 2
    assert row["reasoning"] == ["爻位有别。「有孚」的注解尚未核实。"]
    assert "rejected_attempt" in row["native_generation"]["surface_repair"]


@pytest.mark.parametrize("replacement,accepted", [("爻", True), ("卦", False), ("爻位", False), ("", False)])
def test_only_single_supported_damaged_character_is_addressable(replacement, accepted):
    raw = "爻位有别。若以\ufffd位计，可再核实。"
    row, seen = run_author_edits(raw, [replacement])
    assert seen == ["\ufffd"]
    assert row["status"] == ("eligible" if accepted else "quarantined")
    assert row["reasoning"] == [raw.replace("\ufffd", "爻") if accepted else raw]
    assert row["native_generation"]["raw_reasoning_preserved"] is not accepted


def segment_submission(status, edits=(), issues=()):
    assistant = submission(status, edits, issues)
    assistant["tool_calls"][0]["function"]["name"] = EDIT_KNOWLEDGE_REASONING_SEGMENTS
    return assistant


def test_local_reference_edits_preserve_other_reasoning_conditions_and_raw_hashes():
    original = "  据材料，分类先确定标签。\n目标类别不保证标签正确；未知条件仍未确定。\n根据材料，摘要先生成输入。  "
    assistant = submission("edited", [
        {"old_text": "根据材料，摘要", "new_text": "摘要"},
        {"old_text": "据材料，分类", "new_text": "分类"}])
    before = deepcopy(assistant)
    derived, receipt = apply_edits(original, assistant)
    assert derived == "  分类先确定标签。\n目标类别不保证标签正确；未知条件仍未确定。\n摘要先生成输入。  "
    assert receipt["original_sha256"] == sha256(original.encode("utf-8")).hexdigest()
    assert receipt["derived_sha256"] == sha256(derived.encode("utf-8")).hexdigest()
    assert receipt["changed"] and receipt["semantic_status"] == "not_assessed"
    assert assistant == before
    tool = knowledge_reasoning_editor_tool()
    assert tool["function"]["strict"] is True
    schema = tool["function"]["parameters"]
    assert set(schema["required"]) == {"status", "edits", "issues"}
    assert schema["additionalProperties"] is False
    assert "reasoning_trace" not in repr(schema) and "answer" not in schema["properties"]
    assert all(name not in repr(schema) for name in ("minLength", "maxLength", "minItems", "maxItems"))


def test_unchanged_and_safe_edits_with_content_issues_never_claim_quality_approval():
    original = "根据材料，A只能导致B；必要条件尚未明确。"
    unchanged, receipt = apply_edits(original, submission("unchanged"))
    assert unchanged == original and not receipt["changed"]
    derived, pending = apply_edits(original, submission("needs_content_repair",
        [{"old_text": "根据材料，", "new_text": ""}],
        [{"quote": "A只能导致B", "reason": "唯一性未被证明，不能用措辞清理替代事实修复。"}]))
    assert derived == "A只能导致B；必要条件尚未明确。"
    assert pending["status"] == "needs_content_repair" and pending["content_repair_required"]
    assert pending["semantic_status"] == receipt["semantic_status"] == "not_assessed"
    with pytest.raises(ValueError, match="status_mismatch"):
        apply_edits(original, submission("unchanged", [{"old_text": "根据材料，", "new_text": ""}]))


def test_edit_targets_must_be_current_unique_and_disjoint_before_any_replacement():
    original = "abcde abcde xy"
    cases = [
        ([{"old_text": "abcde", "new_text": "A"}], "ambiguous_edit"),
        ([{"old_text": "missing", "new_text": "A"}], "stale_edit"),
        ([{"old_text": "de xy", "new_text": "A"}, {"old_text": "xy", "new_text": "B"}], "overlapping_edits"),
        ([{"old_text": "xy", "new_text": "xy"}], "unchanged_edit"),
    ]
    for edits, error in cases:
        assistant = submission("edited", edits)
        before = deepcopy(assistant)
        with pytest.raises(ValueError, match=error):
            apply_edits(original, assistant)
        assert assistant == before
    with pytest.raises(ValueError, match="ambiguous_edit"):
        apply_edits("aaa", submission("edited", [{"old_text": "aa", "new_text": "b"}]))


def test_closed_single_tool_submission_rejects_prose_extra_fields_and_duplicate_json_keys():
    original = "Keep this original reasoning."
    for invalid in (
        {**submission("unchanged"), "content": "Here is my edited text."},
        {**submission("unchanged"), "tool_calls": submission("unchanged")["tool_calls"] * 2},
    ):
        with pytest.raises(ValueError, match="invalid_submission"):
            apply_edits(original, invalid)
    assistant = submission("unchanged")
    for raw, error in (
        ('{"status":"unchanged","edits":[],"issues":[],"answer":"changed"}', "invalid_schema"),
        ('{"status":"unchanged","status":"edited","edits":[],"issues":[]}', "duplicate_field"),
        ('{"status":"unchanged","edits":[],"issues":[]}}', "invalid_json"),
    ):
        assistant["tool_calls"][0]["function"]["arguments"] = raw
        with pytest.raises(ValueError, match=error):
            apply_edits(original, assistant)


def test_empty_reasoning_invalid_literals_and_unbound_issue_cannot_replace_original():
    original = "完整推导保留。"
    for assistant, error in (
        (submission("edited", [{"old_text": original, "new_text": ""}]), "empty_reasoning"),
        (submission("edited", [{"old_text": "", "new_text": "新内容"}]), "invalid_schema"),
        (submission("edited", [{"old_text": "推导", "new_text": "\ud800"}]), "invalid_text"),
        (submission("needs_content_repair", issues=[{"quote": "不存在的引文", "reason": "未定位"}]), "unbound_issue"),
    ):
        with pytest.raises(ValueError, match=error):
            apply_edits(original, assistant)
    answer = "A只能导致B。"
    issue = submission("needs_content_repair", issues=[{"quote": "A只能导致B", "reason": "最终答案中的唯一性尚未成立。"}])
    with pytest.raises(ValueError, match="unbound_issue"):
        apply_edits(original, issue)
    derived, pending = apply_edits(original, issue, final_answer=answer)
    assert derived == original and pending["content_repair_required"]
    assert pending["fixed_answer_sha256"] == sha256(answer.encode("utf-8")).hexdigest()
    assert answer == "A只能导致B。" and pending["semantic_status"] == "not_assessed"


def test_segment_ids_edit_repeated_paragraphs_while_host_preserves_all_separators():
    original = "\n\n相同段落。\r\n保留条件。\r\n \t\r\n相同段落。\r\n保留条件。\n\n\n末段。\r\n"
    segments = reasoning_segments(original)
    assert len(segments) == 3 and segments[0]["text"] == segments[1]["text"]
    assert len({part["segment_id"] for part in segments}) == 3
    assert all(original[part["start"]:part["end"]] == part["text"] for part in segments)
    replacement = "独立事实。\n保留条件。"
    assistant = segment_submission("edited", [{"segment_id": segments[1]["segment_id"], "new_text": replacement}])
    before = deepcopy(assistant)
    derived, receipt = apply_segment_edits(original, assistant, final_answer="固定答案。")
    assert derived == "\n\n相同段落。\r\n保留条件。\r\n \t\r\n独立事实。\n保留条件。\n\n\n末段。\r\n"
    assert receipt["version"] == 2 and receipt["semantic_status"] == "not_assessed"
    assert receipt["edits"] == [{"segment_id": segments[1]["segment_id"],
        "old_text": "相同段落。\r\n保留条件。", "new_text": replacement}]
    assert assistant == before
    schema = knowledge_reasoning_segment_editor_tool(segments)["function"]["parameters"]
    edit_schema = schema["properties"]["edits"]["items"]
    assert set(edit_schema["properties"]) == {"segment_id", "new_text"}
    assert edit_schema["properties"]["segment_id"]["enum"] == [part["segment_id"] for part in segments]
    unchanged, receipt = apply_segment_edits(original, segment_submission("unchanged"))
    assert unchanged == original and not receipt["changed"]


def test_compact_paragraph_deletions_keep_proof_text_and_existing_spacing():
    original = ("\r\n开头旁白\r\n\r\n适用条件\r\n  - 保留缩进\r\n \t\r\n重复一\r\n\r\n重复二"
                "\r\n\r\n中间公式 x = 2\n\n\n独立验算\n\n结尾旁白\r\n")
    segments = reasoning_segments(original)
    assistant = segment_submission("edited", [
        {"segment_id": segments[index]["segment_id"], "new_text": replacement}
        for index, replacement in ((0, ""), (2, ""), (3, " \n"), (6, ""))
    ])
    old_layout, previous = apply_segment_edits(original, assistant, final_answer="固定答案。")
    edited, receipt = apply_segment_edits(original, assistant, final_answer="固定答案。", compact_deleted_paragraphs=True)

    assert edited == "\r\n适用条件\r\n  - 保留缩进\r\n \t\r\n中间公式 x = 2\n\n\n独立验算\r\n"
    assert [line for line in old_layout.splitlines() if line.strip()] == [line for line in edited.splitlines() if line.strip()]
    assert previous["version"] == 2 and receipt["version"] == 4
    assert receipt["edits"] == previous["edits"] and receipt["status"] == previous["status"]
    assert receipt["fixed_answer_sha256"] == previous["fixed_answer_sha256"]
    assert receipt["derived_sha256"] == sha256(edited.encode("utf-8")).hexdigest()
    assert receipt["semantic_status"] == "not_assessed"
    unchanged, receipt = apply_segment_edits(original, segment_submission("unchanged"), compact_deleted_paragraphs=True)
    assert unchanged == original and not receipt["changed"]


def test_duplicate_unknown_and_stale_segment_ids_cannot_partially_apply():
    original = "第一段。\n\n第二段。"
    first = reasoning_segments(original)[0]["segment_id"]
    stale = reasoning_segments(original + "\n")[0]["segment_id"]
    for edits, error in (
        ([{"segment_id": first, "new_text": "A"}, {"segment_id": first, "new_text": "B"}], "duplicate_segment"),
        ([{"segment_id": first, "new_text": "A"}, {"segment_id": "unknown", "new_text": "B"}], "invalid_schema"),
        ([{"segment_id": stale, "new_text": "A"}], "invalid_schema"),
        ([{"segment_id": first, "new_text": "第一段。"}], "unchanged_edit"),
    ):
        assistant = segment_submission("edited", edits)
        before = deepcopy(assistant)
        with pytest.raises(ValueError, match=error):
            apply_segment_edits(original, assistant)
        assert assistant == before


def test_self_edit_preparation_preserves_actual_prefix_native_channels_and_roles():
    prefix = [{"role": "system", "content": "Frozen instructions."},
        {"role": "system", "content": "Exact teacher excerpt.\r\n"},
        {"role": "user", "content": "Which generation order fits these two batches?"}]
    actual = {"role": "assistant", "content": "固定原答案。",
        "reasoning_content": "  完整原生推理。\r\n保留每一行。\n"}
    instruction = "应用要求只提交原推理的编辑补丁，原答案保持不变。"
    before = deepcopy((prefix, actual))
    messages, receipt = prepare_self_edit_messages(prefix, actual, instruction)
    assert messages[:len(prefix)] == prefix
    assert messages[-2:] == [actual, {"role": "system", "content": instruction}]
    assert sum(message["role"] == "user" for message in messages) == 1
    assert all("tool_calls" not in message for message in messages)
    assert receipt["original_reasoning_sha256"] == sha256(actual["reasoning_content"].encode("utf-8")).hexdigest()
    assert receipt["fixed_answer_sha256"] == sha256(actual["content"].encode("utf-8")).hexdigest()
    assert receipt["reasoning_scope"] == "full_original_reasoning_content"
    assert receipt["provenance_scope"] == "message_and_channel_hashes_only"
    assert receipt["semantic_status"] == "not_assessed" and "author" not in receipt
    assert (prefix, actual) == before
    messages[0]["content"] = "local edit"
    messages[-2]["reasoning_content"] = "local edit"
    assert (prefix, actual) == before


def test_self_edit_rejects_missing_historical_thoughts_without_filling_synthetic_history():
    prefix = [{"role": "system", "content": "Frozen instructions."},
        {"role": "assistant", "content": "Synthetic teacher text has no native history."},
        {"role": "user", "content": "Explain the method."}]
    actual = {"role": "assistant", "content": "原答案。", "reasoning_content": "真实原生推理。"}
    before = deepcopy((prefix, actual))
    with pytest.raises(ValueError, match="history_reasoning_missing"):
        prepare_self_edit_messages(prefix, actual, "Edit only the existing reasoning.")
    assert "reasoning_content" not in prefix[1] and (prefix, actual) == before
    with pytest.raises(ValueError, match="native_feedback_reasoning_missing"):
        prepare_self_edit_messages([prefix[0], prefix[-1]], {"role": "assistant", "content": "只有答案。"}, "Edit.")


def test_local_only_rejects_full_or_split_rewrites_without_changing_legacy_replay():
    original = "\n第一条判断。\r\n \t\r\n第二条判断！\n"
    cases = [
        [{"old_text": original, "new_text": "完整新稿。"}],
        [{"old_text": original.strip(), "new_text": "仅保留外侧空白的新稿。"}],
        [{"old_text": "第一条判断", "new_text": "分类先选标签"},
         {"old_text": "第二条判断", "new_text": "摘要先有原文"}],
    ]
    for edits in cases:
        assistant = submission("edited", edits)
        before = deepcopy(assistant)
        with pytest.raises(ValueError, match="full_rewrite_forbidden"):
            apply_local_edits(original, assistant)
        legacy, receipt = apply_edits(original, assistant)
        assert legacy != original and receipt["version"] == 1
        assert assistant == before
    segments = reasoning_segments(original)
    legacy, receipt = apply_segment_edits(original, segment_submission("edited", [
        {"segment_id": part["segment_id"], "new_text": f"新段落{index}。"}
        for index, part in enumerate(segments)]))
    assert legacy != original and receipt["version"] == 2


def test_local_only_allows_scattered_phrase_edits_and_keeps_unchanged_or_pending_status():
    original = "  据材料，分类先选标签。\r\n\r\n根据文本，摘要先有原文。\n"
    edits = [{"old_text": "据材料，", "new_text": ""}, {"old_text": "根据文本，", "new_text": ""}]
    answer = "固定原答案。"
    for status, patches, issues in (
        ("edited", edits, []),
        ("unchanged", [], []),
        ("needs_content_repair", edits, [{"quote": "固定原答案", "reason": "固定答案仍需核对。"}]),
    ):
        assistant = submission(status, patches, issues)
        before = deepcopy(assistant)
        derived, receipt = apply_local_edits(original, assistant, final_answer=answer)
        assert derived == (original if not patches else "  分类先选标签。\r\n\r\n摘要先有原文。\n")
        assert receipt["version"] == 3 and receipt["application"] == "atomic_local_replacements"
        assert receipt["sha256"] == dialogue_digest({key: value for key, value in receipt.items() if key != "sha256"})
        assert receipt["original_sha256"] == sha256(original.encode("utf-8")).hexdigest()
        assert receipt["status"] == status and receipt["content_repair_required"] == (status == "needs_content_repair")
        assert receipt["semantic_status"] == "not_assessed" and assistant == before
