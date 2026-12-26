"""Literal prompt templates bound to individual workflow nodes."""
from __future__ import annotations

from lib.prompts import get, registry_versions, render
from lib.domain.workflow_package_review import validate_package_review, package_review_stage


MAX_NODE_PROMPT_CHARS = 32_768
IMAGE_TRANSCRIPTION_VERSION = "1.0.1"
# The exact version 9 catalog remains separate from later additions so that
# older immutable recipe snapshots can still be validated without migration.
LEGACY_NODE_PROMPT_IDS = {
    "ingest": ("workflow.plan", "workflow.document_vision"),
    "cpt": ("workflow.corpus", "workflow.jev_score"),
    "sft": ("workflow.sft", "workflow.sft_styled", "workflow.jev_score", "workflow.style_check"),
    "multiturn": ("workflow.multiturn_user", "workflow.multiturn_assistant",
                  "workflow.jev_score", "workflow.multiturn_consistency"),
    "preference": ("workflow.alternative", "workflow.jev_score"),
    "cot": ("workflow.cot_generate", "workflow.rationale_check", "workflow.style_check"),
    "trim": ("workflow.trim", "workflow.trim_check", "workflow.trim_rules_check"),
}
VERSION_10_NODE_PROMPT_IDS = {**LEGACY_NODE_PROMPT_IDS, "package": ("workflow.package_review",)}
VERSION_13_NODE_PROMPT_IDS = {
    **VERSION_10_NODE_PROMPT_IDS,
    "director": ("workflow.qa_director",),
    "sft": (*LEGACY_NODE_PROMPT_IDS["sft"], "workflow.sft_directed", "workflow.sft_directed_check"),
    "multiturn": (*LEGACY_NODE_PROMPT_IDS["multiturn"], "workflow.multiturn_directed_check"),
    "preference": (*LEGACY_NODE_PROMPT_IDS["preference"], "workflow.preference_directed_check"),
    "cot": (*LEGACY_NODE_PROMPT_IDS["cot"], "workflow.cot_directed_check"),
    "trim": (*LEGACY_NODE_PROMPT_IDS["trim"], "workflow.trim_directed_check"),
}
VERSION_15_NODE_PROMPT_IDS = {**VERSION_13_NODE_PROMPT_IDS,
                   "ingest": (*LEGACY_NODE_PROMPT_IDS["ingest"], "workflow.document_parse"),
                   "cpt": (*LEGACY_NODE_PROMPT_IDS["cpt"], "workflow.cpt_clean", "workflow.cpt_review")}
VERSION_16_NODE_PROMPT_IDS = {**VERSION_15_NODE_PROMPT_IDS, "jev": ("workflow.package_review",)}
VERSION_17_NODE_PROMPT_IDS = {**VERSION_16_NODE_PROMPT_IDS,
                  **{stage: (*VERSION_16_NODE_PROMPT_IDS[stage], "workflow.human_augmentation_check")
                     for stage in ("sft", "multiturn", "preference", "cot", "trim")}}
VERSION_19_NODE_PROMPT_IDS = {**VERSION_17_NODE_PROMPT_IDS, "review": ("workflow.review_score", "workflow.review_repair")}
VERSION_20_NODE_PROMPT_IDS = {**VERSION_19_NODE_PROMPT_IDS,
                  "director": ("workflow.qa_director", "workflow.question_brief_check", "workflow.question_user", "workflow.question_fit"),
                  "sft": (*VERSION_19_NODE_PROMPT_IDS["sft"], "workflow.sft_answer")}
VERSION_21_NODE_PROMPT_IDS = {**VERSION_20_NODE_PROMPT_IDS,
                  "cot": (*VERSION_20_NODE_PROMPT_IDS["cot"], "workflow.cot_rationale", "workflow.cot_native_answer", "workflow.cot_prefix_check")}
VERSION_22_NODE_PROMPT_IDS = {**VERSION_21_NODE_PROMPT_IDS,
                  "multiturn": (*VERSION_21_NODE_PROMPT_IDS["multiturn"], "workflow.style_check")}
VERSION_23_NODE_PROMPT_IDS = {**VERSION_22_NODE_PROMPT_IDS,
                  "cot": (*VERSION_22_NODE_PROMPT_IDS["cot"], "workflow.cot_self_check", "workflow.cot_self_check_review")}
VERSION_24_NODE_PROMPT_IDS = {**VERSION_23_NODE_PROMPT_IDS,
                  "cot": (*VERSION_23_NODE_PROMPT_IDS["cot"], "workflow.cot_claim_check", "workflow.cot_claim_review")}
VERSION_25_NODE_PROMPT_IDS = {**VERSION_24_NODE_PROMPT_IDS,
                  "cot": (*VERSION_24_NODE_PROMPT_IDS["cot"], "workflow.cot_check_agent")}
NODE_PROMPT_IDS = {**VERSION_25_NODE_PROMPT_IDS,
                  "agent": ("workflow.agent_trajectory_optimization",),
                  "ingest": (*VERSION_25_NODE_PROMPT_IDS["ingest"], "workflow.conversation_reasoning_hints", "workflow.conversation_reasoning"),
                  "sft": (*VERSION_25_NODE_PROMPT_IDS["sft"], "workflow.cot_native_joint"),
                  "multiturn": (*VERSION_25_NODE_PROMPT_IDS["multiturn"], "workflow.reading_scene", "workflow.reading_user", "workflow.reading_answer", "workflow.cot_native_joint"),
                  "cot": (*VERSION_25_NODE_PROMPT_IDS["cot"], "workflow.cot_native_joint"),
                  "preference": (*VERSION_22_NODE_PROMPT_IDS["preference"], "workflow.preference_design_check"),
                  "review": (*VERSION_22_NODE_PROMPT_IDS["review"], "workflow.learner_context_check",
                             "workflow.review_reference")}


def is_builtin_node_prompt(prompt_id: str, body: str) -> bool:
    """Recognize a verbatim frozen default only within its own prompt family."""
    return any(not spec.variables and body == render(spec)
               for spec in registry_versions().get(prompt_id, {}).values())


def builtin_node_prompt(prompt_id: str, *, conversation_reasoning_version=None) -> str:
    """Return editable text, with JSON braces already rendered exactly once."""
    if not any(prompt_id in ids for ids in NODE_PROMPT_IDS.values()):
        raise ValueError("invalid_node_prompt_id")
    if prompt_id == "workflow.document_vision":
        return render(get(prompt_id, version=IMAGE_TRANSCRIPTION_VERSION))
    if prompt_id == "workflow.conversation_reasoning" and conversation_reasoning_version is not None:
        return render(get(prompt_id, version={1: "1.1.0", 2: "2.0.0", 3: "2.1.0"}[conversation_reasoning_version]))
    if prompt_id == "workflow.conversation_reasoning_hints" and conversation_reasoning_version is not None:
        return render(get(prompt_id, version="1.1.0" if conversation_reasoning_version == 3 else "1.0.0"))
    return render(get(prompt_id))


def active_node_prompt_ids(stage: str, source_mode: str, *, node_generation=None,
                           package_review=None, qa_director=None, cpt_processing=None, review_repair=None,
                           conversation_reasoning_version=None, agent_trajectory_optimization=False) -> tuple[str, ...]:
    """Only offer templates that the selected node can actually call."""
    # Prompt editing must remain available while users are clearing a rule or
    # adjusting the final type weight. Creation validates the complete recipe.
    directed = isinstance(qa_director, dict) and qa_director.get("enabled") is True
    separated = directed and qa_director.get("question_separation") is True
    human = directed and isinstance(qa_director.get("human_augmentation"), dict) and qa_director["human_augmentation"].get("enabled") is True
    human_prompt = ("workflow.human_augmentation_check",) if human else ()
    if stage == "agent":
        return NODE_PROMPT_IDS[stage] if agent_trajectory_optimization else ()
    if stage == "review":
        from lib.domain.review_repair import validate_review_repair
        config = validate_review_repair(review_repair)
        return NODE_PROMPT_IDS[stage] if config and config["mode"] == "auto" else ()
    if stage in {"package", "jev"}:
        return (NODE_PROMPT_IDS[stage] if validate_package_review(package_review)["enabled"]
                and package_review_stage(package_review) == stage else ())
    if stage == "ingest":
        if source_mode == "补全对话推理":
            return (("workflow.conversation_reasoning_hints", "workflow.conversation_reasoning")
                    if conversation_reasoning_version in {2, 3} else ("workflow.conversation_reasoning",))
        return (("workflow.plan",) if source_mode == "开放需求" else
                ("workflow.document_parse",) if source_mode == "模型辅助文档" else
                ("workflow.document_vision",) if source_mode == "多模态文档" else ())
    if stage == "cpt":
        if source_mode == "开放需求":
            return LEGACY_NODE_PROMPT_IDS["cpt"]
        from lib.domain.cpt_processing import validate_cpt_processing
        return (("workflow.cpt_clean", "workflow.cpt_review")
                if validate_cpt_processing(cpt_processing)["mode"] == "model" else ())
    config = (node_generation or {}).get(stage) or {}
    styled = config.get("enabled", True) if config else False
    if stage == "sft":
        if styled and config.get("answer_mode") == "native_joint":
            return (("workflow.cot_native_joint",) if review_repair is not None else
                    ("workflow.cot_native_joint", "workflow.sft_directed_check", "workflow.jev_score", "workflow.style_check"))
        if directed:
            generation_prompt = "workflow.sft_answer" if separated else "workflow.sft_directed"
            return (*((generation_prompt, "workflow.sft_directed_check", "workflow.jev_score", "workflow.style_check")
                      if styled else (generation_prompt, "workflow.sft_directed_check", "workflow.jev_score")), *human_prompt)
        return (("workflow.sft_styled", "workflow.jev_score", "workflow.style_check")
                if styled else ("workflow.sft", "workflow.jev_score"))
    if stage == "multiturn":
        multi_style = (node_generation or {}).get("multiturn", (node_generation or {}).get("sft")) or {}
        if multi_style.get("enabled") and multi_style.get("answer_mode") == "native_joint":
            base = VERSION_16_NODE_PROMPT_IDS[stage] if directed else LEGACY_NODE_PROMPT_IDS[stage]
            return (*tuple(prompt for prompt in base if prompt != "workflow.multiturn_assistant"),
                    "workflow.cot_native_joint", *(("workflow.style_check",) if review_repair is None else ()), *human_prompt)
        if multi_style.get("enabled") and multi_style.get("reading_session"):
            return ("workflow.reading_scene", "workflow.reading_user", "workflow.reading_answer")
        styled = bool(multi_style and multi_style.get("enabled", True))
        base = ((*VERSION_16_NODE_PROMPT_IDS[stage], *human_prompt) if directed else LEGACY_NODE_PROMPT_IDS[stage])
        return (*base, "workflow.style_check") if styled else base
    if stage == "cot":
        if styled and config.get("answer_mode") == "native_joint":
            return (("workflow.cot_native_joint", "workflow.rationale_check")
                    if config.get("review_policy") else ("workflow.cot_native_joint",))
        if styled and config.get("answer_mode") == "faithful_restyle" and config.get("self_check", {}).get("version") == 7:
            return ("workflow.cot_rationale", "workflow.rationale_check")
        if (styled and config.get("answer_mode") == "draft_then_finalize"
                and config.get("self_check", {}).get("version") == 7):
            # Both existing, editable authoring templates are executed. The
            # finalizer replaces the whole candidate, not just its answer.
            return ("workflow.cot_rationale", "workflow.cot_generate")
        if styled and config.get("self_check", {}).get("version") == 7:
            return (("workflow.cot_rationale", "workflow.cot_native_answer")
                    if config.get("answer_mode") == "native_prefill" else ("workflow.cot_generate",))
        prompts = (("workflow.cot_rationale", "workflow.cot_prefix_check", "workflow.cot_native_answer", "workflow.rationale_check", "workflow.style_check")
                   if styled and config.get("answer_mode") == "native_prefill" else
                   ("workflow.cot_generate", "workflow.rationale_check", "workflow.style_check")
                   if styled else ("workflow.rationale_check",))
        if styled and config.get("answer_mode") == "draft_then_finalize":
            prompts = ("workflow.cot_rationale", *prompts)
        if styled and config.get("answer_mode") == "faithful_restyle":
            prompts = tuple("workflow.cot_rationale" if prompt == "workflow.cot_generate" else prompt for prompt in prompts)
        if styled and config.get("self_check"):
            prompts = (*prompts, *( ("workflow.cot_check_agent",) if config["self_check"]["version"] in (3, 4, 5, 6) else
                ("workflow.cot_claim_check", "workflow.cot_claim_review")
                if config["self_check"]["version"] == 2 else ("workflow.cot_self_check", "workflow.cot_self_check_review")))
        return (*prompts, "workflow.cot_directed_check", *human_prompt) if directed else prompts
    if stage == "preference":
        base = VERSION_16_NODE_PROMPT_IDS[stage] if directed else LEGACY_NODE_PROMPT_IDS[stage]
        design = ("workflow.preference_design_check",) if review_repair is not None else ()
        return (*base, *design, *human_prompt)
    if stage == "trim":
        return (*VERSION_16_NODE_PROMPT_IDS[stage], *human_prompt) if directed else LEGACY_NODE_PROMPT_IDS[stage]
    if stage == "director":
        return NODE_PROMPT_IDS[stage] if separated else VERSION_19_NODE_PROMPT_IDS[stage]
    return NODE_PROMPT_IDS.get(stage, ())


def validate_node_prompts(value: dict | None, *, agent_trajectory_optimization=False) -> dict:
    """Validate literal bodies; placeholders are never interpolated or executed."""
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > len(NODE_PROMPT_IDS):
        raise ValueError("invalid_node_prompts")
    result = {}
    for stage, templates in value.items():
        if stage == "agent" and not agent_trajectory_optimization:
            raise ValueError("invalid_node_prompts")
        if stage not in NODE_PROMPT_IDS or not isinstance(templates, dict):
            raise ValueError("invalid_node_prompts")
        for prompt_id, text in templates.items():
            if prompt_id not in NODE_PROMPT_IDS[stage]:
                raise ValueError("invalid_node_prompt_id")
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_NODE_PROMPT_CHARS or "\x00" in text:
                raise ValueError("invalid_node_prompt_text")
        if templates:
            result[stage] = dict(templates)
    return result


def _prompt_catalog(recipe_version: int, learner_context_review_version=None,
                    claim_review_protocol_version=None, claim_review_format_feedback_version=None,
                    claim_refutation_release_version=None, claim_reference_policy_version=None,
                    claim_review_anchor_protocol_version=None, claim_review_adversarial_protocol_version=None,
                    claim_review_wire_schema_version=None, claim_review_focus_version=None,
                    claim_review_condition_contract_version=None, reasoning_depth_contract_version=None,
                    preference_design_prompt_version=None, conversation_reasoning_version=None,
                    agent_trajectory_optimization_version=None) -> dict:
    if claim_review_protocol_version is not None and (
            type(claim_review_protocol_version) is not int or claim_review_protocol_version not in {1, 2}):
        raise ValueError("invalid_claim_review_protocol_version")
    if claim_review_format_feedback_version is not None and (
            type(claim_review_format_feedback_version) is not int or claim_review_format_feedback_version not in {1, 2}):
        raise ValueError("invalid_claim_review_format_feedback_version")
    if claim_refutation_release_version is not None and (
            type(claim_refutation_release_version) is not int or claim_refutation_release_version != 1):
        raise ValueError("invalid_claim_refutation_release_version")
    if claim_reference_policy_version is not None and (
            type(claim_reference_policy_version) is not int or claim_reference_policy_version != 1):
        raise ValueError("invalid_claim_reference_policy_version")
    if claim_review_anchor_protocol_version is not None and (
            type(claim_review_anchor_protocol_version) is not int or claim_review_anchor_protocol_version != 1):
        raise ValueError("invalid_claim_review_anchor_protocol_version")
    if claim_review_adversarial_protocol_version is not None and (
            type(claim_review_adversarial_protocol_version) is not int or claim_review_adversarial_protocol_version != 1):
        raise ValueError("invalid_claim_review_adversarial_protocol_version")
    for name, value in (("claim_review_wire_schema_version", claim_review_wire_schema_version),
                        ("claim_review_focus_version", claim_review_focus_version),
                        ("claim_review_condition_contract_version", claim_review_condition_contract_version),
                        ("reasoning_depth_contract_version", reasoning_depth_contract_version)):
        if value is not None and (type(value) is not int or value != 1):
            raise ValueError("invalid_" + name)
    catalog = (LEGACY_NODE_PROMPT_IDS if recipe_version == 9 else
            VERSION_10_NODE_PROMPT_IDS if recipe_version == 10 else
            VERSION_13_NODE_PROMPT_IDS if recipe_version <= 13 else
            VERSION_15_NODE_PROMPT_IDS if recipe_version <= 15 else
            VERSION_16_NODE_PROMPT_IDS if recipe_version <= 16 else
            VERSION_17_NODE_PROMPT_IDS if recipe_version <= 17 else
            VERSION_19_NODE_PROMPT_IDS if recipe_version <= 19 else
            VERSION_20_NODE_PROMPT_IDS if recipe_version <= 20 else
            VERSION_21_NODE_PROMPT_IDS if recipe_version <= 21 else
            VERSION_22_NODE_PROMPT_IDS if recipe_version <= 22 else
            VERSION_23_NODE_PROMPT_IDS if recipe_version == 23 else
            VERSION_24_NODE_PROMPT_IDS if recipe_version == 24 else VERSION_25_NODE_PROMPT_IDS)
    if recipe_version >= 40:
        catalog = {**catalog, "cot": (*catalog["cot"], "workflow.cot_native_joint")}
    if recipe_version >= 41:
        catalog = {**catalog, "multiturn": (*catalog["multiturn"], "workflow.reading_scene", "workflow.reading_user", "workflow.reading_answer")}
    if recipe_version >= 42:
        for stage in ("sft", "multiturn"):
            catalog[stage] = (*catalog[stage], "workflow.cot_native_joint")
    if agent_trajectory_optimization_version is not None:
        if type(agent_trajectory_optimization_version) is not int or agent_trajectory_optimization_version != 1:
            raise ValueError("invalid_agent_trajectory_optimization_version")
        catalog = {**catalog, "agent": ("workflow.agent_trajectory_optimization",)}
    if conversation_reasoning_version is not None:
        if type(conversation_reasoning_version) is not int or conversation_reasoning_version not in {1, 2, 3}:
            raise ValueError("invalid_conversation_reasoning_version")
        prompts = (("workflow.conversation_reasoning_hints", "workflow.conversation_reasoning")
                   if conversation_reasoning_version in {2, 3} else ("workflow.conversation_reasoning",))
        catalog = {**catalog, "ingest": (*catalog["ingest"], *prompts)}
    if learner_context_review_version == 1 and "review" in catalog:
        catalog = {**catalog, "review": (*catalog["review"], "workflow.learner_context_check")}
    if (claim_review_protocol_version == 2 or claim_review_adversarial_protocol_version == 1) and "review" in catalog:
        catalog = {**catalog, "review": (*catalog["review"], "workflow.review_reference")}
    if preference_design_prompt_version is not None:
        if type(preference_design_prompt_version) is not int or preference_design_prompt_version != 1:
            raise ValueError("invalid_preference_design_prompt_version")
        catalog = {**catalog, "preference": (*catalog["preference"], "workflow.preference_design_check")}
    return catalog


def snapshot_node_prompts(value: dict | None, *, recipe_version: int = 11, learner_context_review_version=None,
                         claim_review_protocol_version=None, claim_review_format_feedback_version=None,
                         claim_refutation_release_version=None, claim_reference_policy_version=None,
                         claim_review_anchor_protocol_version=None, claim_review_adversarial_protocol_version=None,
                         claim_review_wire_schema_version=None, claim_review_focus_version=None,
                         claim_review_condition_contract_version=None, reasoning_depth_contract_version=None,
                         claim_review_transport_version=None, claim_repair_feedback_version=None,
                         preference_design_version=None, preference_design_prompt_version=None, preference_review_version=None,
                         preference_review_transport_version=None,
                         conversation_reasoning_version=None, native_feedback_guidance_version=None,
                         claim_review_schedule_version=None, review_advisory_policy_version=None,
                         dialogue_style_context_version=None, native_sft_review_evolution_version=None,
                         native_context_contract_version=None, agent_trajectory_optimization_version=None) -> dict:
    """Pin built-ins and overrides before a submitted run starts."""
    overrides = validate_node_prompts(value, agent_trajectory_optimization=agent_trajectory_optimization_version == 1)
    if native_context_contract_version is not None and (
            type(native_context_contract_version) is not int or native_context_contract_version != 1):
        raise ValueError("invalid_native_context_contract_version")
    if native_sft_review_evolution_version is not None and (
            type(native_sft_review_evolution_version) is not int or native_sft_review_evolution_version != 1):
        raise ValueError("invalid_native_sft_review_evolution_version")
    if dialogue_style_context_version is not None and (
            type(dialogue_style_context_version) is not int or dialogue_style_context_version != 1):
        raise ValueError("invalid_dialogue_style_context_version")
    if review_advisory_policy_version is not None and (
            type(review_advisory_policy_version) is not int or review_advisory_policy_version != 1):
        raise ValueError("invalid_review_advisory_policy_version")
    if claim_review_schedule_version is not None and (
            type(claim_review_schedule_version) is not int or claim_review_schedule_version != 1):
        raise ValueError("invalid_claim_review_schedule_version")
    if preference_design_version is not None and (type(preference_design_version) is not int or preference_design_version not in {1, 2, 3}):
        raise ValueError("invalid_preference_design_version")
    if preference_review_version is not None and (type(preference_review_version) is not int or preference_review_version != 1):
        raise ValueError("invalid_preference_review_version")
    if preference_review_transport_version is not None and (type(preference_review_transport_version) is not int
            or preference_review_transport_version != 1 or preference_review_version != 1):
        raise ValueError("invalid_preference_review_transport_version")
    if claim_review_transport_version is not None and (
            type(claim_review_transport_version) is not int or claim_review_transport_version != 1):
        raise ValueError("invalid_claim_review_transport_version")
    if claim_repair_feedback_version is not None and (
            type(claim_repair_feedback_version) is not int or claim_repair_feedback_version != 1):
        raise ValueError("invalid_claim_repair_feedback_version")
    def default_body(prompt_id):
        if prompt_id == "workflow.document_vision":
            # Docling and existing catalogs retain their region/review protocol.
            return render(get(prompt_id, version="1.3.0"))
        if prompt_id == "workflow.cot_native_joint":
            return render(get(prompt_id, version="1.7.0" if native_context_contract_version == 1 else "1.6.0"))
        if prompt_id == "workflow.qa_director":
            return render(get(prompt_id, version="1.16.0" if dialogue_style_context_version == 1 else "1.15.0"))
        if prompt_id == "workflow.cot_check_agent":
            return render(get(prompt_id, version="1.6.0" if recipe_version >= 30 else "1.5.0" if recipe_version >= 29 else "1.4.0" if recipe_version >= 28 else "1.3.0" if recipe_version >= 27 else "1.2.0" if recipe_version >= 26 else "1.0.0"))
        if prompt_id == "workflow.alternative":
            return render(get(prompt_id, version="1.5.0" if preference_design_version == 3 else
                "1.4.0" if preference_design_version == 2 else
                "1.3.0" if preference_design_version == 1 else "1.1.0"))
        if prompt_id == "workflow.preference_design_check":
            if preference_review_version == 1:
                return render(get(prompt_id, version="1.3.0" if preference_review_transport_version == 1 else "1.2.0"))
            return render(get(prompt_id, version="1.1.0" if preference_design_version == 3 else "1.0.0"))
        if prompt_id == "workflow.preference_directed_check":
            if preference_design_prompt_version == 1:
                return render(get(prompt_id, version="1.1.0"))
            return render(get(prompt_id, version="2.2.0" if preference_design_version == 2 else
                "2.1.0" if preference_design_version == 1 else "1.1.0"))
        # The same editable node has two wire contracts. A marker, rather than
        # the registry's latest entry, selects the new claim-level contract.
        # Existing catalogs retain the previous aggregate body verbatim.
        if prompt_id == "workflow.review_score":
            if review_advisory_policy_version == 1:
                return render(get(prompt_id, version="1.29.0" if native_sft_review_evolution_version == 1 else "1.28.0"))
            if claim_review_schedule_version == 1:
                return render(get(prompt_id, version="1.26.0"))
            if claim_review_adversarial_protocol_version == 1:
                if claim_review_condition_contract_version == 1:
                    if claim_review_transport_version == 1:
                        return render(get(prompt_id, version="1.25.0" if native_feedback_guidance_version in {7, 8} else "1.22.0"))
                    return render(get(prompt_id, version="1.20.0" if reasoning_depth_contract_version == 1 else "1.19.0"))
                return render(get(prompt_id, version="1.18.0"))
            version = {1: "1.12.0", 2: ("1.17.0" if claim_review_anchor_protocol_version == 1 else
                "1.16.0" if claim_reference_policy_version == 1 else
                "1.15.0" if claim_refutation_release_version == 1 else
                "1.14.0" if claim_review_format_feedback_version in {1, 2} else "1.13.0")}.get(
                    claim_review_protocol_version, "1.11.0")
            return render(get(prompt_id, version=version))
        if prompt_id == "workflow.review_reference":
            if claim_review_adversarial_protocol_version == 1:
                if claim_review_condition_contract_version == 1:
                    return render(get(prompt_id, version="2.2.0"))
                return render(get(prompt_id, version="2.0.1" if claim_review_focus_version == 1 else "2.0.0"))
            version = "1.0.1" if claim_review_format_feedback_version in {1, 2} else "1.0.0"
            return render(get(prompt_id, version=version))
        if prompt_id == "workflow.review_repair":
            return render(get(prompt_id, version="1.16.0" if preference_design_version == 3 else
                "1.15.0" if preference_design_version == 2 else
                "1.14.0" if preference_design_version == 1 else
                "1.12.0" if claim_repair_feedback_version == 1 else "1.11.0"))
        return builtin_node_prompt(prompt_id, conversation_reasoning_version=conversation_reasoning_version)
    return {stage: {prompt_id: overrides.get(stage, {}).get(prompt_id, default_body(prompt_id))
                    for prompt_id in prompt_ids}
            for stage, prompt_ids in _prompt_catalog(recipe_version, learner_context_review_version,
                claim_review_protocol_version, claim_review_format_feedback_version,
                claim_refutation_release_version, claim_reference_policy_version,
                claim_review_anchor_protocol_version, claim_review_adversarial_protocol_version,
                claim_review_wire_schema_version, claim_review_focus_version,
                claim_review_condition_contract_version, reasoning_depth_contract_version,
                preference_design_prompt_version, conversation_reasoning_version,
                agent_trajectory_optimization_version).items()}


def validate_node_prompt_snapshot(value: dict, system: str, *, recipe_version: int = 11, learner_context_review_version=None,
                                 claim_review_protocol_version=None, claim_review_format_feedback_version=None,
                                 claim_refutation_release_version=None, claim_reference_policy_version=None,
                                 claim_review_anchor_protocol_version=None, claim_review_adversarial_protocol_version=None,
                                 claim_review_wire_schema_version=None, claim_review_focus_version=None,
                                 claim_review_condition_contract_version=None, reasoning_depth_contract_version=None,
                                 preference_design_prompt_version=None, conversation_reasoning_version=None,
                                 agent_trajectory_optimization_version=None) -> dict:
    """A new recipe must carry every supported stage and its exact catalog."""
    templates = validate_node_prompts(value, agent_trajectory_optimization=agent_trajectory_optimization_version == 1)
    catalog = _prompt_catalog(recipe_version, learner_context_review_version, claim_review_protocol_version,
                              claim_review_format_feedback_version, claim_refutation_release_version,
                              claim_reference_policy_version, claim_review_anchor_protocol_version,
                              claim_review_adversarial_protocol_version,
                              claim_review_wire_schema_version, claim_review_focus_version,
                              claim_review_condition_contract_version, reasoning_depth_contract_version,
                              preference_design_prompt_version, conversation_reasoning_version,
                              agent_trajectory_optimization_version)
    if (set(templates) != set(catalog)
            or any(set(templates[stage]) != set(ids) for stage, ids in catalog.items())
            or not isinstance(system, str) or not system.strip() or len(system) > MAX_NODE_PROMPT_CHARS):
        raise ValueError("invalid_node_prompt_snapshot")
    return templates
