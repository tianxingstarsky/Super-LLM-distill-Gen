"""Plan a single consultation without drafting either side of the conversation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from random import Random
from typing import TypeVar

from .fiction import SCENES, STYLES, VisitorProfile, draw_profile
from .source import Hexagram, Yao, Zhouyi


@dataclass(frozen=True)
class Visit:
    profile: VisitorProfile
    scene: str
    style: str
    turns: int

    def circumstances(self) -> dict:
        return {"fictional": True, "profile": asdict(self.profile), "scene": self.scene, "style": self.style}


@dataclass(frozen=True)
class ConsultationCase(Visit):
    hexagram: Hexagram
    line: Yao
    changed: Hexagram

    def conditions(self) -> dict:
        """Facts available to the question author before a conversation starts."""
        return {
            **self.circumstances(),
            "turns": self.turns,
            "hexagram": self.hexagram.number,
            "hexagram_name": self.hexagram.name,
            "position": self.line.position,
            "line_name": self.line.name,
        }

    def metadata(self) -> dict:
        """Teacher evidence and source provenance, kept out of question planning."""
        return {
            **self.conditions(),
            "changed": self.changed.number,
            "changed_name": self.changed.name,
            "quote": self.line.quote,
            "start": self.line.start,
            "end": self.line.end,
        }


_Item = TypeVar("_Item")


def _draw(items: Sequence[_Item], seed: str, index: int) -> _Item:
    """Pick by absolute index from successive independently shuffled cycles."""
    cycle, slot = divmod(index, len(items))
    return Random(f"{seed}:{cycle}").sample(items, len(items))[slot]


def draw_visit(seed: int, index: int) -> Visit:
    """Draw only the visitor. The director can choose an appropriate passage later."""
    if type(index) is not int or index < 0:
        raise ValueError("zhouyi_invalid_case_index")
    visitor = Random(f"zhouyi:visitor:{seed}:{index}")
    return Visit(
        profile=draw_profile(visitor),
        scene=_draw(SCENES, f"zhouyi:scenes:{seed}", index),
        style=visitor.choice(STYLES),
        turns=visitor.choice((2, 3, 3, 4)),
    )


def consultation_case(
    book: Zhouyi,
    *,
    seed: int = 0,
    index: int = 0,
    hexagram: int | str | None = None,
    position: int | None = None,
) -> ConsultationCase:
    """Draw by zero-based index, optionally fixing a hexagram or one-based line.

    Each group of 64 unrestricted draws visits every hexagram once. Its six
    visits in 384 draws cover all six lines. With a fixed hexagram every six
    draws cover those lines. Profiles and scenes are independent of the draw.
    """
    visitor = draw_visit(seed, index)
    if hexagram is None:
        original = _draw(book.gua, f"zhouyi:hexagrams:{seed}", index)
        visit = index // len(book.gua)
    else:
        original = book.get(hexagram)
        visit = index
    if position is None:
        line = _draw(original.lines, f"zhouyi:lines:{seed}:{original.number}", visit)
    else:
        line = original.line(position)

    return ConsultationCase(
        profile=visitor.profile,
        scene=visitor.scene,
        style=visitor.style,
        turns=visitor.turns,
        hexagram=original,
        line=line,
        changed=book.changed(original.number, line.position),
    )
