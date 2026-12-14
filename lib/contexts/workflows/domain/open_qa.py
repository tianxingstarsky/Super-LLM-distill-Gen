"""An open conversation may carry operator-confirmed facts, never a scripted answer."""
from copy import deepcopy
from hashlib import sha256

from lib.domain.workflow_qa_director import qa_director_applicable
from lib.domain.workflow_quality import text_issue
from lib.prompts.open_qa import OPEN_QA_VERSION, open_qa_system


def checked_facts(facts):
    if not isinstance(facts, str) or len(facts) > 20000 or text_issue(facts):
        raise ValueError("invalid_open_qa_facts")
    return facts.strip()


def freeze_open_qa(facts, *, targets, brief, has_sources, human, repair, parents):
    """A reanswer may only reuse the original scope. Never mix profiles across jobs."""
    if repair:
        scopes = [parent.get("open_qa") for parent in parents]
        scope = scopes[0] if scopes else None
        if facts or any(other != scope for other in scopes):
            raise ValueError("open_qa_repair_scope_mismatch")
        return deepcopy(scope)
    if facts is None or facts == "":
        return None
    if has_sources or human or not brief.strip() or not qa_director_applicable(targets):
        raise ValueError("open_qa_requires_open_dialogue")
    return {"version": OPEN_QA_VERSION, "facts": checked_facts(facts)}


def fact_receipt(profile):
    return {"version": profile["version"],
            "sha256": sha256(profile["facts"].encode("utf-8")).hexdigest()}


def apply_open_qa(profile, role, messages, *, followup=False, submission=None):
    """Only the assigned role receives the facts, outside the learner's transcript."""
    if not profile or not role:
        return messages
    if not messages or messages[0]["role"] != "system":
        raise ValueError("missing_open_qa_system")
    context = open_qa_system(profile["facts"], role, version=profile["version"], workflow=True,
                             followup=followup, submission=submission)
    return [{**messages[0], "content": messages[0]["content"] + "\n\n" + context}, *messages[1:]]
