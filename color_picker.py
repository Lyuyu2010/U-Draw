# -*- coding: utf-8 -*-
"""HSV wheel controls and the editable color-value formats."""

import math
import re

from PySide6.QtCore import QPointF, QRectF, QSize, Signal, Qt
from PySide6.QtGui import QColor, QConicalGradient, QImage, QPainter, QPainterPath, QPen, QPolygonF, QBrush
from PySide6.QtWidgets import QSizePolicy, QWidget

from lazynp import np


PICKER_STYLES = {"square": "方形取色板", "triangle": "色相环与三角取色板", "disc": "HSV 圆盘"}
def format_rgb(color):
    return f"{color.red()}, {color.green()}, {color.blue()}"


def parse_rgb(value):
    value = value.strip()
    wrapped = re.fullmatch(r"rgb\s*\(\s*(.*?)\s*\)", value, re.IGNORECASE)
    if wrapped:
        value = wrapped[1]
    match = re.fullmatch(r"(\d{1,3})[,，\s]+(\d{1,3})[,，\s]+(\d{1,3})", value)
    if match:
        channels = tuple(int(channel) for channel in match.groups())
        if all(channel <= 255 for channel in channels):
            return QColor(*channels)
    return None


class ColorWheel(QWidget):
    changed = Signal(float, float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = "triangle"
        self.h, self.s, self.v = 0., 1., 1.
        self._drag = None
        self._cache = None
        self.setMinimumHeight(56)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("色轮取色")

    def sizeHint(self):
        return QSize(164, 164)

    def set_hsv(self, h, s, v):
        self.h, self.s, self.v = h % 1., s, v
        self.update()

    def _geometry(self):
        return QRectF(self.rect()).center(), max(10, min(self.width(), self.height()) / 2 - 5)

    @staticmethod
    def _marker(painter, point):
        painter.setBrush(Qt.NoBrush)
        for color, width in ((QColor("black"), 3), (QColor("white"), 1.3)):
            painter.setPen(QPen(color, width))
            painter.drawEllipse(point, 4.5, 4.5)

    def _triangle(self, r):
        extent = r * 0.77
        return (QPointF(extent, 0), QPointF(-extent / 2, -extent * math.sqrt(3) / 2),
                QPointF(-extent / 2, extent * math.sqrt(3) / 2))

    def _fill_image(self, radius):
        size = max(2, round(radius * 2))
        key = self.mode, size, round((self.h if self.mode == "triangle" else self.v) * 255)
        if self._cache and self._cache[0] == key:
            return self._cache[1]
        axis = np.arange(size, dtype=np.float32) + .5 - size / 2
        x, y = axis[None, :], axis[:, None]
        if self.mode == "triangle":
            extent = size * .385
            hue = np.clip((x / extent + .5) / 1.5, 0, 1)
            white = np.clip((1 - hue - y / (extent * math.sqrt(3) / 2)) / 2, 0, 1)
            color = QColor.fromHsvF(self.h, 1, 1)
            rgb = np.stack([np.clip(hue * channel + white * 255, 0, 255)
                            for channel in (color.red(), color.green(), color.blue())], axis=2)
        else:
            saturation = np.minimum(np.sqrt(x*x + y*y) / (size / 2), 1)
            hue = (np.arctan2(-y, x) / math.tau) % 1
            rgb = np.stack([(1 - saturation * np.maximum(0, np.minimum(
                np.minimum((offset + hue * 6) % 6, 4 - (offset + hue * 6) % 6), 1)))
                * self.v * 255 for offset in (5, 3, 1)], axis=2)
        rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
        image = QImage(rgb.data, size, size, size * 3, QImage.Format_RGB888).copy()
        self._cache = key, image
        return image

    def paintEvent(self, event):
        center, radius = self._geometry()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(center)
        dest = QRectF(-radius, -radius, 2 * radius, 2 * radius)
        if self.mode == "triangle":
            gradient = QConicalGradient(QPointF(), 0)
            for i in range(7):
                gradient.setColorAt(i / 6, QColor.fromHsvF((i % 6) / 6, 1, 1))
            painter.setPen(QPen(QBrush(gradient), 12))
            painter.setBrush(Qt.NoBrush)
            ring = radius - 6
            painter.drawEllipse(QPointF(), ring, ring)
            a = self.h * math.tau
            self._marker(painter, QPointF(math.cos(a) * ring, -math.sin(a) * ring))
            shape = QPainterPath()
            shape.addPolygon(QPolygonF(self._triangle(radius)))
            full, white, black = self._triangle(radius)
            dot = full * (self.s * self.v) + white * ((1 - self.s) * self.v) + black * (1 - self.v)
        else:
            shape = QPainterPath()
            shape.addEllipse(dest)
            a = self.h * math.tau
            dot = QPointF(math.cos(a), -math.sin(a)) * self.s * radius
        painter.save()
        painter.setClipPath(shape)
        painter.drawImage(dest, self._fill_image(radius))
        painter.restore()
        self._marker(painter, dot)
        painter.end()

    def _pick(self, point):
        center, radius = self._geometry()
        p = point - center
        if self._drag in ("hue", "disc"):
            length = math.hypot(p.x(), p.y())
            if length > 1e-6:
                self.h = (math.atan2(-p.y(), p.x()) / math.tau) % 1
            if self._drag == "disc":
                self.s = min(1, length / radius)
        else:
            a, b, c = self._triangle(radius)
            shape = QPolygonF([a, b, c])
            if not shape.containsPoint(p, Qt.WindingFill):
                candidates = []
                for first, second in ((a, b), (b, c), (c, a)):
                    edge = second - first
                    t = QPointF.dotProduct(p - first, edge) / QPointF.dotProduct(edge, edge)
                    candidates.append(first + edge * max(0, min(1, t)))
                p = min(candidates, key=lambda q: QPointF.dotProduct(q - p, q - p))
            hue = max(0., min(1., (p.x() - b.x()) / (a.x() - b.x())))
            white = max(0., (1 - hue - p.y() / c.y()) / 2)
            self.v = min(1., hue + white)
            self.s = min(1., hue / self.v) if self.v > 1e-6 else self.s
        self.changed.emit(self.h, self.s, self.v)
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        center, radius = self._geometry()
        offset = event.position() - center
        length = math.hypot(offset.x(), offset.y())
        if length > radius + 2:
            return
        self._drag = "disc" if self.mode == "disc" else ("hue" if length >= radius - 16 else "triangle")
        self._pick(event.position())

    def mouseMoveEvent(self, event):
        if self._drag and event.buttons() & Qt.LeftButton:
            self._pick(event.position())

    def mouseReleaseEvent(self, event):
        self._drag = None
