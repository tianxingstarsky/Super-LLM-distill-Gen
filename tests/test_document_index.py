"""Cross-run retrieval reuses rankings without sharing another run's evidence."""

import json
from hashlib import sha256

import numpy as np
import pytest
from test_workflow_source_context import cleaned, rows, workflow

from lib.contexts.workflows.application.document_branches import (
    DocumentBranch,
    QuestionScenario,
)
from lib.contexts.workflows.infrastructure import document_embeddings
from lib.contexts.workflows.infrastructure.answer_retrieval import (
    retrieve_answer_evidence,
)
from lib.contexts.workflows.infrastructure.document_scenarios import (
    prepare_question_sources,
)
from lib.infrastructure.workflow_source_context import prepare_source_context_packs


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    """Only the deterministic encoder below is used."""
    yield


@pytest.fixture
def encoded(monkeypatch):
    documents = []

    class Encoder:
        identity = "offline-cold-synonym-v1"

        def embed(self, texts):
            documents.extend(texts)
            return np.array([[1, 0] if "cold" in t else [-1, 0] for t in texts], dtype=np.float32)

        def query(self, text):
            return np.array([1, 0] if "frigid" in text else [0, 1], dtype=np.float32)

    monkeypatch.setattr(document_embeddings, "get_embedder", Encoder)
    monkeypatch.setattr(document_embeddings, "passages", lambda text: [(0, len(text))])
    return documents


def prepare(root, run, units, **config):
    path = root / "workflows" / run
    path.mkdir(parents=True)
    runtime = workflow(path)
    runtime.recipe.update({"document_index_version": 1, "answer_retrieval_version": 1, **config})
    prepared = list(prepare_source_context_packs(runtime, rows(path, units)))
    manifest = json.loads((path / "source-context/manifest.json").read_text(encoding="utf-8"))
    return runtime, prepared, manifest["index_reuse"]


@pytest.mark.parametrize("suffix", [".md", ".jsonl"])
def test_ordinary_topic_cap_keeps_remote_answer_passages_out_of_questions_and_cpt(tmp_path, encoded, suffix):
    from lib.contexts.workflows.application.document_branches import answer_index_tail
    from lib.infrastructure import training_workflow as engine
    from lib.infrastructure.workflow_source_context import load_context_pack

    texts = [
        "Opening instructions cover the first inspection of the warehouse doors.",
        "A temperature alarm is installed in the dispatch room and tested every month.",
        "The cold storage room is behind the loading area and has an independent power supply.",
    ]
    path = tmp_path / ("manual" + suffix)
    document = "\n".join(texts)
    other = "Another customer has a different cold storage system."
    if suffix == ".jsonl":
        document = "\n".join(json.dumps({"text": t}) for t in (document, other))
    path.write_text(document, encoding="utf-8")
    output = tmp_path / "output"
    run_id = engine.create_run(
        output, sources=[path], targets=["cpt", "sft"], max_units=1,
        qa_director={"enabled": True, "learning_goal": "knowledge_application"},
    )
    runtime = engine.Workflow(output, run_id, tmp_path, generator=object(), jev=object())
    source = runtime.recipe["sources"][0]["sha256"]
    units = [cleaned(i, value, source=source) for i, value in enumerate(texts)]
    if suffix == ".jsonl":
        units.append(cleaned(3, other, source=source))
        units[-1]["source_location"]["record"] = "chapter:2"
    tail = answer_index_tail(runtime.recipe, units, 1, len(units))
    (unit,) = runtime.prepare_clean_sources(units[:1], **tail)
    visible = load_context_pack(runtime.path, unit["source_context_pack"])
    assert [row["text"] for row in visible["materials"]] == texts[:1]
    assert len(runtime._shared_cleaned_rows) == 1
    assert runtime.state["input_summary"]["answer_index"]["indexed_extra"] == 2
    assert encoded == texts
    question = 'How do the "Opening instructions" relate to temperature and frigid conditions?'
    hits = retrieve_answer_evidence(runtime, unit, question)
    assert {h["text"] for h in hits} == set(texts[1:])
    # A model-cleaned task may reuse its completed primary stage, but cannot
    # run additional paid cleaning or index the unchecked remainder.
    runtime.recipe["cpt_processing"] = {"mode": "model"}
    runtime.stage_items = lambda *args: runtime._shared_cleaned_rows
    (limited,) = runtime.prepare_clean_sources(units[:1], **answer_index_tail(runtime.recipe, units, 1, len(units)))
    assert runtime.state["input_summary"]["answer_index"]["cleaning_limited"] is True
    assert not retrieve_answer_evidence(runtime, limited, "frigid")
    runtime.recipe.pop("answer_focus_complement")
    assert answer_index_tail(runtime.recipe, units, 1, len(units)) == {}


def test_mixed_director_reuses_local_window_while_author_searches_full_document(tmp_path, encoded):
    director = {"enabled": True, "learning_goal": "mixed",
                "learning_goal_mix": {"version": 1, "document_reading_probability": 0.2}}
    units = [cleaned(i, text) for i, text in enumerate(("title", "opening", "details", "cold storage"))]
    runtime, prepared, _ = prepare(
        tmp_path, "mixed", units, answer_retrieval_version=2, answer_focus_complement=1,
        source_context_scope_version=1, qa_director=director,
    )
    first, second, _, last = prepared
    assert first["source_context_pack"] == second["source_context_pack"] != last["source_context_pack"]
    assert [h["text"] for h in retrieve_answer_evidence(runtime, first, '"title" frigid')] == ["cold storage"]
    runtime.recipe.pop("answer_focus_complement")
    assert retrieve_answer_evidence(runtime, first, '"title" frigid') == []


def test_repeated_matches_never_return_overlapping_offsets(tmp_path, encoded):
    body = " ".join(f"pump outlet {i}" for i in range(320))
    runtime, (anchor, _), _ = prepare(
        tmp_path, "overlap", [cleaned(0, "service"), cleaned(1, body)],
        answer_retrieval_version=2, answer_focus_complement=1, answer_sentence_context=1,
    )
    hits = sorted(retrieve_answer_evidence(runtime, anchor, "pump"), key=lambda h: h["start"])
    assert len(hits) >= 2
    assert all(body[h["start"] : h["end"]] == h["text"] for h in hits)
    assert all(a["end"] <= b["start"] for a, b in zip(hits, hits[1:]))


def test_question_limit_and_local_window_do_not_limit_answer_lookup(tmp_path, encoded):
    from lib.infrastructure.workflow_source_context import load_context_pack

    tmp_path = tmp_path / "workflows" / "focus"
    tmp_path.mkdir(parents=True)
    runtime = workflow(tmp_path)
    runtime.state = {"input_summary": {}}
    runtime.save = lambda: None
    (tmp_path / "inputs").mkdir()
    document = ["Title", "opening", "detail", "another section", "cold storage"]
    raw = "\n".join(document).encode()
    (tmp_path / "inputs/manual.md").write_bytes(raw)
    identity = sha256(raw).hexdigest()
    runtime.recipe.update(
        sources=[{"file": "manual.md", "sha256": identity}],
        document_index_version=1,
        answer_retrieval_version=2,
        require_document_embeddings=True,
        max_units=1,
        director_focus_neighbors=1,
    )
    units = [cleaned(i, value, source=identity) for i, value in enumerate(document)]
    indexed = prepare_source_context_packs(runtime, rows(tmp_path, units))
    branch = DocumentBranch(
        "test",
        "test",
        1,
        lambda text, seed: QuestionScenario(
            "role guidance", lambda focus, index: {"id": seed + index}, frozenset({text.splitlines()[0]})
        ),
    )
    scenario, anchors = prepare_question_sources(runtime, branch, {"seed": 11}, indexed)
    (anchor,) = anchors
    assert anchor["text"] == "opening"
    visible = load_context_pack(tmp_path, anchor["source_context_pack"])
    assert [row["text"] for row in visible["materials"]] == document[:3]
    plan = {"candidates": [{"teacher_evidence": anchor["text"]}]}
    scenario.enrich(plan, first_index=3)
    assert plan["candidates"][0]["scenario"] == {"id": 14}
    (hit,) = retrieve_answer_evidence(runtime, anchor, "frigid")
    assert hit["text"] == document[-1] and hit["retrieval"]["channels"] == ["vector"]
    assert len(encoded) == len(document)


def test_reorder_reuses_each_document_with_current_ids_and_only_rebuilds_changed_text(tmp_path, encoded):
    units = [cleaned(0, "opening"), cleaned(1, "cold storage"), cleaned(0, "hot tea", source="tea")]
    _, _, first = prepare(tmp_path, "first", units)
    assert first["misses"] == 2 and len(encoded) == 3
    encoded.clear()

    reordered = [dict(unit, id="new-" + unit["id"]) for unit in [units[2], *units[:2]]]
    runtime, (_, anchor, target), second = prepare(tmp_path, "second", reordered, brief="Another task")
    assert second["hits"] == 2 and second["units_reused"] == 3 and encoded == []
    (hit,) = retrieve_answer_evidence(runtime, anchor, "frigid")
    assert hit["unit_id"] == target["id"] and hit["text"] == target["text"]

    reordered[0] = cleaned(0, "iced tea", source="tea")
    _, _, third = prepare(tmp_path, "third", reordered)
    assert third["hits"] == third["misses"] == 1 and encoded == ["iced tea"]


def test_semantic_only_answer_quotes_authenticated_span_without_lexical_overlap(
    tmp_path, encoded, monkeypatch
):
    prefix = "Introduction. " * 150
    body = prefix + "cold storage"
    monkeypatch.setattr(
        document_embeddings,
        "passages",
        lambda text: [(0, len(prefix)), (len(prefix), len(text))] if text == body else [(0, len(text))],
    )
    runtime, (anchor, _), _ = prepare(tmp_path, "semantic", [cleaned(0, "opening"), cleaned(1, body)])
    (hit,) = retrieve_answer_evidence(runtime, anchor, "frigid")
    assert hit["start"] > 0 and hit["text"] == body[hit["start"] : hit["end"]]
    assert "cold storage" in hit["text"]
    assert retrieve_answer_evidence(runtime, anchor, "unrelated") == []


def test_lexical_search_survives_missing_model_and_deleted_shared_index(tmp_path, monkeypatch):
    monkeypatch.setattr(document_embeddings, "get_embedder", lambda: None)
    runtime, (anchor, target), _ = prepare(
        tmp_path, "lexical", [cleaned(0, "opening"), cleaned(1, "cold storage")]
    )
    (hit,) = retrieve_answer_evidence(runtime, anchor, "storage")
    assert hit["text"] == target["text"]
    (index,) = (tmp_path / ".source-library/retrieval").rglob("*.sqlite3")
    index.unlink()
    assert retrieve_answer_evidence(runtime, anchor, "storage") == [hit]
    assert not index.exists()


@pytest.mark.parametrize("version", [1, 2])
def test_lexical_and_semantic_results_cannot_cross_jsonl_records(tmp_path, encoded, version):
    units = [cleaned(i, text) for i, text in enumerate(["opening", "cold storage", "cold unrelated storage"])]
    units[-1]["source_location"]["record"] = "chapter:2"
    runtime, (anchor, allowed, _), _ = prepare(
        tmp_path,
        "records",
        units,
        answer_retrieval_version=version,
        sources=[{"sha256": "manual", "file": "0000.jsonl"}],
        source_context_scope_version=1,
    )
    for question in ("storage", "frigid"):
        (hit,) = retrieve_answer_evidence(runtime, anchor, question)
        assert hit["unit_id"] == allowed["id"]
        assert retrieve_answer_evidence(runtime, dict(anchor, source_location={}), question) == []


def test_v2_contributions_and_strict_embedding_failures(tmp_path, encoded, monkeypatch):
    units = [cleaned(0, "opening"), cleaned(1, "cold storage"), cleaned(2, "cold valve", source="other")]
    config = dict(answer_retrieval_version=2, require_document_embeddings=True)
    runtime, (anchor, target, _), _ = prepare(tmp_path, "hybrid", units, **config)
    (hit,) = retrieve_answer_evidence(runtime, anchor, "frigid storage")
    details = hit["retrieval"]
    assert details["channels"] == ["bm25", "vector"]
    assert details["document_bm25_rank"] == details["bm25_rank"] == details["vector_rank"] == 1
    assert details["cosine"] == 1 and details["contains_vector_span"]
    assert target["text"][details["vector_start"] : details["vector_end"]] == hit["text"]
    assert details["vector_model"] == "offline-cold-synonym-v1"
    monkeypatch.setattr(document_embeddings, "get_embedder", lambda: None)
    with pytest.raises(ValueError, match="document_embeddings_unavailable"):
        retrieve_answer_evidence(runtime, anchor, "storage")
    with pytest.raises(ValueError, match="document_embeddings_unavailable"):
        prepare(tmp_path, "unavailable", units, **config)
    runtime.recipe.pop("require_document_embeddings")
    (lexical,) = retrieve_answer_evidence(runtime, anchor, "storage")
    assert lexical["retrieval"]["channels"] == ["bm25"]
    assert "cosine" not in lexical["retrieval"]
    runtime.recipe["require_document_embeddings"] = True
    for path in (tmp_path / ".source-library/retrieval").rglob("*.sqlite3"):
        path.unlink()
    with pytest.raises(ValueError, match="document_embedding_index_unavailable"):
        retrieve_answer_evidence(runtime, anchor, "storage")


def test_v2_topic_change_and_narrowed_scopes_do_not_inherit_prior_queries():
    from lib.contexts.workflows.domain.answer_context import answer_query

    recipe = {"answer_retrieval_version": 2, "qa_director": {"learning_goal": "knowledge_application"}}
    sample = {"kind": "document", "qa_contract": {"source_line_ranges": [{"material_id": "anchor"}]}}
    task = {
        "source": {"text": "anchor"},
        "prompt": [
            {"role": "user", "content": "电源故障怎么办？"},
            {"role": "assistant", "content": "历史建议"},
            {"role": "user", "content": "如何选择冷库的位置？"},
            {"role": "system", "content": "制题要求"},
        ],
    }
    question = answer_query(recipe, "multiturn", sample, task, {"source_scope": "available_context"})
    assert question.text == "如何选择冷库的位置？" and question.history_turns == 0
    assert answer_query(recipe, "multiturn", sample, task, {"source_scope": "learner_excerpt_only"}) is None
    assert answer_query(recipe, "multiturn", dict(sample, images=["page.png"]), task, {}) is None
    assert answer_query(recipe, "multiturn", dict(sample, human_provided=True), task, {}) is None
    recipe["qa_director"]["learning_goal"] = "document_reading"
    assert answer_query(recipe, "multiturn", sample, task, {}) is None


def test_v2_separates_opposite_sides_of_an_already_supplied_focus(tmp_path, encoded):
    focus = "cold storage\r\n"
    body = "before\r\n" + focus + "after"
    runtime, (unit,), _ = prepare(tmp_path, "focus", [cleaned(0, body)], answer_retrieval_version=2)
    selected = {"material_id": unit["id"], "start_line": 2, "end_line": 2}
    hits = retrieve_answer_evidence(
        runtime, dict(unit, text=focus, qa_contract={"source_line_ranges": [selected]}), "frigid"
    )
    assert [h["text"] for h in hits] == ["before\r\n", "after"]
    assert all(body[h["start"] : h["end"]] == h["text"] for h in hits)


def test_reference_in_middle_of_followup_only_recalls_a_supported_user_quote():
    from lib.contexts.workflows.domain.answer_context import answer_query
    from lib.contexts.workflows.infrastructure.answer_retrieval import _grounded_quotes

    recipe = {"answer_retrieval_version": 2, "qa_director": {"learning_goal": "knowledge_application"}}
    sample = {"kind": "document", "text": "潜龙勿用。"}
    messages = [
        {"role": "user", "content": "「潜龙」就是「不准出门」的意思？"},
        {"role": "assistant", "content": "「旧评语」"},
        {"role": "user", "content": "先准备这条我懂了。\n换一首熟的好不好？"},
    ]
    query = answer_query(recipe, "multiturn", sample, {"source": sample, "prompt": messages}, {})
    assert query.history_turns == 1 and "旧评语" not in query.text
    assert _grounded_quotes(query.text, {**sample, "current_user_chars": query.current_user_chars}) == {
        "潜龙"
    }
    messages[-1]["content"] = "那「见龙在田」怎么说？"
    query = answer_query(recipe, "multiturn", sample, {"source": sample, "prompt": messages}, {})
    quotes = _grounded_quotes(query.text, {**sample, "current_user_chars": query.current_user_chars})
    assert "见龙在田" in quotes and "潜龙" not in quotes


def test_v2_snapshot_uses_its_own_embedding_and_rechecks_bytes(tmp_path, encoded):
    from hashlib import sha256

    data = b"cold temperature"
    identity = sha256(data).hexdigest()
    runtime = workflow(tmp_path)
    runtime.recipe.update(answer_retrieval_version=2, sources=[{"sha256": identity, "file": "note.txt"}])
    snapshot = tmp_path / "inputs" / "note.txt"
    snapshot.parent.mkdir()
    snapshot.write_bytes(data)
    unit = cleaned(0, "anchor", source=identity)
    for _ in range(2):
        (hit,) = retrieve_answer_evidence(runtime, unit, "frigid")
        assert hit["retrieval"]["channels"] == ["vector"]
        assert hit["snapshot_sha256"] == hit["text_sha256"] == identity
    assert encoded == [data.decode()]
    snapshot.write_bytes(b"changed")
    with pytest.raises(ValueError, match="source_snapshot_changed"):
        retrieve_answer_evidence(runtime, unit, "frigid")


@pytest.mark.parametrize("stage", ["sft", "multiturn"])
def test_v2_only_the_author_sees_full_document_hits_each_turn(tmp_path, encoded, stage):
    from test_generation_node_use_cases import ANSWER, REASONING, MemoryGenerationPort

    from lib.contexts.workflows.application.native_generation import (
        generate_native_turn,
    )
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.infrastructure.native_cot_messages import (
        native_cot_messages,
    )

    focus = "Opening.\n\nSection A."
    private = "cold marker_482"
    runtime, (unit, _), _ = prepare(
        tmp_path,
        "author",
        [cleaned(0, focus), cleaned(1, private)],
        answer_retrieval_version=2,
        qa_director={"learning_goal": "knowledge_application"},
        node_generation={stage: {"enabled": True}},
    )
    unit["qa_contract"] = {
        "question": "frigid",
        "visible_context": "visible text",
        "qa_type": "grounded",
        "source_line_ranges": [{"material_id": unit["id"], "start_line": 1, "end_line": 3}],
    }
    from lib.contexts.workflows.domain.generation import learner_prompt

    messages = [{"role": "user", "content": learner_prompt(unit["qa_contract"])}]
    port = MemoryGenerationPort([{"answer": ANSWER, "reasoning": REASONING}] * 2)
    queries = []

    def lookup(sample, query):
        queries.append(query)
        return retrieve_answer_evidence(runtime, sample, query)

    port.answer_evidence = lookup
    for turn in range(2 if stage == "multiturn" else 1):
        row = generate_native_turn(
            port,
            runtime.recipe,
            stage=stage,
            unit=unit,
            messages=messages,
            style={},
            source_text=focus,
            source_scope="selected_lines",
        )
        payload = port.calls[-1][3]
        sent = native_cot_messages("Answer.", payload, "")
        supplied = focus + "\n\n" + private
        assert payload["source"]["text"] == supplied
        assert private in sent[0]["content"] and private not in str(sent[1:])
        assert private not in str(row["messages"]) and row["messages"][:-1] == messages
        assert row["provided_source_context"]["text_sha256"] == dialogue_digest(focus)
        audit = row["native_generation"]
        assert audit["answer_lookup"]["history_turns"] == turn
        assert audit["answer_lookup"]["author_source_sha256"] == dialogue_digest(supplied)
        assert audit["answer_retrieval"][0]["retrieval"]["channels"] == ["vector"]
        messages = [*row["messages"], {"role": "user", "content": "What about it?"}]
    assert queries == (["frigid", "What about it?\nfrigid"] if stage == "multiturn" else ["frigid"])
