"""Automatic admission of plain visual transcripts after receipt authentication."""
import re
from typing import Iterable
from unicodedata import category, normalize

from .paper_table import assess_table_agreement, table_evidence


# Fold typographic ligatures only. NFKC would also flatten scripts like ².
_LIGATURES = str.maketrans(dict(zip("ﬀﬁﬂﬃﬄ", ("ff", "fi", "fl", "ffi", "ffl"))))
_WORD = re.compile(r"(?<![\w\x02\u00ad-])\w+(?:-\w+)*(?![\w\x02\u00ad-])")
_WRAP = re.compile(r"(?<![\w-])(\w+(?:-\w+)*)-[ \t]*\n[ \t]*(\w+(?:-\w+)*)(?![\w-])")
_STYLING = re.compile(r"\\(?:textit|textbf|emph|texttt|textrm)\{([^{}]+)\}")
_ESCAPE = re.compile(r"\\([%#&_$])")


def _letters(text):
    return normalize("NFC", text.translate(_LIGATURES)).replace("\r\n", "\n").replace("\r", "\n")


def unbroken_words(pages: Iterable[str]) -> frozenset[str]:
    """Collect intact spellings from the same paper, never joining across lines."""
    return frozenset(match[0] for page in pages for match in _WORD.finditer(_letters(page)))


def _spellings(match):
    return match[1] + match[2], match[1] + "-" + match[2]


def relevant_words(spaced_text, word_forms):
    return sorted({word for match in _WRAP.finditer(_letters(spaced_text))
                   for word in _spellings(match) if word in word_forms})


def _plain_latex(transcript):
    """Only interpret markup whose visible characters are unambiguous."""
    text = _STYLING.sub(r"\1", _letters(transcript))
    if re.search(r"[\\$#&%{}_^\x00]", _ESCAPE.sub("", text)):
        return None
    text = _ESCAPE.sub(r"\1", text).replace("~", " ")
    return text.replace("---", "—").replace("--", "–").replace("''", "”").replace("\x60\x60", "“")


def _reading(eligible, reason, evidence):
    return {"eligible": eligible, "reason": reason, "evidence": evidence}


def _uncertain(reason, evidence):
    return dict(_reading(False, reason, evidence), comparable=False)


def _text_reference(program):
    """Evaluate PDF evidence before using any model-proposed characters."""
    if not program or program.get("status") != "extracted":
        return _uncertain("missing_source", "缺少原 PDF 的独立字符提取结果。")
    spaced = _letters(program.get("spaced_text") or program.get("layout") or "").strip()
    glyphs = "".join(_letters(program.get("text") or "").split())
    native = glyphs.replace("\x02", "-").replace("\u00ad", "-")
    if not native.strip() or not spaced or "(cid:" in spaced or any(
            category(c) in {"Co", "Cf", "Cn", "Cs"} or c == "\ufffd" or (not c.isprintable() and not c.isspace())
            for c in native + spaced):
        return _uncertain("unreadable_source", "PDF 字符或版面稿缺失，或出现无法验证的字符映射。")
    if program.get("contains_math") is not False or any(category(c) in {"Sm", "No"} for c in spaced):
        return _uncertain("inline_math", "行内数学或上下标的二维位置尚未独立验证。")
    if native != "".join(spaced.split()):
        return _uncertain("source_disagreement", "PDFium 字符顺序与版面文字不一致，无法确定可靠的全文。")
    # PDFium flags both line wrapping and real hyphens with U+0002. Never
    # drop one just because the visual draft proposes a plausible word.
    words = set(program.get("word_forms", ()))
    wraps = list(_WRAP.finditer(spaced))
    for match in wraps:
        joined, hyphenated = _spellings(match)
        split_at = len("".join(spaced[:match.end(1)].split()))
        if (not (match[1][-1].isalpha() and match[2][0].isalpha())
                or (joined in words) == (hyphenated in words)
                or (joined in words and glyphs[split_at] == "-")):
            return _uncertain("ambiguous_hyphen", f"跨行词 {hyphenated} 在同篇论文中缺少唯一的完整拼写依据。")
    source = _WRAP.sub(lambda match: next(word for word in _spellings(match) if word in words), spaced)
    return {"comparable": True, "text": " ".join(source.split()), "joins": len(wraps)}


def source_blocker(kind, program):
    """Training only. Skip only when no output can satisfy the independent verifier."""
    if kind == "table":
        return table_evidence(program)[1]
    if kind == "equation":
        return _reading(False, "unverified_structure", "独立公式仍需核实二维排版与符号。")
    reference = _text_reference(program)
    if not reference["comparable"]:
        reference.pop("comparable")
        return reference
    return None


def assess_text_agreement(program, transcript):
    """Compare both independent PDF views with the model. No fuzzy threshold."""
    reference = _text_reference(program)
    if not reference["comparable"]:
        return reference
    expected = reference["text"]
    visible = _plain_latex(transcript)
    if visible is None:
        return _uncertain("unverified_markup", "转录包含尚不能逐字核对的 LaTeX 结构或未转义的保留字符。")
    if " ".join(visible.split()) != expected:
        return dict(_reading(False, "text_mismatch", "转录与独立提取的原文在字符、标点或分词上存在差异。"),
                    comparable=True)
    evidence = (f"PDFium 字符与版面文字一致，转录逐字匹配 {len(expected)} 个字符，"
                f"保留数字与标点，同文完整拼写确认了 {reference['joins']} 处跨行词。")
    return dict(_reading(True, "exact_text", evidence), comparable=True)


def assess_transcription(draft: dict) -> dict:
    """Evaluate an authenticated reading. The caller verifies model receipts first."""
    quality = draft.get("readability", {})
    final = quality.get("final", {})
    strata = final.get("strata", {})
    if any(item.get("status") != "clear" or item.get("issues") for item in (final, strata)):
        return _reading(False, "unclear_image", "重渲染或模型缩图后仍缺少清晰可读的证据。")
    encoder = quality.get("encoder", {})
    if encoder.get("status") != "matched" or not strata.get("grid") or encoder.get("grid") != strata["grid"]:
        return _reading(False, "unconfirmed_grid", "尚未确认实际视觉网格与清晰度检查使用的网格相同。")
    if draft.get("decision") == "insufficient_evidence":
        assessment = assess_text_agreement(draft.get("program"), draft.get("transcript") or "")
        if not assessment["comparable"]:
            assessment.pop("comparable")
            return assessment
    if (draft.get("status") != "unverified" or draft.get("issues") != [] or draft.get("finish_reason") != "stop"
            or not draft.get("comparison") or draft.get("decision") not in {"retained", "revised", "exact"}
            or not (draft.get("visual_draft") or "").strip() or not (draft.get("transcript") or "").strip()):
        return _reading(False, "incomplete_comparison", "转录或双稿核对未完成，或仍存在未解决的结构问题。")
    if draft["kind"] == "table":
        if draft["decision"] == "exact":
            return _reading(False, "incomplete_comparison", "表格必须完成双稿校订。")
        if (draft["decision"] == "retained"
                and draft.get("model_transcript", draft["transcript"]) != draft["visual_draft"]):
            return _reading(False, "draft_changed", "保留表格初稿的决定与校订稿不符。")
        return assess_table_agreement(draft.get("program"), draft["transcript"])
    if draft["kind"] != "paragraph":
        return _reading(False, "unverified_structure", "公式层级或表格行列尚无完整的独立核验证据。")
    if draft["decision"] in {"retained", "exact"} and draft["transcript"] != draft["visual_draft"]:
        return _reading(False, "draft_changed", "保留初稿的决定与实际交付文本不符。")
    assessment = assess_text_agreement(draft.get("program"), draft["transcript"])
    assessment.pop("comparable")
    return assessment
