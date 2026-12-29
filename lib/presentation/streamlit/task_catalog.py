"""One vocabulary for named tasks, individual runs and their outcomes."""
from __future__ import annotations

from collections import Counter

from lib.domain.workflow_graph import execution_graph


RUN_FILTERS = {
    "all": "全部批次", "active": "进行中", "attention": "待处理",
    "completed": "已完成", "errors": "异常", "cancelled": "已停止",
}
ATTENTION_LABELS = {
    "partial": "部分完成", "input": "输入隔离", "manual": "待人工审核",
    "review": "评审格式异常", "quality": "质量待复核",
}


def group_name(run):
    name = run.get("task_group") or run.get("name")
    return str(name or "").strip() or str(run.get("id") or "")


def status_key(run):
    status = run.get("status")
    if run.get("active") or status in {"queued", "running", "active"}:
        return "active"
    if status == "needs_attention":
        return "attention"
    if status in ("completed", "cancelled"):
        return status
    return "errors"


def status_label(run):
    key = status_key(run)
    if key == "attention":
        return ATTENTION_LABELS.get(run.get("attention_kind"), RUN_FILTERS[key])
    return {"queued": "排队中" if run.get("active") else "待启动", "failed": "失败", "interrupted": "已中断",
            "unavailable": "状态未知"}.get(run.get("status"), RUN_FILTERS[key])


def run_summary(runs):
    counts = Counter(map(status_key, runs))
    counts["all"] = sum(counts.values())
    return tuple((key, label, counts[key]) for key, label in RUN_FILTERS.items())


def catalog_runs(application, *, run_id=""):
    """Check liveness for potential workers only. Never mutate persisted task state."""
    runs = []
    is_active = getattr(application, "is_active", None)
    for row in application.task_runs() or ():
        if not isinstance(row, dict) or not row.get("id"):
            continue
        if run_id and row["id"] != run_id:
            continue
        if is_active and row.get("status") in ("running", "queued"):
            try:
                active = bool(is_active(row["id"]))
                status = "interrupted" if row["status"] == "running" and not active else row["status"]
                row = dict(row, status=status, active=active)
            except (OSError, KeyError, ValueError, TypeError, AttributeError):
                row = dict(row, status="unavailable", active=False)
        runs.append(row)
    return runs


def stage_progress(run: dict) -> tuple[int, int]:
    """Count completed stages in the run's actual dependency graph."""
    stages = run.get("stages", {})
    if isinstance(run.get("scheduled_stages"), list):
        # Recovery batches share the parent graph but deliberately skip earlier stages.
        nodes = [key for key in run["scheduled_stages"] if stages.get(key, {}).get("status") != "skipped"]
        return sum(stages.get(key, {}).get("status") == "completed" for key in nodes), len(nodes)
    # Older runs also carry unused stage keys. Only a scheduled trim stage
    # contributes to progress; its recipe flag is copied into new run state.
    trimming = bool(run.get("reasoning_trim_enabled")) or stages.get("trim", {}).get("status") in {
        "running", "completed", "failed", "cancelled"}
    nodes, _ = execution_graph(run.get("targets", []), reasoning_trim=trimming,
                                node_generation=run.get("node_generation"),
                                native_generation_version=run.get("native_generation_version", 0),
                                qa_director={"enabled": bool(run.get("qa_director_enabled"))},
                                package_review={"enabled": "jev" in stages, "node": "jev"},
                                arithmetic_seed_protocol_version=run.get("arithmetic_seed_protocol_version", 0),
                                cpt_review_policy_version=run.get("cpt_review_policy_version", 0))
    return sum(stages.get(key, {}).get("status") == "completed" for key in nodes), len(nodes)
