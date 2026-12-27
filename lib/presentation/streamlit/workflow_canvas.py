"""Clickable, keyboard-accessible DAG shared by setup and live execution."""
from copy import deepcopy
from functools import lru_cache
import hashlib
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from lib.domain.workflow_graph import BASE_STAGES, DERIVED_STAGES, execution_graph, sft_uses_cot_output
from lib.domain.workflow_scale import node_roles
from lib.presentation.streamlit.i18n import translate_label
from lib.presentation.streamlit.workflow_preference_details import (
    preference_stage_label, preference_route, selected_preferences,
)
from lib.contexts.workflows.contracts import native_generation_enabled

_CANVAS_ASSET = Path(__file__).with_name("workflow_canvas_frontend") / "index.html"
_canvas = components.declare_component("workflow_canvas", path=str(_CANVAS_ASSET.parent))


@lru_cache(maxsize=4)
def _cached_canvas_asset_revision(path: Path, mtime_ns: int, size: int) -> str:
    # Metadata invalidates the cached read; the bytes determine component identity.
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _canvas_asset_revision() -> str:
    metadata = _CANVAS_ASSET.stat()
    return _cached_canvas_asset_revision(_CANVAS_ASSET, metadata.st_mtime_ns, metadata.st_size)


def _native_recipe(node_generation, recipe_version, native_generation_version=None):
    return {"node_generation": node_generation or {}, "native_generation_version":
            (int((recipe_version or 0) >= 42) if native_generation_version is None else native_generation_version)}


def node_display_label(node, labels, node_generation=None, *, source_cleaning=False, recipe_version=None, targets=None,
                       native_generation_version=None, language="zh", agent_trajectory_optimization=False):
    """Name the dataset stage; shared corpus reuse does not erase CPT."""
    if native_generation_enabled(_native_recipe(node_generation, recipe_version, native_generation_version), node):
        base = "SFT" if node == "sft" else "Multi-turn" if language == "en" else "多轮"
        return f"{base} · Native CoT" if language == "en" else f"{base} · 原生 CoT"
    if node == "cot":
        settings = (node_generation or {}).get("cot")
        generates = bool(settings and settings.get("enabled", True))
        return "CoT 推理生成" if generates else "CoT 推理核验"
    if node == "cpt":
        return "CPT 语料处理"
    if node == "gsm8k":
        return "模板算术题"
    if node == "preference" and targets is not None:
        return preference_stage_label(targets)
    if node == "agent" and agent_trajectory_optimization:
        return "Agent optimization" if language == "en" else "Agent 轨迹优化"
    if node == "review" and agent_trajectory_optimization and set(targets or ()) == {"agent"}:
        return "Program consistency checks" if language == "en" else "程序一致性核对"
    return labels.get(node, "评分与修正" if node == "review" else node)


def node_description(node, source_mode, *, node_generation=None, package_review=None, cpt_processing=None,
                     review_repair=None, recipe_version=None, source_cleaning=False, targets=None,
                     cpt_review_policy_version=0, native_generation_version=None, language="zh",
                     agent_trajectory_optimization=False):
    """A short purpose and cost hint available on every node without another card."""
    descriptions = {
        "ingest": "读取来源并整理为可处理的文档片段或任务。",
        "director": "规划互动类型与上下文，指导生成节点安排多样化样本。",
        "cpt": "清洗预训练语料，检查内容质量并保留来源。",
        "sft": "生成指令对话并完成基础自检；为推理或偏好节点提供候选。",
        "multiturn": "生成连续多轮对话，检查逐轮质量与全段一致性。",
        "agent": "验证工具调用轨迹，保留可复查的执行证据。",
        "gsm8k": "独立生成模板算术题，不读取上传文档；按主题与数量生成后进入评分或打包。",
        "preference": "比较候选回答，形成偏好训练数据。",
        "trim": "按提示词修剪推理中的泄漏或冗余，保留最终答案。",
        "jev": "额外的模型评分节点；按抽检或全量评审筛选最终样本。",
        "review": "在同一节点评分、修正并重新评分；通过后才进入打包，修正不会回到 SFT 生成。",
        "package": "检查结构、去重并导出训练文件、报告与清单。",
    }
    program_review = node == "review" and agent_trajectory_optimization and set(targets or ()) == {"agent"}
    if program_review:
        description = ("Check that the final answer and recorded tool evidence stay unchanged. "
                       "No review model is called; this is not independent task verification."
                       if language == "en" else "程序核对最终答案和工具证据与原轨迹一致，不调用独立评审模型；不代表任务已独立验证。")
    elif node == "agent" and agent_trajectory_optimization:
        description = ("Edit only the final assistant CoT, normally with one author call per trajectory. "
                       "The final answer and recorded tools stay fixed. Flow suggestions are saved separately; no local replay is required."
                       if language == "en" else
                       "每条轨迹默认一次作者调用，仅编辑最终助手 CoT；最终答案和工具证据固定。流程建议单独保存，无需本机重放。")
    elif native_generation_enabled(_native_recipe(node_generation, recipe_version, native_generation_version), node):
        description = ("The answering model produces native reasoning and the answer in one response. "
                       "CoT export reuses this response without another generation call."
                       if language == "en" else
                       "回答模型在同次响应中输出原生思考与答案；CoT 导出复用同一结果，不再追加独立生成。")
    elif node == "preference":
        description = preference_route(node, review_repair)
    elif node == "multiturn" and (node_generation or {}).get("multiturn", {}).get("reading_session"):
        description = "从清洗资料设计私有场景，模拟用户与回答者交替发言；公开规则和资料随完整原生对话导出。生成不代表独立评审通过。"
    elif node == "director" and (recipe_version or 0) >= 20:
        description = "指导员设计角色与沟通目标；有线索提问直接发出，无线索提问交给独立模型。回答模型在 SFT / 多轮节点配置。"
    elif node == "sft" and (recipe_version or 0) >= 20:
        description = "接收独立问题与资料记忆后生成回答；不同时编造问题和答案。"
    elif source_cleaning and (recipe_version or 0) >= 19 and node == "cpt":
        description = "清洗并核对解析资料，隔离不可靠片段；合格正文直接供指导员、SFT 与多轮对话复用。"
        description += (" 本次导出 CPT 语料，合格正文同时供下游节点复用。" if "cpt" in (targets or ()) else
                        " 本次不导出 CPT，合格正文仅供下游节点复用。")
    elif source_cleaning and (recipe_version or 0) >= 19 and node == "director":
        description = "基于清洗合格的资料设计互动；知识内化样本独立可理解，带资料样本把必要上下文写入用户输入。"
    elif source_cleaning and (recipe_version or 0) >= 19 and node == "sft":
        description = "基于清洗合格资料与互动设计生成对话；答案只依赖训练输入中的线索或可独立回答的知识。"
    elif node == "cot":
        generation = (node_generation or {}).get("cot")
        description = ("按风格提示词生成显式推理与答案，并核验结果。" if generation and generation.get("enabled", True)
                       else "核验上游已有推理与答案；本节点不重新撰写推理。")
    elif (node == "package" and package_review and package_review.get("enabled")
          and package_review.get("node") != "jev" and (recipe_version or 0) < 18):
        description = "执行规则检查、模型评审与导出，保留旧任务处理方式。"
    else:
        description = descriptions.get(node, "")
    if node == "cpt" and cpt_review_policy_version == 1 and "cpt" in (targets or ()):
        description += " CPT 清洗完成后直接打包，仍执行结构、隐私与去重检查；不再进入生成后的评分与修正。"
    roles = node_roles(node, source_mode, node_generation=node_generation,
                       package_review=package_review, cpt_processing=cpt_processing,
                       review_repair=review_repair, recipe_version=recipe_version,
                       agent_trajectory_optimization=agent_trajectory_optimization, targets=targets)
    usage = ("No model request." if language == "en" else "不发起模型请求。") if program_review else (
             "人工评分与修正，不发起模型请求。" if node == "review" and not roles else
             "调用模型；可能产生 API 费用。" if roles else "本地处理，不发起模型请求。")
    return description, usage


def extend_feedback_branch(spec, projection):
    """Show the conditional repair/recheck loop inside the real review stage.

    Repair is not a dependency back to a generation node. The attached control
    is an operation of the review stage and always opens that same stage.
    Historical graphs without this engine stage remain unchanged.
    """
    result = deepcopy(spec)
    if not isinstance(projection, dict):
        return result
    if result.get("feedback_branch") and "data_height" in result:
        # A refreshed projection replaces the attached branch; it must not
        # repeatedly shift the data graph or grow the review lane.
        top = result.get("data_top", 0)
        for node in result["nodes"]:
            node["y"] -= top
        result["height"] = result["data_height"] - top
        for key in ("control_nodes", "control_edges", "feedback_branch", "data_top", "data_height"):
            result.pop(key, None)
    nodes = {node["id"]: node for node in result["nodes"]}
    review = "review"
    if review not in nodes or "package" not in nodes:
        return result
    english = result.get("language") == "en"
    phase = projection.get("phase", "waiting")
    phase = phase if phase in {"waiting", "editing", "generating", "repairing", "reviewing", "packaging", "approved",
                              "needs_revision", "revision_limit", "interrupted"} else "waiting"
    revision = (projection.get("kind") == "revision" or bool(projection.get("parent_run_ids"))
                or bool(projection.get("repair_rounds", 0)))
    status = {"editing": "needs_revision", "needs_revision": "needs_revision", "revision_limit": "needs_revision",
              "interrupted": "needs_revision", "generating": "running", "repairing": "running",
              "reviewing": "completed", "packaging": "completed",
              "approved": "completed"}.get(phase, "pending")
    mode = projection.get("mode", result.get("review_repair", {}).get("mode", "auto"))
    human = mode == "human"
    actionable = (projection.get("actionable") is True and phase in {"editing", "approved", "needs_revision"}
                  if human else True)
    old_height = result["height"]
    for node in result["nodes"]:
        node["y"] += 36
    x = nodes[review]["x"]
    y = old_height + 90
    subtitles = {
        "waiting": ("Score first; repair only when needed", "先评分，未达标才进入修正分支"),
        "editing": ("Edit the answer and score it here", "在本节点修改答案并评分"),
        "generating": ("Repairing the answer inside this stage", "本节点正在修正答案"),
        "repairing": ("Repairing the answer inside this stage", "本节点正在修正答案"),
        "reviewing": ("Rechecking the repaired answer", "修正答案正在重新评分"),
        "packaging": ("Approved results move to packaging", "已通过结果进入打包"),
        "approved": ("Passed; preserve the approved answer", "评分通过，保留已通过答案"),
        "needs_revision": ("Below threshold; repair and score again", "评分未达标，修正后重新评分"),
        "revision_limit": ("The revision limit has been reached", "已达到此结果的修正次数上限"),
        "interrupted": ("Resume this review and repair operation", "恢复已有评分与修正任务"),
    }
    subtitle = subtitles[phase][0 if english else 1]
    correction = {"id": "review-repair", "select_node": review, "action": "feedback" if human else None,
                  "actionable": actionable, "label": ("Human score and repair" if english else "人工评分与修正") if human
                  else ("Repair and rescore" if english else "修正并重新评分"),
                  "subtitle": subtitle, "status": status, "x": x, "y": y,
                  "description": ("Scoring and repair are operations of the same review stage. The answer never returns to SFT generation."
                                  if english else "评分与修正在同一节点完成，错误答案不会回到 SFT 生成节点。")}
    scoring = projection.get("stages", {}).get("scoring", {})
    skipped_score = (scoring.get("status") == "not_selected" or
                     (projection.get("selected_result") or {}).get("optional_score_status") == "not_selected")
    pass_label = (("Base checks passed · not selected for scoring" if english else "基础核对通过 · 未抽中额外评分")
                  if skipped_score else "Passed · keep this version" if english else "通过 · 保留此版本")
    if phase != "approved":
        pass_label = "If passed · keep the result" if english else "通过后 · 保留结果"
    review_label = (("Human score + edit" if english else "人工评分 + 编辑答案") if human else
                    ("JEV score + repair model" if english else "评分模型 + 修正模型") if scoring.get("enabled")
                    else ("One model: score + repair" if english else "一个模型评分 + 修正"))
    routes = [
        {"id": "needs-correction", "from": review, "to": "review-repair", "kind": "correction",
         "label": "Below threshold" if english else "评分未达标",
         "status": "needs_revision" if phase in {"editing", "needs_revision", "revision_limit", "interrupted"} else "pending"},
        {"id": "repair-recheck", "from": "review-repair", "to": review, "kind": "return",
         "label": "Rescore" if english else "重新评分",
         "status": ("running" if phase in {"generating", "repairing", "reviewing"} else "completed" if phase in {"packaging", "approved"}
                    else "pending") if revision else "pending"},
        {"id": "passed-result", "from": review, "to": "package", "kind": "pass", "label": pass_label,
         "status": "completed" if phase == "approved" else "running" if phase == "packaging" else "pending"},
    ]
    result.update(control_nodes=[correction], control_edges=routes, height=y + 102,
                  data_top=36, data_height=old_height + 36,
                  feedback_branch={"phase": phase, "actionable": actionable,
                                   "generation_node": projection.get("generation_node"),
                                   "review_node": review, "title": "Score + repair · one stage" if english else "评分与修正 · 同一节点",
                                   "review_label": review_label, "heading_x": x,
                                   "heading_y": nodes[review]["y"] - 14,
                                   "revision": revision, "mode": mode,
                                   "group": {"x": x - 14, "y": nodes[review]["y"] - 34,
                                             "width": 246, "height": y + 112 - nodes[review]["y"]}})
    if "viewport_height" in result:
        result["viewport_height"] = min(600, max(result["viewport_height"], result["height"] + 32))
    result["labels"].update(waiting="Waiting" if english else "等待",
                            needs_revision="Needs correction" if english else "需修正")
    result["labels"]["lineage"] = ("Scoring → repair when needed → rescore, inside one stage. Approved results go to packaging."
                                    if english else "评分 → 未达标修正 → 重新评分，均在同一节点完成；通过后进入打包。")
    return result


def _with_qa_mix_routes(spec, qa_director):
    """Project configured per-sample choices without inventing execution stages."""
    settings = qa_director if isinstance(qa_director, dict) else {}
    english = spec.get("language") == "en"
    goal = settings.get("learning_goal")
    if goal in {"knowledge_application", "document_reading"}:
        for node in spec["nodes"]:
            if node["id"] == "director":
                node["label"] = (("Knowledge QA" if english else "知识问答") if goal == "knowledge_application"
                                 else ("Document QA" if english else "资料问答")) + (" · Director" if english else " · 指导员")
        return spec
    mixture = settings.get("learning_goal_mix") or {}
    probability = mixture.get("document_reading_probability") if isinstance(mixture, dict) else None
    if (settings.get("learning_goal") != "mixed" or not isinstance(mixture, dict)
            or mixture.get("version") != 1 or type(probability) not in (int, float)
            or not 0 <= probability <= 1):
        return spec
    by_id = {node["id"]: node for node in spec["nodes"]}
    targets = [destination for origin, destination in spec["edges"]
               if origin == "director" and destination in {"sft", "multiturn"}]
    if "director" not in by_id or not targets:
        return spec
    result = deepcopy(spec)
    by_id = {node["id"]: node for node in result["nodes"]}
    director = by_id["director"]
    # Leave the branch title below any connector skipping the director.
    crossing = any(by_id[start]["x"] < director["x"] < by_id[end]["x"]
                   for start, end in spec["bypass_edges"])
    shift_y = max(0, (98 if crossing else 74) - director["y"])
    for node in result["nodes"]:
        if node["x"] > director["x"]:
            node["x"] += 270
        node["y"] += shift_y
    for node in result.get("control_nodes", ()):
        if node["x"] > director["x"]:
            node["x"] += 270
        node["y"] += shift_y
    branch = result.get("feedback_branch")
    if branch:
        branch["heading_x"] += 270
        branch["heading_y"] += shift_y
        branch["group"]["x"] += 270
        branch["group"]["y"] += shift_y
    result["width"] += 270
    result["height"] += shift_y * 2
    for name in ("data_top", "data_height"):
        if name in result:
            result[name] += shift_y
    if "viewport_height" in result:
        result["viewport_height"] = min(600, result["viewport_height"] + shift_y * 2)
    routes = []
    for index, (key, chance, label, hint, description) in enumerate((
        ("knowledge", 1 - probability, "Knowledge QA" if english else "知识问答",
         "Direct user question" if english else "用户直接提问",
         "Teacher knowledge supports generation; the training user message has no source excerpt."
         if english else "教师知识支持生成，训练用户消息不附原文。"),
        ("document", probability, "Document QA" if english else "资料问答",
         "User reads supplied content" if english else "用户附阅读内容",
         "Reading content accompanies the question and remains in the training conversation."
         if english else "阅读内容随问题提供，并保留在训练对话中。"),
    )):
        percent = f"{chance * 100:g}%"
        frequency = (("Off" if english else "不触发") if chance == 0 else
                     ("Always" if english else "始终选择") if chance == 1 else
                     (f"About {percent}" if english else f"约 {percent}"))
        routes.append({"id": f"qa_{key}", "kind": key, "label": label,
            "subtitle": f"{frequency} · {hint}", "description": description,
            "x": director["x"] + 270, "y": director["y"] - 50 + index * 100,
            "select_node": "director", "enabled": chance > 0})
    result["qa_routes"] = {"version": 1, "source": "director", "targets": targets,
        "nodes": routes, "hidden_edges": [["director", target] for target in targets],
        "merge": {"x": min(by_id[target]["x"] for target in targets) - 22,
                  "y": director["y"] + 39},
        "title": "QA routing · shared generation" if english else "问答分支 · 共用生成节点",
        "configure": (("View director output" if english else "查看指导员输出") if result.get("live") else
                      "Configure the dialogue director" if english else "点击配置对话指导员"),
        "explanation": "Text uses approximate sampling. Images use document QA. Missing passages fall back to knowledge QA."
            if english else "文字按概率分配，原图走资料问答，缺少阅读材料时转知识问答。"}
    result["labels"]["overview"] = (f"{len(result['nodes'])} stages · 2 QA routes" if english else
                                     f"{len(result['nodes'])} 个执行阶段 · 2 种问答路径")
    result["labels"]["lineage"] += " " + result["qa_routes"]["explanation"]
    return result


def _show_preference_route(spec, targets, design, revision_version):
    """Describe pairing separately from draft review, without adding a second review node."""
    by_id = {node["id"]: node for node in spec["nodes"]}
    if "preference" not in by_id or not design:
        return
    en = spec["language"] == "en"
    guided = "guided_rounds" in spec["review_repair"]
    # Drafts show the options about to be frozen. Live runs use their saved policy.
    revisions = "dpo" in targets and (bool(revision_version) if spec["live"] else
                                     guided and design.get("reuse_reviewed_failures"))
    only_real = design.get("reviewed_only")
    pair = by_id["preference"]
    comparison = ("Compare each pair once and admit confirmed preferences only."
                  if en else "偏好对盲评一次，确认改进后入库。")
    if revisions:
        if selected_preferences(targets) == ("dpo",):
            pair["label"] = (("DPO · Real edits only" if en else "DPO · 仅真实返修") if only_real
                             else ("DPO · Prefer edits" if en else "DPO · 优先真实返修"))
        pair["description"] = ("Pair drafts with the same history and images. Check the fix and any regressions."
                               if en else "先核对 SFT 原稿，按同一对话上文和原图配对返修前后的回答，核查问题是否解决、有无退步。")
        pair["description"] += ((" Skip unmatched drafts." if en else "无真实失败稿时跳过。") if only_real
                                else (" Only single-turn text may use synthetic alternatives."
                                      if en else "只有单轮文本可以补生成对照回答。"))
    else:
        pair["description"] = comparison
    if set(targets) <= set(selected_preferences(targets)) | {"cpt"}:
        review = by_id["review"]
        review["label"] = "Preference review" if en else "偏好盲评"
        review["description"] = comparison
        spec["labels"]["lineage"] = comparison
    else:
        spec["labels"]["lineage"] += " " + comparison
    if revisions and "sft" in targets:
        spec["labels"]["lineage"] += (" Unpaired drafts keep their SFT grade." if en else "未配对保留 SFT 原评级。")


def canvas_spec(targets, stages, selected, labels, glyphs, bindings=None, *, language="zh", live=False,
                source_mode="文档资料", reasoning_trim=False, node_generation=None, package_review=None,
                qa_director=None, cpt_processing=None, recipe_version=16, feedback_branch=None,
                review_repair=None, repair_only=False, source_cleaning=False,
                arithmetic_seed_protocol_version=0, cpt_review_policy_version=0, native_generation_version=None,
                review_advisory_policy_version=None, sft_reanswer_version=0,
                native_sft_review_evolution_version=None, agent_trajectory_optimization=False,
                adaptive_turns=None, preference_design=None, revision_preference_version=0):
    native_recipe = _native_recipe(node_generation, recipe_version, native_generation_version)
    nodes, edges = execution_graph(targets, reasoning_trim=reasoning_trim, qa_director=qa_director,
                                  package_review=package_review, recipe_version=recipe_version,
                                  repair_only=repair_only, source_cleaning=source_cleaning,
                                  review_repair=review_repair,
                                  arithmetic_seed_protocol_version=arithmetic_seed_protocol_version,
                                  cpt_review_policy_version=cpt_review_policy_version, node_generation=node_generation,
                                  native_generation_version=native_recipe["native_generation_version"],
                                  sft_reanswer_version=sft_reanswer_version)
    shared_cleaning = (recipe_version >= 19 and source_cleaning is True
                       and any(a == "cpt" and b in {"director", "sft", "multiturn"} for a, b in edges))
    independent_arithmetic = (arithmetic_seed_protocol_version == 1 and "gsm8k" in nodes
                              and "ingest" in nodes and not repair_only)
    base = [key for key in BASE_STAGES if key in nodes and not (shared_cleaning and key == "cpt")
            and not (independent_arithmetic and key == "gsm8k")]
    derived = [key for key in DERIVED_STAGES if key in nodes]
    # Center each column within its actual rows. Leave a clear outer lane for
    # base outputs that bypass the derived column on their way to packaging.
    cpt_export_bypass = (("cpt", "package") in edges and cpt_review_policy_version == 1
                         and not repair_only and ("review" in nodes or "jev" in nodes))
    bypass = shared_cleaning or cpt_export_bypass or (bool(derived or "trim" in nodes) and any(
        a in base and b in {"jev", "review", "package"} for a, b in edges))
    margin = 44 if bypass else 24
    height = 2 * margin + 78 + 100 * (max(1, len(base), len(derived)) - 1)
    director_width = 270 if "director" in nodes else 0
    clean_width = 270 if shared_cleaning else 0
    review_width = 270 if "jev" in nodes or "review" in nodes else 0
    input_offset = 0 if "ingest" in nodes else 270
    width = ((1080 if sft_reanswer_version == 1 else 540 if repair_only else 1080 if derived else 810) + (270 if "trim" in nodes else 0)
             + director_width + clean_width + review_width - input_offset)
    positions = {"ingest": (24, (height - 78) / 2), "package": (width - 242, (height - 78) / 2)}
    if "director" in nodes:
        positions["director"] = (294 + clean_width, (height - 78) / 2)
    if shared_cleaning:
        positions["cpt"] = (294, (height - 78) / 2)
    if "trim" in nodes:
        positions["trim"] = (width - 512 - review_width, (height - 78) / 2)
    if "jev" in nodes:
        positions["jev"] = (width - 512, (height - 78) / 2)
    if "review" in nodes:
        positions["review"] = (width - 512, (height - 78) / 2)
    for column, x in ((base, 294 + director_width + clean_width - input_offset),
                      (derived, 564 + director_width + clean_width - input_offset)):
        top = (height - (78 + 100 * (len(column) - 1))) / 2
        for index, key in enumerate(column):
            positions[key] = (x, top + index * 100)
    if independent_arithmetic:
        # A separate root lane makes the absence of a document dependency
        # visible, rather than placing arithmetic behind the cleaning chain.
        positions["gsm8k"] = (24, height - margin + 22)
        height += 100
    english = language == "en"
    advisory = review_advisory_policy_version == 1 and (review_repair or {}).get("mode") == "auto"
    data = []
    for key in nodes:
        metrics = stages.get(key, {})
        done, total = int(metrics.get("done", 0) or 0), int(metrics.get("total", 0) or 0)
        status = metrics.get("status", "pending")
        roles = node_roles(key, source_mode, node_generation=node_generation, package_review=package_review,
                           cpt_processing=cpt_processing, review_repair=review_repair, recipe_version=recipe_version,
                           agent_trajectory_optimization=agent_trajectory_optimization, targets=targets)
        if repair_only and key == "ingest":
            roles = ()
        node_bindings = {role: binding for role, binding in (bindings or {}).get(key, {}).items()
                         if role in roles}
        role = node_bindings.get("generation") or node_bindings.get("jev") or node_bindings.get("vision")
        status_label = {"completed": "完成", "running": "执行中", "failed": "失败", "cancelled": "已停止",
                        "pending": "等待", "queued": "待启动", "skipped": "Skipped" if english else "已跳过",
                        "waiting_human": "Awaiting review" if english else "待人工评审",
                        "needs_attention": "Needs attention" if english else "待处理"}.get(status, "等待")
        missing_roles = metrics.get("missing_roles", [role for role in roles if role not in node_bindings])
        role_names = ({"generation": "Generation model", "jev": "Review model", "vision": "Image-reading model", "question": "Context-free question model"}
                      if language == "en" else {"generation": "生成模型", "jev": "核对模型", "vision": "图片识别模型", "question": "无线索提问模型"})
        if key == "review" and advisory:
            role_names.update(generation="Review model" if english else "评审模型",
                              jev="Scoring model" if english else "评分模型")
        elif key == "review":
            role_names.update(generation=("Repair model" if language == "en" else "修正模型") if "jev" in roles
                              else ("Scoring and repair model" if language == "en" else "评分与修正模型"),
                              jev="Scoring model" if language == "en" else "评分模型")
        elif key == "cpt" and shared_cleaning:
            role_names["generation"] = "Cleaning model" if language == "en" else "清洗模型"
        elif key == "director":
            role_names["generation"] = "Dialogue director model" if language == "en" else "对话指导员模型"
        elif key == "agent":
            role_names["generation"] = "Trajectory CoT editor" if language == "en" else "轨迹 CoT 编辑模型"
        missing_hint = (("Missing: " if language == "en" else "缺少：") +
                        (", " if language == "en" else "、").join(role_names[role] for role in missing_roles if role in role_names))
        subtitle = (f"{translate_label(status_label, language)} · {done:,} / {total:,}" if live else
                    translate_label("人工评分 · 编辑答案", language) if key == "review" and (review_repair or {}).get("mode") == "human" else
                    translate_label("无需模型 · 查看步骤", language) if not roles else
                    missing_hint if status == "configuration_required" and missing_roles else
                    translate_label("请选择可用模型", language) if status == "configuration_required" else
                    f"{role['backend']} · {role['model']}" if role else
                    translate_label("点击配置节点", language))
        if not live and key == "review" and agent_trajectory_optimization and set(targets) == {"agent"}:
            subtitle = "No review model · program checks" if language == "en" else "无需评审模型 · 程序核对"
        models = []
        if not live:
            for role_key, zh, en in (("generation", "生成", "Generate"), ("question", "无线索提问", "Question"), ("jev", "评审", "Review"), ("vision", "识别", "Read")):
                binding = node_bindings.get(role_key)
                if binding:
                    review_title = (("Repair" if language == "en" else "修正") if "jev" in roles else
                                    ("Score + repair" if language == "en" else "评分 + 修正")) if role_key == "generation" else (
                                        "Score" if language == "en" else "评分")
                    title = review_title if key == "review" else en if language == "en" else zh
                    if key == "review" and advisory and role_key == "generation":
                        title = "Review" if english else "评审"
                    elif (key == "sft" and adaptive_turns and role_key == "generation"
                          and native_generation_enabled(native_recipe, key)):
                        title = "Native CoT" if english else "原生 CoT"
                    elif key == "cpt" and shared_cleaning and role_key == "generation":
                        title = "Clean" if language == "en" else "清洗"
                    elif key == "director" and role_key == "generation":
                        title = "Director" if language == "en" else "指导员"
                    elif key == "agent" and role_key == "generation":
                        title = "Edit" if language == "en" else "编辑"
                    models.append(f"{title}: {binding['backend']} · {binding['model']}")
        description = ("Verify the selected source and candidate, without another model parse." if language == "en" else
                       "核验选中的来源与候选结果，不重新调用模型解析。") if repair_only and key == "ingest" else " ".join(
                       translate_label(text, language) for text in node_description(key, source_mode,
                           node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing,
                           review_repair=review_repair, recipe_version=recipe_version, source_cleaning=shared_cleaning,
                           targets=targets, cpt_review_policy_version=0 if repair_only else cpt_review_policy_version,
                           native_generation_version=native_recipe["native_generation_version"], language=language,
                           agent_trajectory_optimization=agent_trajectory_optimization))
        data.append({"id": key, "label": translate_label(node_display_label(key, labels, node_generation,
                         source_cleaning=shared_cleaning, recipe_version=recipe_version, targets=targets,
                         native_generation_version=native_recipe["native_generation_version"], language=language,
                         agent_trajectory_optimization=agent_trajectory_optimization), language), "glyph": glyphs.get(key, "✓"),
                     "x": positions[key][0], "y": positions[key][1], "status": status,
                     "description": description,
                     "subtitle": subtitle, "models": models, "percent": min(100, done * 100 / total) if total else
                     100 if status == "completed" else 0,
                     "intermediate": (key == "cpt" and shared_cleaning and "cpt" not in targets) or
                     key == "sft" and ("sft" not in targets and not
                         ("cot" in targets and native_generation_enabled(native_recipe, "sft")) or
                         sft_uses_cot_output(targets, recipe_version,
                             native_generation_version=native_recipe["native_generation_version"], node_generation=node_generation))})
    if adaptive_turns and "sft" in targets:
        dialogue = next((node for node in data if node["id"] == "sft"), None)
        if dialogue:
            turns = (("Single turn" if english else "单轮") if adaptive_turns == 1 else
                     f"1–{adaptive_turns} turns" if english else f"1～{adaptive_turns} 轮")
            dialogue["label"] = f"SFT · {turns}"
            if adaptive_turns > 1:
                dialogue["description"] += (" Follow-ups use the same settings and can end early."
                                            if english else "追问沿用本节点设置，需求满足即可结束。")
    # Route every connection that skips a column around its nodes. In
    # particular, SFT can reach review without waiting for a DPO match.
    columns = {x for x, _ in positions.values()}
    result = {"nodes": data, "edges": edges, "selected": selected, "width": width, "height": height,
            "live": live, "language": language, "review_repair": dict(review_repair or {}),
            "bypass_edges": [[a, b] for a, b in edges if
                any(positions[a][0] < x < positions[b][0] for x in columns)],
            "labels": {"node_picker": "Go to node" if english else "定位节点",
                                       "fit": "Fit" if english else "适应画布", "zoom_in": "Zoom in" if english else "放大",
                                       "zoom_out": "Zoom out" if english else "缩小",
                                       "focus": "Locate selected node" if english else "定位所选节点",
                                       "reset": "Actual size" if english else "实际大小",
                                       "completed": "Completed" if english else "已完成",
                                       "running": "Running" if english else "运行中",
                                       "failed": "Failed" if english else "失败",
                                       "overview": f"{len(nodes)} nodes · {len(edges)} links" if english else
                                       f"{len(nodes)} 个节点 · {len(edges)} 条连线",
                                       "hint": ("Select a node to inspect live model output. Drag to pan. Ctrl + scroll to zoom." if live else
                                                 "Select a node to inspect its settings. Drag to pan. Ctrl + scroll to zoom.") if english else
                                       ("点击节点查看实时输出 · 拖动平移 · Ctrl + 滚轮缩放" if live else
                                         "点击节点查看配置 · 拖动平移 · Ctrl + 滚轮缩放"),
                                       "lineage": "Arrows show data dependencies. Stages run in order." if english else
                                       "连线表示实际数据依赖，阶段按顺序执行。"}}
    if sft_reanswer_version == 1:
        for node in result["nodes"]:
            if node["id"] == "ingest":
                node["label"] = "Reuse saved plan" if english else "复用原计划"
                node["description"] = ("Verify the saved questions, source ranges and task contracts without a model call."
                    if english else "认证已保存的问题、资料范围和任务合同，不调用模型。")
    if "review" in nodes:
        if agent_trajectory_optimization and set(targets) == {"agent"}:
            result["labels"]["lineage"] = ("Edit recorded CoT → program consistency checks → package. No independent review call."
                if english else "轨迹 CoT 编辑 → 程序一致性核对 → 打包；不增加独立评审调用。")
            return result
        if advisory:
            if "guided_rounds" in review_repair:
                limit = review_repair["guided_rounds"]
                if review_repair.get("document_review") == "single":
                    for node in result["nodes"]:
                        if node["id"] == "review":
                            node["label"] = "Document review" if english else "文档集中评审"
                            node["description"] = ("One assessment per text dialogue. Images keep their own checks."
                                if english else "全文档辅助知识应用，阅读题限定节选。每段纯文本对话集中评审一次。")
                    result["labels"]["lineage"] = (("One review → optional ungraded correction → export" if english else
                        "集中评审 → 需要时修订一次，未复审稿单独标识 → 导出") if limit else
                        ("One review → export approved drafts" if english else "集中评审 → 仅导出通过稿"))
                    return _with_qa_mix_routes(result, qa_director)
                for node in result["nodes"]:
                    if node["id"] == "review":
                        node["label"] = "Guided review" if english else "逐步引导与复核"
                        node["description"] = (f"Review the final draft. Up to {limit} targeted revisions for native answers."
                            if english else f"核查推理与答案。原生回答最多引导 {limit} 次，每稿单独复核。")
                result["labels"]["lineage"] = ("Review → revise if needed → recheck. Only approved drafts are exported."
                    if english else "评审 → 按需定点重答 → 全文复核。只导出通过的版本。")
                _show_preference_route(result, targets, preference_design, revision_preference_version)
                return _with_qa_mix_routes(result, qa_director)
            for node in result["nodes"]:
                if node["id"] == "review":
                    node["label"] = "Advisory review" if language == "en" else "一次建议评审"
                    node["description"] = ("One review; preserve findings and export." if language == "en"
                                           else "仅评审一次，保留意见后输出；反馈进入经验库。")
            result["labels"]["lineage"] = ("Generate → one review → export. Feedback feeds experience learning."
                if language == "en" else "生成 → 一次建议评审 → 输出；反馈用于经验学习，不自动回流。")
            if sft_reanswer_version == 1:
                result["labels"]["lineage"] = ("Reuse the saved plan → re-answer with current experience → one review → export."
                    if english else "复用原问题、资料范围与合同 → 按当前经验重答 → 一次评审 → 输出。")
            if native_sft_review_evolution_version == 1:
                for node in result["nodes"]:
                    if node["id"] == "review":
                        node["label"] = "Review · improve if needed" if english else "评审 · 按需优化"
                        node["description"] = ("Keep a sound draft. For substantive issues, the author can revise once. "
                            "New lessons remain proposals."
                            if english else "保留合格首稿，实质问题由原模型修正一次。评审提炼的经验先存为候选。")
                result["labels"]["lineage"] = ("Plan → answer → one review. A revision is exported as unreviewed."
                    if english else "指导 → 首答 → 一次评审。按需返稿，第二稿未经复审。")
            _show_preference_route(result, targets, preference_design, revision_preference_version)
            return _with_qa_mix_routes(result, qa_director)
        if feedback_branch is None:
            phase = {"completed": "approved", "running": "reviewing", "failed": "needs_revision",
                     "waiting_human": "editing", "needs_attention": "needs_revision"}.get(
                         stages.get("review", {}).get("status"), "waiting")
            feedback_branch = {"phase": phase, "mode": (review_repair or {}).get("mode", "auto"),
                               "stages": {"scoring": {"enabled": bool((package_review or {}).get("enabled"))}}}
        return _with_qa_mix_routes(extend_feedback_branch(result, feedback_branch), qa_director)
    return _with_qa_mix_routes(result, qa_director)


def render_canvas(spec, selection_key, *, key, follow_key=None, inspector_key=None, expanded=False,
                  reveal_key=None, reveal_target_key="workbench-canvas-panel"):
    # Keep the real Streamlit form mounted when the window is closed. Widget
    # values and callbacks remain owned by Streamlit; the canvas only positions it.
    spec = dict(spec, expanded=expanded)
    component_key = f"{key}:assets:{_canvas_asset_revision()}"
    # A setup click has already triggered this run. Apply its keyed value before
    # drawing the graph and the adjacent form, using the current graph's nodes.
    if key.startswith("setup-canvas:") and selection_key.startswith("workflow-setup-node:"):
        if _apply_canvas_selection(st.session_state.get(component_key), spec, selection_key,
                                   key, follow_key, inspector_key, reveal_key):
            spec["selected"] = st.session_state[selection_key]
    if inspector_key is not None:
        spec["inspector"] = {"key": inspector_key,
                             "open": bool(st.session_state.get(f"canvas-open:{key}", False)),
                             "wide": bool(st.session_state.get(f"canvas-wide:{key}", False))}
    reveal = st.session_state.get(reveal_key) if reveal_key is not None else None
    if (isinstance(reveal, dict) and reveal.get("node") == spec["selected"]
            and type(reveal.get("serial")) in (str, int) and reveal["serial"] != ""
            and spec.get("inspector", {}).get("open")):
        spec["reveal"] = dict(reveal, key=reveal_target_key)
    elif reveal_key is not None and reveal is not None:
        # Closing the native form or selecting another node cancels navigation
        # even if its component cancellation event was superseded by a click.
        st.session_state.pop(reveal_key, None)
        reveal = None
    # Streamlit keeps keyed iframes mounted across reruns. Reload changed frontend
    # code once, while selection, form and navigation state keep their logical key.
    event = _canvas(spec=spec, key=component_key, default=None)
    # The bridge owns this UI-only receipt. Keep a request through extra reruns
    # until it explicitly completes or the user interrupts it. A stale receipt
    # cannot consume a newer click on the same unresolved configuration issue.
    if isinstance(event, dict) and event.get("action") == "reveal":
        if (isinstance(reveal, dict) and event.get("node") == reveal.get("node")
                and type(event.get("request_serial")) is type(reveal.get("serial"))
                and event.get("request_serial") == reveal.get("serial")
                and event.get("outcome") in ("completed", "cancelled")):
            st.session_state.pop(reveal_key, None)
        return
    if _apply_canvas_selection(event, spec, selection_key, key, follow_key, inspector_key, reveal_key):
        st.rerun()


def _apply_canvas_selection(event, spec, selection_key, key, follow_key, inspector_key, reveal_key):
    """Consume a validated event once. Return whether the canvas needs updating."""
    feedback_nodes = {node["select_node"] for node in spec.get("control_nodes", ())
                      if node.get("action") == "feedback" and node.get("actionable") is True}
    if (isinstance(event, dict) and event.get("node") in {node["id"] for node in spec["nodes"]}
            and type(event.get("serial")) in (str, int) and event["serial"] != ""
            and (event.get("action") in (None, "close") or
                 event.get("action") == "feedback" and event.get("node") in feedback_nodes)
            and (event.get("action") != "close" or event["node"] == spec["selected"])):
        consumed_key = f"canvas-event:{key}"
        if event.get("serial") != st.session_state.get(consumed_key):
            st.session_state[consumed_key] = event.get("serial")
            if reveal_key is not None:
                st.session_state.pop(reveal_key, None)
            if event.get("action") == "close":
                if inspector_key is not None:
                    st.session_state[f"canvas-open:{key}"] = False
                    return True
                return False
            st.session_state[selection_key] = event["node"]
            route_ids = {route["id"] for route in spec.get("qa_routes", {}).get("nodes", ())
                         if route.get("select_node") == "director"}
            if (event.get("tab") == "settings" and event.get("action") is None
                    and event.get("node") == "director" and event.get("qa_route") in route_ids
                    and selection_key.startswith("workflow-setup-node:")):
                workspace = selection_key.removeprefix("workflow-setup-node:")
                st.session_state[f"workflow-node-tabs:{workspace}:director"] = translate_label(
                    "节点设置", spec.get("language", "zh"))
            if event.get("action") == "feedback":
                st.session_state[f"canvas-feedback:{key}"] = event["serial"]
            if inspector_key is not None:
                st.session_state[f"canvas-open:{key}"] = event.get("action") != "feedback"
            if follow_key is not None:
                # The toggle already exists in this render. Apply the pause
                # before creating it on the next rerun instead of mutating a widget.
                st.session_state[f"canvas-pause:{follow_key}"] = True
                st.session_state[f"canvas-open:{key}"] = event.get("action") != "feedback"
            return True
    return False
