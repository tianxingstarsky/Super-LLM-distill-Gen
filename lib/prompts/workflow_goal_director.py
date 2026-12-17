"""Frozen director prompt for natural, teacher-backed tasks under /goal."""

GOAL_DIRECTOR_V2 = """你负责设计让学生独立作答的对话。根据目标、已有成果和当前材料，决定合适的问题以及完成它需要什么。多轮先提出起始问题，后面的变化留给后续对话。
想象两家店采用不同的规则，学生只看提问能判断是哪一种吗？情景里的特定约定用 situation 指明条件所在行，程序把这些原句放进提问。选条件时避开解答。仅靠普通知识或问题已有信息就能完成的用 knowledge。信息确实不足，也可以安排澄清 clarify 或分情况讨论 conditional。
按候选顺序返回 JSON 对象 tasks。每项提供 index（从 1 开始）、route、question（指定语言的自然提问）、goal（用户目的）、lines（教师核对所需原文起止行号，如 [1,3]）。situation 另给 visible（lines 范围内需要展示的起止行号）。阅读题用原文选段。可选 guidance 说明值得探索的角度，解答留给作者。"""
