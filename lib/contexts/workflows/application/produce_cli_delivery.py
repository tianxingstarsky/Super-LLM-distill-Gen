"""Automatic delivery keeps submitted work, independent checks and publication separate."""

from hashlib import sha256
from functools import partial

from lib.domain.training_surface import training_record_surface_issue
from ..domain.agent_trajectory_optimization import recorded_agent_issue
from ..domain.cli_delivery import MAX_PEAK_BYTES, delivery_issues, signature_issues, style_issues
from ..domain.cli_exercises import EXERCISES
from ..domain.dialogue import dialogue_digest
from ..domain.targets import training_record


def recorded_candidate(row):
    """Extract a submitted Python answer, never an operation from a recorded shell."""
    if not isinstance(row.get("probe"), dict):
        raise ValueError("missing_verifiable_cases")
    if "messages" in row:
        issue = recorded_agent_issue(row)
        if issue:
            raise ValueError(issue)
        goals = [m["content"] for m in row["messages"] if m["role"] == "user"]
        note = row["messages"][-1]["content"]
        # Preserve uncertainty. A fenced snippet must unambiguously identify the actual module.
        chunks = note.split("```")
        if len(chunks) != 3:
            raise ValueError("ambiguous_python_submission")
        language, _, source = chunks[1].strip().partition("\n")
        if language.strip().lower() not in ("python", "py") or not source.strip():
            raise ValueError("expected_python_submission")
        note = (chunks[0].strip() + "\n" + chunks[2].strip()).strip()
    else:
        goals = [row.get("request")]
        source, note = row.get("source"), row.get("answer", "")
    if not all(isinstance(t, str) and t.strip() for t in [*goals, source]) or not isinstance(note, str):
        raise ValueError("incomplete_python_submission")
    if len(source.encode()) > 16384 or sum(len(s) for s in [*goals, note]) > 65536:
        raise ValueError("oversize_python_submission")
    return dict(goals=goals, source=source, answer=note, probe=row["probe"])


def training_question(parent):
    if "probe" in parent:
        return "\n".join(parent["goals"])
    project = EXERCISES[parent["task"]]
    return "\n\n".join(
        part
        for part in (
            *parent["goals"],
            project.get("contract") or project.get("input_contract"),
            parent["module"] + "\n" + fenced(project["files"][parent["module"]]),
        )
        if part
    )


def fenced(source, language="python"):
    fence = "```"
    while fence in source:
        fence += "`"
    return f"{fence}{language}\n{source.rstrip()}\n{fence}"


def inspect_delivery(parent, source, checks):
    """Give the reviewer public evidence. Never send held-out inputs or expected outputs."""
    if "probe" in parent:
        tests = checks["probe"]
        issues = style_issues(checks["style"]) + signature_issues(parent["source"], source)
        if tests["source_sha256"] != sha256(source.encode()).hexdigest():
            issues.append("verification_mismatch")
        if not tests["passed"]:
            issues.append("functional_checks")
        evidence = {
            "entry": parent["probe"]["function"],
            "public_cases": parent["probe"]["public"],
            "public": tests["public"],
            "peak_bytes": tests.get("peak_bytes"),
        }
    else:
        issues = delivery_issues(parent["task"], parent["source"], source, checks)
        comparison = checks["comparison"]
        if (
            comparison["exit_code"]
            or comparison["truncated"]
            or comparison["stderr"].strip()
            or comparison["after_sha256"] != checks["source_sha256"]
        ):
            issues.append("verification_mismatch")
        profile = checks["original"].get("profile", {})
        evidence = {
            "public": {k: checks[k]["public"]["stdout"] for k in ("original", "extension")},
            "from_user_source": comparison["stdout"],
            "workload": profile.get("workload"),
            "measurement": profile.get("measurement"),
            "peak_limit_exclusive": MAX_PEAK_BYTES,
        }
    return {"issues": issues, "style": checks["style"], **evidence}


def final_record(question, source, answer, comparison):
    """A new, standalone SFT delivery. Never attach revised code to historical tool calls."""
    if "```" in answer:
        raise ValueError("conflicting_code_in_explanation")
    parts = [answer.strip(), fenced(source)]
    if comparison:
        parts.append(
            "同一输入下的实测结果（original 为原程序，current 为交付代码）\n\n" + fenced(comparison, "text")
        )
    messages = [
        {"role": "user", "content": question},
        {"role": "assistant", "content": "\n\n".join(parts).lstrip()},
    ]
    record = training_record("sft", {"messages": messages})
    issue = training_record_surface_issue("sft", record, protocol_version=2)
    if issue:
        raise ValueError(issue)
    return record


def _public_failures(checks):
    if "probe" in checks:
        return set(checks["probe"]["public"].get("failed_indices", []))
    return {k for k in ("original", "extension") if checks[k]["public"]["exit_code"] == 1}


class ProduceCliDelivery:
    """A new public regression gets one targeted correction. Never mine a hidden case."""

    def __init__(self, *, checkpoint, measure, review, format_source):
        self.checkpoint = checkpoint
        self.measure = measure
        self.review = review
        self.format_source = format_source

    def run(self, parent):
        question = training_question(parent)
        source, answer = parent["source"], parent["answer"]
        failures = set()
        for stage in ("original", "revision", "correction"):
            source = self.format_source(source)
            draft = {"parent": dialogue_digest(parent), "source": source, "answer": answer}
            checks = self.checkpoint(stage + "-checks", draft, partial(self.measure, parent, source, answer))
            evidence = inspect_delivery(parent, source, checks)
            issues = evidence["issues"]
            if "probe" not in parent and stage == "original":
                issues.append("handover_scope")
            if "```" in answer:
                issues.append("conflicting_code_in_explanation")
            if "ruff_unavailable" in issues:
                raise ValueError("ruff_unavailable")
            previous, failures = failures, _public_failures(checks)
            regressions = failures - previous
            correct = stage == "revision" and "functional_checks" in issues and bool(regressions)
            if "verification_mismatch" in issues or (stage != "original" and issues and not correct):
                return None, issues
            if correct:
                evidence["new_public_failures"] = sorted(regressions)
            allow_edit = stage == "original" or correct
            request = dict(
                goals=[question], source=source, answer=answer, evidence=evidence, allow_edit=allow_edit
            )
            decision = self.checkpoint(stage + "-review", request, partial(self.review, stage, **request))
            if decision["decision"] == "accept" and not issues:
                return final_record(question, source, answer, evidence.get("from_user_source")), []
            if decision["decision"] != "revise" or not allow_edit:
                return None, issues or ["semantic_rejection"]
            source, answer = decision["source"], decision["answer"]
        raise RuntimeError("unreachable_delivery_decision")
