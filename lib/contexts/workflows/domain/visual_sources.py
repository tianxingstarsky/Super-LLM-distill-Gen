"""Portable image references carried by visual dialogue records."""
import re

MAX_VISUAL_IMAGES = 8


def valid_visual_reference(reference: str) -> bool:
    return isinstance(reference, str) and bool(
        re.fullmatch(r"images/[0-9a-f]{64}\.(?:png|jpe?g|webp)", reference))
