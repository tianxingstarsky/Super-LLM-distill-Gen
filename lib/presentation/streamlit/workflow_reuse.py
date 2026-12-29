"""Copy immutable run settings into a separate, editable creation draft."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import re
import stat

import streamlit as st
from filelock import Timeout

from lib.domain.creation_draft import validate_creation_draft
from lib.domain.workflow_scale import validate_node_models
from lib.domain.document_parser import validate_document_parser
from lib.domain.cpt_processing import validate_cpt_processing
from lib.domain.workflow_generation import validate_node_generation
from lib.domain.workflow_package_review import validate_package_review
from lib.domain.workflow_qa_director import validate_qa_director
from lib.domain.reasoning_trim import validate_reasoning_trim
from lib.domain.workflow_node_prompts import active_node_prompt_ids, is_builtin_node_prompt, validate_node_prompts
from lib.domain.workflow_graph import execution_graph
from lib.domain.workflow_production import validate_production
from lib.domain.review_repair import validate_review_repair
from lib.domain.agent_experience import validate_agent_experience_snapshot
from lib.contexts.workflows.contracts import validate_conversation_reasoning, validate_preference_design


_DOCUMENT_SUFFIXES = frozenset({".pdf", ".docx", ".txt", ".md", ".tex", ".latex", ".png", ".jpg", ".jpeg", ".webp"})
_AGENT_SUFFIXES = frozenset({".json", ".jsonl"})
_MAX_SOURCE_BYTES = 50 * 1024 * 1024
_MAX_MATCH_BYTES = 200 * 1024 * 1024
_ERROR = "配置未能复制，当前草稿仍保留。请检查本机存储后重试。"


def _file_sources(recipe: dict) -> list[dict]:
    sources = recipe.get("sources", [])
    if not isinstance(sources, list) or len(sources) > 200 or any(not isinstance(row, dict) for row in sources):
        raise ValueError("invalid_reusable_recipe")
    # Human-only recipes include a durable design snapshot, not a file the
    # user must find and re-upload from the source library.
    return [source for source in sources if source.get("kind") != "human_design"]


def _source_mode(recipe: dict) -> str:
    sources = _file_sources(recipe)
    if not sources:
        return "开放需求"
    return ("Agent 上下文" if all(Path(str(row.get("file", ""))).suffix.casefold() in _AGENT_SUFFIXES
                               for row in sources) else "文档资料")


def _matching_sources(sources: list[dict], inventory: list[dict], suffixes: frozenset[str]):
    """Only inventory paths can be selected; recipe paths are never opened.

    A matching basename alone cannot distinguish changed files. Check its
    content digest as well, with bounded reads, and report unmatched sources.
    """
    by_name = {}
    for row in inventory:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            continue
        path = Path(row["path"])
        if path.suffix.casefold() in suffixes:
            by_name.setdefault(path.name.casefold(), []).append(path)
    digests = {}
    remaining = _MAX_MATCH_BYTES
    selected, missing = [], []
    for source in sources:
        name = source.get("name")
        if not isinstance(name, str) or not name or len(name) > 4096:
            raise ValueError("invalid_reusable_recipe")
        expected = source.get("sha256")
        match = None
        if isinstance(expected, str) and re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            for path in by_name.get(name.casefold(), []):
                try:
                    info = path.lstat()
                    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0)
                            or info.st_nlink > 1 or info.st_size > _MAX_SOURCE_BYTES):
                        continue
                    if any(parent.is_symlink() or getattr(parent.lstat(), "st_reparse_tag", 0)
                           for parent in path.parents):
                        continue
                    if path not in digests:
                        if info.st_size > remaining:
                            continue
                        digest = hashlib.sha256()
                        size = 0
                        with path.open("rb") as handle:
                            while chunk := handle.read(min(1024 * 1024, remaining + 1)):
                                remaining -= len(chunk)
                                size += len(chunk)
                                if remaining < 0 or size > _MAX_SOURCE_BYTES:
                                    raise ValueError("source_matching_limit")
                                digest.update(chunk)
                        digests[path] = digest.hexdigest()
                    if digests[path] == expected.casefold():
                        match = str(path)
                        break
                except (OSError, ValueError):
                    continue
        if match is None:
            missing.append(name)
        elif match not in selected:
            selected.append(match)
    return selected, missing


def recipe_to_draft(recipe: dict, name: str, workspace: str, source_files: list[dict]) -> dict:
    """Copy model references and prompts into one durable editable form."""
    if not isinstance(recipe, dict) or not isinstance(name, str):
        raise ValueError("invalid_reusable_recipe")
    mode = _source_mode(recipe)
    branch = recipe.get("document_branch")
    source_scope = "自定义分支" if branch else mode
    values = {
        f"workflow-name:{workspace}": name,
        f"workflow-source-mode:{workspace}": source_scope,
        f"workflow-creation-mode:{workspace}": "自动生成",
        f"workflow-preset:{workspace}": "自动推荐",
        f"workflow-targets:{workspace}:自动推荐": recipe.get("targets", []),
        f"workflow-count:{workspace}": (recipe["sample_count"] if recipe.get("sample_count") is not None
                                       else recipe.get("tasks", 10)),
        f"workflow-max-units:{workspace}": recipe.get("max_units", 100),
        f"workflow-concurrency:{workspace}": recipe.get("concurrency", 1),
        f"workflow-batch-size:{workspace}": recipe.get("batch_size", 100),
        f"workflow-chunk-chars:{workspace}": recipe.get("chunk_chars", 2000),
        f"workflow-turns:{workspace}": recipe.get("conversation_turns", 3),
    }
    if branch:
        values[f"workflow-document-branch:{workspace}"] = branch["id"]
        values[f"workflow-document-seed:{workspace}"] = branch.get("seed", 0)
        values[f"workflow-turns:{workspace}:自定义分支"] = recipe.get("conversation_turns", 3)
    reasoning_policy = validate_conversation_reasoning(recipe.get("conversation_reasoning")) or {"mode": "preserve"}
    if mode == "Agent 上下文":
        values[f"workflow-conversation-reasoning:{workspace}"] = reasoning_policy["mode"]
        values[f"workflow-conversation-reasoning-version:{workspace}"] = reasoning_policy.get("version", 1)
    production = validate_production(recipe.get("production"), recipe.get("targets", []))
    values[f"workflow-production-enabled:{workspace}"] = production is not None
    if production is not None:
        values[f"workflow-production-policy:{workspace}"] = production.get("quantity_policy", "bounded_replenishment")
        values[f"workflow-production-goals:{workspace}"] = production["goals"]
        values[f"workflow-production-budget:{workspace}"] = production["budget_usd"]
        values[f"workflow-production-limits:{workspace}"] = {
            key: production[key] for key in ("max_attempts", "max_rounds", "round_size",
                "min_acceptance_rate", "low_acceptance_rounds", "item_retries") if key in production}
        values[f"workflow-count:{workspace}"] = max(production["goals"].values(), default=values[f"workflow-count:{workspace}"])
    math_only = recipe.get("targets") == ["gsm8k"]
    independent_math = math_only and recipe.get("arithmetic_seed_protocol_version") == 1
    if math_only:
        theme = recipe.get("brief", "")
        if not independent_math and not theme and _file_sources(recipe):
            # Earlier generators used the first source name as the story theme.
            # Copy that theme without removing the original source selection.
            theme = _file_sources(recipe)[0].get("name", "")
        values[f"workflow-math-theme:{workspace}"] = theme
    if not independent_math:
        goal = (recipe.get("production_lead") or {}).get("goal")
        brief = recipe.get("brief", "")
        if goal:
            options = ["+python"] if goal.get("teacher_python") else []
            if goal.get("reading_composition"):
                options.append("+cite")
            if editor := goal.get("source_editor"):
                options.append("+blind-edit" if editor.get("independent_basis") == 1 else "+edit")
            brief = " ".join(["/goal", *options, goal["objective"]])
        values[f"workflow-open-brief:{workspace}" if source_scope == "开放需求" else
               f"workflow-source-brief:{workspace}:{source_scope}"] = brief
    values[f"workflow-open-facts:{workspace}"] = (recipe.get("open_qa") or {}).get("facts", "")
    style = recipe.get("sft_output_style")
    if style is None:
        preferences = recipe.get("generation_preferences") or {}
        style = (preferences.get("values") or {}).get("cot_style", "separated")
        if style not in {"separated", "drop"}:
            style = "separated"
    values[f"workflow-sft-output-style:{workspace}"] = style
    if recipe.get("preference_design") is not None:
        design = validate_preference_design(recipe["preference_design"])
        values[f"workflow-preference-mode:{workspace}"] = design["mode"]
        values[f"workflow-preference-reuse-failures:{workspace}"] = design.get("reuse_reviewed_failures", False)
        values[f"workflow-preference-reviewed-only:{workspace}"] = design.get("reviewed_only", False)
        values[f"workflow-preference-negative-chars:{workspace}"] = design["negative_reasoning_max_chars"]
        values[f"workflow-preference-negative-ratio:{workspace}"] = design["negative_reasoning_max_ratio"] * 100
    for node, configuration in (recipe.get("node_control_text_configs") or {}).items():
        values[f"workflow-control-text:{workspace}:{node}"] = deepcopy(configuration)
    review_repair = validate_review_repair(recipe.get("review_repair"))
    if review_repair is not None:
        values[f"workflow-review-repair-mode:{workspace}"] = review_repair["mode"]
        values[f"workflow-review-repair-guided:{workspace}"] = "guided_rounds" in review_repair
        values[f"workflow-review-repair-document:{workspace}"] = review_repair.get("document_review", "independent")
        if review_repair.get("document_tools"):
            values[f"workflow-review-repair-document-tools:{workspace}"] = True
        if recipe.get("review_agent_runtime") == "codex_cli":
            values[f"workflow-review-repair-codex-cli:{workspace}"] = True
        values[f"workflow-review-repair-guided-rounds:{workspace}"] = review_repair.get("guided_rounds", 2)
        values[f"workflow-review-repair-qwen4-repetition:{workspace}"] = review_repair.get(
            "qwen4_visual_repetition", True)
        values[f"workflow-review-repair-rounds:{workspace}"] = review_repair["max_rounds"]
        values[f"workflow-review-repair-threshold:{workspace}"] = round(review_repair["score_threshold"] * 100)
    copied_bindings = validate_node_models(recipe.get("node_models"))
    legacy_multi_only = "multiturn" in recipe.get("targets", ()) and "sft" not in recipe["targets"]
    if legacy_multi_only and "multiturn" in copied_bindings:
        copied_bindings.setdefault("sft", deepcopy(copied_bindings["multiturn"]))
    parser = validate_document_parser(recipe.get("document_parser"))
    if parser["mode"] == "vision":
        copied_bindings.setdefault("ingest", {})["vision"] = parser["binding"]
    elif parser["mode"] == "model":
        copied_bindings.setdefault("ingest", {})["generation"] = parser["binding"]
    values[f"workflow-node-bindings:{workspace}"] = copied_bindings
    values[f"workflow-document-parse-mode:{workspace}"] = parser["mode"]
    if parser["mode"] == "docling":
        values[f"workflow-docling-assist:{workspace}"]=bool(parser.get("assistance"))
        values[f"workflow-docling-page-review:{workspace}"]=(parser.get("assistance") or {}).get("review_scope")=="pages"
        if parser.get("assistance"):
            copied_bindings.setdefault("ingest",{})["vision"]=parser["assistance"]["binding"]
        values[f"workflow-docling-artifacts:{workspace}"] = parser["artifacts_path"]
        values[f"workflow-docling-ocr:{workspace}"] = parser["ocr"]
        values[f"workflow-docling-formula:{workspace}"] = parser["formula_enrichment"]
        values[f"workflow-docling-runtime:{workspace}"] = parser.get("runtime_python", "")
        values[f"workflow-docling-inline-runtime:{workspace}"] = parser.get("inline_runtime_python", "")
        values[f"workflow-docling-ocr-models:{workspace}"] = parser.get("ocr_models_path", "")
        values[f"workflow-docling-languages:{workspace}"] = ",".join(parser.get("ocr_languages", ["ch_sim", "en"]))
    cpt_processing = validate_cpt_processing(recipe.get("cpt_processing"))
    values[f"workflow-cpt-processing-mode:{workspace}"] = cpt_processing["mode"]
    if cpt_processing["mode"] == "model":
        values[f"workflow-cpt-review-mode:{workspace}"] = cpt_processing["review_mode"]
    # Copy only the user's verification choice. Image/container pins and
    # credentials remain owned by the immutable run and the local registry.
    values[f"workflow-agent-trajectory-optimization:{workspace}"] = recipe.get("agent_trajectory_optimization_version") == 1
    agent_mode = recipe.get("agent_replay_mode")
    if agent_mode not in {"local", "isolated"} and "agent" in recipe.get("targets", []):
        agent_mode = "isolated" if recipe.get("agent_sandbox_image") else "local"
    if agent_mode in {"local", "isolated"}:
        values[f"workflow-agent-mode:{workspace}"] = agent_mode
    generations = validate_node_generation(recipe.get("node_generation"))
    if legacy_multi_only and "multiturn" in generations:
        generations.setdefault("sft", generations["multiturn"])
    for node, generation in generations.items():
        values[f"workflow-generation-enabled:{workspace}:{node}"] = generation["enabled"]
        values[f"workflow-generation-style:{workspace}:{node}"] = generation["style"]
        values[f"workflow-generation-instruction:{workspace}:{node}"] = generation["instruction"]
        if node == "multiturn":
            values[f"workflow-reading-session:{workspace}:{node}"] = generation.get("reading_session", False)
        if "reasoning_language" in generation:
            values[f"workflow-generation-reasoning-language:{workspace}:{node}"] = generation["reasoning_language"]
        if "reasoning_depth" in generation:
            values[f"workflow-generation-reasoning-depth:{workspace}:{node}"] = generation["reasoning_depth"]
        if node in {"sft", "multiturn"}:
            values[f"workflow-generation-answer-mode:{workspace}:{node}"] = generation.get("answer_mode", "joint")
            values[f"workflow-{node}-checklist-enabled:{workspace}"] = bool(generation.get("self_check"))
            if checklist := generation.get("self_check"):
                values[f"workflow-{node}-checklist-version:{workspace}"] = checklist["version"]
                values[f"workflow-{node}-checklist-text:{workspace}"] = "\n".join(
                    ("? " if rule["allow_na"] else "")
                    + ("[" + rule["phases"][0] + "] " if len(rule.get("phases", [])) == 1 else "")
                    + rule["requirement"] for rule in checklist["rules"])
        if node == "cot":
            values[f"workflow-generation-answer-mode:{workspace}:{node}"] = generation.get("answer_mode", "joint")
            policy = generation.get("review_policy", {"mode": "strict", "sample_percent": 20})
            values[f"workflow-generation-review-mode:{workspace}:cot"] = policy["mode"]
            values[f"workflow-generation-review-percent:{workspace}:cot"] = policy["sample_percent"]
            values[f"workflow-cot-checklist-enabled:{workspace}"] = bool(generation.get("self_check"))
            if checklist := generation.get("self_check"):
                values[f"workflow-cot-checklist-version:{workspace}"] = checklist["version"]
                values[f"workflow-cot-style-admission:{workspace}"] = checklist.get("style_admission", "strict")
                values[f"workflow-cot-evidence-policy:{workspace}"] = checklist.get("evidence_policy", 0)
                values[f"workflow-cot-checklist-text:{workspace}"] = "\n".join(
                    ("? " if r["allow_na"] else "")
                    + ("[" + r["phases"][0] + "] " if len(r.get("phases", [])) == 1 else "")
                    + r["requirement"] for r in checklist["rules"])
    trim = validate_reasoning_trim(recipe.get("reasoning_trim"))
    if trim is not None:
        values[f"workflow-trim-enabled:{workspace}"] = trim["enabled"]
        values[f"workflow-trim-template:{workspace}"] = trim["template"]
        values[f"workflow-trim-instruction:{workspace}"] = trim["instruction"]
        values[f"workflow-trim-prompt:{workspace}"] = trim["custom_prompt"]
    package_review = validate_package_review(recipe.get("package_review"))
    # A copied run creates a new recipe. Move the old package-local reviewer
    # into the explicit JEV node without mutating the immutable source recipe.
    package_review = {**package_review, "node": "jev"}
    old_package_models = copied_bindings.get("package", {})
    old_reviewer = old_package_models.pop("jev", None)
    if old_reviewer is not None:
        copied_bindings.setdefault("jev", {}).setdefault("jev", old_reviewer)
    if not old_package_models:
        copied_bindings.pop("package", None)
    if "package_review" in recipe:
        values[f"workflow-package-review-enabled:{workspace}"] = package_review["enabled"]
    if package_review["enabled"]:
        values[f"workflow-package-review-mode:{workspace}"] = package_review["mode"]
        values[f"workflow-package-review-percent:{workspace}"] = package_review["sample_percent"]
        values[f"workflow-package-review-limit:{workspace}"] = package_review["max_samples_per_target"]
        values[f"workflow-package-review-escalation:{workspace}"] = package_review.get("escalate_failure_percent", 0.0)
    director = validate_qa_director(recipe.get("qa_director"))
    supplied_director = recipe.get("qa_director") or {}
    lexicon = director.get("scene_lexicon")
    # Reusing a run without cues must override even a branch's opt-in default.
    values[f"workflow-director-scene-lexicon:{workspace}"] = bool(lexicon)
    if lexicon:
        values[f"workflow-director-scene-probability:{workspace}"] = lexicon["probability"] * 100
        values[f"workflow-director-scene-entries:{workspace}"] = "\n".join(lexicon["entries"])
    mix = supplied_director.get("learning_goal_mix")
    values[f"workflow-director-goal-mix-version:{workspace}"] = 1 if mix else 0
    if mix:
        values[f"workflow-director-reading-probability:{workspace}"] = mix["document_reading_probability"] * 100
    # Only explicit requirements belong to a copied historical recipe.
    # Opening an old run must not silently select today's learning goal.
    if "learning_goal" in supplied_director:
        values[f"workflow-director-learning-goal:{workspace}"] = director.get("learning_goal", supplied_director["learning_goal"])
    if "user_languages" in supplied_director:
        values[f"workflow-director-user-languages:{workspace}"] = deepcopy(director.get("user_languages", supplied_director["user_languages"]))
    human = director.get("human_augmentation", {"enabled": False})
    values[f"workflow-human-enabled:{workspace}"] = human["enabled"]
    if human["enabled"]:
        values[f"workflow-creation-mode:{workspace}"] = "人工问答增强"
        values[f"workflow-human-seeds:{workspace}"] = [
            {field: seed[field] for field in ("question", "answer", "question_requirements", "answer_requirements")}
            for seed in human["seeds"]]
        for field in ("question_requirements", "answer_requirements"):
            values[f"workflow-human-{field.replace('_', '-')}:{workspace}"] = human[field]
    if "qa_director" in recipe:
        values[f"workflow-director-enabled:{workspace}"] = director["enabled"]
    if director.get("recitation"):
        values[f"workflow-director-recitation:{workspace}"] = True
    values[f"workflow-native-answer-examples:{workspace}"] = bool(
        recipe.get("native_answer_examples_version") in (1, 2, 3, 4)
        or recipe.get("structured_answer_examples") or recipe.get("dialogue_followup_examples")
        or recipe.get("preference_examples") or recipe.get("preference_review_examples"))
    if director.get("enabled"):
        values[f"workflow-knowledge-edit:{workspace}"] = recipe.get("knowledge_edit_version") == 1
        values[f"workflow-dialogue-style-contexts:{workspace}"] = recipe.get("dialogue_style_context_version") == 1
        values[f"workflow-director-mode:{workspace}"] = director.get("planning_mode", "balanced")
        # Copying a legacy run preserves its independent-batch behavior. A
        # genuinely new draft uses today's persistent-context preset instead.
        values[f"workflow-director-context-mode:{workspace}"] = director.get("context_mode", "batch")
        values[f"workflow-director-tools-mode:{workspace}"] = director.get("tools_mode", "disabled")
        values[f"workflow-director-batch:{workspace}"] = director["batch_size"]
        values[f"workflow-director-history:{workspace}"] = director["history_limit"]
        values[f"workflow-director-question-rules:{workspace}"] = director["question_rules"]
        values[f"workflow-director-answer-rules:{workspace}"] = director["answer_rules"]
        for name, weight in director["type_weights"].items():
            values[f"workflow-director-weight:{workspace}:{name}"] = weight
    prompt_mode = ("多模态文档" if parser["mode"] == "vision" else "模型辅助文档" if parser["mode"] == "model" else mode)
    if (mode == "Agent 上下文" and reasoning_policy["mode"] == "fill_missing"
            and not (recipe.get("agent_trajectory_optimization_version") == 1 and set(recipe.get("targets", [])) == {"agent"})):
        prompt_mode = "补全对话推理"
    copied_prompts = validate_node_prompts(recipe.get("node_prompt_templates", recipe.get("node_prompts")),
        agent_trajectory_optimization=recipe.get("agent_trajectory_optimization_version") == 1)
    # Historical runs retain the exact templates they used. A new draft
    # inherits edits, while each active protocol selects its own defaults.
    copied_prompts = {node: {key: text for key, text in prompts.items() if not is_builtin_node_prompt(key, text)}
                      for node, prompts in copied_prompts.items()}
    if recipe.get("agent_experience_version") == 1:
        experience = validate_agent_experience_snapshot(recipe.get("agent_experience"))
        for scope, guidance in experience["scopes"].items():
            values[f"workflow-agent-experience-text:{workspace}:{scope}"] = guidance["text"]
            values[f"workflow-agent-experience-enabled:{workspace}:{scope}"] = guidance["enabled"]
    old_review_prompt = copied_prompts.get("package", {}).get("workflow.package_review")
    if old_review_prompt is not None:
        copied_prompts.setdefault("jev", {}).setdefault("workflow.package_review", old_review_prompt)
    review_prompt = copied_prompts.get("jev", {}).get("workflow.package_review")
    if review_prompt is not None:
        values[f"workflow-node-prompt:{workspace}:jev:workflow.package_review"] = review_prompt
    prompt_nodes, _ = execution_graph(recipe.get("targets", []), reasoning_trim=bool((trim or {}).get("enabled")),
                                     node_generation=recipe.get("node_generation"),
                                     qa_director=director, package_review=package_review,
                                     recipe_version=max(18 if review_repair else 16, recipe.get("version", 16)),
                                     source_cleaning=recipe.get("source_cleaning", False), review_repair=review_repair,
                                     arithmetic_seed_protocol_version=recipe.get("arithmetic_seed_protocol_version", 0),
                                     cpt_review_policy_version=recipe.get("cpt_review_policy_version", 0),
                                     native_generation_version=recipe.get("native_generation_version", 0))
    for node in prompt_nodes:
        if node in {"sft", "multiturn"}:
            # Reusing a legacy recipe keeps its generation route. The new
            # native default belongs only to genuinely new creation drafts.
            values.setdefault(f"workflow-generation-answer-mode:{workspace}:{node}", "joint")
        for prompt_id in active_node_prompt_ids(node, prompt_mode, node_generation=recipe.get("node_generation"),
                                                package_review=package_review, review_repair=review_repair,
                                                qa_director=director, cpt_processing=cpt_processing,
                                                conversation_reasoning_version=reasoning_policy.get("version"),
                                                agent_trajectory_optimization=recipe.get("agent_trajectory_optimization_version") == 1):
            if prompt_id in copied_prompts.get(node, {}):
                values[f"workflow-node-prompt:{workspace}:{node}:{prompt_id}"] = copied_prompts[node][prompt_id]
    if recipe.get("adaptive_sft_version") == 1:
        values[f"workflow-targets:{workspace}:自动推荐"] = [
            key for key in recipe["targets"] if key != "multiturn"]
        prompt_id = "workflow.reading_user"
        if prompt_id in copied_prompts.get("multiturn", {}):
            values[f"workflow-node-prompt:{workspace}:multiturn:{prompt_id}"] = copied_prompts["multiturn"][prompt_id]
    research = recipe.get("web_research")
    if isinstance(research, dict):
        values[f"workflow-web-research-query:{workspace}"] = research.get("query", "")
        values[f"workflow-web-research-count:{workspace}"] = research.get("count", 3)
        extra = research.get("more_queries", [])
        if not isinstance(extra, list) or any(not isinstance(query, str) for query in extra):
            raise ValueError("invalid_reusable_recipe")
        values[f"workflow-web-research-more:{workspace}"] = "\n".join(extra)
    suffixes = _AGENT_SUFFIXES if mode == "Agent 上下文" else _DOCUMENT_SUFFIXES
    selected, missing = _matching_sources(_file_sources(recipe), source_files, suffixes)
    if source_scope != "开放需求":
        values[f"workflow-sources:{workspace}:{source_scope}"] = selected
    return {"values": validate_creation_draft(values), "missing_sources": missing,
            "node_bindings": deepcopy(copied_bindings),
            "evaluation_references_omitted": bool(recipe.get("evaluation_references"))}


def reuse_run_as_draft(application, draft_application, workspace: str, run_id: str) -> bool:
    """Button callback: preserve current edits, then open copied settings.

    On success ``workflow-reuse-notice:{workspace}`` holds source warnings.
    On failure ``workflow-reuse-error:{workspace}`` holds a safe user message;
    form values, navigation and the immutable source run remain untouched.
    """
    try:
        recipe = application.recipe(run_id)
        state = application.state(run_id)
        mode = _source_mode(recipe)
        suffixes = _AGENT_SUFFIXES if mode == "Agent 上下文" else _DOCUMENT_SUFFIXES
        # Search the full bounded library rather than the former 501-row
        # picker window. Content matching still verifies each candidate.
        inventory = (application.source_files(workspace, suffixes, limit=5000)
                     if _file_sources(recipe) else [])
        copied = recipe_to_draft(recipe, state.get("name", ""), workspace, inventory)
        current = st.session_state.get(f"workflow-form-draft:{workspace}")
        if current is None:
            current = draft_application.load()
        backup = draft_application.save_snapshot(values=current) if current else None
        draft_application.replace(copied["values"])
    except (OSError, ValueError, Timeout, TypeError, AttributeError, KeyError):
        st.session_state[f"workflow-reuse-error:{workspace}"] = _ERROR
        return False

    for key in list(st.session_state):
        if not isinstance(key, str):
            continue
        belongs = key.endswith(f":{workspace}") or f":{workspace}:" in key
        if belongs and key.startswith(("workflow-", "node-model:")):
            st.session_state.pop(key, None)
    st.session_state[f"workflow-form-draft:{workspace}"] = copied["values"]
    st.session_state[f"workflow-draft-loaded:{workspace}"] = True
    st.session_state[f"workflow-web-research-enabled:{workspace}"] = False
    st.session_state[f"workflow-web-research-session-consent:{workspace}"] = False
    st.session_state[f"workflow-node-bindings:{workspace}"] = copied["node_bindings"]
    if backup:
        st.session_state[f"work-draft-switch-backup:{workspace}"] = backup
    else:
        st.session_state.pop(f"work-draft-switch-backup:{workspace}", None)
    st.session_state[f"workflow-reuse-notice:{workspace}"] = {
        "missing_sources": copied["missing_sources"],
        "evaluation_references_omitted": copied["evaluation_references_omitted"],
    }
    st.session_state.pop(f"work-drafts-error:{workspace}", None)
    st.session_state["nav"] = "自动工作流"
    return True
