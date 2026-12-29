"""Locate attribution-only edits without licensing changes to the underlying claims."""
import re

from lib.domain.knowledge_voice import _READING_REQUEST
from lib.domain.training_surface import _VISIBLE_ARTICLE_BLOCK, training_surface_issue
from .native_cot import native_instruction_scope_evidence


# Only known framing can be removed. Negations, quantities, conditions and
# everything outside these spans must survive the model's literal patch.
_FRAME = re.compile(
    r"(?:根据|按照|依据|结合|据|从|按)(?:你|用户|系统|教师)?(?:所给|提供|给出|给定|给|上述|所提供)?的?"
    r"(?:资料|材料|原文|文档|上下文|价目表)(?:中|里)?(?:可以|能|可)?(?:看出|得知|推算|计算|判断|显示|可知)?"
    r"|(?:这份|这段|给定的|所给的|提供的)?(?:资料|材料|原文|文档)(?:里|中)?"
    r"(?:明确|直接)?(?:显示|指出|给出|规定|写明|表明|提到|说明|说|记载|可知)"
    r"|(?:按照|根据|遵循)?(?:后台|隐藏的?|内部)?(?:系统提示词?|开发者提示词?|后台指令)"
    r"(?:的要求|要求(?:我)?|指示(?:我)?|规定|所说)?"
    r"|\b(?:according to|based on|from) (?:the )?(?:provided |supplied |given )"
    r"(?:materials?|documents?|context|sources?)\b"
    r"|\b(?:the )?(?:source material|material|document|system prompt) "
    r"(?:(?:explicitly|clearly) )?(?:says|states|indicates|shows|requires)(?: that)?\b",
    re.I,
)

# A detached aside about hiding the source, never a sentence about its contents.
# Constrain the entire paragraph, including the quoted noun, before allowing removal.
_PRIVATE_ASIDE = re.compile(
    r"^(?:I (?:should(?:n't| not)|must(?:n't| not)|won't) (?:mention|refer to) "
    r'(?:the )?["“]?(?:规则文档|资料|材料|文档|source|document|materials?)["”]?'
    r"(?: as (?:visible|provided) material)?\.(?: Just use the (?:rules|facts) directly\.)?"
    r"|(?:我)?(?:不应(?:该)?|不能|不要)提(?:到|及)?(?:提供的|所给的)?(?:资料|材料|文档|规则文档)。)"
    r"(?=\n|$)", re.I | re.M,
)

# Match a complete instruction about the wording of a private attribution.
# The phrase inside its quotes is not an independent, removable frame.
_WORDING_ASIDE = re.compile(
    r"(?:^|(?<=[。！？；\n]))[ \t]*(?:(?:我要|我得)?注意[，：: ]*)?(?:我)?(?:不要|别|不能|不应当?|避免)"
    r"(?:在(?:回答|答复|答案)中)?(?:说|提及|提到|用|使用|写|出现)"
    r"[ \t]*[\"“‘「'](?:根据|依据|据|参考|从)?(?:给定的?|所给的?|提供的?)?"
    r"(?:材料|资料|检索结果|文档|上下文)(?:中|里|显示|指出|可知)?[\"”’」']"
    r"(?:(?:之类(?:的)?|这(?:类|样的|种))(?:话|说法|字眼|措辞|表述)?)?"
    r"(?:[，,][ \t]*直接(?:把知识用起来|运用知识|用知识(?:回答|作答)))?[。！]"
    r"(?:直接(?:讲|说|回答|作答)(?:[\u4e00-\u9fff]{0,4}知识)?[。！])?"
)
_RETRIEVAL_FRAME = re.compile(
    r"(?m)^(?:关键|检索到的|补充)(?:材料|资料|片段)[：:][ \t]*(?:\r?\n|$)"
    r"|(?:^|(?<=[.!?。！？])|(?<=[.!?。！？] ))(?i:in the (?:given|provided|supplied) text)[：:][ \t]*"
    r"|(?:在|(?<![\w》」”]))(?:检索(?:到|返回)的|给定的|所给的|上述)?"
    r"(?:资料|材料|检索结果|检索片段)(?:中|里)(?!的|心|面|加入|添加|含有)"
    r"(?:(?:明确)?(?:写到|写道|提到|指出|显示|记载|写明|说明|给出|说)|"
    r"(?=[，,：:「“\"《]|只(?:写|提|有[^，。！？\n]{0,6}[字句行段章篇])|"
    r"[\u4e00-\u9fff]{1,6}(?:出现|确实|写到|提到|记载|引作|指出)))"
    r"[ \t，,：:]*"
)
_QUOTED = re.compile(r'「[^」\n]*」|“[^”\n]*”|‘[^’\n]*’|"[^"\n]*"|《[^》\n]*》|『[^』\n]*』')
_GUIDANCE_ASIDE = re.compile(r"(?:^|(?<=[。！？\n]))这(?:也)?是指导员(?:明确)?要求的。")
_WORDING_CUE = re.compile(r"(?:不要|不能|避免|不应|别)(?:说|出现|提到|写|声称|使用)\s*$")
_SOURCE_LABEL = re.compile(r"(?:根据|依据|参考|据|从)(?:给定的?|给出的?|所给的?|提供的?)?(?:材料|资料|文档|上下文)")
_SOURCE_ISSUE = re.compile(
    r"(?:(?:关于|至于)[^，。！？；\n:：]{1,32})?在(?:给出的|提供的|所给的)(?:资料|材料)(?:里|中)[：:]"
    r"|(?:资料|材料)(?:里|中)就是(?:这|那)么(?:写|断|标|记|说)的[。]?"
)


def _conditional(prefix):
    return re.search(r"若|假如|如果|例如|比如|\bif\b", re.split(r"[。！？\n]", prefix)[-1], re.I)


def preserves_quoted_text(before, after, *, visible="", instructions="", answer=""):
    """Protect evidence in order, including quoted words supplied by the user."""
    quoted = _QUOTED.findall(before)
    revised = _QUOTED.findall(after)
    if quoted == revised:
        return True
    required = []
    for match in _QUOTED.finditer(before):
        words = match[0][1:-1]
        # Private instructions can be quoted with an ASCII final full stop.
        private = ("教师资料" in words and words.rstrip("。.") in instructions)
        wording = _SOURCE_LABEL.fullmatch(words) and _WORDING_CUE.search(before[:match.start()])
        if (match[0][0] != "《" and (private or wording)
                and words not in visible and words not in answer):
            continue
        required.append(match[0])
    if required == quoted:
        return False
    # An author can name a work or term already used in both channels when
    # replacing the aside. No newly invented citation or missing evidence.
    index = 0
    for quote in revised:
        if index < len(required) and quote == required[index]:
            index += 1
        elif not quote[1:-1] or quote[1:-1] not in before or quote[1:-1] not in answer:
            return False
    return index == len(required)


def attribution_findings(issues, reasoning, question, answer, contract):
    """Only a uniquely locatable source label can be sent for a second edit."""
    findings = []
    visible = "\n".join(m["content"] for m in question if isinstance(m.get("content"), str))
    for item in issues:
        quote = item["quote"]
        if not quote or reasoning.count(quote) != 1 or quote in visible or quote in answer:
            return []
        finding = {"field": "reasoning", "issue": "knowledge_source_attribution", "quote": quote}
        if not _SOURCE_ISSUE.fullmatch(quote):
            # A reported placeholder before a verifiable passage locator can
            # only be omitted. Do not guess the intended title or touch the
            # quoted locator. The author must confirm this exact omission.
            match = re.fullmatch(r'出自(《[a-z]{2,32}》)["“「]([\u4e00-\u9fff]{4,32})["”」]那一段', quote)
            evidence = "\n".join(s for s in (contract.get("evidence_quotes") or []) if isinstance(s, str))
            if (not match or len(issues) != 1 or not re.search("占位|讹字", item["reason"])
                    or match[1][1:-1] in visible + answer + evidence or reasoning.count(match[1]) != 1
                    or match[2] not in re.sub("[「」]", "", evidence)):
                return []
            finding["exact_replacement"] = quote.replace(match[1], "")
        findings.append(finding)
    return findings


def damaged_character_finding(reasoning, answer):
    """Only one unknown CJK character with context in both channels is repairable."""
    if reasoning.count("\ufffd") != 1:
        return None
    left, right = reasoning.split("\ufffd")
    if not left or not right or any("\ufffd" in m[0] for m in _QUOTED.finditer(reasoning)):
        return None
    def pairs(text):
        return set(re.findall(r"(?=([\u4e00-\u9fff]{2}))", text))

    common = pairs(reasoning) & pairs(answer)
    options = {b for a, b in common if a == left[-1]} | {a for a, b in common if b == right[0]}
    if options:
        return {"field": "reasoning", "issue": "native_reasoning_invalid_encoding", "quote": "\ufffd",
                "characters": sorted(options)}
    return None


def _private_frames(text, users, answer):
    """Keep cited words and named works immutable, even if they contain cues."""
    protected = [m.span() for m in _QUOTED.finditer(text)]
    asides = [m.span() for m in _WORDING_ASIDE.finditer(text)
              if m[0] not in users and not any(a <= m.start() < b for a, b in protected)
              and not any(q[0][1:-1] in users or q[0][1:-1] in answer for q in _QUOTED.finditer(m[0]))]
    if "指导员" not in users:
        asides.extend(m.span() for m in _GUIDANCE_ASIDE.finditer(text)
                      if not any(a <= m.start() < b for a, b in protected))
    spans = list(asides)
    for match in _RETRIEVAL_FRAME.finditer(text):
        if match[0].strip().casefold() in users.casefold() or any(a < match.end() and b > match.start()
                                          for a, b in protected + asides):
            continue
        prefix = text[:match.start()].rstrip()
        if prefix.endswith(("》", "」", "”")) or _conditional(prefix):
            continue
        spans.append(match.span())
    return spans, protected


def _fabricated_delivery(answer, users):
    """A fixed answer cannot be patched via a reasoning-only tool."""
    if re.search(r"(?:我|这里)(?:已[经]?|刚才)?(?:给|提供|发|附|上传)|\bI (?:sent|provided|attached)\b", users, re.I):
        return False
    return any(match[0].casefold() not in users.casefold() for match in re.finditer(
        r"(?:^|[。！？\n.?!]\s*)(?:按(?:照)?|根据|依据)(?:你|用户)(?:给出?|提供|发来)的(?:资料|材料|文档|价目表)"
        r"|\b(?:according to|based on) (?:the )?(?:documents?|materials?|files?) you (?:provided|sent|attached)\b",
        answer, re.I))


def knowledge_edit_scope(reasoning, question, contract, public_system_positions=(), *, answer="", version=1):
    """Return an issue and the exact editable spans. All cited facts stay fixed."""
    users = "\n".join(m["content"] for m in question if m.get("role") == "user"
                      and isinstance(m.get("content"), str))
    if not users or _VISIBLE_ARTICLE_BLOCK.search(users) or _READING_REQUEST.search(users):
        return None, []
    if _fabricated_delivery(answer, users):
        return "knowledge_answer_false_attribution", []
    issue = training_surface_issue(reasoning, "", visible_messages=question, contract=contract,
        learning_goal="knowledge_application", knowledge_application_voice_version=3,
        protocol_version=2, public_system_positions=public_system_positions)
    if not issue:
        issue = next((item["issue"] for item in native_instruction_scope_evidence(
            reasoning, question, public_system_positions=public_system_positions)
            if item["disposition"] == "block"), None)
    spans, protected = _private_frames(reasoning, users, answer) if version == 2 else ([], [])
    visible = users.casefold()
    for match in _FRAME.finditer(reasoning):
        phrase = match[0]
        if phrase.casefold() in visible:
            continue
        preceding = reasoning[:match.start()].rstrip()
        if version == 2 and phrase == "原文说" and re.match(r"了?什么", reasoning[match.end():]):
            # A question about the meaning of a passage is not a claim
            # attributed to a hidden document.
            continue
        if version == 2 and (preceding.endswith(("》", "」", "”"))
                or any(a < match.end() and b > match.start() for a, b in protected + spans)):
            continue
        if preceding and preceding[-1].isalnum() and not phrase.startswith(("根据", "按照", "依据")):
            # A named attribution such as "Python 文档显示" must not lose its subject.
            continue
        # A named subject (e.g. a price schedule) is not in itself a claim
        # that the user attached anything. A fabricated delivery is different.
        if "价目表" in phrase and not re.search(r"(?:你|用户)(?:给|提供)", phrase):
            continue
        if not issue and re.search(r"上下文|(?:材料|资料)说明书", phrase + reasoning[match.end():match.end()+1]):
            continue
        if not issue and re.search(r"系统提示|后台指令|开发者提示|system prompt", phrase, re.I):
            continue
        if _conditional(preceding):
            continue
        spans.append((match.start(), match.end() + len(re.match(r"[ \t，,：:]*", reasoning[match.end():])[0])))
    spans.extend(match.span() for match in _PRIVATE_ASIDE.finditer(reasoning)
                 if match[0].casefold() not in visible)
    return issue or ("knowledge_source_attribution" if spans else None), sorted(spans)


def check_edit_scope(reasoning, edits, spans):
    """Compare each edit separately. Context needed for a unique match is immutable."""
    for edit in edits:
        old, new = edit["old_text"], edit["new_text"]
        start = reasoning.index(old)
        end = start + len(old)
        allowed = [(a, b) for a, b in spans if start <= a < b <= end]
        if not allowed:
            raise ValueError("knowledge_edit_outside_attribution")
        # Permit dropping punctuation next to the removed framing, not changing
        # numbers, signs, prose, or the rest of a quoted sentence.
        parts = []
        cursor = start
        for a, b in allowed:
            parts.append(reasoning[cursor:a])
            cursor = b
        retained = "".join(parts) + reasoning[cursor:end]
        if new != retained and not (start == allowed[0][0] and new == retained.lstrip(" \t，,：:")) and not (
                end == allowed[-1][1] and new == retained.rstrip(" \t，,：:")):
            raise ValueError("knowledge_edit_claim_changed")
