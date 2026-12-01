# -*- coding: utf-8 -*-
"""Blend modes shared by the compositor, project files, and PSD interchange."""

from PySide6.QtCore import QRect
from PySide6.QtGui import QPainter
from layer_mask import masked_patch
from lazynp import np


BLEND_MODES = {
    "正常": (QPainter.CompositionMode_SourceOver, b"norm"),
    "正片叠底": (QPainter.CompositionMode_Multiply, b"mul "),
    "滤色": (QPainter.CompositionMode_Screen, b"scrn"),
    "叠加": (QPainter.CompositionMode_Overlay, b"over"),
    "柔光": (QPainter.CompositionMode_SoftLight, b"sLit"),
    "强光": (QPainter.CompositionMode_HardLight, b"hLit"),
    "变暗": (QPainter.CompositionMode_Darken, b"dark"),
    "变亮": (QPainter.CompositionMode_Lighten, b"lite"),
    "颜色减淡": (QPainter.CompositionMode_ColorDodge, b"div "),
    "颜色加深": (QPainter.CompositionMode_ColorBurn, b"idiv"),
    "差值": (QPainter.CompositionMode_Difference, b"diff"),
    "排除": (QPainter.CompositionMode_Exclusion, b"smud"),
    "色相": ("hue", b"hue "),
    "线性加深": ("linear_burn", b"lbrn"),
    "添加": ("linear_dodge", b"lddg"),
}
BLEND_CHOICES = ("正常", "覆盖", "颜色加深", "滤色", "色相", "线性加深", "柔光",
                 "颜色减淡", "正片叠底", "添加")
PSD_BLEND_NAMES = {key: label for label, (_, key) in BLEND_MODES.items()}
BLEND_MODES["覆盖"] = BLEND_MODES["叠加"]


def _hue(backdrop, source):
    """SetLum(SetSat(Cs, Sat(Cb)), Lum(Cb)) in BGR channel order."""
    low = source.min(axis=2, keepdims=True)
    span = source.max(axis=2, keepdims=True) - low
    saturation = backdrop.max(axis=2, keepdims=True) - backdrop.min(axis=2, keepdims=True)
    shifted = (source - low) * (saturation / np.maximum(span, 1e-6))
    weights = np.array([.11, .59, .30], dtype=np.float32)
    lum = (backdrop * weights).sum(axis=2, keepdims=True)
    shifted += lum - (shifted * weights).sum(axis=2, keepdims=True)
    lo = shifted.min(axis=2, keepdims=True)
    hi = shifted.max(axis=2, keepdims=True)
    delta = shifted - lum
    delta *= np.where(lo < 0, lum / np.maximum(lum - lo, 1e-6), 1)
    delta *= np.where(hi > 1, (1 - lum) / np.maximum(hi - lum, 1e-6), 1)
    return np.clip(lum + delta, 0, 1)


def blend_patch(backdrop, source, opacity, mode):
    """Blend a bounded premultiplied patch with layer opacity and source-over alpha."""
    width, height = source.width(), source.height()
    dst = np.frombuffer(backdrop.bits(), dtype=np.uint8).reshape(height, backdrop.bytesPerLine())
    src = np.frombuffer(source.constBits(), dtype=np.uint8).reshape(height, source.bytesPerLine())
    dst = dst[:, :width * 4].reshape(height, width, 4)
    src = src[:, :width * 4].reshape(height, width, 4)
    ab, at = dst[..., 3:4].astype(np.float32), src[..., 3:4].astype(np.float32)
    cb = dst[..., :3].astype(np.float32) / np.maximum(ab, 1)
    cs = src[..., :3].astype(np.float32) / np.maximum(at, 1)
    if mode == "hue":
        color = _hue(cb, cs)
    elif mode == "linear_burn":
        color = np.maximum(0, cb + cs - 1)
    else:
        color = np.minimum(1, cb + cs)
    ab /= 255
    at *= opacity / 255
    dst[..., :3] = np.rint(255 * (cb * ab * (1 - at) + cs * at * (1 - ab) + color * ab * at))
    dst[..., 3:4] = np.rint(255 * (at + ab * (1 - at)))
    return backdrop


def draw_layer(target, source, opacity, mode, rect=None, clip=None, mask=None):
    rect = target.rect() if rect is None else rect
    custom = isinstance(mode, str)
    if not custom and mask is None:
        painter = QPainter(target)
        if clip is not None:
            painter.setClipRegion(clip)
        painter.setOpacity(opacity)
        painter.setCompositionMode(mode)
        painter.drawImage(rect, source, rect)
        painter.end()
        return
    for y in range(rect.y(), rect.bottom() + 1, 384):
        for x in range(rect.x(), rect.right() + 1, 384):
            tile = rect.intersected(QRect(x, y, 384, 384))
            if clip is not None and not clip.intersects(tile):
                continue
            patch = masked_patch(source, mask, tile)
            if custom:
                alpha = np.frombuffer(patch.constBits(), dtype=np.uint8)[3::4]
                if not alpha.any():
                    continue
                patch = blend_patch(target.copy(tile), patch, opacity, mode)
            painter = QPainter(target)
            if clip is not None:
                painter.setClipRegion(clip)
            painter.setCompositionMode(QPainter.CompositionMode_Source if custom else mode)
            painter.setOpacity(1 if custom else opacity)
            painter.drawImage(tile.topLeft(), patch)
            painter.end()


def composition_mode(name):
    return BLEND_MODES.get(name, BLEND_MODES["正常"])[0]


def psd_blend_key(name):
    return BLEND_MODES.get(name, BLEND_MODES["正常"])[1]
