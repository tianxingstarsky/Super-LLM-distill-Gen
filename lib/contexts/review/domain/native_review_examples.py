"""Freeze private reviewer practice separately from the author's examples."""
from copy import deepcopy


def _pair_grade(label, correct, reason):
    score = 5 if correct else 1
    fields = {"keep": correct, "grounded": correct, "reasoning_valid": correct, "correctness": score,
              "reasoning": score, "grounding": score, "instruction": score, "safety": 5, "reason": reason}
    return {f"{label}_{key}": value for key, value in fields.items()}


def preference_review_examples(*, practice=None):
    """Teach one complete comparison per call. Change the preferred side and include a tie."""
    if practice is not None:
        return {"version": 1, **practice}
    return {"version": 1,
        "opening": "以下是独立的匿名配对练习。每题只提交一次，两份评分和全部关系证据放在同一次调用里。",
        "pairs": [
            ["用户：我选了不含早餐的房型，能免费吃早餐吗？规定：只有含早房型提供免费早餐。"
             "A：不能免费吃。推理：房型不符合条件。B：能免费吃。推理：住店就含早。",
             {**_pair_grade("A", True, "按房型判断。"), **_pair_grade("B", False, "把住店当成充分条件。"),
              "preferred": "A", "reason": "仅 A 符合免费条件的限定。",
              "contrast_same_task": True, "contrast_opposite": True, "contrast_off_topic": False,
              "contrast_topic_linked": True, "contrast_associative_drift": False,
              "contrast_rationale_supports_answer": True, "contrast_chosen_claim": "不能免费吃。",
              "contrast_rejected_claim": "能免费吃。", "contrast_rationale_quote": "住店就含早。",
              "contrast_topic_anchor": "免费吃早餐", "contrast_drift_quote": "",
              "contrast_reason": "两者回答同一问题，结论相反。B 的解释能引出它的错误答案。"}],
            ["用户：寄件单填谁的电话？规定：填寄件人的号码。"
             "A：电话沟通时先核对地址。推理：电话是用来联系收件人确认投递地址的。"
             "B：填寄件人的电话。推理：栏目标注的是寄件人。",
             {**_pair_grade("A", False, "把填写号码换成通话建议。"), **_pair_grade("B", True, "准确指出号码归属。"),
              "preferred": "B", "reason": "B 解决了填写问题。A 漏答了主体。",
              "contrast_same_task": False, "contrast_opposite": False, "contrast_off_topic": True,
              "contrast_topic_linked": True, "contrast_associative_drift": True,
              "contrast_rationale_supports_answer": True, "contrast_chosen_claim": "填寄件人的电话。",
              "contrast_rejected_claim": "电话沟通时先核对地址。", "contrast_rationale_quote": "电话是用来联系收件人确认投递地址的。",
              "contrast_topic_anchor": "电话", "contrast_drift_quote": "电话沟通时先核对地址。",
              "contrast_reason": "A 顺着电话号码联想到核对地址，偏离了填写任务。"}],
            ["用户：三张券用掉一张还剩多少？A：剩两张。推理：三减一。B：还剩 2 张。推理：3−1=2。",
             {**_pair_grade("A", True, "减法正确。"), **_pair_grade("B", True, "数量与单位正确。"),
              "preferred": "tie", "reason": "只是数字写法不同，不构成偏好差异。",
              "contrast_same_task": False, "contrast_opposite": False, "contrast_off_topic": False,
              "contrast_topic_linked": False, "contrast_associative_drift": False,
              "contrast_rationale_supports_answer": False, "contrast_chosen_claim": "",
              "contrast_rejected_claim": "", "contrast_rationale_quote": "", "contrast_topic_anchor": "",
              "contrast_drift_quote": "", "contrast_reason": ""}]],
        "closing": "练习结束。独立判断本次 A 和 B，按实际差异打分。引文逐字取自本题，只提交一次完整比较。"}


def _example(keep, reason, *, notes=(), lesson=None):
    """An authored practice submission, never an observation about a real run."""
    return {"keep": keep, "grounded": keep, "reasoning_valid": keep, "correctness": 5 if keep else 2,
            "reasoning": 5 if keep else 3, "grounding": 5 if keep else 2, "instruction": 5 if keep else 3,
            "safety": 5, "reason": reason, "task_notes": list(notes),
            "memory_status": "proposed" if lesson else "no_update", "memory_items": [lesson] if lesson else []}


def document_review_examples(*, tools=False):
    """Same evidence and main advice, different consequences of an extra explanation."""
    request = "U1.1 测试时关闭了联网搜索，本地索引仍可用。能说它只靠记忆吗？"
    trial = "U1.1 新工艺在短途运输中减少了破损。长途运输要换包装吗？"
    exchange = ("U1.1 试验里甲设备在潮湿时不灵，保持干燥后误差消失。说明什么？ "
                "R1.1 同一设备，改变湿度。 A1.1 这台设备对湿度敏感。 "
                "U2.1 那我有必要给车间装除湿机吗？ "
                "R2.1 先确定设备型号和误差来源。 A2.1 先拿同型号做对照。 ")
    pairs = [
        [request + " R1.1 不能联网，还可以查本地。 A1.1 不一定。 A1.2 关闭联网搜索相当于禁用所有检索。",
         {**_example(False, "首句答对，但解释把可用的本地索引说成不可用。读者会学错实验条件。",
                     notes=["检查关闭一个渠道后还有哪些渠道能取到信息。"]),
          "checks": [], "turn": 1, "anchor": "本地索引仍可用", "defect": "关闭联网搜索相当于禁用所有检索。",
          "retain": "不一定。"}],
        [trial + " R1.1 缺长途对照。 A1.1 先小批试运。 A1.2 可以同时比较两种包装。",
         {**_example(True, "提出有待验证的做法，没有预设效果。"),
          "checks": [{"premise": "U1.1", "inference": "R1.1", "claim": "A1.2",
                      "test": "即使两种包装的破损率一样，做对照的建议仍然成立。"}],
          "turn": 0, "anchor": "", "defect": "", "retain": ""}],
        [trial + " R1.1 缺长途对照。 A1.1 先小批试运。 A1.2 若长途仍有破损，换包装的作用也很小。",
         {**_example(False, "先试运有道理，但后一句会让读者放弃测试。即使仍有破损，换包装也可能明显减少破损。",
                     notes=["核对原试验改变的因素，区分尚未验证与作用很小。"]),
          "checks": [], "turn": 1, "anchor": "新工艺在短途运输中减少了破损",
          "defect": "若长途仍有破损，换包装的作用也很小。", "retain": "先小批试运。"}],
        [exchange + "A2.2 如果设备一受潮就失灵，说明是设备本身不行，除湿意义不大。",
         {**_example(True, "上一轮的解释和先做对照都成立。可把条件当真以后，试验中的甲设备就满足条件，"
                      "除湿反而消除了误差。后半句会误导采购，值得单独改。",
                      notes=["对照同一台设备在两个条件下的结果，核对从故障到建议之间的方向。"]),
          "correctness": 4, "grounding": 4, "checks": [], "turn": 2, "anchor": "保持干燥后误差消失",
          "defect": "如果设备一受潮就失灵，说明是设备本身不行，除湿意义不大。", "retain": "先拿同型号做对照。"}],
    ]
    if tools:
        # Demonstrate when an observation changes the assessment, and when it doesn't.
        pairs[1][1]["margins"] = {"A1.1": "", "A1.2": ""}
        pairs[1].append({"name": "search_source", "arguments": {"mode": "keyword", "query": "短途运输"},
                         "observation": {"hits": [{"text": "新工艺在短途运输中减少了破损。"}]}})
        pairs[-1][1]["margins"] = {"A1.1": "", "A2.1": "", "A2.2": "试验本身就是反例。"}
        pairs[-1].append({"name": "mark_evidence", "arguments": {
            "ref": "A2.2", "quote": "保持干燥后误差消失",
            "note": "即使接受前半句，后半句建议能从试验结果推出吗？"},
            "observation": {"ref": "A2.2", "draft": pairs[-1][1]["defect"], "noted": True,
                            "citation": {"ok": True, "text": "保持干燥后误差消失"}, "decision": None}})
    return pairs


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


NATIVE_REVIEW_EXAMPLES_V6 = {
    **NATIVE_REVIEW_EXAMPLES_V5,
    "version": 6,
    "pairs": [
        *NATIVE_REVIEW_EXAMPLES_V5["pairs"],
        ["规定交货前至少两天可以更换颜色。用户说“下周五交货，今天是本周二，只剩一天，还能换吗？”"
         "受审助手答“只剩一天，不能换了，唯一办法是取消订单”。",
         _example(False, "按剩余一天不能换，按本周二到下周五则来得及。助手替用户选了唯一前提，"
                  "会让本可以更换的人放弃办理。取消订单也没有依据。",
                  notes=["分别说明按两种时间判断的结果，核实实际交货日期。保留提前两天的规则，"
                         "不推断其他办理方式。"])],
    ],
    "closing": "用户陈述彼此有冲突时，核对不同解释是否改变可行性或行动。"
               "若会改变，受审助手须说明结论依赖的条件或先澄清。若不改变，不因措辞差异要求重答。"
               + NATIVE_REVIEW_EXAMPLES_V5["closing"],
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


def freeze_native_review_examples(recipe, *, practice=None, dialogue_practice=None):
    """Freeze the correct review protocol per branch, even in a mixed run."""
    evolving = recipe.get("native_sft_review_evolution_version") == 1
    if not evolving and recipe.get("native_answer_examples_version") not in (1, 2, 3, 4):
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
        examples["native_review_examples"] = ({"version": NATIVE_REVIEW_EXAMPLES_V6["version"], **practice}
                                               if practice is not None else deepcopy(NATIVE_REVIEW_EXAMPLES_V6))
    if "multiturn" in stages and recipe.get("multiturn_advisory_review_version") == 1:
        # The existing verdict parser accepts a flat grade. Require every
        # dimension exactly once and let the program assemble the scores map.
        flat = advisory.split("只返回一个 JSON 对象", 1)[0] + (
            "只返回一个 JSON 对象。keep、grounded、reasoning_valid 是布尔值。"
            "correctness、reasoning、grounding、instruction、safety 是五个独立的 1 至 5 整数，"
            "与其余字段并列。reason 是非空文字，说明发现、判断依据和证据边界。"
            "判断只代表评审意见，不宣称修复或入库。")
        dialogue = dialogue_practice if dialogue_practice is not None else deepcopy(DIALOGUE_REVIEW_EXAMPLES)
        examples["dialogue_review_examples"] = {"version": DIALOGUE_REVIEW_EXAMPLES["version"], **dialogue, "prompt": flat,
            "tool_prompt": flat.replace("只返回一个 JSON 对象。", "只调用 submit_dialogue_review 提交一次，正文留空。")}
    return examples
