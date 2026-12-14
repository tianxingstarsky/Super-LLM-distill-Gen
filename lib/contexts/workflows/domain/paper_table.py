"""Independent admission for flat, single-baseline PDF tables. No TeX execution."""
from statistics import median
import re

_LIGATURES = str.maketrans(dict(zip("ﬀﬁﬂﬃﬄ", ("ff", "fi", "fl", "ffi", "ffl"))))
_LITERAL = re.compile(r"(?:[a-zA-Z0-9 .,()\[\]+/!:;?-]|\\[#%_&$])+")


def _weight(name):
    """Recognize explicit text weights only. Math fonts and unsupported styles abstain."""
    font = name.split("+")[-1].lower()
    if re.search("math|symbol|ital|oblique", font):
        return None
    if font.endswith(("-medi", "bold", "boldmt")):
        return True
    if font.endswith(("-regu", "regular", "roman", "romanpsmt")):
        return False
    return None


def _source_grid(glyphs):
    """Require the same open column gaps on every row, before looking at the answer."""
    if not glyphs:
        return None
    em = median(g["bottom"] - g["top"] for g in glyphs)
    lines = []
    for g in sorted(glyphs, key=lambda g: g["bottom"]):
        if (em <= 0 or not .9 * em <= g["bottom"] - g["top"] <= 1.1 * em
                or g["x0"] >= g["x1"] or not g["text"].translate(_LIGATURES).isascii()
                or not g["text"].isprintable()):
            return None
        if not lines or g["bottom"] - lines[-1][0]["bottom"] > .85 * em:
            lines.append([])
        elif g["bottom"] - lines[-1][0]["bottom"] > .12 * em:
            return None  # superscript, subscript or mixed baselines
        lines[-1].append(g)

    rows, extents = [], []
    for line in lines:
        row = []
        right = None
        for glyph in sorted(line, key=lambda g: g["x0"]):
            bold = _weight(glyph["fontname"])
            if bold is None:
                return None
            gap = None if right is None else (glyph["x0"] - right) / em
            if gap is None or gap > .45:
                if len(row) == len(extents):
                    extents.append([glyph["x0"], glyph["x1"]])
                row.append(("", bold))
            elif gap < -.15 or row[-1][1] != bold:
                return None
            right = glyph["x1"]
            span = extents[len(row) - 1]
            span[0], span[1] = min(span[0], glyph["x0"]), max(span[1], right)
            space = " " if gap is not None and .15 < gap <= .45 else ""
            row[-1] = (row[-1][0] + space + glyph["text"].translate(_LIGATURES), bold)
        rows.append(row)
    if len(rows) < 2 or len(extents) < 2 or any(len(row) != len(extents) for row in rows):
        return None
    if any(b[0] - a[1] <= .45 * em for a, b in zip(extents, extents[1:])):
        return None
    return rows


def _latex_grid(transcript):
    """Read only literal tabular cells. No spans, nested tables or math substitutions."""
    from pylatexenc.latexwalker import LatexWalker, LatexWalkerError

    try:
        nodes, _, _ = LatexWalker(transcript.strip(), tolerant_parsing=False).get_latex_nodes()
    except LatexWalkerError:
        return None
    if len(nodes) != 1 or getattr(nodes[0], "environmentname", None) != "tabular":
        return None
    args = getattr(nodes[0].nodeargd, "argnlist", None)
    if not args or args[0] is None:
        return None
    spec = args[0].latex_verbatim()
    if not re.fullmatch(r"\{[|lcr ]+\}", spec):
        return None
    width = len(re.findall("[lcr]", spec))
    rows, row, field = [], [], ""
    for node in nodes[0].nodelist:
        token = node.latex_verbatim()
        if token.strip() in {r"\hline", r"\toprule", r"\midrule", r"\bottomrule"}:
            if row or field.strip():
                return None
        elif token in ("&", r"\\"):
            cell = field.strip()
            bold = re.fullmatch(r"\\textbf\{([^{}]+)\}", cell)
            literal = " ".join((bold[1] if bold else cell).split())
            if not _LITERAL.fullmatch(literal) or "--" in literal:
                return None
            row.append((literal.replace("\\", ""), bool(bold)))
            field = ""
            if token == r"\\":
                if len(row) != width:
                    return None
                rows.append(row)
                row = []
        else:
            field += token
    return None if row or field.strip() else rows


def table_evidence(program):
    """Can the PDF alone substantiate a complete, rectangular text table?"""
    if not program or program.get("status") != "extracted":
        return None, dict(eligible=False, reason="missing_source", evidence="表格缺少独立的 PDF 文字层。")
    source = _source_grid(program.get("table_glyphs"))
    if not source:
        return None, dict(eligible=False, reason="unverified_structure", evidence="未能独立确认表格行列、字重或字形。")
    visible = "".join(text.replace(" ", "") for row in source for text, bold in row)
    if visible != "".join(program.get("text", "").translate(_LIGATURES).split()):
        return None, dict(eligible=False, reason="source_disagreement", evidence="PDFium 字符顺序与逐格原文字形不一致。")
    return source, None


def assess_table_agreement(program, transcript):
    """Require exact cell text and bold emphasis in the independent source grid."""
    source, problem = table_evidence(program)
    if problem:
        return problem
    grid = _latex_grid(transcript)
    if not grid or (len(grid), len(grid[0])) != (len(source), len(source[0])):
        return dict(eligible=False, reason="table_grid_mismatch", evidence="LaTeX 表格行列无法与完整字框网格逐格对应。")
    for i, (expected, actual) in enumerate(zip(source, grid), 1):
        for j, (left, right) in enumerate(zip(expected, actual), 1):
            if left != right:
                return dict(eligible=False, reason="table_cell_mismatch", evidence=f"表格第 {i} 行第 {j} 列文字或粗体标记与原文不符。")
    height, width = len(grid), len(grid[0])
    return dict(eligible=True, reason="exact_table",
                evidence=f"PDFium 与字框顺序一致，{height} 行 × {width} 列共 {height * width} 格，"
                         "含表头、数字、标点与粗体逐格匹配。未验证表格边框和划线。")
