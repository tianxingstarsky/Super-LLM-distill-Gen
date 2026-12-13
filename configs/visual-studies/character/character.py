"""Original alpine field observer. Render in a fresh standalone bpy process."""
import argparse
from math import cos, sin, pi, exp, sqrt, radians
from pathlib import Path
from types import SimpleNamespace

import bpy
from mathutils import Vector

# The head and equipment turn as one assembly relative to the coat.
HEAD_TURN = 10
HEAD_TILT = -5
COAT = "F4AC36"
KNIT = "D74728"
SCARF = "19707A"
TAU = pi * 2


def linear(hex_color):
    return tuple((int(hex_color[i:i + 2], 16) / 255) ** 2.2 for i in (0, 2, 4))


def finish(name, color, roughness=.55, metal=0, wool=False):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    tree = mat.node_tree
    shader = tree.nodes.get("Principled BSDF")
    mat.diffuse_color = (*linear(color), 1)
    shader.inputs["Base Color"].default_value = mat.diffuse_color
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["Metallic"].default_value = metal
    if wool:
        noise = tree.nodes.new("ShaderNodeTexNoise")
        coords = tree.nodes.new("ShaderNodeTexCoord")
        bump = tree.nodes.new("ShaderNodeBump")
        noise.inputs["Scale"].default_value = 105
        bump.inputs["Strength"].default_value = .24
        bump.inputs["Distance"].default_value = .007
        shader.inputs["Sheen Weight"].default_value = .22
        tree.links.new(coords.outputs["Object"], noise.inputs["Vector"])
        tree.links.new(noise.outputs["Fac"], bump.inputs["Height"])
        tree.links.new(bump.outputs[0], shader.inputs["Normal"])
    return mat


def place(name, data):
    obj = bpy.data.objects.new(name, data)
    group.objects.link(obj)
    if pivot is not None:
        obj.parent = pivot
        obj.matrix_parent_inverse = pivot_inverse
    return obj


def surface(name, rings, material, closed=True, smooth=0, caps=True):
    cols = len(rings[0])
    count = len(rings)
    faces = []
    for j in range(count - 1):
        for i in range(cols if closed else cols - 1):
            a, b = j * cols + i, j * cols + (i + 1) % cols
            faces.append((a, b, b + cols, a + cols))
    if closed and caps:
        faces += [tuple(reversed(range(cols))), tuple(range((count - 1) * cols, count * cols))]
    data = bpy.data.meshes.new(name)
    data.from_pydata([v for ring in rings for v in ring], [], faces)
    data.materials.append(material)
    for polygon in data.polygons:
        polygon.use_smooth = True
    obj = place(name, data)
    if smooth:
        sub = obj.modifiers.new("Contour", "SUBSURF")
        sub.levels = sub.render_levels = smooth
    return obj


def loft(name, slices, mat, warp=None, count=64, smooth=2):
    rings = []
    for z, width, depth, cy in slices:
        row = []
        for i in range(count):
            a = TAU * i / count
            xyz = (width * sin(a), cy - depth * cos(a), z)
            row.append(warp(*xyz, a) if warp else xyz)
        rings.append(row)
    return surface(name, rings, mat, smooth=smooth)


def oval(name, pos, size, mat, rotation=(0, 0, 0), n=24):
    x, y, z = size
    obj = loft(name, [(z * sin(a), x * cos(a), y * cos(a), 0)
                      for a in [3.12 * (i / 16 - .5) for i in range(17)]], mat, count=n, smooth=0)
    obj.location = pos
    obj.rotation_euler = rotation
    return obj


def cord(name, points, radius, mat, cyclic=False, taper=None):
    curve = bpy.data.curves.new(name, "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = radius
    curve.bevel_resolution = 3
    curve.resolution_u = 8
    curve.use_fill_caps = True
    spline = curve.splines.new("BEZIER")
    spline.bezier_points.add(len(points) - 1)
    spline.use_cyclic_u = cyclic
    for i, (node, pt) in enumerate(zip(spline.bezier_points, points)):
        node.co = pt
        node.handle_left_type = node.handle_right_type = "AUTO"
        if taper:
            node.radius = taper[i]
    curve.materials.append(mat)
    return place(name, curve)


def ring(name, radius, mat, path, n=32):
    cord(name, [path(TAU * i / n) for i in range(n)], radius, mat, True)


def ribbon(name, sections, mat, normal=(0, -1, 0)):
    """Elliptic sweep through section centers. Each section sets half-width and thickness."""
    pts = [Vector(v[:3]) for v in sections]
    rings = []
    for i, center in enumerate(pts):
        tang = (pts[min(i + 1, len(pts) - 1)] - pts[max(0, i - 1)]).normalized()
        side = Vector(normal).cross(tang).normalized()
        face = tang.cross(side)
        rings.append([center + side * sections[i][3] * cos(a) + face * sections[i][4] * sin(a)
                      for a in [TAU * j / 14 for j in range(14)]])
    return surface(name, rings, mat, smooth=2)


def head(paint):
    # One continuous surface through chin, jaw, cheeks, temples and cranium.
    profile = [(1.48, .06, .06, -.33), (1.53, .28, .29, -.22),
               (1.66, .47, .47, -.08), (1.86, .64, .57, -.02),
               (2.08, .72, .64, 0), (2.30, .74, .67, .02), (2.58, .735, .67, .04),
               (2.92, .71, .68, .06), (3.22, .60, .56, .1), (3.42, .12, .12, .08)]

    def cheek(x, z):
        return exp(-((abs(x) - .43) / .19)**2 - ((z - 2.075) / .13)**2)

    def skull_at(z):
        # The eyelids, lashes and freckles share this contour so edits preserve contact.
        i = next(i for i in range(1, len(profile)) if profile[i][0] >= z)
        low, high = profile[i - 1], profile[i]
        t = (z - low[0]) / (high[0] - low[0])
        a = profile[max(i - 2, 0)]
        b = profile[min(i + 1, len(profile) - 1)]
        span = high[0] - low[0]

        def hermite(col):
            start = (high[col] - a[col]) * span / (high[0] - a[0])
            end = (b[col] - low[col]) * span / (b[0] - low[0])
            return (low[col] + (high[col] - low[col]) * t*t * (3 - 2*t)
                    + t * (1-t) * (start * (1-t) - end * t))

        return z, hermite(1), hermite(2), hermite(3)

    def facial_y(x, z):
        _, w, d, cy = skull_at(z)
        orbital = exp(-((abs(x) - .303) / .186)**2 - ((z - 2.262) / .125)**2)
        front = sqrt(max(0, 1 - (x / w)**2))
        return cy - d * front + front * (.045 * orbital - .049 * cheek(x, z)
            - .049 * exp(-(x / .27)**2 - ((z - 1.88) / .27)**2)
            - .065 * exp(-(x / .085)**2 - ((z - 2.18) / .20)**2)
            - .136 * exp(-(x / .11)**2 - ((z - 2.045) / .082)**2))

    def relief(x, y, z, a):
        return (x, facial_y(x, z), z) if cos(a) > 0 else (x, y, z)

    dense = []
    for p, q in zip(profile, profile[1:]):
        dense.extend(skull_at(p[0] + (q[0] - p[0]) * j / 14) for j in range(14))
    face = loft("Face and cranium", dense + [profile[-1]], paint.skin, relief, count=160, smooth=1)
    tones = face.data.color_attributes.new(name="Tint", type="FLOAT_COLOR", domain="POINT")
    apricot, bloom = linear("E79D70"), linear("D45646")
    for i, vertex in enumerate(face.data.vertices):
        x, y, z = vertex.co
        weight = (.74 * cheek(x, z) + .6 * exp(-(x / .14)**2 - ((z - 2.05) / .12)**2)) if y < 0 else 0
        tones.data[i].color = (*(a + (b - a) * weight for a, b in zip(apricot, bloom)), 1)
    shader = paint.skin.node_tree.nodes.get("Principled BSDF")
    attribute = paint.skin.node_tree.nodes.new("ShaderNodeVertexColor")
    attribute.layer_name = "Tint"
    paint.skin.node_tree.links.new(attribute.outputs["Color"], shader.inputs["Base Color"])

    for s in (-1, 1):
        def on_face(x, z, offset=.008):
            return (s * x, facial_y(x, z) - offset, z)

        oval("Auricle", (s * .708, -.005, 2.06), (.144, .11, .205), paint.flesh)
        oval("Concha", (s * .752, -.089, 2.065), (.077, .045, .12), paint.lip)
        oval("Earring", (s * .749, -.107, 1.91), (.05, .05, .055), paint.brass)
        oval("Nostril", on_face(.069, 1.995, .002), (.022, .015, .008), paint.sienna, (0, .22 * s, .48 * s))
        for fx, fz, r in [(.40, 2.088, .013), (.46, 2.114, .01), (.37, 2.041, .009), (.499, 2.064, .014),
                          (.255, 2.067, .009), (.201, 2.096, .012), (.326, 2.105, .008)]:
            oval("Freckle", on_face(fx, fz + s * .007, .001), (r, r, r), paint.sienna, n=12)

        def eye(u, v=0):
            x = .31 + u * .184
            z = 2.26 + .014 * u + (.101 if v > 0 else .075) * (1 - u * u) * v
            return on_face(x, z, .014 + .067 * (1 - u * u) * (1 - .55 * v * v))

        steps = [i / 20 for i in range(-20, 21)]
        surface("Ivory sclera", [[eye(s * u, v / 10) for u in steps] for v in range(-10, 11)],
                paint.ivory, closed=False)
        center = eye(-.08 + s * .11)
        x, y, z = center
        rot = (0, 0, .36 * s)
        oval("Limbal ring", center, (.090, .030, .090), paint.ink, rot)
        oval("Amber iris", (x, y - .013, z), (.079, .028, .082), paint.iris, rot)
        oval("Pupil", (x + .002, y - .034, z + .011), (.058, .021, .061), paint.ink, rot)
        oval("Catchlight", (x - .020, y - .055, z + .042), (.019, .014, .019), paint.snow, n=16)
        cord("Upper lashes", [eye(u, 1) for u in steps[::5]] + [on_face(.54, 2.33)], .018, paint.ink,
             taper=[.2, .55, .86, .93, .98, 1, 1.12, 1.28, 1, .05])
        cord("Lower lid", [eye(u, -1) for u in steps[::5]], .008, paint.sienna,
             taper=[.1, .4, .7, 1, 1, 1, 1, .9, .35])
        cord("Lid fold", [on_face(.31 + u * .184, 2.275 + .139 * (1 - u * u) + u * .013)
                          for u in steps[5:-5:5]], .007, paint.sienna,
             taper=[0, .25, .5, .6, .58, .42, 0])
        ribbon("Brow", [(*on_face(x, z + s * .013, .016), w, .018) for x, z, w in
                         [(.13, 2.489, .01), (.16, 2.499, .037), (.34, 2.514, .033),
                          (.435, 2.51, .028), (.555, 2.436, .002)]], paint.hair)
    smile = [(-.219, 1.900), (-.155, 1.866), (-.06, 1.858), (0, 1.852), (.09, 1.862),
             (.17, 1.877), (.217, 1.919)]
    cord("Lower lip", [(x, facial_y(x, z) - .005, z - .022) for x, z in smile], .029, paint.lip,
         taper=[0, .2, .82, 1, .75, .15, 0])
    cord("Smile", [(x, facial_y(x, z) - .018, z) for x, z in smile], .013, paint.umber,
         taper=[.36, .9, 1, 1, 1, .9, .42])


def hair_and_cap(paint):
    oval("Low chignon", (0, .636, 2.195), (.63, .51, .60), paint.hair)
    for s in (-1, 1):
        oval("Back hair", (s * .42, .30, 2.28), (.365, .504, .751), paint.hair, (0, .18 * s, 0), n=48)
        for n in range(4):
            offset = .113 * n
            ribbon("Swept side hair", [(s * .49, -.23 + offset, 2.95, .126, .12),
                    (s * .716, -.24 + offset, 2.65, .133, .102),
                    (s * (.73 + .025 * n), -.16 + offset, 2.34, .136, .101),
                    (s * .716, .11 + offset, 2.17, .151, .102),
                    (s * (.59 - .027 * n), .31 + offset, 1.87, .166, .12),
                    (s * .28, .55 + offset, 1.74, .024, .03)],
                   paint.hair if n % 2 == 0 else paint.chestnut, normal=(s, -.23, 0))
        for n in range(3):
            shift = .09 * n
            cord("Chignon coil", [(s * .22, .46, 2.73), (s * (.54 - shift), .92, 2.42),
                 (s * (.50 - shift), .99 + .046 * n, 2.092), (s * .15, .81, 1.67)], .068, paint.chestnut)
    cord("Hair pin", [(-.452, 1.006, 2.186), (0, 1.155, 2.285), (.438, 1.015, 2.396)],
         .021, paint.brass)
    oval("Pin head", (.447, 1.037, 2.395), (.067, .067, .067), paint.brass)
    # A few broad curved masses describe the flow. Narrow highlights follow the same path.
    for i, (end_x, end_z) in enumerate([(-.49, 2.618), (-.602, 2.456), (-.663, 2.188)]):
        ribbon("Swept fringe", [(.395 - i * .06, -.53, 2.956, .10, .12),
             (.113 - i * .10, -.672, 2.84, .145, .115),
             (-.12 - i * .14, -.672, 2.69, .116, .097),
             (end_x + .009, -.569 + i * .044, 2.637 - .146 * i, .081, .065),
             (end_x - .019, -.409, end_z, .008, .012)], [paint.hair, paint.chestnut, paint.hair][i])
    cord("Copper strand", [(.084, -.771, 2.827), (-.16, -.767, 2.692),
          (-.36, -.687, 2.641), (-.54, -.595, 2.635)], .014, paint.strand, taper=[0, .66, 1, .08])
    ribbon("Loose curl", [(.346, -.51, 2.937, .106, .104), (.484, -.534, 2.698, .168, .103),
            (.683, -.392, 2.524, .11, .079), (.706, -.348, 2.325, .083, .065),
            (.594, -.371, 2.205, .004, .01)], paint.chestnut)
    cord("Temple highlight", [(.434, -.662, 2.79), (.564, -.582, 2.614),
         (.699, -.463, 2.473), (.692, -.415, 2.323)], .012, paint.strand, taper=[0, .93, .61, 0])

    def crown(x, y, z, a):
        return x - .18 * (z - 3), y + .08 * (z - 3), z + .045 * cos(a)

    loft("Cap panels", [(2.805, .815, .81, .038), (3.068, .904, .852, .047),
         (3.405, .819, .806, .045), (3.695, .615, .621, .047), (3.829, .342, .362, .047),
         (3.843, .063, .087, .047)], paint.rust, crown)
    for j in range(8):
        angle = j * TAU / 8
        cord("Crown stitching", [crown(w * sin(angle), .046 - d * cos(angle), z, angle)
             for w, d, z in [(.86, .844, 3.14), (.792, .77, 3.402), (.574, .58, 3.68),
                             (.303, .319, 3.79), (.037, .09, 3.832)]], .014, paint.seam)
    oval("Cap button", (-.15, .115, 3.856), (.082, .082, .054), paint.seam)
    loft("Folded cuff", [(2.676, .808, .8, .04), (2.685, .89, .85, .04),
         (2.767, .92, .90, .04), (3.077, .918, .896, .04), (3.145, .872, .855, .04),
         (3.151, .817, .799, .04)], paint.rust, lambda x, y, z, a: (x, y, z + .067 * cos(a)))
    for i in range(88):
        a = i * TAU / 88
        cord("Knit", [(w * sin(a), .04 - d * cos(a), z + .067 * cos(a)) for z, w, d in
             [(2.71, .888, .85), (2.779, .904, .886), (2.997, .909, .886), (3.105, .872, .86)]],
             .027, paint.seam if i % 2 else paint.rust, taper=[.5, 1, 1, .54])
    loft("Goggle strap", [(2.86, .936, .917, .035), (2.865, .964, .93, .035),
          (3.046, .964, .93, .035), (3.051, .936, .917, .035)], paint.navy,
          lambda x, y, z, a: (x, y, z + .068 * cos(a)))
    for h in (2.89, 3.028):
        ring("Strap seam", .008, paint.brass, lambda a: (.966 * sin(a), .04 - .935 * cos(a), h + .068 * cos(a)))
    for s in (-1, 1):
        a = s * .449
        def polar(u, v, depth):
            return (sin(a) * depth + cos(a) * u, .036 - cos(a) * depth + sin(a) * u, 3.076 + v)
        oval("Goggle cup", polar(0, 0, .87), (.376, .174, .306), paint.navy, (0, 0, a), n=48)
        ring("Brass bezel", .047, paint.brass, lambda t: polar(.332 * cos(t), .26 * sin(t), 1))
        ring("Leather seal", .021, paint.umber, lambda t: polar(.307 * cos(t), .234 * sin(t), 1.035))
        oval("Glacier glass", polar(0, 0, 1.024), (.309, .089, .237), paint.glass, (0, 0, a), n=56)
        cord("Reflected peak", [polar(u, v, 1.024 + .089 * sqrt(1 - (u/.309)**2 - (v/.237)**2))
             for u, v in [(-.24, .082), (-.181, .138), (-.09, .167), (.009, .174)]],
             .018, paint.ice, taper=[.16, 1, .73, .05])
        for h in [-.051, .051]:
            oval("Rivet", polar(.38 * s, h, .956), (.03, .023, .032), paint.brass)
    cord("Bridge", [(-.124, -.978, 3.1), (0, -1.003, 3.145), (.124, -.978, 3.1)], .035, paint.brass)


def jacket(paint):
    loft("Neck", [(1, .41, .37, .024), (1.53, .335, .31, .039), (1.94, .407, .366, .092)], paint.flesh)
    loft("Parka", [(.09, 1.19, .626, .08), (.143, 1.28, .686, .085),
         (.49, 1.265, .648, .079), (.77, 1.161, .59, .062), (.949, .942, .527, .011),
         (1.124, .502, .483, .04), (1.201, .319, .35, .02)], paint.coat)
    for s in (-1, 1):
        loft("Gusset sleeve", [(.1, .341, .423, .061), (.113, .401, .541, .071),
            (.353, .442, .512, .067), (.704, .436, .46, .058), (.966, .292, .306, .079),
            (1.049, .037, .134, .091)], paint.coat,
            lambda x, y, z, a: (x + s * (1.152 - .218 * z), y, z))
        strap = [(s * .805, -.527, .093), (s * .76, -.511, .435), (s * .764, -.422, .819),
                 (s * .804, -.19, 1), (s * .789, .18, 1.051), (s * .705, .543, .839),
                 (s * .592, .64, .096)]
        cord("Harness padding", strap, .086, paint.navy)
        for dx in (-.037, .037):
            cord("Harness piping", [(x + dx, y - .079, z)
                 for x, y, z in strap[:2]], .009, paint.caramel)
        cord("Harness clasp", [(s * .76 + dx, -.601, z) for dx, z in
             [(-.082, .47), (-.095, .577), (.092, .577), (.083, .47)]], .023, paint.brass, True)
    cord("Placket", [(0, -.608, .095), (0, -.608, .53), (0, -.521, .907)], .055, paint.navy)
    for j in range(16):
        z = .138 + j * .04
        cord("Teeth", [(-.032, -.677 + .058 * z**2, z), (.032, -.677 + .058 * z**2, z)], .011, paint.brass)
    ring("Pull", .017, paint.brass, lambda t: (.051 * cos(t), -.675, .733 + .072 * sin(t)))
    # A station badge in three contrasting relief layers.
    for r, y, mat in [(.18, -.564, paint.navy), (.151, -.579, paint.ivory), (.136, -.598, paint.teal)]:
        oval("Patch", (.402, y, .473), (r, .031, r), mat, (0, 0, .134), n=42)
    oval("Patch sun", (.444, -.627, .517), (.044, .015, .044), paint.coat)
    cord("Patch mountains", [(x, -.63 + .12 * (x - .4), z) for x, z in
         [(.293, .429), (.364, .49), (.418, .443), (.453, .462), (.508, .412)]], .013, paint.ivory)
    loft("Wind hood", [(.682, .676, .56, .31), (.788, .94, .674, .267),
         (1.092, 1, .765, .314), (1.397, .91, .683, .44), (1.58, .651, .651, .378)], paint.coat)
    for z in (1.04, 1.074):
        cord("Hood topstitch", [(.957 * sin(t), .312 + .745 * cos(t), z - .072 * cos(t))
                               for t in [j * .1 for j in range(-14, 15)]], .011, paint.caramel)
    for level in (0, 1, 2):
        center, r = .946 + .209 * level, .805 - level * .085
        dst = -.074 - .04 * level
        def fold(x, y, z, a):
            return x, y, z + sin(a) * (.111 if level == 1 else -.095) - .102 * cos(a)
        loft("Scarf wrap", [(center + dz, r + dr, .604 + dr, dst)
             for dz, dr in [(-.163, -.073), (-.117, .026), (.019, .067),
                            (.14, .033), (.187, -.124)]], paint.teal, fold)
        for stripe in (-.073, -.035):
            ring("Scarf edging", .013, paint.ice if level == 1 else paint.sea,
                 lambda a: fold((r + .044) * sin(a), dst - .648 * cos(a), center + stripe, a))
    for r, z1, z2, mat in [(1.574, -.05, .114, paint.navy), (1.575, .017, .039, paint.brass)]:
        loft("Bust base", [(z1, r * .96, .727, .042), (z1 + .007, r, .789, .042),
             (z2 - .007, r, .789, .042), (z2, r * .98, .765, .042)], mat, smooth=1)


def palette():
    specs = {
        "skin": ("E79D70",), "flesh": ("DE8A60",), "lip": ("BD5547",), "sienna": ("9D4B31",),
        "ink": ("221826",), "umber": ("5D2D21",), "iris": ("92512E", .32), "snow": ("FFFFFF",),
        "ivory": ("FFE9CD",), "hair": ("321F29",), "chestnut": ("4E2C28",), "strand": ("914536",),
        "rust": (KNIT, .74, 0, True), "seam": ("E55C3D", .72, 0, True), "navy": ("172F43",),
        "brass": ("E39C45", .28, .72), "glass": ("14556A", .19, .4), "ice": ("A4E0E0",),
        "coat": (COAT, .57), "caramel": ("D5843E",), "teal": (SCARF, .73, 0, True), "sea": ("2597A0",)
    }
    return SimpleNamespace(**{label: finish(label, *params) for label, params in specs.items()})


def studio(scene):
    def aim(obj, location, z):
        obj.location = location
        obj.rotation_euler = (Vector((0, 0, z)) - obj.location).to_track_quat("-Z", "Y").to_euler()

    scene.world = bpy.data.worlds.new("Ambient")
    scene.world.color = (.31, .36, .40)
    for name, location, target, power, size, color in [
        ("Key", (-3.2, -4.8, 6.6), 2.22, 510, 3.5, "FFE5CC"),
        ("Fill", (4, -3.2, 3.5), 2.2, 255, 3.9, "D9EBFF"),
        ("Rim", (1.4, 2.7, 5.4), 2.67, 535, 2.7, "FFF0DA"),
    ]:
        data = bpy.data.lights.new(name, "AREA")
        data.shape = "DISK"
        data.energy, data.size, data.color = power, size, linear(color)
        aim(place(name, data), location, target)
    floor = [[(x, y, -.051) for x in (-120, 120)] for y in (-120, 120)]
    surface("Studio", floor, finish("Lagoon", "578B98", .95), closed=False)
    cameras = {}
    for view, angle in VIEWS.items():
        data = bpy.data.cameras.new(view)
        data.type = "ORTHO"
        data.ortho_scale = 4.54
        camera = place(view, data)
        a = radians(angle)
        aim(camera, (11 * sin(a), -11 * cos(a), 3.83), 1.93)
        cameras[view] = camera
    scene.camera = cameras["portrait"]
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                view = area.spaces.active
                view.shading.color_type = "MATERIAL"
                view.region_3d.view_perspective = "CAMERA"
                view.region_3d.view_camera_zoom = 15
    return cameras


def build():
    global group, pivot, pivot_inverse
    if not bpy.app.background:
        raise RuntimeError("Use a standalone bpy process to protect open scenes.")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    paint = palette()

    def collection(name):
        coll = bpy.data.collections.new(name)
        scene.collection.children.link(coll)
        return coll

    group = collection("Portrait")
    pivot = bpy.data.objects.new("Turn", None)
    group.objects.link(pivot)
    pivot.location = (0, 0, 2.10)
    bpy.context.view_layer.update()
    pivot_inverse = pivot.matrix_world.inverted()
    head(paint)
    hair_and_cap(paint)
    pivot.rotation_euler = (radians(2), radians(HEAD_TILT), radians(HEAD_TURN))
    pivot = None
    group = collection("Outfit")
    jacket(paint)
    group = collection("Set")
    return scene, studio(scene)


def strip_annotations(path):
    # Preserve the exact RGB stream while omitting Blender's project path and render notes.
    raw = path.read_bytes()
    out = bytearray(raw[:8])
    i = 8
    while i < len(raw):
        end = i + 12 + int.from_bytes(raw[i:i+4], "big")
        if raw[i+4:i+8] in (b"IHDR", b"IDAT", b"IEND"):
            out.extend(raw[i:end])
        i = end
    path.write_bytes(out)


VIEWS = {"front": HEAD_TURN, "portrait": -23, "rear": 142}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--size", type=int, default=560)
    parser.add_argument("--samples", type=int, default=8)
    parser.add_argument("--views", nargs="+", choices=list(VIEWS), default=list(VIEWS))
    args = parser.parse_args()
    target = args.output.resolve()
    target.mkdir(parents=True, exist_ok=True)
    scene, cameras = build()
    scene.render.engine = "CYCLES"
    scene.render.use_persistent_data = True
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 2
    scene.cycles.device = "CPU"
    scene.cycles.samples = args.samples
    scene.cycles.use_denoising = True
    scene.cycles.denoiser = "OPENIMAGEDENOISE"
    scene.cycles.max_bounces = 3
    scene.render.resolution_percentage = 100
    scene.render.resolution_x = scene.render.resolution_y = args.size
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.render.filepath = "//portrait.png"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(target / "character.blend"), compress=True, check_existing=False)
    for view in args.views:
        dest = target / f"{view}.png"
        scene.camera = cameras[view]
        scene.render.filepath = str(dest)
        bpy.ops.render.render(write_still=True)
        strip_annotations(dest)


if __name__ == "__main__":
    main()
