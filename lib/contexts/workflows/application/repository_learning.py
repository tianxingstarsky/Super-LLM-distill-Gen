"""Project repair behaviour into an isolated ReasoningBank library, never into training samples."""

import json

from lib.prompts.cli_repository import LESSON_QUERY

from ..domain.dialogue import dialogue_digest


def propose_repository_lesson(bank, attempts, *, outcome, evidence, parent_id=None):
    """Bind an explicit observed assessment to a chronological, code-free projection."""
    if not attempts or outcome not in {"success", "failure"} or not evidence.strip():
        raise ValueError("repository_lesson_requires_assessment")
    identity = dialogue_digest([attempts, outcome, evidence])
    messages = [{"role": "user", "content": LESSON_QUERY}]
    for i, attempt in enumerate(attempts, 1):
        messages.append({"role": "assistant", "content": json.dumps({
            "attempt": i, **{k: attempt[k] for k in ("actions", "submitted", "tested_latest", "changed_files")}
        }, ensure_ascii=False)})
    messages.append({"role": "user", "content": "Recorded assessment of the repair attempts: " + evidence})
    observation = {
        "id": identity,
        "agent_episode_projection_version": 1,
        "target": "agent",
        "source_outcome": outcome,
        "messages": messages,
        "review_observation": {"verdict": {"keep": outcome == "success", "reason": evidence}},
    }
    return bank.learn("reasoning", observation, parent_id=parent_id)


def select_repository_lessons(library, selections):
    """Load chosen items from verified editions. Do not pass assessment wording to a new author."""
    selected = []
    seen = set()
    for selector in selections:
        identifier, _, numbers = selector.partition(":")
        edition = library.get_version(identifier)
        episode, = edition["episodes"]
        if (edition["scope"] != "reasoning" or episode.get("agent_episode_projection_version") != 1
                or json.loads(episode["query"]) != [{"role": "user", "content": LESSON_QUERY}]):
            raise ValueError("repository_lesson_scope_mismatch")
        items = edition["upstream_memory_items"]
        indices = [int(v) for v in numbers.split(",")]
        for n in indices:
            if not 1 <= n <= len(items) or (identifier, n) in seen:
                raise ValueError("invalid_repository_lesson_item")
            seen.add((identifier, n))
        facts = []
        for action in episode["action_list"]:
            attempt = json.loads(json.loads(action)["assistant_action"]["content"])
            turns = attempt["actions"]
            first = next((i for i, calls in enumerate(turns, 1)
                          if any(call["action"] == "edit" for call in calls)), None)
            facts.append(f"{len(turns)} turns, first edit attempt {first}, "
                         f"latest tested={attempt['tested_latest']}, submitted={attempt['submitted']}")
        selected.append(dict(edition_id=identifier, sha256=edition["sha256"], items=indices,
                             activity=". ".join(facts) + ". Overall outcome: " + episode["status"],
                             text="\n\n".join(items[n - 1] for n in indices)))
    return selected
