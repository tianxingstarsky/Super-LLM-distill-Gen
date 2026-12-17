"""Live math production. The manager owns the current decision and the next assignment."""
from .workflow_tutor_unit import chinese

PILOT = "tutor-production-lead/1"
DELIVERY_PILOT = "tutor-production-lead/2"
VERSION = "tutor-production-lead/3"
DELIVERY_VERSIONS = (DELIVERY_PILOT, VERSION)

# A manager can select a check, never write arbitrary instructions into another exercise.
_ATTENTION = {
    "arithmetic": (
        "Where a numerical relation matters, test it independently, including any examples or side claims.",
        "关键等式可以换一种方式复算，例子和附带的数值断言也值得核实。",
    ),
    "target": (
        "Check that the final quantity actually answers the question. A related intermediate quantity may differ.",
        "回到题目实际所求的量，核对有没有把相关的中间量当成答案。",
    ),
    "conditions": (
        "Try the decisive inference against the original conditions, especially any boundary it relies on.",
        "把关键推断放回原条件下，留心它所依赖的边界是否真的成立。",
    ),
}
CHECKS = frozenset(_ATTENTION)


def author_watch(question, watch):
    if not watch:
        return ""
    return "\n\n" + _ATTENTION[watch["check"]][int(chinese(question))]


def delivery_request(question):
    if chinese(question):
        return "从题目本身出发，沿用已成立的推导，让读者能直接从原条件走到所求的结论。"
    return ("Start from the problem itself. Keep the sound argument and work from the givens "
            "to the requested result so the reader can follow it independently.")


def author_observation(question, passages, arithmetic):
    """Only the author's words and independently recomputed values cross into the writing turn."""
    zh = chinese(question)
    lines = []
    if passages:
        lines.append("原稿中值得再看的地方" if zh else "Passages worth revisiting")
        lines.extend("> " + item["quote"] for item in passages)
    for item in arithmetic or ():
        if "equation" in item:
            values = ", ".join(map(str, item["values"]))
            lines.append((f"「{item['equation']}」各边的复算值为 {values}。"
                          if zh else f"Recomputing “{item['equation']}” gives {values} on the respective sides."))
        elif "table" in item:
            lines.append("表中合计与分项不一致。" if zh else "The table total differs from its entries.")
    return "\n".join(lines) or delivery_request(question)


def lead_instruction(question):
    if chinese(question):
        return (
            "你调度正在进行的整批生产。production 是进度和以往风险，不是本题证据。"
            "按需要使用可用动作，疑点可以定向查证，明确缺陷交回原作者，保留已成立的推导。"
            "批内若发现值得下一题尝试的核对方向，可在决定前单独写一行 WATCH arithmetic、"
            "WATCH target 或 WATCH conditions。只有修复后得到独立支持才会试用。"
        )
    return (
        "You direct this production batch while work is in progress. The production state describes earlier "
        "risks, never evidence for this problem. Use available actions as needed. Investigate consequential "
        "doubts, route concrete defects back to the author and preserve valid work. If a check would transfer "
        "to the next exercise, optionally write WATCH arithmetic, WATCH target or WATCH conditions on a line "
        "before the decision. A trial requires a repair supported by independent evidence."
    )
