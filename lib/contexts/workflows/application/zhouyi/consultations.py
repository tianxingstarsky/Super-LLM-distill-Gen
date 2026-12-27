"""Offer a visitor and a local choice of readings to the dialogue director."""

from ...domain.zhouyi import parse_zhouyi
from ...domain.zhouyi.consultation import draw_visit
from ..document_branches import DocumentBranch, QuestionScenario

_GUIDANCE = (
    "把 scenario 当作来访者的生活处境，让本人用自然中文谈一件具体困惑。"
    "人物、出生时间地点和当下时间地点供取舍，相关条件由来访者说出来，后续可以补充或改变想法。"
    "结合历史和当前原文自主选择焦点，选卦爻时把卦名和爻位带进实际提问。"
    "也可以围绕同一段从不同角度继续设计新问题。把占例当作传统文化中的解读与反思。"
)


def prepare_consultations(source: str, seed: int) -> QuestionScenario:
    book = parse_zhouyi(source)

    def visit(focus: str, index: int) -> dict:
        visitor = draw_visit(seed, index)
        draws = {}
        for hexagram in book.gua:
            names = [line.name for line in hexagram.lines if line.quote in focus]
            if names:
                draws[hexagram.name] = names
        return {**visitor.circumstances(), "available_draws": draws}

    return QuestionScenario(_GUIDANCE, visit, frozenset({book.preamble.strip()}))


CONSULTATIONS = DocumentBranch(
    label="周易 · 多轮占例",
    description="上传完整《周易》底本。指导员模拟来访者、选取经文，回答时从全文检索，逐轮生成并评审。",
    version=1,
    prepare=prepare_consultations,
)
