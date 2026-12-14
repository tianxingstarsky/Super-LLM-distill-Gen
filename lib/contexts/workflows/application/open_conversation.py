"""Prepare fact-locked dialogue variants from attributed, prechecked answer turns."""
from collections import Counter
from hashlib import sha256
import json

from lib.contexts.datasets.contracts import with_training_control
from ..domain.open_conversation import (
    QuestionPool, alignment_decisions, changed_language, question_key, user_variants,
)


def _sample_id(messages):
    payload = json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()
    return sha256(payload).hexdigest()


def _reply_key(turns):
    return tuple(question_key(reply) or reply for _, reply in turns)


class ExpandOpenConversations:
    """One user-author pass and at most one alignment pass for each training seed."""

    def __init__(self, model, *, variants, per_answer):
        if type(variants) is not int or not 0 <= variants <= 64:
            raise ValueError("Expected 0 to 64 variants per seed")
        if type(per_answer) is not int or per_answer < 1:
            raise ValueError("Expected a positive answer limit")
        self.model = model
        self.variants = variants
        self.per_answer = per_answer

    def run(self, seeds, write, *, exclude=frozenset()):
        """Read the same frozen seed file twice. Reserve all originals before authoring."""
        pool = QuestionPool()
        held = QuestionPool()
        seed_ids = set()
        counts = Counter()
        answers = Counter()
        held_answers = set()
        for seed in seeds():
            if seed.seed_id in seed_ids:
                raise ValueError(f"Duplicate seed ID {seed.seed_id}")
            seed_ids.add(seed.seed_id)
            first = seed.turns[0][0]
            if question_key(first) in pool.openings:
                raise ValueError(f"Repeated original opening at {seed.seed_id}")
            pool.reserve(first)
            if seed.split == "holdout":
                held.reserve(first)
                held_answers.update(_reply_key(seed.turns))
            else:
                answers[_reply_key(seed.turns)] += 1
        if not answers or max(answers.values()) > self.per_answer:
            raise ValueError("Need training seeds within the answer limit")
        if any(held_answers.intersection(replies) for replies in answers):
            raise ValueError("Shared original answer between training and holdout")
        if any(held.duplicate(first) for first in pool.openings - held.openings):
            raise ValueError("A training opening resembles a holdout")
        for seed in seeds():
            original = [question for question, _ in seed.turns]
            reply_key = _reply_key(seed.turns)

            def save(questions, status, **details):
                messages = seed.messages(questions)
                sample_id = _sample_id(messages)
                if status == "aligned" and sample_id in exclude:
                    status = "excluded"
                counts[status] += 1
                receipt = dict(seed_id=seed.seed_id, category=seed.category, source=seed.source,
                               sample_id=sample_id, status=status, **details)
                if status in {"seed", "aligned"}:
                    if status == "aligned":
                        pool.reserve(questions[0])
                        answers[reply_key] += 1
                    counts[seed.split] += 1
                    write(seed.split, with_training_control({"messages": messages}, "low"))
                    write(seed.split + "_index", receipt)
                else:
                    write("discarded", dict(receipt, questions=questions))

            save(original, "seed")
            if not self.variants or seed.split != "train" or answers[reply_key] >= self.per_answer:
                continue
            text, author, _ = self.model.request(seed.turns, count=self.variants)
            proposals, errors = user_variants(text, seed.turns, self.variants)
            counts.update(errors)
            review = None
            if proposals:
                votes, review, _ = self.model.request(seed.turns, variants=proposals)
                decisions = alignment_decisions(votes, len(proposals))
                for i, (questions, vote) in enumerate(zip(proposals, decisions, strict=True), 1):
                    if vote != "Y":
                        status = "misaligned" if vote == "N" else "unconfirmed"
                    elif changed_language(original, questions):
                        status = "language_change"
                    elif not seed.has_subject(questions[0]):
                        status = "subject_missing"
                    else:
                        status = pool.duplicate(questions[0]) or (
                            "answer_limit" if answers[reply_key] >= self.per_answer else "aligned")
                    save(questions, status, author=author, review=review, position=i)
            write("batches", dict(seed_id=seed.seed_id, author=author, review=review,
                                  submitted=len(proposals), invalid=dict(errors)))
        return dict(counts=counts, unique_training_replies=len(answers),
                    max_reply_frequency=max(answers.values()), variants=self.variants,
                    per_answer=self.per_answer)
