"""Compatibility entry points for archived Zhouyi branch jobs."""

from collections.abc import Iterable, Iterator

from ..domain.zhouyi import parse_zhouyi
from .custom_branches import BranchChat
from .zhouyi.legacy import applications
from .zhouyi_study import study_records


def generate(source: str, *, seed: int, options: dict, chat: BranchChat) -> Iterator[dict]:
    """Replay a version 1 recipe in the original order, including task IDs."""
    book = parse_zhouyi(source)
    include_study = options.get("study", True)
    model_questions = options.get("model_questions", False)
    count = options.get("cases", 2 * len(book.gua))
    if not include_study and (model_questions or not count):
        raise ValueError("branch_invalid_options")
    cases = applications(book, seed, count, chat)
    if not include_study:
        yield from cases
        return
    study = study_records(book, seed, ask=chat.text if model_questions else None)
    exercises = sum(2 * len(hexagram.lines) + 1 for hexagram in book.gua)
    yield from interleave(study, cases, count, len(book.chapters), exercises)


def interleave(study: Iterable, cases: Iterable, count: int, chapters: int, exercises: int) -> Iterator:
    """Space chapter readings and consultations throughout the exercise stream."""
    readings, consultations = iter(study), iter(cases)
    passages = [next(readings) for _ in range(chapters)]
    cases_used = chapters_read = 0
    for index, exercise in enumerate(readings):
        if cases_used < count and index >= cases_used * exercises // count:
            yield next(consultations)
            cases_used += 1
        if chapters_read < chapters and index >= chapters_read * exercises // chapters:
            yield passages[chapters_read]
            chapters_read += 1
        yield exercise
    yield from passages[chapters_read:]
    yield from consultations
