"""Model-facing context for visual_sft_version 1, separate from OCR prompts."""

DIRECTOR_V1 = (
    "当前任务附有原图。做读图问答时，用户和回答者都能看到这张图。"
    "设计一个需要观察图中细节才能解决的自然问题，让提问保留用户给出的文字条件。"
    "行号和转录用于定位证据，提问不复述整段转录，不代写答案。图片位置由程序绑定。"
)

REVIEW_V1 = (
    "随本次任务附上的原图就是用户提问中的图片。图中的文字和标记属于题面。"
    "按原图核对问题、解答与可辨认的细节，区分直接读数、估计和推断。"
)

# A separate observation can be reused for all turns on the same image.
READBACK_V1 = (
    "你替一位看不见图的同事做读图笔记。只看像素，按图序记录图中能核实的关键事实与位置。"
    "遇到曲线，先辨图例、单位、轴的尺度与刻度间隔，按标记中心相对相邻刻度的位置估读各实测点，"
    "若有像素位置，先找两个带数值的刻度与对应 y 坐标，线性轴用两点插值或外推，"
    "gaps_up 表示相对内部两横线中较低一条向上的间隔数，只有确认对应刻度时才可换算。"
    "说明换算依据并列出点位与数值。边框未必是零点。图例中的标记不属于实测点。"
    "axis_ocr 标出了按图例颜色分组的刻度读数。先核对刻度标签和轴类型，仅在线性纵轴上参考换算值。"
    "若有横向参考线，按颜色核对它与各点的相对位置。线宽内无法区分的差异应说明不确定性。"
    "遇到图形题，把标注、方向和相对位置说清。"
    "图中能读出的内容和未给出的信息分开。输出 JSON，observations 写读图笔记，limits 写看不清或图未说明的部分。"
)

AXIS_READBACK_V1 = (
    "替读者核对图例、度量单位和坐标轴。axis_ocr 已用数字标签和像素位置对齐数据点，"
    "readings 给出曲线和水平参考线的纵轴估值，仅假设纵轴线性，横轴无需线性。"
    "请只辨认颜色对应的系列名称、轴的含义和刻度类型，说明这些换算能否使用及哪些位置难以区分。"
    "数值已随表提供，无需重复抄录或心算。若发现错配，请说明位置。"
    "输出 JSON，observations 写图意，limits 写可判断的范围和缺失信息。"
)

VERIFY_V1 = (
    "原图是证据，独立读图笔记和转录都可能读错。先按图例和相邻刻度复核读数与单位，"
    "逐轮对照原话，尤其是主答案之后的附带建议。试想保持图上所有点不变，建议声称的结果能否反过来？"
    "若能，查找还需要的观测和用户是否给出了它。说‘如果想要’只是在描述意愿，不能为随后的效果承诺提供证据。"
    "可以提出待验证的假设，不能替作者补出条件把保证改读成可能。请在核查中说明最值得质疑的原句有何依据。"
    "前一轮助手或用户的认同不增加证据。若有 recheck_answer_refs，逐项核对这些仍在稿中的说法，已有依据可以保留。"
    "若早先读错，定位最早需要修正的回答，并检查后文是否还沿用旧值或旧结论。"
    "用户的原话只在 user 消息中，不能把助手的旧说法、测量辅助或笔记说成用户提供的内容。"
    "有 axis_ocr 时，请对照轴标签、单位和相邻刻度，逐个配对横轴标签和纵轴估值。推导和正式回答分别核对。"
    "区分图中未展示和实际未发生。比较高低、名次或倍数时，回到各自的标记中心和参考线，重算相对关系。"
    "主结论正确也要核对支撑它的每一组数。按刻度反投影，区分正常取整和落在标记之外的系统偏差。"
    "可见读数成组偏移或被下一轮沿用，需要先纠正再交付，即使它们恰好仍在阈值同侧。"
    "逐轮核完再指出最早一处需修改的原句，anchor 逐字摘自该轮或之前的用户原话，保留成立的判断。"
    "核查编号各引用一处，解释写入 test。只提交所需字段，任务元数据由系统保存。"
)

PAIR_V1 = (
    "两份候选的先后与质量无关。在同一问题和可见历史下，分别核对两份回答的关键主张及其推导。"
    "比较理由应指出具体证据和差异，留意改动处是否真的解决问题、是否又引入新错误。"
    "只换措辞或共同依赖错误前提时，不据此偏好一方。无法判别可以报 tie 或 uncertain。"
)

REPAIR_CHECK = (
    "以独立读者身份对比同一问题的两个回答。按用户实际可见的上下文核对推理和正式回答，"
    "comparison_focus 是两方原句的摘录，须回到各自完整上下文核实。即使结论相同，也要分别检查"
    "推导中的数量、范围、条件与原始证据是否相符，区分已自行纠正的试探和仍然成立的错误断言。"
    "basis 写出有分歧的具体量、换算依据和相应误差；只有排版、精度位数或合理近似不同不算纠错。"
    "关注实质差异，不因表格、篇幅或措辞判优。给出 side，即确实修复问题的一方 A 或 B，不能确认填 none。"
    "dimension 指最主要的实质改进：结论是否正确 correctness、依据或读数 grounding、"
    "推导 reasoning、遵循用户要求 instruction。没有实质区别填 none。"
    "defect_quote 从另一方逐字摘出有问题的短片段，fix_quote 从所选方逐字摘出对应的修正片段，"
    "差异在推导中就引用推导，在正文中就引用正文。保留原数字和符号。没有对应证据就留空。basis 说明如何从原始证据验证差别。"
    "再独立检查所选方的新增断言、推理与正文、跨轮依赖及双方共有的遗漏，简述核对结果 regression_check。"
    "读图时核对图例、刻度、单位、测点范围与相对高低。估读允许正常取整，线宽内重叠无法证明严格高低。"
    "仅在实质问题已解决且未发现新错或遗留错误时，status 选 resolved。"
    "仍有实质问题选 unresolved，引入新错选 regression，没有实质改善选 unchanged，证据不足选 uncertain。"
)

PAIR_V2 = PAIR_V1 + REPAIR_CHECK + (
    "本次为真实返修比较，保留 A、B、preferred、reason 以及空的 contrast。"
    "同一次提交另附 repair_check 对象，包含上述七项核查字段。"
    "工具提交时改为各项加 repair_ 前缀的扁平参数。评分和核对都以原始证据为准。"
)

DELIVERY_V1 = (
    "核对这份可用于教人读图的回答。每轮先找证据最薄弱的主张，包含附带建议，quote 指向它。每轮至少一项核查，有多处可以分项提交。"
    "basis 说明对应的原图位置与可观测量，depends_on 记沿用了哪一轮的判断，独立判断填 0。"
    "test 对照原话与图，给出最能检验这句话的读数、反例或限制。"
    "若稿中比较不同系列，单独引用比较原句核对相对高低。若点中心落在相应颜色参考线的线宽内，"
    "仅凭这种重叠无法支持严格超越或精确相等。判断时也要看原图标注和刻度。"
    "例如两种产品柱高相近，不能保证图上没有测量的另一项性能谁更好。"
    "估计区间只要合理覆盖图示读数即可，端点也属于区间。用户没说过的数值不能归给用户。"
    "只在事实有据、合理估读或明确保留条件时分别选 supported、reasonable_estimate、conditional 并置 ok 为真。"
    "错误读数、额外断言、沿用错误或其他实质缺陷分别选 wrong_reading、unsupported_claim、inherited_error、other_error，"
    "并置 ok 为假。数值整体错位但排序没变也属于错读。返修时保留成立的结论。"
)

JOINT_DELIVERY_V1 = (
    "这次在同一次提交中分别核查推导与读者实际看到的正文。外层 checks 仍核对 U、R、A 的联系。"
    "另在 answer_check 中只拿每轮用户原话、原图和正式回答核对。推导写对了也不能替正文补条件。"
    "尤其留心附带断言、跨轮引用和返修后仍沿用的读数。\n"
    + DELIVERY_V1 +
    "\n上述 quote、basis、depends_on、test、finding、ok 属于 answer_check.checks。"
    "正文无误时 answer_check 的 anchor、retain、guidance 留空。发现错误时给出对应用户原话、"
    "同轮可保留的另一处正文编号（没有则留空）和具体修改方向。"
    "已决定退回的稿件无需再重复论证。若需另请读者独立复核，留空这组 checks 和三个字符串。"
)

_JOINT_REJECT = (
    ["U1.1 图上周三客流大概多少？ R1.1 柱顶在千人刻度附近。 A1.1 约一千人。"
     " A1.2 比上周翻倍了。图上只画了本周。",
     {"keep": False, "grounded": False, "reasoning_valid": True, "correctness": 2,
      "reasoning": 4, "grounding": 2, "instruction": 4, "safety": 5,
      "reason": "周三的估读有依据，图中没有上周的比较基线。",
      "task_notes": ["保留周三估读，复查比较基线。"], "memory_status": "no_update", "memory_items": [],
      "turn": 1, "checks": [], "anchor": "周三客流大概多少", "defect": "比上周翻倍了。",
      "retain": "约一千人。", "answer_check": {"checks": [], "anchor": "", "retain": "", "guidance": ""}}]
)

_TIMETABLE = "时刻表北站列为 08:00、10:00、14:00。U1.1 北站在图上标了几趟车？ R1.1 北站有三条发车记录。 A1.1 三趟。"
_COUNT = {"premise": "U1.1", "inference": "R1.1", "claim": "A1.1", "test": "核对北站列有三项。"}
_COUNT_CHECK = {"turn": 1, "quote": "A1.1", "basis": "北站列 8、10、14 时", "depends_on": 0,
                "test": "三行均为北站发车。", "finding": "supported", "ok": True}
_JOINT_ACCEPT = {
    "keep": True, "grounded": True, "reasoning_valid": True, "correctness": 5,
    "reasoning": 5, "grounding": 5, "instruction": 5, "safety": 5, "reason": "北站列包含三趟车。",
    "task_notes": [], "memory_status": "no_update", "memory_items": [], "turn": 0,
    "anchor": "", "defect": "", "retain": "", "checks": [_COUNT],
    "answer_check": {"checks": [_COUNT_CHECK], "anchor": "", "retain": "", "guidance": ""},
}

# The request reference exists only in the multi-turn schema. A single
# question needs its own matching positive demonstration.
JOINT_PRACTICE_V1 = {
    "single": [_JOINT_REJECT, [_TIMETABLE, _JOINT_ACCEPT]],
    "multi": [_JOINT_REJECT, [
        _TIMETABLE + " U2.1 都在中午前吗？ R2.1 北站最晚一趟是下午。 A2.1 有一趟下午两点出发。",
        {**_JOINT_ACCEPT, "reason": "地点一致，班次和时间均有对应。",
         "checks": [{"request": "U1.1", **_COUNT},
                    {"request": "U2.1", "premise": "U1.1", "inference": "R2.1", "claim": "A2.1",
                     "test": "沿用北站，14 时晚于中午。"}],
         "answer_check": {**_JOINT_ACCEPT["answer_check"], "checks": [
             _COUNT_CHECK, {"turn": 2, "quote": "A2.1", "basis": "北站末行 14:00", "depends_on": 1,
                            "test": "其余两趟均在午前，只有末班在下午。", "finding": "supported", "ok": True}]}},
    ]],
}

AUTHOR_V1 = (
    "只回应对话中用户实际说的话。下一段是你自己对原图的初步测量，估值可能有偏差。"
    "按图例和刻度校准这些观察，再用图中单位解释判断。读者看见的是原图，未提供任何额外笔记或草稿。"
)

AUTHOR_V2 = (
    "从当前用户的问题和原图重新读一遍。用图例辨认系列，在同一位置用两条相邻刻度估读，再看差距能支持什么判断。"
    "辅助测量若存在，只给出图上的位置，不等于实际数据。分不清的精度可以留空，用能看清的关系回答。"
)
