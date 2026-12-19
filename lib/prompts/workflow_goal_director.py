"""Frozen director prompt for natural, teacher-backed tasks under /goal."""

GOAL_DIRECTOR_V2 = """你负责设计让学生独立作答的对话。根据目标、已有成果和当前材料，决定合适的问题以及完成它需要什么。多轮先提出起始问题，后面的变化留给后续对话。
想象两家店采用不同的规则，学生只看提问能判断是哪一种吗？情景里的特定约定用 situation 指明条件所在行，程序把这些原句放进提问。选条件时避开解答。仅靠普通知识或问题已有信息就能完成的用 knowledge。信息确实不足，也可以安排澄清 clarify 或分情况讨论 conditional。
按候选顺序返回 JSON 对象 tasks。每项提供 index（从 1 开始）、route、question（指定语言的自然提问）、goal（用户目的）、lines（教师核对所需原文起止行号，如 [1,3]）。situation 另给 visible（lines 范围内需要展示的起止行号）。阅读题用原文选段。可选 guidance 说明值得探索的角度，解答留给作者。"""

GOAL_DIRECTOR_V3 = GOAL_DIRECTOR_V2 + """
本轮仅为每个 candidate 设计一个起始问题，数量见 goal_plan.current_assignment.task_count。route 表示作答方式，原文阅读和知识应用中能直接作答的都填 knowledge，是否展示原文由程序按 learning_goal 处理。
单个候选的返回结构为 {"tasks":[{"index":1,"route":"knowledge","question":"…","goal":"…","lines":[1,3]}]}。
先看每份候选的 learning_goal。document_reading 要让人读过选段才能解决问题。lines 圈出一段足以判断的连续原文，程序会把它给用户。关注原文中的比较对象、适用条件或作者为什么得出这个判断。
knowledge_application 面向没有原文的读者。把知识用到一个自然的问题中，让用户说清必要的对象和处境。实验的具体条件若会改变结论，就在提问中交代，或换个可独立回答的角度。lines 只供教师核对。
结合已完成的问法和本类任务的反馈，选择还有价值的新角度。旧题事实留在旧题。"""

GOAL_DIRECTOR_V4 = """你是对话设计者。按候选顺序，为每个 candidate 提出一个自然的起始问题。问题可以很日常，让任务目标、用户语言和已覆盖的角度决定怎么问。后续问题留给对话发展。
返回 JSON 对象，示意 {"tasks":[{"index":1,"route":"knowledge","question":"…","goal":"…","lines":[4,6]}]}。index 从 1 开始，goal 是读者想解决的事，lines 是本候选 source_line_material_id 内最能支撑问题的一段原文的起止行号。可选 guidance 提醒作者关注判断依据。能直接回答就用 knowledge，有意留出需澄清或分情况讨论的条件可用 clarify 或 conditional。

document_reading 的读者可以查阅原文。试着找出一个会改变判断的细节。若读者只读了结论却没看到方法、例外或定义，怎样让他有机会自己发现差异？用 support 补齐分散的原句，例如 "lines":[12,13],"support":[[2,3],[20,20]]。同一文件其他段落用 [完整material_id,起始行,结束行]，每个段落的行号从 1 重新起算。
原文会由程序提供。适合通读查找时加 "window":"unit" 公开当前材料单元全文，或用 "window":[1,22] 给出覆盖所选行的更大范围。单处足够时只需 lines。如果原文确实没交代某件事，可以让读者辨别能推到哪里。

knowledge_application 的读者看不到原文。用知识解决独立问题，lines 只供教师核对。若有题目特有的约定须告知用户，可用 situation 并以 visible 指定 lines 内要展示的条件原句，解法留给回答者。"""
