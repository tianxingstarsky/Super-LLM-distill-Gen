"""Compose the original Google induction and retrieval with our storage/model ports.

This is a format/provider adapter, not a replacement evolutionary algorithm.
Google's unchanged main, prompts, screening and selection run from the pinned
complete source checkout. Published memory remains model advice, not ground truth.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
import re

from filelock import FileLock

from lib.contexts.workflows.domain.experience_evolution import FORMAT_VERSION, digest, validate_scope, validate_experience_text
from lib.contexts.workflows.domain.reasoning_bank import memory_context_assignments, no_new_memory, verdict_only
from ..application.repository_learning import repository_lesson_activity
from ..domain.guided_final_experience import FINAL_TEACHER_ROLE, is_final_teacher_edition
from lib.io_utils import atomic_json
from lib.prompts.cli_repository import AUTHOR_PRACTICE, CONTRAST_EVIDENCE, CONTRAST_EVIDENCE_VERSION
from lib.prompts.workflow_paper_transcription import TRANSCRIPTION_LESSON


def _complete_memory_items(parts):
    """Restore complete upstream Markdown items after its blank-line projection."""
    text = "\n\n".join(parts).strip()
    headings = list(re.finditer(r"(?m)^# Memory Item [^\n]+$", text))
    if not headings or text[:headings[0].start()].strip():
        return [text] if text else []
    return [text[heading.start():headings[index + 1].start() if index + 1 < len(headings) else len(text)].strip()
            for index, heading in enumerate(headings)]


def _dialogue_context_assignments(items):
    """Read only explicit style metadata; untagged historical memories are common."""
    return memory_context_assignments(items)


def _preference_episode(episode, check):
    """Only the contrast writer is acting. A useful negative is not a correct answer."""
    from lib.prompts.workflow_preference_examples import CONTRAST_LEARNING_GOALS_V1
    conversation = episode["conversation"]
    if (episode.get("contrast_source") != "alternative"
            or episode.get("review_observation", {}).get("status") != "observed"
            or episode["review_observation"].get("origin") != "single_pass_preference"):
        raise ValueError("reasoning_bank_requires_reviewed_preference_author")
    reference, contrast = conversation.get("chosen"), conversation.get("rejected")
    if not conversation.get("prompt") or not reference or not contrast or len(contrast) != 1:
        raise ValueError("reasoning_bank_conversation_required")
    goal = CONTRAST_LEARNING_GOALS_V1[episode["design"]["mode"]]
    feedback = episode["comparison_feedback"]
    return {"id": digest([episode["id"], contrast]), "preference_episode_projection_version": 1,
        "query": json.dumps({"task": "为同一问题构造有学习价值的负例。目标是" + goal,
            "prompt": conversation["prompt"], "reference": reference, "design": episode["design"]}, ensure_ascii=False),
        "think_list": [contrast[0].get("reasoning_content") or contrast[0].get("reasoning") or ""],
        "action_list": [json.dumps({"contrast": contrast[0]["content"]}, ensure_ascii=False)],
        "status": "success" if check["keep"] else "fail",
        "assessment_source": {"kind": "recorded_model_autoeval", "independently_verified": False,
                              "scope": "contrast_quality"},
        "feedback": "只提炼负例写作方法。评审对两份答案的优劣判断和负例构造是否成功是两件事。"
                    "目标是" + goal + "只分析尚未达到的设计要求。负例的解释须能自然引出它自己的结论，"
                    "不写制作旁白。评审是可错的观察，不把题中细节写成经验。\n" + json.dumps(feedback, ensure_ascii=False)}


def _recorded_verdict(episode):
    """Resolve a model assessment for induction without changing the archived review."""
    observed = episode.get("review_observation", {})
    receipt = episode.get("review", {})
    check = observed.get("verdict") or receipt.get("verdict")
    if not isinstance(check, dict) or type(check.get("keep")) is not bool:
        return None
    if episode.get("preference_episode_projection_version") == 1:
        return {**check, "keep": check["keep"] and receipt["review_status"] == "accepted"}
    if receipt.get("assessment") == "native_sft_first_draft":
        return {**check, "keep": check["keep"] and receipt["status"] == "accepted"}
    if receipt.get("assessment") != "guided_review":
        return check

    # A hold, an unsupported approval and an unavailable check have no
    # binary outcome. Older receipts do distinguish an actual delivery veto.
    action = observed.get("action")
    if observed.get("status") != "observed" or action == "hold":
        return None
    status = receipt.get("status"), receipt.get("review_status")
    delivery = episode.get("delivery_observation")
    if delivery is not None and delivery.get("status") != "observed":
        return None
    if status == ("accepted", "accepted") and check["keep"]:
        if (observed.get("response_details") or {}).get("reading_review_version") == 2:
            # Reading episodes teach the rationale too. A check of the visible
            # answer alone has a different subject, even when both readers pass.
            draft = receipt.get("candidate_sha256")
            if not draft or (delivery or {}).get("checkpoint", {}).get("candidate_sha256") != draft:
                return None
        # Legacy /goal releases bypassed the independent reader entirely.
        if delivery is None:
            return None if action == "release" else check
        return check if delivery.get("passed") is True else None
    if status == ("rejected", "rejected") and not check["keep"] and delivery is None:
        return check
    if status == ("rejected", "delivery_rejected") and check["keep"]:
        if delivery is None:
            # No negative rationale survived in the old observation. Never
            # teach the lead's approval as the reason the answer failed.
            return {"keep": False, "reason": ""}
        if delivery.get("passed") is False:
            checks = delivery["raw_response"]["checks"]
            return {"keep": False, "reason": "\n".join(c["test"] for c in checks if not c["ok"])}
    return None


def recorded_episode(observation, user_outcome=None):
    """Project actual dialogue and its recorded assessment without inventing thought."""
    episode = observation.get("episode", observation)
    messages = episode.get("conversation", episode).get("messages", [])
    check = _recorded_verdict(episode) if user_outcome is None else None
    tutor = episode.get("tutor_projection_version") == 1
    if episode.get("preference_episode_projection_version") == 1:
        if check is None:
            raise ValueError("reasoning_bank_no_observed_outcome")
        return _preference_episode(episode, check)
    if not messages:
        raise ValueError("reasoning_bank_conversation_required")
    if tutor and user_outcome is not None:
        raise ValueError("tutor_assessment_already_bound_to_delivery")
    if user_outcome is not None:
        if user_outcome not in {"success", "failure"}:
            raise ValueError("reasoning_bank_invalid_user_outcome")
        check = {"keep": user_outcome == "success", "reason": "Outcome explicitly labelled by the operator."}
    if check is None:
        raise ValueError("reasoning_bank_no_observed_outcome")
    agent_trace = episode.get("agent_episode_projection_version") == 1 and episode.get("target") == "agent"
    guided_trace = episode.get("guided_answer_projection_version") == 1
    teacher_draft = episode.get("guided_disclosure_projection_version") == 1
    teacher_final = episode.get("guided_final_projection_version") == 1
    teacher_followup = episode.get("guided_teacher_followup_projection_version") == 1
    if (teacher_final or teacher_followup) and user_outcome is not None:
        raise ValueError("final_teacher_assessment_must_be_bound_to_the_recorded_proposal")
    chronological = (tutor or agent_trace or guided_trace or teacher_draft or teacher_final or teacher_followup
                     or episode.get("dialogue_episode_projection_version") == 1)
    thoughts, actions = [], []
    assistant_indexes = [index for index, message in enumerate(messages) if message.get("role") == "assistant"]
    for position, index in enumerate(assistant_indexes):
        message = messages[index]
        if message.get("role") != "assistant":
            continue
        reasoning = message.get("reasoning_content", message.get("reasoning", ""))
        thoughts.append("\n".join(reasoning) if isinstance(reasoning, list) else reasoning or "")
        action = {key: message[key] for key in (("role", "content", "tool_calls", "toolCalls")
                  if chronological else ("role", "content", "tool_calls")) if key in message}
        if chronological:
            end = assistant_indexes[position + 1] if position + 1 < len(assistant_indexes) else len(messages)
            action = {"assistant_action": action, "following_recorded_observations": deepcopy(messages[index + 1:end])}
        actions.append(json.dumps(action, ensure_ascii=False))
    query = (messages[:assistant_indexes[0]] if chronological and assistant_indexes else
             [message for message in messages if message.get("role") != "assistant"])
    if tutor:
        return {"id": episode["id"], "query": json.dumps(query, ensure_ascii=False),
            "think_list": thoughts, "action_list": actions, "status": "success" if check["keep"] else "fail",
            "assessment_source": {"kind": "operator_assessed_tutor_answer", "independently_verified": False,
                                  "scope": "final_answer_only"},
            "feedback": "Operator evidence about the final delivery only. Earlier drafts and review suggestions "
                        "may be wrong.\n" + check["reason"],
            "tutor_projection_version": 1, "tutor_source": deepcopy(episode["tutor_source"])}
    return {"id": episode["id"], "query": json.dumps(query, ensure_ascii=False),
        "think_list": thoughts, "action_list": actions,
        "status": "success" if check["keep"] else "fail",
        "assessment_source": {"kind": ("reviewed_teacher_final_answer" if teacher_final else "user_label" if user_outcome else
                                       "observed_student_followup" if teacher_followup else "reviewed_teacher_disclosure" if teacher_draft else
                                       "program_key_and_tutor" if guided_trace else "recorded_model_autoeval"),
                              "independently_verified": teacher_final and episode["final_assessment"]["kind"] != "human",
                              **({"scope": episode["teacher_followup_assessment_scope"]}
                                 if teacher_followup and "teacher_followup_assessment_scope" in episode else {})},
        "feedback": (("Assessment of the teacher's public answer.\n" if teacher_final else
                     "This is a fallible reviewer observation, not established truth.\n") + check.get("reason", "")),
        **({"guided_final_projection_version": 1, "final_assessment": deepcopy(episode["final_assessment"])} if teacher_final else {}),
        **({"guided_teacher_followup_projection_version": 1, **({"teacher_action_features_version":
            episode["teacher_action_features_version"]} if "teacher_action_features_version" in episode else {})}
           if teacher_followup else {}),
        **({"agent_episode_projection_version": 1, "source_outcome": episode.get("source_outcome", "unknown")}
           if agent_trace else {}),
        **({"guided_answer_projection_version": 1} if guided_trace else {}),
        **({"guided_disclosure_projection_version": 1} if teacher_draft else {})}


class GoogleReasoningBank:
    def __init__(self, repository, bank, experience, inductor, binding):
        self.repository, self.bank, self.experience = repository, bank, experience
        self.inductor, self.binding = inductor, deepcopy(binding)

    @staticmethod
    def observed_outcome(observation):
        """Return the recorded learning label, or None when operator feedback is needed."""
        check = _recorded_verdict(observation.get("episode", observation))
        if check is not None:
            return "success" if check["keep"] else "failure"

    def learn(self, scope, observation, *, parent_id=None, user_outcome=None):
        validate_scope(scope)
        if scope == "review":
            raise ValueError("reasoning_bank_generation_scope_required")
        episode = recorded_episode(observation, user_outcome)
        return self._learn_episodes(scope, [episode], parent_id=parent_id, observation=observation)

    def learn_contrast(self, scope, episodes, *, parent_id=None):
        """Persist one MaTTS proposal from distinct attempts with measured outcomes."""
        validate_scope(scope)
        if scope == "review":
            raise ValueError("reasoning_bank_generation_scope_required")
        if not isinstance(episodes, list) or len(episodes) < 2 or not all(isinstance(e, dict) for e in episodes):
            raise ValueError("reasoning_bank_contrast_requires_same_task_alternatives")
        episodes = deepcopy(episodes)
        ids = [e.get("id") for e in episodes]
        if any(not isinstance(key, str) or not key.strip() for key in ids) or len(set(ids)) != len(ids):
            raise ValueError("reasoning_bank_contrast_requires_distinct_episodes")
        if any(not isinstance(e.get("feedback"), str) or not e["feedback"].strip() for e in episodes):
            raise ValueError("reasoning_bank_contrast_requires_observed_feedback")
        return self._learn_episodes(scope, episodes, parent_id=parent_id)

    def _learn_episodes(self, scope, episodes, *, parent_id, observation=None):
        contrast = observation is None
        episode = episodes[0]
        if any((scope == "preference") != (e.get("preference_episode_projection_version") == 1)
               for e in episodes):
            raise ValueError("reasoning_bank_preference_scope_mismatch")
        if contrast and scope == "preference" and any(e["query"] != episode["query"] for e in episodes):
            raise ValueError("reasoning_bank_contrast_requires_same_task_alternatives")
        parent = self.repository.get_version(parent_id) if parent_id else None
        if parent and no_new_memory(parent.get("text")):
            raise ValueError("reasoning_bank_no_memory_to_adopt")
        if parent and parent["scope"] != scope:
            raise ValueError("experience_evolution_parent_scope_mismatch")
        repository_contrast = contrast and any("agent_episode_projection_version" in e for e in episodes)
        if repository_contrast:
            repository_lesson_activity(scope, episodes, contrast=True)
            if parent:
                repository_lesson_activity(scope, parent.get("episodes", []), contrast=parent.get("mode") == "contrast")
        tutor_profile = episode.get("tutor_source", {}).get("profile_sha256")
        if any("tutor_source" in e for e in episodes):
            if not tutor_profile or any(e.get("tutor_source", {}).get("profile_sha256") != tutor_profile for e in episodes):
                raise ValueError("tutor_experience_profile_mismatch")
        transcription = any("transcription_source" in e for e in episodes)
        if transcription:
            source = episode.get("transcription_source")
            if (scope != "answer" or not contrast or tutor_profile or repository_contrast or not source
                    or any(e.get("transcription_source") != source for e in episodes)):
                raise ValueError("transcription_experience_scope_mismatch")
        if parent and (transcription or any("transcription_source" in e for e in parent["episodes"])):
            raise ValueError("transcription_contrast_requires_independent_readings")
        if tutor_profile and scope != "answer":
            raise ValueError("tutor_experience_requires_answer_scope")
        if parent:
            profiles = {e.get("tutor_source", {}).get("profile_sha256") for e in parent["episodes"]}
            if (tutor_profile or profiles - {None}) and profiles != {tutor_profile}:
                raise ValueError("tutor_experience_parent_profile_mismatch")
        final_teacher = episode.get("guided_final_projection_version") == 1
        teacher_followup = bool(episode.get("guided_teacher_followup_projection_version"))
        if parent and teacher_followup != any(e.get("guided_teacher_followup_projection_version") == 1 for e in parent["episodes"]):
            raise ValueError("disclosure_teacher_experience_parent_role_mismatch")
        if parent and is_final_teacher_edition(parent) != final_teacher:
            raise ValueError("final_teacher_experience_parent_role_mismatch")
        policy = self.inductor.policy_identity
        identity = {"scope": scope, "binding": self.binding, "parent_id": parent_id}
        if contrast:
            identity.update(mode="contrast", episodes=episodes, parent_sha256=parent["sha256"] if parent else None)
            if transcription:
                identity["contrast_evidence"] = {"version": 1, "sha256": digest(TRANSCRIPTION_LESSON)}
            if repository_contrast:
                guidance = AUTHOR_PRACTICE
                if all(e["status"] == episode["status"] for e in episodes):
                    guidance += " " + CONTRAST_EVIDENCE
                identity["contrast_evidence"] = {"version": CONTRAST_EVIDENCE_VERSION, "sha256": digest(guidance)}
        else:
            identity["episode"] = episode
        if policy:
            identity["memory_policy"] = policy
        if (not contrast and policy and policy["version"] == "1.2.0"
                and episode["assessment_source"]["kind"] == "recorded_model_autoeval"):
            verdict = _recorded_verdict(observation.get("episode", observation))
            if verdict_only(verdict.get("reason", "")):
                identity["skip_reason"] = "verdict_without_evidence"
        source_hash = digest(identity)
        source_receipt = {"observation_sha256": digest(episodes if contrast else observation)}
        if contrast:
            source_receipt.update(episode_ids=[e["id"] for e in episodes], source_sha256=source_hash)
            if "contrast_evidence" in identity:
                source_receipt["contrast_evidence"] = identity["contrast_evidence"]
        receipt = self.repository.root / "official-editions" / (source_hash + ".json")
        receipt.parent.mkdir(exist_ok=True)
        with FileLock(str(receipt) + ".lock"):
            if receipt.exists():
                saved = json.loads(receipt.read_text("utf-8"))
                if saved.get("source_sha256") != source_hash:
                    raise ValueError("reasoning_bank_learning_receipt_changed")
                if saved.get("status") == "no_update":
                    body = {key: value for key, value in saved.items() if key != "result_sha256"}
                    if saved.get("result_sha256") != digest(body):
                        raise ValueError("reasoning_bank_learning_receipt_changed")
                    return saved
                original = self.repository.get_version(saved["edition_id"])
                if contrast and original.get("source_receipt") != source_receipt:
                    raise ValueError("reasoning_bank_learning_receipt_changed")
                if policy and no_new_memory(original["text"]):
                    # Older builds persisted fenced no-change replies as editions. Preserve the original
                    # evidence, and replay its meaning without another inference or modifying that edition.
                    outcome = {"status": "no_update", "scope": scope, "parent_id": parent_id,
                        "source_receipt": original["source_receipt"], "source_sha256": source_hash,
                        "previous_edition_id": original["id"], "memory_policy": policy,
                        "upstream_result": original["upstream_result"], "model_request_receipt":
                            [{**call, "reused": True} for call in original["model_request_receipt"]]}
                    return {**outcome, "result_sha256": digest(outcome)}
                return original
            if "skip_reason" in identity:
                outcome = {"status": "no_update", "scope": scope, "parent_id": parent_id,
                    "source_receipt": source_receipt,
                    "source_sha256": source_hash, "memory_policy": policy, "reason": identity["skip_reason"],
                    "model_request_receipt": [], "upstream_result": None}
                outcome["result_sha256"] = digest(outcome)
                atomic_json(receipt, outcome)
                return outcome
            generation_scope = FINAL_TEACHER_ROLE if final_teacher else "disclosure_teacher" if teacher_followup else scope
            context = ({"generation_scope": generation_scope, "current_memory": parent["text"] if parent else ""}
                       if policy or contrast else {})
            if repository_contrast:
                context.update(generation_scope="repository_author", evidence_note=guidance)
            if transcription:
                context.update(generation_scope="academic_transcription", evidence_note=TRANSCRIPTION_LESSON)
            result = (self.inductor.contrast(episodes, **context) if contrast
                      else self.inductor.induce(episode, **context))
            raw_items = result["memory"]["memory_items"]
            # Google's scaling main stores one Markdown response, unlike the single main's list.
            if contrast:
                if not isinstance(raw_items, str):
                    raise ValueError("reasoning_bank_induction_output_invalid")
                raw_items = [raw_items]
            if (policy or contrast) and no_new_memory("\n\n".join(raw_items)):
                outcome = {"status": "no_update", "scope": scope, "parent_id": parent_id,
                    "source_receipt": source_receipt,
                    "source_sha256": source_hash, "memory_policy": policy,
                    "upstream_result": result, "model_request_receipt": result["model_calls"]}
                if contrast:
                    outcome.update(mode="contrast", episodes=episodes)
                outcome["result_sha256"] = digest(outcome)
                atomic_json(receipt, outcome)
                return outcome
            items = (_complete_memory_items(raw_items) if policy or contrast else [text for text in raw_items if text.strip()])
            text = validate_experience_text("\n\n".join(items))
            context_assignment = ({"dialogue_context_assignment_version": 1,
                "dialogue_context_assignments": _dialogue_context_assignments(items)}
                if policy and policy["version"] in ("1.1.0", "1.2.0") else {})
            edition = self.repository.save({"format_version": FORMAT_VERSION, "scope": scope,
                "status": "candidate", "label": "Google ReasoningBank", "parent_id": parent_id,
                "base_text": context.get("current_memory", ""), "text": text,
                "summary": "Generalized upstream memory induction" if policy else "Original upstream memory induction",
                "rules": [], "episodes": episodes, "source_receipt": source_receipt,
                "instruction": "", "quality": "upstream_model_proposed_not_verified",
                "upstream_memory_items": items, "upstream": result["upstream"],
                "model_request_receipt": result["model_calls"], "upstream_result": result,
                **({"mode": "contrast"} if contrast else {}),
                **context_assignment})
            atomic_json(receipt, {"edition_id": edition["id"], "source_sha256": source_hash})
            return edition

    def active(self):
        path = self.repository.root / "reasoning-bank-active.json"
        return json.loads(path.read_text("utf-8")) if path.exists() else {"scopes": {}, "history": []}

    def activate(self, scope, edition_id):
        validate_scope(scope)
        if scope == "review" and edition_id is not None:
            raise ValueError("reasoning_bank_generation_scope_required")
        path = self.repository.root / "reasoning-bank-active.json"
        if edition_id:
            edition = self.repository.get_version(edition_id)
            if edition.get("mode") == "contrast" and any(
                    "tutor_source" in e or "transcription_source" in e for e in edition["episodes"]):
                raise ValueError("select_profile_specific_memory_for_local_trial")
            if no_new_memory(edition.get("text")):
                raise ValueError("reasoning_bank_no_memory_to_adopt")
            if edition["scope"] != scope:
                raise ValueError("experience_evolution_parent_scope_mismatch")
            indexed = self.bank.index_edition(edition_id)
            if indexed["status"] != "indexed":
                return indexed
        with FileLock(str(path) + ".lock"):
            state = self.active()
            previous = state["scopes"].get(scope)
            if edition_id:
                state["scopes"][scope] = edition_id
            else:
                state["scopes"].pop(scope, None)
            state["history"].append({"scope": scope, "previous": previous, "selected": edition_id,
                "at": datetime.now(timezone.utc).isoformat()})
            atomic_json(path, state)
        return {"status": "active" if edition_id else "disabled", "scope": scope, "edition_id": edition_id}

    def freeze(self, config, task_text, *, excluded_scopes=(), context_types=None):
        excluded = {validate_scope(scope) for scope in excluded_scopes}
        active = {scope: identifier for scope, identifier in self.active()["scopes"].items()
                  if scope != "review" and scope not in excluded}
        context_filter = {"context_types": context_types} if context_types is not None else {}
        return self.bank.freeze(config, {scope: task_text for scope in active},
            edition_ids=list(active.values()), **context_filter) if active else None
