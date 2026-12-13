"""Select reviewed examples without copying drafts or evaluator feedback into labels."""
from hashlib import sha256
import re

from ..domain.tutor_release import release_decision, training_pair


_GEOMETRY_REQUESTS = {
    "illustrated": "请先用分层的静态 SVG 画出题图和辅助线，再给出完整解答，说明构造在推导中的作用。",
    "text": "请只用文字和公式给出完整解答，说明用到的几何关系，让我不用另画图也能看懂。",
}


def _geometry_request(facts, question, identity, split, pairs):
    key = facts["case_id"]
    pair, variant = facts.get("geometry_pair"), facts.get("geometry_variant")
    if (facts["task"] != "olympiad-vision" or not isinstance(pair, str)
            or not re.fullmatch(r"[0-9a-f]{64}", pair)
            or not isinstance(variant, str) or variant not in _GEOMETRY_REQUESTS):
        raise ValueError(f"Invalid geometry pair for {key}")
    # Only the other view of this exact exercise can share its input and split.
    origin = key, identity, sha256(question.encode()).digest(), split
    original, variants = pairs.setdefault(pair, (origin, set()))
    if origin != original or variant in variants:
        raise ValueError(f"Duplicate or inconsistent geometry pair for {key}")
    variants.add(variant)
    return question + "\n\n" + _GEOMETRY_REQUESTS[variant], len(variants) == 2


def release_examples(deliveries, decisions, save_image):
    seen_versions, seen_inputs, released_ids = set(), set(), set()
    geometry_pairs = {}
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
            paired = False
            if "geometry_pair" in facts or "geometry_variant" in facts:
                question, paired = _geometry_request(facts, question, identity, split, geometry_pairs)
                if not image:
                    prompt = sha256(question.strip().encode()).digest()
                    if prompt in seen_inputs:
                        raise ValueError(f"Duplicate geometry prompt for {key}")
                    seen_inputs.add(prompt)
            if not paired and (identity in seen_inputs or key in released_ids):
                raise ValueError(f"Duplicate exercise across released examples: {key}")
            seen_inputs.add(identity)
            released_ids.add(key)
            row = training_pair(question, answer, save_image(image) if image else None)
        yield audit, row
    if decisions.keys() - seen_versions:
        raise ValueError("Stale decision or missing run")
