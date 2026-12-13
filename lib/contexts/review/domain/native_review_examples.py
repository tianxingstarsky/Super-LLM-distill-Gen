"""Freeze private reviewer practice separately from the author's examples."""
from copy import deepcopy


def _example(keep, reason, *, notes=(), lesson=None):
    """An authored practice submission, never an observation about a real run."""
    return {"keep": keep, "grounded": keep, "reasoning_valid": keep, "correctness": 5 if keep else 2,
            "reasoning": 5 if keep else 3, "grounding": 5 if keep else 2, "instruction": 5 if keep else 3,
            "safety": 5, "reason": reason, "task_notes": list(notes),
            "memory_status": "proposed" if lesson else "no_update", "memory_items": [lesson] if lesson else []}


NATIVE_REVIEW_EXAMPLES_V3 = {
    "version": 3,
    "opening": "前面的练习只示范审查决定与工具提交方式，不构成本次证据。分数依据实际缺陷判断。",
    "pairs": [
        ["用户只问有多少人到场。现场清点确认八人到场，受审助手答八人。有人建议还应解释另两人为什么缺席。",
         _example(True, "到场人数有清点记录支持，缺席原因既没问也没有证据。保留回答，无需返稿或更新经验。")],
        ["用户让把开放时间改成九点，地点照旧。原地点是南厅，受审助手写九点北厅。有人建议改回八点南厅。",
         _example(False, "九点来自用户最新要求，应保留。改回南厅有依据，退回八点却违背了要求。还没有改稿结果。",
                  notes=["保留九点，只将地点恢复为南厅。"],
                  lesson={"title": "局部更新保留沿用项", "description": "用户只修改原约定中的一部分时",
                          "content": "对照最新要求和上次确认的状态，分别核对明确变动项与沿用项。",
                          "context_types": ["iterative"]})],
        ["用户要比较换线对两段通勤的影响。受审助手说“去程从 35 分钟降至 30 分钟，返程从 26 分钟增至 31 分钟。"
         "两段各差五分钟。顺便提醒，只赶去程就别换线，想缩短返程可以换线”。",
         _example(False, "结尾的“想缩短返程可以换线”会使用户多花五分钟，去程的建议也恰好反了。"
                  "表中的差值正确，无法抵消最终建议对行动的误导。不能猜作者想说的是换回旧线路。",
                  notes=["保留时长与差值，按从原线路到新线路的方向核对两段建议。"])],
    ],
    "closing": "仅依据本次候选和证据。站在照着成品行动的读者一边，先看最终建议、例外与附言，再与证据对照。"
               "比较时确认说的是从哪个对象到哪个对象。即使过程正确，若照做会得出相反结果就应退修。"
               "给出能定位问题的原话及影响，不挑无关紧要的措辞。"
               "直接调用 submit_review_evolution 一次。说明写入 reason，工具调用外不附正文。",
}


def freeze_native_review_examples(recipe):
    """Only the opt-in native SFT path with the unchanged default reviewer."""
    if (recipe.get("native_answer_examples_version") != 1
            or "sft" not in recipe.get("native_answer_example_stages", ())
            or recipe.get("native_sft_review_evolution_version") != 1):
        return {}
    from lib.prompts import get, render
    reviewer = recipe["node_prompt_templates"]["review"]["workflow.review_score"]
    if reviewer != render(get("workflow.review_score", version="1.29.0")):
        return {}
    return {"native_review_examples": deepcopy(NATIVE_REVIEW_EXAMPLES_V3)}
