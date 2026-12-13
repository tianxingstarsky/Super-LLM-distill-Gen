"""Headless studio renderer. Usage: python render.py input.json outdir"""

import json
import math
from pathlib import Path
import re
import sys
from itertools import product


def read_parts(path):
    if path.stat().st_size > 256 * 1024:
        raise ValueError("Input exceeds 256 KiB")
    spec = json.loads(path.read_bytes())
    if type(spec) is not dict or set(spec) != {"parts"}:
        raise ValueError("Expected an object with only the parts key")
    parts = spec["parts"]
    if type(parts) is not list or not 1 <= len(parts) <= 160:
        raise ValueError("Expected 1 to 160 parts")
    for index, row in enumerate(parts, 1):
        error = f"Part {index}: "
        if (
            type(row) is not list
            or len(row) != 10
            or row[0] not in ("box", "disc", "ring")
        ):
            raise ValueError(error + "invalid primitive or field count")
        kind, x, y, z, w, d, h, bevel, color, metal = row
        if not all(
            type(v) in (int, float) and -12 <= v <= 12 for v in (*row[1:8], metal)
        ):
            raise ValueError(error + "invalid number")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise ValueError(error + "invalid color")
        if not (0 <= bevel <= 3 and 0 <= metal <= 1 and min(w, h, d) >= 0.0001):
            raise ValueError(error + "invalid bevel, metallic, or dimensions")
        if (
            abs(x) + w / 2 > 3
            or abs(y) + d / 2 > 1.2
            or z - h / 2 < 0
            or z + h / 2 > 4.5
        ):
            raise ValueError(error + "outside studio")
        if kind != "box" and w != h:
            raise ValueError(error + "expected w == h")
        if kind == "ring" and d * 2 >= w:
            raise ValueError(error + "ring requires 2*d < w")
    return parts


def srgb(color):
    def linear(c):
        return c / 12.92 if c < 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return tuple(linear(x / 255) for x in bytes.fromhex(color[1:])) + (1.0,)


def surface(color, metal, rough=None):
    key = f"{color}-{metal}-{rough}"
    mat = bpy.data.materials.get(key)
    if mat is None:
        mat = bpy.data.materials.new(key)
        mat.use_nodes = True
        mat.diffuse_color = srgb(color)
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        bsdf.inputs["Base Color"].default_value = mat.diffuse_color
        bsdf.inputs["Metallic"].default_value = metal
        bsdf.inputs["Roughness"].default_value = rough or (0.36 - 0.105 * metal)
    return mat


def part(index, kind, x, y, z, w, d, h, bevel, color, metal):
    loc = x, y, z
    rot = math.pi / 2, 0, 0
    if kind == "box":
        bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
        bpy.context.object.data.transform(Matrix.Diagonal((w, d, h, 1)))
    elif kind == "disc":
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=96, radius=w / 2, depth=d, location=loc, rotation=rot
        )
    else:
        bpy.ops.mesh.primitive_torus_add(
            major_segments=112,
            minor_segments=24,
            major_radius=(w - d) / 2,
            minor_radius=d / 2,
            location=loc,
            rotation=rot,
        )
    obj = bpy.context.object
    obj.name = f"{index:03d} {kind}"
    obj.data.materials.append(surface(color, metal))
    for poly in obj.data.polygons:
        poly.use_smooth = kind == "ring" or (kind == "disc" and len(poly.vertices) == 4)
    if bevel and kind != "ring":
        modifier = obj.modifiers.new("Edge radius", "BEVEL")
        modifier.width = min(bevel, 0.495 * min(w, d, h))
        modifier.segments = 7
        modifier.harden_normals = True
        obj.modifiers.new("Surface normals", "WEIGHTED_NORMAL")


def aim(obj, center):
    obj.rotation_euler = (
        (Vector(center) - obj.location).to_track_quat("-Z", "Y").to_euler()
    )


def studio():
    curve = [(-40, 0)]
    for i in range(41):
        angle = i * math.pi / 80
        curve.append((3 + 5 * math.sin(angle), 5 - 5 * math.cos(angle)))
    curve.append((8, 40))
    mesh = bpy.data.meshes.new("Sweep")
    mesh.from_pydata(
        [(x, y, z) for y, z in curve for x in (-45, 45)],
        [],
        [(i, i + 1, i + 3, i + 2) for i in range(0, 2 * (len(curve) - 1), 2)],
    )
    for face in mesh.polygons:
        face.use_smooth = True
    mesh.materials.append(surface("#D7DFE2", 0, 0.85))
    bpy.context.collection.objects.link(bpy.data.objects.new("Seamless backdrop", mesh))
    for name, loc, watts, size, tone in [
        ("Key", (-4.3, -5, 8.3), 950, (5, 4), (1, 0.91, 0.79)),
        ("Fill", (5, -4, 5), 380, (3, 6), (0.78, 0.90, 1)),
        ("Rim", (1, 3, 7.4), 920, (5, 1.7), (1, 0.93, 0.85)),
    ]:
        bpy.ops.object.light_add(type="AREA", location=loc)
        lamp = bpy.context.object
        lamp.name = name
        lamp.data.shape = "RECTANGLE"
        lamp.data.size, lamp.data.size_y = size
        lamp.data.energy = watts
        lamp.data.color = tone
        aim(lamp, (0, 0, 1.75))


def camera(name, direction, focal, bounds):
    center = Vector((0, 0, 2.25))
    normal = Vector(direction).normalized()
    bpy.ops.object.camera_add(location=center + normal * 20)
    cam = bpy.context.object
    cam.name = name
    cam.data.lens = focal
    aim(cam, center)
    inv = cam.rotation_euler.to_matrix().transposed()
    corners = [inv @ (Vector(corner) - center) for corner in bounds]
    distance = max(
        v.z + 2 * focal / 36 * max(abs(v.x), abs(v.y) * 560 / 440) * 1.102
        for v in corners
    )
    cam.location = center + normal * distance
    return cam


def render(parts, output):
    output.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.world = bpy.data.worlds.new("Ambient")
    scene.world.color = (0.33, 0.36, 0.41)
    scene.render.engine = "CYCLES"
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 2
    scene.cycles.samples = 12
    scene.cycles.use_denoising = True
    scene.cycles.max_bounces = 4
    scene.render.resolution_x, scene.render.resolution_y = 560, 440
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_settings.look = "AgX - Medium High Contrast"
    bounds = list(product((-3, 3), (-1.2, 1.2), (0, 4.5)))
    for i, row in enumerate(parts, 1):
        part(i, *row)
        bounds.extend(
            product(*[(c - s / 2, c + s / 2) for c, s in zip(row[1:4], row[4:7])])
        )
    studio()
    cameras = [
        camera("front", (0, -1, 0), 105, bounds),
        camera("hero", (0.54, -1, 0.28), 77, bounds),
    ]
    for cam in cameras:
        scene.camera = cam
        scene.render.filepath = str(output / (cam.name + ".png"))
        bpy.ops.render.render(write_still=True)
    scene.render.filepath = "//hero.png"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(output / "scene.blend"))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python render.py input.json outdir")
    parts = read_parts(Path(sys.argv[1]))
    import bpy
    from mathutils import Matrix, Vector

    render(parts, Path(sys.argv[2]).resolve())
