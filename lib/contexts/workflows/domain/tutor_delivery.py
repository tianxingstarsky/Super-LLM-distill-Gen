"""Observable language and tool-use evidence in tutor deliveries."""
import re

from .authored_task_contract import compile_task_contract


def tutor_instruction_echoes(question, messages, response):
    """Find copied clauses from this request, keeping reflection separate from quotation."""
    def normalized(text):
        return " ".join(text.casefold().split())

    source = set()
    for turn in messages:
        content = turn.get("content")
        if not isinstance(content, str):
            continue
        if turn["role"] == "user" and turn.get("name") == "workflow":
            # The following JSON contains observations about the exercise, not instructions.
            content = content.partition("\n")[0]
        elif turn["role"] != "system":
            continue
        for fragment in re.split(r"[。！？.!?；;，,\n]", content):
            clause = normalized(fragment)
            if len(re.findall(r"[\u4e00-\u9fff]", clause)) >= 8 or len(clause.split()) >= 5:
                source.add(clause)
    prompt = normalized(question)
    source = {clause for clause in source if clause not in prompt}
    matches = {}
    for field in ("reasoning_content", "content"):
        text = normalized(response.get(field) or "")
        copied = sorted(clause for clause in source if clause in text)
        if copied:
            matches[field] = copied
    return matches


# TeX command names, code and quoted material are neither the author's
# language nor evidence that the author claims to have executed anything.
_NON_PROSE = re.compile(
    r'(?ms)^[ \t]*>[^\n]*|```.*?```|~~~.*?~~~|`[^`\n]*`'
    r'|“[^”]*”|「[^」]*」|"[^"\n]*"|‘[^’]*’'
    r"|(?<!\w)'[^'\n]*'(?!\w)"
    r'|\$\$.*?\$\$|\$[^$\n]*\$|\\\(.*?\\\)|\\\[.*?\\\]|\\[a-zA-Z]+'
)


def _prose_language(text, *, min_chinese):
    chinese = len(re.findall(r"[\u4e00-\u9fff]", text))
    # A list of identifiers, units or technical terms is not English prose.
    english = (len(re.findall(r"\b[a-zA-Z]{2,}\b", text)) >= 3
               and re.search(r"\b(?:the|is|are|was|we|they|this|it|how|what|which|there|that|hence|therefore)\b",
                             text, re.I))
    if english and not chinese:
        return "en"
    if not english and chinese >= min_chinese:
        return "zh"
    return None


def _requested_language(question):
    if re.search(r"翻译|译成|双语|中英|英汉|bilingual|translat|(?:不要|不必)使?用|do not answer|don't answer",
                 question, re.I):
        return None
    contract = compile_task_contract({"prompt": [{"role": "user", "content": question}]})
    if contract["language_basis"] == "explicit_user":
        return contract["answer_language"]
    # Math questions also use "解答" or "solve" instead of "answer".
    if re.search(r"(?:英文|英语)(?:解答|作答|说明|解释)|(?:solve in|explain in|please use) English\b", question, re.I):
        return "en"
    if re.search(r"(?:中文|汉语)(?:解答|作答|说明|解释)|(?:solve in|explain in|please use) (?:Chinese|Mandarin)\b",
                 question, re.I):
        return "zh"
    if re.search(r"中文|英语|英文|汉语|\b(?:Chinese|English|Mandarin)\b", question, re.I):
        return None
    # Short prompts such as “求解” often consist almost entirely of math.
    return _prose_language(question, min_chinese=2) or contract["answer_language"]


_TOOL = r"(?:Python|check_python|calculate|工具|计算器|程序|代码|脚本|笔记本)"
_TOOL_CLAIM = re.compile(
    r"\b(?:tool|calculator|python)(?: checks?| results?| output)? "
    r"(?:confirms?|confirmed|verified|verifies|returned|showed)\b"
    r"|\b(?:I|we)(?: have|['’]ve)? (?:ran|executed|used|called|"
    r"(?:verified|checked|confirmed)\b[^,.;\n]{0,40} (?:using|with|in)) "
    r"(?:(?:the|a|my|our|this|that) )?(?:python|calculator|tool|code|script|program|notebook|check_python|calculate)\b"
    rf"|(?:已经?(?:用|使用|调用|运行|执行)|(?:运行|执行|调用|使用)了)\s*{_TOOL}"
    rf"|经\s*{_TOOL}\s*(?:验算|验证|复核|检验|核对|检查|计算)"
    rf"|(?:用|通过|运行)\s*{_TOOL}\s*(?:验算|验证|复核|检验|核对|检查|计算)(?:了|过|确认|无误)"
    rf"|{_TOOL}\s*(?:验算|验证|检查|输出|运行结果)?(?:确认|证实|返回了|显示了)", re.I)
_NONASSERTION = re.compile(
    r"\b(?:if|unless|suppose|whether|could|would|never|not|no|without|reviewer|student)\b|n['’]t\b"
    r"|如果|若|假设|是否|可以|可用|可通过|可$|没|未|并非|不能|无需|审查员|评审|学生", re.I)


def _tool_claim(prose):
    for sentence in re.split(r"(?<=[。；！？;?!\n])|(?<=\.)\s+", prose):
        claim = _TOOL_CLAIM.search(sentence)
        if (claim and not sentence.endswith(("?", "？"))
                and not _NONASSERTION.search(sentence[:claim.start()])):
            return claim[0]
    return None


def transition_claims(draft: str) -> list[str]:
    """Focus the review on equations left behind at a change of approach, without judging them."""
    return [m[1] for m in re.finditer(
        r"(?<!\$)(\$[^$\n]+=[^$\n]+\$)(?!\$)\s*(?:…|\.{3}|[，,。;；]\s*(?:换个|改用|换用|instead\b))",
        draft, re.I)]


def unfinished_relations(draft: str) -> list[str]:
    """Find closed math spans ending in a comparison with no right operand."""
    return [f"关系式 {m[0]} 缺少右侧内容，请补全并核对方向。" for m in re.finditer(
        r"(?<!\\)(\${1,2})\s*[\w{(\\][^$\n]*?(?:[<>=≤≥]|\\(?:leq?|geq?))\s*\1", draft)]


def disputed_delivery(question, draft, teacher_checks, feedback):
    """Check the handoff itself, including verification claims disputed by the reviewer."""
    issues = []
    if (not re.search(r"旧稿|原稿|上次|上轮|修订|改写|纠错|审查|previous draft", question, re.I)
            and re.search(r"旧稿中|修正旧稿|上轮审查|按审查意见|previous draft", draft, re.I)):
        issues.append("用户只收本题解答。请直接说明取舍依据，不讨论旧稿、返修过程或内部审查。")
    # Successful evaluation of an expression does not prove membership in a list.
    # Require a concrete disputed result in both sources, not a generic caveat.
    for line in draft.splitlines():
        if not re.search(r"与.{0,10}(?:所列|列出|列表|表中|上表|数列).{0,10}(?:吻合|一致|相符)", line):
            continue
        for check in teacher_checks:
            value = str(check.get("value", ""))
            if not re.fullmatch(r"-?\d+", value) or not re.search(r"=\s*" + value + r"(?![\d.])", line):
                continue
            number = r"(?<![\d.])" + value + r"(?![\d.])"
            if len(re.findall(number, draft)) != 1:
                continue
            if re.search(number + r"[^。！？\n]{0,24}(?:不出现|不在|未出现|没出现在|未列入)", feedback):
                issues.append(f"工具得到的 {value} 在稿中只出现在验算式里，审查也指出它未出现在列表中。"
                              "请按各自的定义和同组相邻项重新核对，不把算术正确当成与列表一致。")
    return issues


def delivery_issues(question: str, draft: str, teacher_checks: list) -> list[str]:
    """Use only this teacher's checks for this question. A receipt cannot prove scope."""
    issues = []
    prose = _NON_PROSE.sub(" ", draft)
    expected = _requested_language(_NON_PROSE.sub(" ", question))
    actual = _prose_language(prose, min_chinese=6)
    if expected and actual and expected != actual:
        language = {"zh": "中文", "en": "英文"}
        issues.append(f"解稿正文使用了{language[actual]}，请按题目要求用{language[expected]}交付推导和结论，保留必要的公式和术语。")
    if not any("value" in check for check in teacher_checks):
        claim = _tool_claim(prose)
        if claim:
            issues.append(f"稿中「{claim}」声称已使用工具，但本题没有教师成功调用工具的收据。"
                          "请删除该声明并给出可核对的推导，或实际验算后只说明已核实的范围。")
    return issues
