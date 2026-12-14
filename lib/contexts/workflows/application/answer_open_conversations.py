"""Answer independent conversations one turn at a time, using only their user turns."""
from collections import Counter
from itertools import islice

from lib.contexts.datasets.contracts import formal_answer_record, paired_training_records, with_training_control
from lib.prompts.open_qa import OPEN_QA_VERSION, batch_messages

from ..domain.open_conversation import numbered_replies, question_key
from ..domain.open_qa import checked_facts
from .open_conversation import _sample_id
from .guide_open_conversation import NATIVE_OPEN_VERSION, guide_open_conversation


def answer_batch(model, facts, conversations):
    """Each item is a sequence of user utterances. Keep malformed outputs for review."""
    samples = [dict(messages=[], receipts=[], status="pending") for _ in conversations]

    def request(items, review):
        messages = batch_messages(facts, [item["messages"] for item in items], review=review)
        text, key, _ = model.complete(messages, review=review, version=f"open-qa/{OPEN_QA_VERSION}")
        for index, (item, reply) in enumerate(zip(items, numbered_replies(text, len(items)), strict=True), 1):
            item["receipts"].append(dict(key=key, position=index))
            if not reply:
                item["status"] = "invalid_numbering"
            elif review:
                item["status"] = {"Y": "accepted", "N": "rejected"}.get(reply, "unconfirmed")
            else:
                item["messages"].append(dict(role="assistant", content=reply))

    for turn in range(max(map(len, conversations))):
        active = []
        for item, questions in zip(samples, conversations, strict=True):
            if item["status"] == "pending" and turn < len(questions):
                item["messages"].append(dict(role="user", content=questions[turn]))
                active.append(item)
        if not active:
            break
        request(active, False)
    ready = [item for item in samples if item["status"] == "pending"]
    if ready:
        request(ready, True)
    return samples


class AnswerOpenConversations:
    """Write fresh replies and keep all unmatched or unreviewed conversations out of training."""

    def __init__(self, model, *, facts, batch_size, per_answer, guided_rounds=2, guided_version=NATIVE_OPEN_VERSION):
        if type(batch_size) is not int or not 1 <= batch_size <= 64:
            raise ValueError("Expected 1 to 64 independent dialogues per request")
        if type(per_answer) is not int or per_answer < 1:
            raise ValueError("Expected a positive answer limit")
        self.model = model
        self.facts = checked_facts(facts)
        self.batch_size = batch_size
        self.per_answer = per_answer
        if guided_rounds is not None and (type(guided_rounds) is not int or not 0 <= guided_rounds <= 10):
            raise ValueError("invalid_guided_review_rounds")
        self.guided_rounds = guided_rounds
        self.version = guided_version if guided_rounds is not None else f"open-qa/{OPEN_QA_VERSION}"

    def run(self, seeds, write, *, exclude=frozenset()):
        source = seeds()
        seen_ids, seen_questions = set(), set()
        answers, counts = Counter(), Counter()
        while batch := list(islice(source, self.batch_size)):
            for item in batch:
                key = tuple(question_key(q) or q for q in item.questions)
                if item.seed_id in seen_ids or key in seen_questions:
                    raise ValueError(f"Duplicate conversation or seed ID at {item.seed_id}")
                seen_ids.add(item.seed_id)
                seen_questions.add(key)
            if self.guided_rounds is None:
                samples = answer_batch(self.model, self.facts, [item.questions for item in batch])
            else:
                samples = (guide_open_conversation(self.model, self.facts, seed.questions, self.guided_rounds,
                                                   version=self.version)
                           for seed in batch)
            for item, sample in zip(batch, samples, strict=True):
                messages = sample["messages"]
                sample_id = _sample_id(formal_answer_record({"messages": messages})["messages"])
                status = sample["status"]
                replies = tuple(question_key(m["content"]) or m["content"] for m in messages[1::2])
                if status == "accepted":
                    if sample_id in exclude:
                        status = "excluded"
                    elif answers[replies] >= self.per_answer:
                        status = "answer_limit"
                receipt = dict(seed_id=item.seed_id, sample_id=sample_id, status=status,
                               receipts=sample["receipts"])
                if status == "accepted":
                    answers[replies] += 1
                    counts["train"] += 1
                    if self.guided_rounds is None:
                        write("train", with_training_control({"messages": messages}, "low"))
                    else:
                        full, direct = paired_training_records({"messages": messages})
                        write("train", full)
                        write("train.answer-only", direct)
                        receipt["line"] = counts["train"]
                    write("train_index", receipt)
                else:
                    counts[status] += 1
                    write("discarded", dict(receipt, messages=messages))
        if not seen_ids:
            raise ValueError("Missing conversations")
        return dict(counts=counts, unique_training_replies=len(answers),
                    max_reply_frequency=max(answers.values(), default=0),
                    batch_size=self.batch_size, per_answer=self.per_answer)
