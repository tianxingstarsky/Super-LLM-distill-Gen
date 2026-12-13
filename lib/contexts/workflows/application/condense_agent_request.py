"""Turn the user's goals into a new, unapproved request. Never transform historical evidence into actions."""
from ..domain.agent_trajectory_optimization import recorded_agent_issue
from ..domain.dialogue import dialogue_digest


def condense_agent_request(sample, *, turns=None, compose):
    """Limit the author to selected user text, before any model request is made."""
    if not isinstance(sample, dict):
        raise ValueError("expected_agent_conversation")
    issue = recorded_agent_issue(sample)
    if issue:
        raise ValueError(issue)
    messages = sample["messages"]
    indexes = [i for i, message in enumerate(messages) if message["role"] == "user"]
    if turns is not None and not 1 <= turns <= len(indexes):
        raise ValueError("invalid_user_turn_count")
    selected = indexes[:turns]
    utterances = [messages[i]["content"] for i in selected]
    rewrite = len(utterances) > 1
    request = compose(utterances) if rewrite else utterances[0]
    if not isinstance(request, str) or not request.strip():
        raise ValueError("missing_agent_request")
    return {
        "status": "proposal", "grants_authority": False,
        "source_sha256": dialogue_digest(sample),
        "user_message_indexes": selected, "withheld_user_indexes": indexes[len(selected):],
        "method": "condensed" if rewrite else "verbatim",
        "request": request,
    }
