# -*- coding: utf-8 -*-
"""Local sharpening and liquify strokes with sparse, reversible edits."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QRegion

from core import StrokeSnapshot, TiledStrokeEdit
from deform import ARGB, image_pixels, sample_pixels
from filters import _box
from lazynp import np


LIQUIFY_MODES = {"push": "推移", "expand": "膨胀", "pinch": "收缩",
                 "clockwise": "顺时针旋转", "counterclockwise": "逆时针旋转"}
RETOUCH_TOOLS = ("smudge", "sharpen", "liquify")


class RetouchStroke:
    label = "修整"
    changed_region = None

    def __init__(self, doc, layer, size, strength):
        self.doc, self.layer = doc, layer
        self.selection = doc.selection_state()[0]
        self.area = layer.image.rect()
        if self.selection is not None:
            self.area = self.area.intersected(self.selection.boundingRect().toAlignedRect())
        self.before = StrokeSnapshot(layer.image.rect())
        self.dirty = QRegion()
        self.size = max(4, min(600, size))
        self.strength = strength
        self.anchor = None

    def press(self, point, pressure=1.0):
        self.anchor = QPointF(point)
        return self._dab(point, QPointF(), pressure)

    def move(self, point, pressure=1.0):
        if self.anchor is None:
            return QRegion()
        offset = point - self.anchor
        distance = math.hypot(offset.x(), offset.y())
        if distance < .1:
            return QRegion()
        steps = max(1, min(36, math.ceil(distance / max(2, self.size * .16))))
        increment = offset / steps
        damage = QRegion()
        for index in range(1, steps + 1):
            damage |= self._dab(self.anchor + increment * index, increment, pressure)
        self.anchor = QPointF(point)
        return damage

    def _dab(self, point, delta, pressure):
        radius = self.size / 2
        area = QRectF(point.x() - radius, point.y() - radius, self.size, self.size).toAlignedRect()
        area = area.intersected(self.area)
        if area.isEmpty() or self.strength == 0:
            return QRegion()
        x = np.arange(area.left(), area.right() + 1, dtype=np.float32)[None, :] + .5
        y = np.arange(area.top(), area.bottom() + 1, dtype=np.float32)[:, None] + .5
        dx, dy = x - point.x(), y - point.y()
        falloff = np.maximum(0, 1 - (dx*dx + dy*dy) / (radius*radius)) ** 2
        weight = falloff * (self.strength / 100) * (.28 + .72 * max(0, min(1, pressure)))
        pixels = image_pixels(self.layer.image)
        current = pixels[area.top():area.bottom()+1, area.left():area.right()+1]
        out = self._pixels(area, pixels, current, x, y, dx, dy, radius, delta, weight)
        if out is None or np.array_equal(out, current):
            return QRegion()
        out = np.ascontiguousarray(out)
        self.before.capture(self.layer.image, area)
        patch = QImage(out.data, area.width(), area.height(), area.width()*4, ARGB)
        # Release NumPy views before QPainter can detach or write the layer buffer.
        del pixels, current
        painter = QPainter(self.layer.image)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        if self.selection is not None:
            painter.setClipPath(self.selection)
        painter.drawImage(area.topLeft(), patch)
        painter.end()
        self.layer.touch()
        damage = QRegion(area)
        self.dirty |= damage
        return damage

    def cancel(self):
        if not self.dirty.isEmpty():
            painter = QPainter(self.layer.image)
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            for rect in self.dirty:
                self.before.draw(painter, rect)
            painter.end()
            self.layer.touch()
        return self.dirty

    def end(self):
        if self.dirty.isEmpty():
            return None
        return TiledStrokeEdit(self.layer, self.before, self.label)


class LiquifyStroke(RetouchStroke):
    label = "液化"

    def __init__(self, doc, layer, size, strength, mode):
        super().__init__(doc, layer, size, strength)
        self.mode = mode

    def press(self, point, pressure=1.0):
        if self.mode == "push":
            self.anchor = QPointF(point)
            return QRegion()
        return super().press(point, pressure)

    def _pixels(self, area, pixels, current, x, y, dx, dy, radius, delta, weight):
        if self.mode == "push":
            span = math.hypot(delta.x(), delta.y())
            gain = min(1, radius * .38 / max(.01, span))
            x, y = x - weight*delta.x()*gain, y - weight*delta.y()*gain
        elif self.mode in ("expand", "pinch"):
            push = .48 if self.mode == "expand" else -.48
            x, y = x - weight*dx*push, y - weight*dy*push
        else:
            angle = weight * (-.48 if self.mode == "clockwise" else .48)
            cosine, sine = np.cos(angle), np.sin(angle)
            x = x + dx * (cosine - 1) - dy * sine
            y = y + dx * sine + dy * (cosine - 1)
        return sample_pixels(pixels, x, y, self.doc.pixel_art)


class SharpenStroke(RetouchStroke):
    label = "锐化"

    def __init__(self, doc, layer, size, strength, filter_radius, protect=True):
        super().__init__(doc, layer, size, strength)
        self.filter_radius = filter_radius
        self.protect = protect

    def _pixels(self, area, pixels, current, x, y, dx, dy, radius, delta, weight):
        r = self.filter_radius
        context = area.adjusted(-r, -r, r, r).intersected(self.layer.image.rect())
        base = self.before.copy(self.layer.image, context)
        crop = area.translated(-context.topLeft())
        rows = np.s_[crop.top():crop.bottom()+1, crop.left():crop.right()+1]
        pixels = image_pixels(base).astype(np.float32)
        original = pixels[rows]
        neighbor = _box(pixels, r)[rows]
        alpha = original[..., 3:4]
        soft_alpha = neighbor[..., 3:4]
        color = original[..., :3] / np.maximum(alpha, .01)
        soft_color = neighbor[..., :3] / np.maximum(soft_alpha, .01)
        gain = 2.3 * weight[..., None]
        if self.protect:
            gain = gain / (1 + 2 * np.abs(color - soft_color))
        crisp_color = np.clip(color + (color - soft_color) * gain, 0, 1)
        crisp_alpha = np.clip(alpha + (alpha - soft_alpha) * gain.max(axis=2, keepdims=True), 0, 255)
        result = np.concatenate((crisp_color * crisp_alpha, crisp_alpha), axis=2)
        stronger = np.max(np.abs(result - original), axis=2) > np.max(np.abs(current - original), axis=2)
        return np.where(stronger[..., None], np.rint(result), current).astype(np.uint8)
