"""Select reviewed examples without copying drafts or evaluator feedback into labels."""
from hashlib import sha256

from ..domain.tutor_release import release_decision, training_pair


def release_examples(deliveries, decisions, save_image):
    seen_versions, seen_inputs, released_ids = set(), set(), set()
    for facts, question, image, answer in deliveries:
        key = facts["case_id"]
        version = key, facts["fingerprint"]
        if version in seen_versions:
            raise ValueError(f"Duplicate delivery: {key}")
        seen_versions.add(version)
        split, reason = release_decision(facts, decisions.get(version))
        audit = dict(facts, split=split, evidence=reason)
        row = None
        if split != "hold":
            identity = sha256((image or question.strip()).encode()).digest()
            if identity in seen_inputs or key in released_ids:
                raise ValueError(f"Duplicate exercise across released examples: {key}")
            seen_inputs.add(identity)
            released_ids.add(key)
            row = training_pair(question, answer, save_image(image) if image else None)
        yield audit, row
    if decisions.keys() - seen_versions:
        raise ValueError("Stale decision or missing run")
