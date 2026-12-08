# -*- coding: utf-8 -*-
"""U Draw - 文档 / 图层 / 笔刷引擎 / 撤销 / 文件读写（不依赖界面，便于后续移植）"""

import json
import math
import os

from preferences import DEFAULT_UNDO_LIMIT, MAX_UNDO_LIMIT
from render_workers import composite_layers
from layer_blend import BLEND_MODES, composition_mode, draw_layer
from layer_mask import masked_patch
from brush_tip import CUSTOM_TIPS, MAX_TIP_TEXT, stamp_image
from deform import (MESH_DIVISIONS, MESH_COUNT, mesh_bounds, mesh_damage, mesh_point,
                    valid_mesh, warp_mesh, warp_mesh_preview)
from project_storage import file_version, is_history_backup, write_project_snapshot
from lazynp import np          # 惰性 numpy：启动时不需要它（省 95ms）
import random
import time
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QPointF, QRect, QRectF, QSaveFile, QSize, Qt
from PySide6.QtGui import (QBrush, QColor, QFontMetricsF, QImage, QImageReader, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF,
                           QRadialGradient, QRegion, QTextDocument, QTransform)

if __package__:
    from . import special_tips
else:
    import special_tips

BLEND_NAMES = ["正常"]

CANVAS_SIZE_LIMITS = {False: (256, 8192), True: (8, 4096)}
UHD_8K = (7680, 4320)
PROJECT_IMAGE_MAX_SIDE = 16384
EXPORT_MAX_SIDE = 16384
MAX_LAYERS = 200          # 原版不限，这里给到 200（远高于你要求的 50）
FORMAT_ARGB = QImage.Format_ARGB32_Premultiplied
# 笔画缓冲单独用 16 位/通道：
# 低流量 + 柔边笔刷时，一颗笔点只有 1% 左右的不透明度，笔尖柔边那圈（比如 8%）
# 乘下来是 0.08% —— 8 位下不到 1/255，四舍五入成 0，**永远累积不起来**，
# 结果软笔刷只剩中间一条细线（「做不出 PS 那种云绵绵」的根因）。
# 缓冲改成 64 位后每颗笔点按 1/65535 累积，柔边才真的能一层层叠上去。
FORMAT_BUF = QImage.Format_RGBA64_Premultiplied


def copy_layer_name(base: str, used=()) -> str:
    """复制出来的图层叫什么：「图层 1」→「图层 1（副本 1）」。

    以前叫「粘贴 1」「X 副本」，一多就分不清哪个是本尊。
    已经带「（副本 N）」的名字先剥掉再编号 —— 连着复制不会叠成
    「图层 1（副本 1）（副本 1）」。used 传现有的图层名集合。
    """
    base = (base or "").strip() or "图层"
    if base.endswith("（已锁定）"):        # 背景层名字自带这个后缀，复制时别带上
        base = base[:-len("（已锁定）")].strip() or "图层"
    for _ in range(4):                    # 最多剥四层，手写的怪名字也不会卡住
        head, sep, tail = base.rpartition("（副本 ")
        if sep and tail.endswith("）") and tail[:-1].isdigit():
            base = head.strip() or "图层"
            continue
        break
    used = set(used)
    n = 1
    while f"{base}（副本 {n}）" in used:
        n += 1
    return f"{base}（副本 {n}）"


# ---------------------------------------------------------------- 笔刷
# 笔型：决定笔尖的「质感」，不只是参数不同
KINDS = ("round", "pencil", "colored_pencil", "crayon", "chalk", "charcoal",
         "ballpoint", "marker", "airbrush", "watercolor",
         "spray", "leaf", "halftone",
         # v2.13 新增：让内置笔刷库像画世界 Pro 一样「每支笔长得都不一样」
         "bristle", "noise", "cloud", "splatter", "star", "sparkle",
         "bubble", "ring", "block", "grass") + special_tips.KINDS + tuple(CUSTOM_TIPS)
KIND_NAMES = {
    "round": "圆笔", "pencil": "铅笔", "colored_pencil": "彩色铅笔",
    "crayon": "蜡笔", "chalk": "粉笔", "charcoal": "炭笔",
    "ballpoint": "圆珠笔", "marker": "马克笔",
    "airbrush": "喷枪", "watercolor": "水彩",
    "spray": "喷雾", "leaf": "树叶", "halftone": "网点",
    "bristle": "鬃毛", "noise": "沙粒", "cloud": "云雾",
    "splatter": "飞溅", "star": "星星", "sparkle": "闪光",
    "bubble": "气泡", "ring": "圆环", "block": "方头", "grass": "草丛",
}
KIND_NAMES.update(special_tips.KIND_NAMES)
KIND_NAMES.update(CUSTOM_TIPS)
# 这些笔型的笔尖边缘是「毛的」：往边缘糊几团半透明小圆，边界不齐
_RAGGED = ("pencil", "colored_pencil", "crayon", "chalk", "charcoal")
# 这两种笔型每一颗笔点都**现算随机点**（不走缓存贴图）：贴图只有几套变体，
# 笔点一密就看得出重复，而喷雾 / 飞溅最怕的就是「一眼看出规律」。
_RANDOM_DABS = ("spray", "splatter")
# 顶部「密度」只给离散图章笔和喷点笔：普通圆笔/铅笔不需要这个滑杆。
STAMP_KINDS = ("star", "sparkle", "bubble", "ring", "heart", "hexagon", "chain",
               "snowflake", "feather", "leaf", "grass", "grass_blade",
               "petal", "blossom", "rose", "custom_stamp")
SPRAY_KINDS = ("spray", "splatter")

# 这些笔型的笔尖是「自己画出来的形状」，不能再垫一个实心圆（垫了就糊成一团）
_NO_DISC = ("spray", "leaf", "bristle", "noise", "cloud", "splatter",
            "star", "sparkle", "bubble", "ring", "block", "grass") + tuple(CUSTOM_TIPS)
# 笔尖就是一颗柔/硬圆：这类笔的柔边完全靠笔点一层层叠出来，
# 低流量时必须拉大笔点间隔，否则柔边会被 8 位量化吃掉（见 Stroke.__init__）
_SMOOTH_TIP = ("round", "airbrush", "marker", "ballpoint",
               "pencil", "colored_pencil", "crayon", "chalk", "charcoal",
               "watercolor")


def _clamp(v, lo=0.0, hi=1.0):
    return lo if v < lo else (hi if v > hi else v)


# ---------------------------------------------------------------- 压感曲线
# 数位板送来的压力并不是「均匀分布」的：绝大多数人画画时笔压都落在
# 0.05~0.4 这一段，只有用力压才到 0.7 以上。如果直接按线性去乘笔径，
# 轻压画出来的线只有 1~2px —— 在 3000px 的画布上基本等于「画不出来」。
#
# 所以这里给压力过一条**指数曲线** p^gamma：gamma < 1 时轻压被抬起来，
# 手重的用户可以把「轻压灵敏度」往左拖（gamma 变大，回到线性甚至更钝）。
PRESS_CURVE = 0.75          # 内置默认：轻压灵敏度 75%


def _press_gamma(curve) -> float:
    """把「轻压灵敏度」0~1 换成指数：0 → 1.45（要压才出墨），1 → 0.45（轻碰就出墨）。"""
    return 1.45 - _clamp(curve)


def _press(p, curve=PRESS_CURVE) -> float:
    """压力 → 有效压力（过曲线）。0 仍然返回 0，不会凭空出墨。"""
    p = _clamp(p)
    if p <= 0.0:
        return 0.0
    return p ** _press_gamma(curve)



def _dist(a: QPointF, b: QPointF) -> float:
    dx = b.x() - a.x()
    dy = b.y() - a.y()
    return (dx * dx + dy * dy) ** 0.5


# ---------------------------------------------------------------- 对称
# 对称不是「画完再镜像一份」，而是每一颗笔点就照对称轴复制出去：
# 这样压感、抖动、颗粒都是同一次落笔的结果，左右两半才是真正的镜像。
SYM_MODES = ("off", "vertical", "horizontal", "quad", "radial")
SYM_NAMES = {
    "off": "关闭",
    "vertical": "垂直（左右）",
    "horizontal": "水平（上下）",
    "quad": "四象限",
    "radial": "径向",
}
SYM_HINTS = {
    "off": "关掉对称，正常绘画",
    "vertical": "以竖轴左右镜像，画一半得一半",
    "horizontal": "以横轴上下镜像，画一半得一半",
    "quad": "竖轴 + 横轴，画一角得四角",
    "radial": "绕轴心旋转复制（雪花 / 曼陀罗）",
}


def new_symmetry(w: int = 0, h: int = 0) -> dict:
    return {"mode": "off", "cx": w / 2.0, "cy": h / 2.0,
            "count": 6, "guides": True, "locked": False}


@lru_cache(maxsize=23)
def _radial_angles(count):
    angles = (2.0 * math.pi * k / count for k in range(1, count))
    return tuple((math.cos(a), math.sin(a), math.degrees(a)) for a in angles)


def symmetry_targets(sym, x: float, y: float):
    """把一颗笔点展开成 [(x, y, 旋转角, 翻转位)]。

    翻转位：1 = 左右翻、2 = 上下翻、3 = 都翻（点对称）。
    笔尖本身是不对称形状（马克笔的扁头）时，翻转位保证镜像后笔锋也是反的。
    """
    if not sym:
        return [(x, y, 0.0, 0)]
    mode = sym.get("mode", "off")
    if mode == "off" or mode not in SYM_MODES:
        return [(x, y, 0.0, 0)]
    cx = float(sym.get("cx", 0.0))
    cy = float(sym.get("cy", 0.0))
    out = [(x, y, 0.0, 0)]
    if mode in ("vertical", "quad"):
        out.append((2.0 * cx - x, y, 0.0, 1))
    if mode in ("horizontal", "quad"):
        out.append((x, 2.0 * cy - y, 0.0, 2))
    if mode == "quad":
        out.append((2.0 * cx - x, 2.0 * cy - y, 0.0, 3))
    elif mode == "radial":
        n = max(2, min(24, int(sym.get("count", 6))))
        dx, dy = x - cx, y - cy
        for cosine, sine, degrees in _radial_angles(n):
            out.append((cx + dx * cosine - dy * sine, cy + dx * sine + dy * cosine,
                        degrees, 0))
    return out



@dataclass
class Brush:
    """笔刷参数，字段与 PhotoCraft / PS 的画笔设置一一对应。"""
    name: str = "圆笔"
    kind: str = "round"
    group: str = "常用"        # 笔刷分类（预设区按分类筛选）
    mode: str = "paint"        # 画笔可保存为擦除预设
    grain_type: str = "paper"  # 画布坐标纹理
    screen_coverage: float = 0.42
    scatter_axis: str = "both"
    min_opacity: float = 0.18   # 轻压时保留的墨量
    size: float = 24.0          # 直径（画布像素）
    opacity: float = 1.0        # 整笔浓度上限；跨笔叠色由 build_up 控制
    flow: float = 1.0           # 单个笔点的浓度（同一笔内会叠加）
    hardness: float = 0.85      # 0..1 边缘硬度
    spacing: float = 0.06       # 笔点间距（占直径比例）
    stabilize: float = 0.0      # 0..1 抖动修正
    # 这两个字段只为兼容旧版笔刷文件保留：拉绳与收笔补齐已并入 stabilize 滑杆 /
    # 恒开，界面上不再暴露
    grain: float = 0.0          # 0..1 纸纹颗粒强度
    grain_scale: float = 1.5    # 颗粒粗细（像素）
    scatter: float = 0.0        # 0..1 散布
    scatter_count: int = 1      # 每个笔点叠几个笔尖
    density: float = 0.5        # 0..1 顶部密度：图章=间距，喷点=数量/聚拢
    spread: float = 0.0         # 喷点范围（画布像素）；0 = 沿用原散布
    roundness: float = 1.0      # 0.05..1 笔尖圆度（<1 变扁，马克笔就是扁头）
    angle: float = 0.0          # 笔尖角度（度）
    size_jitter: float = 0.0
    angle_jitter: float = 0.0
    angle_follow: float = 0.0   # 笔尖跟着运笔方向转（0=固定角度，1=完全顺着笔画走）
    roundness_jitter: float = 0.0
    flow_jitter: float = 0.0
    hue_jitter: float = 0.0
    sat_jitter: float = 0.0
    val_jitter: float = 0.0
    taper: float = 0.0          # 起笔渐细
    wet: float = 0.0            # 湿边（水彩积色）
    pressure_size: bool = True
    pressure_opacity: bool = False
    press_curve: float = PRESS_CURVE   # 轻压灵敏度：越大，轻压时越出墨
    accumulate: bool = True     # 颜色叠加：关掉后同一笔内不再越描越浓
    min_size: float = 0.15      # 最小直径比例（轻压时最细到多少）
    pattern_scale: float = 12.0  # 画布坐标图案 / 媒介纹理尺度（像素）
    color_cycle: float = 240.0   # 彩虹完整色相周期的路径长度（像素）
    build_up: bool = False      # 每次落笔从当前图层叠色；关时保留跨笔上限
    tip_png: str = ""

    FIELDS = ("name", "kind", "group", "mode", "grain_type", "screen_coverage",
              "scatter_axis", "min_opacity", "size", "opacity", "flow", "hardness", "spacing",
              "stabilize", "grain", "grain_scale",
              "scatter", "scatter_count", "density", "spread", "roundness", "angle",
              "size_jitter", "angle_jitter", "angle_follow", "roundness_jitter",
              "flow_jitter",
              "hue_jitter", "sat_jitter", "val_jitter", "taper", "wet",
              "pressure_size", "pressure_opacity", "press_curve", "min_size", "accumulate",
              "pattern_scale", "color_cycle", "build_up", "tip_png")
    MODES = {"paint": "上色", "erase": "擦除"}
    GRAIN_TYPES = {"paper": "细纸纹", "canvas": "布纹", "grit": "粗纸纹", "screen": "斜格网点"}
    SCATTER_AXES = {"both": "双轴", "across": "横向", "along": "沿笔画"}
    BOOLS = ("pressure_size", "pressure_opacity", "accumulate", "build_up")
    FLOATS = ("screen_coverage", "min_opacity", "size", "opacity", "flow", "hardness", "spacing", "stabilize",
              "grain", "grain_scale", "scatter", "density", "spread", "roundness", "angle",
              "size_jitter", "angle_jitter", "angle_follow", "roundness_jitter",
              "flow_jitter",
              "hue_jitter", "sat_jitter", "val_jitter", "taper", "wet", "min_size",
              "press_curve", "pattern_scale", "color_cycle")

    def copy(self) -> "Brush":
        return Brush(**{f: getattr(self, f) for f in Brush.FIELDS})

    def apply_from(self, other: "Brush"):
        """原地复制参数（画布/面板共用同一个对象，必须原地改）。"""
        for f in Brush.FIELDS:
            setattr(self, f, getattr(other, f))

    def as_dict(self) -> dict:
        return {f: getattr(self, f) for f in Brush.FIELDS}

    @classmethod
    def from_dict(cls, d: dict) -> "Brush":
        b = cls()
        for f in cls.FIELDS:
            if f not in d:
                continue
            v = d[f]
            if f in cls.BOOLS:
                if isinstance(v, str):
                    v = v.strip().lower() in ("1", "true", "yes", "on")
                else:
                    v = bool(v)
            elif f in cls.FLOATS:
                try:
                    v = float(v)
                    if not math.isfinite(v):
                        continue
                except (TypeError, ValueError):
                    continue
            elif f == "scatter_count":
                try:
                    v = max(1, min(12, int(round(float(v)))))
                except (TypeError, ValueError):
                    v = 1
            if f != "tip_png" or (isinstance(v, str) and len(v) <= MAX_TIP_TEXT):
                setattr(b, f, v)
        if b.kind not in KINDS:
            b.kind = "round"
        for field, choices in (("mode", cls.MODES), ("grain_type", cls.GRAIN_TYPES),
                               ("scatter_axis", cls.SCATTER_AXES)):
            value = getattr(b, field)
            if not isinstance(value, str) or value not in choices:
                setattr(b, field, next(iter(choices)))
        b.min_opacity = _clamp(b.min_opacity)
        b.screen_coverage = _clamp(b.screen_coverage)
        b.roundness = max(0.05, min(1.0, b.roundness))
        b.min_size = max(0.0, min(1.0, b.min_size))
        b.angle_follow = max(0.0, min(1.0, b.angle_follow))
        b.spacing = max(0.01, min(4.0, b.spacing))
        b.press_curve = _clamp(b.press_curve)
        b.opacity = _clamp(b.opacity)
        b.flow = _clamp(b.flow)
        b.density = _clamp(b.density)
        b.spread = max(0.0, min(600.0, b.spread))
        b.pattern_scale = max(2.0, min(256.0, b.pattern_scale))
        b.color_cycle = max(8.0, min(8192.0, b.color_cycle))
        return b

    def range_diameter(self) -> float:
        """喷点类的外圈直径（px）。0 表示跟笔刷大小走。"""
        if self.kind in SPRAY_KINDS:
            return max(1.0, self.spread if self.spread > 0.001 else self.size)
        return max(1.0, self.size)

    _tablet_size_range = None  # Stroke-local calibration, never saved into a brush preset.

    def diameter(self, pressure: float, size_range=None) -> float:
        size = self.size
        # 喷点类：范围是外圈，笔尖不能比外圈还大。
        if self.kind in SPRAY_KINDS:
            size = min(size, self.range_diameter())
        if not self.pressure_size:
            return max(0.6, size)
        limits = self._tablet_size_range if size_range is None else size_range
        if limits is not None:
            low, high = limits
            return max(.6, size * (low + (high - low) * _press(pressure, self.press_curve)) / 100)
        # min_size 留 8% 的活动余量：即使被设成 100%，压感也还有点用，
        # 不会出现「明明勾了压感却画出来一样粗」的情况
        ms = min(self.min_size, 0.92)
        # 压力先过「轻压灵敏度」曲线：驱动送来的 0.05 在默认曲线上约等于 0.13，
        # 轻压才真的画得出来（以前线性映射，轻压只剩 1~2px，看着像没反应）。
        p = ms + (1.0 - ms) * _press(pressure, self.press_curve)
        # 最小 1px：再细就落到亚像素，抗锯齿后是一片淡灰，等于没画。
        return max(1.0, size * p)

    def dab_alpha(self, pressure: float, cover: float = None) -> float:
        """单个笔点的浓度（0~1），**已按间距归一化**。

        间距 5% 时一个像素会被约 20 个笔点扫到：如果每个笔点都直接按流量
        上色，SourceOver 叠完必然接近不透明 —— 流量 100% 和 60% 画出来一样黑，
        滑杆就成了摆设。反解 a = 1-(1-flow)^spacing，让**画一遍**正好到 flow，
        同一笔里再扫过同一处才会继续叠深 —— 这正是「流量会叠色」的手感。

        cover = 「一个像素会被几个笔点扫到」（= 真实笔点间距 / 笔径）。
        不传就退回 spacing 比例 —— 但贴图间距有 0.4px 的下限，小笔 + 极小间距时
        真实间距比 spacing×笔径 大好几倍，按 spacing 算出来的每点浓度会低到 5%，
        而实际只扫到两三颗 —— 画出来发白（中性笔 / 毛笔勾线就踩过这个坑）。
        """
        a = _clamp(self.flow)
        if self.pressure_opacity:
            # 默认值保留原版轻压曲线；最小墨量由用户单独调节。
            floor = _clamp(self.min_opacity)
            a *= floor + (1.0 - floor) * (_press(pressure, self.press_curve) ** 0.9)
        s = self.spacing if cover is None else cover
        if 0.01 < s < 1.0:
            a = 1.0 - (1.0 - _clamp(a)) ** s
        return _clamp(a)

    def cover_ratio(self, pressure: float = 1.0, step: int = 1) -> float:
        """一个像素实际会被几个笔点扫到（相对笔径）。"""
        sp = max(0.05, self.stamp_spacing(pressure)) * max(1, int(step))
        return min(1.0, sp / max(1.0, self.diameter(pressure)))

    def spread_radius(self, diameter: float) -> float:
        """喷点副本的偏移半径（px）。

        喷点类的外圈是 range_diameter：笔尖本身占 diameter，剩下的
        (range - diameter)/2 才是副本可以偏移的空间，这样所有点都落在
        范围圈内，范围调大时笔尖本身不会跟着变大。
        """
        if self.kind in SPRAY_KINDS:
            return max(0.0, (self.range_diameter() - diameter) * 0.5)
        if self.spread > 0.001:
            return self.spread
        base = max(self.scatter, 0.06 if self.scatter_count > 1 else 0.0)
        return base * diameter * 0.5

    def stamp_spacing(self, pressure: float) -> float:
        """图章笔的有效间距：密度 50% 是原间距，100% 更密，0% 更疏。"""
        s = self.spacing
        if self.kind in STAMP_KINDS:
            s *= 2.0 ** ((0.5 - _clamp(self.density)) * 2.0)
        diameter = self.diameter(pressure)
        gap = s * diameter
        # 硬且实心的笔（G 笔 / 针管笔 / 中性笔 / 圆珠笔 / 钢笔…）：
        # 相邻笔点几乎完全重合，0.4px 的密间距纯属浪费 —— 笔移动 30px 要盖 90 颗，
        # 低配电脑上就是这么掉帧的。这类笔放宽到 0.9px 起步，肉眼看不出区别，
        # 笔点数少一半以上。铅笔 / 炭笔这类半透明颗粒笔不动：它们的浓淡就是靠
        # 密笔点叠出来的，间距一变质感就变。
        if (diameter > 2.5 and self.hardness >= 0.97 and self.flow >= 0.9
                and self.kind not in _RANDOM_DABS
                and self.kind not in STAMP_KINDS
                and self.kind not in SPRAY_KINDS):
            gap = max(0.9, gap)
        return max(0.4, gap)


# ---------------------------------------------------------------- 笔尖贴图
_NOISE_CACHE = {}


def _contrast(img: QImage) -> QImage:
    """把灰度噪声拉伸到满量程。SmoothTransformation 放大后会压掉动态范围，
    不拉回来的话颗粒只剩淡淡的灰雾，看不出纸纹。"""
    w, h = img.width(), img.height()
    bpl = img.bytesPerLine()
    src = img.constBits()
    vals = [src[y * bpl + x] for y in range(h) for x in range(w)]
    lo, hi = min(vals), max(vals)
    if hi - lo < 8:
        return img
    k = 255.0 / (hi - lo)
    out = bytearray(w * h)
    for y in range(h):
        base = y * bpl
        for x in range(w):
            out[y * w + x] = max(0, min(255, int((src[base + x] - lo) * k)))
    return QImage(bytes(out), w, h, w, QImage.Format_Grayscale8).copy()


def _box_blur(src: "np.ndarray", r: int) -> "np.ndarray":
    """对 (h, w, 4) float32 做一次盒式模糊（先横后竖），r = 半径（像素）。

    用前缀和实现：不管半径多大，代价都一样（几遍 cumsum），
    比反复做 1px 卷积快一个数量级 —— 涂抹每一步都要用，必须便宜。
    """
    if r < 1:
        return src
    h, w, channels = src.shape
    r = int(min(r, max(1, min(h, w) // 3)))
    k = 2 * r + 1
    p = np.pad(src, ((0, 0), (r, r), (0, 0)), mode="edge")
    c = np.cumsum(p, axis=1, dtype=np.float32)
    c = np.concatenate([np.zeros((h, 1, channels), np.float32), c], axis=1)
    out = (c[:, k:k + w] - c[:, 0:w]) / k
    p2 = np.pad(out, ((r, r), (0, 0), (0, 0)), mode="edge")
    c2 = np.cumsum(p2, axis=0, dtype=np.float32)
    c2 = np.concatenate([np.zeros((1, w, channels), np.float32), c2], axis=0)
    return (c2[k:k + h, :] - c2[0:h, :]) / k


def _periodic_noise(n: int, res: int, seed: int) -> "np.ndarray":
    """n×n 的**无缝**值噪声：res×res 随机格点 + smoothstep 平滑插值。

    为什么不用「随机块直接最近邻放大」：那样放大后就是一格一格的方块，
    画布一放大，笔迹里全是硬边马赛克（用户反馈的「很多画笔有马赛克质感」
    就是它）。这里改成平滑插值，颗粒是一团一团的纸纹，没有方块边。
    索引取模 → 贴图左右上下天然接得上，平铺时看不到接缝。
    """
    res = max(2, min(int(n), int(res)))
    rng = np.random.default_rng(seed)
    lat = rng.random((res, res)).astype(np.float32)
    if res >= n:
        return lat                     # 逐像素噪声，不需要插值（省一次 512² 采样）
    t = np.arange(n, dtype=np.float32) * (res / float(n))
    base = np.floor(t)
    i0 = base.astype(np.int64) % res
    i1 = (i0 + 1) % res
    f = t - base
    f = f * f * (3.0 - 2.0 * f)          # smoothstep：格点之间是平滑过渡
    fx = f[None, :]
    fy = f[:, None]
    a = lat[np.ix_(i0, i0)]
    b = lat[np.ix_(i0, i1)]
    c = lat[np.ix_(i1, i0)]
    d = lat[np.ix_(i1, i1)]
    return ((a * (1.0 - fx) + b * fx) * (1.0 - fy)
            + (c * (1.0 - fx) + d * fx) * fy)


def grain_tile(level: float, scale: float, variant: int) -> QImage:
    """512×512 的无缝纸纹（白色 + 变化的 alpha）。

    level 越大吃掉越多墨；scale 越大颗粒越粗（铅笔细腻 1px，蜡笔成块 5~6px）。

    三层倍频叠加：主颗粒（scale px 一团）+ 两个更细的倍频。
    只有主颗粒时看着像一团一团的云，加两层次要的细齿才是纸面；
    而且全程平滑插值，放大到 300% 也不会出现方块。
    """
    lv = int(round(_clamp(level) * 20))
    cell = max(1, min(8, int(round(scale))))
    key = (lv, cell, variant % 3)
    img = _NOISE_CACHE.get(key)
    if img is not None:
        return img
    g = lv / 20.0
    n = 512
    res = max(4, n // max(1, cell))
    seed = 4409 + lv * 131 + cell * 17 + (variant % 3) * 7
    # 倍频只在「更细还有意义」时才叠：cell=1 时主颗粒已经是逐像素噪声，
    # 再叠两层同样密的倍频只是白算（实测这一条把 52ms 降到 18ms）。
    v = 0.62 * _periodic_noise(n, res, seed)
    if res * 2 <= n:
        v += 0.26 * _periodic_noise(n, res * 2, seed + 911)
    if res * 4 <= n:
        v += 0.12 * _periodic_noise(n, res * 4, seed + 1777)
    lo, hi = float(v.min()), float(v.max())
    if hi - lo > 1e-6:
        v = (v - lo) / (hi - lo)         # 拉满动态范围，颗粒才明显
    a = (255.0 * (1.0 - g + g * v)).astype(np.uint8)
    buf = np.empty((n, n, 4), dtype=np.uint8)
    buf[..., 0] = a
    buf[..., 1] = a
    buf[..., 2] = a
    buf[..., 3] = a
    img = QImage(buf.tobytes(), n, n, n * 4, FORMAT_ARGB).copy()
    if len(_NOISE_CACHE) > 64:           # 每张 1MB，别让缓存无限长
        _NOISE_CACHE.clear()
    _NOISE_CACHE[key] = img
    return img


_MATERIAL_CACHE = {}


def material_tile(brush):
    """生成按画布坐标平铺的布纹、纸齿或斜格网点。"""
    amount = round(_clamp(brush.grain) * 40) / 40
    cell = max(2, min(256, round(brush.pattern_scale if brush.grain_type == "screen"
                                  else brush.grain_scale)))
    coverage = round(_clamp(brush.screen_coverage), 2)
    key = (brush.grain_type, amount, cell, coverage)
    if key in _MATERIAL_CACHE:
        return _MATERIAL_CACHE[key]
    n = cell * max(1, 128 // cell)
    y, x = np.ogrid[:n, :n]
    if brush.grain_type == "screen":
        u = ((x + y + 1.0) / cell) % 1.0 - 0.5
        v = ((x - y) / cell) % 1.0 - 0.5
        radius = math.sqrt(coverage / math.pi)
        mask = np.clip(0.5 + (radius - np.hypot(u, v)) * cell * 0.70, 0, 1)
        if coverage == 0:
            mask.fill(0)
    elif brush.grain_type == "canvas":
        u = 1 - abs((x + 0.5) % cell / cell - 0.5) * 2
        v = 1 - abs((y + 0.5) % cell / cell - 0.5) * 2
        mask = 0.14 + 0.6 * np.maximum(u, v) + 0.26 * np.minimum(u, v)
    else:
        mask = np.clip((_periodic_noise(n, max(2, n // cell), 8847) - 0.29) * 2.1, 0, 1)
    alpha = np.rint(255 * (1 - amount + amount * mask)).astype(np.uint8)
    data = np.repeat(alpha[:, :, None], 4, axis=2)
    tile = QImage(data.tobytes(), n, n, n * 4, FORMAT_ARGB).copy()
    if len(_MATERIAL_CACHE) >= 48:
        _MATERIAL_CACHE.clear()
    _MATERIAL_CACHE[key] = tile
    return tile


# 圆笔尖渐变的缓存：同一支笔一笔画下来，(硬度, 内圈比例, 颜色) 基本不变，
# 只有圆心和半径在动。以前每颗笔点都重建一次渐变（12 次 setColorAt + 12 个 QColor），
# 8px 铅笔一笔要盖 6000 颗 —— 光这一步就占了笔迹时间的一半。
_DISC_CACHE = {}


def _disc_gradient(hard: float, inner: float, color: QColor, edge: float):
    """按 (硬度, 内圈比例, 颜色) 取一个渐变模板；停靠点只在模板第一次建时算。"""
    key = (hard >= 0.97, round(inner, 2), color.rgba())
    g = _DISC_CACHE.get(key)
    if g is not None:
        return g
    g = QRadialGradient(QPointF(0.0, 0.0), 1.0)
    c0 = QColor(color)
    c0.setAlpha(255)
    c1 = QColor(color)
    c1.setAlpha(0)
    if hard >= 0.97:
        g.setColorAt(0.0, c0)
        g.setColorAt(min(0.999, inner), c0)
        g.setColorAt(1.0, c1)
    else:
        g.setColorAt(0.0, c0)
        g.setColorAt(inner, c0)
        steps = 12
        for k in range(1, steps + 1):
            u = k / steps
            t = inner + (1.0 - inner) * u
            a = int(round(255 * (1.0 - u) ** 1.55))
            col = QColor(color)
            col.setAlpha(max(0, min(255, a)))
            g.setColorAt(min(0.999, t), col)
    if len(_DISC_CACHE) > 240:          # 颜色 / 压力变化多的笔别把缓存撑爆
        _DISC_CACHE.clear()
    _DISC_CACHE[key] = g
    return g


def _paint_disc(p: QPainter, cx: float, cy: float, rad: float,
                hard: float, color: QColor, edge: float = 1.7):
    """画一颗柔/硬恰到好处的圆笔尖。

    edge = 边缘过渡带宽度（和 rad 同一单位，也就是「笔尖贴图里的像素」）。
    这个值必须由调用方按**贴图分辨率**给：
      · 2 倍分辨率生成再缩小的贴图 → 1.8（缩完约 0.9px）
      · 直接按实际尺寸现画（3~8px 的小笔）→ 0.9（就 0.9px）
    以前这里写死 1.7：小笔现画时 4px 的笔只有 2px 半径，过渡带就占了 1.7px，
    整支笔看着像喷枪 —— G 笔 / 圆珠笔 / 中性笔这些硬笔边缘发糊就是这么来的。
    """
    if rad <= 0.25:
        return
    hard = _clamp(hard)
    if hard >= 0.97:
        inner = min(0.999, 1.0 - edge / max(1.0, rad))
    else:
        # 硬笔（硬度 90%+）在半径只有 3~4px 时，原来把过渡全挤在最后 15% 半径里
        # （不到半个像素），等于没有抗锯齿 —— 4px 的硬笔放大看就是一格一格的楼梯。
        # 过渡带按 edge 反推：小笔也有干净的边缘，大笔完全不受影响。
        inner = max(0.02, min(hard * 0.94, 1.0 - edge / max(1.0, rad)))
    g = _disc_gradient(hard, inner, color, edge)
    # 渐变模板是单位半径、圆心在原点的：这里只挪圆心和半径，不再重建停靠点。
    g.setCenter(QPointF(cx, cy))
    g.setFocalPoint(QPointF(cx, cy))
    g.setRadius(rad)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(g))
    p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2, rad * 2))


def _make_stamp(kind: str, d: int, hard: float, color: QColor,
                grain: float, gscale: float, variant: int) -> QImage:
    # 1~2px 的笔尖如果还按圆去抗锯齿，会淡到几乎看不见（半径只有 0~0.5px）。
    # 这里直接给一个实心像素块，保证 1px 笔真的能画出 1px。
    if d <= 2:
        img = QImage(d, d, FORMAT_ARGB)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(color))
        p.drawRect(0, 0, d, d)
        p.end()
        return img
    if kind in special_tips.KINDS:
        return special_tips.make_stamp(kind, d, hard, color, variant)
    rnd = random.Random(1013 + d * 97 + int(hard * 100) * 7 + variant * 911)
    img = QImage(d, d, FORMAT_ARGB)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    r = d / 2.0 - 0.5
    cx = cy = d / 2.0
    if kind not in _NO_DISC:
        _paint_disc(p, cx, cy, r, hard, color)

    if kind == "spray":
        # 喷枪：不是一团雾，而是**一堆小点**撒在笔尖范围内（和 PS 的喷枪一致）。
        # v2.14：点更少、大小差得更开、偶尔来一滴大的 —— 不然密集的小点会糊成一团雾。
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 和实时落点用同一套点数/点径公式：改成缓存贴图后外观不变，
        # 但每个笔点只 drawImage 一次，不再现画几百个圆。
        n = int(max(40, min(360, 100 + r * 0.6)))
        for _ in range(n):
            ang = rnd.uniform(0, math.tau)
            rr = r * (rnd.random() ** 0.55) * 1.05          # 略微往外散，边缘也有点
            dot = max(0.5, min(4.5, r * (0.004 + 0.016 * rnd.random() ** 1.4)))
            if rnd.random() < 0.05:
                dot *= rnd.uniform(1.5, 2.4)                # 偶尔一滴大的，才像喷出来的
            c = QColor(color)
            c.setAlpha(int(255 * rnd.uniform(0.30, 1.0)))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(cx + math.cos(ang) * rr,
                                  cy + math.sin(ang) * rr), dot, dot)
        p.end()
        return img
    if kind == "leaf":
        # 树叶：一头尖一头圆的叶片 + 一条叶脉
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.moveTo(cx, cy - r)                       # 叶尖
        path.cubicTo(cx + r * 0.95, cy - r * 0.55,
                     cx + r * 0.85, cy + r * 0.55, cx, cy + r * 0.95)
        path.cubicTo(cx - r * 0.85, cy + r * 0.55,
                     cx - r * 0.95, cy - r * 0.55, cx, cy - r)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(color))
        p.drawPath(path)
        if r > 6:
            pen = QPen(QColor(255, 255, 255, 150), max(0.6, r * 0.05))
            p.setPen(pen)
            p.drawLine(QPointF(cx, cy - r * 0.85), QPointF(cx, cy + r * 0.85))
        p.end()
        return img
    if kind == "bristle":
        # 鬃毛笔（油画 / 水粉刷）：笔尖由一排平行细毛组成，毛与毛之间有空隙，
        # 所以画出来是一道道有方向性的丝，而不是一块平涂。毛的方向是笔尖的
        # 局部 Y 轴 —— 配「角度跟随」就永远顺着运笔方向。
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        n = max(5, min(40, int(round(d * 0.55))))
        for i in range(n):
            u = -1.0 + 2.0 * (i + 0.5) / n
            x = cx + u * r * 0.94
            half = math.sqrt(max(0.0, 1.0 - u * u)) * r
            if half <= 0.3:
                continue
            half *= rnd.uniform(0.66, 1.0)          # 每根毛长短不一，两头留缺口
            off = rnd.uniform(-0.14, 0.14) * r
            c = QColor(color)
            c.setAlpha(int(255 * rnd.uniform(0.42, 1.0)))
            p.setPen(QPen(c, max(0.7, r * 0.14), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x, cy - half + off), QPointF(x, cy + half + off))
        p.end()
        return img
    if kind == "noise":
        # 沙粒 / 噪点：比喷雾密得多、点也小得多，撒出来是「磨砂」质感
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        n = max(24, min(1200, int(r * r * 1.1)))
        for _ in range(n):
            ang = rnd.uniform(0, math.tau)
            rr = r * math.sqrt(rnd.random())
            dot = max(0.35, r * rnd.uniform(0.015, 0.055))
            c = QColor(color)
            c.setAlpha(int(255 * rnd.uniform(0.30, 1.0)))
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(cx + math.cos(ang) * rr,
                                  cy + math.sin(ang) * rr), dot, dot)
        p.end()
        return img
    if kind == "cloud":
        # 云雾：几团柔边小圆堆在一起，边缘是「絮状」的，不是一颗规整的软圆
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        for i in range(10):
            ang = rnd.uniform(0, math.tau)
            # 前几团往中间靠（保证笔尖中心够实），后面几团散开做絮状边缘
            rr = r * (rnd.uniform(0.0, 0.18) if i < 4 else rnd.uniform(0.0, 0.5))
            p.setOpacity(rnd.uniform(0.5, 0.95))
            _paint_disc(p, cx + math.cos(ang) * rr, cy + math.sin(ang) * rr,
                        r * rnd.uniform(0.32, 0.58), 0.0, color)
        p.end()
        return img
    if kind == "splatter":
        # 飞溅：甩上去的墨。主体是 1~3 团偏心的不规则墨团，周围是**少而散**的液滴，
        # 大小差得很开、有的甩到笔尖外，再撒几粒极小的雾点 —— 才像「墨水喷溅」，
        # 而不是一圈挤在一起的小圆点。
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        for _ in range(rnd.randint(1, 3)):
            ox = rnd.uniform(-0.24, 0.24) * r
            oy = rnd.uniform(-0.24, 0.24) * r
            _paint_disc(p, cx + ox, cy + oy, r * rnd.uniform(0.14, 0.32), 0.5, color)
        for _ in range(rnd.randint(4, 9)):
            ang = rnd.uniform(0, math.tau)
            rr = r * (0.30 + 1.05 * rnd.random() ** 0.45)   # 偏外，形成「甩」出去的感觉
            dot = max(0.5, r * rnd.uniform(0.012, 0.075))
            if rnd.random() < 0.18:
                dot *= rnd.uniform(1.8, 3.2)                # 偶尔一颗特别大的墨滴
            c = QColor(color)
            c.setAlpha(int(255 * rnd.uniform(0.45, 1.0)))
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(cx + math.cos(ang) * rr,
                                  cy + math.sin(ang) * rr), dot, dot)
        for _ in range(rnd.randint(3, 8)):
            ang = rnd.uniform(0, math.tau)
            rr = r * rnd.uniform(0.2, 1.2)
            c = QColor(color)
            c.setAlpha(int(255 * rnd.uniform(0.25, 0.7)))
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(cx + math.cos(ang) * rr,
                                  cy + math.sin(ang) * rr), 0.6, 0.6)
        p.end()
        return img
    if kind == "star":
        # 五角星印章：撒星星、贴纸效果
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        for i in range(10):
            ang = -math.pi / 2.0 + i * math.pi / 5.0
            rad = r if i % 2 == 0 else r * 0.42
            pt = QPointF(cx + math.cos(ang) * rad, cy + math.sin(ang) * rad)
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        path.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(color))
        p.drawPath(path)
        p.end()
        return img
    if kind == "sparkle":
        # 四芒闪光：中间一点 + 四个方向的尖角（星光笔、闪光特效）
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        k = r * 0.15
        path = QPainterPath()
        path.moveTo(cx, cy - r)
        path.quadTo(cx + k, cy - k, cx + r, cy)
        path.quadTo(cx + k, cy + k, cx, cy + r)
        path.quadTo(cx - k, cy + k, cx - r, cy)
        path.quadTo(cx - k, cy - k, cx, cy - r)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(color))
        p.drawPath(path)
        _paint_disc(p, cx, cy, r * 0.30, 0.0, color)
        p.end()
        return img
    if kind == "bubble":
        # 气泡：一圈亮边 + 一层极淡的内部 + 左上角高光
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        inner = QColor(color)
        inner.setAlpha(26)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(inner))
        p.drawEllipse(QPointF(cx, cy), r * 0.86, r * 0.86)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(color, max(0.8, r * 0.16)))
        p.drawEllipse(QPointF(cx, cy), r * 0.86, r * 0.86)
        hi = QColor(255, 255, 255, 190)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(hi))
        p.drawEllipse(QPointF(cx - r * 0.34, cy - r * 0.34), r * 0.16, r * 0.16)
        p.end()
        return img
    if kind == "ring":
        # 空心圆环：描边笔 / 光环
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        w = max(0.8, r * 0.30)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(color, w))
        p.drawEllipse(QPointF(cx, cy), r - w / 2.0, r - w / 2.0)
        p.end()
        return img
    if kind == "block":
        # 方头：真正的方块笔尖（配角度 / 圆度就是扁头马克笔、排线笔）
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(color))
        rr = max(0.4, r * 0.10)
        p.drawRoundedRect(QRectF(cx - r, cy - r, r * 2, r * 2), rr, rr)
        p.end()
        return img
    if kind == "grass":
        # 草丛 / 毛发：一束从中心向外散开的细尖毛，配角度抖动就是毛刷
        p.end()
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        n = max(6, min(60, int(round(d * 0.45))))
        for _ in range(n):
            ang = rnd.uniform(0, math.tau)
            ln = r * rnd.uniform(0.45, 1.0)
            c = QColor(color)
            c.setAlpha(int(255 * rnd.uniform(0.45, 1.0)))
            p.setPen(QPen(c, max(0.6, r * 0.075), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(cx + math.cos(ang) * r * 0.06,
                               cy + math.sin(ang) * r * 0.06),
                       QPointF(cx + math.cos(ang) * ln,
                               cy + math.sin(ang) * ln))
        p.end()
        return img
    if kind in _RAGGED:
        # 边缘毛刺：往周围糊几团软圆，笔尖就不是一个干净的正圆了
        blobs = 3 if kind in ("colored_pencil", "pencil") else 5
        for _ in range(blobs + int(rnd.random() * 3)):
            ang = rnd.uniform(0, math.tau)
            rr = r * rnd.uniform(0.30, 0.92)
            _paint_disc(p, cx + math.cos(ang) * rr, cy + math.sin(ang) * rr,
                        r * rnd.uniform(0.22, 0.52),
                        min(1.0, hard + rnd.uniform(0.0, 0.25)), color)
    p.end()

    # 颗粒不再贴在笔尖上：贴在这里会被重叠的笔点平均掉（等于没效果），
    # 改成整笔合成时按画布坐标平铺（见 Stroke._apply_grain）。
    return img


class StampCache:
    """按 (直径, 硬度, 颜色, 颗粒, 粗细, 笔型) 缓存笔尖；每种生成若干随机变体，
    落笔时轮流取，避免整笔出现同一个印子重复盖章的假感。"""

    VARIANTS = 3
    # 这些笔型「一个笔尖就是一幅小画」：多给几套随机变体，飞溅 / 喷雾才不会看出规律
    MANY = ("splatter", "spray", "noise", "cloud", "grass", "star", "sparkle",
            "bubble", "leaf") + special_tips.RANDOM_TEXTURES
    BYTE_BUDGET = 48 * 1024 * 1024
    MAX_DIAMETER = 1024

    def __init__(self):
        self._d = {}
        self._order = []
        self._bytes = 0

    def get(self, diameter: float, hardness: float, color: QColor,
            grain: float = 0.0, gscale: float = 1.5, kind: str = "round"):
        d = max(1, min(self.MAX_DIAMETER, int(round(diameter))))
        hq = int(round(_clamp(hardness, 0.0, 0.995) * 50))
        gq = int(round(_clamp(grain) * 10))
        sq = max(1, min(8, int(round(gscale))))
        key = (d, hq, color.rgba(), gq, sq, kind)
        lst = self._d.get(key)
        if lst is not None:
            return lst
        # 小/中笔尖按 2 倍分辨率生成再缩回目标尺寸：特殊笔刷的细线、尖角
        # 不再是一格一格的马赛克；大笔尖本身像素够多，保持 1 倍省内存。
        # 喷雾/飞溅本身是细碎小点，不需要 2 倍，否则第一次落笔要等贴图生成。
        if kind in ("spray", "splatter"):
            render_d = d
            n = 6 if d <= 192 else 4
        else:
            render_d = d * 2 if d <= 128 else d
            n = (10 if kind in self.MANY else self.VARIANTS) if d <= 72 else (3 if d <= 192 else 1)
        cost = render_d * render_d * 4 * n
        while self._order and (self._bytes + cost > self.BYTE_BUDGET or len(self._d) >= 260):
            old = self._d.pop(self._order.pop(0))
            self._bytes -= sum(img.sizeInBytes() for img in old)
        lst = [_make_stamp(kind, render_d, hq / 50.0, color, gq / 10.0, sq, v)
               for v in range(n)]
        if cost <= self.BYTE_BUDGET:
            self._d[key] = lst
            self._order.append(key)
            self._bytes += sum(img.sizeInBytes() for img in lst)
        return lst


STAMPS = StampCache()
_SCREEN_CACHE = {}          # 网点屏的平铺小块（按格子大小缓存）


# ---------------------------------------------------------------- 笔画缓冲
class StrokeBuffer:
    """随笔画增长的离屏缓冲（文档坐标）。

    笔点先画进缓冲、再整笔一次合成到图层：整笔不透明度在合成时统一施加，
    不会变成「笔点各按不透明度画一遍」那样越描越黑，橡皮也不会擦出阶梯。
    缓冲内部按流量叠加 —— 流量低时反复扫同一处会慢慢积色，这是有意的。
    """

    BLOCK = 192

    def __init__(self, w: int, h: int):
        self.w = int(w)
        self.h = int(h)
        self.img = None
        self.rect = QRect()

    def ensure(self, need: QRect) -> bool:
        need = need.intersected(QRect(0, 0, self.w, self.h))
        if need.isEmpty():
            return False
        if self.img is not None and self.rect.contains(need):
            return False
        b = self.BLOCK
        x0 = max(0, (need.left() // b) * b)
        y0 = max(0, (need.top() // b) * b)
        x1 = min(self.w, ((need.right() // b) + 1) * b)
        y1 = min(self.h, ((need.bottom() // b) + 1) * b)
        nr = QRect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
        if self.img is not None:
            nr = nr.united(self.rect)
        img = QImage(nr.width(), nr.height(), FORMAT_BUF)
        img.fill(Qt.transparent)
        if self.img is not None:
            p = QPainter(img)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.drawImage(self.rect.topLeft() - nr.topLeft(), self.img)
            p.end()
        self.img = img
        self.rect = nr
        return True

    def copy(self, rect):
        return self.img.copy(rect.translated(-self.rect.topLeft()))

    def draw(self, painter, rect):
        painter.drawImage(rect, self.img, rect.translated(-self.rect.topLeft()))


def _stroke_painter(image, x, y, composition, selection):
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    painter.setCompositionMode(composition)
    painter.translate(-x, -y)
    if selection is not None:
        painter.setClipPath(selection)
    return painter


class TiledStrokeBuffer:
    """Keep a sparse stroke in individually allocated images."""

    TILE = 256

    def __init__(self, bounds):
        self.bounds = bounds
        self.tiles = {}
        self._painters = {}

    def _tiles_in(self, rect):
        if rect.isEmpty():
            return
        n = self.TILE
        for y in range(rect.top() // n, rect.bottom() // n + 1):
            for x in range(rect.left() // n, rect.right() // n + 1):
                yield x, y

    def _bounds_at(self, x, y):
        rect = QRect(x * self.TILE, y * self.TILE, self.TILE, self.TILE)
        return rect.intersected(self.bounds)

    def preserve_dense(self, dense, snapshot):
        if dense.img is None:
            return
        edge = snapshot.TILE
        keys = set()
        for (x, y), image in snapshot.tiles.items():
            rect = QRect(x * edge, y * edge, image.width(), image.height())
            keys.update(self._tiles_in(rect.intersected(dense.rect)))
        for key in keys:
            rect = self._bounds_at(*key)
            self.tiles[key] = rect, dense.copy(rect)

    def begin(self, composition, selection):
        self._composition = composition
        self._selection = selection

    def painters(self, damage):
        for x, y in self._tiles_in(damage.intersected(self.bounds)):
            key = x, y
            if key not in self.tiles:
                rect = self._bounds_at(x, y)
                image = QImage(rect.size(), FORMAT_BUF)
                image.fill(Qt.transparent)
                self.tiles[key] = rect, image
            if key not in self._painters:
                rect, image = self.tiles[key]
                self._painters[key] = _stroke_painter(image, rect.x(), rect.y(),
                                                       self._composition, self._selection)
            yield self._painters[key]

    def end(self):
        for painter in self._painters.values():
            painter.end()
        self._painters.clear()

    def draw(self, painter, rect):
        for key in self._tiles_in(rect):
            tile = self.tiles.get(key)
            if tile is not None:
                bounds, image = tile
                part = rect.intersected(bounds)
                painter.drawImage(part, image, part.translated(-bounds.topLeft()))

    def copy(self, rect):
        patch = QImage(rect.size(), FORMAT_BUF)
        patch.fill(Qt.transparent)
        painter = QPainter(patch)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.translate(-rect.x(), -rect.y())
        self.draw(painter, rect)
        painter.end()
        return patch


class StrokeSnapshot:
    """Copy each block before its first write, rather than duplicating the layer."""
    TILE = 128

    def __init__(self, image_rect):
        self.image_rect = image_rect
        self.tiles = {}

    def _blocks(self, rect):
        n = self.TILE
        for y in range(rect.top() // n, rect.bottom() // n + 1):
            for x in range(rect.left() // n, rect.right() // n + 1):
                key = (x, y)
                bounds = QRect(x * n, y * n, n, n).intersected(self.image_rect)
                yield key, bounds

    def capture(self, image, rect):
        for key, bounds in self._blocks(rect):
            if key not in self.tiles:
                self.tiles[key] = image.copy(bounds)

    def draw(self, painter, rect):
        for key, bounds in self._blocks(rect):
            tile = self.tiles.get(key)
            if tile is not None:
                part = bounds.intersected(rect)
                painter.drawImage(part, tile, part.translated(-bounds.topLeft()))

    def copy(self, image, rect):
        # Gaps between touched blocks still contain their original pixels.
        result = image.copy(rect)
        painter = QPainter(result)
        painter.translate(-rect.topLeft())
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        self.draw(painter, rect)
        painter.end()
        return result


class Stroke:
    """一次完整的落笔：采样 → 抖动修正 → 中点样条 → 笔点 → 整笔合成。

    结束后生成一条撤销记录（只存脏矩形，很省内存）。
    """

    def __init__(self, doc, layer, brush: Brush, color: QColor, erase: bool = False,
                 sym=None, preview: bool = False, tablet: bool = False, tablet_size_range=None):
        self.doc = doc
        self.layer = layer
        self.brush = brush = brush.copy()
        if tablet:
            brush._tablet_size_range = tablet_size_range
        self.color = QColor(color)
        self.erase = erase or self.brush.mode == "erase"
        self.sym = sym
        self._tablet_pressure = tablet and (brush.pressure_size or brush.pressure_opacity)
        self._anchor_pressure = 1.0
        self._raw_pressure = 1.0
        self._tablet_lift = None
        self._pen_line = tablet and brush.pressure_size and brush.spacing <= .20 and (
            brush.kind in _SMOOTH_TIP or brush.kind == "block")
        self._tap_pressure = None
        self._entry_distance = 0.
        self._previous_input = 0.
        # 缩略图只关心最后一整笔，不需要每个 move 都合成一次；
        # 否则颗粒/图案笔刷会把同一块纹理重复算 60 遍。
        self.preview = preview
        # 默认沿用跨笔浓度上限；任何参数改变都必须换会话，不能把旧纹理重算成新笔。
        # build_up 每次从当前图层起步，只在一笔内封顶。
        sig = (tuple(sorted(brush.as_dict().items())), self.color.rgba(), self.erase, brush._tablet_size_range)
        sess = getattr(doc, "_stroke_session", None)
        reuse = (not self.brush.build_up and sess is not None
                 and sess.get("layer") is layer and sess.get("sig") == sig)
        large_canvas = max(layer.image.width(), layer.image.height()) >= 3840
        has_symmetry = sym and sym.get("mode", "off") != "off"
        use_tiles = large_canvas or (has_symmetry and (self.erase or self.brush.wet <= 0.02))
        if reuse:
            self.before = sess["snap"]           # 会话起点，只读
            self.buf = sess["buf"]
            if use_tiles and isinstance(self.buf, StrokeBuffer):
                tiled = TiledStrokeBuffer(layer.image.rect())
                tiled.preserve_dense(self.buf, self.before)
                self.buf = sess["buf"] = tiled
            self.undo_before = StrokeSnapshot(layer.image.rect())
        else:
            self.before = StrokeSnapshot(layer.image.rect())
            if use_tiles:
                self.buf = TiledStrokeBuffer(layer.image.rect())
            else:
                self.buf = StrokeBuffer(layer.image.width(), layer.image.height())
            self.undo_before = self.before
            sess = {"layer": layer, "sig": sig, "snap": self.before, "buf": self.buf}
            if hasattr(doc, "_stroke_session"):
                doc._stroke_session = sess
        self._session = sess
        self.dirty = QRect()        # 整笔脏区（撤销用）
        self._pending = QRect()     # 还没合成到图层的区域
        self._pending_region = QRegion() if has_symmetry or large_canvas else None
        self._wet_region = QRegion() if large_canvas and not self.erase and self.brush.wet > .02 else None
        self.changed_region = None

        self.active = True
        self.travel = 0.0           # 已画长度，用于起笔渐细
        self._carry = 0.0           # 上一段没走满的间距（跨小段累积，间距才准）
        # 颗粒贴图的起始偏移：每笔错开，两笔不会用同一块纹理（看着更像纸）
        if "grain_off" not in sess:
            sess["grain_off"] = (random.randrange(512), random.randrange(512))
        self._grain_off = sess["grain_off"]
        self.smooth = None          # 平滑后的落笔点
        self.last_p = 1.0
        self.last_raw = None        # 原始笔尖位置（收笔补齐用）
        self._noise = sess.get("flow_tile")  # 同一跨笔会话保持遮罩，避免整片纹理跳动
        # 低流量时归一化出来的笔点 alpha 很小（flow 30% / 间距 3% → 1%）。
        # QPainter 会把「笔点 alpha × 不透明度」按 8 位算，1% 的笔点再乘上柔边
        # 那圈 8% 就 < 1/255，直接变成 0 —— 柔边永远叠不上去，软笔刷退化成
        # 中间一条细线（用户反馈「做不出 PS 那种云绵绵」就是这个）。
        # 所以低流量时别画那么密：隔几个笔点画一个、每个浓一点。总浓度不变，
        # 但每一颗都够浓，柔边才累积得起来。硬笔刷边缘本来就实，不需要这样，
        # 所以阈值随硬度收放（越软，隔得越多）。
        a0 = max(1e-4, brush.dab_alpha(1.0, brush.cover_ratio(1.0)))
        soft = 1.0 - _clamp(brush.hardness)
        # 只有「一颗软圆」这类笔尖才需要拉大间隔：它们的柔边就是靠笔点一层层
        # 叠出来的。云雾 / 喷点 / 图章 / 鬃毛这些笔尖本身是一堆小形状，
        # 间隔一大就会看出一颗颗鼓包（串珠），所以它们保持原来的密间距。
        if brush.kind in _SMOOTH_TIP:
            target = 0.008 + 0.058 * soft * soft
        else:
            target = 0.008
        # 隔点也不能隔太狠：细笔上「隔 5 个点」等于每 2px 才一颗，
        # 柔边叠不起来就成了一串珠子（用户反馈的「一点一点」）。
        # 这里把有效间距压在笔径的 12% 以内 —— 大笔刷照旧可以隔得很开，
        # 细笔自动收紧，笔迹才是连续的。
        sp_px = max(0.4, brush.stamp_spacing(1.0))
        max_step = max(1, int((0.12 * max(1.0, brush.size)) / sp_px))
        self._dab_step = max(1, min(12, int(math.ceil(target / a0)), max_step))
        self._round_stamp = (brush.kind in ("round", "airbrush") and brush.roundness >= .995
                             and brush.roundness_jitter <= .001)
        # Near-solid tips already overlap heavily. On a large canvas, use the
        # existing flow-normalized dab stride to avoid redrawing the same pixels.
        # Leave textured, scattered and directional tips on their original sampling.
        cover = brush.cover_ratio(1.0)
        self._dense_tip = (large_canvas and brush.size >= 24 and brush.hardness >= .90 and brush.flow >= .8
                and cover <= .06 and (cover > .01 or brush.flow == 1 and not brush.pressure_opacity)
                and (self._round_stamp or brush.kind == "marker" and brush.roundness >= .75)
                and brush.scatter_count == 1
                and not any((brush.grain, brush.wet, brush.scatter, brush.spread,
                             brush.size_jitter, brush.angle_follow, brush.angle_jitter,
                             brush.roundness_jitter, brush.flow_jitter, brush.hue_jitter,
                             brush.sat_jitter, brush.val_jitter, brush.taper)))
        if self._dense_tip:
            self._dab_step = max(self._dab_step, min(8, int(0.10 / cover)))
        self._raster_dabs = {}
        self._dab_i = 0
        self._anchor = None         # 中点样条的起点
        self._stab = None           # 平滑位置
        self._t_last = None         # 上一个移动事件的时间（防抖按时间算，不按事件数）
        self._pending_first = None  # 扁笔的第一颗笔点，等知道方向再画
        sel = doc.selection if doc.has_selection() else None
        self._sel = QPainterPath(sel) if sel is not None else None
        # 颜色动态：一次落笔内保持整体色相偏移，笔点之间再做微扰
        self._dh = random.uniform(-1, 1) * 0.10 * brush.hue_jitter
        self._ds = random.uniform(-1, 1) * brush.sat_jitter
        self._dv = random.uniform(-1, 1) * brush.val_jitter
        # 角度跟随：记住上一个笔点位置，用它算运笔方向（0°=向右）
        self._prev_pos = None
        self._dir = 0.0
        self._dir_smooth = None
        self._path_length = 0.0     # 实际采样轨迹弧长，不用事件次数或整段预加的 travel
        self._path_pos = None
        self._swept_block = (brush.kind == "block" and brush.size > 2.5 and not has_symmetry
                             and brush.hardness >= .97 and brush.flow == 1
                             and not any((brush.grain, brush.wet, brush.scatter, brush.spread,
                                          brush.size_jitter, brush.angle_jitter, brush.roundness_jitter,
                                          brush.flow_jitter, brush.hue_jitter, brush.sat_jitter,
                                          brush.val_jitter, brush.taper, brush.pressure_opacity))
                             and brush.scatter_count == 1 and brush.spacing <= .04)
        self._last_block = None

    def _tablet_stride(self, spacing, pressure):
        if self._dense_tip and self.brush.pressure_size:
            return min(self._dab_step, max(1, int(.10 * self.brush.diameter(pressure) / spacing)))
        return self._dab_step

    def _stamp_spacing(self, pressure):
        spacing = self.brush.stamp_spacing(pressure)
        if self._swept_block:
            spacing = max(spacing, min(8., self.brush.diameter(pressure) * .10))
        if self._tablet_pressure:
            spacing *= self._tablet_stride(spacing, pressure)
        elif self._dense_tip:
            spacing *= self._dab_step
        return spacing

    def _paint_swept_blocks(self, target, points):
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        brush = self.brush
        block = list(self._last_block or ())
        first_angle = first_half = None
        for point, pressure in points:
            previous_pos = self._prev_pos
            heading = self._dir
            if previous_pos is not None:
                delta = point - previous_pos
                if delta.manhattanLength() > .25:
                    heading = math.degrees(math.atan2(delta.y(), delta.x()))
                    if brush.angle_follow:
                        turn = (heading - self._dir + 180) % 360 - 180
                        self._dir += turn * min(1, delta.manhattanLength() / 5)
            self._prev_pos = point
            angle = math.radians(brush.angle + brush.angle_follow * self._dir)
            half = brush.diameter(pressure if self._tablet_pressure else max(.05, pressure)) / 2
            u = QPointF(math.cos(angle) * half, math.sin(angle) * half)
            v = QPointF(-u.y(), u.x()) * brush.roundness
            corners = (point - u - v, point + u - v, point + u + v, point - u + v)
            turn = 0 if first_angle is None else abs((heading - first_angle + 180) % 360 - 180)
            if first_angle is not None and (turn > 2 or abs(half - first_half) > .55 or len(block) >= 96):
                path.addPolygon(QPolygonF(_convex_outline(block)))
                path.closeSubpath()
                block = list(self._last_block)
                first_angle = None
            if first_angle is None:
                first_angle, first_half = heading, half
            block.extend(corners)
            self._last_block = corners
        path.addPolygon(QPolygonF(_convex_outline(block)))
        path.closeSubpath()
        bounds = path.boundingRect().toAlignedRect().adjusted(-1, -1, 1, 1)
        if isinstance(target, TiledStrokeBuffer):
            for painter in target.painters(bounds):
                painter.fillPath(path, self.color)
        else:
            target.fillPath(path, self.color)

    # -- 落点 → 缓冲 ------------------------------------------------
    def _stamp(self, pts):
        if not pts:
            return
        b = self.brush
        maxd = 0.0
        for _, pr in pts:
            maxd = max(maxd, b.diameter(pr))
        # 方头旋转的对角线、闪光边缘、飞溅外滴及散布旋转都要计入脏区。
        extent = 1.0 if b.kind in _RANDOM_DABS else math.sqrt(0.5)
        spread_px = b.spread_radius(maxd)
        pad = maxd * extent + spread_px * 1.5 + 4.0
        xs = [p.x() for p, _ in pts]
        ys = [p.y() for p, _ in pts]
        left, right = min(xs), max(xs)
        top, bottom = min(ys), max(ys)
        box = QRectF(left - pad, top - pad, right - left + pad * 2,
                     bottom - top + pad * 2).toAlignedRect()
        if self._pending_region is not None and self.sym and self.sym.get("mode", "off") != "off":
            # 旋转或镜像后的笔迹是相互分开的，保留每个分支的局部矩形。
            corners = [symmetry_targets(self.sym, x, y)
                       for x, y in ((left, top), (right, top), (left, bottom), (right, bottom))]
            region = QRegion()
            for arm in zip(*corners):
                xs_arm = [spot[0] for spot in arm]
                ys_arm = [spot[1] for spot in arm]
                x0, y0 = min(xs_arm), min(ys_arm)
                arm_box = QRectF(x0 - pad, y0 - pad, max(xs_arm) - x0 + 2 * pad,
                                 max(ys_arm) - y0 + 2 * pad)
                region = region.united(QRegion(arm_box.toAlignedRect()))
            self._pending_region = self._pending_region.united(region)
            box = region.boundingRect()
        elif self._pending_region is not None:
            if min(right - left, bottom - top) > pad * 3:
                for start in range(0, len(pts), 32):
                    block = pts[start:start + 32]
                    xs = [p.x() for p, _ in block]
                    ys = [p.y() for p, _ in block]
                    area = QRectF(min(xs) - pad, min(ys) - pad,
                                  max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad)
                    self._pending_region |= area.toAlignedRect()
            else:
                self._pending_region |= box
        tiled = isinstance(self.buf, TiledStrokeBuffer)
        if not tiled:
            self.buf.ensure(box)
        if (tiled and not box.intersects(self.buf.bounds)) or (not tiled and self.buf.img is None):
            # 完全在画布外的轨迹也计入彩虹周期，重新入画不能跳回起始色。
            for pos, _pr in pts:
                if self._path_pos is not None:
                    self._path_length += _dist(self._path_pos, pos)
                self._path_pos = QPointF(pos)
            return
        # 笔尖本身带空隙的笔（排齿 / 排线 / 网点 / 图章 / 星星…）：
        # 拐弯时笔尖会跟着转，前后两颗笔点的细线互相交叉，交叉处的抗锯齿边缘
        # 会叠出更深的颜色 —— 就是用户说的「拐弯颜色重叠」。
        # 这类笔在**同一笔内**改成「取最大浓度」，线条交叉处不再变深。
        b = self.brush
        # 但「取最大浓度」是按通道取最大 —— 只有当整笔颜色不变时才成立。
        # 彩虹笔（kind=rainbow）和带色相/饱和度/明度抖动的笔，每颗笔点颜色都不同，
        # 取通道最大会把不同色相混成发白的怪颜色（连续彩虹笔实测就是这样）。
        color_fixed = (b.kind not in ("rainbow", "custom_stamp")
                       and b.hue_jitter < 0.001
                       and b.sat_jitter < 0.001
                       and b.val_jitter < 0.001)
        composition = QPainter.CompositionMode_SourceOver
        if (color_fixed and b.flow >= 0.98 and b.opacity >= 0.98 and not b.build_up
                and (b.kind in special_tips.KINDS or b.kind in STAMP_KINDS)):
            composition = QPainter.CompositionMode_Lighten
        if tiled:
            target = self.buf
            target.begin(composition, self._sel)
        else:
            target = _stroke_painter(self.buf.img, self.buf.rect.x(), self.buf.rect.y(),
                                     composition, self._sel)
        try:
            if self._swept_block:
                self._paint_swept_blocks(target, pts)
            else:
                for pos, pr in pts:
                    if self._path_pos is not None:
                        self._path_length += _dist(self._path_pos, pos)
                    self._path_pos = QPointF(pos)
                    self._dab_i += 1
                    # 低流量隔点时仍画第一个笔点。
                    if (not self._tablet_pressure and not self._dense_tip and self._dab_step > 1
                            and (self._dab_i - 1) % self._dab_step):
                        continue
                    self._dab(target, pos, pr)
        finally:
            target.end()
        self._pending = self._pending.united(box)

    def _dab_targets(self, target, x, y, diameter, *, circular=False):
        if isinstance(target, TiledStrokeBuffer):
            pad = diameter * 0.5 + 2 if circular else diameter * math.sqrt(0.5) + 4
            for tx, ty, angle, flip in symmetry_targets(self.sym, x, y):
                bounds = QRectF(tx - pad, ty - pad, 2 * pad, 2 * pad).toAlignedRect()
                for painter in target.painters(bounds):
                    yield painter, tx, ty, angle, flip
        else:
            for tx, ty, angle, flip in symmetry_targets(self.sym, x, y):
                yield target, tx, ty, angle, flip

    def _draw_dense_stamp(self, buffer, stamp, x, y, diameter, angle, roundness, opacity):
        """Reuse a 16-bit stamp rasterized at the nearest half-pixel phase."""
        size = round(diameter * 2) / 2
        extent = math.ceil(size * (0.5 if self._round_stamp else math.sqrt(0.5))) + 2
        source = QRectF(stamp.rect())
        # The regular round and marker cache variants all render the same tip.
        for tx, ty, rotation, flip in symmetry_targets(self.sym, x, y):
            ix, fx = divmod(round(tx * 2), 2)
            iy, fy = divmod(round(ty * 2), 2)
            pose = (0.0, 0) if self._round_stamp else (rotation, flip)
            key = size, stamp.width(), fx, fy, pose
            image = self._raster_dabs.get(key)
            if image is None:
                side = extent * 2 + 1
                image = QImage(side, side, FORMAT_BUF)
                image.fill(Qt.transparent)
                painter = QPainter(image)
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                painter.translate(extent + fx * 0.5, extent + fy * 0.5)
                painter.rotate(pose[0])
                painter.scale(-1 if pose[1] & 1 else 1, -1 if pose[1] & 2 else 1)
                if not self._round_stamp:
                    painter.rotate(angle)
                    painter.scale(1, roundness)
                painter.drawImage(QRectF(-size * 0.5, -size * 0.5, size, size), stamp, source)
                painter.end()
                if len(self._raster_dabs) >= 144:
                    self._raster_dabs.pop(next(iter(self._raster_dabs)))
                self._raster_dabs[key] = image
            bounds = QRect(ix - extent, iy - extent, image.width(), image.height())
            for painter in buffer.painters(bounds):
                painter.setOpacity(opacity)
                painter.drawImage(bounds.topLeft(), image)

    def _dab(self, target, pos: QPointF, pressure: float):
        b = self.brush
        # 角度跟随：先用「上一个笔点 → 这一个笔点」的方向更新笔尖朝向，
        # 之后所有随机量（散布 / 抖动）都在这个朝向上再叠，笔尖才是真的顺着笔画走。
        directional_scatter = b.scatter_axis != "both" and b.kind not in SPRAY_KINDS
        if b.angle_follow > 0.001 or directional_scatter:
            if self._prev_pos is not None:
                dx = pos.x() - self._prev_pos.x()
                dy = pos.y() - self._prev_pos.y()
                if dx * dx + dy * dy > 0.25:
                    raw = math.degrees(math.atan2(dy, dx))
                    if self._dir_smooth is None:
                        self._dir_smooth = raw
                    else:
                        # 角度不能「一下就转过去」：拐弯时笔尖瞬间转 90°，
                        # 前后几颗笔点就是好几个不同角度的笔尖叠在一起 ——
                        # 排齿 / 排线这类带空隙的笔尖会交叉成一片，看着就是
                        # 「拐弯处颜色重叠」。这里每颗笔点最多转掉 40% 的角度差，
                        # 笔尖像真笔一样「顺着拐」，线束是弯的而不是糊成一团。
                        d = ((raw - self._dir_smooth + 180.0) % 360.0) - 180.0
                        self._dir_smooth += d * 0.4
                    self._dir = self._dir_smooth
            self._prev_pos = QPointF(pos)
        # 数位板轻触时驱动可能只给 0.01~0.05 的压力。若原样乘进大小/浓淡，
        # 算出来的 alpha 会低到 QPainter 直接当 0，表现为「轻轻画完全不出墨」。
        # 这里给有效压力一个 10% 的地板，并给浓淡压感一个最小可见 alpha。
        p_eff = _clamp(pressure)
        if (b.pressure_size or b.pressure_opacity) and not self._tablet_pressure:
            # 驱动刚接触时经常报 0 / 0.01：这里给一个「激活力」地板。
            # 以前是 0.02 —— 数位板轻压时只出 5% 的墨，屏幕上几乎看不见，
            # 就是用户说的「低力度按压画不出来」。抬到 0.05：轻压能画出可见的细线，
            # 又不至于把 0~10% 整段压平（地板再大就会「轻压全是一样粗」）。
            p_eff = max(0.05, p_eff)
        d = b.diameter(p_eff)
        # 起笔渐细：前 taper 段里笔尖由细变粗，模仿笔锋
        if b.taper > 0.001:
            span = max(10.0, b.size * 3.0) * b.taper
            d *= min(1.0, 0.18 + 0.82 * (self._path_length / span))
        count = max(1, min(12, int(b.scatter_count)))
        if b.kind in SPRAY_KINDS:
            # 密度 50% = 原样；往右加副本（更密/更聚），往左减副本（更疏/更散）。
            mult = 2.0 ** ((_clamp(b.density) - 0.5) * 4.0)
            count = max(1, min(12, int(round(b.scatter_count * mult))))
            # 范围是外圈直径：范围每扩大一倍，面积是四倍，按面积补副本，
            # 大范围才不会变成几团分开的雾；上限 12 保证跟手。
            ratio = b.range_diameter() / max(1.0, d)
            if ratio > 1.05:
                fill = ratio * ratio * (0.6 + 0.8 * _clamp(b.density))
                count = max(count, min(12, int(math.ceil(fill))))
        for _ in range(count):
            dd = d
            if b.size_jitter > 0.001:
                dd *= 1.0 - b.size_jitter * random.random()
            if dd < 0.15:
                continue
            stride = (self._tablet_stride(b.stamp_spacing(p_eff), p_eff)
                      if self._tablet_pressure else self._dab_step)
            a = b.dab_alpha(p_eff, b.cover_ratio(p_eff, stride))
            if b.pressure_opacity:
                # 轻触 / 驱动掉帧也要留一点可见的墨；不然 alpha 会被量化成 0。
                # 地板给小一点，浓淡压感才有足够的层次。
                a = max(a, min(0.010, b.min_opacity * 0.1)) if b.flow > 0 else 0
            if b.flow_jitter > 0.001:
                # 逐笔点的墨量抖动：间距大 / 软笔时看得到粗糙的浓淡颗粒。
                # 不要挪到合成时去乘 —— 那会让每一小段的浓度不同，
                # 段与段的交界会留下一条条硬边（试过，像贴了胶带）。
                a *= 1.0 - b.flow_jitter * random.random() * 0.9
            if a <= 0.0006:
                continue          # 真正低到看不见才跳过；门槛高了笔画会断成一段一段
            px, py = pos.x(), pos.y()
            rad = b.spread_radius(dd)
            if rad > 0.001 or count > 1:
                if b.kind in SPRAY_KINDS:
                    # 密度高 → 半径指数更大，点更靠中心；密度低 → 更靠外圈。
                    p_exp = max(0.2, min(1.6, 0.55 + (b.density - 0.5) * 1.5))
                    rr = rad * (random.random() ** p_exp)
                    ang = random.uniform(0, math.tau)
                    px += math.cos(ang) * rr
                    py += math.sin(ang) * rr
                elif directional_scatter:
                    offset = random.uniform(-rad, rad)
                    axis = self._dir + (90.0 if b.scatter_axis == "across" else 0.0)
                    angle = math.radians(axis)
                    px += math.cos(angle) * offset
                    py += math.sin(angle) * offset
                else:
                    px += random.uniform(-rad, rad)
                    py += random.uniform(-rad, rad)
            ang = b.angle
            if b.angle_follow > 0.001:
                # 完全跟随 = 笔尖朝向永远等于运笔方向；半跟随则是两者的折中
                ang = b.angle + b.angle_follow * self._dir
            if b.angle_jitter > 0.001:
                ang += random.uniform(-180, 180) * b.angle_jitter
            rnd = b.roundness
            if b.roundness_jitter > 0.001:
                rnd = max(0.05, min(1.0, rnd + random.uniform(-1, 1) * b.roundness_jitter))
            color = self._dab_color()
            if dd <= 2.5 and b.kind != "twin" and b.kind not in CUSTOM_TIPS:
                # 普通笔刷保留落点的小数坐标，用覆盖率写入周围像素。
                # 1 px 圆笔落在四格交界时最多触及 2×2 格，不会涂成四个实心格。
                dot = QRectF(-dd / 2, -dd * rnd / 2, dd, dd * rnd)
                for p, tx, ty, dda, flip in self._dab_targets(target, px, py, dd):
                    p.save()
                    p.setOpacity(a)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(color))
                    if rnd < 0.995:
                        p.translate(tx, ty)
                        p.rotate(dda)
                        p.scale(-1.0 if flip & 1 else 1.0, -1.0 if flip & 2 else 1.0)
                        p.rotate(ang)
                        p.drawEllipse(dot)
                    else:
                        p.drawEllipse(dot.translated(tx, ty))
                    p.restore()
                continue
            # 小笔（3~8px）直接现画一颗柔/硬圆，不走缩放贴图：
            # 贴图是按整数直径缓存、再缩到实际尺寸的，4px 这种缩得只剩两三个像素，
            # 抗锯齿那圈基本被抹掉，放大看就是一格一格的楼梯（硬笔尤其明显）。
            # 现画的圆是解析出来的，边缘一定是平滑的。
            if (dd <= 8.0 and b.kind not in _NO_DISC
                    and b.kind not in special_tips.KINDS):
                for p, tx, ty, _da, _flip in self._dab_targets(target, px, py, dd):
                    p.save()
                    p.setOpacity(a)
                    p.translate(tx, ty)
                    if rnd < 0.995:
                        p.scale(1.0, max(0.05, rnd))
                    # 现画 = 1:1，过渡带就是 0.9px，硬笔边缘干净但不生硬
                    _paint_disc(p, 0.0, 0.0, max(0.35, dd / 2.0), b.hardness,
                                color, edge=0.9)
                    p.restore()
                continue
            # 喷雾 / 飞溅也改走缓存贴图：以前每颗笔点现画 100~360 个圆，
            # 大笔刷下每帧几百次 drawEllipse，笔画会明显慢半拍。
            random_tip = False
            color_tip = b.kind in ("neon", "rainbow")
            random_start = random.getstate() if random_tip else None
            random_end = None
            if b.kind in CUSTOM_TIPS:
                stamp = stamp_image(b.tip_png, color.rgba() if b.kind == "custom_shape" else None)
                if stamp.isNull():
                    continue
            elif not random_tip and not color_tip:
                # 小笔尖按整数像素缓存，5px 不能被四舍五入成 4px；
                # 大笔尖仍按偶数分桶，避免尺寸滑杆把缓存撑爆。
                if dd <= 32:
                    bucket = max(1, int(round(dd)))
                else:
                    bucket = max(2, int(round(dd / 2.0)) * 2)
                stamps = STAMPS.get(bucket, b.hardness, color, b.grain,
                                    b.grain_scale, b.kind)
                stamp = stamps[random.randrange(len(stamps))]
            if self._dense_tip and 18 <= dd <= 112:
                self._draw_dense_stamp(target, stamp, px, py, dd, ang, rnd, a)
                continue
            if self._round_stamp and not color_tip:
                # A circular tip needs no symmetry rotation or painter transform.
                # Draw it in document coordinates and visit only the tiles it covers.
                half = dd * 0.5
                source = QRectF(stamp.rect())
                for p, tx, ty, _da, _flip in self._dab_targets(target, px, py, dd, circular=True):
                    p.setOpacity(a)
                    p.drawImage(QRectF(tx - half, ty - half, dd, dd), stamp, source)
                continue
            # 变换顺序是世界旋转 × 世界镜像 × 笔尖旋转 × 圆度。
            # 不用“任意翻转都取负角”的近似，双轴翻转也能正确处理非对称笔尖。
            for p, tx, ty, dda, flip in self._dab_targets(target, px, py, dd):
                p.save()
                p.setOpacity(a)
                p.translate(tx, ty)
                if abs(dda) > 0.01:
                    p.rotate(dda)
                p.scale(-1.0 if flip & 1 else 1.0, -1.0 if flip & 2 else 1.0)
                if abs(ang) > 0.01:
                    p.rotate(ang)
                if rnd < 0.995:
                    p.scale(1.0, max(0.05, rnd))
                if random_tip:
                    # 同一 dab 重放同一随机状态，镜像分支不额外推进全局 RNG。
                    if random_end is not None:
                        random.setstate(random_start)
                    self._random_dab(p, dd, a, color)
                    if random_end is None:
                        random_end = random.getstate()
                elif color_tip:
                    special_tips.paint_color_tip(p, dd, color, b.kind, b.hardness)
                else:
                    if b.kind in ("detail_flat", "impasto", "roller"):
                        p.setRenderHint(QPainter.SmoothPixmapTransform)
                    p.drawImage(QRectF(-dd / 2.0, -dd / 2.0, dd, dd), stamp,
                                QRectF(0, 0, stamp.width(), stamp.height()))
                p.restore()
            if random_tip:
                random.setstate(random_end)

    def _random_dab(self, p: QPainter, d: float, a: float, color: QColor):
        """喷雾 / 飞溅的单个笔点：现算一堆大小不一的点。

        喷雾 = 又密又细的小点（PS 的喷枪就是这样）；飞溅 = 大小差得很开的墨滴 + 墨团。
        都在笔点里现随机，所以整笔不会有「同一块贴图重复盖章」的假感。
        """
        b = self.brush
        r = d / 2.0
        if r <= 0.3 or a <= 0.002:
            return
        p.setPen(Qt.NoPen)
        p.setOpacity(1.0)          # 浓度已经算进每颗点的 alpha 里
        if b.kind == "spray":
            # 关键：点要**看得见是一颗一颗**（PS 喷漆就是这种散点）。
            # 点太小、太密就成了灰雾 —— 之前笔刷一调大就糊成一团就是这个原因。
            # 每颗笔点的点数基本恒定（点的大小随笔尖放大）：这样笔刷调大调小，
            # 看起来都是「同样密度的散点」，不会小笔是雾、大笔是糊
            n = int(max(40, min(360, 100 + r * 0.6)))
            for _ in range(n):
                ang = random.uniform(0, math.tau)
                rr = r * (random.random() ** 0.75) * 1.02   # 中间密、边缘稀
                # 点是「细颗粒」：大小约占笔尖的 1%~4%，大笔也不会变成一堆大圆饼
                dot = max(0.5, min(4.5, r * (0.004 + 0.016 * random.random() ** 1.4)))
                if random.random() < 0.05:
                    dot *= random.uniform(1.5, 2.4)         # 偶尔一颗大的
                c = QColor(color)
                # 单颗点浓一点：PS 的喷漆是「一颗一颗看得见」，不是一层灰雾
                c.setAlphaF(max(0.0, min(1.0, a * random.uniform(0.45, 1.0))))
                p.setBrush(QBrush(c))
                p.drawEllipse(QPointF(math.cos(ang) * rr, math.sin(ang) * rr), dot, dot)
            return
        # ---- 飞溅：墨团 + 大小差得很开的液滴 ----
        for _ in range(random.randint(2, 5)):
            cx = random.uniform(-0.45, 0.45) * r
            cy = random.uniform(-0.45, 0.45) * r
            base = r * random.uniform(0.08, 0.22)
            c = QColor(color)
            c.setAlphaF(max(0.05, min(1.0, a * random.uniform(0.7, 1.0))))
            p.setBrush(QBrush(c))
            # 一团墨由 3~5 个错位小圆叠出来，边缘就不是一个正圆了
            for _k in range(random.randint(3, 5)):
                ox = random.uniform(-0.7, 0.7) * base
                oy = random.uniform(-0.7, 0.7) * base
                p.drawEllipse(QPointF(cx + ox, cy + oy),
                              base * random.uniform(0.5, 1.0),
                              base * random.uniform(0.5, 1.0))
        n = int(max(12, min(240, r * r * 0.055)))
        for _ in range(n):
            ang = random.uniform(0, math.tau)
            rr = r * (random.random() ** 0.45) * 1.15
            dot = max(0.45, r * (random.random() ** 2.6) * 0.16)
            if random.random() < 0.07:
                dot *= random.uniform(2.0, 4.0)         # 偶尔一颗特别大的墨滴
            c = QColor(color)
            # 一部分墨滴是半透明的，叠起来才有「墨」的层次
            al = (random.uniform(0.30, 1.0) if random.random() < 0.8
                  else random.uniform(0.12, 0.40))
            c.setAlphaF(max(0.0, min(1.0, a * al)))
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(math.cos(ang) * rr, math.sin(ang) * rr), dot, dot)

    def _dab_color(self) -> QColor:
        b = self.brush
        c = QColor(self.color)
        if b.kind == "rainbow":
            h = max(0.0, c.hsvHueF())
            cycle = max(8.0, min(8192.0, b.color_cycle))
            c = QColor.fromHsvF((h + self._path_length / cycle) % 1.0,
                               max(0.8, c.hsvSaturationF()), max(0.85, c.valueF()), c.alphaF())
        if b.hue_jitter < 0.001 and b.sat_jitter < 0.001 and b.val_jitter < 0.001:
            return c
        h, s, v, _ = c.getHsvF()
        h = (h + self._dh + random.uniform(-1, 1) * 0.02 * b.hue_jitter) % 1.0
        s = max(0.0, min(1.0, s - self._ds * 0.5 + random.uniform(-1, 1) * 0.10 * b.sat_jitter))
        v = max(0.02, min(1.0, v - self._dv * 0.4 + random.uniform(-1, 1) * 0.10 * b.val_jitter))
        return QColor.fromHsvF(h, s, v, c.alphaF())

    def _wet_ring(self, p: QPainter, px: float, py: float, d: float,
                  a: float, color: QColor):
        """湿边：在笔尖外沿压一圈略深的颜色，水彩会自然积色。"""
        b = self.brush
        outer = QPainterPath()
        outer.addEllipse(QRectF(px - d / 2.0, py - d / 2.0, d, d))
        inner = QPainterPath()
        kk = max(0.30, 0.72 - 0.25 * b.wet)
        id_ = d * kk
        inner.addEllipse(QRectF(px - id_ / 2.0, py - id_ / 2.0, id_, id_))
        c = QColor(color).darker(135)
        c.setAlpha(int(max(0, min(255, 255 * a * b.wet * 0.45))))
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(c))
        p.setOpacity(1.0)            # 环本身的 alpha 已经算过浓度
        p.drawPath(outer.subtracted(inner))
        p.restore()

    # -- 采样 -------------------------------------------------------
    def _curve_to(self, p1: QPointF, pr1: float):
        """中点二次样条：以上一点为控制点、从上一段中点画到本段中点。

        这样既消掉了折线的硬拐角，又不会像「镜像控制点」那样在急转弯处过冲，
        抬笔/急停时不会甩出钩子。
        """
        p0 = self.smooth if self.smooth is not None else p1
        a = self._anchor if self._anchor is not None else p0
        m = QPointF((p0.x() + p1.x()) / 2.0, (p0.y() + p1.y()) / 2.0)
        pr0 = self.last_p
        midpoint_pressure = (pr0 + pr1) * .5
        start_pressure = self._anchor_pressure
        # 二次贝塞尔的参数 u 和**弧长**不成正比：输入间距不均（手快时一跳几十像素）
        # 时，按 u 平均取点会让笔点一头密一头疏 —— 笔迹上就是一串明暗相间的珠子
        # （用户反馈的「细笔 + 低硬度 → 一点一点」）。
        # 这里先把曲线细分成 12 段算累计弧长，再按弧长反查 u，间距才是真的均匀。
        sub = 12
        cum = [0.0] * (sub + 1)
        px, py = a.x(), a.y()
        for i in range(1, sub + 1):
            uu = i / sub
            iu = 1.0 - uu
            bx = iu * iu * a.x() + 2 * uu * iu * p0.x() + uu * uu * m.x()
            by = iu * iu * a.y() + 2 * uu * iu * p0.y() + uu * uu * m.y()
            cum[i] = cum[i - 1] + math.hypot(bx - px, by - py)
            px, py = bx, by
        approx = cum[sub]
        step = self._stamp_spacing(pr0)
        out = []
        # 关键：从上一段剩下的余量接着走，而不是「每小段至少画 2 个笔点」——
        # 后者会让间距永远失效（鼠标每次只移动几像素，间距调多大都是一条实线）。
        dist = self._carry
        guard = 0
        while dist <= approx and guard < 4000:
            # 累计弧长 → 参数 u（二分 + 段内线性插值）
            if dist <= 0.0:
                u = 0.0
            else:
                lo, hi = 0, sub
                while lo < hi - 1:
                    mid = (lo + hi) // 2
                    if cum[mid] <= dist:
                        lo = mid
                    else:
                        hi = mid
                span = cum[hi] - cum[lo]
                u = (lo + (dist - cum[lo]) / span) / sub if span > 1e-9 else lo / sub
            iu = 1.0 - u
            x = iu * iu * a.x() + 2 * u * iu * p0.x() + u * u * m.x()
            y = iu * iu * a.y() + 2 * u * iu * p0.y() + u * u * m.y()
            if self._tablet_pressure:
                # Pressure follows the same curve as position, including the shared midpoint.
                pr = iu * iu * start_pressure + 2 * u * iu * pr0 + u * u * midpoint_pressure
                step = self._stamp_spacing(pr)
            else:
                pr = pr0 + (pr1 - pr0) * u
            out.append((QPointF(x, y), pr))
            dist += step
            guard += 1
        self._carry = max(0.0, dist - approx)
        self.travel += approx
        self._anchor = m
        self._anchor_pressure = midpoint_pressure
        return out

    def _line_to(self, p1: QPointF, pr: float):
        p0 = self._anchor if self._anchor is not None else p1
        d = _dist(p0, p1)
        if d < 1e-6:
            return []
        step = self._stamp_spacing(pr)
        out = []
        dist = self._carry
        guard = 0
        while dist <= d and guard < 4000:
            u = dist / d
            pressure = pr
            if self._tablet_pressure:
                pressure = self._anchor_pressure + (pr - self._anchor_pressure) * u
                if pressure <= 0.0:
                    break
                step = self._stamp_spacing(pressure)
            out.append((QPointF(p0.x() + (p1.x() - p0.x()) * u,
                                p0.y() + (p1.y() - p0.y()) * u), pressure))
            dist += step
            guard += 1
        self._carry = max(0.0, dist - d)
        self.travel += d
        self._anchor = QPointF(p1)
        self._anchor_pressure = pr
        return out

    def _stabilized(self, pos: QPointF) -> QPointF:
        """Filter small pointer movements more strongly than deliberate turns."""
        strength = _clamp(self.brush.stabilize)
        if strength <= .001:
            return QPointF(pos)
        now = time.monotonic()
        dt = min(.035, max(.002, now - self._t_last)) if self._t_last is not None else .010
        self._t_last = now
        raw_dx, raw_dy = pos.x() - self._stab_raw.x(), pos.y() - self._stab_raw.y()
        self._stab_raw = QPointF(pos)
        velocity = math.hypot(raw_dx, raw_dy) / dt
        self._stab_speed += (velocity - self._stab_speed) * (1 - math.exp(-dt / .025))
        tau = (.008 + .060 * strength**1.6) / (1 + self._stab_speed / 520)
        delta = pos - self._stab
        distance = math.hypot(delta.x(), delta.y())
        lag = 1.5 + 10.0 * strength
        follow = 1 - math.exp(-dt / tau)
        if distance > lag:
            follow = max(follow, 1 - lag / distance)
        self._stab += delta * follow
        return QPointF(self._stab)

    def _flow_tile(self) -> QImage:
        """流量抖动用的噪声遮罩（白色 + 变化的 alpha，平滑放大成 192×192）。

        整笔共用一张、按**文档坐标**平铺，相邻两次合成对得上，不会留下接缝。
        """
        if self._noise is not None:
            return self._noise
        n = 10
        j = _clamp(self.brush.flow_jitter)
        small = QImage(n, n, FORMAT_ARGB)
        small.fill(Qt.transparent)
        p = QPainter(small)
        for y in range(n):
            for x in range(n):
                a = int(round(255 * (1.0 - 0.85 * j * random.random())))
                p.fillRect(x, y, 1, 1, QColor(255, 255, 255, a))
        p.end()
        # 镜像拼成 2n×2n 再放大：左右、上下边缘的取值天然相等，
        # 平铺时不会每隔一个贴图宽度冒出一条接缝（不镜像的话一眼就能看见）。
        big = QImage(n * 2, n * 2, FORMAT_ARGB)
        big.fill(Qt.transparent)
        q = QPainter(big)
        q.drawImage(0, 0, small)
        q.drawImage(n, 0, small.mirrored(True, False))
        q.drawImage(0, n, small.mirrored(False, True))
        q.drawImage(n, n, small.mirrored(True, True))
        q.end()
        self._noise = big.scaled(n * 32, n * 32, Qt.IgnoreAspectRatio,
                                 Qt.SmoothTransformation)
        self._session["flow_tile"] = self._noise
        return self._noise

    def _apply_grain(self, patch: QImage, r: QRect):
        """纸纹颗粒：按**文档坐标**平铺，所以笔点叠多少遍都不会被平均掉。

        （以前是给每个笔尖贴随机颗粒，间距一小就叠成一团糊，看着像没效果。）
        """
        b = self.brush
        # 笔越细，颗粒越细、越弱：
        # 10px 的铅笔配 2px 纸纹，一条线只有四五格，纸纹的空隙把笔迹切成
        # 一粒一粒（用户反馈的「一点一点」）。细笔只留一点点纸感，粗笔保持原样。
        size = max(1.0, b.diameter(1.0))
        k = _clamp((size - 8.0) / 24.0)          # 8px 及以下 → 0，32px 以上 → 1
        level = _clamp(b.grain * (0.30 + 0.70 * k))
        gscale = max(1.0, b.grain_scale * (0.45 + 0.55 * k))
        if b.grain_type == "paper":
            tile = grain_tile(level, gscale, 0)
            ox, oy = self._grain_off
        else:
            tile = material_tile(b)
            ox = oy = 0
        ts = tile.width()
        q = QPainter(patch)
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        x = -((r.left() + ox) % ts)
        while x < r.width():
            y = -((r.top() + oy) % ts)
            while y < r.height():
                q.drawImage(QPointF(x, y), tile)
                y += ts
            x += ts
        q.end()

    def _apply_wet_final(self):
        """湿边：整笔画完后，沿**整笔的外沿**压一圈深色。

        以前是每合成一次就压一次 —— 笔画没画完时，当前那一小段的外沿也会被压，
        于是沿路径留下一串月牙形的深色弧线（用户反馈的「弯弯的月牙线条」就是这个）。
        """
        b = self.brush
        if b.wet <= 0.02 or self.erase:
            return
        if isinstance(self.buf, TiledStrokeBuffer):
            return self._apply_wet_tiles()
        if self.buf.img is None:
            return
        r = self.dirty.intersected(self.buf.rect)
        r = r.intersected(QRect(0, 0, self.layer.image.width(), self.layer.image.height()))
        if r.width() < 4 or r.height() < 4:
            return
        src_rect = r.translated(-self.buf.rect.left(), -self.buf.rect.top())
        src = self.buf.img.copy(src_rect)
        w, h = src.width(), src.height()
        k = max(2, int(round(max(w, h) / 26)))
        blur = src.scaled(max(1, w // k), max(1, h // k), Qt.IgnoreAspectRatio,
                          Qt.SmoothTransformation)
        blur = blur.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        edge = src.copy()
        q = QPainter(edge)
        q.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        q.drawImage(0, 0, blur)
        q.setCompositionMode(QPainter.CompositionMode_SourceIn)
        col = QColor(self.color).darker(150)
        col.setAlpha(int(255 * min(1.0, 0.35 + b.wet * 0.65)))
        q.fillRect(QRectF(0, 0, w, h), col)
        q.end()
        if b.kind in special_tips.MASK_KINDS:
            special_tips.apply_pattern(edge, r, b.kind, b.pattern_scale)
        self._capture_before(r)
        p = QPainter(self.layer.image)
        p.setOpacity(_clamp(b.opacity))
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.drawImage(r.topLeft(), edge)
        p.end()
        self.layer.touch()
        return r

    def _apply_wet_tiles(self):
        if not self._wet_region:
            return None
        radius = max(2, min(24, round(self.brush.size * .10)))
        work = QRegion(self._wet_region)
        for rect in work:
            self._capture_before(rect)
        painter = QPainter(self.layer.image)
        painter.setOpacity(_clamp(self.brush.opacity))
        if self._sel is not None:
            painter.setClipPath(self._sel)
        for tile, _ in self.buf.tiles.values():
            touched = work.intersected(tile)
            if touched.isEmpty():
                continue
            src_rect = tile.adjusted(-radius * 2, -radius * 2, radius * 2, radius * 2)
            src_rect = src_rect.intersected(self.layer.image.rect())
            src = self.buf.copy(src_rect).convertToFormat(FORMAT_ARGB)
            pixels = np.frombuffer(src.bits(), dtype=np.uint8).reshape(src.height(), src.width(), 4)
            alpha = pixels[..., 3:4].astype(np.float32)
            blurred = _box_blur(alpha, radius)
            color = QColor(self.color).darker(150)
            coverage = np.rint(alpha * (1 - blurred / 255) * (.35 + self.brush.wet * .65))
            pixels[..., 3:4] = coverage
            pixels[..., :3] = np.rint(coverage * np.asarray(
                [color.blueF(), color.greenF(), color.redF()], dtype=np.float32))
            del pixels
            if self.brush.kind in special_tips.MASK_KINDS:
                special_tips.apply_pattern(src, src_rect, self.brush.kind, self.brush.pattern_scale)
            for rect in touched:
                painter.drawImage(rect, src, rect.translated(-src_rect.topLeft()))
        painter.end()
        self.layer.touch()
        return work

    def _apply_screen(self, patch: QImage, r: QRect):
        """网点屏：把整笔按**画布坐标**打上一层圆点阵列（半色调效果）。

        笔尖里画网格是不行的：笔点位置一变，网格就对不齐，叠出来是糊的。
        """
        b = self.brush
        step = int(max(4, min(28, round(b.size * 0.26))))
        tile = _SCREEN_CACHE.get(step)
        if tile is None:
            tile = QImage(step, step, FORMAT_ARGB)
            tile.fill(Qt.transparent)
            tp = QPainter(tile)
            tp.setRenderHint(QPainter.Antialiasing, True)
            tp.setPen(Qt.NoPen)
            tp.setBrush(QBrush(QColor(255, 255, 255, 255)))
            rad = max(0.8, step * 0.34)
            tp.drawEllipse(QPointF(step / 2.0, step / 2.0), rad, rad)
            tp.end()
            _SCREEN_CACHE[step] = tile
        q = QPainter(patch)
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        x = -(r.left() % step)
        while x < r.width():
            y = -(r.top() % step)
            while y < r.height():
                q.drawImage(QPointF(x, y), tile)
                y += step
            x += step
        q.end()

    def _apply_wet(self, patch: QImage):
        """湿边：只在**整笔的外沿**压一圈深色（每颗笔点都压的话会糊成一片）。"""
        b = self.brush
        w, h = patch.width(), patch.height()
        if w < 4 or h < 4:
            return
        # 缩小再放大 ≈ 模糊，用来求「内缩后的 alpha」。
        # 缩得越狠，边带越宽（水彩的积色边通常 2~4px）
        k = max(2, int(round(max(w, h) / 26)))
        blur = patch.scaled(max(1, w // k), max(1, h // k), Qt.IgnoreAspectRatio,
                            Qt.SmoothTransformation)
        blur = blur.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        edge = patch.copy()
        q = QPainter(edge)
        q.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        q.drawImage(0, 0, blur)          # edge.alpha = 原 alpha - 模糊 alpha
        q.setCompositionMode(QPainter.CompositionMode_SourceIn)
        col = QColor(self.color).darker(150)
        col.setAlpha(int(255 * min(1.0, 0.35 + b.wet * 0.65)))
        q.fillRect(QRectF(0, 0, w, h), col)
        q.end()
        p = QPainter(patch)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.drawImage(0, 0, edge)
        p.end()

    # -- 合成 -------------------------------------------------------
    def _capture_before(self, rect):
        self.before.capture(self.layer.image, rect)
        if self.undo_before is not self.before:
            self.undo_before.capture(self.layer.image, rect)

    def _composite(self) -> QRect:
        bounds = QRect(0, 0, self.layer.image.width(), self.layer.image.height())
        r = self._pending.intersected(bounds)
        self._pending = QRect()
        self.changed_region = None
        if self._pending_region is not None:
            self.changed_region = self._pending_region.intersected(bounds)
            self._pending_region = QRegion()
        if r.isEmpty() or (self.changed_region is not None and self.changed_region.isEmpty()):
            return QRect()

        regions = self.changed_region if self.changed_region is not None else (r,)
        for rect in regions:
            self._capture_before(rect)

        p = QPainter(self.layer.image)
        if self.changed_region is not None:
            p.setClipRegion(self.changed_region)
        if self._sel is not None:
            p.setClipPath(self._sel, Qt.IntersectClip)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        for rect in regions:
            self.before.draw(p, rect)
        p.setOpacity(_clamp(self.brush.opacity))
        p.setCompositionMode(QPainter.CompositionMode_DestinationOut if self.erase
                             else QPainter.CompositionMode_SourceOver)
        b = self.brush
        pattern = b.kind in special_tips.MASK_KINDS
        needs_patch = pattern or b.grain > 0.005 or (not self.erase and
                      (b.flow_jitter > 0.001 or b.kind == "halftone"))
        if needs_patch:
            for rect in regions:
                patch = self.buf.copy(rect)
                if b.flow_jitter > 0.001:
                    self._mask_flow(patch, rect)
                if b.grain > 0.005:
                    self._apply_grain(patch, rect)
                if b.kind == "halftone":
                    self._apply_screen(patch, rect)
                if pattern:
                    special_tips.apply_pattern(patch, rect, b.kind, b.pattern_scale)
                p.drawImage(rect.topLeft(), patch)
        elif isinstance(self.buf, TiledStrokeBuffer):
            for rect in regions:
                self.buf.draw(p, rect)
        else:
            self.buf.draw(p, r)
        p.end()
        self.layer.touch()
        self.dirty = self.dirty.united(r)
        if self._wet_region is not None:
            self._wet_region |= (self.changed_region if self.changed_region is not None else QRegion(r))
        return r

    def _mask_flow(self, patch, rect):
        """取整笔固定的流量遮罩，避免相邻刷新区的浓度断开。"""
        q = QPainter(patch)
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        tile = self._flow_tile()
        ts = tile.width()
        for x in range(-(rect.left() % ts), rect.width(), ts):
            for y in range(-(rect.top() % ts), rect.height(), ts):
                q.drawImage(QPointF(x, y), tile)
        q.end()

    # -- 对外 -------------------------------------------------------
    def _needs_dir(self) -> bool:
        """笔尖是不是「有朝向」的：扁笔、方头、凿头这些，方向不对就一眼看出来。"""
        b = self.brush
        return ((b.angle_follow > 0.001 and (b.roundness < 0.985 or b.kind in special_tips.DIRECTIONAL))
                or (b.scatter_axis != "both" and b.kind not in SPRAY_KINDS and b.scatter > 0))

    def begin(self, pos: QPointF, pressure: float) -> QRect:
        if self._tablet_pressure and pressure <= 0:
            return QRect()
        p = QPointF(pos)
        self._previous_input = pressure
        if self._pen_line and pressure > .18 and self.brush.diameter(pressure) > 3:
            # Some drivers jump straight to a firm pressure on contact. Defer the
            # full-sized dot until a tap is known; a moving stroke enters gradually.
            self._tap_pressure = pressure
            self._entry_distance = min(24., self.brush.diameter(pressure) * .6)
            self._entry_span = self._entry_distance
            pressure = .012
        self.smooth = QPointF(p)
        self._anchor = QPointF(p)
        self._stab = QPointF(p)
        self._stab_raw = QPointF(p)
        self._stab_speed = 0.0
        self._t_last = None
        self.last_raw = QPointF(p)
        self.last_p = pressure
        self._anchor_pressure = self._raw_pressure = pressure
        self._carry = 0.0
        self._prev_pos = QPointF(p)      # 让第一颗笔点也能算出运笔方向
        if self._needs_dir() or self._tap_pressure is not None:
            # 扁笔 / 方头笔的第一颗笔点还不知道往哪走，先攒着：
            # 立刻画的话会按「笔刷默认角度」印一个方块，笔画头上就多一个
            # 方向不对的小尾巴（方头马克笔上下画时最明显）。
            self._pending_first = (QPointF(p), pressure)
            return QRect()
        self._stamp([(QPointF(p), pressure)])
        # 起笔这一颗已经落下了，间距游标要往前推一格：
        # 否则下一段采样的第一个点正好还落在起笔点上，等于原地盖了两颗 ——
        # 印章类笔刷（星星 / 爱心 / 六边形…）看着就是「落笔处两个粘在一起」。
        self._carry = self._stamp_spacing(pressure)
        return QRect() if self.preview else self._composite()

    def move(self, pos: QPointF, pressure: float) -> QRect:
        if not self.active:
            return QRect()
        if self._tablet_pressure:
            if pressure <= 0:
                if self.last_raw is not None and self._tablet_lift is None:
                    self._tablet_lift = (QPointF(pos), 0.0)
                return QRect()
            self._tablet_lift = None
        if self.smooth is None:
            return self.begin(pos, pressure)
        if self._tap_pressure is not None:
            self._tap_pressure = max(self._tap_pressure, pressure)
        if not self._tablet_pressure or _dist(self.last_raw, pos) >= .15:
            self.last_raw = QPointF(pos)
            self._raw_pressure = pressure
        tgt = self._stabilized(pos)
        if self._pending_first is not None:
            p0, pr0 = self._pending_first
            direction = tgt - p0
            if math.hypot(direction.x(), direction.y()) < max(.7, min(3, self.brush.size * .08)):
                return QRect()
            self._pending_first = None
            self._tap_pressure = None
            self._dir = self._dir_smooth = math.degrees(math.atan2(direction.y(), direction.x()))
            self._stamp([(p0, pr0)])
            self._carry = self._stamp_spacing(pr0)
        if _dist(self.smooth, tgt) < 0.15:
            # 笔没动（手停在原地）：不要再盖笔点。
            # 以前只在「压力也没变」时才跳过，可数位板停住时压力一直在抖，
            # 于是原地叠了几十颗 —— 排齿 / 排线这类带空隙的笔尖会被填满，
            # 看着就是「停留处颜色重叠变深」。
            return QRect()
        # 一次移动跨得太远（甩笔/修正拉绳）时拆成小段，避免把曲线截成一条直线
        cur = QPointF(self.smooth)
        distance = _dist(cur, tgt)
        segments = max(1, min(400, math.ceil(distance / max(4.0, self.brush.size * 1.2))))
        origin, initial_pressure = QPointF(cur), self.last_p
        pts = []
        fractions = (segment / segments for segment in range(1, segments + 1))
        if self._entry_distance > 0 and distance > self._entry_distance:
            # One fast input event may span hundreds of pixels. Finish the
            # contact ramp at its physical length inside that event.
            fractions = sorted({*fractions, self._entry_distance / distance})
        for u in fractions:
            nxt = origin + (tgt - origin) * u
            next_pressure = initial_pressure + (pressure - initial_pressure) * u
            if self._entry_distance > 0:
                measured = self._previous_input + (pressure - self._previous_input) * u
                remaining = max(0., self._entry_distance - distance * u)
                next_pressure = measured - max(0., measured - .012) * remaining / self._entry_span
            self.smooth = cur
            pts.extend(self._curve_to(nxt, next_pressure))
            self.last_p = next_pressure
            cur = nxt
        self.smooth = QPointF(tgt)
        if self._entry_distance > 0:
            self._entry_distance = max(0., self._entry_distance - distance)
        self._previous_input = pressure
        if pts:
            self._stamp(pts)
        return QRect() if self.preview else self._composite()

    def move_many(self, samples):
        was_preview = self.preview
        self.preview = True
        try:
            for point, pressure in samples:
                self.move(point, pressure)
        finally:
            self.preview = was_preview
        return QRect() if was_preview else self._composite()

    def _finish_tail(self, raw: QPointF, pressure: float):
        # Continue the midpoint spline through the last input point before
        # closing its remaining half-segment.
        if self.smooth is not None and _dist(self.smooth, raw) > .15:
            self._stamp(self._curve_to(raw, pressure))
            self.smooth = QPointF(raw)
        if self._anchor is not None and _dist(self._anchor, raw) > .15:
            self._stamp(self._line_to(raw, pressure))

    def end(self, *, tablet_endpoint=None):
        if not self.active:
            return None
        if self._pending_first is not None:
            p0, pr0 = self._pending_first
            if self._tap_pressure is not None:
                pr0 = self._tap_pressure
            self._pending_first = None
            if self.last_raw is not None and _dist(p0, self.last_raw) >= .7:
                direction = self.last_raw - p0
                self._dir = self._dir_smooth = math.degrees(math.atan2(direction.y(), direction.x()))
            self._stamp([(p0, pr0)])
            self._carry = self._stamp_spacing(pr0)
        raw = self.last_raw
        if raw is not None:
            pressure = self._raw_pressure if self._tablet_pressure else self.last_p
            if self._entry_distance > 0:
                pressure = self.last_p
            tablet_endpoint = self._tablet_lift or tablet_endpoint
            if tablet_endpoint is not None and self._tablet_pressure:
                endpoint, release_pressure = tablet_endpoint
                # Drivers can report a far-away hover position with TabletRelease.
                # Only use nearby release coordinates and never create a dab at zero pressure.
                limit = max(3.0, min(12.0, self.brush.diameter(pressure) * .35))
                distance = _dist(raw, endpoint)
                if .15 < distance <= limit:
                    if self._pen_line:
                        # Share the falloff across the remaining spline, even
                        # when the driver reports only a tiny last movement.
                        span = max(3., self.brush.diameter(pressure) * .9)
                        lift = min(pressure, release_pressure)
                        pressure = lift + (pressure - lift) * min(1., distance / span)
                    if self.smooth is not None and _dist(self.smooth, raw) > .15:
                        self._stamp(self._curve_to(raw, pressure))
                    self.smooth = raw
                    self.last_p = pressure
                    raw, pressure = endpoint, release_pressure
                elif self._pen_line:
                    # Retain the lift pressure if XY is unchanged or has already
                    # jumped to a hover position. Never extend ink to that jump.
                    pressure = min(pressure, release_pressure)
            self._finish_tail(raw, pressure)
        final_damage = self._composite()
        wet_damage = self._apply_wet_final()
        if wet_damage is not None:
            self.changed_region = QRegion(wet_damage) | (self.changed_region or QRegion(final_damage))
        elif self.changed_region is None:
            self.changed_region = QRegion(final_damage)
        self.active = False
        if self.dirty.isEmpty():
            return None
        self.layer.has_content = True
        r = self.dirty.intersected(
            QRect(0, 0, self.layer.image.width(), self.layer.image.height()))
        if r.isEmpty():
            return None
        tiles = self.undo_before.tiles
        if r.width() * r.height() > len(tiles) * StrokeSnapshot.TILE ** 2 * 2:
            edit = TiledStrokeEdit(self.layer, self.undo_before)
        else:
            edit = PixelEdit(self.layer, r, self.undo_before.copy(self.layer.image, r),
                             self.layer.image.copy(r))
        edit.from_stroke = True      # push() 见到这个标记就不清会话
        return edit


def pixel_stamp_rect(pos, size):
    offset = (size - 1) // 2
    return QRect(math.floor(pos.x()) - offset, math.floor(pos.y()) - offset, size, size)


def _convex_outline(points):
    points = sorted({(point.x(), point.y()) for point in points})

    def chain(vertices):
        result = []
        for x, y in vertices:
            while len(result) >= 2:
                ax, ay = result[-2]
                bx, by = result[-1]
                if (bx - ax) * (y - ay) - (by - ay) * (x - ax) > 0:
                    break
                result.pop()
            result.append((x, y))
        return result[:-1]

    return [QPointF(x, y) for x, y in chain(points) + chain(reversed(points))]


def pixel_line(start, end):
    x, y = math.floor(start.x()), math.floor(start.y())
    x1, y1 = math.floor(end.x()), math.floor(end.y())
    dx, dy = abs(x1 - x), -abs(y1 - y)
    sx, sy = (1 if x < x1 else -1), (1 if y < y1 else -1)
    error = dx + dy
    while True:
        yield QPoint(x, y)
        if x == x1 and y == y1:
            break
        twice = 2 * error
        if twice >= dy:
            error += dy
            x += sx
        if twice <= dx:
            error += dx
            y += sy



class PixelStroke:
    """对齐像素格的方形笔尖；按 Bresenham 补齐两个输入点之间的格子。"""

    changed_region = None

    def __init__(self, doc, layer, size, color, erase, sym):
        self.doc = doc
        self.layer = layer
        self.size = size
        self.color = QColor(color)
        self.erase = erase
        self.sym = sym
        self.previous = None
        self.dirty = QRect()
        self.before = QImage(layer.image)

    def begin(self, pos, pressure):
        return self.move(pos, pressure)

    def move(self, pos, _pressure):
        center = QPointF(math.floor(pos.x()) + 0.5, math.floor(pos.y()) + 0.5)
        points = [QPointF(x, y) for x, y, _, _ in
                  symmetry_targets(self.sym, center.x(), center.y())]
        previous, self.previous = self.previous or points, points
        pairs = []
        damage = QRect()
        for start, end in zip(previous, points):
            if self.dirty.isEmpty() or pixel_stamp_rect(start, self.size) != pixel_stamp_rect(end, self.size):
                bounds = pixel_stamp_rect(start, self.size).united(pixel_stamp_rect(end, self.size))
                bounds = bounds.intersected(self.doc.snap())
                if self.doc.has_selection():
                    bounds = bounds.intersected(self.doc.selection.boundingRect().toAlignedRect())
                if not bounds.isEmpty():
                    pairs.append((start, end))
                    damage = damage.united(bounds)
        if not pairs:
            return QRect()

        painter = QPainter(self.layer.image)
        if self.doc.has_selection():
            painter.setClipPath(self.doc.selection)
        if self.erase:
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
        for start, end in pairs:
            for point in pixel_line(start, end):
                painter.fillRect(pixel_stamp_rect(point, self.size), self.color)
        painter.end()
        self.dirty = self.dirty.united(damage)
        return damage

    def end(self):
        if self.dirty.isEmpty():
            return None
        self.layer.touch()
        if not self.erase:
            self.layer.has_content = True
        return PixelEdit(self.layer, self.dirty, self.before.copy(self.dirty),
                         self.layer.image.copy(self.dirty))


class LayerStrokes:
    def __init__(self, strokes):
        self.strokes = strokes
        self.changed_region = QRegion()

    def _advance(self, method, pos, pressure):
        region = QRegion()
        for stroke in self.strokes:
            rect = getattr(stroke, method)(pos, pressure)
            if not rect.isEmpty():
                region |= stroke.changed_region if stroke.changed_region is not None else QRegion(rect)
        self.changed_region = region
        return region.boundingRect()

    def begin(self, pos, pressure):
        return self._advance("begin", pos, pressure)

    def move(self, pos, pressure):
        return self._advance("move", pos, pressure)

    def move_many(self, samples):
        self.changed_region = QRegion()
        for stroke in self.strokes:
            if isinstance(stroke, Stroke):
                rect = stroke.move_many(samples)
                damage = stroke.changed_region if stroke.changed_region is not None else QRegion(rect)
            else:
                damage = QRegion()
                for point, pressure in samples:
                    damage |= stroke.move(point, pressure)
            self.changed_region |= damage
        return self.changed_region.boundingRect()

    def end(self, *, tablet_endpoint=None):
        edits = []
        for stroke in self.strokes:
            edit = (stroke.end(tablet_endpoint=tablet_endpoint) if isinstance(stroke, Stroke)
                    else stroke.end())
            if edit is not None:
                edits.append(edit)
        self.changed_region = QRegion()
        for edit in edits:
            self.changed_region |= getattr(edit, "region", QRegion(edit.rect))
        return GroupEdit(edits, "多图层绘制") if edits else None


# ---------------------------------------------------------------- 涂抹
class SmudgeStroke:
    """按笔尖行进距离搬运与混合预乘颜色，每条对称笔迹独立取样。"""

    # 落点按笔径和行进距离计算，避免输入频率变化时出现色带。
    STEP = 0.10

    def __init__(self, doc, layer, brush: Brush, strength: float = 0.2, sym=None, *, foreground=None):
        self.doc = doc
        self.layer = layer
        self.brush = brush
        self.foreground = foreground
        self.strength = max(0.06, min(1.0, float(strength)))
        self._k = 1.0 - (1.0 - self.strength) ** (self.STEP / .17)
        self._grab_amount = .26 + self._k * .34
        self._carry = 1.0                     # 距离下一个落点还差多少（跨事件累积）
        self.sym = sym
        self.before = QImage(layer.image)    # 取色并开始写入后才分离快照
        self.dirty = QRect()
        self._pending = QRect()
        self._last = None
        self._last_dab = None
        self._last_diameter = 0.0
        self.active = True
        # 笔里的颜色缓冲：起笔时按**当前笔径**分配，压感变大再扩容。
        # 以前扩容是「旧内容居中不缩放」，笔里会多出一圈透明，那一圈盖到画布上
        # 就是一道硬边环 —— 涂抹时压力一变就出现「分层」。现在扩容连内容一起缩放。
        self._n = 0
        # 每个对称副本一个缓冲：共用一个的话，镜像那一半每步都在重复同一个图案，
        # 拖出来是一排梳齿状的条纹（用户反馈的「对称涂抹另一边有条纹」）。
        self._ntargets = max(1, len(symmetry_targets(sym, 0.0, 0.0)))
        self._bufs = []
        sel = doc.selection if doc.has_selection() else None
        self._sel = QPainterPath(sel) if sel is not None else None

    # -- 笔里的那团颜色 ---------------------------------------------
    def _build_mask(self):
        """Keep the pressure footprint soft with a continuous falloff at the rim."""
        n = self._n
        axis = (np.arange(n, dtype=np.float32) + .5 - n / 2) / (n / 2 - .5)
        radius = np.hypot(axis[:, None], axis[None, :])
        hardness = _clamp(self.brush.hardness)
        inner = .18 * hardness**2
        fade = np.clip((1 - radius) / (1 - inner), 0, 1)
        self._mask_arr = (fade * fade * (3 - 2 * fade)) ** (1.6 - .65 * hardness)
        pixels = np.rint(self._mask_arr * 255).astype(np.uint8)
        mask = QImage(pixels.tobytes(), n, n, n, QImage.Format_Grayscale8)
        self._mask = mask.copy()
        self._mask_cache = {}
        # 大笔径下每步要算 240×240×4 个浮点，反复 new 数组会明显拖慢；
        # 这几块临时区按尺寸复用（涂抹是逐笔点的热路径）。
        self._pa = np.empty((n, n, 4), dtype=np.float32)
        self._out = np.empty((n, n, 4), dtype=np.float32)
        self._diffusion = max(1, min(24, round(n * (.17 - .095 * hardness))))

    def _prepare(self, d: float):
        """按当前笔径准备缓冲；笔径变了就重采样（**旧内容一起缩放**，
        不能居中留一圈透明 —— 那一圈就是涂抹「分层」的来源）。

        差 4px 以内不重建：每颗笔点都重采样一次 240×240 太贵，
        而 4px 的笔径误差肉眼看不出来。
        """
        d = max(2.0, float(d))
        n = int(round(d)) + 2
        if self._bufs and abs(n - self._n) <= 4:
            return
        olds, old_n = self._bufs, self._n
        bufs = []
        for i in range(self._ntargets):
            buf = QImage(n, n, FORMAT_ARGB)
            buf.fill(Qt.transparent)
            if i < len(olds):
                p = QPainter(buf)
                p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                p.drawImage(QRectF(0, 0, n, n), olds[i], QRectF(0, 0, old_n, old_n))
                p.end()
            bufs.append(buf)
        self._bufs = bufs
        self._n = n
        self._build_mask()

    def _sample(self, cx: float, cy: float):
        """读取本次落点在涂抹前的颜色，画布外按透明处理。"""
        n = self._n
        img = self.layer.image
        W, H = img.width(), img.height()
        x0 = int(round(cx - n / 2.0))
        y0 = int(round(cy - n / 2.0))
        ix0, iy0 = max(0, x0), max(0, y0)
        ix1, iy1 = min(W, x0 + n), min(H, y0 + n)
        pa = self._pa
        pa.fill(0.0)
        if ix1 > ix0 and iy1 > iy0:
            src = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(H, W, 4)
            pa[iy0 - y0:iy1 - y0, ix0 - x0:ix1 - x0] = src[iy0:iy1, ix0:ix1]

    def _grab(self, diffuse, mix: float, buf):
        samples = np.frombuffer(buf.bits(), dtype=np.uint8).reshape(self._n, self._n, 4)
        if mix >= 1.0:
            samples[:] = diffuse + .5
            return
        # Let a little paint travel beyond a transparent edge while refreshing
        # the tip quickly whenever it crosses another painted area.
        coverage = diffuse[..., 3:4] / 255.0
        weight = mix * (.32 + .68 * coverage)
        self._out[:] = samples + (diffuse - samples) * weight
        samples[:] = self._out + .5

    def _stamp_arrays(self, d: float, buf):
        """笔里颜色 / 遮罩按当前笔径取一份。

        笔里颜色每一步都在变，所以不能缓存；遮罩是固定的，按尺寸缓存。
        返回 (src, mask, keep)：keep 是缩放出来的临时图，必须一直被引用着，
        否则 numpy 视图会指向已经释放的内存。
        """
        n = self._n
        keep = None
        if abs(d - n) <= 5.0:
            src = np.frombuffer(buf.constBits(),
                                dtype=np.uint8).reshape(n, n, 4)
            msk = self._mask_arr
        else:
            k = max(2, int(round(d)))
            keep = buf.scaled(k, k, Qt.IgnoreAspectRatio,
                              Qt.SmoothTransformation)
            src = np.frombuffer(keep.constBits(), dtype=np.uint8).reshape(k, k, 4)
            msk = self._mask_cache.get(k)
            if msk is None:
                mi = self._mask.scaled(k, k, Qt.IgnoreAspectRatio,
                                       Qt.SmoothTransformation)
                msk = (np.frombuffer(mi.constBits(), dtype=np.uint8)
                       .reshape(k, mi.bytesPerLine())[:, :k].astype(np.float32) / 255.0)
                if len(self._mask_cache) > 24:
                    self._mask_cache.clear()
                self._mask_cache[k] = msk
        return src, msk, keep

    def _blend(self, cx: float, cy: float, d: float, amount: float, buf, diffuse):
        """Soften the local edge, with a smaller directional contribution from the tip."""
        img = self.layer.image
        W, H = img.width(), img.height()
        src, msk, _keep = self._stamp_arrays(d, buf)
        sh, sw = msk.shape[:2]
        x0 = int(round(cx - sw / 2.0))
        y0 = int(round(cy - sh / 2.0))
        ix0, iy0 = max(0, x0), max(0, y0)
        ix1, iy1 = min(W, x0 + sw), min(H, y0 + sh)
        if ix1 <= ix0 or iy1 <= iy0:
            return
        k = msk[iy0 - y0:iy1 - y0, ix0 - x0:ix1 - x0][..., None] * amount
        dest = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(H, W, 4)[iy0:iy1, ix0:ix1]
        rows = slice(iy0 - y0, iy1 - y0)
        cols = slice(ix0 - x0, ix1 - x0)
        carried = src[rows, cols]
        if not carried[..., 3].any() and not dest[..., 3].any():
            return
        if (sh, sw) != diffuse.shape[:2]:
            local_pixels = np.rint(diffuse).astype(np.uint8)
            sample = QImage(local_pixels.tobytes(), self._n, self._n, self._n * 4, FORMAT_ARGB)
            sample = sample.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            diffuse = np.frombuffer(sample.constBits(), dtype=np.uint8).reshape(sh, sw, 4)
        local = diffuse[rows, cols].astype(np.float32, copy=False)
        # Use both sides of a painted edge, while allowing a lightly loaded tip
        # to extend paint into transparency. Interpolate premultiplied channels.
        drag = 1 - local[..., 3:4] * (.76 / 255)
        target = local + (carried - local) * drag
        result = (dest + (target - dest) * k + .5).astype(np.uint8)
        if np.array_equal(result, dest):
            return
        del dest
        if self._sel is None:
            dst = np.frombuffer(img.bits(), dtype=np.uint8).reshape(H, W, 4)
            dst[iy0:iy1, ix0:ix1] = result
        else:
            w, h = ix1 - ix0, iy1 - iy0
            pim = QImage(result.tobytes(), w, h, w * 4, FORMAT_ARGB)
            p = QPainter(img)
            p.setClipPath(self._sel)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.drawImage(ix0, iy0, pim)
            p.end()
        r = QRect(ix0, iy0, ix1 - ix0, iy1 - iy0)
        self.layer.touch()
        self.dirty = self.dirty.united(r)
        self._pending = self._pending.united(r)

    def _step(self, x: float, y: float, d: float, weight=1.0):
        for buf, (tx, ty, _a, _flip) in zip(self._bufs, symmetry_targets(self.sym, x, y)):
            self._sample(tx, ty)
            diffuse = _box_blur(self._pa, self._diffusion)
            self._blend(tx, ty, d, self._k * weight, buf, diffuse)
            self._grab(diffuse, self._grab_amount * weight, buf)
        self._last_dab = QPointF(x, y)

    # -- 对外 -------------------------------------------------------
    def begin(self, pos: QPointF, pressure: float) -> QRect:
        d = max(2.0, self.brush.diameter(pressure))
        self._prepare(d)
        for i, (tx, ty, _a, _f) in enumerate(symmetry_targets(self.sym, pos.x(), pos.y())):
            if i >= len(self._bufs):
                break
            self._sample(tx, ty)
            buf = self._bufs[i]
            self._grab(_box_blur(self._pa, self._diffusion), 1.0, buf)
            if self.foreground is not None and self.foreground.alpha():
                p = QPainter(buf)
                p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                p.setOpacity(.45)
                p.fillRect(buf.rect(), self.foreground)
                p.end()
        self._last = self._last_dab = QPointF(pos)
        self._last_diameter = d
        self._carry = max(1.0, min(self.STEP * d, 26.0))  # 先走满一个间距才落第一笔
        return QRect()

    def move(self, pos: QPointF, pressure: float) -> QRect:
        if not self.active:
            return QRect()
        if self._last is None:
            return self.begin(pos, pressure)
        d = max(2.0, self.brush.diameter(pressure))
        self._prepare(d)
        p0 = self._last
        dist = _dist(p0, pos)
        if dist < 0.05:
            return QRect()
        self._last_diameter = d
        step = max(1.0, min(self.STEP * d, 26.0), dist / 399.0)
        # 落点必须按**走过的距离**排，不能按事件数排：手一快，事件间隔 2px，
        # 按事件落点就等于间距变成 2px —— 抓色/落色都快十倍，颜色瞬间被冲淡，
        # 拖出来的是一条发白的带子。这里跨事件累积距离，间距永远等于 STEP。
        acc = self._carry
        while acc <= dist:
            f = acc / dist
            self._step(p0.x() + (pos.x() - p0.x()) * f,
                       p0.y() + (pos.y() - p0.y()) * f, d)
            acc += step
        self._carry = acc - dist
        self._last = QPointF(pos)
        r = self._pending
        self._pending = QRect()
        return r

    def end(self):
        if not self.active:
            return None
        self.active = False
        if self._last is not None and self._last_dab is not None:
            remainder = _dist(self._last_dab, self._last)
            spacing = max(1.0, min(self.STEP * self._last_diameter, 26.0))
            weight = min(1.0, remainder / spacing)
            if remainder >= 0.75 and weight >= 0.15:
                self._step(self._last.x(), self._last.y(), self._last_diameter, weight)
        if self.dirty.isEmpty():
            return None
        self.layer.has_content = True
        r = self.dirty.intersected(
            QRect(0, 0, self.layer.image.width(), self.layer.image.height()))
        if r.isEmpty():
            return None
        return PixelEdit(self.layer, r, self.before.copy(r),
                         self.layer.image.copy(r))


# ---------------------------------------------------------------- 试笔图
_PREVIEW_CACHE = {}


class _PreviewDoc:
    """只给 Stroke 用的假文档（试笔预览不需要图层/选区）。"""
    selection = None

    def has_selection(self):
        return False


class _PreviewLayer:
    def __init__(self, img: QImage):
        self.image = img
        self.has_content = True

    def touch(self):
        pass


def brush_test_surface(width, height, mode):
    """擦除笔在带颜色的测试层上显示实际被擦掉的区域。"""
    img = QImage(width, height, FORMAT_ARGB)
    img.fill(Qt.transparent)
    if mode == "erase":
        painter = QPainter(img)
        painter.fillRect(QRect(width // 16, height // 8, width * 7 // 8, height * 3 // 4),
                         QColor("#875d53"))
        painter.end()
    return _PreviewLayer(img)


def preview_image(brush: Brush, w: int, h: int, color: QColor = None,
                  ss: int = 4) -> QImage:
    """用真正的笔刷引擎在 w×h 里画一条 S 形试笔线（预设缩略图 / 预览条共用）。

    缩略图很小（约 60×36），按 1:1 画出来笔触会被抗锯齿糊成一片。
    所以内部按 ss 倍超采样渲染、再把 devicePixelRatio 设成 ss，
    调用方按逻辑尺寸绘制就能得到干净的细笔触（铅笔的纸纹、蜡笔的毛边才看得出来）。

    ss 可以按控件大小调：大预览条用 2 倍就够了，4 倍纯属浪费
    （实测 250×32 从 19ms 降到 5ms，拖参数时的手感差别很明显）。
    """
    color = QColor(226, 226, 226) if color is None else QColor(color)
    ss = max(1, int(ss))
    key = (round(w), round(h), color.rgba(), ss,
           tuple(getattr(brush, f) for f in Brush.FIELDS))
    hit = _PREVIEW_CACHE.get(key)
    if hit is not None:
        return hit
    W, H = max(1, round(w * ss)), max(1, round(h * ss))
    layer = brush_test_surface(W, H, brush.mode)
    img = layer.image
    doc = _PreviewDoc()
    # 缩略图里压一下笔尖直径，粗笔也能看清笔触轮廓；颗粒按超采样倍数放大
    b = brush.copy()
    b.size = max(1.5, min(b.size * ss, H * 0.52))
    b.grain_scale = brush.grain_scale * ss
    b.pattern_scale = brush.pattern_scale * ss
    b.color_cycle = brush.color_cycle * ss
    b.spread = min(brush.spread * ss, H * 0.8)
    b.stabilize = 0.0
    b.wet = brush.wet
    st = Stroke(doc, layer, b, color, preview=True)
    n = 60
    x0, x1 = W * 0.05, W * 0.95
    mid = H * 0.5
    amp = H * 0.30
    pts = []
    for i in range(n + 1):
        t = i / n
        x = x0 + (x1 - x0) * t
        y = mid - math.sin(t * math.pi * 2.0) * amp
        # 两端收细、中间压重，笔锋和压感一眼看得出来
        pr = 0.12 + 0.88 * math.sin(t * math.pi) ** 0.7
        pts.append((QPointF(x, y), pr))
    st.begin(pts[0][0], pts[0][1])
    for p, pr in pts[1:]:
        st.move(p, pr)
    st.end()
    img.setDevicePixelRatio(ss)
    if len(_PREVIEW_CACHE) > 600:      # 内置笔刷多了，缓存太小会边滚边重画
        _PREVIEW_CACHE.clear()
    _PREVIEW_CACHE[key] = img
    return img


# ---------------------------------------------------------------- 撤销
class SelectionEdit:
    """单独改变选区的历史记录，不标记图像为已修改。"""
    kind = "selection"
    silent = True

    def __init__(self, doc, before, after):
        self.before = before
        self.after = after
        self.rect = doc.snap()

    def undo(self, doc):
        doc.restore_selection(self.before)

    def redo(self, doc):
        doc.restore_selection(self.after)

    def label(self):
        return "选区"


class PixelEdit:
    kind = "pixels"

    def __init__(self, layer, rect: QRect, before: QImage, after: QImage, *, selection_change=None):
        self.layer = layer
        self.rect = QRect(rect)
        self.before = before
        self.after = after
        self.selection_change = selection_change

    def _blit(self, img: QImage):
        p = QPainter(self.layer.image)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawImage(self.rect.topLeft(), img)
        p.end()

    def undo(self, doc, *, recompose=True):
        self._blit(self.before)
        if self.selection_change is not None:
            doc.restore_selection(self.selection_change[0])
        self.layer.touch()
        if recompose:
            doc.recompose(self.rect)

    def redo(self, doc, *, recompose=True):
        self._blit(self.after)
        if self.selection_change is not None:
            doc.restore_selection(self.selection_change[1])
        self.layer.touch()
        if recompose:
            doc.recompose(self.rect)

    def label(self):
        return "笔迹"


class FilterEdit:
    kind = "pixels"

    def __init__(self, results, rect, label):
        self.results = results
        self.rect = QRect(rect)
        self._label = label

    def label(self):
        return self._label

    def _restore(self, doc, apply):
        for layer, before, after in self.results:
            layer.image = QImage(after if apply else before)
            layer.touch()
        doc.recompose(self.rect)

    def undo(self, doc):
        self._restore(doc, False)

    def redo(self, doc):
        self._restore(doc, True)


class TiledStrokeEdit:
    kind = "pixels"

    def __init__(self, layer, snapshot, label="笔迹"):
        self.layer = layer
        self._label = label
        self.region = QRegion()
        self.tiles = []
        edge = snapshot.TILE
        for (x, y), before in snapshot.tiles.items():
            rect = QRect(x * edge, y * edge, before.width(), before.height())
            self.region |= rect
            self.tiles.append((rect.topLeft(), before, layer.image.copy(rect)))
        self.rect = self.region.boundingRect()

    def _restore(self, doc, redo, recompose):
        painter = QPainter(self.layer.image)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        for origin, before, after in self.tiles:
            painter.drawImage(origin, after if redo else before)
        painter.end()
        self.layer.touch()
        if recompose:
            doc.recompose(self.region)

    def undo(self, doc, *, recompose=True):
        self._restore(doc, False, recompose)

    def redo(self, doc, *, recompose=True):
        self._restore(doc, True, recompose)

    def label(self):
        return self._label


class ExtEdit(PixelEdit):
    """带「画布外内容」的像素撤销：移动 / 自由变换用。

    图层像素只有画布那么大，推到画布外的部分存在 layer.off 里，
    撤销 / 重做时要把这份也一起还原，否则会留下「幽灵内容」。
    """

    def __init__(self, layer, rect, before, after,
                 off_before=None, pos_before=None, off_after=None, pos_after=None,
                 *, selection_change=None):
        super().__init__(layer, rect, before, after, selection_change=selection_change)
        self.off_before = off_before
        self.pos_before = QPoint(pos_before) if pos_before is not None else QPoint(0, 0)
        self.off_after = off_after
        self.pos_after = QPoint(pos_after) if pos_after is not None else QPoint(0, 0)

    def undo(self, doc, *, recompose=True):
        super().undo(doc, recompose=recompose)
        self.layer.off = self.off_before
        self.layer.off_pos = QPoint(self.pos_before)

    def redo(self, doc, *, recompose=True):
        super().redo(doc, recompose=recompose)
        self.layer.off = self.off_after
        self.layer.off_pos = QPoint(self.pos_after)


class StructEdit:
    """图层结构变更（新建/删除/合并/排序/属性）的通用撤销记录。"""
    kind = "struct"

    def __init__(self, doc, label="图层操作"):
        self.label_ = label
        self.before = doc.snapshot()
        self.after = None

    def capture(self, doc):
        self.after = doc.snapshot()

    def undo(self, doc):
        doc.restore(self.before)

    def redo(self, doc):
        doc.restore(self.after)

    def label(self):
        return self.label_


class LayerGroup:
    """图层组：只做分类 / 整体显示隐藏 / 整组锁定，成员仍是普通图层。"""

    def __init__(self, name: str):
        self.name = name
        self.visible = True
        self.locked = False
        self.expanded = True
        self.opacity = 1.0


class Layer:
    _seq = 0

    def __init__(self, name: str, width: int, height: int, fill: QColor = None, *, image=None):
        Layer._seq += 1
        self.uid = Layer._seq
        self.name = name
        if image is None:
            image = QImage(width, height, FORMAT_ARGB)
            if image.isNull():
                raise MemoryError(f"无法分配 {width} × {height} 的图层")
            image.fill(fill if fill is not None else Qt.transparent)
        self.image = image
        self.visible = True
        self.has_content = fill is not None and QColor(fill).alpha() > 0
        self.opacity = 1.0
        self.blend = "正常"
        self.locked = False
        self.group = ""
        # 背景层：固定在最底层，不能拖动 / 上下移 / 删除 / 进组。
        # 只靠「索引 0」判断不可行——用户把背景拖走之后索引就变了，反而更难复位。
        self.is_bg = False
        self._thumb = None
        self._thumb_key = None
        # 画布外的内容：图层像素只有画布这么大，移动 / 自由变换把内容推到画布外时，
        # 外面那部分单独存一张大图（off + off_pos），下次移动 / 变换还能拿回来。
        self.off = None
        self.off_pos = QPoint(0, 0)
        self._stash = None          # 旧字段，保留以免老代码报错
        self.mask = None

    def add_mask(self, value=255):
        if self.mask is None:
            shade = QColor(0, 0, 0, 0) if value == 255 else QColor(value, value, value)
            self.mask = Layer("图层蒙版", self.image.width(), self.image.height(), shade)
        return self.mask

    def mask_image(self):
        return self.mask.image if self.mask is not None and self.mask.visible else None

    def copy_mask(self):
        mask = self.mask
        if mask is None:
            return None
        clone = Layer(mask.name, mask.image.width(), mask.image.height(), image=QImage(mask.image))
        clone.visible = mask.visible
        clone.off = QImage(mask.off) if mask.off is not None else None
        clone.off_pos = QPoint(mask.off_pos)
        return clone

    def invert_mask(self):
        mask = self.mask
        for field in ("image", "off"):
            image = getattr(mask, field)
            if image is None:
                continue
            # Composite over white before inverting so the uncovered area becomes black.
            opaque = QImage(image.size(), FORMAT_ARGB)
            opaque.fill(Qt.white)
            painter = QPainter(opaque)
            painter.drawImage(0, 0, image)
            painter.end()
            opaque.invertPixels()
            setattr(mask, field, opaque)
        mask.touch()

    def rendered_image(self):
        mask = self.mask_image()
        if mask is None:
            return QImage(self.image)
        out = QImage(self.image.size(), FORMAT_ARGB)
        composite_layers(out, out.rect(), None, [(self.image, 1.0)], masks=[mask])
        return out

    def touch(self):
        self._thumb = None
        self._thumb_key = None
        self._stash = None

    # -- 画布外内容 -------------------------------------------------
    def ext(self):
        """返回画布内外的完整像素和其文档坐标。"""
        if self.off is None:
            return self.image, QPoint(0, 0)
        outside = QRect(self.off_pos, self.off.size())
        bounds = outside.united(self.image.rect())
        if bounds == outside:
            complete = QImage(self.off)
        else:
            complete = QImage(bounds.size(), FORMAT_ARGB)
            complete.fill(Qt.transparent)
            painter = QPainter(complete)
            painter.drawImage(self.off_pos - bounds.topLeft(), self.off)
            painter.end()
        # off 中的画布内像素可能早于上一次绘画或清除；画布内以当前图层为准。
        painter = QPainter(complete)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.drawImage(-bounds.topLeft(), self.image)
        painter.end()
        return complete, bounds.topLeft()

    def set_ext(self, img: QImage, pos, w: int, h: int):
        """把一张可能超出画布的大图拆成「画布内 image」+「画布外 off」。"""
        if isinstance(pos, QPoint):
            pos = QPoint(pos)
        else:
            pos = QPoint(int(pos[0]), int(pos[1]))
        canvas = QImage(w, h, FORMAT_ARGB)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawImage(pos.x(), pos.y(), img)      # img 的左上角落在文档坐标 pos 上
        p.end()
        self.image = canvas
        # 只有「画布外面真的有像素」才留着这张大图，否则白白占内存
        outside = (pos.x() < 0 or pos.y() < 0
                   or pos.x() + img.width() > w or pos.y() + img.height() > h)
        if outside:
            outside = _outside_has_content(img, pos.x(), pos.y(), w, h)
        self.off = img if outside else None
        self.off_pos = QPoint(pos) if outside else QPoint(0, 0)
        self._thumb = None
        self._thumb_key = None

    def drop_off(self):
        self.off = None
        self.off_pos = QPoint(0, 0)

    def thumb(self, w=40, h=32) -> QPixmap:
        key = (w, h)
        if self._thumb is not None and self._thumb_key == key:
            return self._thumb
        im = self.image.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pm = QPixmap(w, h)
        pm.fill(QColor("#4A4A4A"))
        p = QPainter(pm)
        # 棋盘底，透明区域一眼可见
        cell = 6
        for yy in range(0, h, cell):
            for xx in range(0, w, cell):
                if ((xx // cell) + (yy // cell)) % 2 == 0:
                    p.fillRect(xx, yy, cell, cell, QColor("#5E5E5E"))
        p.drawImage((w - im.width()) // 2, (h - im.height()) // 2, im)
        p.end()
        self._thumb = pm
        self._thumb_key = key
        return pm


# ---------------------------------------------------------------- 文字对象
class TextItem:
    """一段「活」的文字：不烧进图层像素，随时能再选中改字 / 改字体 / 改颜色。

    参考 PS 的文字图层：位置、字体、字号、粗斜体、颜色、可见性都记在这里，
    每次合成时现画，所以改完立刻生效，也不会被别的图层的不透明度 / 锁定影响。
    """

    _seq = 0

    def __init__(self, text: str, x: float, y: float, family: str, px: float,
                 bold: bool = False, italic: bool = False, color=None, name: str = "",
                 html: str = ""):
        TextItem._seq += 1
        self.uid = TextItem._seq
        self.text = str(text)
        self.x = float(x)
        self.y = float(y)
        self.family = family
        self.px = float(px)
        self.bold = bool(bold)
        self.italic = bool(italic)
        self.color = QColor(color) if color is not None else QColor(20, 20, 20)
        # 用户按选区改过样式（几个字不同色 / 不同字号 / 加粗）时才有 html。
        # 空字符串表示整段同一样式，走原来那条简单路径（渲染结果完全不变）。
        self.html = str(html or "")
        self.visible = True
        self.editing = False          # 正在编辑框里改：合成时先不画，免得重影
        self.group = ""               # 所属图层组的 gid（文字也能进组，空串 = 不在组里）
        self.name = name or self.auto_name()

    def auto_name(self) -> str:
        first = (self.text.strip().split("\n") or [""])[0].strip()
        if len(first) > 10:
            first = first[:10] + "…"
        return f"文字 {first}" if first else "文字"

    # -- 几何 / 绘制
    def font(self):
        import fonts as fontlib
        return fontlib.make_font(self.family, self.px, self.bold, self.italic)

    def rect(self) -> QRectF:
        """渲染后的外接矩形（文档坐标）。"""
        if self.html:
            s = self._rich_doc().size()
            return QRectF(self.x, self.y, max(s.width(), 1.0), max(s.height(), 1.0))
        fm = QFontMetricsF(self.font())
        w = h = 0.0
        for line in self.text.split("\n"):
            w = max(w, fm.horizontalAdvance(line))
            h += fm.height()
        return QRectF(self.x, self.y, max(w, 1.0), max(h, 1.0))

    def contains(self, x: float, y: float, pad: float = 4.0) -> bool:
        return self.rect().adjusted(-pad, -pad, pad, pad).contains(QPointF(x, y))

    def _rich_doc(self):
        doc = QTextDocument()
        doc.setDocumentMargin(0)
        doc.setDefaultFont(self.font())
        doc.setHtml(self.html)
        return doc

    def draw(self, p: QPainter):
        if not self.visible or not self.text.strip():
            return
        if self.html:
            # 局部样式（几个字不同颜色 / 字号）走富文本渲染
            doc = self._rich_doc()
            p.save()
            p.translate(self.x, self.y)
            doc.drawContents(p)
            p.restore()
            return
        f = self.font()
        fm = QFontMetricsF(f)
        p.setFont(f)
        p.setPen(QPen(QColor(self.color)))
        for i, line in enumerate(self.text.split("\n")):
            if not line:
                continue
            p.drawText(QPointF(self.x, self.y + fm.ascent() + i * fm.height()), line)

    # -- 存档 / 撤销
    def to_dict(self) -> dict:
        return {"uid": self.uid, "text": self.text, "x": self.x, "y": self.y,
                "family": self.family, "px": self.px, "bold": self.bold,
                "italic": self.italic, "color": self.color.name(),
                "visible": self.visible, "name": self.name, "html": self.html,
                "group": self.group}

    @staticmethod
    def from_dict(d: dict) -> "TextItem":
        it = TextItem(d.get("text", ""), d.get("x", 0), d.get("y", 0),
                      d.get("family", ""), d.get("px", 48),
                      d.get("bold", False), d.get("italic", False),
                      QColor(d.get("color", "#141414")), d.get("name", ""),
                      d.get("html", ""))
        if d.get("uid"):
            it.uid = int(d["uid"])
        it.visible = bool(d.get("visible", True))
        it.group = d.get("group", "") or ""
        return it


class TextEdit:
    """文字对象的增删改：只存文字列表，不用拷贝整张画布，撤销很轻。"""

    kind = "text"

    def __init__(self, doc, label="文字"):
        self.label_ = label
        self.before = doc.texts_dict()
        self.after = None

    def capture(self, doc):
        self.after = doc.texts_dict()

    def undo(self, doc):
        doc.restore_texts(self.before)

    def redo(self, doc):
        doc.restore_texts(self.after)

    def label(self):
        return self.label_


class ReducedComposite:
    """缩小时先按面积平均源像素，避免双线性采样跨过细线。"""

    TILE = 256
    BYTE_LIMIT = 16 * 1024 * 1024

    def __init__(self):
        self.factor = 1
        self.tiles = OrderedDict()

    def clear(self):
        self.tiles.clear()

    def _tile_indices(self, rect):
        for y in range(rect.top() // self.TILE, rect.bottom() // self.TILE + 1):
            for x in range(rect.left() // self.TILE, rect.right() // self.TILE + 1):
                yield x, y

    def invalidate(self, rects):
        if self.tiles:
            for rect in rects:
                for key in self._tile_indices(rect):
                    self.tiles.pop(key, None)

    def image(self, source, rect, factor):
        if factor != self.factor:
            self.clear()
            self.factor = factor
        # 所有小块共享画布原点的采样网格，局部刷新和平移时细线不会跳动。
        bounds = QRect(
            rect.left() // factor * factor, rect.top() // factor * factor,
            ((rect.right() + factor) // factor - rect.left() // factor) * factor,
            ((rect.bottom() + factor) // factor - rect.top() // factor) * factor,
        )
        reduced = QImage(bounds.width() // factor, bounds.height() // factor, FORMAT_ARGB)
        if reduced.isNull():
            return reduced, bounds
        p = QPainter(reduced)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        edge = self.TILE // factor
        capacity = max(1, self.BYTE_LIMIT // (4 * edge * edge))
        for x, y in self._tile_indices(rect):
            key = x, y
            tile = self.tiles.get(key)
            ox, oy = x * self.TILE, y * self.TILE
            if tile is None:
                # 末尾不足一个采样格时，复制边缘像素填满，保持画布边缘颜色。
                w = min(self.TILE, source.width() - ox)
                h = min(self.TILE, source.height() - oy)
                padded_w = (w + factor - 1) // factor * factor
                padded_h = (h + factor - 1) // factor * factor
                patch = source.copy(ox, oy, padded_w, padded_h)
                if padded_w != w or padded_h != h:
                    pad = QPainter(patch)
                    pad.setCompositionMode(QPainter.CompositionMode_Source)
                    if padded_w != w:
                        pad.drawImage(QRect(w, 0, padded_w - w, h),
                                      source, QRect(ox + w - 1, oy, 1, h))
                    if padded_h != h:
                        pad.drawImage(QRect(0, h, w, padded_h - h),
                                      source, QRect(ox, oy + h - 1, w, 1))
                    if padded_w != w and padded_h != h:
                        pad.fillRect(QRect(w, h, padded_w - w, padded_h - h),
                                     source.pixelColor(ox + w - 1, oy + h - 1))
                    pad.end()
                tile = patch.scaled(padded_w // factor, padded_h // factor,
                                    Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                self.tiles[key] = tile
                if len(self.tiles) > capacity:
                    self.tiles.popitem(last=False)
            else:
                self.tiles.move_to_end(key)
            p.drawImage((ox - bounds.x()) // factor, (oy - bounds.y()) // factor, tile)
        p.end()
        return reduced, bounds


# ---------------------------------------------------------------- 文档
def trim_history(undo, redo, limit):
    del undo[:max(0, len(undo) - limit)]
    del redo[:max(0, len(undo) + len(redo) - limit)]


class Document:
    def __init__(self, width: int, height: int, background: QColor = None,
                 ppi: int = 300, *, pixel_art: bool = False):
        self.w = int(width)
        self.h = int(height)
        self.pixel_art = pixel_art
        # 画布分辨率（每英寸像素）。导出 PNG/JPG 时会写进文件，否则看图软件
        # 一律按 96 DPI 显示 —— 明明建的是 300dpi 的 A4，导出来却写 96。
        self.ppi = max(1, int(ppi))
        self.layers = []
        base = Layer("背景", self.w, self.h, background if background is not None
                     else QColor(255, 255, 255, 255))
        base.is_bg = True
        self.layers.append(base)
        self.active = 0
        self.groups = {}           # gid -> LayerGroup
        self.texts = []            # TextItem：浮在图层之上的「活」文字
        self._gseq = 0
        self.selection = None      # QPainterPath（文档坐标）
        self.selection_layer = None
        # 洋葱皮：**只影响画布显示**（走 view_image），不进 composite，
        # 否则导出的 PNG / PSD 会带着别的图层一起变淡
        self.onion = False
        self.onion_dim = 0.35
        self.gpu_damage = None
        self._view_rev = 0         # 合成版本号：recompose 一次 +1，视图缓存据此失效
        self._view_cache = None    # (key, QImage)
        self.reduced_composite = ReducedComposite()
        self.undo_limit = DEFAULT_UNDO_LIMIT
        self.undo_stack = []
        self.redo_stack = []
        self.path = None
        self.file_version = None
        self.autosave_epoch = 0
        self.project_history = None
        self.modified = False
        self.title = "未命名"
        self.composite = QImage(self.w, self.h, FORMAT_ARGB)
        if self.composite.isNull():
            raise MemoryError(f"无法分配 {self.w} × {self.h} 的画布")
        self._stroke_session = None   # 见 Stroke.__init__（不透明度封顶用）
        self.recompose()

    # -- 图层 -------------------------------------------------------
    @property
    def layer(self) -> Layer:
        if not self.layers:
            return None
        self.active = max(0, min(self.active, len(self.layers) - 1))
        return self.layers[self.active]

    def snap(self) -> QRect:
        return QRect(0, 0, self.w, self.h)

    @property
    def bg_layer(self):
        """背景层（固定在最底层的那张）。老文件可能没有，返回 None。"""
        for l in self.layers:
            if getattr(l, "is_bg", False):
                return l
        return None

    def add_layer(self, name=None, above=True, select=True):
        if len(self.layers) >= MAX_LAYERS:
            return None
        if name is None:
            n = 1
            existing = {l.name for l in self.layers}
            while f"图层 {n}" in existing:
                n += 1
            name = f"图层 {n}"
        layer = Layer(name, self.w, self.h)
        idx = self.active + 1 if above else self.active
        idx = max(0, min(idx, len(self.layers)))
        self.layers.insert(idx, layer)
        if select:
            self.active = idx
        self.modified = True
        self.recompose()
        return layer

    def add_layer_object(self, layer: Layer, idx=None, select=True):
        idx = len(self.layers) if idx is None else idx
        self.layers.insert(idx, layer)
        if select:
            self.active = idx
        self.recompose()
        return layer

    def remove_layer(self, idx=None):
        if len(self.layers) <= 1:
            return False
        idx = self.active if idx is None else idx
        if not (0 <= idx < len(self.layers)):
            return False
        if getattr(self.layers[idx], "is_bg", False):
            return False          # 背景层不能删，要清空内容请用「清除图层内容」
        self.layers.pop(idx)
        self.active = min(idx, len(self.layers) - 1)
        self.prune_groups()
        self.modified = True
        self.recompose()
        return True

    def duplicate_layer(self, idx=None):
        if len(self.layers) >= MAX_LAYERS:
            return None
        idx = self.active if idx is None else idx
        src = self.layers[idx]
        dup = Layer(copy_layer_name(src.name, [l.name for l in self.layers]), self.w, self.h)
        dup.image = src.image.copy()
        dup.visible = src.visible
        dup.opacity = src.opacity
        dup.blend = src.blend
        dup.mask = src.copy_mask()
        self.layers.insert(idx + 1, dup)
        self.active = idx + 1
        self.modified = True
        self.recompose()
        return dup

    def move_layer(self, idx: int, delta: int):
        j = idx + delta
        if not (0 <= idx < len(self.layers)) or not (0 <= j < len(self.layers)):
            return False
        if getattr(self.layers[idx], "is_bg", False):
            return False          # 背景层钉在最底层
        if getattr(self.layers[j], "is_bg", False):
            return False          # 没有图层能压到背景层下面
        self.layers[idx], self.layers[j] = self.layers[j], self.layers[idx]
        self.active = j
        self.modified = True
        self.recompose()
        return True

    # -- 图层组 -----------------------------------------------------
    def add_group(self, name: str, indices, texts=None):
        """把若干图层（和文字对象）放进一个新组，并让它们在列表里保持相邻。"""
        members = sorted({i for i in indices
                          if 0 <= i < len(self.layers)
                          and not getattr(self.layers[i], "is_bg", False)})
        tmembers = sorted({i for i in (texts or [])
                           if 0 <= i < len(self.texts)})
        if not members and not tmembers:
            return None
        self._gseq += 1
        gid = f"g{self._gseq}"
        self.groups[gid] = LayerGroup(name or f"组 {self._gseq}")
        if members:
            block = [self.layers[i] for i in members]
            rest = [l for i, l in enumerate(self.layers) if i not in set(members)]
            insert_at = sum(1 for i in range(members[-1] + 1)
                            if i not in set(members))
            self.layers = rest[:insert_at] + block + rest[insert_at:]
            for l in block:
                l.group = gid
            self.active = self.layers.index(block[-1])
        for i in tmembers:
            self.texts[i].group = gid
        self.modified = True
        self.recompose()
        return gid

    def prune_groups(self):
        """删掉已经没有成员的组（合并 / 删除图层 / 删除文字后）。"""
        used = {l.group for l in self.layers if l.group}
        used |= {t.group for t in self.texts if getattr(t, "group", "")}
        for gid in [g for g in self.groups if g not in used]:
            self.groups.pop(gid, None)

    def group_members(self, gid: str):
        return [i for i, l in enumerate(self.layers) if l.group == gid]

    def group_texts(self, gid: str):
        """组里的文字对象下标（按 z 序，后面的在上面）。"""
        return [i for i, t in enumerate(self.texts)
                if getattr(t, "group", "") == gid]

    def dissolve_group(self, gid: str):
        if gid not in self.groups:
            return False
        for l in self.layers:
            if l.group == gid:
                l.group = ""
        for t in self.texts:
            if getattr(t, "group", "") == gid:
                t.group = ""
        self.groups.pop(gid, None)
        self.modified = True
        self.recompose()
        return True

    def group_of(self, layer):
        return self.groups.get(layer.group) if layer is not None and layer.group else None

    def group_of_text(self, item):
        g = getattr(item, "group", "") if item is not None else ""
        return self.groups.get(g) if g else None

    def text_state(self, item):
        """(是否可见, 实际不透明度)——把文字所属组的可见性/不透明度算进去。"""
        g = self.group_of_text(item)
        if g is None:
            return item.visible, 1.0
        return (item.visible and g.visible), g.opacity

    def is_locked(self, layer) -> bool:
        if layer is None:
            return True
        g = self.group_of(layer)
        return bool(layer.locked or (g is not None and g.locked))

    def layer_state(self, layer):
        """(是否可见, 实际不透明度)——把所属组的可见性/不透明度算进去。"""
        g = self.group_of(layer)
        if g is None:
            return layer.visible, layer.opacity
        return (layer.visible and g.visible), layer.opacity * g.opacity

    def merge_down(self, idx=None):
        idx = self.active if idx is None else idx
        if idx <= 0 or idx >= len(self.layers):
            return False
        top, bottom = self.layers[idx], self.layers[idx - 1]
        bottom.image = bottom.rendered_image()
        bottom.mask = None
        if top.visible:
            draw_layer(bottom.image, top.image, top.opacity, composition_mode(top.blend),
                       mask=top.mask_image())
        bottom.touch()
        bottom.drop_off()           # 合并后原来的「画布外内容」就对不上了
        bottom.has_content = True
        self.layers.pop(idx)
        self.active = idx - 1
        self.prune_groups()
        self.modified = True
        self.recompose()
        return True

    def merge_layers(self, indices):
        """把选中的若干图层合并到最下面那一层（保持图层顺序与混合模式）。"""
        idx = sorted({i for i in indices if 0 <= i < len(self.layers)})
        if len(idx) < 2:
            return False
        # 选中里带背景层时一律合并进背景层，别把「固定底层」这张合并掉
        bg_i = next((i for i in idx if getattr(self.layers[i], "is_bg", False)), None)
        if bg_i is not None and bg_i != idx[0]:
            idx = [bg_i] + [i for i in idx if i != bg_i]
        target = self.layers[idx[0]]
        target.image = target.rendered_image()
        target.mask = None
        for i in idx[1:]:
            l = self.layers[i]
            if not l.visible:
                continue
            draw_layer(target.image, l.image, l.opacity, composition_mode(l.blend), mask=l.mask_image())
        target.touch()
        target.has_content = True
        for i in reversed(idx[1:]):
            self.layers.pop(i)
        self.active = idx[0]
        self.prune_groups()
        self.modified = True
        self.recompose()
        return True

    def merge_visible(self):
        vis = [i for i, l in enumerate(self.layers) if l.visible]
        if len(vis) <= 1:
            return False
        target_i = vis[0]
        target = self.layers[target_i]
        target.image = target.rendered_image()
        target.mask = None
        for i in vis[1:]:
            l = self.layers[i]
            draw_layer(target.image, l.image, l.opacity, composition_mode(l.blend), mask=l.mask_image())
        target.touch()
        target.has_content = True
        for i in reversed(vis[1:]):
            self.layers.pop(i)
        self.active = 0
        self.modified = True
        self.recompose()
        return True

    def _apply_grain(self, patch: QImage, r: QRect):
        """纸纹颗粒：按**文档坐标**平铺，所以笔点叠多少遍都不会被平均掉。

        （以前是给每个笔尖贴随机颗粒，间距一小就叠成一团糊，看着像没效果。）
        """
        b = self.brush
        # 笔越细，颗粒越细、越弱：
        # 10px 的铅笔配 2px 纸纹，一条线只有四五格，纸纹的空隙把笔迹切成
        # 一粒一粒（用户反馈的「一点一点」）。细笔只留一点点纸感，粗笔保持原样。
        size = max(1.0, b.diameter(1.0))
        k = _clamp((size - 8.0) / 24.0)          # 8px 及以下 → 0，32px 以上 → 1
        level = _clamp(b.grain * (0.30 + 0.70 * k))
        gscale = max(1.0, b.grain_scale * (0.45 + 0.55 * k))
        tile = grain_tile(level, gscale, 0)
        ts = tile.width()
        ox, oy = self._grain_off
        q = QPainter(patch)
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        x = -((r.left() + ox) % ts)
        while x < r.width():
            y = -((r.top() + oy) % ts)
            while y < r.height():
                q.drawImage(QPointF(x, y), tile)
                y += ts
            x += ts
        q.end()

    def _apply_wet_final(self):
        """湿边：整笔画完后，沿**整笔的外沿**压一圈深色。

        以前是每合成一次就压一次 —— 笔画没画完时，当前那一小段的外沿也会被压，
        于是沿路径留下一串月牙形的深色弧线（用户反馈的「弯弯的月牙线条」就是这个）。
        """
        b = self.brush
        if b.wet <= 0.02 or self.erase or self.buf.img is None:
            return
        r = self.dirty.intersected(self.buf.rect)
        r = r.intersected(QRect(0, 0, self.layer.image.width(), self.layer.image.height()))
        if r.width() < 4 or r.height() < 4:
            return
        src_rect = r.translated(-self.buf.rect.left(), -self.buf.rect.top())
        src = self.buf.img.copy(src_rect)
        w, h = src.width(), src.height()
        k = max(2, int(round(max(w, h) / 26)))
        blur = src.scaled(max(1, w // k), max(1, h // k), Qt.IgnoreAspectRatio,
                          Qt.SmoothTransformation)
        blur = blur.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        edge = src.copy()
        q = QPainter(edge)
        q.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        q.drawImage(0, 0, blur)
        q.setCompositionMode(QPainter.CompositionMode_SourceIn)
        col = QColor(self.color).darker(150)
        col.setAlpha(int(255 * min(1.0, 0.35 + b.wet * 0.65)))
        q.fillRect(QRectF(0, 0, w, h), col)
        q.end()
        p = QPainter(self.layer.image)
        p.setOpacity(_clamp(b.opacity))
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.drawImage(r.topLeft(), edge)
        p.end()
        self.layer.touch()

    def _apply_screen(self, patch: QImage, r: QRect):
        """网点屏：把整笔按**画布坐标**打上一层圆点阵列（半色调效果）。

        笔尖里画网格是不行的：笔点位置一变，网格就对不齐，叠出来是糊的。
        """
        b = self.brush
        step = int(max(4, min(28, round(b.size * 0.26))))
        tile = _SCREEN_CACHE.get(step)
        if tile is None:
            tile = QImage(step, step, FORMAT_ARGB)
            tile.fill(Qt.transparent)
            tp = QPainter(tile)
            tp.setRenderHint(QPainter.Antialiasing, True)
            tp.setPen(Qt.NoPen)
            tp.setBrush(QBrush(QColor(255, 255, 255, 255)))
            rad = max(0.8, step * 0.34)
            tp.drawEllipse(QPointF(step / 2.0, step / 2.0), rad, rad)
            tp.end()
            _SCREEN_CACHE[step] = tile
        q = QPainter(patch)
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        x = -(r.left() % step)
        while x < r.width():
            y = -(r.top() % step)
            while y < r.height():
                q.drawImage(QPointF(x, y), tile)
                y += step
            x += step
        q.end()

    def _apply_wet(self, patch: QImage):
        """湿边：只在**整笔的外沿**压一圈深色（每颗笔点都压的话会糊成一片）。"""
        b = self.brush
        w, h = patch.width(), patch.height()
        if w < 4 or h < 4:
            return
        # 缩小再放大 ≈ 模糊，用来求「内缩后的 alpha」。
        # 缩得越狠，边带越宽（水彩的积色边通常 2~4px）
        k = max(2, int(round(max(w, h) / 26)))
        blur = patch.scaled(max(1, w // k), max(1, h // k), Qt.IgnoreAspectRatio,
                            Qt.SmoothTransformation)
        blur = blur.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        edge = patch.copy()
        q = QPainter(edge)
        q.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        q.drawImage(0, 0, blur)          # edge.alpha = 原 alpha - 模糊 alpha
        q.setCompositionMode(QPainter.CompositionMode_SourceIn)
        col = QColor(self.color).darker(150)
        col.setAlpha(int(255 * min(1.0, 0.35 + b.wet * 0.65)))
        q.fillRect(QRectF(0, 0, w, h), col)
        q.end()
        p = QPainter(patch)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.drawImage(0, 0, edge)
        p.end()

    # -- 合成 -------------------------------------------------------
    def _composite_inputs(self):
        visible_layers = [(layer, opacity) for layer in self.layers
                  for visible, opacity in (self.layer_state(layer),) if visible and opacity > 0]
        layers = [(layer.image, opacity) for layer, opacity in visible_layers]
        modes = ([composition_mode(layer.blend) for layer, _ in visible_layers]
                 if any(layer.blend != "正常" for layer, _ in visible_layers) else None)
        masks = [layer.mask_image() for layer, _ in visible_layers]
        return layers, modes, masks if any(mask is not None for mask in masks) else None

    def recompose(self, rect: QRect | QRegion | None = None):
        canvas = self.snap()
        region = rect.intersected(canvas) if isinstance(rect, QRegion) else None
        r = region.boundingRect() if region is not None else (
            canvas if rect is None else rect.intersected(canvas))
        if r.isEmpty():
            return
        layers, modes, masks = self._composite_inputs()
        composite_layers(self.composite, r, region, layers, modes, masks)
        if self.texts:
            self._composite_texts(self.composite, r, region)
        self._view_rev += 1
        if self.gpu_damage is not None:
            if r == canvas and region is None:
                self.gpu_damage = QRegion(canvas)
            else:
                self.gpu_damage |= region if region is not None else QRegion(r)
                if self.gpu_damage.rectCount() > 256:
                    self.gpu_damage = QRegion(canvas)
        self.reduced_composite.invalidate(region if region is not None else (r,))

    def _composite_texts(self, image, rect, region, *, include_editing=False):
        p = QPainter(image)
        if region is not None:
            p.setClipRegion(region)
        else:
            p.setClipRect(rect)
        self._draw_composite_texts(p, include_editing=include_editing)
        p.end()

    def _draw_composite_texts(self, p, *, include_editing=False):
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        for it in self.texts:
            if it.editing and not include_editing:
                continue
            vis, op = self.text_state(it)
            if not vis or op <= 0.0:
                continue
            p.setOpacity(op)
            it.draw(p)
        p.setOpacity(1.0)

    def floating_preview(self, rect, layer, image, pos, focus=None):
        """局部合成：副本在目标层内预览，保留原来的叠放顺序和不透明度。"""
        pixels = layer.image.copy(rect)
        painter = QPainter(pixels)
        painter.drawImage(pos - QPointF(rect.topLeft()), image)
        painter.end()

        patch = QImage(rect.size(), FORMAT_ARGB)
        patch.fill(Qt.transparent)
        layers = self.layers
        if focus is not None:
            layers = ([l for i, l in enumerate(layers) if i not in focus]
                      + [l for i, l in enumerate(layers) if i in focus])
            normal_layers = {self.layers[i] for i in focus if 0 <= i < len(self.layers)}
        for current in layers:
            vis, opacity = self.layer_state(current)
            if not vis or opacity <= 0.0:
                continue
            if focus is not None and current not in normal_layers and not current.is_bg:
                opacity *= self.onion_dim
            if current is layer:
                source = masked_patch(pixels, current.mask_image(), pixels.rect(), rect)
            else:
                source = masked_patch(current.image, current.mask_image(), rect)
            draw_layer(patch, source, opacity, composition_mode(current.blend))
        painter = QPainter(patch)
        painter.translate(-rect.x(), -rect.y())
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setClipRect(rect)
        active = self.layer
        for item in self.texts:
            vis, opacity = self.text_state(item)
            if item.editing or not vis or opacity <= 0.0:
                continue
            if focus is not None and (active is None or item.group != active.group):
                opacity *= self.onion_dim
            painter.setOpacity(opacity)
            item.draw(painter)
        painter.end()
        return patch

    # -- 视图层效果（洋葱皮）----------------------------------------
    def view_image(self, active_idx: int = None, dim: float = None,
                   keep=None) -> QImage:
        """洋葱皮视图：要「聚焦」的图层正常显示，其余图层整体压暗。

        keep = 需要正常显示的图层下标集合（不传就只算当前层）。
        多选图层时把选中的几层一起放进来 —— 用户 Ctrl 点了几层准备一起移动，
        结果只看得到其中一层正常、其余全淡下去，会很莫名其妙。

        背景层不压暗 —— 它是「纸」，压暗之后整块画布会透出透明棋盘，
        看着像画面消失了。其余图层照常乘压暗系数。

        这是**纯显示效果**，所以刻意不写进 composite —— composite 会被
        flatten() / export_image() / PSD 导出直接消费，把压暗画进去，
        导出的图就会带着别的图层一起变淡。

        文字对象不在图层里，只能按「是否和当前图层同组」判断归属：
        同组的正常显示，其余跟着压暗。z 序仍然保持「文字盖在所有图层之上」。
        """
        idx = self.active if active_idx is None else int(active_idx)
        d = self.onion_dim if dim is None else float(dim)
        d = _clamp(d, 0.0, 1.0)
        if keep is None:
            keep_set = {idx}
        else:
            keep_set = {int(i) for i in keep if 0 <= int(i) < len(self.layers)}
        if 0 <= idx < len(self.layers):
            keep_set.add(idx)
        key = (tuple(sorted(keep_set)), round(d, 3), self._view_rev)
        if self._view_cache is not None and self._view_cache[0] == key:
            return self._view_cache[1]

        img = QImage(self.w, self.h, FORMAT_ARGB)
        act = self.layers[idx] if 0 <= idx < len(self.layers) else None
        keep_layers = [self.layers[i] for i in keep_set if 0 <= i < len(self.layers)]
        context_layers = [layer for layer in self.layers if layer not in keep_layers]
        sources = []
        blend_names = []
        masks = []
        for layer in context_layers + keep_layers:
            visible, opacity = self.layer_state(layer)
            if visible and opacity > 0:
                if layer in context_layers and not layer.is_bg:
                    opacity *= d
                sources.append((layer.image, opacity))
                blend_names.append(layer.blend)
                masks.append(layer.mask_image())
        modes = [composition_mode(name) for name in blend_names] if any(
            name != "正常" for name in blend_names) else None
        composite_layers(img, self.snap(), None, sources, modes,
                         masks if any(mask is not None for mask in masks) else None)
        p = QPainter(img)
        # ③ 文字在最上层
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        act_group = act.group if act is not None else None
        for it in self.texts:
            if it.editing:
                continue
            vis, op = self.text_state(it)
            if not vis or op <= 0.0:
                continue
            same = act_group is not None and getattr(it, "group", "") == act_group
            p.setOpacity(op if same else op * d)
            it.draw(p)
        p.setOpacity(1.0)
        p.end()
        self._view_cache = (key, img)
        return img

    # -- 文字对象 ---------------------------------------------------
    def add_text(self, item: "TextItem") -> int:
        self.texts.append(item)
        self.modified = True
        self.recompose()
        return len(self.texts) - 1

    def remove_text(self, index: int) -> bool:
        if not (0 <= index < len(self.texts)):
            return False
        self.texts.pop(index)
        self.prune_groups()
        self.modified = True
        self.recompose()
        return True

    def text_at(self, x: float, y: float):
        """点在哪段文字上（从最上面开始找）。组被隐藏时里面的文字点不到。"""
        for i in range(len(self.texts) - 1, -1, -1):
            it = self.texts[i]
            vis, _op = self.text_state(it)
            if vis and not it.editing and it.contains(x, y):
                return i, it
        return None, None

    def texts_dict(self):
        return [t.to_dict() for t in self.texts]

    def restore_texts(self, data):
        self.texts = [TextItem.from_dict(d) for d in (data or [])]
        self.modified = True
        self.recompose()

    def flatten(self) -> QImage:
        rect = self.snap()
        out = QImage(rect.size(), FORMAT_ARGB)
        if out.isNull():
            return out
        layers, modes, masks = self._composite_inputs()
        composite_layers(out, rect, None, layers, modes, masks)
        if self.texts:
            self._composite_texts(out, rect, None, include_editing=True)
        return out

    def sample(self, x: int, y: int) -> QColor:
        if 0 <= x < self.w and 0 <= y < self.h:
            return self.composite.pixelColor(x, y)
        return QColor(0, 0, 0, 0)

    # -- 快照 / 撤销 ------------------------------------------------
    def snapshot(self):
        layers = [
            (layer, QImage(layer.image),
             QImage(layer.off) if layer.off is not None else None, QPoint(layer.off_pos),
             {field: getattr(layer, field) for field in (
                 "name", "visible", "opacity", "blend", "group", "locked", "is_bg", "has_content")},
             (layer.mask, QImage(layer.mask.image),
              QImage(layer.mask.off) if layer.mask.off is not None else None,
              QPoint(layer.mask.off_pos), layer.mask.visible) if layer.mask is not None else None)
            for layer in self.layers
        ]
        return {
            "layers": layers,
            "active": self.active,
            "groups": {gid: (g.name, g.visible, g.locked, g.expanded, g.opacity)
                       for gid, g in self.groups.items()},
            "texts": self.texts_dict(),
            "selection": self.selection_state(),
        }

    def restore(self, snap):
        if not snap:
            return
        self._stroke_session = None
        layers = []
        for layer, image, off, pos, attrs, mask_state in snap["layers"]:
            layer.image = QImage(image)
            layer.off = QImage(off) if off is not None else None
            layer.off_pos = QPoint(pos)
            for name, value in attrs.items():
                setattr(layer, name, value)
            layer.mask = None
            if mask_state is not None:
                mask, pixels, outside, origin, enabled = mask_state
                mask.image = QImage(pixels)
                mask.off = QImage(outside) if outside is not None else None
                mask.off_pos = QPoint(origin)
                mask.visible = enabled
                mask.touch()
                layer.mask = mask
            layer.touch()
            layers.append(layer)
        self.layers = layers
        self.groups = {}
        for gid, val in (snap.get("groups") or {}).items():
            g = LayerGroup(val[0])
            g.visible, g.locked, g.expanded, g.opacity = val[1], val[2], val[3], val[4]
            self.groups[gid] = g
        self.active = min(snap["active"], len(layers) - 1)
        self.restore_selection(snap["selection"])
        if "texts" in snap:
            self.texts = [TextItem.from_dict(d) for d in (snap.get("texts") or [])]
        self.recompose()

    def clear_session(self):
        self._stroke_session = None

    def set_undo_limit(self, limit):
        self.undo_limit = max(1, min(MAX_UNDO_LIMIT, limit))
        trim_history(self.undo_stack, self.redo_stack, self.undo_limit)

    def push(self, edit):
        if edit is None:
            return
        # 只要不是笔迹本身（填充 / 变换 / 移动 / 图层操作……），会话快照就过期了，
        # 不清掉的话下一笔会拿旧快照去还原，把这次编辑抹掉。
        if not getattr(edit, "from_stroke", False):
            self._stroke_session = None
        self.undo_stack.append(edit)
        if len(self.undo_stack) > self.undo_limit:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        if not getattr(edit, "silent", False):
            self.modified = True

    def can_undo(self):
        return bool(self.undo_stack)

    def can_redo(self):
        return bool(self.redo_stack)

    def undo(self):
        if not self.undo_stack:
            return False
        self._stroke_session = None
        e = self.undo_stack.pop()
        e.undo(self)
        self.redo_stack.append(e)
        if not getattr(e, "silent", False):
            self.modified = True
        return True

    def redo(self):
        if not self.redo_stack:
            return False
        self._stroke_session = None
        e = self.redo_stack.pop()
        e.redo(self)
        self.undo_stack.append(e)
        if not getattr(e, "silent", False):
            self.modified = True
        return True

    # -- 选区 -------------------------------------------------------
    def has_selection(self) -> bool:
        return self.selection is not None and not self.selection.isEmpty()

    def selection_state(self):
        if not self.has_selection():
            return None, None
        layer = self.selection_layer if self.selection_layer in self.layers else None
        return QPainterPath(self.selection), layer

    def restore_selection(self, state):
        path, layer = state
        self.selection = QPainterPath(path) if path is not None and not path.isEmpty() else None
        self.selection_layer = layer if self.selection is not None and layer in self.layers else None

    def set_selection(self, path, record: bool = True):
        """改选区，并记下几何和圈选时的来源图层。"""
        before = self.selection_state()
        if self.pixel_art and path is not None:
            path = pixel_selection_path(path, self.snap())
        self.restore_selection((path, self.layer if path is not None else None))
        after = self.selection_state()
        if record and before != after:
            self.push(SelectionEdit(self, before, after))

    def clear_selection(self):
        self.set_selection(None)

    def select_all(self):
        path = QPainterPath()
        path.addRect(QRectF(0, 0, self.w, self.h))
        self.set_selection(path)

    def select_layer_pixels(self):
        layer = self.layer
        if layer is None:
            return False
        bounds = _ink_bounds(layer.image)
        if bounds.isEmpty():
            return False
        mask = layer.image.copy(bounds).convertToFormat(QImage.Format_Alpha8)
        self.set_selection(_path_from_pixel_mask(mask, bounds.topLeft()))
        return True

    def invert_selection(self):
        full = QPainterPath()
        full.addRect(QRectF(0, 0, self.w, self.h))
        if self.has_selection():
            self.set_selection(full.subtracted(self.selection))
        else:
            self.set_selection(full)

    # -- 编辑操作 ---------------------------------------------------
    def extract_selection_pixels(self, layer=None):
        """把选区内的像素抠出来，返回 (QImage, QPoint)；没有选区或选区为空返回 None。

        QImage 只含选区内的内容（选区外透明），QPoint 是它在文档里的左上角。

        用 Alpha 蒙版做「挖洞」，不用 clipPath —— clipPath 在斜边/圆边上会留下
        硬边，蒙版走 Antialiasing 才能保住原图那圈抗锯齿。
        """
        layer = self.layer if layer is None else layer
        if layer is None or not self.has_selection():
            return None
        r = self.selection.boundingRect().toAlignedRect()
        r = r.intersected(QRect(0, 0, layer.image.width(), layer.image.height()))
        if r.isEmpty():
            return None
        out = layer.image.copy(r)
        _paint_alpha_mask(out, _selection_mask(self.selection, r, not self.pixel_art),
                          QPainter.CompositionMode_DestinationIn)
        return out, r.topLeft()

    def clear_area(self, layer=None):
        layer = self.layer if layer is None else layer
        if layer is None or self.is_locked(layer):
            return None
        if self.has_selection():
            r = self.selection.boundingRect().toAlignedRect().intersected(self.snap())
            if r.isEmpty():
                return None
            before = layer.image.copy(r)
            _paint_alpha_mask(layer.image, _selection_mask(self.selection, r, not self.pixel_art),
                              QPainter.CompositionMode_DestinationOut, r.topLeft())
            edit = PixelEdit(layer, r, before, layer.image.copy(r))
        else:
            r = self.snap()
            before = QImage(layer.image)
            off, pos = layer.off, QPoint(layer.off_pos)
            layer.image.fill(Qt.transparent)
            layer.drop_off()
            edit = ExtEdit(layer, r, before, QImage(layer.image), off, pos)
        layer.touch()
        self.recompose(r)
        return edit

    def fill_area(self, color: QColor, *, layer=None):
        layer = self.layer if layer is None else layer
        if layer is None or self.is_locked(layer):
            return None
        before = layer.image.copy()
        p = QPainter(layer.image)
        if self.has_selection():
            p.setClipPath(self.selection)
            r = self.selection.boundingRect().toAlignedRect().intersected(self.snap())
        else:
            r = self.snap()
        p.fillRect(r, color)
        p.end()
        layer.touch()
        layer.has_content = True
        self.recompose(r)
        return PixelEdit(layer, r, before.copy(r), layer.image.copy(r))

def image_has_content(image):
    if image.isNull():
        return False
    if not image.hasAlphaChannel():
        return True
    if image.format() != FORMAT_ARGB:
        image = image.convertToFormat(FORMAT_ARGB)
    data = np.frombuffer(image.constBits(), dtype=np.uint8)
    rows = data.reshape(image.height(), image.bytesPerLine())
    return bool(rows[:, 3:image.width() * 4:4].any())


def _ink_bounds(image):
    if image.isNull():
        return QRect()
    if not image.hasAlphaChannel():
        return image.rect()
    if image.format() != FORMAT_ARGB:
        image = image.convertToFormat(FORMAT_ARGB)
    rows = np.frombuffer(image.constBits(), dtype=np.uint8)
    alpha = rows.reshape(image.height(), image.bytesPerLine())[:, 3:image.width() * 4:4]
    ys = np.flatnonzero(alpha.any(axis=1))
    if not ys.size:
        return QRect()
    xs = np.flatnonzero(alpha.any(axis=0))
    return QRect(QPoint(int(xs[0]), int(ys[0])), QPoint(int(xs[-1]), int(ys[-1])))


def ink_bounds(image):
    """图层里有内容的范围（不透明像素的外接矩形）；空图层给空 QRect。"""
    return _ink_bounds(image)


def _path_from_pixel_mask(mask, origin):
    path = QPainterPath()
    if mask.isNull():
        return path
    height, width = mask.height(), mask.width()
    rows = np.frombuffer(mask.constBits(), dtype=np.uint8).reshape(height, mask.bytesPerLine())
    cells = np.pad(rows[:, :width] != 0, 1, constant_values=False)

    # 边界按顺时针方向记录，选中区域始终在边的右侧。没有选中格之间的内部边。
    stride = width + 1
    yy, xx = np.nonzero(cells[:-1, 1:-1] != cells[1:, 1:-1])
    low = cells[yy + 1, xx + 1]
    vertices = yy * stride + xx
    edges = set(zip((vertices + ~low).tolist(), np.where(low, 0, 2).tolist()))
    yy, xx = np.nonzero(cells[1:-1, :-1] != cells[1:-1, 1:])
    right = cells[yy + 1, xx + 1]
    vertices = yy * stride + xx
    edges.update(zip((vertices + right * stride).tolist(), np.where(right, 3, 1).tolist()))

    offsets = (1, stride, -1, -stride)
    x0, y0 = origin.x(), origin.y()
    while edges:
        start, direction = edges.pop()
        path.moveTo(x0 + start % stride, y0 + start // stride)
        vertex = start + offsets[direction]
        while vertex != start:
            # 两格只共用一个角时，优先右转以保留各自的轮廓。
            for turn in (1, 0, -1):
                next_dir = (direction + turn) % 4
                if (vertex, next_dir) in edges:
                    break
            edges.remove((vertex, next_dir))
            if turn:
                path.lineTo(x0 + vertex % stride, y0 + vertex // stride)
            direction = next_dir
            vertex += offsets[direction]
        path.closeSubpath()
    return path


def _is_pixel_outline(path):
    start = previous = None
    for index in range(path.elementCount()):
        point = path.elementAt(index)
        if point.x != round(point.x) or point.y != round(point.y):
            return False
        if point.isMoveTo():
            if previous is not None and previous.x != start.x and previous.y != start.y:
                return False
            start = point
        elif not point.isLineTo() or (point.x != previous.x and point.y != previous.y):
            return False
        previous = point
    return previous is None or previous.x == start.x or previous.y == start.y


def pixel_selection_path(path, limit):
    """把自由轮廓转换成实际参与编辑的整格像素轮廓。"""
    bounds = path.boundingRect()
    rect = bounds.toAlignedRect().intersected(limit)
    if path.isEmpty() or rect.isEmpty():
        return QPainterPath()

    if rect.contains(bounds.toAlignedRect()) and _is_pixel_outline(path):
        return path

    mask = QImage(rect.size(), QImage.Format_Alpha8)
    if mask.isNull():
        return QPainterPath()
    mask.fill(0)
    painter = QPainter(mask)
    painter.translate(-rect.x(), -rect.y())
    painter.fillPath(path, Qt.white)
    painter.end()
    return _path_from_pixel_mask(mask, rect.topLeft())


def _selection_mask(selection, rect, antialias=True):
    """以选区的像素覆盖率生成与矩形对齐的透明蒙版。"""
    mask = QImage(rect.size(), FORMAT_ARGB)
    mask.fill(Qt.transparent)
    if rect.isEmpty():
        return mask
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.Antialiasing, antialias)
    painter.translate(-rect.x(), -rect.y())
    painter.fillPath(selection, Qt.white)
    painter.end()
    return mask


def _paint_alpha_mask(image, mask, mode, pos=QPoint()):
    if mask.isNull():
        return
    painter = QPainter(image)
    painter.setCompositionMode(mode)
    painter.drawImage(pos, mask)
    painter.end()


def _outside_has_content(img: QImage, ox: float, oy: float, w: int, h: int,
                         step: int = 4) -> bool:
    """把 img 摆到 (ox,oy) 之后，画布外面还有没有不透明像素。"""
    iw, ih = img.width(), img.height()
    x0, y0 = int(round(ox)), int(round(oy))
    for yy in range(0, ih, step):
        dy = y0 + yy
        if 0 <= dy < h:
            if x0 < 0:
                for xx in range(0, min(iw, -x0), step):
                    if (img.pixel(xx, yy) >> 24) & 0xFF:
                        return True
            if x0 + iw > w:
                for xx in range(max(0, w - x0), iw, step):
                    if (img.pixel(xx, yy) >> 24) & 0xFF:
                        return True
        else:
            for xx in range(0, iw, step):
                if (img.pixel(xx, yy) >> 24) & 0xFF:
                    return True
    return False



SNAP_PX = 8          # 移动时的吸附容差（像素）


def _fills_canvas(img: QImage, pos, w: int, h: int, step: int = 8) -> bool:
    """这张图摆到 pos 之后，是不是把整个画布都盖住了（四边都不透明）。

    给「整块铺满画布的色块」用的：这种层手一抖挪开几像素，边上就会留一条
    难看的缝，所以松手时要能吸回原位。
    """
    x0, y0 = int(pos[0]), int(pos[1])
    iw, ih = img.width(), img.height()
    for x in range(0, w, step):
        for y in (0, h - 1):
            px, py = x - x0, y - y0
            if not (0 <= px < iw and 0 <= py < ih):
                return False
            if ((img.pixel(px, py) >> 24) & 0xFF) < 250:
                return False
    for y in range(0, h, step):
        for x in (0, w - 1):
            px, py = x - x0, y - y0
            if not (0 <= px < iw and 0 <= py < ih):
                return False
            if ((img.pixel(px, py) >> 24) & 0xFF) < 250:
                return False
    return True



class MoveOp:
    """拖动平移图层内容：无选区时移动整层，有选区时只移动选区内的像素。"""

    def __init__(self, doc, layer):
        self.doc = doc
        self.layer = layer
        self.before = QImage(layer.image)
        self.selection_before = doc.selection_state()
        self.sel = self.selection_before[0]
        self.lost = False
        # 画布外的内容一起带着走：拖出去再拖回来，外面那部分还在。
        self.off_before = layer.off
        self.pos_before = QPoint(layer.off_pos)
        self.snapped = False
        self.off = (0.0, 0.0)      # 当前实际偏移（吸附后），画布用它画跟随的选区
        self._prev_off = None      # 上一帧偏移，用于算脏矩形
        if self.sel is None:
            src, pos = layer.ext()
            # ext() 在没有画布外内容时返回的就是图层本身，必须拷贝一份：
            # render() 会先清空图层再画这张图，直接画自己等于什么都没画。
            self.src = QImage(src)
            self.base = (float(pos.x()), float(pos.y()))
        else:
            self.src = layer.image.copy()
            self.base = (0.0, 0.0)
            canvas = self.src.rect()
            self.selection_rect = self.sel.boundingRect().toAlignedRect().intersected(canvas)
            if not self.selection_rect.isEmpty():
                mask = _selection_mask(self.sel, self.selection_rect, not doc.pixel_art)
                self.selected = self.src.copy(self.selection_rect)
                self.remainder = self.src.copy(self.selection_rect)
                _paint_alpha_mask(self.selected, mask, QPainter.CompositionMode_DestinationIn)
                _paint_alpha_mask(self.remainder, mask, QPainter.CompositionMode_DestinationOut)
        # 整块铺满画布的色块：松手时离原位很近就吸回去，免得边上留一条缝
        self.snap = (self.sel is None
                     and _fills_canvas(self.src, self.base, doc.w, doc.h))
        self.mask_op = MoveOp(doc, layer.mask) if layer.mask is not None else None
        if self.mask_op is not None:
            self.mask_op.snap = False

    def _loses_content(self, dx: float, dy: float) -> bool:
        """平移 (dx,dy) 之后有没有内容被推到画布外面（粗采样就够判断）。"""
        im = self.src
        w, h = im.width(), im.height()
        if abs(dx) < 0.5 and abs(dy) < 0.5:
            return False

        def has_pixel(x0, x1, y0, y1):
            x0, y0 = max(0, int(x0)), max(0, int(y0))
            x1, y1 = min(w, int(x1)), min(h, int(y1))
            if x1 <= x0 or y1 <= y0:
                return False
            step = 6
            for yy in range(y0, y1, step):
                for xx in range(x0, x1, step):
                    if (im.pixel(xx, yy) >> 24) & 0xFF:
                        return True
            return False

        if dx > 0 and has_pixel(w - dx, w, 0, h):
            return True
        if dx < 0 and has_pixel(0, -dx, 0, h):
            return True
        if dy > 0 and has_pixel(0, w, h - dy, h):
            return True
        if dy < 0 and has_pixel(0, w, 0, -dy):
            return True
        return False

    def _snap(self, ox: float, oy: float):
        """像素图层按整格移动；铺满画布的内容靠近原位时吸附回正。"""
        if self.doc.pixel_art:
            ox, oy = round(ox), round(oy)
        if not self.snap:
            return ox, oy
        sx, sy = ox, oy
        if abs(ox) <= SNAP_PX:
            sx = 0.0
        if abs(oy) <= SNAP_PX:
            sy = 0.0
        self.snapped = (abs(sx - ox) > 1e-6 or abs(sy - oy) > 1e-6)
        return sx, sy

    def _dirty_rect(self, ox: float, oy: float) -> QRect:
        """这一帧需要重绘的区域：上一帧位置 ∪ 这一帧位置（带外扩留抗锯齿余量）。"""
        prev = getattr(self, "_prev_off", None)
        if self.sel is None:
            r_new = QRectF(ox, oy, self.src.width(), self.src.height())
            px, py = prev or self.base
            r_old = QRectF(px, py, self.src.width(), self.src.height())
        else:
            sr = self.sel.boundingRect()
            r_new = sr.translated(ox, oy)
            r_old = sr.translated(prev[0], prev[1]) if prev else sr
        return r_new.united(r_old).toAlignedRect().adjusted(-2, -2, 2, 2)

    def render(self, dx: float, dy: float, full: bool = False):
        """把内容按 (dx,dy) 重绘到图层。默认只重绘变化区域（拖动才不卡），
        full=True 时整层重绘（落地时用，保证干净无接缝）。返回脏矩形。"""
        img = self.layer.image
        ox, oy = self._snap(self.base[0] + dx, self.base[1] + dy)
        lw, lh = img.width(), img.height()
        dirty = (QRect(0, 0, lw, lh) if full
                 else self._dirty_rect(ox, oy).intersected(QRect(0, 0, lw, lh)))
        self.off = (ox, oy)
        self._prev_off = (ox, oy)
        mask_damage = (self.mask_op.render(ox - self.base[0], oy - self.base[1], full)
                       if self.mask_op is not None else QRect())
        if dirty.isEmpty():
            return mask_damage
        p = QPainter(img)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.setClipRect(dirty)
        if self.sel is None:
            p.fillRect(dirty, Qt.transparent)
            p.drawImage(QPointF(ox, oy), self.src)
        else:
            # 先还原脏区，再从原位置拿走选中的像素。拖回原位时直接用原图，
            # 避免抗锯齿边缘经历一次拆分和重叠。
            p.drawImage(dirty, self.src, dirty)
            if not self.selection_rect.isEmpty() and (abs(ox) > 0.01 or abs(oy) > 0.01):
                origin = self.selection_rect.topLeft()
                p.drawImage(origin, self.remainder)
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)
                p.drawImage(QPointF(origin) + QPointF(ox, oy), self.selected)
        p.end()
        self.layer.touch()
        return dirty.united(mask_damage)

    def finish(self, dx: float, dy: float, *, update_selection=True):
        self.render(dx, dy, full=True)
        ox, oy = self._snap(self.base[0] + dx, self.base[1] + dy)
        w = self.layer.image.width()
        h = self.layer.image.height()
        rect = QRect(0, 0, w, h)
        if self.sel is not None:
            r = self.sel.boundingRect().toAlignedRect().united(
                self.sel.boundingRect().translated(ox, oy).toAlignedRect())
            rect = r.intersected(rect)
            # 选区要跟着内容一起走（PS 就是这样）。不跟着走的话，下一次拖动
            # 抓的是「原来那块空位」，一拖就散成好几块色块。
            if update_selection and (abs(ox) > 0.01 or abs(oy) > 0.01):
                moved = self.sel.translated(ox, oy)
                self.doc.restore_selection((moved, self.doc.layer))
        before = self.before.copy(rect)
        after = self.layer.image.copy(rect)
        self.layer.has_content = True
        # 内容还在画布外：把「完整内容 + 位置」留着，下次移动 / 变换能拿回来
        self.lost = False
        if self.sel is None:
            self.lost = _outside_has_content(self.src, ox, oy, w, h)
            if self.lost:
                self.layer.off = self.src
                self.layer.off_pos = QPoint(int(round(ox)), int(round(oy)))
            else:
                self.layer.drop_off()
        edit = ExtEdit(self.layer, rect, before, after, self.off_before, self.pos_before,
                       self.layer.off, self.layer.off_pos,
                       selection_change=(self.selection_before, self.doc.selection_state())
                       if self.sel is not None and update_selection else None)
        if self.mask_op is None:
            return edit
        mask_edit = self.mask_op.finish(ox - self.base[0], oy - self.base[1], update_selection=False)
        return GroupEdit([edit, mask_edit], "移动图层")


class GroupEdit:
    """把多个 PixelEdit 合成一步撤销（多图层同时移动 / 合并）。"""

    def __init__(self, edits, label: str = "多图层操作"):
        self.edits = [e for e in edits if e is not None]
        self._label = label
        self.region = QRegion()
        for edit in self.edits:
            self.region |= getattr(edit, "region", None) or QRegion(edit.rect)
        self.rect = self.region.boundingRect()

    def label(self):
        return self._label

    def undo(self, doc, *, recompose=True):
        for e in reversed(self.edits):
            e.undo(doc, recompose=False)
        if recompose:
            doc.recompose(self.region)

    def redo(self, doc, *, recompose=True):
        for e in self.edits:
            e.redo(doc, recompose=False)
        if recompose:
            doc.recompose(self.region)


# ---------------------------------------------------------------- 自由变换
class TransformOp:
    """移动、缩放、旋转或四角变形图层像素，并保留选区和画布外内容。"""

    RECT_CORNERS = ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5))

    def __init__(self, doc, layer, *, bounds=None, is_mask=False):
        self.doc = doc
        self.layer = layer
        self.selection_before = doc.selection_state()
        self.sel = self.selection_before[0]
        self.whole_mask = is_mask and self.sel is None
        # 源内容带上「画布外那部分」：缩回去的时候外面还在
        src, pos = layer.ext()
        self.src_img = QImage(src)
        self.src_pos = QPoint(pos)
        if self.sel is not None:
            box = self.sel.boundingRect().toAlignedRect()
        elif bounds is not None:
            box = QRect(bounds)
        elif doc.pixel_art:
            ink = _ink_bounds(src)
            box = ink.translated(pos) if not ink.isEmpty() else QRect(pos.x(), pos.y(), 1, 1)
        else:
            box = QRect(pos.x(), pos.y(), src.width(), src.height())
        if box.width() < 1 or box.height() < 1:
            box = QRect(0, 0, doc.w, doc.h)
        self.src_rect = QRectF(box)
        self.preview_bounds = QRect(box)
        self._mesh_preview = None
        source_box = box.translated(-pos.x(), -pos.y())
        self.content = QImage(src) if source_box == src.rect() else src.copy(source_box)
        self._target_selection = None
        if self.sel is not None:
            mask = _selection_mask(self.sel, box, not doc.pixel_art)
            if doc.pixel_art:
                self._selection_pixels = mask.convertToFormat(QImage.Format_Alpha8)
            _paint_alpha_mask(self.content, mask, QPainter.CompositionMode_DestinationIn)
            self.base = src.copy()
            _paint_alpha_mask(self.base, mask, QPainter.CompositionMode_DestinationOut,
                              box.topLeft() - self.src_pos)
        self.before = QImage(layer.image)
        self.off_before = layer.off
        self.pos_before = QPoint(layer.off_pos)
        # 中心用 QRectF 的浮点中心，不要用 QRect.center()：
        # 后者是整数取整（1920 宽会算成 959 而不是 960），
        # 一进自由变换内容就被整体挪了 1px —— 重置也回不到原样。
        self.center = QPointF(self.src_rect.center())
        self.w = float(box.width())
        self.h = float(box.height())
        self.angle = 0.0
        self.flip_h = False
        self.flip_v = False
        self.corners = self.RECT_CORNERS
        self.mesh = None
        # 每一步调整之前的姿态：自由变换里按 Ctrl+Z 一次退一步，而不是整件事取消
        self.steps = []
        self.redo_steps = []
        self.home = self.state()

    def remember_step(self, state):
        self.steps.append(state)
        self.redo_steps.clear()
        trim_history(self.steps, self.redo_steps, self.doc.undo_limit)

    # -- 状态快照（步进撤回用）--
    def state(self):
        return (QPointF(self.center), self.w, self.h, self.angle,
                self.flip_h, self.flip_v, self.corners, self.mesh)

    def set_state(self, st):
        self.center = QPointF(st[0])
        self.w, self.h = st[1], st[2]
        self.angle = st[3]
        self.flip_h, self.flip_v = st[4], st[5]
        self.corners = st[6]
        self.mesh = st[7]

    # -- 几何 --
    def geometry(self):
        if not self.doc.pixel_art:
            return self.center, self.w, self.h
        w, h = max(1, round(self.w)), max(1, round(self.h))
        center = QPointF(self.center)
        quarter = round(self.angle / 90)
        if abs(self.angle - quarter * 90) < 1e-6:
            hw, hh = (h / 2, w / 2) if quarter % 2 else (w / 2, h / 2)
            center = QPointF(round(center.x() - hw) + hw, round(center.y() - hh) + hh)
        return center, w, h

    def transform(self) -> QTransform:
        if self.distorted:
            return self._quad_transform(self.corners)
        center, w, h = self.geometry()
        t = QTransform()
        t.translate(center.x(), center.y())
        t.rotate(self.angle)
        sx = max(0.01, w) / self.src_rect.width()
        sy = max(0.01, h) / self.src_rect.height()
        t.scale(-sx if self.flip_h else sx, -sy if self.flip_v else sy)
        t.translate(-self.src_rect.center().x(), -self.src_rect.center().y())
        return t

    @property
    def distorted(self):
        return self.corners != self.RECT_CORNERS

    def quad(self, corners=None):
        center, w, h = self.geometry()
        rot = QTransform().translate(center.x(), center.y()).rotate(self.angle)
        return QPolygonF([rot.map(QPointF(x * w, y * h))
                          for x, y in (self.corners if corners is None else corners)])

    def _quad_transform(self, corners):
        rect = self.src_rect
        source = [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]
        if self.flip_h:
            source = [source[i] for i in (1, 0, 3, 2)]
        if self.flip_v:
            source = [source[i] for i in (3, 2, 1, 0)]
        transform = QTransform()
        if QTransform.quadToQuad(QPolygonF(source), self.quad(corners), transform):
            return transform
        return None

    def set_corner(self, index, point):
        if self.doc.pixel_art:
            point = QPointF(point.toPoint())
        center, w, h = self.geometry()
        local = QTransform().rotate(-self.angle).map(point - center)
        corners = list(self.corners)
        corners[index] = (local.x() / w, local.y() / h)
        # A convex, non-degenerate quad keeps the perspective mapping finite.
        for i in range(4):
            a, b, c = corners[i - 2], corners[i - 1], corners[i]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            if cross <= 1e-4:
                return False
        bounds = self.quad(corners).boundingRect().united(QRectF(self.doc.snap()))
        if bounds.width() * bounds.height() > max(4096 ** 2, 2 * self.doc.w * self.doc.h):
            return False
        if self._quad_transform(corners) is None or tuple(corners) == self.corners:
            return False
        if self.mesh is not None and not valid_mesh(self._mesh_local(corners, self.mesh)):
            return False
        self.corners = tuple(corners)
        return True

    def _mesh_local(self, corners, offsets=None):
        transform = QTransform()
        if corners != self.RECT_CORNERS:
            QTransform.quadToQuad(QPolygonF([QPointF(*p) for p in self.RECT_CORNERS]),
                                  QPolygonF([QPointF(*p) for p in corners]), transform)
        base = [transform.map(QPointF(x / MESH_DIVISIONS - .5, y / MESH_DIVISIONS - .5))
                for y in range(MESH_DIVISIONS + 1) for x in range(MESH_DIVISIONS + 1)]
        return [point + QPointF(*offset) for point, offset in zip(base, offsets)] if offsets else base

    def _mesh_to_canvas(self, local):
        center, w, h = self.geometry()
        pose = QTransform().translate(center.x(), center.y()).rotate(self.angle).scale(w, h)
        return [pose.map(p) for p in local]

    def mesh_points(self):
        return self._mesh_to_canvas(self._mesh_local(self.corners, self.mesh))

    def set_mesh_node(self, index, point):
        if self.doc.pixel_art:
            point = QPointF(point.toPoint())
        center, w, h = self.geometry()
        local = QTransform().rotate(-self.angle).map(point - center)
        base = self._mesh_local(self.corners)[index]
        offset = (local.x() / w - base.x(), local.y() / h - base.y())
        offsets = list(self.mesh or ((0., 0.),) * MESH_COUNT)
        if abs(offset[0]) + abs(offset[1]) < 1e-8:
            offset = (0., 0.)
        if offset == offsets[index]:
            return False
        offsets[index] = offset
        nodes = self._mesh_local(self.corners, offsets)
        if not valid_mesh(nodes):
            return False
        bounds = mesh_bounds(self._mesh_to_canvas(nodes)).united(QRectF(self.doc.snap()))
        if bounds.width() * bounds.height() > max(4096 ** 2, 2 * self.doc.w * self.doc.h):
            return False
        self.mesh = tuple(offsets) if any(x or y for x, y in offsets) else None
        return True

    def handles(self):
        quad = self.quad()
        return [point for i in range(4)
                for point in (quad[i], (quad[i] + quad[(i + 1) % 4]) / 2)]

    def target_selection(self, preview=False):
        if self.sel is None:
            return None
        if self.mesh is not None:
            return self._mesh_selection(preview)
        t = self.transform()
        if not self.doc.pixel_art:
            return t.map(self.sel)
        if self._target_selection is not None and self._target_selection[0] == t:
            return self._target_selection[1]

        # 选区用与像素内容相同的最近邻变换，旋转后的轮廓也只沿着完整的格子。
        rect = t.mapRect(self.src_rect).toAlignedRect().intersected(self.doc.snap())
        mask = QImage(rect.size(), QImage.Format_Alpha8)
        if not mask.isNull():
            mask.fill(0)
            painter = QPainter(mask)
            painter.translate(-rect.x(), -rect.y())
            painter.setTransform(t, True)
            painter.drawImage(self.src_rect.topLeft(), self._selection_pixels)
            painter.end()
        path = _path_from_pixel_mask(mask, rect.topLeft())
        self._target_selection = t, path
        return path

    def _mesh_selection(self, preview=False):
        key = (self.state(), preview)
        if self._target_selection is not None and self._target_selection[0] == key:
            return self._target_selection[1]
        points = self.mesh_points()
        if self.doc.pixel_art and not preview:
            src = _selection_mask(self.sel, self.src_rect.toAlignedRect(), False)
            mask, bounds = warp_mesh(src, points, self.doc.snap(), pixel_art=True,
                                     flip_h=self.flip_h, flip_v=self.flip_v)
            path = _path_from_pixel_mask(mask.convertToFormat(QImage.Format_Alpha8), bounds.topLeft())
        else:
            path = QPainterPath()
            path.setFillRule(self.sel.fillRule())
            for polygon in self.sel.toSubpathPolygons():
                result = QPolygonF()
                for a, b in zip(polygon, list(polygon)[1:] + [polygon[0]]):
                    steps = max(1, min(240, math.ceil((b - a).manhattanLength() / (24 if preview else 8))))
                    for i in range(steps):
                        p = a + (b - a) * (i / steps)
                        u = _clamp((p.x() - self.src_rect.x()) / self.src_rect.width())
                        v = _clamp((p.y() - self.src_rect.y()) / self.src_rect.height())
                        result.append(mesh_point(points, 1-u if self.flip_h else u,
                                                 1-v if self.flip_v else v))
                path.addPolygon(result)
                path.closeSubpath()
        self._target_selection = key, path
        return path

    def render(self, extended: bool = False, viewport_scale=None):
        t = self.transform()
        mesh = self.mesh_points() if self.mesh is not None else None
        source_rect = QRectF(self.src_pos, self.src_img.size()) if self.whole_mask and mesh is None else self.src_rect
        outer = mesh_bounds(mesh) if mesh is not None else t.mapRect(source_rect)
        canvas = self.doc.snap()
        destination = outer.toAlignedRect().adjusted(-2, -2, 2, 2)
        damage = canvas if self.sel is None else self.src_rect.toAlignedRect().united(
            self.preview_bounds).united(destination).intersected(canvas)
        fast = mesh is not None and viewport_scale is not None and not extended
        preview_key = (viewport_scale, self.flip_h, self.flip_v)
        if fast and self._mesh_preview is not None and self._mesh_preview[0] == preview_key:
            damage = mesh_damage(self._mesh_preview[1], mesh).intersected(canvas)
            if damage.isEmpty():
                return damage
        # 原位原尺寸直接用原像素，重置不会重采样或重新混合半透明边缘。
        unchanged = (t.isAffine() and abs(t.m11() - 1) < 1e-6 and abs(t.m12()) < 1e-6
                     and abs(t.m21()) < 1e-6 and abs(t.m22() - 1) < 1e-6
                     and abs(t.dx()) < 0.01 and abs(t.dy()) < 0.01)
        if unchanged and mesh is None:
            self.layer.image = QImage(self.before)
            if extended:
                self.layer.off = self.off_before
                self.layer.off_pos = QPoint(self.pos_before)
        else:
            union = canvas
            if extended:
                # 落地时也保存画布外的内容，包括原先留在边缘外的未选像素。
                union = outer.toAlignedRect().united(canvas)
                if self.sel is not None:
                    union = union.united(QRect(self.src_pos, self.base.size()))
                elif self.whole_mask and mesh is not None:
                    union = union.united(QRect(self.src_pos, self.src_img.size()))
            if mesh is not None:
                if union.width() * union.height() > max(4096 ** 2, 2 * self.doc.w * self.doc.h):
                    raise MemoryError("网格变形超出可用画布范围")
                options = dict(pixel_art=self.doc.pixel_art, flip_h=self.flip_h, flip_v=self.flip_v)
                if fast:
                    pixels, bounds = warp_mesh_preview(self.content, mesh, damage, viewport_scale, **options)
                else:
                    pixels, bounds = warp_mesh(self.content, mesh, union if extended else damage, **options)
            if union != canvas:
                target = QImage(union.size(), FORMAT_ARGB)
                if target.isNull():
                    raise MemoryError("无法为变形后的图层分配内存")
            else:
                target = self.layer.image
            p = QPainter(target)
            if not extended and (self.sel is not None or fast):
                p.setClipRect(damage)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(target.rect(), Qt.transparent)
            p.translate(-union.x(), -union.y())
            if self.sel is not None:
                p.drawImage(self.src_pos, self.base)
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            elif self.whole_mask and mesh is not None and source_rect != QRectF(self.src_pos, self.src_img.size()):
                p.save()
                p.setClipRegion(QRegion(QRect(self.src_pos, self.src_img.size())).subtracted(
                    QRegion(self.src_rect.toAlignedRect())), Qt.IntersectClip)
                p.drawImage(self.src_pos, self.src_img)
                p.restore()
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setRenderHint(QPainter.SmoothPixmapTransform, not self.doc.pixel_art)
            p.setRenderHint(QPainter.Antialiasing, not self.doc.pixel_art)
            if mesh is None:
                p.setTransform(t, True)
                p.drawImage(source_rect.topLeft(), self.src_img if self.whole_mask else self.content)
            elif not pixels.isNull():
                p.drawImage(QRectF(bounds), pixels, QRectF(pixels.rect()))
            p.end()
            if union != canvas:
                self.layer.set_ext(target, union.topLeft(), self.doc.w, self.doc.h)
            elif extended:
                self.layer.drop_off()
        self.layer.touch()
        self.layer.has_content = True
        self.preview_bounds = destination.intersected(canvas)
        self._mesh_preview = (preview_key, mesh) if fast else None
        return damage

    def finish(self, *, update_selection=True):
        self.render(extended=True)      # 落地时把画布外那部分也一起留住
        if self.sel is not None and update_selection:
            self.doc.restore_selection((self.target_selection(), self.layer))
        rect = QRect(0, 0, self.layer.image.width(), self.layer.image.height())
        return ExtEdit(self.layer, rect, self.before, QImage(self.layer.image),
                       self.off_before, self.pos_before,
                       self.layer.off, self.layer.off_pos,
                       selection_change=(self.selection_before, self.doc.selection_state())
                       if self.sel is not None and update_selection else None)

    def cancel(self):
        self.layer.image = QImage(self.before)
        self.layer.off = self.off_before
        self.layer.off_pos = QPoint(self.pos_before)
        self.layer.touch()


def layer_transform_bounds(layers):
    bounds = QRect()
    for layer in layers:
        image, origin = layer.ext()
        ink = _ink_bounds(image)
        if not ink.isEmpty():
            bounds = bounds.united(ink.translated(origin))
    return bounds


# ---------------------------------------------------------------- 油漆桶
def flood_fill(doc: Document, sx: int, sy: int, color: QColor,
               tolerance: int = 32, *, layer=None):
    """在活动图层上做容差填充（选区存在时只填选区内部）。返回 PixelEdit 或 None。"""
    layer = doc.layer if layer is None else layer
    if layer is None or doc.is_locked(layer):
        return None
    img = layer.image
    if not (0 <= sx < img.width() and 0 <= sy < img.height()):
        return None

    seed = img.pixelColor(sx, sy)
    before = None            # 算完包围盒再取，只存改动的那一块
    if tolerance <= 0 and seed == color and not doc.has_selection():
        return None

    try:
        import numpy as np
    except Exception:
        np = None

    if np is not None:
        # 用非预乘格式算颜色：预乘后的半透明像素 RGB 被 alpha 缩过，
        # 拿它算「离背景多远」会把边缘像素判轻，白边就是这么留下来的。
        src = img.convertToFormat(QImage.Format_ARGB32)
        arr = _qimage_to_np(src, np, fmt=QImage.Format_ARGB32)
        target = np.array([seed.blue(), seed.green(), seed.red(), seed.alpha()],
                          dtype=np.int16)
        # 逐通道取最大差：比 np.abs(arr - target).max(axis=2) 少一个
        # (h,w,4) 的中间数组（3000×2000 下省 40MB 的分配和拷贝）
        diff = np.abs(arr[..., 0].astype(np.int16) - target[0])
        for _i in range(1, 4):
            np.maximum(diff,
                       np.abs(arr[..., _i].astype(np.int16) - target[_i]),
                       out=diff)
        mask = diff <= tolerance
        graph = _run_graph(mask, np)
        if not mask[sy, sx]:
            return None
        reach = _region_from_runs(graph, sx, sy, mask, np)
        clip = _clip_numpy(doc, np)
        if clip is not None:
            reach &= clip
        ys, xs = np.nonzero(reach)
        if ys.size == 0:
            return None
        # 只有这一块会被改动。后面所有浮点运算都只在这个包围盒里做 ——
        # 整图做的话，3000×2000 要反复搬十几遍近百 MB 的数组，一次填色卡一秒多。
        pad = 3
        y0 = max(0, int(ys.min()) - pad)
        y1 = min(img.height(), int(ys.max()) + pad + 1)
        x0 = max(0, int(xs.min()) - pad)
        x1 = min(img.width(), int(xs.max()) + pad + 1)
        sub = (slice(y0, y1), slice(x0, x1))
        sreach = reach[sub]
        sdiff = diff[sub]
        arr_sub = arr[sub]                 # 视图，直接改 arr
        b, g, r_, a_ = color.blue(), color.green(), color.red(), color.alpha()
        arr_sub[sreach] = (b, g, r_, a_)    # uint8 直接写，不建 float 大数组

        # ---- 消白边（纯绘画软件的重点）--------------------------------
        # 笔迹边缘是抗锯齿的：填充区外侧那 1~3px 既不是背景色（所以容差没选中），
        # 也不是笔迹本身，而是「背景 × 笔迹」的混合。不处理的话，填完永远留一圈
        # 白边 —— PS / PhotoCraft 都有这个通病，这里是把它算掉而不是糊过去：
        #   a = 该像素离背景的距离 / 邻域里最深的墨色离背景的距离   → 覆盖度
        #   结果 = 该像素 + (填充色 - 背景色) × (1 - a)
        # a=1 的纯墨色原样保留，a=0 的纯背景换成填充色，中间自然过渡。
        #
        # 只往「里面」补：笔迹外侧那半圈同样也是抗锯齿像素，把它一起染色就会在
        # 形状外面长出一圈灰边。所以先从画布边缘灌一遍背景区域，落在背景里的
        # 像素一律不动（细笔迹两侧也不会串色）。
        band = _dilate(sreach, 2, np) & ~sreach & (sdiff > tolerance)
        if band.any():
            outside = _flood_from_border(mask, np, graph)
            if outside is not None:
                band &= ~outside[sub]
        if band.any():
            # 只算「边上那一圈」像素：整块包围盒做浮点，大画布要搬近百 MB
            yb, xb = np.nonzero(band)
            hh, ww = sdiff.shape
            d_b = sdiff[yb, xb].astype(np.float32)
            ref = d_b.copy()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dy or dx:
                        ny = np.clip(yb + dy, 0, hh - 1)
                        nx = np.clip(xb + dx, 0, ww - 1)
                        np.maximum(ref, sdiff[ny, nx].astype(np.float32), out=ref)
            cover = np.clip(d_b / np.maximum(ref, 1.0), 0.0, 1.0)
            delta = np.array([b, g, r_, a_], dtype=np.float32) - \
                target.astype(np.float32)
            px = arr_sub[yb, xb].astype(np.float32) + \
                delta[None, :] * (1.0 - cover)[:, None]
            arr_sub[yb, xb] = np.clip(px, 0.0, 255.0).astype(np.uint8)
        r = QRect(x0, y0, x1 - x0, y1 - y0)
        before = img.copy(r)              # 只存这一块：撤销省内存、也快
        patch = np.ascontiguousarray(arr_sub).tobytes()
        pim = QImage(patch, x1 - x0, y1 - y0, (x1 - x0) * 4,
                     QImage.Format_ARGB32).copy()
        p = QPainter(img)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawImage(x0, y0, pim)
        p.end()
    else:
        before = img.copy()
        r = _flood_python(img, sx, sy, seed, tolerance, color,
                          doc.selection if doc.has_selection() else None)

    layer.touch()
    layer.has_content = True
    doc.recompose(r)
    return PixelEdit(layer, r, before, img.copy(r))


def _dilate(m, times: int, np):
    """二值膨胀（4 邻域），用来把填充区往外扩几圈找边缘像素。"""
    out = m
    for _ in range(max(0, int(times))):
        g = out.copy()
        g[1:, :] |= out[:-1, :]
        g[:-1, :] |= out[1:, :]
        g[:, 1:] |= out[:, :-1]
        g[:, :-1] |= out[:, 1:]
        out = g
    return out


def _flood_from_border(mask, np, graph=None):
    """从画布边缘灌一遍「背景区域」，用来判断哪些像素属于笔迹外侧。"""
    h, w = mask.shape
    for y in (0, h - 1):
        idx = np.flatnonzero(mask[y])
        if idx.size:
            return _region_from_runs(graph, int(idx[0]), y, mask, np)
    for x in (0, w - 1):
        idx = np.flatnonzero(mask[:, x])
        if idx.size:
            return _region_from_runs(graph, x, int(idx[0]), mask, np)
    return None


def _shift(a, dy: int, dx: int, np):
    """整体平移（空出来的地方补 0），用来在邻域里取最大值。"""
    out = np.zeros_like(a)
    h, w = a.shape[:2]
    y0, y1 = max(0, dy), min(h, h + dy)
    x0, x1 = max(0, dx), min(w, w + dx)
    out[y0:y1, x0:x1] = a[max(0, -dy): h - max(0, dy),
                          max(0, -dx): w - max(0, dx)]
    return out


def _qimage_to_np(img: QImage, np, fmt=None):
    img = img.convertToFormat(fmt if fmt is not None else FORMAT_ARGB)
    w, h = img.width(), img.height()
    ptr = img.bits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=img.sizeInBytes())
    arr = arr.reshape(h, img.bytesPerLine())[:, : w * 4].reshape(h, w, 4)
    return arr.copy()          # BGRA 顺序


def _np_to_qimage(arr, dst: QImage, np, fmt=None):
    h, w = arr.shape[:2]
    data = np.ascontiguousarray(arr, dtype=np.uint8)
    dst2 = QImage(data.tobytes(), w, h, w * 4,
                  fmt if fmt is not None else FORMAT_ARGB)
    p = QPainter(dst)
    p.setCompositionMode(QPainter.CompositionMode_Source)
    p.drawImage(0, 0, dst2.copy())
    p.end()


def _run_graph(mask, np):
    """把 mask 拆成「行内连续段」并合并相邻行，返回一张可反复查询的连通图。

    一张 mask 上通常要查两次（填充区域 + 画布边缘的背景区域），
    建图这一步只做一次，省掉一半时间。
    """
    h, w = mask.shape
    pad = np.zeros((h, w + 2), dtype=np.int8)
    pad[:, 1:-1] = mask
    d = np.diff(pad, axis=1)
    ys_s, xs_s = np.nonzero(d == 1)
    _ys_e, xs_e = np.nonzero(d == -1)
    n = int(ys_s.size)
    if n == 0:
        return None
    row_start = np.searchsorted(ys_s, np.arange(h), side="left")
    row_end = np.searchsorted(ys_s, np.arange(h), side="right")
    parent = np.arange(n, dtype=np.int64)

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return int(a)

    for y in range(h - 1):
        i, i_end = int(row_start[y]), int(row_end[y])
        j, j_end = int(row_start[y + 1]), int(row_end[y + 1])
        while i < i_end and j < j_end:
            if xs_s[i] < xs_e[j] and xs_s[j] < xs_e[i]:
                ra, rb = find(i), find(j)
                if ra != rb:
                    parent[rb] = ra
            if xs_e[i] <= xs_e[j]:
                i += 1
            else:
                j += 1
    return (ys_s, xs_s, xs_e, row_start, row_end, parent)


def _region_from_runs(g, sx: int, sy: int, mask, np):
    """在连通图上查种子所在的连通块，画回一张和 mask 同尺寸的布尔图。"""
    if g is None:
        return np.zeros_like(mask)
    ys_s, xs_s, xs_e, row_start, row_end, parent = g

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return int(a)

    y0, y1 = int(row_start[sy]), int(row_end[sy])
    if y0 >= y1:
        return np.zeros_like(mask)
    k = y0 + int(np.searchsorted(xs_s[y0:y1], sx, side="right")) - 1
    if k < y0:
        return np.zeros_like(mask)
    root = find(k)
    roots = np.fromiter((find(i) for i in range(ys_s.size)),
                        dtype=np.int64, count=ys_s.size)
    out = np.zeros_like(mask)
    for i in np.nonzero(roots == root)[0]:
        out[ys_s[i], xs_s[i]:xs_e[i]] = True
    return out


def _flood_numpy(mask, sx: int, sy: int):
    """连通区域（4 邻域）：按「行内连续段」建图再做并查集。

    比逐段扫描快一个数量级 —— 一段一行只算一次，合并只发生在相邻两行的
    段之间，Python 里循环的是「段」不是「像素」。
    """
    import numpy as np
    if not mask[sy, sx]:
        return np.zeros_like(mask)
    return _region_from_runs(_run_graph(mask, np), sx, sy, mask, np)


def _clip_numpy(doc, np):
    if not doc.has_selection():
        return None
    path = doc.selection
    w, h = doc.w, doc.h
    br = path.boundingRect().toAlignedRect().intersected(QRect(0, 0, w, h))
    m = np.zeros((h, w), dtype=bool)
    if br.isEmpty():
        return m
    xs = range(br.left(), br.right() + 1)
    for y in range(br.top(), br.bottom() + 1):
        row = m[y]
        fy = y + 0.5
        for x in xs:
            if path.contains(QPointF(x + 0.5, fy)):
                row[x] = True
    return m


def _flood_python(img, sx, sy, seed, tol, color, sel):
    """没有 numpy 时的兜底填充（慢，但结果和 numpy 版一致，同样会消白边）。"""
    from collections import deque
    w, h = img.width(), img.height()
    seen = bytearray(w * h)
    mark = bytearray(w * h)
    dq = deque([(sx, sy)])
    minx, miny, maxx, maxy = sx, sy, sx, sy
    sb, sg, sr, sa = seed.blue(), seed.green(), seed.red(), seed.alpha()

    def dist(c: QColor):
        return max(abs(c.blue() - sb), abs(c.green() - sg),
                   abs(c.red() - sr), abs(c.alpha() - sa))

    p = QPainter(img)
    p.setCompositionMode(QPainter.CompositionMode_Source)
    p.setPen(QPen(color))
    inside = (lambda x, y: True) if sel is None else (lambda x, y: sel.contains(QPointF(x + 0.5, y + 0.5)))
    while dq:
        x, y = dq.popleft()
        if x < 0 or y < 0 or x >= w or y >= h:
            continue
        k = y * w + x
        if seen[k]:
            continue
        seen[k] = 1
        if dist(img.pixelColor(x, y)) > tol or not inside(x, y):
            continue
        p.drawPoint(x, y)
        mark[k] = 1
        minx, maxx = min(minx, x), max(maxx, x)
        miny, maxy = min(miny, y), max(maxy, y)
        dq.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    p.end()
    _feather_py(img, mark, w, h, minx, miny, maxx, maxy,
                sb, sg, sr, sa, color, tol)
    return QRect(minx, miny, maxx - minx + 1, maxy - miny + 1)


def _feather_py(img, mark, w, h, minx, miny, maxx, maxy,
                sb, sg, sr, sa, color, tol, rings: int = 1):
    """兜底路径的消白边：紧贴填充区的那一圈按覆盖度揉进填充色。

    只走一圈是有意的 —— 走多了会跨过细笔迹，把笔迹外侧也染上颜色。
    """
    def dist(c: QColor):
        return max(abs(c.blue() - sb), abs(c.green() - sg),
                   abs(c.red() - sr), abs(c.alpha() - sa))

    x0 = max(0, minx - rings)
    y0 = max(0, miny - rings)
    x1 = min(w - 1, maxx + rings)
    y1 = min(h - 1, maxy + rings)
    for y in range(y0, y1 + 1):
        base = y * w
        for x in range(x0, x1 + 1):
            k = base + x
            if mark[k]:
                continue
            if not ((x > 0 and mark[k - 1]) or (x < w - 1 and mark[k + 1])
                    or (y > 0 and mark[k - w]) or (y < h - 1 and mark[k + w])):
                continue
            c = img.pixelColor(x, y)
            d = dist(c)
            if d <= tol:            # 纯背景：交给填充本身，这里不动
                continue
            ref = 1
            for yy in (y - 1, y, y + 1):
                if not (0 <= yy < h):
                    continue
                for xx in (x - 1, x, x + 1):
                    if 0 <= xx < w:
                        ref = max(ref, dist(img.pixelColor(xx, yy)))
            cover = min(1.0, d / float(max(ref, 1)))
            k2 = 1.0 - cover
            nb = c.blue() + (color.blue() - sb) * k2
            ng = c.green() + (color.green() - sg) * k2
            nr = c.red() + (color.red() - sr) * k2
            na = c.alpha() + (color.alpha() - sa) * k2
            img.setPixelColor(x, y, QColor(
                max(0, min(255, int(round(nr)))),
                max(0, min(255, int(round(ng)))),
                max(0, min(255, int(round(nb)))),
                max(0, min(255, int(round(na))))))


# ---------------------------------------------------------------- 文件
def _layer_snapshot(layers, groups, texts, active, prefix, images):
    manifest = {
        "active": active,
        "groups": {gid: {"name": g.name, "visible": g.visible, "locked": g.locked,
                         "expanded": g.expanded, "opacity": g.opacity}
                   for gid, g in groups.items()},
        "layers": [{"name": l.name, "visible": l.visible, "opacity": l.opacity,
                    "locked": l.locked, "has_content": l.has_content,
                    "blend": l.blend, "group": l.group,
                    "is_bg": bool(getattr(l, "is_bg", False)),
                    "file": f"{prefix}/{i}.png",
                    # 画布外那部分（自由变换 / 移动留下的大图）也一起存，
                    # 否则存盘再打开，缩回去时外面就没了
                    "off": f"{prefix}/{i}_off.png" if l.off is not None else None,
                    "off_x": int(l.off_pos.x()), "off_y": int(l.off_pos.y())}
                   for i, l in enumerate(layers)],
        # 文字是「活」对象，只存参数不存像素
        "texts": [item.to_dict() for item in texts],
    }
    for i, layer in enumerate(layers):
        meta = manifest["layers"][i]
        images.append((meta["file"], QImage(layer.image)))
        if layer.off is not None:
            images.append((meta["off"], QImage(layer.off)))
        if layer.mask is not None:
            mask = layer.mask
            meta["mask"] = f"{prefix}/{i}_mask.png"
            meta["mask_enabled"] = mask.visible
            images.append((meta["mask"], QImage(mask.image)))
            if mask.off is not None:
                meta["mask_off"] = f"{prefix}/{i}_mask_off.png"
                meta["mask_off_x"] = mask.off_pos.x()
                meta["mask_off_y"] = mask.off_pos.y()
                images.append((meta["mask_off"], QImage(mask.off)))
    return manifest


def project_snapshot(doc: Document, *, recovery=False):
    """Capture metadata and share read-only Qt image storage with a writer."""
    images = []
    manifest = _layer_snapshot(doc.layers, doc.groups, doc.texts, doc.active, "layers", images)
    manifest.update(format="photocraft-draw", version=1, width=doc.w, height=doc.h,
                    pixel_art=doc.pixel_art, ppi=doc.ppi)
    if recovery:
        manifest["recovery"] = {"title": doc.title}
    return json.dumps(manifest, ensure_ascii=False), images


def discard_project_history(doc):
    if doc.project_history is not None:
        doc.project_history.discard()
        doc.project_history = None


def save_project(doc: Document, path: str, *, preserve_previous=False):
    path = os.path.abspath(path)
    source = getattr(doc, "legacy_animation_source", None)
    if source is not None and os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(source)):
        raise OSError("这份画布是从旧动画提取的当前帧，请另存为新的文件名。")
    same_path = doc.path is not None and os.path.normcase(doc.path) == os.path.normcase(path)
    keep_old = (preserve_previous and (doc.modified or not same_path)
                and (not same_path or doc.project_history is None))
    version, history = write_project_snapshot(path, project_snapshot(doc), preserve_previous=keep_old)
    if not same_path or not preserve_previous:
        discard_project_history(doc)
    if history is not None:
        doc.project_history = history
    doc.path = path
    doc.file_version = version
    doc.title = os.path.basename(path)
    doc.modified = False


def _read_project_png(data):
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer, b"png")
    size = reader.size()
    # Qt 默认只允许单张图片分配 256 MiB，而 16384²、每像素 4 字节的图层是 1024 MiB。
    # 只在解码当前图层时，按这张图片的实际尺寸临时提高上限。
    limit = QImageReader.allocationLimit()
    memory_mib = (size.width() * size.height() * 4 + (1 << 20) - 1) >> 20
    canvas_cap = (PROJECT_IMAGE_MAX_SIDE ** 2 * 4) >> 20
    bump = size.isValid() and 0 < limit < memory_mib <= canvas_cap
    if bump:
        QImageReader.setAllocationLimit(memory_mib)
    try:
        image = reader.read()
    finally:
        if bump:
            QImageReader.setAllocationLimit(limit)
    if image.isNull():
        raise ValueError(f"无法读取项目图层：{reader.errorString()}")
    image.convertTo(FORMAT_ARGB)
    return image


def _read_layer_snapshot(z, manifest, width, height):
    layers, groups = [], {}
    for meta in manifest["layers"]:
        layer = Layer(meta["name"], width, height,
                      image=_read_project_png(z.read(meta["file"])))
        layer.visible = meta.get("visible", True)
        layer.has_content = bool(meta.get("has_content", True))
        layer.opacity = float(meta.get("opacity", 1.0))
        blend = meta.get("blend", "正常")
        layer.blend = blend if isinstance(blend, str) and blend in BLEND_MODES else "正常"
        layer.group = meta.get("group", "")
        # 老版本没有 is_bg：把最底下那张（或名字还叫「背景」的那张）认成背景层。
        layer.is_bg = bool(meta.get("is_bg", len(layers) == 0))
        layer.locked = bool(meta.get("locked", layer.is_bg and "已锁定" in layer.name))
        off_file = meta.get("off")
        if off_file:
            try:
                layer.off = _read_project_png(z.read(off_file))
                layer.off_pos = QPoint(int(meta.get("off_x", 0)),
                                       int(meta.get("off_y", 0)))
            except KeyError:
                pass
        if meta.get("mask"):
            image = _read_project_png(z.read(meta["mask"]))
            if image.size() != layer.image.size():
                raise ValueError("图层蒙版大小与画布不符")
            mask = Layer("图层蒙版", width, height, image=image)
            mask.visible = bool(meta.get("mask_enabled", True))
            if meta.get("mask_off"):
                mask.off = _read_project_png(z.read(meta["mask_off"]))
                mask.off_pos = QPoint(int(meta.get("mask_off_x", 0)), int(meta.get("mask_off_y", 0)))
            layer.mask = mask
        layers.append(layer)
    for gid, g in (manifest.get("groups") or {}).items():
        grp = LayerGroup(g.get("name", gid))
        grp.visible = g.get("visible", True)
        grp.locked = g.get("locked", False)
        grp.expanded = g.get("expanded", True)
        grp.opacity = float(g.get("opacity", 1.0))
        groups[gid] = grp
    texts = [TextItem.from_dict(d) for d in (manifest.get("texts") or [])]
    if not layers:
        layers = [Layer("背景", width, height, QColor(255, 255, 255, 255))]
        layers[0].is_bg = True
    active = max(0, min(int(manifest.get("active", len(layers) - 1)), len(layers) - 1))
    group_seq = max((int(gid[1:]) for gid in groups if gid.startswith("g") and gid[1:].isdigit()),
                    default=0)
    return dict(layers=layers, groups=groups, texts=texts, active=active, _gseq=group_seq,
                selection=None, selection_layer=None, undo_stack=[], redo_stack=[])


def load_project(path: str) -> Document:
    path = os.path.abspath(path)
    version = file_version(path)
    with zipfile.ZipFile(path, "r") as z:
        manifest = json.loads(z.read("manifest.json").decode("utf-8"))
        doc = Document(manifest["width"], manifest["height"],
                       ppi=int(manifest.get("ppi", 300)),
                       pixel_art=manifest.get("pixel_art", False) is True)
        for key, value in _read_layer_snapshot(z, manifest, doc.w, doc.h).items():
            setattr(doc, key, value)
        animation_source = manifest.get("animation") is not None
    archived = is_history_backup(path)
    doc.title = os.path.basename(path)
    if animation_source:
        doc.legacy_animation_source = path
        doc.imported_from = path
        doc.title = f"{os.path.splitext(doc.title)[0]} - 当前帧"
    elif archived:
        doc.title = f"备份 · {doc.title}"
    else:
        doc.path = path
        doc.file_version = version
    doc.modified = False
    doc.recompose()
    return doc


def open_image_as_document(path: str):
    img = QImage(path)
    if img.isNull():
        return None
    img = img.convertToFormat(FORMAT_ARGB)
    doc = Document(img.width(), img.height())
    doc.layers = []
    base = Layer(os.path.basename(path), img.width(), img.height())
    base.image = img
    base.is_bg = True          # 导入的图片就是这张图的底层，同样钉住
    doc.layers.append(base)
    doc.active = 0
    doc.recompose()
    return doc


def _set_export_resolution(image, doc):
    # 把画布分辨率写进文件（PNG 的 pHYs / JPEG 的 JFIF density）：
    # 不写的话所有看图软件都按 96 DPI 显示，300dpi 的画布导出来就变成 96。
    dpm = int(round(max(1, getattr(doc, "ppi", 300)) / 0.0254))
    image.setDotsPerMeterX(dpm)
    image.setDotsPerMeterY(dpm)


def export_size(doc: Document, percent: int):
    """Size in file pixels, independent of view zoom and screen scaling."""
    return QSize(max(1, (doc.w * percent + 50) // 100),
                 max(1, (doc.h * percent + 50) // 100))


def _save_export(doc, image, path, percent, fmt, quality=-1):
    size = export_size(doc, percent)
    if (image.isNull() or percent <= 0 or max(size.width(), size.height()) > EXPORT_MAX_SIDE
            or (doc.pixel_art and percent % 100)):
        return False
    if size != image.size():
        sampling = Qt.FastTransformation if doc.pixel_art else Qt.SmoothTransformation
        image = image.scaled(size, Qt.IgnoreAspectRatio, sampling)
        if image.isNull():
            return False
    image.setDevicePixelRatio(1)
    if fmt == "JPEG":
        opaque = QImage(size, QImage.Format_RGB32)
        if opaque.isNull():
            return False
        opaque.fill(Qt.white)
        painter = QPainter(opaque)
        painter.drawImage(0, 0, image)
        painter.end()
        image = opaque
    _set_export_resolution(image, doc)
    dest = QSaveFile(path)
    if not dest.open(QIODevice.WriteOnly):
        return False
    if not image.save(dest, fmt, quality):
        dest.cancelWriting()
        return False
    return dest.commit()


def export_layer_png(doc: Document, layer: Layer, path: str, *, percent: int = 100) -> bool:
    """Export one raster layer, preserving its canvas position and transparency."""
    if layer not in doc.layers:
        return False
    _, opacity = doc.layer_state(layer)
    if opacity >= 1:
        image = layer.rendered_image()
    else:
        image = QImage(doc.w, doc.h, FORMAT_ARGB)
        if image.isNull():
            return False
        image.fill(Qt.transparent)
        if opacity > 0:
            painter = QPainter(image)
            painter.setOpacity(opacity)
            painter.drawImage(0, 0, layer.rendered_image())
            painter.end()
    return _save_export(doc, image, path, percent, "PNG")


def export_image(doc: Document, path: str, quality: int = 95, *, percent: int = 100):
    flat = doc.flatten()
    ext = os.path.splitext(path)[1].lower()
    fmt = "JPEG" if ext in (".jpg", ".jpeg") else "PNG"
    return _save_export(doc, flat, path, percent, fmt, quality if fmt == "JPEG" else -1)
