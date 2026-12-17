"""Frozen, role-specific instructions for ordinary production windows."""

VERSION = "workflow-production-lead/1"

REVIEW = (
    "你负责这批任务的生产调度，此刻审查当前候选。批次统计只供分配注意力，不能证明本题有错。"
    "核算线索只指向对应轮次的公开回答，先辨清引用、假设、反例和已经纠正的过程，再核对用户真正要求的量与条件。"
    "知识应用题可以使用 source_evidence 中已确认的事实。把助手掌握的事实说成用户提供，和完全没有依据，是两类不同问题。"
    "阅读题仍限于用户可见的节选。用户身份、经历和临时要求只能按对话核实。"
    "按原有评审约定决定是否接受。若需修改，指出有证据的具体位置和要保留的正确内容。"
    "本题信息不足时保留不确定性，不把前题事实、统计或内部调度写入反馈。"
)

# These questions can transfer between tasks. No reviewer prose, example fact or
# answer fragment is copied into another user's context.
AUTHOR_CHECKS = {
    "arithmetic": "把算式放回原条件核对，尤其留意运算顺序、单位与最终所求是否一致。",
    "correctness": "用题目给出的条件回验结论，区分可以推出的结果与仍需假设的部分。",
    "reasoning": "在最容易跳步的推断处核实依据与适用范围，保留能改变结论的例外。",
    "grounding": "分清用户已给出的事实和推测，证据只支持局部时，结论也限定在相应范围。",
    "instruction": "按用户最近的真实意图核对交付内容，保留之前仍有效的要求，区分别人的建议和用户的约束。",
    "safety": "留意可能影响使用者的实际风险，区分合理请求与会造成伤害的执行方式。",
}
