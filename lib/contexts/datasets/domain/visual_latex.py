"""Portable, one-crop academic transcription records."""
import math
import re
from urllib.parse import urlsplit

from lib.contexts.documents.contracts import parse_latex
from .tutor_release import training_pair


RELEASE_FORMAT = "visual-latex/1"
SPLITS = ("train", "validation")
_INSTRUCTIONS = {
    "equation": r"公式，用 \[...\] 包围，并用 \tag{...} 保留可见编号",
    "table": r"表格，用 \begin{tabular}...\end{tabular} 保留行列、表头和单元格内容",
    "paragraph": "正文段落，保持原文、标点与阅读顺序，行内数学用 $...$ 包围",
}


def visual_latex_prompt(kind: str) -> str:
    """Same learner request for release creation and independent recognition."""
    if not isinstance(kind, str) or kind not in _INSTRUCTIONS:
        raise ValueError("Expected equation, table or paragraph")
    return f"请转录图片中可见的{_INSTRUCTIONS[kind]}。只输出对应的 LaTeX 源码，不翻译、不补写，不加解释或代码围栏。"


def visual_latex_issues(kind: str, transcript: str) -> list[str]:
    """Inspect a transcription without executing LaTeX or modifying the target."""
    source = transcript.strip()
    if not source:
        return ["empty_transcript"]
    issues = []
    try:
        if not parse_latex(source):
            issues.append("empty_latex")
    except ValueError as error:
        issues.append(str(error))
    if "```" in source:
        issues.append("code_fence")
    if re.search(r"<\|[\w-]+\|>|</?think>|\x00", source):
        issues.append("chat_tokens")
    if kind == "equation" and not (source.startswith(r"\[") and source.endswith(r"\]")):
        issues.append("expected_display_math")
    if kind == "table" and not (source.startswith(r"\begin{tabular}") and source.endswith(r"\end{tabular}")):
        issues.append("expected_tabular")
    elif kind == "table" and _unused_columns(source):
        issues.append("table_column_count_disagrees")
    if kind == "paragraph" and source.startswith("$$") and source.endswith("$$"):
        issues.append("paragraph_in_display_math")
    return issues


def _unused_columns(source):
    """Screen flat tables with a literal preamble. Leave nested/spanning structures to inspection."""
    header = re.match(r"\\begin\{tabular\}\s*\{([lcr| ]+)\}", source)
    if not header or any(token in source[header.end():] for token in (
            r"\begin", r"\multicolumn", r"\multirow", r"\verb", r"\cr", "%")):
        return False
    columns = len(re.findall("[lcr]", header[1]))
    body = source[header.end():-len(r"\end{tabular}")].replace(r"\&", "")
    widths = [line.count("&") + 1 for line in body.split(r"\\") if "&" in line]
    return bool(widths) and max(widths) != columns


def checked_region(source: dict) -> dict:
    """Validate the operator's inspection record and project only public source fields."""
    if not isinstance(source, dict) or source.get("verified") is not True:
        raise ValueError("Require a verified region")
    fields = ("id", "paper_id", "title", "url", "license", "image", "pdf", "kind", "latex", "split")
    for field in fields:
        if not isinstance(source.get(field), str) or not source[field].strip():
            raise ValueError(f"Missing {field}")
    record = {key: source[key].strip() for key in fields}
    if record["split"] not in SPLITS:
        raise ValueError("Expected train or validation")
    url = urlsplit(record["url"])
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        raise ValueError("Expected a public paper URL")
    if record["license"].casefold() in {"unknown", "n/a", "none", "未知"}:
        raise ValueError("Unknown paper license")
    page, box = source.get("page"), source.get("bbox")
    if type(page) is not int or page < 1:
        raise ValueError("Page numbering starts at 1")
    if (not isinstance(box, list) or len(box) != 4
            or any(type(n) not in (int, float) or not math.isfinite(n) for n in box)
            or not (0 <= box[0] < box[2] and 0 <= box[1] < box[3])):
        raise ValueError("Invalid PDF bbox")
    issues = visual_latex_issues(record["kind"], record["latex"])
    if issues:
        raise ValueError(f"Invalid LaTeX: {', '.join(issues)}")
    return dict(record, verified=True, page=page, bbox=box)


def transcription_pair(region: dict, image_path: str) -> dict:
    return training_pair(visual_latex_prompt(region["kind"]), region["latex"], image_path)
