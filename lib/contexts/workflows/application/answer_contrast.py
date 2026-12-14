"""Compare native SFT deliveries under one unchanged question and evidence boundary."""
from ..domain.dialogue import dialogue_digest
from ..domain.generation import learner_prompt
from ..domain.reasoning_bank import verdict_only


def learn_answer_contrast(bank, observations):
    episodes = []
    for row, decision in observations:
        outcome, evidence = decision.get("outcome"), decision.get("evidence")
        if outcome not in ("success", "failure") or not isinstance(evidence, str) or verdict_only(evidence):
            raise ValueError("Each answer requires an explicit outcome and concrete evidence")
        contract, messages = row["qa_contract"], row["messages"]
        question = learner_prompt(contract)
        goal = contract.get("learning_goal")
        if (goal not in ("document_reading", "knowledge_application")
                or not messages or messages[-1].get("role") != "assistant"
                or [m.get("content") for m in messages if m.get("role") == "user"] != [question]
                or sum(m.get("role") == "assistant" for m in messages) != 1):
            raise ValueError("Expected a single directed SFT question and its answer")
        answer, reasoning = row["answer"], row["reasoning"]
        native = row["native_generation"]
        if (not isinstance(answer, str) or not answer.strip() or not isinstance(reasoning, list)
                or len(reasoning) != 1 or not isinstance(reasoning[0], str) or not reasoning[0].strip()
                or messages[-1].get("content") != answer or messages[-1].get("reasoning_content") != reasoning[0]
                or native["content_sha256"] != dialogue_digest([reasoning[0], answer])):
            raise ValueError("The native answer or rationale changed")
        # Bind the full evidence privately. Only the learner-visible question goes to the inducer.
        source = row["source_context"]["text"]
        if not source or not contract["evidence_quotes"] or any(q not in source for q in contract["evidence_quotes"]):
            raise ValueError("Expected source-bound evidence")
        task = dialogue_digest([contract, row["source_id"], source, messages[:-1]])
        episodes.append({"id": native["content_sha256"], "query": question,
                         "qa_source": {"goal": goal, "task_sha256": task, "record_sha256": decision["sha256"]},
                         "think_list": [""], "action_list": [answer],
                         "status": "success" if outcome == "success" else "fail",
                         "assessment_source": {"kind": "operator_delivery_comparison", "scope": "answer_only"},
                         "feedback": evidence.strip()})
    if (len({e["qa_source"]["task_sha256"] for e in episodes}) != 1
            or {e["status"] for e in episodes} != {"success", "fail"}
            or len({e["action_list"][0] for e in episodes}) != len(episodes)):
        raise ValueError("Compare distinct successful and failed answers with identical question, evidence and scope")
    return bank.learn_contrast("answer", episodes)
