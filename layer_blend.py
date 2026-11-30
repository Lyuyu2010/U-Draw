# -*- coding: utf-8 -*-
"""Blend modes shared by the compositor, project files, and PSD interchange."""

from PySide6.QtGui import QPainter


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
}
PSD_BLEND_NAMES = {key: label for label, (_, key) in BLEND_MODES.items()}


def composition_mode(name):
    return BLEND_MODES.get(name, BLEND_MODES["正常"])[0]


def psd_blend_key(name):
    return BLEND_MODES.get(name, BLEND_MODES["正常"])[1]
