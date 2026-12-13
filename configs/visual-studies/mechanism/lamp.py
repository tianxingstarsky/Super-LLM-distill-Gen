"""Articulated reading lamp. Run in a fresh Python process with Blender's bpy package."""
import argparse
import json
import math
from pathlib import Path
import struct

import bpy
from mathutils import Vector


LOWER, UPPER = 1.86, 2.06
FPS, DURATION = 24, 4
START = (-0.25, 0, 0.54)
RETURN_ANCHOR = (0.47, -0.268, 0)
SPRING_PIN = (0.0, -0.268, 1.20)


def surface(name, color, metal=0.0, rough=0.34):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*color, 1)
    bsdf.inputs["Metallic"].default_value = metal
    bsdf.inputs["Roughness"].default_value = rough
    mat.diffuse_color = (*color, 1)
    return mat


def place(obj, name, parent, position, mat=None):
    obj.name = name
    obj.parent = parent
    obj.location = position
    if mat:
        obj.data.materials.append(mat)
    return obj


def joint(name, parent, position):
    obj = bpy.data.objects.new(name, None)
    bpy.context.collection.objects.link(obj)
    obj.empty_display_size = 0.18
    return place(obj, name, parent, position)


def fillet(obj, radius):
    if radius:
        bevel = obj.modifiers.new("Round over", "BEVEL")
        bevel.width, bevel.segments = radius, 4
        obj.modifiers.new("Broad face normals", "WEIGHTED_NORMAL")
    return obj


def drum(name, parent, position, radius, length, mat, bevel=0.01, horizontal=False):
    bpy.ops.mesh.primitive_cylinder_add(vertices=72, radius=radius, depth=length)
    obj = place(bpy.context.object, name, parent, position, mat)
    for face in obj.data.polygons:
        face.use_smooth = len(face.vertices) == 4
    if horizontal:
        obj.rotation_euler.x = math.pi / 2
    return fillet(obj, bevel)


def bar(name, parent, position, size, mat, bevel=0.02):
    bpy.ops.mesh.primitive_cube_add(size=1)
    obj = place(bpy.context.object, name, parent, position, mat)
    obj.dimensions = size
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    return fillet(obj, bevel)


def wire(name, parent, points, radius, mat, smooth=True):
    path = bpy.data.curves.new(name, "CURVE")
    path.dimensions = "3D"
    path.bevel_depth, path.bevel_resolution = radius, 3
    path.use_fill_caps = True
    stroke = path.splines.new("BEZIER" if smooth else "POLY")
    vertices = stroke.bezier_points if smooth else stroke.points
    vertices.add(len(points) - 1)
    for vertex, point in zip(vertices, points):
        if smooth:
            vertex.co = point
            vertex.handle_left_type = vertex.handle_right_type = "AUTO"
        else:
            vertex.co = (*point, 1)
    obj = bpy.data.objects.new(name, path)
    bpy.context.collection.objects.link(obj)
    return place(obj, name, parent, (0, 0, 0), mat)


def shade_shell(head, outside, inside):
    # Traverse down the outer wall, around the rolled lip, then up the lining.
    profile = [(0.220, -0.13), (0.235, -0.175), (0.255, -0.23), (0.34, -0.295),
               (0.418, -0.382), (0.463, -0.462), (0.511, -0.58), (0.647, -0.921),
               (0.69, -1.008), (0.706, -1.028), (0.704, -1.043), (0.689, -1.054),
               (0.67, -1.049), (0.634, -0.967), (0.464, -0.538), (0.409, -0.42),
               (0.33, -0.332), (0.187, -0.204)]
    n = 96
    points = [(r * math.cos(i * math.tau / n), r * math.sin(i * math.tau / n), z)
              for r, z in profile for i in range(n)]
    faces = [(k+i, k+i+n, k+(i+1) % n+n, k+(i+1) % n)
             for k in range(0, len(points)-n, n) for i in range(n)]
    mesh = bpy.data.meshes.new("Spun aluminium")
    mesh.from_pydata(points, [], faces)
    obj = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.collection.objects.link(obj)
    place(obj, mesh.name, head, (0, 0, 0), outside)
    mesh.materials.append(inside)
    for face in mesh.polygons:
        face.use_smooth = True
        face.material_index = int(face.index >= n * 11)


def light(name, kind, position, energy, color, parent=None):
    data = bpy.data.lights.new(name, kind)
    data.energy, data.color = energy, color
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    return place(obj, name, parent, position)


def hardware():
    enamel = surface("Persimmon", (0.78, 0.102, 0.027), 0.23, 0.26)
    ocean = surface("Petrol blue", (0.024, 0.092, 0.108), 0.32, 0.29)
    brass = surface("Anodized brass", (0.8, 0.46, 0.15), 0.78, 0.25)
    black = surface("Rubber", (0.009, 0.016, 0.018), 0.04, 0.42)
    steel = surface("Coil steel", (0.34, 0.42, 0.46), 0.8, 0.22)
    milk = surface("Eggshell", (0.89, 0.79, 0.57))
    lens = surface("Opal diffuser", (0.944, 0.871, 0.665))
    root = joint("Weighted base", None, START)
    for name, z, radius, height, coating, width in (
        ("Rubber foot", -0.506, 0.924, 0.068, black, 0.02),
        ("Brass footing", -0.45, 1.00, 0.057, brass, 0.014),
        ("Cast base", -0.352, 1.015, 0.17, ocean, 0.061),
        ("Inset", -0.267, 0.814, 0.012, black, 0.005),
        ("Turntable", -0.252, 0.803, 0.029, ocean, 0.013),
        ("Pivot flange", -0.208, 0.331, 0.068, brass, 0.014),
        ("Swivel", -0.134, 0.282, 0.108, ocean, 0.028),
    ):
        drum(name, root, (0, 0, z), radius, height, coating, width)
    drum("Switch collar", root, (0.39, -0.476, -0.216), 0.116, 0.06, brass)
    button = drum("Latching button", root, (0.39, -0.476, -0.161), 0.082, 0.096, enamel)
    wire("Braided supply", root, [(-0.93, 0, -0.36), (-1.18, 0, -0.51),
         (-1.65, 0.12, -0.51), (-1.93, 0.95, -0.51), (-2.9, 1.52, -0.51),
         (-6, 1.46, -0.51)], 0.03, black)
    lower = joint("01 Lift", root, (0, 0, 0))
    upper = joint("02 Reach", lower, (0, 0, LOWER))
    head = joint("03 Aim", upper, (0, 0, UPPER))
    for side in (-1, 1):
        bar("Lift fork", lower, (0, side*0.14, LOWER/2), (0.142, 0.075, LOWER), ocean)
        bar("Inset bright edge", lower, (-0.046, side*0.178, LOWER/2),
            (0.012, 0.006, LOWER-0.15), brass, 0.002)
    bar("Box beam", upper, (0, 0, UPPER/2), (0.168, 0.185, UPPER), enamel, 0.033)
    bar("Recessed rail", upper, (0, -0.092, UPPER/2), (0.054, 0.009, 1.57), ocean, 0.004)
    for z in (0.32, 1.72):
        drum("Rail fixing", upper, (0, -0.102, z), 0.023, 0.016, brass, 0.004, True)
    for carrier in (root, upper, head):
        drum("Bearing", carrier, (0, 0, 0), 0.167, 0.375, ocean, 0.024, True)
        for side in (-1, 1):
            drum("Washer", carrier, (0, 0.194*side, 0), 0.122, 0.027, brass, 0.008, True)
            drum("Axle cap", carrier, (0, 0.216*side, 0), 0.079, 0.033, black, 0.01, True)
            bar("Driver slot", carrier, (0, 0.233*side, 0), (0.084, 0.005, 0.015), steel, 0.002)
    bar("Spring cleat", root, (0.47, -0.16, -0.1), (0.12, 0.11, 0.28), ocean)
    for carrier, (x, _, z) in ((root, RETURN_ANCHOR), (lower, SPRING_PIN)):
        drum("Spring post", carrier, (x, -0.217, z), 0.037, 0.163, steel, 0.007, True)
        drum("Retainer", carrier, (x, -0.3, z), 0.052, 0.023, brass, 0.006, True)
    spring = joint("Return spring", root, RETURN_ANCHOR)
    coil = [(0, 0, 0), (0, 0, 0.07)]
    for i in range(481):
        phi = math.tau * i / 20
        coil.append((0.051*math.cos(phi), 0.051*math.sin(phi), 0.1+0.8*i/480))
    wire("Helix", spring, coil+[(0, 0, 0.93), (0, 0, 1)], 0.011, steel, False)
    mount = joint("Canted mount", head, (0, 0, 0))
    mount.rotation_euler.x = math.radians(-20)
    shade = joint("Shade offset", mount, (0, 0, -0.185))
    shade_shell(shade, enamel, milk)
    drum("Collar", shade, (0, 0, -0.155), 0.225, 0.125, brass)
    drum("Heat sink", mount, (0, 0, -0.064), 0.186, 0.552, ocean, 0.028)
    for z in (0.217, 0.246, 0.275, 0.304):
        drum("Fin", mount, (0, 0, z), 0.148, 0.021, ocean, 0.006)
    drum("Backstop", mount, (0, 0, 0.324), 0.122, 0.032, brass, 0.014)
    drum("Frosted lens", shade, (0, 0, -0.93), 0.616, 0.04, lens, 0.018)
    glow = lens.node_tree.nodes["Principled BSDF"].inputs
    glow["Emission Color"].default_value = (1, 0.6, 0.25, 1)
    beam = light("Desk pool", "SPOT", (0, 0, -1.02), 0, (1, 0.58, 0.28), shade)
    beam.data.spot_size, beam.data.spot_blend, beam.data.shadow_soft_size = 1.19, 0.85, 0.11
    return lower, upper, head, spring, button, beam, glow["Emission Strength"]


def ease(t, start, end):
    x = min(1, max(0, (t - start)/(end - start)))
    return x*x*(3-2*x)


def animate(scene, rig):
    lower, upper, head, spring, button, beam, emissive = rig
    scene.render.fps, scene.frame_end = FPS, FPS*DURATION
    for frame in range(1, scene.frame_end+2):
        t = (frame-1)/FPS
        lift = ease(t, 0.15, 1.18) - ease(t, 2.76, 3.81)
        reach = ease(t, 0.31, 1.42) - ease(t, 2.58, 3.62)
        aim = ease(t, 0.55, 1.65) - ease(t, 2.4, 3.50)
        on = ease(t, 1.23, 1.55) - ease(t, 2.52, 2.8)
        alpha, beta, gamma = map(math.radians, (-45+20*lift, 77-20*reach, -33+30*aim))
        lower.rotation_euler.y = alpha
        upper.rotation_euler.y = beta-alpha
        head.rotation_euler.y = gamma-beta
        vector = lower.rotation_euler.to_matrix() @ Vector(SPRING_PIN) - Vector(RETURN_ANCHOR)
        spring.rotation_euler.y = math.atan2(vector.x, vector.z)
        spring.scale.z = vector.length
        for obj in (lower, upper, head, spring):
            obj.keyframe_insert(data_path="rotation_euler", index=1, frame=frame)
        spring.keyframe_insert(data_path="scale", index=2, frame=frame)
        button.location.z = -0.161 - 0.043*on
        button.keyframe_insert(data_path="location", index=2, frame=frame)
        beam.data.energy, emissive.default_value = 720*on, 8*on
        beam.data.keyframe_insert(data_path="energy", frame=frame)
        emissive.keyframe_insert(data_path="default_value", frame=frame)
    for name, frame in (("Park", 1), ("Reach", 20), ("Light", 39), ("Read", 49), ("Return", 72)):
        scene.timeline_markers.new(name, frame=frame)


def studio(scene):
    bpy.ops.mesh.primitive_plane_add(size=240)
    place(bpy.context.object, "Slate surface", None, (0, 0, 0),
          surface("Mineral blue", (0.124, 0.255, 0.281), 0, 0.61))
    scene.world = bpy.data.worlds.new("Soft room")
    scene.world.color = (0.32, 0.38, 0.41)
    for position, power, size, color in (
            ((-4, -4.5, 7), 440, 4, (1, 0.85, 0.73)),
            ((1.4, 2.8, 5.5), 480, 3, (0.88, 0.97, 1)),
            ((4, -3.5, 3), 160, 3, (0.83, 0.95, 1))):
        area = light("Softbox", "AREA", position, power, color)
        area.data.size = size
        area.rotation_euler = (Vector((0, 0, 1.6))-area.location).to_track_quat("-Z", "Y").to_euler()
    for name, loc in (("Hero", (-3, -11, 4.5)), ("Profile", (-0.1, -11, 1.77)),
                      ("End", (11, 0, 1.77)), ("Plan", (-0.1, 0, 11))):
        bpy.ops.object.camera_add(location=loc)
        camera = bpy.context.object
        camera.name = name
        camera.data.type = "ORTHO"
        camera.data.ortho_scale = 5.15
        camera.rotation_euler = (Vector((-0.10, 0, 1.77))-Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    scene.camera = scene.objects["Hero"]
    scene.render.engine = "CYCLES"
    scene.render.threads_mode, scene.render.threads = "FIXED", 3
    scene.cycles.device, scene.cycles.max_bounces = "CPU", 2
    scene.cycles.use_denoising = True
    scene.render.use_persistent_data = True
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.use_stamp = False
    scene.view_settings.look = "AgX - Medium High Contrast"


def render(scene, frame, output):
    scene.frame_set(frame)
    scene.render.filepath = str(output)
    bpy.ops.render.render(write_still=True)
    # Blender may embed the local scene path even when the visible stamp is off.
    # Strip only text chunks. Keep the rendered pixels and colour profile verbatim.
    raw = output.read_bytes()
    clean = bytearray(raw[:8])
    offset = 8
    while offset < len(raw):
        length, kind = struct.unpack_from(">I4s", raw, offset)
        end = offset+12+length
        if kind not in (b"tEXt", b"iTXt", b"zTXt"):
            clean.extend(raw[offset:end])
        offset = end
    if len(clean) != len(raw):
        output.write_bytes(clean)


def inspect_motion(scene, rig):
    lower, _, head, spring, button, beam, emission = rig
    spring_error = 0.0
    heights, lengths = [], []
    for frame in range(1, scene.frame_end+2):
        scene.frame_set(frame)
        end = spring.matrix_world @ Vector((0, 0, 1))
        pin = lower.matrix_world @ Vector(SPRING_PIN)
        spring_error = max(spring_error, (end-pin).length)
        lengths.append(spring.scale.z)
        rim = beam.matrix_world @ Vector((0, 0, -0.034))
        axis = beam.matrix_world.to_3x3()[2]
        heights.append(rim.z-0.706*math.hypot(axis.x, axis.y))
        if frame in (1, scene.frame_end+1):
            pose = [v for obj in scene.objects for row in obj.matrix_world for v in row]
            pose += [beam.data.energy, emission.default_value, button.location.z]
            if frame == 1:
                start = pose
    loop_error = max(abs(a-b) for a, b in zip(start, pose))
    if spring_error > 0.00001 or loop_error > 0.00001 or min(heights) <= 0:
        raise ValueError("Inspect spring anchors, shade clearance or loop poses")
    return {"checked_frames": scene.frame_end+1, "max_pin_error": spring_error,
            "max_loop_error": loop_error, "min_rim_height": min(heights),
            "spring_length_range": [min(lengths), max(lengths)]}


def movie(scene, rig, dest, size):
    import imageio_ffmpeg
    from PIL import Image

    frames = dest/"frames"
    frames.mkdir(exist_ok=True)
    writer = imageio_ffmpeg.write_frames(str(dest/"foldlight.mp4"), (size, size),
                                         fps=FPS, quality=9, macro_block_size=2,
                                         output_params=["-threads", "2", "-movflags", "+faststart"])
    writer.send(None)
    previous = None
    lower, upper, head, _, button, beam, emission = rig
    try:
        for frame in range(1, scene.frame_end+1):
            scene.frame_set(frame)
            # Reuse a stationary frame until one of the animated channels changes.
            pose = (lower.rotation_euler.y, upper.rotation_euler.y, head.rotation_euler.y,
                    button.location.z, beam.data.energy, emission.default_value)
            if previous != pose:
                path = frames/f"{frame:03}.png"
                render(scene, frame, path)
                with Image.open(path) as image:
                    pixels = image.convert("RGB").tobytes()
                previous = pose
            writer.send(pixels)
    finally:
        writer.close()


def save_scene(scene, dest):
    scene.frame_set(49)
    scene.render.filepath = "//foldlight-"
    # Open in a light, editable material-colour preview without starting Cycles.
    if bpy.context.screen:
        for area in bpy.context.screen.areas:
            if area.type == "VIEW_3D":
                viewport = area.spaces.active
                viewport.region_3d.view_perspective = "CAMERA"
                viewport.shading.type = "SOLID"
                viewport.shading.color_type = "MATERIAL"
                viewport.overlay.show_overlays = False
    bpy.ops.object.select_all(action="DESELECT")
    bpy.ops.wm.save_as_mainfile(filepath=str(dest/"foldlight.blend"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--size", type=int, default=800)
    parser.add_argument("--samples", type=int, default=8)
    parser.add_argument("--mode", choices=["stills", "preview", "movie", "hero", "blend"], default="stills")
    args = parser.parse_args()
    if args.size < 4 or args.samples < 1 or (args.mode == "movie" and args.size % 2):
        parser.error("Size must be at least 4 and even for video. Use at least one sample.")
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    rig = hardware()
    animate(scene, rig)
    studio(scene)
    scene.cycles.samples = args.samples
    scene.render.resolution_x = scene.render.resolution_y = args.size
    if args.mode in ("stills", "blend"):
        checks = inspect_motion(scene, rig)
        (dest/"inspection.json").write_text(json.dumps(checks, indent=2), encoding="utf8")
        save_scene(scene, dest)
        if args.mode == "blend":
            return
        render(scene, 49, dest/"hero.png")
        for name in ("Profile", "End", "Plan"):
            scene.camera = scene.objects[name]
            render(scene, 49, dest/(name.lower()+".png"))
    elif args.mode == "hero":
        render(scene, 49, dest/"hero.png")
    elif args.mode == "preview":
        for frame in (1, 20, 35, 49, 70, 85, 97):
            render(scene, frame, dest/f"{frame:03}.png")
    else:
        movie(scene, rig, dest, args.size)


if __name__ == "__main__":
    main()
