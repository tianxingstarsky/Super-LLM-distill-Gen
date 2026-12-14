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


def repository_lesson_activity(scope, episodes, *, contrast=False):
    """Only the repair protocol may supply a parent or a practice example."""
    version = 2 if contrast else 1
    if (scope != "reasoning" or not episodes
            or any(episode.get("agent_episode_projection_version") != version
                   or not isinstance(episode.get("query"), str)
                   or json.loads(episode["query"]) != [{"role": "user", "content": LESSON_QUERY}]
                   for episode in episodes)):
        raise ValueError("repository_lesson_scope_mismatch")
    facts = []
    if contrast:
        task = episodes[0].get("task_sha256")
        if not task or any(episode.get("task_sha256") != task for episode in episodes):
            raise ValueError("repository_lesson_different_issues")
        for episode in episodes:
            activity = episode.get("activity")
            if not isinstance(activity, dict) or "first_edit" not in activity:
                raise ValueError("repository_lesson_invalid_activity")
            turns, first = activity.get("turns"), activity["first_edit"]
            tested, submitted = activity.get("tested_latest"), activity.get("submitted")
            if (type(turns) is not int or turns < 1
                    or first is not None and (type(first) is not int or not 1 <= first <= turns)
                    or type(tested) is not bool or type(submitted) is not bool
                    or episode.get("status") not in ("success", "fail")):
                raise ValueError("repository_lesson_invalid_activity")
            facts.append(f"{episode['status']}: {turns} turns, first edit attempt {first}, "
                         f"latest tested={tested}, submitted={submitted}")
        return ". ".join(facts)

    episode, = episodes
    for action in episode["action_list"]:
        attempt = json.loads(json.loads(action)["assistant_action"]["content"])
        turns = attempt["actions"]
        first = next((i for i, calls in enumerate(turns, 1)
                      if any(call["action"] == "edit" for call in calls)), None)
        facts.append(f"{len(turns)} turns, first edit attempt {first}, "
                     f"latest tested={attempt['tested_latest']}, submitted={attempt['submitted']}")
    return ". ".join(facts) + ". Overall outcome: " + episode["status"]


def select_repository_lessons(library, selections):
    """Load chosen items from verified editions. Do not pass assessment wording to a new author."""
    selected = []
    seen = set()
    for selector in selections:
        identifier, _, numbers = selector.partition(":")
        edition = library.get_version(identifier)
        activity = repository_lesson_activity(edition["scope"], edition.get("episodes", []),
                                              contrast=edition.get("mode") == "contrast")
        items = edition["upstream_memory_items"]
        indices = [int(v) for v in numbers.split(",")]
        for n in indices:
            if not 1 <= n <= len(items) or (identifier, n) in seen:
                raise ValueError("invalid_repository_lesson_item")
            seen.add((identifier, n))
        selected.append(dict(edition_id=identifier, sha256=edition["sha256"], items=indices,
                             activity=activity, text="\n\n".join(items[n - 1] for n in indices)))
    return selected
