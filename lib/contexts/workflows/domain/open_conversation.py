"""Keep variations of a question separate from newly authored conversations."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re
import unicodedata

from lib.domain.workflow_quality import text_issue


@dataclass(frozen=True)
class OpenQuestions:
    seed_id: str
    questions: tuple[str, ...]

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict) or set(row) != {"seed_id", "questions"}:
            raise ValueError("Expected seed_id and questions only")
        questions = row["questions"]
        if (text_issue(row["seed_id"]) or not isinstance(questions, list) or not questions
                or any(text_issue(q) or "<|" in q for q in questions)):
            raise ValueError("Expected an ID and non-empty user utterances")
        return cls(row["seed_id"], tuple(questions))


def numbered_replies(text, count):
    """A malformed batch must never shift an answer onto a different question."""
    parts = re.split(r"(?m)^[ \t]*\[(\d+)\][ \t]*", text.strip())
    if parts[0] or parts[1::2] != [str(i) for i in range(1, count + 1)]:
        return [None] * count
    return [None if text_issue(part) or "<|" in part else part.strip() for part in parts[2::2]]


def question_key(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in text if ch.isalnum() or ch in "+-=%<>/")


_ROLE = re.compile(r"^(?:[-*#•]|[0-9]+[.)、]|(?:助手|用户|问|答|user|assistant|system|tool)\s*[:：])", re.I)
_HAN = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[a-zA-Z]{2,}")


def _language(text):
    # An isolated product name in either script does not establish a language change.
    han = len(_HAN.findall(text))
    words = len(_LATIN.findall(text))
    if words >= 5 or (words >= 3 and not han):
        return "latin"
    if han >= 2 and words < 3:
        return "zh"
    return None


def changed_language(original, variant):
    for first, second in zip(original, variant, strict=True):
        expected, actual = _language(first), _language(second)
        if expected and actual and expected != actual:
            return True
    return False


def user_variants(text, turns, count):
    """Never splice malformed groups into separate examples or fill missing turns."""
    proposals = []
    discarded = Counter()
    seen = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        utterances = [part.strip() for part in re.split(r"[|｜]", line)]
        if len(utterances) != len(turns):
            discarded["turn_count"] += 1
            continue
        if any(not question_key(u) or _ROLE.match(u) or "<|" in u or u.startswith(("\x60", "[", "{"))
               for u in utterances):
            discarded["invalid_utterance"] += 1
            continue
        key = tuple(map(question_key, utterances))
        if key in seen:
            discarded["duplicate_proposal"] += 1
        elif len(proposals) >= count:
            discarded["over_limit"] += 1
        else:
            proposals.append(utterances)
            seen.add(key)
    return proposals, discarded


def alignment_decisions(text, count):
    """Only a single explicit positive vote for the matching row can admit it."""
    decisions = {}
    for line in text.splitlines():
        match = re.fullmatch(r"\s*([0-9]{1,5})[.、:：)]?\s+([YN])\s*", line, re.I)
        if match:
            index = int(match[1])
            if 1 <= index <= count:
                decisions[index] = match[2].upper() if index not in decisions else None
    return [decisions.get(i) for i in range(1, count + 1)]


@dataclass(frozen=True)
class DialogueSeed:
    seed_id: str
    category: str
    source: str
    split: str
    turns: tuple[tuple[str, str], ...]
    opening_any: tuple[str, ...] = ()

    @classmethod
    def parse(cls, row):
        required = {"seed_id", "category", "source", "split", "turns"}
        if not isinstance(row, dict) or set(row) - {"opening_any"} != required:
            raise ValueError("Expected seed_id, category, source, split and turns")
        if any(not isinstance(row[k], str) or not row[k].strip() for k in required - {"turns"}):
            raise ValueError("Missing seed attribution")
        if row["split"] not in {"train", "holdout"}:
            raise ValueError("Unknown seed split")
        turns = row["turns"]
        if not isinstance(turns, list) or not turns or any(
            not isinstance(pair, list) or len(pair) != 2 or any(
                not isinstance(s, str) or not s.strip() or "<|" in s for s in pair
            ) for pair in turns
        ) or not question_key(turns[0][0]):
            raise ValueError("Expected non-empty [user, assistant] text pairs")
        cues = row.get("opening_any", [])
        if not isinstance(cues, list) or any(not isinstance(x, str) or not question_key(x) for x in cues):
            raise ValueError("Expected a list of non-empty opening cues")
        seed = cls(**{**row, "turns": tuple(map(tuple, turns)), "opening_any": tuple(cues)})
        if not seed.has_subject(turns[0][0]):
            raise ValueError("The original opening does not mention any specified cue")
        return seed

    def has_subject(self, opening):
        text = question_key(opening)
        return not self.opening_any or any(question_key(cue) in text for cue in self.opening_any)

    def messages(self, questions):
        messages = []
        for question, (_, answer) in zip(questions, self.turns, strict=True):
            messages.extend([{"role": "user", "content": question},
                             {"role": "assistant", "content": answer}])
        return messages


class QuestionPool:
    """Reserve original openings before sampling. Compare only overlapping short-text trigrams."""

    def __init__(self):
        self.openings = set()
        self._postings = defaultdict(list)
        self._sizes = []

    @staticmethod
    def _grams(key):
        return {key[i:i+3] for i in range(len(key) - 2)}

    def duplicate(self, question):
        key = question_key(question)
        if key in self.openings:
            return "same_opening"
        if len(key) >= 8:
            grams = self._grams(key)
            common = Counter(i for gram in grams for i in self._postings.get(gram, ()))
            for i, overlap in common.items():
                if overlap / (len(grams) + self._sizes[i] - overlap) >= 0.80:
                    return "similar_opening"
        return None

    def reserve(self, question):
        key = question_key(question)
        self.openings.add(key)
        if len(key) >= 8:
            grams = self._grams(key)
            for gram in grams:
                self._postings[gram].append(len(self._sizes))
            self._sizes.append(len(grams))
