"""Read the received Zhouyi in source order without rewriting the quoted text.

Offsets are Python character indices in the supplied string. All positions and
hexagram numbers use the traditional one-based numbering, bottom line first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_APPENDICES = ("繫辭上", "繫辭下", "說卦", "序卦", "雜卦")
_TRIGRAMS = {
    "乾": "九九九",
    "兌": "九九六",
    "離": "九六九",
    "震": "九六六",
    "巽": "六九九",
    "坎": "六九六",
    "艮": "六六九",
    "坤": "六六六",
}
_TITLE = re.compile(
    r"^《([^《》\r\n]+)第([一二三四五六七八九十]+)》|^《(" + "|".join(_APPENDICES) + r")》(?=\r?$)", re.M
)
_OPENING = re.compile(r"(?:\r?\n)?([䷀-䷿])(.下.上)\r?\n([^\r\n]+)")
_LINE = re.compile(r"^([初上][六九]|[六九][二三四五])[：、]([^\r\n]+)", re.M)
_XIANG = re.compile(r"\s*《象》曰：([^\r\n]+)")


def _line_index(position: int) -> int:
    if type(position) is not int or not 1 <= position <= 6:
        raise ValueError("zhouyi_invalid_line_position")
    return position - 1


@dataclass(frozen=True)
class Chapter:
    name: str
    title: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Yao:
    position: int
    name: str
    text: str
    quote: str
    start: int
    end: int


@dataclass(frozen=True)
class Hexagram(Chapter):
    number: int
    symbol: str
    lower: str
    upper: str
    judgment: str
    lines: tuple[Yao, ...]

    @property
    def polarities(self) -> str:
        return _TRIGRAMS[self.lower] + _TRIGRAMS[self.upper]

    def line(self, position: int) -> Yao:
        return self.lines[_line_index(position)]

    def differing_positions(self, other: Hexagram) -> list[int]:
        """List changed positions from the bottom line upwards."""
        return [
            position
            for position, (left, right) in enumerate(zip(self.polarities, other.polarities), 1)
            if left != right
        ]

    def xiang(self, position: int) -> tuple[str, int, int]:
        """Locate the exact 小象 only when requested by a reading exercise."""
        line = self.line(position)
        if self.number == 1:
            # 乾 collects 大象, six 小象 and 用九 in a single paragraph.
            paragraph = _XIANG.search(self.text)
            if not paragraph:
                raise ValueError("unexpected_qian_xiang")
            sentences = list(re.finditer(r"[^。]+。", paragraph[1]))
            if len(sentences) != 8:
                raise ValueError("unexpected_qian_xiang")
            sentence = sentences[position]
            quote = sentence[0]
            start = self.start + paragraph.start(1) + sentence.start()
        else:
            match = _XIANG.match(self.text, line.end - self.start)
            if not match:
                raise ValueError(f"missing_xiang:{self.name}:{line.name}")
            quote = match[1]
            start = self.start + match.start(1)
        return quote, start, start + len(quote)


@dataclass(frozen=True)
class Zhouyi:
    preamble: str
    gua: tuple[Hexagram, ...]
    appendices: tuple[Chapter, ...]

    @property
    def chapters(self) -> tuple[Chapter, ...]:
        return self.gua + self.appendices

    def get(self, key: int | str) -> Hexagram:
        if type(key) is int and 1 <= key <= len(self.gua):
            return self.gua[key - 1]
        for gua in self.gua:
            if key == gua.name or (key in ("坎", "習坎") and gua.number == 29):
                return gua
        raise KeyError(key)

    def changed(self, key: int | str, position: int) -> Hexagram:
        """Change exactly one line, leaving the other five intact."""
        index = _line_index(position)
        original = self.get(key).polarities
        new_line = "六" if original[index] == "九" else "九"
        changed = original[:index] + new_line + original[index + 1 :]
        return next(gua for gua in self.gua if gua.polarities == changed)


def _ordinal(number: int) -> str:
    digits = " 一二三四五六七八九"
    tens, ones = divmod(number, 10)
    prefix = "" if not tens else ("十" if tens == 1 else digits[tens] + "十")
    return prefix + (digits[ones] if ones else "")


def _hexagram(text: str, title: re.Match, end: int, number: int) -> Hexagram:
    name, ordinal, _ = title.groups()
    opening = _OPENING.match(text, title.end(), end)
    if not opening or ordinal != _ordinal(number):
        raise ValueError(f"zhouyi_invalid_heading:{number}")
    symbol, pair, judgment = opening.groups()
    lower, upper = pair[0], pair[2]
    if (
        ord(symbol) != ord("䷀") + number - 1
        or lower not in _TRIGRAMS
        or upper not in _TRIGRAMS
        or not judgment.startswith(f"《{name}》")
    ):
        raise ValueError(f"zhouyi_inconsistent_heading:{number}")
    # 文言 re-quotes lines with 曰. 用九 and 用六 are separate passages,
    # never additional moving lines. All remain in the full chapter text.
    lines = tuple(
        Yao(index, line[1], line[2], line[0], line.start(), line.end())
        for index, line in enumerate(_LINE.finditer(text, opening.end(), end), 1)
    )
    hexagram = Hexagram(
        name=name,
        title=title[0],
        text=text[title.start() : end],
        start=title.start(),
        end=end,
        number=number,
        symbol=symbol,
        lower=lower,
        upper=upper,
        judgment=judgment,
        lines=lines,
    )
    polarities = hexagram.polarities
    expected = (
        "初" + polarities[0],
        *(polarity + rank for polarity, rank in zip(polarities[1:5], "二三四五")),
        "上" + polarities[5],
    )
    if tuple(line.name for line in lines) != expected:
        raise ValueError(f"zhouyi_inconsistent_lines:{number}")
    return hexagram


def parse_zhouyi(text: str) -> Zhouyi:
    """Split the complete received edition, including all five appendices."""
    titles = list(_TITLE.finditer(text))
    if len(titles) != 64 + len(_APPENDICES) or tuple(title[3] for title in titles[64:]) != _APPENDICES:
        raise ValueError("zhouyi_incomplete_chapters")
    ends = [title.start() for title in titles[1:]] + [len(text)]
    hexagrams = tuple(_hexagram(text, titles[index], ends[index], index + 1) for index in range(64))
    if len({gua.polarities for gua in hexagrams}) != 64 or len({gua.name for gua in hexagrams}) != 64:
        raise ValueError("zhouyi_duplicate_hexagram")
    appendices = tuple(
        Chapter(title[3], title[0], text[title.start() : end], title.start(), end)
        for title, end in zip(titles[64:], ends[64:])
    )
    return Zhouyi(text[: titles[0].start()], hexagrams, appendices)
