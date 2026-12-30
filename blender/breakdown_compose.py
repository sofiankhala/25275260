# -*- coding: utf-8 -*-
"""
3D Breakdown Compose  (Blender 4.2+)

يركّب صور المراحل التي أخرجها breakdown_setup.py في فيديو MP4 واحد:
انتقال متوهج يتوسع من عند الشخصية + عناوين + شريط تقدم + رجوع سريع إلى البداية.

داخل Blender : تبويب Scripting > Open > Run Script   (لن يستجيب Blender حتى ينتهي)
من الطرفية   : blender -b --python breakdown_compose.py -- --dir مسار/breakdown
خيارات       : --music song.mp3   --out video.mp4   --preview (ربع الدقة، للتجربة السريعة)

لا يغيّر مشهدك، ولا يحتاج إلى تثبيت أي شيء.
"""
import csv
import math
import os
import re
import shutil
import sys
import tempfile
import time

import bpy
import numpy as np

# ───────────────────────── الإعدادات: عدّل هنا ─────────────────────────
CONFIG = {
    "dir": "",                 # مجلد المراحل. فارغ = breakdown بجانب ملف blend
    "out": "",                 # فارغ = breakdown_final.mp4 داخل نفس المجلد
    "music": "",               # ملف صوت اختياري
    "fps": 30,                 # نفس القيمة في breakdown_setup.py

    "transition": 0.8,         # مدة الانتقال بالثواني
    "glow_color": (1.0, 0.45, 0.12),
    "glow_strength": 1.0,

    "accent": (0.95, 0.48, 0.18),  # لون الجزء الحالي من شريط التقدم
    "title_font": "",          # ملف خط. فارغ = Inter المرفق مع Blender
    "small_font": "",          # فارغ = DejaVu Sans Mono المرفق
    "final_label_seconds": 2.6,  # متى يختفي النص في المرحلة الأخيرة

    "rewind": True,            # رجوع سريع في النهاية ليتكرر الفيديو بسلاسة
    "rewind_stages": ["CLAY", "WIREFRAME", "RIG"],
    "rewind_step": 0.45,       # مدة كل خطوة رجوع

    # نفس قيم الكاميرا في breakdown_setup.py، ليتوسع التوهج على الأرض بمنظور صحيح
    "lens": 35, "distance": 3.4, "camera_height": 0.95, "look_height": 0.55,
}

# المرحلة: (العنوان، الوصف). بالحروف اللاتينية
LABELS = {
    "RIG": ("RIG", "skeleton, T-pose"),
    "ANIMATION": ("ANIMATION", "motion on bones"),
    "WIREFRAME": ("WIREFRAME", "body and clothes"),
    "ENVIRONMENT": ("ENVIRONMENT", "lake and mountains"),
    "CLAY": ("CLAY", "form and shadow"),
    "NORMALS": ("NORMALS", "surface direction"),
    "DEPTH": ("DEPTH", "distance from camera"),
    "DIFFUSE": ("DIFFUSE", "flat base color"),
    "TEXTURES": ("TEXTURES", "materials, neutral light"),
    "FINAL": ("FINAL RENDER", "light, sky, motion blur"),
}
# ────────────────────────────────────────────────────────────────────────


def smooth(x):
    x = np.clip(x, 0, 1)
    return x * x * (3 - 2 * x)


# ══════════════ قراءة وكتابة الصور ══════════════
# كل المصفوفات مقلوبة رأسيًا أثناء القراءة: الصف 0 هو أعلى الصورة
def read_image(path):
    img = bpy.data.images.load(path)
    try:
        w, h = img.size
        if not w:
            raise RuntimeError("Cannot read image: " + path)
        buf = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(buf)
    finally:
        bpy.data.images.remove(img)
    return buf.reshape(h, w, 4)[::-1, :, :3].copy()


class Writer:
    def __init__(self, w, h):
        self.img = bpy.data.images.new("BDC_out", w, h, alpha=False)
        self.img.file_format = "PNG"
        self.buf = np.ones((h, w, 4), np.float32)

    def save(self, rgb, path):
        self.buf[..., :3] = np.clip(rgb[::-1], 0, 1)
        self.img.pixels.foreach_set(self.buf.ravel())
        self.img.filepath_raw = path
        self.img.save()

    def close(self):
        bpy.data.images.remove(self.img)


# ══════════════ المراحل ══════════════
class Stage:
    def __init__(self, root, row, fps, origin):
        self.folder = row["stage"]
        self.name = self.folder.split("_", 1)[1]
        self.start = round(float(row["visible_from_sec"]) * fps)
        self.end = round(float(row["visible_to_sec"]) * fps)   # غير مشمول
        self.origin = origin
        path = os.path.join(root, self.folder)
        self.files = {}
        if os.path.isdir(path):
            for f in os.listdir(path):
                m = re.fullmatch(re.escape(self.folder) + r"_(\d+)\.png", f)
                if m:
                    self.files[int(m.group(1))] = os.path.join(path, f)
        if not self.files:
            raise RuntimeError(f"No PNG frames in {path}. Render this stage with format PNG first.")
        self.numbers = np.array(sorted(self.files))
        self.cache = (None, None)

    def image(self, t):
        """أقرب إطار متوفر للإطار الزمني t"""
        n = int(self.numbers[np.argmin(np.abs(self.numbers - (t + self.origin)))])
        if self.cache[0] != n:
            self.cache = (n, read_image(self.files[n]))
        return self.cache[1]


def load_stages(root, fps):
    timing = os.path.join(root, "timing.csv")
    if not os.path.isfile(timing):
        raise RuntimeError("timing.csv not found in " + root)
    with open(timing, encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    origin = int(rows[0]["first_file_frame"])
    return [Stage(root, r, fps, origin) for r in rows]


# ══════════════ الانتقال المتوهج ══════════════
class Wipe:
    """حقل يحدد متى يصل التوهج إلى كل بكسل: حلقة على الأرض + قبة حول الشخصية."""

    def __init__(self, w, h):
        c = CONFIG
        self.px = max(w, h) / 1920
        focal = c["lens"] / 36 * max(w, h)     # بالبكسل
        x = (np.arange(w, dtype=np.float32) + .5 - w / 2)[None, :] / focal
        y = (h / 2 - np.arange(h, dtype=np.float32) - .5)[:, None] / focal
        # القبة: دائرة حول منتصف الشخصية
        dome = np.hypot(x, y)
        dome = dome / dome.max()
        # الأرض: مسافة نقطة الأرض عن الشخصية (بأضعاف طولها)
        drop = c["camera_height"] - c["look_height"]
        n = math.hypot(c["distance"], drop)
        cs, sn = c["distance"] / n, drop / n
        fwd, up = cs + y * sn, y * cs - sn
        hit = np.where(up < -1e-4, c["camera_height"] / np.maximum(-up, 1e-4), 1e4)
        ring = np.hypot(hit * x, hit * fwd - c["distance"]) / 3.2
        # دمج ناعم للشكلين
        k = .05
        m = np.clip(.5 + .5 * (ring - dome) / k, 0, 1)
        f = ring * (1 - m) + dome * m - k * m * (1 - m)
        f = np.clip(f, 0, 1.2)
        self.field = f.astype(np.float32)
        gy, gx = np.gradient(self.field)
        self.grad = np.maximum(np.hypot(gx, gy), 1e-5)
        self.lo = float(self.field.min())
        self.hi = float(self.field.max())
        self.glow = np.array(c["glow_color"], np.float32)

    def blend(self, old, new, p):
        """p من 0 إلى 1"""
        # بداية بطيئة قليلًا ثم تسارع، ويخرج التوهج من الكادر تمامًا قبل النهاية
        t = self.lo - .02 + (self.hi - self.lo + .16) * p ** 1.35
        d = (t - self.field) / self.grad / self.px      # المسافة عن الحافة بالبكسل
        mask = np.clip(d / 2 + .5, 0, 1)[..., None]
        out = old + (new - old) * mask
        near = np.abs(d)
        core = np.exp(-(near / 2.6) ** 2)
        halo = .55 * np.exp(-near / 11) + .22 * np.exp(-near / 55)
        fade = min(1, p / .08, (1 - p) / .12) * CONFIG["glow_strength"]
        light = (halo[..., None] * self.glow + core[..., None] * (.35 + .65 * self.glow)) * fade
        light = np.clip(light, 0, 1)
        return 1 - (1 - out) * (1 - light)              # Screen


# ══════════════ النصوص ══════════════
def load_font(custom, bundled):
    if custom:
        path = bpy.path.abspath(custom)
        if not os.path.isfile(path):
            raise RuntimeError("Font not found: " + path)
        return bpy.data.fonts.load(path)
    for kind in ("LOCAL", "SYSTEM"):
        path = os.path.join(bpy.utils.resource_path(kind), "datafiles", "fonts", bundled)
        if os.path.isfile(path):
            return bpy.data.fonts.load(path)
    return None


def embolden(mask, radius):
    """تثخين الحروف على مستوى الصورة (تعديل المنحنيات يشوّه بعض الحروف مثل A)."""
    n = int(math.ceil(radius))
    out = mask.copy()
    pad = np.pad(mask, n)
    h, w = mask.shape
    for dy in range(-n, n + 1):
        for dx in range(-n, n + 1):
            weight = min(1, radius + 1 - math.hypot(dx, dy))
            if weight > 0:
                np.maximum(out, pad[n + dy:n + dy + h, n + dx:n + dx + w] * weight, out=out)
    return out


def render_lines(lines, w, tmp):
    """يرندر كل النصوص مرة واحدة كأقنعة. lines: (نص، حجم، خط، عريض، ارتفاع الصف)"""
    scene = bpy.data.scenes.new("BDC_text")
    made = []
    try:
        total = sum(l[4] for l in lines)
        mat = bpy.data.materials.new("BDC_white")
        made.append((bpy.data.materials, mat))
        if not mat.node_tree:
            mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        em, out = nt.nodes.new("ShaderNodeEmission"), nt.nodes.new("ShaderNodeOutputMaterial")
        em.inputs["Color"].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs["Surface"])
        y, texts = 0, []
        for text, size, font, bold, row in lines:
            cu = bpy.data.curves.new("BDC_text", "FONT")
            made.append((bpy.data.curves, cu))
            cu.body, cu.size = text, size
            if font:
                cu.font = font
            if bold:
                cu.space_character = 1.0
            cu.materials.append(mat)
            ob = bpy.data.objects.new("BDC_text", cu)
            made.insert(0, (bpy.data.objects, ob))
            scene.collection.objects.link(ob)
            ob.location = (size * .04, -(y + row * .74), 0)   # خط الأساس
            texts.append((ob, cu, size))
            y += row
        scene.view_layers[0].update()
        for ob, cu, size in texts:                           # تصغير العناوين الأطول من الكادر
            if ob.dimensions.x > w * .84:
                ob.scale = (w * .84 / ob.dimensions.x,) * 3
        cam_data = bpy.data.cameras.new("BDC_cam")
        made.append((bpy.data.cameras, cam_data))
        cam = bpy.data.objects.new("BDC_cam", cam_data)
        made.insert(0, (bpy.data.objects, cam))
        scene.collection.objects.link(cam)
        cam_data.type, cam_data.ortho_scale = "ORTHO", max(w, total)
        cam.location = (w / 2, -total / 2, 100)
        cam_data.clip_end = 1000
        scene.camera = cam
        r = scene.render
        r.engine = "CYCLES"
        scene.cycles.samples, scene.cycles.use_denoising = 24, False
        r.resolution_x, r.resolution_y, r.resolution_percentage = w, total, 100
        scene.view_settings.view_transform = "Raw"
        if hasattr(r.image_settings, "media_type"):
            r.image_settings.media_type = "IMAGE"
        r.image_settings.file_format, r.image_settings.color_mode = "PNG", "RGB"
        r.filepath = os.path.join(tmp, "text.png")
        bpy.ops.render.render(write_still=True, scene=scene.name)
        atlas = read_image(r.filepath)[..., 0]
    finally:
        for store, block in made:
            store.remove(block)
        bpy.data.scenes.remove(scene)
    rows, y = [], 0
    for l in lines:
        row = atlas[y:y + l[4]]
        rows.append(embolden(row, l[1] * .019) if l[3] else row)
        y += l[4]
    return rows


class Labels:
    def __init__(self, stages, w, h, tmp):
        self.w, self.h, self.count = w, h, len(stages)
        u = self.u = w / 1080
        big, small = load_font(CONFIG["title_font"], "Inter.woff2"), load_font(CONFIG["small_font"], "DejaVuSansMono.woff2")
        self.big_h, self.small_h = round(104 * u), round(42 * u)
        lines, self.chars = [], []
        for i, s in enumerate(stages):
            title, sub = LABELS.get(s.name, (s.name.replace("_", " "), ""))
            self.chars.append(len(sub))
            lines += [(f"{i + 1:02d}", 34 * u, small, False, self.small_h),
                      (title, 94 * u, big, True, self.big_h),
                      (sub or " ", 33 * u, small, False, self.small_h)]
        rows = render_lines(lines, w, tmp)
        self.rows = [rows[i:i + 3] for i in range(0, len(rows), 3)]
        self.x = round(.07 * w)
        self.y_num, self.y_title = round(.706 * h), round(.731 * h)
        self.y_sub, self.y_bar = self.y_title + self.big_h + round(6 * u), round(.822 * h)
        # تعتيم خفيف خلف النص حتى يُقرأ فوق أي خلفية
        y = np.arange(h, dtype=np.float32) / h
        self.shade = (.62 * smooth((y - .60) / .14) * (1 - .55 * smooth((y - .84) / .16)))[:, None, None]

    def paint(self, img, y, mask, color=(1, 1, 1), alpha=1.0):
        m = mask[:max(0, self.h - y), :self.w - self.x, None] * alpha
        area = img[y:y + m.shape[0], self.x:self.x + m.shape[1]]
        area += (np.array(color, np.float32) - area) * m

    def draw(self, img, i, age, progress, alpha, prev=None):
        """age: ثوانٍ منذ بداية المرحلة. prev: المرحلة السابقة لحركة العنوان."""
        if alpha <= 0:
            return
        img *= 1 - self.shade * alpha
        num, title, sub = self.rows[i]
        self.paint(img, self.y_num, num, alpha=.9 * alpha)
        # العنوان القديم يخرج لأعلى والجديد يدخل من أسفل
        slide = float(smooth(age / .32))
        shift = round(self.big_h * slide)
        board = np.zeros_like(title)
        if shift:
            board[self.big_h - shift:] = title[:shift]
        if prev is not None and shift < self.big_h:
            board[:self.big_h - shift] = np.maximum(board[:self.big_h - shift], self.rows[prev][1][shift:])
        self.paint(img, self.y_title, board, alpha=alpha)
        # الوصف يُكتب حرفًا حرفًا
        typed = np.clip((age - .2) / .5, 0, 1)
        if typed > 0:
            used = np.flatnonzero(sub.max(axis=0) > .02)
            width = used[-1] + 1 if len(used) else 0
            step = width / max(1, self.chars[i])              # عرض حرف Mono
            cut = int(math.ceil(width * typed / step) * step) if typed < 1 else self.w
            m = sub.copy()
            m[:, cut:] = 0
            self.paint(img, self.y_sub, m, alpha=.85 * alpha)
        # شريط التقدم
        full, gap, thick = .54 * self.w, 8 * self.u, max(2, round(5 * self.u))
        seg = (full + gap) / self.count
        for k in range(self.count):
            a, b = self.x + k * seg, self.x + (k + 1) * seg - gap
            box = img[self.y_bar:self.y_bar + thick, round(a):round(b)]
            box += (1 - box) * (.95 if k < i else .25) * alpha
            if k == i:
                box = img[self.y_bar:self.y_bar + thick, round(a):round(a + (b - a) * progress)]
                box += (np.array(CONFIG["accent"], np.float32) - box) * alpha


# ══════════════ خط الزمن ══════════════
class Timeline:
    def __init__(self, stages, labels, wipe):
        self.s, self.labels, self.wipe = stages, labels, wipe
        fps = self.fps = CONFIG["fps"]
        self.half = CONFIG["transition"] * fps / 2
        self.main = stages[-1].end
        self.back = []
        if CONFIG["rewind"]:
            names = {s.name: i for i, s in enumerate(stages)}
            self.back = [names[n] for n in CONFIG["rewind_stages"] if n in names]
        self.step = max(2, round(CONFIG["rewind_step"] * fps))
        self.hold = round(.5 * fps) if self.back else 0       # ثبات قصير على البداية
        self.length = self.main + self.step * len(self.back) + self.hold

    def frame(self, t):
        return self.forward(t) if t < self.main else self.rewind(t - self.main)

    def forward(self, t):
        s, i = self.s, 0
        while t >= s[i].end:
            i += 1
        img, mixed = None, False
        for k in (i, i + 1):                                 # حدّ قريب قبلنا أو بعدنا
            if 0 < k < len(s):
                p = (t - (s[k].start - self.half)) / (2 * self.half) if self.half else -1
                if 0 < p < 1:
                    img, mixed = self.wipe.blend(s[k - 1].image(t), s[k].image(t), p), True
                    break
        if not mixed:
            img = s[i].image(t).copy()
        age = (t - s[i].start) / self.fps
        alpha = 1.0
        if i == len(s) - 1:
            alpha = float(1 - smooth((age - CONFIG["final_label_seconds"]) / .4))
        progress = min(1, (t - s[i].start + 1) / (s[i].end - s[i].start))
        # في أول إطار من الفيديو يكون النص مكتملًا، ليتطابق مع نهاية الرجوع
        self.labels.draw(img, i, 9 if i == 0 else age, progress, alpha, i - 1 if i else None)
        return img

    def back_image(self, order, t):
        """الإطارات معكوسة: تتراجع الحركة أثناء الرجوع."""
        if order < 0:
            return self.s[-1].image(self.main - 1 - 3 * t)
        st = self.s[self.back[order]]
        if order == len(self.back) - 1:                      # الأخير ينتهي عند أول إطار له
            return st.image(st.start + max(0, self.step * len(self.back) - 1 - t))
        return st.image((st.start + st.end) // 2 - 2 * (t - order * self.step))

    def rewind(self, t):
        order = min(t // self.step, len(self.back) - 1)
        p = (t - order * self.step + 1) / self.step
        if p < 1:
            img = self.wipe.blend(self.back_image(order - 1, t), self.back_image(order, t), p)
        else:
            img = self.back_image(order, t).copy()
        if order == len(self.back) - 1:
            i = self.back[order]
            age = (t - order * self.step) / self.fps
            self.labels.draw(img, i, age, 1 / max(1, self.s[i].end - self.s[i].start), float(smooth(age / .2)))
        return img


# ══════════════ حفظ الفيديو ══════════════
def encode(folder, count, w, h, out):
    scene = bpy.data.scenes.new("BDC_encode")
    try:
        r, fps = scene.render, CONFIG["fps"]
        ed = scene.sequence_editor_create()
        strips = ed.strips if hasattr(ed, "strips") else ed.sequences
        names = [f"{i:05d}.png" for i in range(count)]
        st = strips.new_image("video", os.path.join(folder, names[0]), 1, 1)
        for n in names[1:]:
            st.elements.append(n)
        st.frame_final_duration = count
        if CONFIG["music"]:
            music = os.path.abspath(bpy.path.abspath(CONFIG["music"]))
            if not os.path.isfile(music):
                raise RuntimeError("Music not found: " + music)
            strips.new_sound("music", music, 2, 1)
        scene.frame_start, scene.frame_end = 1, count
        r.resolution_x, r.resolution_y, r.resolution_percentage = w, h, 100
        r.fps, r.fps_base, r.use_sequencer = fps, 1.0, True
        scene.view_settings.view_transform = "Standard"      # الألوان كما هي
        img = r.image_settings
        if hasattr(img, "media_type"):
            img.media_type = "VIDEO"
        img.file_format, img.color_mode = "FFMPEG", "RGB"
        ff = r.ffmpeg
        ff.format, ff.codec, ff.constant_rate_factor = "MPEG4", "H264", "HIGH"
        ff.gopsize = 15
        if CONFIG["music"]:
            ff.audio_codec, ff.audio_bitrate = "AAC", 192
        r.use_file_extension = False
        r.filepath = out
        bpy.ops.render.render(animation=True, scene=scene.name)
    finally:
        bpy.data.scenes.remove(scene)
    if not os.path.isfile(out):
        raise RuntimeError("Video was not written: " + out)


def compose(preview=False):
    root = CONFIG["dir"] or ("//breakdown" if bpy.data.filepath else
                             os.path.join(os.path.expanduser("~"), "breakdown"))
    root = os.path.abspath(bpy.path.abspath(root))
    out = os.path.abspath(bpy.path.abspath(CONFIG["out"])) if CONFIG["out"] else \
        os.path.join(root, "breakdown_preview.mp4" if preview else "breakdown_final.mp4")
    stages = load_stages(root, CONFIG["fps"])
    if CONFIG["music"] and not os.path.isfile(bpy.path.abspath(CONFIG["music"])):
        raise RuntimeError("Music not found: " + CONFIG["music"])
    h, w = stages[0].image(0).shape[:2]
    scale = 4 if preview else 1
    crop_w, crop_h = w // scale // 2 * 2, h // scale // 2 * 2   # H264 يحتاج أبعادًا زوجية
    for s in stages:
        load = s.image
        if s.image(s.start).shape[:2] != (h, w):
            raise RuntimeError(f"{s.folder} has a different resolution from {stages[0].folder}")
        s.image = lambda t, load=load: load(t)[::scale, ::scale][:crop_h, :crop_w]
    w, h = crop_w, crop_h

    tmp = tempfile.mkdtemp(prefix="_compose_", dir=root)
    wm = bpy.context.window_manager
    began = time.time()
    try:
        line = Timeline(stages, Labels(stages, w, h, tmp), Wipe(w, h))
        print(f"[Compose] {line.length} frames, {w}x{h}")
        writer = Writer(w, h)
        wm.progress_begin(0, line.length)
        for t in range(line.length):
            writer.save(line.frame(t), os.path.join(tmp, f"{t:05d}.png"))
            wm.progress_update(t)
            if t % 30 == 29:
                left = (time.time() - began) / (t + 1) * (line.length - t - 1)
                print(f"[Compose] {t + 1}/{line.length}  ~{left:.0f}s left", flush=True)
        wm.progress_end()
        writer.close()
        encode(tmp, line.length, w, h, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)               # مجلد مؤقت أنشأناه نحن
    print(f"[Compose] Done in {time.time() - began:.0f}s: {out}")
    return out


def main():
    import argparse
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser(prog="breakdown_compose.py")
    p.add_argument("--dir")
    p.add_argument("--out")
    p.add_argument("--music")
    p.add_argument("--preview", action="store_true")
    a = p.parse_args(argv)
    for k in ("dir", "out", "music"):
        if getattr(a, k):
            CONFIG[k] = os.path.abspath(getattr(a, k))
    compose(a.preview)


if __name__ == "__main__":
    main()
