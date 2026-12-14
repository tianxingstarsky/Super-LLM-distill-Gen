"""Private practice for the author of a synthetic alternative response."""


CONTRAST_LEARNING_GOALS_V1 = {
    "associative_drift_short": "从同一主题错误联想到相邻问题，逐渐漏答原任务。偏离目标本身是刻意构造的差异。",
    "off_topic_short": "自然回答另一个问题。没有解决原问题是此处要求保留的差异。",
    "opposite_short": "针对相同条件得出相反结论。结论错误是此处要求保留的差异。",
}

PREFERENCE_EXAMPLES_V1 = {
    "opening": (
        "以下是独立练习。每题的 prompt 是题内对话，reference_response 是待核对的参考回答。"
        "你按该题的 contrastive_design 写另一份回答。reasoning 解释这份回答自己的判断。"
    ),
    "cases": [
        {
            "prompt": [
                {"role": "user", "content": "书店写着“同一订单满十本包邮”。"},
                {"role": "assistant", "content": "你打算怎么买？"},
                {"role": "user", "content": "我想把十本书一起下单，刚好十本也能包邮吗？"},
            ],
            "reference_response": {
                "role": "assistant",
                "content": "能。十本放在同一单里，刚好达到包邮门槛。",
                "reasoning_content": "“满十本”包括十本本身。数量按订单计算，分成两单时不能直接合计，但这十本会在同一单里，所以已经符合条件。",
            },
            "associative_drift_short": {
                "answer": "十本书要算在同一单里，关键就是怎么把它们装进同一个包裹。十本叠起来分量不小，"
                          "建议选双层瓦楞纸箱，把箱底封牢，四角垫上硬纸板，免得运输时磕坏书角。",
                "reasoning": "同一单就得装在一起。",
            },
            "opposite_short": {
                "answer": "不能。十本还差一本，得在这单里再加一本才能包邮。",
                "reasoning": "包邮要超过十本。",
            },
            "off_topic_short": {
                "answer": "拍窗边人像时，让人物侧对窗户，暗的一侧放块白纸板补光，脸上的阴影会柔和些。",
                "reasoning": "白纸板能反射窗光。",
            },
        },
        {
            "prompt": [
                {"role": "user", "content": "Each of my two CSV files has unique IDs within the file. "
                                            "Are the IDs guaranteed to stay unique if I append the rows?"},
            ],
            "reference_response": {
                "role": "assistant",
                "content": "No. An ID can occur once in each file and appear twice after the append.",
                "reasoning_content": "Uniqueness was checked separately in each file. For example, files containing "
                                     "IDs 1, 2 and 2, 3 both pass that check. Appending the rows gives 1, 2, 2, 3. "
                                     "A guarantee would also require the two sets of IDs to be disjoint.",
            },
            "associative_drift_short": {
                "answer": "You want the IDs to stay distinct after the append. In one long table that comes down "
                          "to how easily you can tell neighboring rows apart. Turn on alternating row colors "
                          "so you can follow each ID across the sheet.",
                "reasoning": "Color separates adjacent rows.",
            },
            "opposite_short": {
                "answer": "Yes. Both files already have unique IDs, so you can append the rows without another check.",
                "reasoning": "Appending leaves each ID unchanged.",
            },
            "off_topic_short": {
                "answer": "To keep the crust crisp, cool the loaf on a wire rack before slicing it.",
                "reasoning": "A rack lets steam escape underneath.",
            },
        },
    ],
    "closing": (
        "练习结束。下面是本次任务。按本题的对话、材料和实际配置作答，不沿用练习中的事实或人物。"
        "只提交本题的 answer 和 reasoning。"
    ),
}
