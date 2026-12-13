"""Measure local, trusted radio/render.py outputs. Never open a downloaded .blend.

Run in the renderer's Python environment with bpy. Assembly annotations use
one-based source indices. A ray samples the pixel center, without antialiasing.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re


def load_scene(folder, parts):
    import bpy

    bpy.context.preferences.filepaths.use_scripts_auto_execute = False
    bpy.ops.wm.open_mainfile(filepath=str((folder / "scene.blend").resolve()), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    dimensions = scene.render
    if (dimensions.resolution_x, dimensions.resolution_y, dimensions.resolution_percentage) != (560, 440, 100):
        raise ValueError("Expected a 560 x 440 product studio render")
    graph = bpy.context.evaluated_depsgraph_get()
    meshes = {}
    for index, row in enumerate(parts, 1):
        kind, x, y, z, w, d, h, bevel, color, metal = row
        obj = scene.objects[f"{index:03d} {kind}"]
        expected = (x, y, z, w, d, h) if kind == "box" else (x, y, z, w, h, d)
        actual = (*obj.location, *obj.dimensions)
        if (not all(abs(a-b) < 1e-5 for a, b in zip(actual, expected))
                or obj.active_material.name != f"{color}-{metal}-None"):
            raise ValueError(f"Part {index} does not match the source")
        if kind != "ring":
            modifier = obj.modifiers.get("Edge radius")
            if abs((modifier.width if modifier else 0) - min(bevel, 0.495 * min(w, d, h))) > 1e-5:
                raise ValueError(f"Part {index} bevel differs from the source")
        meshes[index] = obj.evaluated_get(graph)
    if len(meshes) != sum(o.type == "MESH" and o.name != "Seamless backdrop" for o in scene.objects):
        raise ValueError("Unexpected scene geometry")
    return scene, meshes


def surface(meshes, ids):
    from mathutils.bvhtree import BVHTree

    vertices, faces, owners = [], [], []
    for index in ids:
        obj = meshes[index]
        offset = len(vertices)
        vertices.extend(obj.matrix_world @ point.co for point in obj.data.vertices)
        for face in obj.data.polygons:
            faces.append(tuple(v + offset for v in face.vertices))
            owners.append(index)
    return BVHTree.FromPolygons(vertices, faces), owners


def projected_rays(scene, camera, whole, owners):
    matrix = camera.matrix_world
    eye = matrix.translation
    tr, _, bl, tl = [matrix.to_3x3() @ v for v in camera.data.view_frame(scene=scene)]
    dx, dy = (tr - tl) / 560, (bl - tl) / 440
    for y in range(440):
        row = tl + (y + 0.5) * dy
        for x in range(560):
            direction = row + (x + 0.5) * dx
            face = whole.ray_cast(eye, direction)[2]
            if face is not None:
                yield x, direction, owners[face]


def visibility(eye, rays, ids, group):
    visible, hidden = [], 0
    for x, direction, first_hit in rays:
        if first_hit in ids:
            visible.append(x)
        elif group.ray_cast(eye, direction)[2] is not None:
            hidden += 1
    total = len(visible) + hidden
    if not total:
        raise ValueError("No pixel centers hit the isolated group")
    return {"visible_px": len(visible), "isolated_px": total, "hidden_pct": round(100 * hidden / total, 2),
            "width_px": max(visible) - min(visible) + 1 if visible else 0}


def measure(scene, meshes, parts, spec):
    groups, contacts = spec.get("groups", {}), spec.get("contacts", {})
    if not (groups or contacts):
        raise ValueError("Provide at least one group or contact")
    for entries in (groups, contacts):
        for name, ids in entries.items():
            if (not re.fullmatch(r"[\w-]+", name) or not isinstance(ids, list) or not ids
                    or any(type(i) is not int or i not in meshes for i in ids)
                    or len(set(ids)) != len(ids) or (entries is contacts and len(ids) != 2)):
                raise ValueError(f"Invalid part selection {name}")
    metrics = {}
    if groups:
        whole, owners = surface(meshes, meshes)
        for view in ("hero", "front"):
            camera = scene.objects[view]
            rays = list(projected_rays(scene, camera, whole, owners))
            for name, ids in groups.items():
                values = visibility(camera.matrix_world.translation, rays, set(ids), surface(meshes, ids)[0])
                metrics.update({f"{view}.{name}.{k}": v for k, v in values.items()})
    for name, (i, j) in contacts.items():
        left, right = parts[i-1], parts[j-1]
        for axis, label in enumerate("xyz", 1):
            gap = abs(left[axis]-right[axis]) - (left[axis+3]+right[axis+3])/2
            metrics[f"contact.{name}.signed_gap_{label}"] = round(gap, 6)
        # Overlapping bounds alone do not establish contact after beveling.
        a, b = surface(meshes, [i])[0], surface(meshes, [j])[0]
        metrics[f"contact.{name}.surface_hit"] = int(bool(a.overlap(b)))
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trusted-render", type=Path, required=True, help="Local renderer output directory only")
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    folder = args.trusted_render
    source = args.source.read_bytes()
    parts = json.loads(source)["parts"]
    spec = json.loads(args.spec.read_bytes())
    scene, meshes = load_scene(folder, parts)
    measurements = {
        "artifact_sha256": sha256(source).hexdigest(),
        "image_hashes": [sha256((folder / name).read_bytes()).hexdigest() for name in ("hero.png", "front.png")],
        "method": "Blender studio v1, 560x440 pixel-center rays, signed bounds gaps and mesh intersections",
        "metrics": measure(scene, meshes, parts, spec),
    }
    report = {"measurements": measurements, "spec": spec,
              "scene_sha256": sha256((folder / "scene.blend").read_bytes()).hexdigest()}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
