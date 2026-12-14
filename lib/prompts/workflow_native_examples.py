"""Versioned, independently authored, non-thinking examples for native draft answers."""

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
