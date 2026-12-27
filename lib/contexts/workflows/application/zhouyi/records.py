"""Shared rendering for study questions and provenance records."""

from collections.abc import Iterable

from ...domain.zhouyi import Hexagram

Turn = tuple[str, str]


def study_record(branch: str, key: str, turns: Iterable[Turn], **metadata) -> dict:
    messages = [
        {"role": role, "content": content}
        for pair in turns
        for role, content in zip(("user", "assistant"), pair, strict=True)
    ]
    return {"id": f"zhouyi-{branch}-{key}", "branch": branch, "messages": messages, "metadata": metadata}


def position_label(position: int) -> str:
    return f"第{'一二三四五六'[position - 1]}爻"


def trigram_pair(hexagram: Hexagram) -> str:
    return f"{hexagram.lower}下{hexagram.upper}上"


def polarity(hexagram: Hexagram, position: int) -> str:
    return "阳" if hexagram.polarities[position - 1] == "九" else "阴"
