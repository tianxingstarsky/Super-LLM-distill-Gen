"""Rules for run-scoped review notes, independent of training dialogue."""
from __future__ import annotations

import re


MAX_REVIEW_MESSAGES = 8
MAX_REVIEW_CHARS = 7200


def check_discussion_target(request_id: str, unit_id: str) -> None:
    for value in (request_id, unit_id):
        if (not isinstance(value, str) or len(value) > 256 or value != value.strip()
                or not value.isprintable()):
            raise ValueError("invalid_discussion_target")
    if not request_id:
        raise ValueError("invalid_discussion_target")


def check_discussion_message(text: str, reply_to: str) -> None:
    if (not isinstance(text, str) or not text.strip() or len(text) > 3000
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", text)):
        raise ValueError("invalid_discussion_text")
    if not isinstance(reply_to, str) or (reply_to and not re.fullmatch("[a-f0-9]{32}", reply_to)):
        raise ValueError("invalid_discussion_parent")


def review_message_ids(threads) -> list[str]:
    """Oldest eligible notes first. Keep each direct parent and fit nearer ancestors first."""
    selected = {}
    remaining = MAX_REVIEW_CHARS
    for thread in threads:
        required = [row for row in thread[:2] if row["id"] not in selected]
        if len(selected) + len(required) > MAX_REVIEW_MESSAGES or sum(row["size"] for row in required) > remaining:
            break
        for row in thread:
            if row["id"] in selected:
                continue
            if len(selected) >= MAX_REVIEW_MESSAGES or row["size"] > remaining:
                break
            selected[row["id"]] = True
            remaining -= row["size"]
    return list(selected)
