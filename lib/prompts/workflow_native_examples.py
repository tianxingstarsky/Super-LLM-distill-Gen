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
