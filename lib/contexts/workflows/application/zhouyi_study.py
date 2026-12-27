"""Produce grounded Zhouyi exercises in source order."""

from collections.abc import Iterator
from random import Random

from ..domain.zhouyi import Zhouyi
from .zhouyi.reading import close_reading
from .zhouyi.recitation import Ask, recitation, recitation_prompts as _recitation_prompts
from .zhouyi.structure import compare, line_change


def study_records(book: Zhouyi, seed: int = 0, *, ask: Ask | None = None) -> Iterator[dict]:
    """Recite each chapter, study every line twice and compare each hexagram once."""
    rng = Random(seed)
    recitations = [recitation(book, chapter, index, rng) for index, chapter in enumerate(book.chapters, 1)]
    if ask:
        _recitation_prompts(recitations, ask)
    yield from recitations
    for index, hexagram in enumerate(book.gua):
        for line in hexagram.lines:
            yield close_reading(hexagram, line, rng)
            yield line_change(book, hexagram, line, rng)
        # Half-circle offsets avoid self-pairs and reverse duplicates.
        other = book.gua[(index + rng.randrange(1, 32)) % len(book.gua)]
        yield compare(hexagram, other, rng)
