"""Map PP-DocLayoutV3 detections and native character boxes to PDF-point regions."""
import re

_FIXED_FACE = re.compile(r"courier|nimbusmon|consolas|mono|cmtt|cmuntt|inconsolata|sourcecodepro|firacode", re.I)

_PARAGRAPHS = {"text", "abstract", "figure_title", "paragraph_title", "doc_title",
               "reference_content", "footnote"}


def _kind(label):
    if label in _PARAGRAPHS:
        return "paragraph"
    if label in ("image", "chart"):
        return "figure"
    return {"display_formula": "equation", "table": "table"}.get(label, "other")


def _area(rect):
    left, top, right, bottom = rect
    return max(right - left, 0) * max(bottom - top, 0)


def _intersection(a, b):
    return (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))


def _union(boxes):
    left, top, right, bottom = zip(*boxes)
    return min(left), min(top), max(right), max(bottom)


def _contains(box, glyph):
    x = (glyph[0] + glyph[2]) / 2
    y = (glyph[1] + glyph[3]) / 2
    return box[0] <= x < box[2] and box[1] <= y < box[3]


def _attach_numbers(regions, numbers):
    """A right-aligned tag can sit below the last baseline of a long equation."""
    for tag in numbers:
        tag_left, tag_top, _, tag_bottom = tag["bbox"]
        tag_height = tag_bottom - tag_top
        candidates = []
        for row in regions:
            if row["kind"] != "equation" or "number" in row:
                continue
            left, top, right, bottom = row["bbox"]
            gap = max(0, top - tag_bottom, tag_top - bottom)
            if tag_left >= (left + right) / 2 and gap < tag_height and tag_left - right <= 8 * tag_height:
                distance = abs(tag_top + tag_bottom - top - bottom) / 2
                candidates.append((gap + distance, row))
        if candidates:
            _, formula = min(candidates, key=lambda item: item[0])
            formula["bbox"] = _union((formula["bbox"], tag["bbox"]))
            formula["number"] = True
        else:
            regions.append(tag)


def _primary_blocks(detection, page):
    sx, sy = page[2] / detection["size"][0], page[3] / detection["size"][1]
    blocks, tags = [], []
    for box in detection["boxes"]:
        label = box["label"]
        if label == "inline_formula":
            continue
        left, top, right, bottom = box["coordinate"]
        rect = _intersection((left * sx, top * sy, right * sx, bottom * sy), page)
        if not _area(rect):
            continue
        if label == "reference" and any(row["label"] == "reference_content"
                                        and _contains(box["coordinate"], row["coordinate"])
                                        for row in detection["boxes"]):
            continue
        target = tags if label == "formula_number" else blocks
        target.append(dict(kind=_kind(label), label=label, score=box["score"], bbox=rect))

    _attach_numbers(blocks, tags)
    for row in blocks:
        box = row["bbox"]
        for other in blocks:
            if row is other or _area(_intersection(box, other["bbox"])) < .92 * _area(box):
                continue
            if (_area(other["bbox"]), other["score"]) > (_area(box), row["score"]):
                break
        else:
            yield row


def _snap_to_glyphs(row, page, glyphs):
    box = row["bbox"]
    members = [(g, face) for g, face in glyphs if _contains(box, g)]
    if row["kind"] == "equation" and members and not row.get("number"):
        # Code listings and example input/output blocks can look like equations.
        fixed_width = sum(bool(_FIXED_FACE.search(face)) for _, face in members)
        if fixed_width >= len(members) / 2:
            row = dict(row, kind="other", label="monospaced_display")
    owned = [g for g, _ in members]
    if owned and row["kind"] == "paragraph":
        box = _union(owned)
    elif owned:
        # Native glyphs don't account for table rules and fraction bars.
        box = _union([box, *owned])
    left, top, right, bottom = box
    pad = 2 if row["kind"] in ("table", "equation") else .55
    region = _intersection((left - 1.5, top - pad, right + 1.5, bottom + pad), page)
    return {**row, "bbox": list(region)}


def paper_regions(detection, width, height, glyphs):
    """Keep inline mathematics in its parent and avoid double-counting nested boxes."""
    page = (0, 0, width, height)
    regions = [_snap_to_glyphs(row, page, glyphs) for row in _primary_blocks(detection, page)]
    # Snapping to a line can turn overlapping detections into an exact
    # parent/child pair. Retain the child for audit, not as another target.
    for index, row in enumerate(regions):
        if row["kind"] != "paragraph":
            continue
        box = tuple(row["bbox"])
        for sibling, parent in enumerate(regions):
            if sibling == index or parent["kind"] != "paragraph":
                continue
            outer = tuple(parent["bbox"])
            if _intersection(box, outer) == box and (box != outer or sibling < index):
                row.update(kind="other", label="nested_duplicate")
                break
    return regions
