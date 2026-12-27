"""Batch design for numbered documents. Existing recipes keep their frozen text."""
import json


_SELECTION = """每个候选用本批的整数index标识。只在该候选pack_index对应的资料包中选片，anchor_material_index是定位线索，可以选该包内更合适的片段。
多份文档同时出现时，document_index标明各片所属文档，只用于区分来源，不在任务中返回。
每个任务给出selections非空数组，每项为[material_index,起行,止行]。三个数均为从1开始的整数。以该片的numbered_text为准，包含首尾行，不超过line_count。最多32段，互不重叠，按希望读者看到的顺序排列。
保留条件、定义、比较基准、限制和必要前文。程序绑定候选和材料编号，并从原文提取证据。你只设计用户发言、回应方向与选区，不输出id、material_id、source_line_ranges、evidence_quotes或visible_context。question只写用户实际会说的话，不重复拼接选段，不提内部编号。
例如第一个候选取其包内第2片的第3至5行，输出
{"tasks":[{"index":1,"qa_type":"grounded","question":"这个平均值把没成功启动的机器也算进去了吗？","answer_policy":"answer","guidance":"核对统计实际包含的样机。","selections":[[2,3,5]],"dialogue_design":{"interaction_goal":"判断统计范围。"}}]}
示例只说明字段和类型，实际问题和范围以本批资料为准。"""

_VISIBILITY = """visible_context由程序按以下规则填入。grounded把所选原文放在用户发言前。closed_book的选区仅供教师核验，用户看不到原文。
partial另用visible_selections指定可见线索，格式同selections，每段必须完全位于一个已选区内；省略或空数组表示不展示。document_reading必须给读者可见线索。其他类型不提供visible_selections。
multi_source至少组合两段不同的证据，同一文档的不同片段也可。distractor还需选择真实无关片段，不编造错误事实。"""


def _selection_prompt(template):
    # Only called on the pinned 1.15 / 1.16 defaults. Replace the two old
    # output examples and the old evidence contract, including the skip form.
    def replace_section(start, end, body):
        first = template.index(start)
        last = template.index(end, first)
        return template[:first] + body + "\n" + template[last:]

    template = replace_section("以下完整合法示例", "有效任务可选字段", _SELECTION)
    template = replace_section("grounded将必要证据", "answer正常回答", _VISIBILITY)
    template = replace_section("资料选区：", "独立发问：", "")
    return (template.replace("保持候选数量、原始id及顺序", "保持候选数量、index及顺序")
            .replace("dialogue_design、source_line_ranges、", "dialogue_design、visible_selections、")
            .replace("closed_book的visible_context为空", "closed_book不向用户提供选段")
            .replace('{"id":"候选原始id"', '{"index":1')
            .replace("跳过项只含id、", "跳过项只含index、")
            .replace("或改变原id", "或改变index"))


def _selection_practice(practice):
    """Convert a whole grounded exercise set or leave the saved protocol intact."""
    from lib.domain.source_line_ranges import number_source_material
    from lib.domain.workflow_qa_director import bind_director_selection, validate_director_task

    if practice["version"] != 2 or not practice["pairs"]:
        return None
    pairs = []
    for request, response in practice["pairs"]:
        case = json.loads(request)
        if (not isinstance(case["candidates"], list) or not case["candidates"]
                or not isinstance(response["tasks"], list) or len(response["tasks"]) != len(case["candidates"])
                or set(response) != {"tasks"} or "teacher_context_pack" in case):
            return None
        materials, candidates, tasks, bodies = [], [], [], []
        for i, candidate in enumerate(case["candidates"], 1):
            lines = candidate["lines"]
            if (set(candidate) != {"id", "material_id", "lines"} or not isinstance(lines, list)
                    or not lines or any(not isinstance(line, str) or line.splitlines() not in ([], [line])
                                        for line in lines)):
                return None
            body = number_source_material({"id": candidate["material_id"], "text": "\n".join(lines)})
            if body["line_count"] != len(lines):
                return None
            bodies.append(body)
            materials.append({"material_index": i, "line_count": len(lines),
                              "numbered_text": body["numbered_text"]})
            candidates.append({"index": i, "pack_index": 1, "anchor_material_index": i})
        by_id = {c["material_id"]: i for i, c in enumerate(case["candidates"], 1)}
        if len(by_id) != len(bodies) or len({c["id"] for c in case["candidates"]}) != len(bodies):
            return None
        for i, (candidate, source) in enumerate(zip(case["candidates"], response["tasks"]), 1):
            # Partial visibility cannot be inferred from copied prose. A skip
            # has no evidence contract. Do not silently rewrite either lesson.
            if not isinstance(source, dict) or source.get("qa_type") != "grounded":
                return None
            options = dict(expected_id=candidate["id"], expected_type="grounded", source_materials=bodies,
                           source_text="\n\n".join(body["text"] for body in bodies))
            original = validate_director_task(source, **options)
            task = {k: v for k, v in source.items()
                    if k not in {"id", "source_line_ranges", "visible_context", "evidence_quotes"}}
            task.update(index=i, selections=[
                [by_id[r["material_id"]], r["start_line"], r["end_line"]] for r in source["source_line_ranges"]])
            bound = validate_director_task(bind_director_selection(task, i, candidate, bodies), **options)
            if (bound["visible_context"] != source["visible_context"]
                    or bound["source_line_focus"] != original["source_line_focus"]):
                return None
            tasks.append(task)
        case.update(candidates=candidates, teacher_context_pack=[{"pack_index": 1, "materials": materials}])
        pairs.append([json.dumps(case, ensure_ascii=False, separators=(",", ":")), {"tasks": tasks}])
    return {**practice, "version": 3, "pairs": pairs}


def freeze_director_selection(recipe):
    """Opt in new default document runs without changing custom or goal contracts."""
    from lib.prompts import get, render
    director = recipe["qa_director"]
    key = "workflow.qa_director"
    if (not director.get("enabled") or recipe.get("source_line_protocol_version") != 1
            or recipe.get("production_lead", {}).get("goal") or recipe.get("open_qa")
            or director.get("human_augmentation", {}).get("enabled")
            or key in recipe["node_prompts"].get("director", {})):
        return
    templates = recipe["node_prompt_templates"]["director"]
    if templates[key] not in (render(get(key, "1.15.0")), render(get(key, "1.16.0"))):
        return
    if practice := recipe.get("reading_design_practice"):
        # Custom profiles may use a different request schema. Pin prompt and
        # examples together, never mix an old example with an indexed answer.
        try:
            converted = _selection_practice(practice)
        except (KeyError, TypeError, ValueError):
            return
        if converted is None:
            return
        recipe["reading_design_practice"] = converted
    recipe["director_line_selection_version"] = 1
    templates[key] = _selection_prompt(templates[key])
