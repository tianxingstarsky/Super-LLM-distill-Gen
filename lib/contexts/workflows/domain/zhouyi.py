"""Read the received Zhouyi in source order without rewriting the quoted text.

Offsets are Python character indices in the supplied string. All positions and
hexagram numbers use the traditional one-based numbering, bottom line first.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


_APPENDICES = ("繫辭上", "繫辭下", "說卦", "序卦", "雜卦")
_TRIGRAMS = {
    "乾": "九九九", "兌": "九九六", "離": "九六九", "震": "九六六",
    "巽": "六九九", "坎": "六九六", "艮": "六六九", "坤": "六六六",
}
_TITLE = re.compile(r"^《([^《》\r\n]+)第([一二三四五六七八九十]+)》|^《(" + "|".join(_APPENDICES) + r")》(?=\r?$)", re.M)
_OPENING = re.compile(r"(?:\r?\n)?([䷀-䷿])(.下.上)\r?\n([^\r\n]+)")
_LINE = re.compile(r"^([初上][六九]|[六九][二三四五])[：、]([^\r\n]+)", re.M)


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
        if type(position) is not int or not 1 <= position <= 6:
            raise ValueError("zhouyi_invalid_line_position")
        original = self.get(key).polarities
        new_line = "六" if original[position - 1] == "九" else "九"
        changed = original[:position - 1] + new_line + original[position:]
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
    if (ord(symbol) != ord("䷀") + number - 1 or lower not in _TRIGRAMS or upper not in _TRIGRAMS
            or not judgment.startswith(f"《{name}》")):
        raise ValueError(f"zhouyi_inconsistent_heading:{number}")
    # 文言 re-quotes lines with 曰. 用九 and 用六 are separate passages,
    # never additional moving lines. All remain in the full chapter text.
    lines = tuple(Yao(index, line[1], line[2], line[0], line.start(), line.end())
                  for index, line in enumerate(_LINE.finditer(text, opening.end(), end), 1))
    gua = Hexagram(name, title[0], text[title.start():end], title.start(), end,
                   number, symbol, lower, upper, judgment, lines)
    polarities = gua.polarities
    expected = ("初" + polarities[0], *(p + n for p, n in zip(polarities[1:5], "二三四五")), "上" + polarities[5])
    if tuple(line.name for line in lines) != expected:
        raise ValueError(f"zhouyi_inconsistent_lines:{number}")
    return gua


def parse_zhouyi(text: str) -> Zhouyi:
    """Split the complete received edition, including all five appendices."""
    titles = list(_TITLE.finditer(text))
    if len(titles) != 64 + len(_APPENDICES) or tuple(t[3] for t in titles[64:]) != _APPENDICES:
        raise ValueError("zhouyi_incomplete_chapters")
    ends = [title.start() for title in titles[1:]] + [len(text)]
    gua = tuple(_hexagram(text, titles[n], ends[n], n + 1) for n in range(64))
    if len({g.polarities for g in gua}) != 64 or len({g.name for g in gua}) != 64:
        raise ValueError("zhouyi_duplicate_hexagram")
    appendices = tuple(Chapter(title[3], title[0], text[title.start():end], title.start(), end)
                       for title, end in zip(titles[64:], ends[64:]))
    return Zhouyi(text[:titles[0].start()], gua, appendices)
