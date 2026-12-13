"""Locate discrepancies between a simple labelled SVG and explicit geometric claims.

Drawing coordinates provide review evidence, never a proof or a verdict. An empty
list also covers unsupported drawings, ambiguous labels and unrecognised claims.
"""
import math
import re
from cmath import phase
from xml.etree import ElementTree as ET


_TRIANGLE = r"(?:△|Δ|\\triangle)\s*([A-Z]{3})(?![A-Za-z])"
_PAIR = re.compile(_TRIANGLE + r"\s*(∽|∼|\\sim|≅|≌|\\cong)\s*" + _TRIANGLE)
_EXTENSION = re.compile(
    r"(?<![A-Za-z])([A-Z])\$?(?:\s*=\s*[(（][^()（）\n]{1,80}[)）]\$?\s*[,，]?)?"
    r"\s*位?在\s*(?:射线|线段)?\s*\$?([A-Z]{2})\$?\s*的?\s*(反向)?延长线(?:上)?"
)
_BASE = re.compile(
    r"[上下]?底(?:边)?\s*\$?([A-Z]{2})\$?\s*的?各段\s*[（(]"
    r"(\s*[A-Z]{2}(?:\s*[、,，]\s*[A-Z]{2})+\s*)[）)]"
)


def _number(value: str) -> float:
    number = float(value)
    if not abs(number) <= 1e6 or 0 < abs(number) < 1e-6:
        raise ValueError("unsupported drawing coordinates")
    return number


def _drawing(svg):
    """Use explicit point markers and polygon vertices, never text as coordinates."""
    if len(svg) > 200_000 or "<!" in svg:
        return {}, []
    root = ET.fromstring(svg)
    vertices, labels, descriptions = set(), {}, []
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        attrs = node.attrib
        if (tag not in {"svg", "g", "desc", "title", "rect", "circle", "polygon", "text",
                        "line", "polyline", "path", "ellipse"}
                or (tag == "svg") != (node is root)
                or attrs.keys() & {"transform", "style", "rotate", "dx", "dy", "display", "visibility"}):
            return {}, []
        if tag == "circle" and 0 < _number(attrs["r"]) <= 6:
            vertices.add(complex(_number(attrs["cx"]), _number(attrs["cy"])))
        elif tag == "polygon":
            coords = iter(map(_number, attrs["points"].replace(",", " ").split()))
            vertices.update(complex(x, y) for x, y in zip(coords, coords, strict=True))
        elif tag == "text" and re.fullmatch("[A-Z]", (name := (node.text or "").strip())):
            if name in labels:
                return {}, []
            anchor = complex(_number(attrs["x"]), _number(attrs["y"]))
            labels[name] = anchor, _number(attrs.get("font-size", "16"))
        elif tag == "desc" and node.text:
            descriptions.append(node.text)

    points = {}
    for name, (anchor, size) in labels.items():
        nearby = [v for v in vertices if abs(v - anchor) <= 1.8 * size]
        if len(nearby) == 1:
            points[name] = nearby[0]
    if len(set(points.values())) != len(points):
        return {}, []
    return points, descriptions


def _triangle(points, names):
    vertices = [points[name] for name in names]
    angles, sides = [], []
    for i, corner in enumerate(vertices):
        a, b = vertices[i - 1], vertices[i - 2]
        angles.append(math.degrees(abs(phase((a - corner) / (b - corner)))))
        sides.append(abs(a - b))
    return angles, sides


def _correspondence(points, left, relation, right):
    if len(set(left)) < 3 or len(set(right)) < 3:
        return
    a, u = _triangle(points, left)
    b, v = _triangle(points, right)
    # A distorted sketch alone cannot establish a permutation. Require a unique
    # match of the unordered angles and a clear conflict in the stated order.
    for angles in (sorted(a), sorted(b)):
        if angles[0] < 3 or min(angles[1] - angles[0], angles[2] - angles[1]) < 5:
            return
    if any(abs(x - y) > 1 for x, y in zip(sorted(a), sorted(b))):
        return
    if relation in {"≅", "≌", r"\cong"} and any(
        not math.isclose(x, y, rel_tol=0.02) for x, y in zip(sorted(u), sorted(v))
    ):
        return
    if any(abs(x - y) > 4 for x, y in zip(a, b)):
        def degrees(values):
            return "、".join(f"{x:.2f}°" for x in values)
        return f"按图中顶点顺序，{left} 的角为 {degrees(a)}，{right} 为 {degrees(b)}。请核对对应顺序。"


def _direction(points, name, segment, reverse):
    a, b = segment
    if a == b:
        return
    position = (points[name] - points[a]) / (points[b] - points[a])
    t = position.real
    if abs(position.imag) <= 0.01 and (t > 1.03 if reverse else t < -0.03):
        return (f"图中 {name} 约在 {a}+t({b}−{a})，t={t:.4f}。"
                f"从 {a} 到 {b} 的该方向应满足 " + ("t<0。" if reverse else "t>1。"))


def _membership(points, segment, parts):
    a, b = segment
    if a == b:
        return
    offsets = {}
    for name in dict.fromkeys(re.findall("[A-Z]", parts)):
        position = (points[name] - points[a]) / (points[b] - points[a])
        nearest = min(1, max(0, position.real))
        if abs(position - nearest) > 0.05:
            offsets[name] = abs(position - nearest) * abs(points[b] - points[a])
    if offsets:
        distances = "、".join(f"{name} 为 {offset:.2f}" for name, offset in offsets.items())
        return f"图中所列端点到线段 {segment} 的最短距离（SVG 坐标单位）{distances}。请核对各段归属。"


def corrected_relation(quote, replacement):
    """An operand edit may permute vertices, never remove a side of the assertion."""
    original = _PAIR.fullmatch(quote)
    if original:
        left, relation, right = original.groups()
        pair = _PAIR.fullmatch(replacement)
        operand = re.fullmatch(_TRIANGLE, replacement)
        if pair and pair[2] == relation:
            lhs, rhs = pair[1], pair[3]
        elif operand:
            vertices = sorted(operand[1])
            matches = [name for name in (left, right) if sorted(name) == vertices]
            if len(matches) != 1:
                raise ValueError("ambiguous_triangle_operand")
            lhs, rhs = (operand[1], right) if left == matches[0] else (left, operand[1])
        else:
            raise ValueError("missing_triangle_relation")
        if sorted(left) != sorted(lhs) or sorted(right) != sorted(rhs):
            raise ValueError("changed_triangle_vertices")
        return quote[:original.start(1)] + lhs + quote[original.end(1):original.start(3)] + rhs
    before, after = _EXTENSION.fullmatch(quote), _EXTENSION.fullmatch(replacement)
    if not before or not after or before[1] != after[1] or sorted(before[2]) != sorted(after[2]):
        raise ValueError("changed_extension_points")
    if before[2] == after[2] and before[3] != after[3]:
        i = quote.rindex("延长线")
        return quote[:i-2] + quote[i:] if before[3] else quote[:i] + "反向" + quote[i:]
    if before[2] != after[2] and before[3] == after[3]:
        return quote[:before.start(2)] + after[2] + quote[before.end(2):]
    raise ValueError("unchanged_extension_direction")


def geometry_findings(svg: str, proof: str) -> list[dict]:
    """Return literal spans for review, leaving both the proof and the SVG intact."""
    try:
        points, descriptions = _drawing(svg)
    except (ET.ParseError, KeyError, ValueError, LookupError):
        return []
    if not points:
        return []
    findings = []
    for field, text in [("answer", proof), *(("svg", desc) for desc in descriptions)]:
        for kind, pattern, check in (
            ("triangle_correspondence", _PAIR, _correspondence),
            ("extension_direction", _EXTENSION, _direction),
            ("base_membership", _BASE, _membership),
        ):
            for claim in pattern.finditer(text):
                if field == "svg" and claim[0] not in svg:
                    continue
                try:
                    evidence = check(points, *claim.groups())
                except KeyError:  # No unique marker for a named point.
                    continue
                if evidence:
                    findings.append(dict(kind=kind, field=field, quote=claim[0], evidence=evidence))
    return findings
