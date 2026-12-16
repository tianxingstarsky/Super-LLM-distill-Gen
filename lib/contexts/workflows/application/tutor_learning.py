"""Keep reviewer calibration separate from independently assessed author memory."""
import json

from lib.prompts.workflow_tutor_evidence import CALIBRATE, CRITIC_DISTILL, CRITIC_FEEDBACK, DISTILL, REFINE_NOTE
from ..domain.reasoning_bank import verdict_only


def coach_reviewer(dialogue, rounds, *, prior=None, feedback=None):
    """Revisit disagreements together, then carry only the transferable note across sessions."""
    messages = [{"role": "system", "content": CALIBRATE}]
    if prior:
        messages.extend([{"role": "user", "content": DISTILL}, {"role": "assistant", "content": prior}])
    critic_feedback = False
    for index, exercises in enumerate([*rounds, None], 1):
        if exercises is None:
            prompt = REFINE_NOTE + "\n\n" + feedback if feedback else DISTILL
            if critic_feedback:
                prompt += "\n\n" + CRITIC_DISTILL
        else:
            prompt = json.dumps([dict(solution=row["draft"], problem=row["question"],
                                      archived_reviews=row["reviews"], finding=row["kind"],
                                      mentor_evidence=row["evidence"]) for row in exercises],
                                ensure_ascii=False)
            if any(row["kind"] == "review_error" for row in exercises):
                prompt = CRITIC_FEEDBACK + "\n\n" + prompt
                critic_feedback = True
        messages.append({"role": "user", "content": prompt})
        turn = dialogue.submit(index, "review_coach", list(messages), [])
        message = turn["message"]
        text = message.get("content")
        if (turn["finish_reason"] != "stop" or message.get("tool_calls")
                or not isinstance(text, str) or not text.strip()):
            raise ValueError("Incomplete reviewer coaching turn")
        messages.append({"role": "assistant", "content": text})
    return messages[-1]["content"]


def revision_observation(form, scores, case_id):
    """Attach independent findings to each actual draft, never to the reviewer's score."""
    for case, score in zip(form["cases"], scores["cases"]):
        if case["case_id"] != case_id:
            continue
        drafts = case["drafts"]
        if (score["change"] in ("pending", "no_revision") or "pending" in score["edits"]
                or not drafts[-1]["draft_call"] or drafts[0]["answer_sha256"] == drafts[-1]["answer_sha256"]):
            raise ValueError("A changed answer with independent evidence for every draft is required")
        evidence = [f'Initial to final: {score["change"]}.']
        for n, row in enumerate(drafts, 1):
            evidence.append(f'Draft {n} ({row["outcome"]}): {row["evidence"].strip()}')
        return dict(manifest_sha256=form["manifest_sha256"], answer_sha256=drafts[-1]["answer_sha256"],
                    outcome=drafts[-1]["outcome"], evidence="\n".join(evidence))
    raise ValueError("Unknown tutor exercise")


def propose_tutor_memory(bank, delivery, *, manifest_sha256, answer_sha256, outcome, evidence, parent_id=None):
    if delivery["manifest_sha256"] != manifest_sha256 or delivery["answer_sha256"] != answer_sha256:
        raise ValueError("The selected tutor batch or final answer changed")
    observation = _observation(delivery, outcome, evidence)
    return bank.learn("answer", observation, parent_id=parent_id)


def _observation(delivery, outcome, evidence):
    if outcome not in ("success", "failure") or not isinstance(evidence, str) or verdict_only(evidence):
        raise ValueError("Confirm success or failure and provide evidence about the final answer")
    source = {key: delivery[key] for key in ("case_id", "manifest_sha256", "answer_sha256", "task",
              "task_version", "profile_sha256", "model", "receipts", "review_status", "case_sha256",
              "delivery_kind") if key in delivery}
    return {"id": source["manifest_sha256"] + ":" + source["case_id"], "tutor_projection_version": 1,
        "tutor_source": source, "messages": delivery["messages"],
        "review_observation": {"verdict": {"keep": outcome == "success", "reason": evidence.strip()}}}


def tutor_assessments(deliveries):
    """Expose the actual deliveries and their receipt identities, never model-suggested labels."""
    if (len(deliveries) < 2
            or len({(d["profile_sha256"], d["case_sha256"]) for d in deliveries}) != 1):
        raise ValueError("Compare the same exercise and task profile in at least two teacher runs")
    if len({d["answer"].strip() for d in deliveries}) != len(deliveries):
        raise ValueError("Choose distinct teacher deliveries")
    return {"version": "tutor-matts/1", "attempts": [
        {**{k: v for k, v in delivery.items() if k != "messages"}, "outcome": "", "evidence": ""}
        for delivery in deliveries]}


def propose_tutor_contrast(bank, deliveries, assessments, *, project, parent_id=None):
    """Require a demonstrated difference in outcome before paying for a cross-attempt proposal."""
    expected = tutor_assessments(deliveries)
    attempts = assessments.get("attempts") if isinstance(assessments, dict) else None
    if (not isinstance(attempts, list) or not all(isinstance(row, dict) for row in attempts)
            or {**assessments, "attempts": [dict(row, outcome="", evidence="") for row in attempts]} != expected):
        raise ValueError("A teacher delivery, exercise or receipt changed since inspection")
    episodes = []
    for delivery, row in zip(deliveries, attempts):
        observation = _observation(delivery, row.get("outcome"), row.get("evidence"))
        if row["evidence"].strip().casefold().rstrip(".。！!") in {
                "success", "failure", "成功", "失败", "pass a", "revise_teacher a", "review_passed"}:
            raise ValueError("Provide evidence beyond a decision label")
        episodes.append(project(observation))
    if {row["outcome"] for row in attempts} != {"success", "failure"}:
        raise ValueError("Confirm both a success and a failure for the exercise")
    return bank.learn_contrast("answer", episodes, parent_id=parent_id)


def select_tutor_memory(edition, item):
    """Opt into one candidate for a local trial, without activating the whole edition."""
    entries = edition.get("upstream_memory_items", [])
    sources = [e.get("tutor_source") for e in edition.get("episodes", [])]
    contrast = edition.get("mode") == "contrast"
    if (edition.get("scope") != "answer" or not sources or (len(sources) > 1) != contrast
            or any(not isinstance(source, dict) or not source.get("profile_sha256") for source in sources)
            or len({source["profile_sha256"] for source in sources}) != 1
            or contrast and (not sources[0].get("case_sha256")
                             or len({source.get("case_sha256") for source in sources}) != 1)
            or type(item) is not int or not 1 <= item <= len(entries)):
        raise ValueError("Select a teacher memory and an existing item number starting at one")
    return {"edition_id": edition["id"], "edition_sha256": edition["sha256"], "item": item,
            "profile_sha256": sources[0]["profile_sha256"], "text": entries[item - 1]}
