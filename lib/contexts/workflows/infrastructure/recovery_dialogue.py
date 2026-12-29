"""Verify a recovered conversation against its frozen messages and simulated user receipts."""
from ..domain.reading_session import END_DIALOGUE, participant_history
from .production_storage import _digest


def verified_dialogue_continuation(before, after, checkpoints):
    """An interrupted response may finish and acquire new, receipted follow-ups."""

    def fixed(messages):
        return [m for m in messages if m["role"] != "assistant"]

    try:
        old, new = before["messages"], after["messages"]
        if len(old) == len(new):
            return fixed(old) == fixed(new)
        if len(new) < len(old) or before.get("dialogue_end_reason") != "generation_failed":
            return False
        # Only the failed answer and its continuation are open. Check the
        # earlier transcript both before review and at publication.
        draft = after["reviewed_first_draft"]["record"]
        messages = draft["messages"]
        turn, prefix = before["failed_turn"], before["generated_prefix"]
        if (type(turn) is not int or turn < 2 or not prefix or prefix[-1]["role"] != "assistant"
                or sum(m["role"] == "assistant" for m in prefix) != turn - 1
                or old[:len(prefix)] != prefix or old[-1]["role"] != "assistant"
                or [m["role"] for m in old[len(prefix):] if m["role"] != "system"] != ["user", "assistant"]
                or messages[:len(old) - 1] != old[:-1] or new[:len(old) - 1] != old[:-1]
                or messages[len(old) - 1]["role"] != "assistant" or new[len(old) - 1]["role"] != "assistant"
                or len(messages) != len(new) or fixed(messages) != fixed(new)):
            return False
        original, current = before["sft_followup"], after["sft_followup"]
        prior, calls = original["user_simulation"], current["user_simulation"]
        if (len(prior) != turn - 1 or calls[:len(prior)] != prior
                or {**original, "user_simulation": calls} != current or draft["sft_followup"] != current):
            return False
        users = [i for i, message in enumerate(messages) if message["role"] == "user"][1:]
        if (len(users) <= len(prior) or len(users) + 1 != sum(m["role"] == "assistant" for m in messages)
                or original["opening_sha256"] != _digest(messages[:users[0]])
                or prior[0]["role"] not in ("question", "generation")):
            return False
        if after.get("dialogue_end_reason") == "natural_completion":
            users.append(len(messages))
        if len(calls) != len(users):
            return False
        for number, (index, receipt) in enumerate(zip(users, calls), 2):
            call = receipt["call"]
            utterance = receipt["utterance"]
            if index == len(messages):
                if utterance.strip() != END_DIALOGUE:
                    return False
            elif utterance != messages[index]["content"]:
                return False
            if (receipt["turn"] != number or receipt["role"] != prior[0]["role"] or call["stage"] != "multiturn"
                    or receipt["history_sha256"] != _digest(participant_history(messages[:index]))):
                return False
            found, saved = checkpoints.get(call["stage"], call["sha256"])
            if not found or saved["response_details"]["checkpoint"] != call or saved["data"]["answer"] != utterance:
                return False
        return True
    except (AttributeError, KeyError, TypeError, IndexError):
        return False
