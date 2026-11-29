# -*- coding: utf-8 -*-
"""亚像素笔尖和高分辨率画布缩小显示的回归。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QRegion
from PySide6.QtWidgets import QApplication

from canvas import Canvas
from core import Brush, Document, FORMAT_ARGB, PixelStroke, Stroke

app = QApplication([])
ink = QColor("black")
brush = Brush(size=1, hardness=1, flow=1, opacity=1, pressure_size=False, stabilize=0)

normal = Document(64, 64, QColor(Qt.transparent))
tap = Stroke(normal, normal.layer, brush, ink)
tap.begin(QPointF(16.0, 18.0), 1.0)
tap.end()
covered = {(x, y): normal.layer.image.pixelColor(x, y).alpha()
           for x in range(14, 19) for y in range(16, 21)
           if normal.layer.image.pixelColor(x, y).alpha()}
assert set(covered) == {(15, 17), (15, 18), (16, 17), (16, 18)}, covered
assert all(0 < alpha < 255 for alpha in covered.values())
assert 155 <= sum(covered.values()) <= 235

pixel = Document(64, 64, QColor(Qt.transparent), pixel_art=True)
tap = PixelStroke(pixel, pixel.layer, 1, ink, False, None)
tap.begin(QPointF(16.0, 18.0), 1.0)
tap.end()
assert pixel.layer.image.pixelColor(16, 18).alpha() == 255
assert not any(pixel.layer.image.pixelColor(x, y).alpha()
               for x, y in ((15, 17), (16, 17), (15, 18), (17, 18)))

doc = Document(4097, 1101)
view = Canvas(doc)
view.resize(880, 440)
view.show()
app.processEvents()
view._auto_fit = False
view.zoom, view.ox, view.oy = 0.20, 15.4, 17.8
doc.add_layer("细线")
stroke = Stroke(doc, doc.layer, brush, ink)
stroke.begin(QPointF(24.2, 301.25), 1)
for x in range(30, 4000, 12):
    stroke.move(QPointF(x, 301.25 + x * 0.043), 1)
edit = stroke.end()
doc.recompose(QRegion(edit.rect))
doc.push(edit)

def line_red_values(image):
    return [
        min(image.pixelColor(x, y).red() for y in range(center - 2, center + 3))
        for x in range(30, 792)
        for center in (round(view.oy + view.zoom * 301.25 + (x - view.ox) * 0.043),)
    ]

legacy = QImage(view.size(), FORMAT_ARGB)
legacy.fill(Qt.white)
p = QPainter(legacy)
p.setTransform(view.view_transform())
p.setRenderHint(QPainter.SmoothPixmapTransform)
p.drawImage(0, 0, doc.composite)
p.end()
assert sum(value == 255 for value in line_red_values(legacy)) > 100

sample = view.grab().toImage()
results = line_red_values(sample)
assert max(results) < 251, (min(results), max(results), results.count(255))
assert line_red_values(view.grab(QRect(0, 0, 820, 155)).toImage()) == results
assert doc.undo() is not None
assert min(line_red_values(view.grab().toImage())) == 255
assert doc.redo() is not None
assert line_red_values(view.grab().toImage()) == results
print("OK antialiased 1 px tip, single-pixel pencil, 20% continuous line, repaint, undo and redo",
      flush=True)
