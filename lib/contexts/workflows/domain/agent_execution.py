"""Count actions independently of dialogue depth and model billing."""

MAX_AGENT_CALLS = 256


def valid_agent_call_limit(value):
    return type(value) is int and 1 <= value <= MAX_AGENT_CALLS


def trajectory_counts(messages):
    """Count the current task only. A parallel call is one turn and several actions."""
    user_turns = assistant_turns = tool_calls = tool_results = 0
    for message in messages:
        role = message["role"]
        if role == "user":
            user_turns += 1
        elif role == "assistant":
            assistant_turns += 1
            tool_calls += len(message.get("tool_calls", message.get("toolCalls")) or ())
        elif role == "tool":
            tool_results += 1
    return dict(user_turns=user_turns, assistant_turns=assistant_turns,
                tool_calls=tool_calls, tool_results=tool_results)
