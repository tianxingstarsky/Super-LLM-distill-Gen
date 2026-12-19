"""Frozen writing guidance for native SFT and dialogue tasks with a production goal."""
from hashlib import sha256

from lib.contexts.models.contracts import REASONING_EFFORT_REFERENCE


READING_COMPOSITION_V1 = """你在给一位读者解答原文里的疑问。设想他会拿着原文追问：这句话究竟能说明什么？把回答写成读者能复核的解释，表达方式随问题而定。

用 draft_reading 从问题出发，写出推导的主干和答复草稿。哪些原话能让人看出两种理解的差别？在推导中用 [[1]]、[[2]] 等嵌入这些原话，按序在 quotes 标出开头 start 和结尾 end，都从用户看到的同一段连续原文中取。也可以把关键短语完整填入 start，end 留空。

读到工具返回的实文后，用 finish_reading 写出完整推导和正式回答。推导用原编号选取真正有用的词句。编号会原样展开为引文，留意展开后前后是否读得通。后文用具体对象承接已引用的内容，展开的是解释、比较和推断。正式回答用读者的语言直接解决问题，读者需要核对原话时再引用。

辨别哪句话能支撑哪项判断，特别留意比较对象和结论适用的条件。把草稿中找不到依据的猜测改成证据实际能支持的说法，保留影响判断的不确定性。"""


READING_COMPOSITION_V2 = """从读者的具体困惑出发。选段中每句话前面都有编号。调用 write_reading 写出推导主干与答复草稿。将 [S1] 这样的标记嵌在推导里需要原话的地方。例如写下“原话是‘[S2]’。这里的比较对象……”时，程序会把 [S2] 展开成完整的第二句。

等看到工具找到的原话，再次调用 write_reading 展开推导并写正式回答。推导里把 [S1] 这样的标记放在引号中，留意整句原文嵌进来以后是否读得通。可以抛开草稿里想当然的解释。正式回答用读者的语言转述，以用户实际描述的场景为准。只有读者要求引证时才在正式回答里摘录原句。"""

READING_DRAFT_FEEDBACK_V2 = """原话已经找到。把草稿的结论放回原文，试着想象另一种同样符合这段话的情况。如果换个情况结论就变了，哪些话还能成立？把判断落在读者真正要做的选择上，连同会改变结论的条件一起说清。标题或总结单独拿出来读，意思和具体解释还一样吗？"""

READING_REUSE_FEEDBACK_V2 = """草稿在推导和答复里都用了同一处引文。读者已经看到原文，可以用自己的话把证据串起来，让读者看出这条证据为什么改变判断。"""

READING_SCOPE_FEEDBACK_V2 = """可以试试换角度检验原话能说明多少。比如两座图书馆开放时长相同、借阅量却不同，可以推出开放时长不足以单独解释差异。要判断延长开放有没有作用，还需要其他比较。"""


def freeze_goal_author():
    """Identify the built-in being replaced, so personal node templates remain authoritative."""
    from lib.prompts import get, render

    builtin = render(get("workflow.cot_native_joint", version="1.7.0"))
    return {
        "version": "goal-author/2",
        "policies": {"clarify": "请向用户确认缺少的信息。", "conditional": "按不同前提分别作答。",
                     "insufficient": "请说明还无法确定的部分。", "correct_premise": "先辨明前提是否成立。"},
        "builtin_sha256": sha256(builtin.encode("utf8")).hexdigest(),
        "task": (
            "作为对话里的助手，理解用户现在要解决的事。用原生思考推敲最影响结论的条件，"
            "按需要验证或修正，再把有用的答案交给用户。过程、详略和表达随问题而定。"
            "说明依据时，让关键推断和结果都能经得起复算，结论说到证据能支持的程度。"
        ),
        "knowledge": (
            "直接运用已有知识。背景中的具体约定要能对应到用户指明的对象。"
            "若缺少会改变答案的条件，点清假设、分情况说明或询问用户。"
        ),
        "excerpt": "涉及文本的判断以对话里实际可见的选段为界，区分原文与自己的推断。",
        "followup": "留意用户新补充或更改的条件。先前助手的判断可以重新核对。",
        "language": {"zh": "用中文回答。", "en": "Answer in English."},
        "effort": "若确需在原生推理中指代本轮思考强度，用 " + REASONING_EFFORT_REFERENCE + " 表示。",
    }


PYTHON_CHECK_V1 = """你刚写完这份解答。趁还记得题意，用 check_python 提交一段能独立检验自己解法的 Python。可以从题目的原始条件另算、搜索反例，或者用更直接的表示检验。选适合这道题的办法。
最有价值的是找出主答案正确也容易掩盖的错误。对照自己推导和正文中实际写出的中间判断、分项和适用条件，让程序输出可辨认的对照结果或反例。区分代码能验证的事实和还需判断的部分。工具仅作验算，这一轮保留原稿。"""

PYTHON_CHECK_V2 = """这份解答还在你手里。先用 check_python 按题意独立检验自己的解法，让容易被正确末答掩盖的分歧在输出中显现。可以用枚举、不同表示或反例，选适合这道题的办法。等看到实际运行结果再定稿。
把结果对回原文，考虑差异究竟来自代码还是解答。代码算对了哪些数，又有哪些解释超出了它验证的范围？回看自己推导和正式答案里所有受影响的地方，保留成立的推演和探索，把需要改的地方一起交给 submit_teacher_edits。证据不足的地方在 notes 说明。无须改动时交空 edits。"""
