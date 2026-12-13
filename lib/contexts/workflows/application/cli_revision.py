"""Keep voluntary code revisions separate from model history and release decisions."""
from hashlib import sha256

from ..domain.cli_exercises import EXERCISES
from ..domain.dialogue import dialogue_digest
from ..domain.maintenance_metrics import measure_change
from .measure_cli_maintenance import completed


def revision_parent(comparison, arm, stages):
    """Select only the public inputs and final deliverable of a completed pair."""
    task = comparison["task"]
    module = EXERCISES[task]["module"]
    result = comparison["arms"][arm]
    if not result["functional_pass"] or not result["original_regression"]["checks_passed"]:
        raise ValueError("maintenance_trial_incomplete")
    source = EXERCISES[task]["files"][module]
    goals = []
    for name in ("author", "handover"):
        report, trace = stages[name]
        messages = trace["messages"]
        digest = sha256(report["final_source"].encode()).hexdigest()
        if (not completed(report) or report["task"] != task or report["module"] != module
                or report["initial_source"] != source or digest != report["source_sha256"]
                or digest != result[name]["source_sha256"] or messages[0]["role"] != "user"
                or messages[-1]["role"] != "assistant" or not messages[-1].get("content")
                or sum(m["role"] == "user" for m in messages) != 1):
            raise ValueError("maintenance_trial_mismatch")
        goals.append(messages[0]["content"])
        source = report["final_source"]
    return {"version": 1, "task": task, "arm": arm, "module": module, "goals": goals,
            "source": source, "answer": messages[-1]["content"], "source_sha256": digest}


def revision_binding(parent):
    return {"contract": "module-revision/1", "task": parent["task"], "arm": parent["arm"],
            "source_sha256": parent["source_sha256"], "parent_digest": dialogue_digest(parent)}


def approved_example(parent, source, answer, review, *, target):
    """An explicit user selection is required. Never teach a held-out task to its own author."""
    if (review["binding"] != revision_binding(parent)
            or sha256(source.encode()).hexdigest() != review["source_sha256"]
            or sha256(answer.encode()).hexdigest() != review["answer_sha256"]):
        raise ValueError("revised_example_mismatch")
    if parent["task"] == target:
        raise ValueError("cannot_teach_same_project")
    if not review["functional_pass"] or not review["workload_confirmed"]:
        raise ValueError("unverified_example")
    return {"goals": parent["goals"], "before": parent["source"], "after": source,
            "answer": answer, "revision_digest": dialogue_digest(review)}


def evaluate_revision(parent, source, answer, *, check, style):
    if not answer.strip() or (source == parent["source"] and answer == parent["answer"]):
        raise ValueError("empty_or_unchanged_revision")
    return measure_delivery(parent, source, answer, check=check, style=style)


def measure_delivery(parent, source, answer, *, check, style):
    """Use identical checks on the unchanged candidate and on any later replacement."""
    original, extension = check(source)
    profile = original.get("profile", {}).get("measurement")
    compatible = bool(original["checks_passed"] and extension["checks_passed"])
    return {
        "binding": revision_binding(parent), "source_sha256": sha256(source.encode()).hexdigest(),
        "answer_sha256": sha256(answer.encode()).hexdigest(),
        "original": original, "extension": extension, "functional_pass": compatible,
        "workload_confirmed": bool(profile and profile["output_matches"]),
        "semantic_status": "not_assessed", "adopted": False,
        "style": style(source), "change": measure_change(parent["source"], source),
    }
