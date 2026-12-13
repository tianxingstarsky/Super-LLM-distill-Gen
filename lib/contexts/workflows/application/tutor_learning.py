"""Only an explicit assessment of a replayed author delivery may seed a memory proposal."""
from ..domain.reasoning_bank import verdict_only


def propose_tutor_memory(bank, delivery, *, manifest_sha256, answer_sha256, outcome, evidence, parent_id=None):
    if delivery["manifest_sha256"] != manifest_sha256 or delivery["answer_sha256"] != answer_sha256:
        raise ValueError("The selected tutor batch or final answer changed")
    if outcome not in ("success", "failure") or not isinstance(evidence, str) or verdict_only(evidence):
        raise ValueError("Confirm success or failure and provide evidence about the final answer")
    source = {key: delivery[key] for key in ("case_id", "manifest_sha256", "answer_sha256", "task",
              "task_version", "profile_sha256", "model", "receipts", "review_status")}
    observation = {"id": manifest_sha256 + ":" + source["case_id"], "tutor_projection_version": 1,
        "tutor_source": source, "messages": delivery["messages"],
        "review_observation": {"verdict": {"keep": outcome == "success", "reason": evidence.strip()}}}
    return bank.learn("answer", observation, parent_id=parent_id)


def select_tutor_memory(edition, item):
    """Opt into one candidate for a local trial, without activating the whole edition."""
    entries = edition.get("upstream_memory_items", [])
    sources = [e.get("tutor_source") for e in edition.get("episodes", [])]
    if (edition.get("scope") != "answer" or len(sources) != 1 or not sources[0]
            or type(item) is not int or not 1 <= item <= len(entries)):
        raise ValueError("Select a teacher memory and an existing item number starting at one")
    return {"edition_id": edition["id"], "edition_sha256": edition["sha256"], "item": item,
            "profile_sha256": sources[0]["profile_sha256"], "text": entries[item - 1]}
