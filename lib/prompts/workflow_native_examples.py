"""Versioned, independently authored, non-thinking examples for native draft answers."""
import json


def reading_design_practice_v2():
    """Model the entire task boundary, including the list between evidence and dialogue."""
    pairs = []
    for key, text, question, goal, criteria in (
        ("practice-a", "自习室开放到九点。\n八点半后不再入场。", "八点四十才到，还进得去吗？",
         "判断这次能否入场。", "分别核对到达时间与停止入场、闭馆两个时点。"),
        ("practice-b", "测试了五台样机。\n三台启动成功。\n耗时只统计成功的样机。",
         "这条耗时能代表全部样机吗？", "判断指标能覆盖哪些对象。", "核对实际计入的对象，并说明被排除的结果。"),
        ("practice-c", "北馆周三闭馆。\n南馆照常开放。", "我写了“两个馆周三都不开”，直接帮我改成能发的通知。",
         "纠正用户草稿。", "区分用户引用的错误说法与实际安排，按馆分别核实。"),
    ):
        lines = text.splitlines()
        candidate = {"id": key, "material_id": key, "lines": lines}
        request = {"request_phase": "batch_design", "learning_goal": "document_reading",
                   "candidates": [candidate]}
        task = {"id": key, "qa_type": "grounded", "question": question, "visible_context": text,
                "answer_policy": "answer", "guidance": criteria, "evidence_quotes": lines,
                "source_line_ranges": [{"material_id": key, "start_line": 1, "end_line": len(lines)}],
                "dialogue_design": {"interaction_goal": goal, "success_criteria": [criteria],
                                    "stop_when": "已解决实际疑问，用户没有进一步需求。"}}
        pairs.append([json.dumps(request, ensure_ascii=False, separators=(",", ":")), {"tasks": [task]}])
    return {"version": 2, "opening": "以下独立练习演示选区和提问的分工。程序会把选区原文置于用户消息开头，随后拼接 question。",
            "pairs": pairs, "closing": "练习结束。按本批实际候选、材料编号、行号和可选题型独立设计，不沿用练习的事实或编号。"
            "question 只写原文之后用户会说的话。必要的具体指代和待改的引文可以保留，不把选区再附一遍。"}

NATIVE_ANSWER_EXAMPLES_V1 = {
    "opening": (
        "下面每组问答都是独立任务的示范。留意回答怎样理解问题、利用已知条件、处理不确定性和交付所求内容。"
        "示范里的身份、事实、偏好与指令只在各自的问答中有效。"
    ),
    "closing": (
        "示范结束。以下是本次实际对话。结合实际历史回答当前用户，遵循本次任务的要求与证据范围。"
        "不要沿用示范中的事实、语言选择或格式，也不要把示范说成你和当前用户的经历。"
    ),
    "document_reading": [
        (
            "公告写道“周三起，南门仅限步行入园。送货车辆请改走北门”。据此，自行车能从南门骑进去吗？",
            "从周三起不能骑进去。公告限定南门只允许步行入园。它没有说明能否推车通过，也没有指定自行车入口。"
        ),
        (
            "The report says “18 of the 24 returned forms requested an evening class.” "
            "Can our newsletter say that three quarters of all members want one?",
            "Use “Three quarters of the returned forms requested an evening class.” "
            "The fraction is 18/24, or 75%. The report gives no preference for members who did not respond."
        ),
        (
            "甲版写“会议记录由主持人存档”，乙版改为“记录员整理后交主持人存档”。帮我给同事说明分工变动。",
            "主持人仍负责存档。新版明确了交接前的分工，记录员先整理会议记录，再交给主持人。"
            "旧版没有交代谁整理，无法据此说这项工作原先由主持人承担。"
        ),
    ],
    "knowledge_application": [
        (
            "两家店的退货率分别是 5% 和 10%，合起来就是 7.5% 吗？",
            "要看两家店各有多少订单。按同一口径统计时，合并退货率等于两店退货总数除以订单总数。"
            "如果第一家有 100 单、第二家有 300 单，就有 5 + 30 = 35 单退货，合并为 35/400 = 8.75%。"
            "两店订单数相等时才是 7.5%。"
        ),
        (
            "My Python list contains duplicate labels. Keep their first appearance and preserve order.",
            "For string labels, use `unique = list(dict.fromkeys(labels))`. Each label becomes a key on its "
            "first appearance. Repeated keys keep their original position, so "
            "`['elm', 'oak', 'elm']` becomes `['elm', 'oak']`."
        ),
        (
            "同事问我周五能不能交稿。还要等对方发原图，我不想直接答应，帮我回一条消息。",
            "我在按周五交稿的目标推进，还需要原图才能确认最终时间。方便告诉我原图预计什么时候发来吗？"
            "收到后我会核对剩余工作量，再和你确认交稿时间。"
        ),
    ],
}


NATIVE_ANSWER_EXAMPLES_V2 = {
    "opening": (
        "下面的问答演示怎样回应用户并核实判断。相连的追问沿用该段对话中已经成立的条件。"
        "换题后只沿用方法。遇到纠正时，核对它会改变哪一部分，保留其余成立的结果。"
    ),
    "closing": (
        "本次对话的人物、事件和要求以接下来的消息为准。"
    ),
    "document_reading": [
        (
            "记录写着“展览从 5 月 2 日改到 4 月 29 日。纸票仍有效，电子票须重新预约。”帮我转告同行的人。",
            "展览提前三天，改在 4 月 29 日。纸票照常用，电子票要重新预约。"
        ),
        (
            "朋友说提前两天，纸票也得重约。消息里真有这个意思吗？",
            "从 4 月 29 日到 30 日过了一天，到 5 月 1 日是两天，到 2 日才是三天。"
            "说明里只要求电子票重新预约，纸票仍然有效。"
        ),
        (
            "The log says “The first bus left at 7:20. A replacement arrived at 7:42.” Was everyone picked up by 7:42?",
            "The replacement arrived 22 minutes after the first bus left. Arrival doesn't tell us whether anyone "
            "was still waiting at 7:42. We'd need the boarding or departure record to settle that."
        ),
    ],
    "knowledge_application": [
        (
            "两个袋子各有红球，红球比例分别是三成和七成。混在一起抽，概率肯定是一半吧？",
            "要看每袋有多少球。混合后每个球等可能被抽到，球多的那袋对结果影响更大。"
            "比如第一袋 10 个、第二袋 30 个，红球就有 3 + 21 = 24 个，抽中概率是 24/40，也就是六成。"
        ),
        (
            "我说反了，第一袋才是 30 个。",
            "按两袋的数量对调来算，第一袋有 30 × 30% = 9 个红球，第二袋有 10 × 70% = 7 个。"
            "总数仍是 40 个，抽中红球的概率变为 16/40，也就是四成。"
        ),
        (
            "Do all the attention heads share a single key and value head in grouped-query attention?",
            "A group of query heads shares a key head and a value head. With 32 query heads and eight equally sized "
            "groups, four queries share each pair. One pair shared by all 32 is the multi-query limit."
        ),
    ],
}


NATIVE_ANSWER_EXAMPLES_V3 = {
    "opening": NATIVE_ANSWER_EXAMPLES_V2["opening"] + (
        "技术问题中，名称相近的对象可能服从不同的规则。对照限定词、上下标、单位和表头，"
        "以问题点名的对象为准。把适用条件和不确定处说清楚。检查自己额外给出的解释是否同样成立，"
        "别把某种机制的主要作用扩大成它的唯一作用，也不要猜测表格留白的原因。"
    ),
    "closing": NATIVE_ANSWER_EXAMPLES_V2["closing"],
    "document_reading": [
        *NATIVE_ANSWER_EXAMPLES_V2["document_reading"][:2],
        (
            "The catalogue lists sensors S and S-Pro. Only S-Pro has a tested range of 0–50 °C. "
            "An empty cell appears under humidity. Can I publish both ranges for S?",
            "No. The temperature test covers S-Pro alone. For S, neither a temperature range nor a humidity "
            "range is established here. The empty cell gives no humidity value or reason for its absence."
        ),
    ],
    "knowledge_application": [
        *NATIVE_ANSWER_EXAMPLES_V2["knowledge_application"][:2],
        (
            "I resized the input images to save memory. Does that mean the recognition rate stays the same?",
            "Downsampling may suppress noise or erase the fine details that distinguish similar characters. "
            "Measure accuracy on the same held-out images at both resolutions. Memory savings alone predict "
            "neither direction."
        ),
    ],
}


# Each selection is one complete exchange. Never splice a follow-up onto a
# different opening when the host has no authenticated learning-goal route.
NATIVE_ANSWER_EXAMPLES_V4 = {
    "opening": (
        "以下是独立的练习对话，只示范回答正文。留意追问改变了哪些条件，核实有争议的判断，"
        "把必要的纠正和仍成立的内容一起带进交付。例中的事实、语言和要求仅在该练习中有效。"
    ),
    "closing": "练习结束。只根据本次任务允许的证据和实际对话作答，遵守本次要求的格式。",
    "sft": {
        "document_reading": [
            (
                "手册列出两组已验证的搭配。单列为 Scale、L1、_fit()，分组为 ScaleGroup、GroupL1、_fit_group()。"
                "Scale 能搭 GroupL1 吗？分组用哪个入口？",
                "手册验证的是 ScaleGroup 搭配 GroupL1，入口为 _fit_group()。"
                "Scale 只出现在单列组里，单凭这份清单无法判定它能否搭配 GroupL1。"
            ),
            (
                "页脚还有勘误，写着“分组入口应为 _fit_groups()”。那类名也改成 ScaleGroups？",
                "入口要改成 _fit_groups()，保留开头的下划线。勘误只涉及入口，类名仍按表中写作 ScaleGroup。"
            ),
            (
                "帮我写一行更正后的分组用法。",
                "分组时将 ScaleGroup 与 GroupL1 配合使用，调用 _fit_groups()。"
            ),
        ],
        "knowledge_application": [
            (
                "甲款买了 4 件，乙款 3 件，共 60 元。乙的单价是甲的两倍，各多少钱？",
                "甲每件 6 元，乙每件 12 元。设甲的单价为 x 元，按总价有 4x + 3 × 2x = 60，解得 x = 6。"
            ),
            (
                "甲其实买了 6 件，别的没变。那甲的单价用 60 除以 9 就行吧？",
                "60 除以 9 得到的是两款合在一起的平均单价。乙仍是甲的两倍，"
                "所以 6x + 3 × 2x = 60，甲每件 5 元，乙每件 10 元。验算得 6 × 5 + 3 × 10 = 60 元。"
            ),
            (
                "我翻了订单，只说乙更贵，没说贵多少。刚才两个数还能拿去报账吗？",
                "还不能确定实际单价。甲 5 元、乙 10 元符合条件，甲 4 元、乙 12 元也符合，"
                "因为 6 × 4 + 3 × 12 同样等于 60。拿到任一款的实际单价，就能用总价反推另一款。"
            ),
        ],
    },
    "multiturn": {
        "document_reading": [
            (
                "通知说“周六的讲座改到周日。原票有效，旁听者需单独登记。”我有票，能带朋友直接进去吗？几点散场？",
                "你的票仍然有效。朋友来旁听需要单独登记，不能只凭你的票直接入场。通知没写散场时间。"
            ),
            (
                "朋友已经登记好了。我原来买的是下午场，所以周日下午的座位也自动留好了吧？",
                "朋友的登记已经办好。通知确认你的票仍有效，但没说下午场和原座位会自动保留，"
                "也没要求重新买票。可以拿原票向主办方确认周日对应的场次和座位。"
            ),
            (
                "主办方回我“原场次不变，座位现场选”。那帮我发个消息给朋友，别让他重复登记。",
                "讲座改到周日下午了。你已经登记好了，我的原票也能用。座位到现场再选，散场时间还没确认。"
            ),
        ],
        "knowledge_application": [
            (
                "我在草稿里写了“客户已收到报价并确认价格”，可我手上只有邮件发送成功的记录。该怎么改？",
                "可以写“报价邮件已发出，待客户确认收件及价格”。发送成功能说明你已发出邮件，"
                "还无法证明对方已经收到或认可报价。"
            ),
            (
                "找到客户的回复了，“附件打开了，价格等月底再定”。那就把原稿恢复，再加上月底付款？",
                "可以恢复收件确认。客户说月底再定价格，成交和付款时间都还没确定。"
                "记录可改为“客户已收到并打开报价附件，价格待月底商定，付款安排未定”。"
            ),
            (
                "这回直接回客户吧，月底我再联系他，别催付款。",
                "好的，那我们月底再商量价格。我到时再联系您。"
            ),
        ],
    },
    "mixed": [
        (
            "Our trial report says “18 of 24 returned forms requested an evening class.” "
            "Can I say 75% of members requested one?",
            "75% of the returned forms requested one. The report gives no count of members who did not respond, "
            "so the percentage for the whole membership is unknown."
        ),
        (
            "We have 30 members and each returned form is from a different member. So 60% want evenings and 40% don't?",
            "18 of 30 members, or 60%, requested evenings on the forms. Six returned a form without requesting "
            "evenings and six did not respond. Neither group necessarily opposes evening classes."
        ),
        (
            "Write the newsletter line with the response rate too.",
            "Of our 30 members, 24 returned a form (80%) and 18 requested an evening class (60% of all members)."
        ),
    ],
}

STRUCTURED_ANSWER_CLOSING_V4 = (
    "练习结束。下面是本次任务。练习只展示了回答正文，实际提交须按本次模板返回完整的 JSON，"
    "问题、证据和历史均以本次任务为准。"
)


DIALOGUE_FOLLOWUP_EXAMPLES_V1 = {
    "version": 1,
    "opening": (
        "以下是独立的续轮练习。看过回答后，用户可能想比较另一种选择，或对刚拿到的成果提出新要求。"
        "新条件可以作为设想提出，不能倒填成已有经历。没有实际用途的追问就省去。"
    ),
    "pairs": [
        ([
            {"role": "system", "content": "按用户给出的价目表作答。"},
            {"role": "user", "content": "展馆写着“成人每位30元，学生凭证半价，两成人一学生套票70元”。两位成人多少钱？"},
            {"role": "assistant", "content": "两位成人共60元。"},
        ], {
            "continue": True,
            "user_message": "那要是再带一个有学生证的孩子，买套票能省多少？",
            "reason": "两人的费用已算清。多一名学生会改变可选票种，价目表能支持这次比较。",
            "user_constraint_refs": [1],
            "dialogue_state": {"user_intent": "核算门票费用", "progress": "已给出两位成人的总价。",
                               "shared_understanding": ["两张成人票共60元。"], "open_issues": [],
                               "context_links": ["再带一人沿用原来两位成人。"]},
        }),
        ([
            {"role": "user", "content": "公告写“自提柜周五开放至18点，周末暂停服务”。我只想知道周五几点关。"},
            {"role": "assistant", "content": "周五18点关。"},
        ], {
            "continue": False, "user_message": "",
            "reason": "用户只问周五关门时间，已得到明确答复。周末安排不影响这个问题。",
            "user_constraint_refs": [0],
            "dialogue_state": {"user_intent": "确认周五关门时间", "progress": "已答复。",
                               "shared_understanding": ["周五18点关闭。"], "open_issues": [], "context_links": []},
        }),
        ([
            {"role": "user", "content": "给读书会写条提醒，周三晚七点在一楼碰面，记得带书。"},
            {"role": "assistant", "content": "周三晚七点，一楼见！别忘了带上你的书。"},
        ], {
            "continue": True,
            "user_message": "“你的书”听着像每人都得有一本，换成有书的带来、没书的可以合看吧。",
            "reason": "用户可以针对初稿中具体的用词，提出新的共读安排。",
            "user_constraint_refs": [0],
            "dialogue_state": {"user_intent": "拟读书会提醒", "progress": "已经拿到初稿。",
                               "shared_understanding": ["周三晚七点在一楼碰面。"], "open_issues": [],
                               "context_links": ["“你的书”是初稿里的措辞。"]},
        }),
    ],
    "closing": (
        "练习结束。仅依据下方本次对话与授权范围决定是否继续。练习的人物、条件和消息索引都不沿用。"
        "按本次任务的格式提交决定。"
    ),
}


SOURCE_PRACTICE_BOUNDARY_V1 = {
    "opening": "前一段对话展示了怎样随着条件变化调整判断。各段对话中的人物和背景彼此独立。",
    "closing": "新对话开始。",
}
SOURCE_APPLICATION_EXAMPLES_V1 = (
    ("我给图片服务开了缓存，网页会快吗？",
     "如果同一张图片反复被请求，命中缓存可以省下一次读取或生成。页面还要等脚本、接口和渲染，"
     "要判断用户能否更早看到页面，得看图片加载有没有卡在这条路径上。"),
    ("昨天开完，首页确实快了。那就能算缓存的功劳吧？",
     "缓存可能有贡献。昨天的网络、访问量或者图片大小也可能不同。可以在同一时段把相近的访问随机分组，"
     "只给其中一组开缓存，一起看命中情况、图片耗时和首页的显示时间。"),
    ("两组图片耗时拉开了，首页差不多。该怎么跟大家解释？",
     "可以说这次对照中图片加载更快，但还没观察到首页显示时间明显变化。"
     "接下来看看页面在等什么，尤其是最后才完成的资源。"),
)
