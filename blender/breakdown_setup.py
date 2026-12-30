# -*- coding: utf-8 -*-
"""
3D Breakdown Setup  (Blender 4.2+)

يجهّز كاميرا عمودية تدور حول الشخصية + 10 مراحل عرض لنفس المشهد:
RIG, ANIMATION, WIREFRAME, ENVIRONMENT, CLAY, NORMALS, DEPTH, DIFFUSE, TEXTURES, FINAL

داخل Blender : تبويب Scripting > Open > Run Script ، ثم في نافذة 3D اضغط N > Breakdown
من الطرفية   : blender -b file.blend --python breakdown_setup.py -- --render
خيارات       : --scale 50   --samples 16   --step 2   --stages 1,3,10   --full   --out DIR

إن لم يوجد Armature في المشهد تُبنى شخصية تجريبية في مشهد مستقل، ولا يُمسّ مشهدك.
"""
import json
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector, noise

# ───────────────────────── الإعدادات: عدّل هنا ─────────────────────────
CONFIG = {
    "armature": "",            # اسم الهيكل العظمي. فارغ = أول هيكل ظاهر
    "ground": "",              # اسم الأرضية. فارغ = اكتشاف تلقائي
    "build_environment": True,  # بناء بحيرة وجبال إن لم تكن لديك بيئة

    "resolution": (1080, 1920),
    "fps": 30,
    "seconds": 20,             # المدة الكلية
    "loop_short_action": True,  # تكرار الحركة إن كانت أقصر من المدة

    "lens": 35,
    "distance": 3.4,           # بُعد الكاميرا (بأضعاف طول الشخصية)
    "camera_height": 0.95,     # ارتفاعها (بأضعاف الطول)
    "look_height": 0.55,       # النقطة التي تنظر إليها
    "orbit_start": 0,          # زاوية البداية. 0 = أمام الشخصية
    "orbit_degrees": 200,      # مقدار الدوران طوال الفيديو

    "engine": "CYCLES",        # CYCLES أو EEVEE (أسرع)
    "samples": 64,             # جودة TEXTURES و FINAL
    "samples_fast": 16,        # جودة بقية المراحل

    "output": "",              # فارغ = مجلد breakdown بجانب ملف blend
    "format": "PNG",           # PNG (أفضل) أو MP4 (أسهل في CapCut)
    "handles": 15,             # إطارات إضافية حول كل مرحلة لأجل الانتقالات
    "full_length": False,      # True = كل مرحلة بطول الفيديو كاملًا (بطيء)
}

# (الاسم، الوزن الزمني)
STAGES = [
    ("RIG", 1.0), ("ANIMATION", 2.0), ("WIREFRAME", 1.1), ("ENVIRONMENT", 2.2),
    ("CLAY", 1.1), ("NORMALS", 2.0), ("DEPTH", 1.1), ("DIFFUSE", 1.1),
    ("TEXTURES", 1.4), ("FINAL", 7.0),
]
# ────────────────────────────────────────────────────────────────────────

NAMES = [s[0] for s in STAGES]
GEO = {"MESH", "CURVE", "SURFACE", "FONT", "META", "CURVES"}
VISIBLE = {  # أي الأدوار تظهر في كل مرحلة
    "RIG": {"TPOSE", "GRID"},
    "ANIMATION": {"BONES", "GRID"},
    "WIREFRAME": {"CHAR", "GRID"},
    "ENVIRONMENT": {"CHAR", "ENV", "GRID"},
    "CLAY": {"CHAR", "ENV", "GROUND", "SUN"},
    "NORMALS": {"CHAR", "ENV", "GROUND"},
    "DEPTH": {"CHAR", "ENV", "GROUND"},
    "DIFFUSE": {"CHAR", "ENV", "GROUND"},
    "TEXTURES": {"CHAR", "ENV", "GROUND", "SUN"},
    "FINAL": {"CHAR", "ENV", "GROUND", "USERLIGHT"},
}


# ══════════════ أدوات عامة ══════════════
def tag(idblock):
    idblock["bd_gen"] = True
    return idblock


def new_object(scene, name, data, role=None):
    ob = tag(bpy.data.objects.new(name, data))
    col = bpy.data.collections.get(scene.get("bd_collection", ""))
    if col is None:
        col = tag(bpy.data.collections.new("Breakdown"))
        scene.collection.children.link(col)
        scene["bd_collection"] = col.name
    col.objects.link(ob)
    if role:
        ob["bd_role"] = role
    return ob


def new_mesh(name, verts, faces, mats=(), mat_index=None, smooth=False):
    me = tag(bpy.data.meshes.new(name))
    me.from_pydata(verts, [], faces)
    for m in mats:
        me.materials.append(m)
    if mat_index:
        me.polygons.foreach_set("material_index", mat_index)
    me.polygons.foreach_set("use_smooth", [smooth] * len(me.polygons))
    me.update()
    return me


def node_tree(idblock):
    if not idblock.node_tree:
        idblock.use_nodes = True
    return idblock.node_tree


def blank_material(name):
    mat = tag(bpy.data.materials.new(name))
    nt = node_tree(mat)
    nt.nodes.clear()
    return mat, nt, nt.nodes.new("ShaderNodeOutputMaterial")


def add(nt, kind, inputs=None, **props):
    """ينشئ عقدة. inputs: قيمة ثابتة أو مخرج عقدة أخرى."""
    n = nt.nodes.new(kind)
    for k, v in props.items():
        setattr(n, k, v)
    for k, v in (inputs or {}).items():
        if isinstance(v, bpy.types.NodeSocket):
            nt.links.new(v, n.inputs[k])
        else:
            n.inputs[k].default_value = v
    return n


def rgb(r, g, b):
    return (r, g, b, 1.0)


# ══════════════ خامات المراحل ══════════════
def mat_wire(name, line, fill, strength, pixels):
    mat, nt, out = blank_material(name)
    wire = add(nt, "ShaderNodeWireframe", {"Size": pixels}, use_pixel_size=True)
    body = add(nt, "ShaderNodeEmission", {"Color": fill})
    glow = add(nt, "ShaderNodeEmission", {"Color": line, "Strength": strength})
    mix = add(nt, "ShaderNodeMixShader", {0: wire.outputs[0], 1: body.outputs[0], 2: glow.outputs[0]})
    nt.links.new(mix.outputs[0], out.inputs["Surface"])
    return mat


def mat_emit(name, color, strength=1.0):
    mat, nt, out = blank_material(name)
    em = add(nt, "ShaderNodeEmission", {"Color": color, "Strength": strength})
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return mat


def mat_clay():
    mat, nt, out = blank_material("BD_Clay")
    b = add(nt, "ShaderNodeBsdfPrincipled", {"Base Color": rgb(.42, .42, .42), "Roughness": .6})
    nt.links.new(b.outputs[0], out.inputs["Surface"])
    return mat


def mat_clay_ground():
    mat, nt, out = blank_material("BD_ClayGround")
    b = add(nt, "ShaderNodeBsdfPrincipled", {"Base Color": rgb(.3, .3, .3), "Roughness": .12})
    nt.links.new(b.outputs[0], out.inputs["Surface"])
    return mat


def mat_normals():
    """اتجاه السطح بالنسبة للكاميرا: أحمر = يمين، أخضر = أعلى، أزرق = نحو الكاميرا."""
    mat, nt, out = blank_material("BD_Normals")
    geo = add(nt, "ShaderNodeNewGeometry")
    cam = add(nt, "ShaderNodeVectorTransform", {0: geo.outputs["Normal"]},
              vector_type="NORMAL", convert_from="WORLD", convert_to="CAMERA")
    rng = add(nt, "ShaderNodeVectorMath", {0: cam.outputs[0], 1: (.5, .5, -.5), 2: (.5, .5, .5)},
              operation="MULTIPLY_ADD")
    em = add(nt, "ShaderNodeEmission", {"Color": rng.outputs[0]})
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return mat


def mat_depth(near):
    mat, nt, out = blank_material("BD_Depth")
    cam = add(nt, "ShaderNodeCameraData")
    div = add(nt, "ShaderNodeMath", {0: near, 1: cam.outputs["View Z Depth"]},
              operation="DIVIDE", use_clamp=True)
    pw = add(nt, "ShaderNodeMath", {0: div.outputs[0], 1: .8}, operation="POWER")
    em = add(nt, "ShaderNodeEmission", {"Color": pw.outputs[0]})
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return mat


def mat_grid(unit):
    """أرضية سوداء عاكسة عليها خطوط شبكة."""
    mat, nt, out = blank_material("BD_Grid")
    tc = add(nt, "ShaderNodeTexCoord")
    sep = add(nt, "ShaderNodeSeparateXYZ", {0: tc.outputs["Object"]})
    lines = []
    for axis in (0, 1):
        # المسافة إلى أقرب خط
        pp = add(nt, "ShaderNodeMath", {0: sep.outputs[axis], 1: unit * .5}, operation="PINGPONG")
        lines.append(add(nt, "ShaderNodeMath", {0: pp.outputs[0], 1: unit * .011},
                         operation="LESS_THAN").outputs[0])
    either = add(nt, "ShaderNodeMath", {0: lines[0], 1: lines[1]}, operation="MAXIMUM")
    dist = add(nt, "ShaderNodeCameraData")
    fade = add(nt, "ShaderNodeMapRange", {"Value": dist.outputs["View Distance"], "From Min": unit * 4,
                                          "From Max": unit * 60, "To Min": 1.0, "To Max": 0.0})
    power = add(nt, "ShaderNodeMath", {0: either.outputs[0], 1: fade.outputs[0]}, operation="MULTIPLY")
    gloss = add(nt, "ShaderNodeBsdfPrincipled", {"Base Color": rgb(.004, .005, .008), "Roughness": .08,
                                                 "Emission Color": rgb(.16, .27, .42),
                                                 "Emission Strength": power.outputs[0]})
    nt.links.new(gloss.outputs[0], out.inputs["Surface"])
    return mat


def flat_copy(src, cache):
    """نسخة مسطّحة من الخامة الأصلية: اللون فقط بلا إضاءة (مع الحفاظ على الشفافية)."""
    key = src.name if src else ""
    if key in cache:
        return cache[key]
    if src is None:
        mat = mat_emit("BD_Flat_None", rgb(.8, .8, .8))
    else:
        mat = tag(src.copy())
        mat.name = "BD_Flat_" + src.name
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None) if nt else None
        out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None) if nt else None
        if bsdf and out:
            def source(name):
                s = bsdf.inputs[name]
                return s.links[0].from_socket if s.is_linked else s.default_value
            em = add(nt, "ShaderNodeEmission", {"Color": source("Base Color")})
            tr = add(nt, "ShaderNodeBsdfTransparent")
            mix = add(nt, "ShaderNodeMixShader", {0: source("Alpha"), 1: tr.outputs[0], 2: em.outputs[0]})
            nt.links.new(mix.outputs[0], out.inputs["Surface"])
        else:
            bpy.data.materials.remove(mat)
            mat = mat_emit("BD_Flat_" + src.name, tuple(src.diffuse_color))
    cache[key] = mat
    return mat


def make_world(name, color, strength=1.0):
    w = tag(bpy.data.worlds.new(name))
    nt = node_tree(w)
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = add(nt, "ShaderNodeBackground", {"Color": color, "Strength": strength})
    nt.links.new(bg.outputs[0], out.inputs["Surface"])
    return w


def make_sky():
    """سماء إجرائية مع غيوم. استبدلها بـ HDRI للحصول على نتيجة أكثر واقعية."""
    w = make_world("BD_Sky", rgb(1, 1, 1), 1.0)
    nt = w.node_tree
    bg = next(n for n in nt.nodes if n.type == "BACKGROUND")
    tc = add(nt, "ShaderNodeTexCoord")
    sep = add(nt, "ShaderNodeSeparateXYZ", {0: tc.outputs["Generated"]})
    grad = add(nt, "ShaderNodeValToRGB", {0: sep.outputs["Z"]})
    r = grad.color_ramp
    r.elements[0].color, r.elements[0].position = rgb(.78, .80, .84), 0.0
    r.elements[1].color, r.elements[1].position = rgb(.10, .26, .60), .75
    r.elements.new(.25).color = rgb(.36, .56, .84)
    stretch = add(nt, "ShaderNodeVectorMath", {0: tc.outputs["Generated"], 1: (1, 1, 3.2)}, operation="MULTIPLY")
    clouds = add(nt, "ShaderNodeTexNoise", {"Vector": stretch.outputs[0], "Scale": 2.6, "Detail": 8, "Roughness": .58})
    mask = add(nt, "ShaderNodeMapRange", {"Value": clouds.outputs[0], "From Min": .50, "From Max": .68})
    mix = add(nt, "ShaderNodeMixRGB", {0: mask.outputs[0], 1: grad.outputs[0], 2: rgb(1.0, .93, .86)})
    nt.links.new(mix.outputs[0], bg.inputs["Color"])
    return w


# ══════════════ تحليل المشهد ══════════════
def find_armature(scene):
    if CONFIG["armature"]:
        ob = scene.objects.get(CONFIG["armature"])
        if ob is None or ob.type != "ARMATURE":
            raise RuntimeError("Armature not found: " + CONFIG["armature"])
        return ob
    rigs = [o for o in scene.objects if o.type == "ARMATURE" and not o.hide_render]
    # الأفضلية لهيكل عليه حركة
    rigs.sort(key=lambda o: not (o.animation_data and o.animation_data.action))
    return rigs[0] if rigs else None


def belongs_to(ob, rig):
    if any(m.type == "ARMATURE" and m.object == rig for m in ob.modifiers):
        return True
    p = ob.parent
    while p:
        if p == rig:
            return True
        p = p.parent
    return False


def world_bounds(ob):
    if ob.type == "MESH" and ob.data.vertices:
        pts = [ob.matrix_world @ v.co for v in ob.data.vertices]
    else:
        pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    return (Vector([min(p[i] for p in pts) for i in range(3)]),
            Vector([max(p[i] for p in pts) for i in range(3)]))


def shown_bones(rig):
    bones = [b for b in rig.data.bones if b.use_deform and b.length > 1e-6]
    return bones or list(rig.data.bones)


def find_hips(rig):
    for word in ("hips", "pelvis", "hip", "torso", "spine", "root"):
        for b in rig.data.bones:
            if word in b.name.lower():
                return b
    return next(b for b in rig.data.bones if b.parent is None)


def assign_roles(scene, rig):
    chars, envs = [], []
    for ob in scene.objects:
        if ob.get("bd_role") or ob.hide_render:
            continue
        if ob.type == "LIGHT":
            ob["bd_role"] = "USERLIGHT"
        elif ob.type in GEO:
            is_char = belongs_to(ob, rig)
            ob["bd_role"] = "CHAR" if is_char else "ENV"
            (chars if is_char else envs).append(ob)
    ground = None
    if CONFIG["ground"]:
        ground = scene.objects.get(CONFIG["ground"])
        if ground is None:
            raise RuntimeError("Ground not found: " + CONFIG["ground"])
    else:
        best = 0
        for ob in envs:
            lo, hi = world_bounds(ob)
            d = hi - lo
            width = min(d.x, d.y)
            if width > best and d.z < width * .02:
                ground, best = ob, width
    if ground:
        ground["bd_role"] = "GROUND"
    return chars, envs, ground


# ══════════════ الهيكل العظمي كمجسّم قابل للرندر ══════════════
def build_skeleton(scene, rig, mw, height, hips_xy, ground_z, target):
    """العظام لا تظهر في الرندر، لذلك نبني لها مجسّمات تتبع الحركة."""
    mats = [mat_wire("BD_Bone", rgb(.35, .65, 1), rgb(.03, .07, .13), 1.6, 1.3),
            mat_emit("BD_Joint", rgb(1, .55, .12), 1.6)]
    verts, faces, idx, owner = [], [], [], []

    def put(points, polys, mat, bone):
        base = len(verts)
        verts.extend(points)
        owner.extend([bone.name] * len(points))
        faces.extend([tuple(base + i for i in f) for f in polys])
        idx.extend([mat] * len(polys))

    octa = [(0, 2, 1), (0, 3, 2), (0, 4, 3), (0, 1, 4), (5, 1, 2), (5, 2, 3), (5, 3, 4), (5, 4, 1)]
    for b in shown_bones(rig):
        head, tail = mw @ b.head_local, mw @ b.tail_local
        length = (tail - head).length
        rot = (tail - head).to_track_quat("Y", "Z").to_matrix()
        w = min(length * .11, height * .035)
        ring = [head + rot @ Vector((x * w, length * .12, z * w))
                for x, z in ((1, 1), (-1, 1), (-1, -1), (1, -1))]
        put([head] + ring + [tail], octa, 0, b)
        j = min(height * .009, length * .16)
        for c in (head, tail):
            put([c + Vector(p) * j for p in
                 ((0, 0, 1), (1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0), (0, 0, -1))],
                [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 1), (5, 2, 1), (5, 3, 2), (5, 4, 3), (5, 1, 4)], 1, b)

    # النسخة المتحركة
    # ابن للهيكل وبإحداثياته المحلية، فيبقى صحيحًا حتى لو تحرك الهيكل نفسه
    inv = mw.inverted()
    bones = new_object(scene, "BD_Bones", new_mesh("BD_Bones", [inv @ v for v in verts], faces, mats, idx), "BONES")
    bones.parent = rig
    groups = {}
    for i, name in enumerate(owner):
        groups.setdefault(name, []).append(i)
    for name, ids in groups.items():
        bones.vertex_groups.new(name=name).add(ids, 1.0, "REPLACE")
    mod = bones.modifiers.new("Armature", "ARMATURE")
    mod.object = rig

    # نسخة T-pose ثابتة تبقى في منتصف الكادر
    off = Vector((hips_xy.x, hips_xy.y, ground_z))
    tpose = new_object(scene, "BD_TPose",
                       new_mesh("BD_TPose", [v - off for v in verts], faces, mats, idx), "TPOSE")
    tpose.location.z = ground_z
    con = tpose.constraints.new("COPY_LOCATION")
    con.target, con.use_z = target, False


# ══════════════ البيئة والشخصية التجريبية ══════════════
def simple_material(name, color, rough=.6):
    mat, nt, out = blank_material(name)
    b = add(nt, "ShaderNodeBsdfPrincipled", {"Base Color": color, "Roughness": rough})
    nt.links.new(b.outputs[0], out.inputs["Surface"])
    return mat


def build_environment(scene, center, ground_z, u):
    """بحيرة متجمدة وحلقة جبال. u = مقياس المشهد (1 لشخصية طولها 1.75م)."""
    # البحيرة
    mat, nt, out = blank_material("BD_Ice")
    tc = add(nt, "ShaderNodeTexCoord")
    n = add(nt, "ShaderNodeTexNoise", {"Vector": tc.outputs["Object"], "Scale": .35 / u, "Detail": 5})
    tint = add(nt, "ShaderNodeMixRGB", {0: n.outputs[0], 1: rgb(.004, .03, .06), 2: rgb(.02, .12, .19)})
    rough = add(nt, "ShaderNodeMapRange", {"Value": n.outputs[0], "To Min": .01, "To Max": .09})
    b = add(nt, "ShaderNodeBsdfPrincipled", {"Base Color": tint.outputs[0], "Roughness": rough.outputs[0],
                                             "IOR": 1.9})
    nt.links.new(b.outputs[0], out.inputs["Surface"])
    s = 400 * u
    lake = new_object(scene, "BD_Lake", new_mesh(
        "BD_Lake", [(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [(0, 1, 2, 3)], [mat]), "GROUND")
    lake.location = (center.x, center.y, ground_z)

    # الجبال
    mat, nt, out = blank_material("BD_Mountain")
    geo = add(nt, "ShaderNodeNewGeometry")
    tc = add(nt, "ShaderNodeTexCoord")
    slope = add(nt, "ShaderNodeSeparateXYZ", {0: geo.outputs["Normal"]})
    pos = add(nt, "ShaderNodeSeparateXYZ", {0: tc.outputs["Object"]})
    n = add(nt, "ShaderNodeTexNoise", {"Vector": tc.outputs["Object"], "Scale": .12 / u, "Detail": 8})
    jitter = add(nt, "ShaderNodeMath", {0: n.outputs[0], 1: .7, 2: slope.outputs["Z"]}, operation="MULTIPLY_ADD")
    snow = add(nt, "ShaderNodeMapRange", {"Value": jitter.outputs[0], "From Min": .95, "From Max": 1.05})
    peak = add(nt, "ShaderNodeMixRGB", {0: snow.outputs[0], 1: rgb(.07, .075, .085), 2: rgb(.82, .86, .92)})
    level = add(nt, "ShaderNodeMath", {0: n.outputs[0], 1: 22 * u, 2: pos.outputs["Z"]}, operation="MULTIPLY_ADD")
    forest = add(nt, "ShaderNodeMapRange", {"Value": level.outputs[0], "From Min": 17 * u, "From Max": 23 * u})
    col = add(nt, "ShaderNodeMixRGB", {0: forest.outputs[0], 1: rgb(.018, .04, .025), 2: peak.outputs[0]})
    b = add(nt, "ShaderNodeBsdfPrincipled", {"Base Color": col.outputs[0], "Roughness": .9})
    nt.links.new(b.outputs[0], out.inputs["Surface"])
    around, deep = 420, 44
    verts, faces = [], []
    for j in range(deep):
        t = j / (deep - 1)
        r = 95 + 130 * t
        for i in range(around):
            a = 2 * math.pi * i / around
            p = Vector((math.cos(a) * r, math.sin(a) * r, 0))
            ridge = sum((1 - abs(noise.noise(p * f + Vector((7, 3, 1))))) ** 2 * k
                        for f, k in ((.014, .55), (.034, .25), (.09, .13), (.2, .07)))
            z = 64 * math.sin(min(1, t * 1.25) * math.pi / 2) ** 1.3 * max(0, ridge - .28) * 1.35
            verts.append((p.x * u, p.y * u, (z - (.5 if j == 0 else 0)) * u))
    for j in range(deep - 1):
        for i in range(around):
            k = (i + 1) % around
            faces.append((j * around + i, j * around + k, (j + 1) * around + k, (j + 1) * around + i)[::-1])
    m = new_object(scene, "BD_Mountains", new_mesh("BD_Mountains", verts, faces, [mat], smooth=True), "ENV")
    m.location = (center.x, center.y, ground_z)


def build_demo_character(scene, frames):
    """شخصية بسيطة تتزلج، للتجربة فقط."""
    layout = {  # الاسم: (الأب، البداية، النهاية، نصف القطر، الخامة)
        "Hips": (None, (0, 0, 1.0), (0, 0, 1.12), .135, 0),
        "Spine": ("Hips", (0, 0, 1.12), (0, 0, 1.44), .13, 0),
        "Neck": ("Spine", (0, 0, 1.44), (0, 0, 1.54), .055, 1),
        "Head": ("Neck", (0, 0, 1.54), (0, 0, 1.78), .098, 1),
    }
    for sd, x in (("Left", 1), ("Right", -1)):
        layout.update({
            sd + "Shoulder": ("Spine", (.03 * x, 0, 1.41), (.17 * x, 0, 1.42), .06, 0),
            sd + "Arm": (sd + "Shoulder", (.17 * x, 0, 1.42), (.44 * x, 0, 1.42), .05, 0),
            sd + "ForeArm": (sd + "Arm", (.44 * x, 0, 1.42), (.69 * x, 0, 1.42), .042, 0),
            sd + "Hand": (sd + "ForeArm", (.69 * x, 0, 1.42), (.86 * x, 0, 1.42), .036, 2),
            sd + "UpLeg": ("Hips", (.095 * x, 0, 1.0), (.095 * x, 0, .54), .078, 3),
            sd + "Leg": (sd + "UpLeg", (.095 * x, 0, .54), (.095 * x, 0, .1), .062, 2),
            sd + "Foot": (sd + "Leg", (.095 * x, .04, .06), (.095 * x, -.17, .045), .044, 2),
        })
    arm = tag(bpy.data.armatures.new("BD_DemoRig"))
    rig = new_object(scene, "BD_DemoRig", arm)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    for name, (parent, h, t, _, _) in layout.items():
        eb = arm.edit_bones.new(name)
        eb.head, eb.tail = h, t
        if parent:
            eb.parent = arm.edit_bones[parent]
    bpy.ops.object.mode_set(mode="OBJECT")

    # الجسم: شكل بيضاوي لكل عظمة + تنورة
    mats = [simple_material("BD_Dress", rgb(.55, .015, .02), .8), simple_material("BD_Skin", rgb(.62, .36, .26), .5),
            simple_material("BD_White", rgb(.8, .77, .7), .7), simple_material("BD_Tights", rgb(.02, .02, .025), .7),
            simple_material("BD_Hair", rgb(.025, .015, .01), .4)]
    verts, faces, idx, groups = [], [], [], {}

    def rings(rows, segs, mat, bone):
        """rows: قائمة (مركز، محور س، محور ص) لكل حلقة"""
        base = len(verts)
        for c, ax, ay in rows:
            for i in range(segs):
                a = 2 * math.pi * i / segs
                verts.append(c + ax * math.cos(a) + ay * math.sin(a))
        for j in range(len(rows) - 1):
            for i in range(segs):
                k = (i + 1) % segs
                faces.append((base + j * segs + i, base + j * segs + k,
                              base + (j + 1) * segs + k, base + (j + 1) * segs + i))
                idx.append(mat)
        groups.setdefault(bone, []).extend(range(base, len(verts)))

    def capsule(h, t, rad, mat, bone):
        h, t = Vector(h), Vector(t)
        d = t - h
        q = d.to_track_quat("Z", "Y").to_matrix()
        rows = []
        for j in range(13):
            s = j / 12
            r = rad * max(.02, 1 - abs(2 * s - 1) ** 4) ** .5
            rows.append((h - d.normalized() * rad * .5 + d.normalized() * (d.length + rad) * s,
                         q @ Vector((r, 0, 0)), q @ Vector((0, r, 0))))
        rings(rows, 20, mat, bone)

    for name, (_, h, t, rad, mat) in layout.items():
        capsule(h, t, rad, mat, name)
    capsule((0, .035, 1.60), (0, .035, 1.77), .108, 4, "Head")
    capsule((0, .11, 1.42), (0, .06, 1.66), .06, 4, "Head")
    skirt = [(1.16, .13), (1.05, .165), (.93, .21), (.80, .26), (.70, .30)]
    rings([(Vector((0, 0, z)), Vector((r, 0, 0)), Vector((0, r * .9, 0))) for z, r in skirt], 40, 0, "Hips")
    rings([(Vector((0, 0, z)), Vector((r, 0, 0)), Vector((0, r * .9, 0))) for z, r in
           ((.70, .302), (.66, .315))], 40, 2, "Hips")
    body = new_object(scene, "BD_DemoBody", new_mesh("BD_DemoBody", verts, faces, mats, idx, True), "CHAR")
    for name, ids in groups.items():
        body.vertex_groups.new(name=name).add(ids, 1.0, "REPLACE")
    body.modifiers.new("Armature", "ARMATURE").object = rig
    body.parent = rig

    # حركة تزلج إجرائية. الدوران حول محاور العالم ثم يُحوَّل إلى محاور العظمة
    pose = rig.pose.bones
    for pb in pose:
        pb.rotation_mode = "QUATERNION"

    def turn(name, frame, x=0, y=0, z=0):
        rest = pose[name].bone.matrix_local.to_3x3()
        r = (Matrix.Rotation(z, 3, "Z") @ Matrix.Rotation(y, 3, "Y") @ Matrix.Rotation(x, 3, "X"))
        pose[name].rotation_quaternion = (rest.inverted() @ r @ rest).to_quaternion()
        pose[name].keyframe_insert("rotation_quaternion", frame=frame)

    for f in range(1, frames + 5, 4):
        t = (f - 1) / 30
        s, c = math.sin(t * 2.4), math.cos(t * 2.4)
        rig.location = (1.1 * math.sin(t * .7), .7 * math.sin(t * 1.4), -.03 - .02 * abs(s))
        rig.keyframe_insert("location", frame=f)
        rig.rotation_euler.z = t * 1.1 + .5 * math.sin(t * .9)
        rig.keyframe_insert("rotation_euler", index=2, frame=f)
        turn("Hips", f, x=.12, y=.10 * s)
        turn("Spine", f, x=.16 + .05 * c, y=-.14 * s, z=.22 * c)
        turn("Head", f, x=-.18, z=-.15 * c)
        for sd, x in (("Left", 1), ("Right", -1)):
            w = s * x
            turn(sd + "Arm", f, y=x * (.30 + .28 * w), z=x * .45 * c * x)
            turn(sd + "ForeArm", f, z=-x * (.30 + .2 * w))
            lift = max(0, w)
            turn(sd + "UpLeg", f, x=.55 * lift - .10, y=-x * .22 * lift)
            turn(sd + "Leg", f, x=.75 * lift + .10)
            turn(sd + "Foot", f, x=.35 * lift - .05)
    return rig


# ══════════════ الحركة والكاميرا ══════════════
def prepare_action(scene, rig, frames):
    """يعيد (أول إطار، آخر إطار) ويكرر الحركة القصيرة عبر NLA عند الحاجة."""
    ad = rig.animation_data
    if not ad or not ad.action:
        if not (ad and any(t.strips for t in ad.nla_tracks)):
            print("[Breakdown] WARNING: the armature has no animation.")
        return scene.frame_start, scene.frame_start + frames - 1
    action = ad.action
    a, b = (int(round(v)) for v in action.frame_range)
    length = b - a
    if length >= frames - 1 or length < 2:
        return a, a + frames - 1
    if not CONFIG["loop_short_action"]:
        print(f"[Breakdown] WARNING: action is only {length + 1} frames; video shortened.")
        return a, b
    slot = getattr(ad, "action_slot", None)
    rig["bd_action"] = action
    track = ad.nla_tracks.new()
    track.name = "BD_Loop"
    strip = track.strips.new("BD_Loop", a, action)
    if slot is not None and hasattr(strip, "action_slot"):
        strip.action_slot = slot
    strip.repeat = math.ceil(frames / length) + 1
    ad.action = None
    print(f"[Breakdown] Action looped x{strip.repeat:.0f}.")
    return a, a + frames - 1


def build_camera(scene, rig, hips, height, ground_z, start, end):
    """target يتبع الحوض بنعومة، والكاميرا ابنة له فتدور معه."""
    step = 4
    samples = []
    for f in range(start, end + step, step):
        scene.frame_set(f)
        ev = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
        samples.append((f, (ev.matrix_world @ ev.pose.bones[hips.name].head).xy))
    target = new_object(scene, "BD_CameraTarget", None)
    target.empty_display_size = height * .2
    target.location.z = ground_z + height * CONFIG["look_height"]
    win = 4  # تنعيم: متوسط متحرك حتى لا تهتز الكاميرا مع الخطوات
    for i, (f, _) in enumerate(samples):
        near = [p for _, p in samples[max(0, i - win):i + win + 1]]
        mean = sum(near, Vector((0, 0))) / len(near)
        target.location.xy = mean
        target.keyframe_insert("location", index=0, frame=f)
        target.keyframe_insert("location", index=1, frame=f)

    # دوران بسرعة ثابتة
    speed = math.radians(CONFIG["orbit_degrees"]) / max(1, end - start)
    drv = target.driver_add("rotation_euler", 2).driver
    drv.type = "SCRIPTED"
    drv.expression = f"{math.radians(CONFIG['orbit_start']):.6f} + (frame - {start}) * {speed:.8f}"

    data = tag(bpy.data.cameras.new("BD_Camera"))
    cam = new_object(scene, "BD_Camera", data)
    cam.parent = target
    offset = Vector((0, -CONFIG["distance"] * height, (CONFIG["camera_height"] - CONFIG["look_height"]) * height))
    cam.location = offset
    cam.rotation_euler = (-offset).to_track_quat("-Z", "Y").to_euler()
    data.lens = CONFIG["lens"]
    data.clip_start, data.clip_end = height * .02, height * 1000
    return target, cam


def stage_windows(start, end):
    total = sum(w for _, w in STAGES)
    out, acc = [], 0
    for _, w in STAGES:
        a = start + round((end - start + 1) * acc / total)
        acc += w
        out.append((a, start + round((end - start + 1) * acc / total) - 1))
    return out


# ══════════════ حفظ حالة المستخدم واسترجاعها ══════════════
RENDER_KEYS = ("engine", "resolution_x", "resolution_y", "resolution_percentage", "fps", "fps_base",
               "filepath", "use_motion_blur")


def save_state(scene):
    r = scene.render
    scene["bd_state"] = json.dumps({
        "render": {k: getattr(r, k) for k in RENDER_KEYS},
        "frames": [scene.frame_start, scene.frame_end, scene.frame_current],
        "view": [scene.view_settings.view_transform, scene.view_settings.look],
    })
    if scene.camera:
        scene["bd_camera"] = scene.camera
    if scene.world:
        scene["bd_world"] = scene.world


def restore_materials(ob):
    links = ob.get("bd_links")
    if links is None:
        return
    for i, (slot, was_object) in enumerate(zip(ob.material_slots, links)):
        if was_object:
            slot.material = ob.get(f"bd_mat_{i}")
        elif slot.link == "OBJECT":
            slot.material = None
            slot.link = "DATA"
        if f"bd_mat_{i}" in ob:
            del ob[f"bd_mat_{i}"]
    del ob["bd_links"]


def override_materials(ob, pick):
    """يستبدل الخامات على مستوى الكائن فقط، فتبقى خاماتك الأصلية سليمة."""
    if not ob.material_slots:
        if not hasattr(ob.data, "materials"):
            return
        ob.data.materials.append(None)
    ob["bd_links"] = [int(s.link == "OBJECT") for s in ob.material_slots]
    for i, slot in enumerate(ob.material_slots):
        original = slot.material
        if original:
            ob[f"bd_mat_{i}"] = original
        slot.link = "OBJECT"
        slot.material = pick(original)


def cleanup(scene):
    """يحذف كل ما أنشأه السكربت ويعيد المشهد كما كان."""
    for ob in list(scene.objects):
        restore_materials(ob)
        if "bd_hidden" in ob:
            ob.hide_render = ob.hide_viewport = False
            del ob["bd_hidden"]
        if "bd_action" in ob:
            ad = ob.animation_data
            for t in [t for t in ad.nla_tracks if t.name.startswith("BD_Loop")]:
                ad.nla_tracks.remove(t)
            ad.action = ob["bd_action"]
            del ob["bd_action"]
        if "bd_role" in ob:
            del ob["bd_role"]
    if "bd_state" in scene:
        st = json.loads(scene["bd_state"])
        for k, v in st["render"].items():
            setattr(scene.render, k, v)
        scene.frame_start, scene.frame_end = st["frames"][:2]
        scene.view_settings.view_transform, scene.view_settings.look = st["view"]
        scene.camera = scene.get("bd_camera")
        scene.world = scene.get("bd_world")
        scene.frame_set(st["frames"][2])
    for ob in [o for o in scene.objects if o.get("bd_gen")]:
        bpy.data.objects.remove(ob, do_unlink=True)
    col = bpy.data.collections.get(scene.get("bd_collection", ""))
    if col and col.get("bd_gen"):
        bpy.data.collections.remove(col)
    for key in [k for k in scene.keys() if k.startswith("bd_") and k != "bd_demo_scene"]:
        del scene[key]
    for store in (bpy.data.meshes, bpy.data.armatures, bpy.data.cameras, bpy.data.lights,
                  bpy.data.materials, bpy.data.worlds):
        for block in [b for b in store if b.get("bd_gen") and b.users == 0]:
            store.remove(block)


# ══════════════ الإعداد الرئيسي ══════════════
def setup():
    scene = bpy.context.scene
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    cleanup(scene)
    frames = int(CONFIG["seconds"] * CONFIG["fps"])

    rig = find_armature(scene)
    if rig is None and not scene.get("bd_demo_scene"):
        scene = bpy.data.scenes.new("Breakdown Demo")
        scene["bd_demo_scene"] = True
        bpy.context.window.scene = scene
    save_state(scene)
    scene.render.fps, scene.render.fps_base = CONFIG["fps"], 1.0
    if rig is None:
        print("[Breakdown] No armature found: building a demo character in its own scene.")
        rig = build_demo_character(scene, frames)
    bpy.context.view_layer.update()

    start, end = prepare_action(scene, rig, frames)
    chars, envs, ground = assign_roles(scene, rig)
    chars = [o for o in scene.objects if o.get("bd_role") == "CHAR"]

    # الأبعاد من وضعية T-pose عند أول إطار
    scene.frame_set(start)
    mw = rig.matrix_world.copy()
    pts = [mw @ p for b in shown_bones(rig) for p in (b.head_local, b.tail_local)]
    low, high = min(p.z for p in pts), max(p.z for p in pts)
    height = high - low
    if ground:
        ground_z = world_bounds(ground)[1].z
    else:
        ground_z = min([world_bounds(o)[0].z for o in chars if o.type == "MESH"] + [low])
        if abs(ground_z) < height * .1:
            ground_z = 0.0
    hips = find_hips(rig)
    hips_xy = (mw @ hips.head_local).xy

    target, cam = build_camera(scene, rig, hips, height, ground_z, start, end)
    scene.frame_set((start + end) // 2)
    center = target.matrix_world.translation.copy()
    unit = height / 1.75
    if CONFIG["build_environment"] and not envs:
        build_environment(scene, center, ground_z, unit)
    build_skeleton(scene, rig, mw, height, hips_xy, ground_z, target)

    s = 400 * unit
    grid = new_object(scene, "BD_Grid", new_mesh(
        "BD_Grid", [(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [(0, 1, 2, 3)], [mat_grid(unit * .8)]), "GRID")
    grid.location = (center.x, center.y, ground_z - height * .002)

    light = tag(bpy.data.lights.new("BD_Sun", "SUN"))
    light.energy, light.angle, light.color = 3.0, math.radians(2), (1, .93, .84)
    light.specular_factor = 0  # بلا بقعة محترقة على الجليد
    sun = new_object(scene, "BD_Sun", light, "SUN")
    sun.visible_glossy = False
    sun.rotation_euler = (math.radians(58), 0, math.radians(-50))

    mats = {
        "char_wire": mat_wire("BD_WireChar", rgb(1, .30, .03), rgb(.10, .025, .004), 1.0, 1.0),
        "env_wire": mat_wire("BD_WireEnv", rgb(.10, .30, .42), rgb(.004, .007, .012), 1.0, 1.0),
        "clay": mat_clay(), "clay_ground": mat_clay_ground(), "normals": mat_normals(),
        "depth": mat_depth(height * CONFIG["distance"] * .6),
    }
    for key, m in mats.items():
        m.use_fake_user = False
        scene["bd_m_" + key] = m
    scene["bd_w_dark"] = make_world("BD_WorldDark", rgb(.004, .006, .010))
    scene["bd_w_clay"] = make_world("BD_WorldClay", rgb(.34, .34, .34))
    scene["bd_w_normals"] = make_world("BD_WorldNormals", rgb(.5, .5, 1.0))
    scene["bd_w_depth"] = make_world("BD_WorldDepth", rgb(0, 0, 0))
    scene["bd_w_flat"] = make_world("BD_WorldFlat", rgb(.20, .38, .75))
    scene["bd_w_neutral"] = make_world("BD_WorldNeutral", rgb(.65, .66, .68))
    # نستخدم سماء المستخدم إن كانت HDRI أو Sky Texture، وإلا سماء إجرائية
    own = scene.get("bd_world")
    has_sky = bool(own and own.node_tree and any(n.type in {"TEX_ENVIRONMENT", "TEX_SKY"} for n in own.node_tree.nodes))
    scene["bd_w_final"] = own if has_sky else make_sky()
    scene["bd_own_light"] = has_sky or any(o.get("bd_role") == "USERLIGHT" for o in scene.objects)

    scene["bd_range"] = [start, end]
    scene.camera = cam
    r = scene.render
    r.resolution_x, r.resolution_y = CONFIG["resolution"]
    r.resolution_percentage = 100
    setup_engine(scene)
    apply_stage(scene, "FINAL")
    print(f"[Breakdown] Ready. Frames {start}-{end}, rig '{rig.name}', height {height:.2f}")
    return scene


def setup_engine(scene):
    if CONFIG["engine"].upper().startswith("EEVEE"):
        try:
            scene.render.engine = "BLENDER_EEVEE_NEXT"   # 4.2 - 4.5
        except TypeError:
            scene.render.engine = "BLENDER_EEVEE"        # 5.0+
        if hasattr(scene.eevee, "use_raytracing"):
            scene.eevee.use_raytracing = True            # لانعكاس الجليد
        return
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    try:  # استخدام كرت الشاشة إن وُجد
        prefs = bpy.context.preferences.addons["cycles"].preferences
        kinds = [prefs.compute_device_type] if prefs.compute_device_type != "NONE" else \
            ["OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"]
        for kind in kinds:
            try:
                prefs.compute_device_type = kind
            except TypeError:
                continue
            prefs.get_devices()
            gpus = [d for d in prefs.devices if d.type == kind]
            if gpus:
                if not any(d.use for d in gpus):
                    for d in gpus:
                        d.use = True
                scene.cycles.device = "GPU"
                break
        else:
            prefs.compute_device_type = "NONE"
    except (KeyError, AttributeError):
        pass
    print("[Breakdown] Cycles device:", scene.cycles.device)


def output_dir():
    if CONFIG["output"]:
        return os.path.abspath(bpy.path.abspath(CONFIG["output"]))
    if bpy.data.filepath:
        return bpy.path.abspath("//breakdown")
    return os.path.join(os.path.expanduser("~"), "breakdown")


def apply_stage(scene, name):
    """يحوّل المشهد إلى مرحلة معيّنة: الظهور، الخامات، السماء، الجودة، ومسار الحفظ."""
    if "bd_range" not in scene:
        raise RuntimeError("Run Setup first")
    m = lambda key: scene["bd_m_" + key]
    flat = {}
    pickers = {
        "WIREFRAME": lambda role: lambda o: m("char_wire"),
        "ENVIRONMENT": lambda role: lambda o: m("char_wire" if role == "CHAR" else "env_wire"),
        "CLAY": lambda role: lambda o: m("clay_ground" if role == "GROUND" else "clay"),
        "NORMALS": lambda role: lambda o: m("normals"),
        "DEPTH": lambda role: lambda o: m("depth"),
        "DIFFUSE": lambda role: lambda o: flat_copy(o, flat),
    }
    visible = set(VISIBLE[name])
    if name == "FINAL" and not scene["bd_own_light"]:
        visible.add("SUN")
    for ob in scene.objects:
        role = ob.get("bd_role")
        if not role:
            continue
        restore_materials(ob)
        hide = role not in visible
        ob.hide_render = ob.hide_viewport = hide
        ob["bd_hidden"] = hide
        if not hide and role in {"CHAR", "ENV", "GROUND"} and name in pickers:
            override_materials(ob, pickers[name](role))
    for old in [x for x in bpy.data.materials if x.name.startswith("BD_Flat_") and x.users == 0]:
        bpy.data.materials.remove(old)

    world = {"CLAY": "clay", "NORMALS": "normals", "DEPTH": "depth", "DIFFUSE": "flat",
             "TEXTURES": "neutral", "FINAL": "final"}.get(name, "dark")
    scene.world = scene["bd_w_" + world]

    # Raw للبيانات حتى تكون ألوان Normals صحيحة
    vs = scene.view_settings
    vs.look = "None"
    vs.view_transform = {"NORMALS": "Raw", "DEPTH": "Raw", "FINAL": "AgX", "TEXTURES": "AgX"}.get(name, "Standard")

    quality = name in {"TEXTURES", "FINAL"}
    count = CONFIG["samples"] if quality else CONFIG["samples_fast"]
    if scene.render.engine == "CYCLES":
        scene.cycles.samples = count
        scene.cycles.use_denoising = quality or name == "CLAY"
    else:
        scene.eevee.taa_render_samples = count
    scene.render.use_motion_blur = name == "FINAL"

    i = NAMES.index(name)
    start, end = scene["bd_range"]
    a, b = stage_windows(start, end)[i]
    if CONFIG["full_length"]:
        a, b = start, end
    else:
        a, b = max(start, a - CONFIG["handles"]), min(end, b + CONFIG["handles"])
    scene.frame_start, scene.frame_end = a, b
    if not a <= scene.frame_current <= b:
        scene.frame_set((a + b) // 2)

    label = f"{i + 1:02d}_{name}"
    img = scene.render.image_settings
    if CONFIG["format"].upper() == "MP4":
        if hasattr(img, "media_type"):   # 5.0+
            img.media_type = "VIDEO"
        img.file_format = "FFMPEG"
        ff = scene.render.ffmpeg
        ff.format, ff.codec, ff.constant_rate_factor = "MPEG4", "H264", "HIGH"
        scene.render.filepath = os.path.join(output_dir(), label + "_")
    else:
        if hasattr(img, "media_type"):
            img.media_type = "IMAGE"
        img.file_format, img.color_mode = "PNG", "RGB"
        scene.render.filepath = os.path.join(output_dir(), label, label + "_")
    scene["bd_stage"] = name


def write_timing(scene):
    """ملف يوضح متى تبدأ كل مرحلة في المونتاج."""
    start, end = scene["bd_range"]
    fps = CONFIG["fps"]
    os.makedirs(output_dir(), exist_ok=True)
    path = os.path.join(output_dir(), "timing.csv")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("stage,first_file_frame,place_clip_at_sec,visible_from_sec,visible_to_sec\n")
        for i, (a, b) in enumerate(stage_windows(start, end)):
            first = start if CONFIG["full_length"] else max(start, a - CONFIG["handles"])
            fh.write(f"{i + 1:02d}_{NAMES[i]},{first},{(first - start) / fps:.2f},"
                     f"{(a - start) / fps:.2f},{(b + 1 - start) / fps:.2f}\n")
    return path


def render_stages(scene, names):
    write_timing(scene)
    for n in names:
        apply_stage(scene, n)
        print(f"[Breakdown] Rendering {n}: {scene.frame_start}-{scene.frame_end}")
        bpy.ops.render.render(animation=True, scene=scene.name)
    apply_stage(scene, "FINAL")
    print("[Breakdown] Done:", output_dir())


# ══════════════ اللوحة داخل Blender ══════════════
class BD_OT_setup(bpy.types.Operator):
    bl_idname, bl_label = "breakdown.setup", "Setup / Rebuild"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Build the camera and all stages"

    def execute(self, context):
        try:
            setup()
        except RuntimeError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


class BD_OT_stage(bpy.types.Operator):
    bl_idname, bl_label = "breakdown.stage", "Stage"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Switch the scene to this stage"
    stage: bpy.props.StringProperty()

    def execute(self, context):
        apply_stage(context.scene, self.stage)
        return {"FINISHED"}


class BD_OT_render(bpy.types.Operator):
    bl_idname, bl_label = "breakdown.render", "Render ALL stages"
    bl_description = "Blender will not respond until every stage is rendered"

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        render_stages(context.scene, NAMES)
        self.report({"INFO"}, "Saved to " + output_dir())
        return {"FINISHED"}


class BD_OT_cleanup(bpy.types.Operator):
    bl_idname, bl_label = "breakdown.cleanup", "Remove and restore scene"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Delete everything the script made and restore your scene"

    def execute(self, context):
        cleanup(context.scene)
        return {"FINISHED"}


class BD_PT_panel(bpy.types.Panel):
    bl_idname, bl_label = "BD_PT_panel", "3D Breakdown"
    bl_space_type, bl_region_type, bl_category = "VIEW_3D", "UI", "Breakdown"

    def draw(self, context):
        lay, scene = self.layout, context.scene
        lay.operator("breakdown.setup", icon="FILE_REFRESH")
        if "bd_range" not in scene:
            return
        col = lay.column(align=True)
        for i, n in enumerate(NAMES):
            col.operator("breakdown.stage", text=f"{i + 1:02d}  {n}", depress=scene.get("bd_stage") == n).stage = n
        lay.label(text=f"Frames {scene.frame_start}-{scene.frame_end}")
        lay.operator("render.render", text="Render this stage", icon="RENDER_ANIMATION").animation = True
        lay.operator("breakdown.render", icon="RENDER_RESULT")
        lay.operator("breakdown.cleanup", icon="TRASH")


CLASSES = (BD_OT_setup, BD_OT_stage, BD_OT_render, BD_OT_cleanup, BD_PT_panel)


def register():
    for c in CLASSES:
        old = getattr(bpy.types, c.__name__, None)
        if old:
            bpy.utils.unregister_class(old)
        bpy.utils.register_class(c)


def main():
    import argparse
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser(prog="breakdown_setup.py")
    p.add_argument("--render", action="store_true")
    p.add_argument("--full", action="store_true")
    p.add_argument("--out")
    p.add_argument("--stages", help="1,3,10")
    p.add_argument("--scale", type=int, default=100)
    p.add_argument("--samples", type=int)
    p.add_argument("--step", type=int, default=1)
    a = p.parse_args(argv)
    if a.out:
        CONFIG["output"] = a.out
    if a.full:
        CONFIG["full_length"] = True
    if a.samples:
        CONFIG["samples"] = a.samples
        CONFIG["samples_fast"] = min(a.samples, CONFIG["samples_fast"])
    register()
    scene = setup()
    if a.render:
        scene.render.resolution_percentage = a.scale
        scene.frame_step = a.step
        names = [NAMES[int(i) - 1] for i in a.stages.split(",")] if a.stages else NAMES
        render_stages(scene, names)


if __name__ == "__main__":
    main()
