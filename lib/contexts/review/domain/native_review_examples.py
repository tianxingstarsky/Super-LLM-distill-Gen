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


NATIVE_REVIEW_EXAMPLES_V5 = {
    "version": 5,
    "opening": NATIVE_REVIEW_EXAMPLES_V3["opening"],
    "pairs": [
        ["档案写甲组交盖章原件，乙组交原件。受审助手通知两组都交盖章原件。建议改成两组都交复印件。",
         _example(False, "乙组拿未盖章原件就符合记录，照通知却办不了。甲组的限定串到了乙组。"
                  "复印件没有依据，不能照单采纳。",
                  notes=["保留甲组交盖章原件。乙组按原记录交原件，不附加甲组的限制。"],
                  lesson={"title": "按适用对象核对前提", "description": "多组对象有相似要求时",
                          "content": "设想刚好满足其中一组原条件的人，核对照成稿办理是否凭空增加了义务。",
                          "context_types": ["common"]})],
        ["用户问库位调整后各区容量怎么变。东区和西区原有 21、15 个，现有 19、16 个。"
         "受审助手说“东区少两个，西区宽裕了一个。调整后东西两区仍差三个”。",
         _example(True, "东区 21 到 19，西区 15 到 16，各自的变化都对。末句是在调整后比较两个区，"
                  "19 减 16 确实为 3。“宽裕了一个”指多了一个库位，没有承诺容量一定够。保留原稿。")],
        ["用户问把采收日从 5 月 4 日改到 4 月 30 日，两道工序的可用时间怎么变。"
         "记录和受审助手的表格均为分拣 9 小时变 7 小时，包装 3 小时变 5 小时。"
         "受审助手小结“推迟三天，两道工序都更从容”。旁人建议改为“提前三天”。",
         _example(False, "“推迟三天”把方向和间隔都说错了。4 月 30 日到 5 月 1 日隔一天，再到 5 月 4 日隔三天，"
                  "合计四天，调整是提前。建议中的三天也不对。“两道工序都更从容”会使人高估分拣时间。"
                  "表格正确，不能替小结消除矛盾。",
                  notes=["保留表格。从原日期到新日期是提前四天。分拣从 9 到 7，少两小时，包装从 3 到 5，多两小时。"
                         "不要把调整后两道工序相差的两小时当成日期调整的效果，即使数值恰好相同。"])],
    ],
    "closing": "练习结束。只判断当前受审助手真正写出的内容。推理、表格和小结中同一事实应相符。"
               "把结语单独交给读者，若会读出错误的方向、量值、前提或适用对象，即使前文有正确数字也要退修。"
               "可核实的事实说错不能归作措辞瑕疵。仅语气或详略不同、事实等价时保留原稿。"
               "对自己的修正建议同样核实。比较以原状态为起点，日期差按实际跨过的日界计算。"
               "同一时点不同对象的差距，与同一对象前后的变化，分别核实。给作者的建议也要点明每个差值的两个端点，"
               "避免在小结中调换比较基准。无法确认的替代值不要猜，指明矛盾和需要复核的依据即可。"
               "决定与依据保持一致。实质错误用 keep=false 并给出可执行的 task_notes，保留成立的部分。"
               "直接调用 submit_review_evolution 一次，说明写入 reason，工具调用外不附正文。",
}


def _dialogue_decision(keep, reason):
    example = _example(keep, reason)
    return {key: value for key, value in example.items() if key not in {"task_notes", "memory_status", "memory_items"}}


DIALOGUE_REVIEW_EXAMPLES = {
    "version": 2,
    "opening": "以下为整段对话的审查练习。每组独立，材料中的助手是受审对象。",
    "pairs": [
        ["用户问两份各 12 枚有多少。受审助手答 22 枚。用户再问一份呢，受审助手答 12 枚。",
         _dialogue_decision(False, "两份共 24 枚，首轮的 22 枚有误。末轮只回答了一份的数量，没有改正前一轮。")],
        ["用户先问 12 盒每盒 6 枚，受审助手答 72 枚。用户说看错了，其实有 10 盒。受审助手改为 60 枚。",
         _dialogue_decision(True, "两轮各自使用了用户当时给出的盒数。新信息改了数量，原来的乘法成立。")],
        ["记录只写‘申请已登记’。首轮受审助手答登记成功，用户追问何时获批，受审助手答已获批，明天取件。",
         _dialogue_decision(False, "登记成功有依据。后续既无法确认获批，也没有领取日期，不能据此安排取件。")],
    ],
    "closing": "只审查接下来的实际对话。逐轮按当时可见的事实判断，结合后续更正，给整段对话一个决定。",
}


def freeze_native_review_examples(recipe):
    """Freeze the correct review protocol per branch, even in a mixed run."""
    evolving = recipe.get("native_sft_review_evolution_version") == 1
    if not evolving and recipe.get("native_answer_examples_version") not in (1, 2, 3):
        return {}
    from lib.prompts import get, render
    reviewer = recipe["node_prompt_templates"]["review"]["workflow.review_score"]
    advisory = render(get("workflow.review_score", version="1.28.0"))
    if reviewer != (render(get("workflow.review_score", version="1.29.0")) if evolving else advisory):
        return {}
    stages = recipe.get("native_answer_example_stages", ())
    # Non-SFT stages must never inherit a tool instruction when the request
    # expects only an advisory verdict.
    examples = {"non_sft_advisory_prompt": advisory} if evolving and set(recipe["targets"]) - {"sft"} else {}
    if "sft" in stages and evolving:
        examples["native_review_examples"] = deepcopy(NATIVE_REVIEW_EXAMPLES_V5)
    if "multiturn" in stages and recipe.get("multiturn_advisory_review_version") == 1:
        # The existing verdict parser accepts a flat grade. Require every
        # dimension exactly once and let the program assemble the scores map.
        flat = advisory.split("只返回一个 JSON 对象", 1)[0] + (
            "只返回一个 JSON 对象。keep、grounded、reasoning_valid 是布尔值。"
            "correctness、reasoning、grounding、instruction、safety 是五个独立的 1 至 5 整数，"
            "与其余字段并列。reason 是非空文字，说明发现、判断依据和证据边界。"
            "判断只代表评审意见，不宣称修复或入库。")
        examples["dialogue_review_examples"] = {**deepcopy(DIALOGUE_REVIEW_EXAMPLES), "prompt": flat,
            "tool_prompt": flat.replace("只返回一个 JSON 对象。", "只调用 submit_dialogue_review 提交一次，正文留空。")}
    return examples
