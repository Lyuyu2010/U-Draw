# -*- coding: utf-8 -*-
"""新建画布、像素工具、旋转步长、临时吸管与涂抹的交互回归。"""
import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from core import Document, load_project, save_project
from main_window import MainWindow, NewDocDialog

app = QApplication([])
win = MainWindow()
win.resize(1200, 850)
win.show()
win.activateWindow()
app.processEvents()
canvas = win.canvas

dialog = NewDocDialog(win)
assert dialog.values()[:2] == (1920, 1080)
assert (dialog.w.minimum(), dialog.h.minimum()) == (256, 256)
assert (dialog.w.maximum(), dialog.h.maximum()) == (16384, 16384)
dialog.w.setValue(255)
dialog.h.setValue(16385)
assert dialog.values()[:2] == (256, 16384)
dialog.mode.setCurrentIndex(1)
assert dialog.values()[:2] == (32, 32)
assert (dialog.w.minimum(), dialog.h.minimum()) == (8, 8)
assert (dialog.w.maximum(), dialog.h.maximum()) == (4096, 4096)
dialog.tiles[1].clicked()
assert dialog.values()[:2] == (8, 8)
dialog.h.setValue(4097)
assert dialog.h.value() == 4096
dialog.mode.setCurrentIndex(0)
assert dialog.values()[:2] == (256, 16384)
dialog.close()

def create_pixel_canvas():
    config = QApplication.activeModalWidget()
    assert isinstance(config, NewDocDialog)
    config.mode.setCurrentIndex(1)
    config.w.setValue(16)
    config.h.setValue(16)
    config.bg.setCurrentIndex(1)
    next(button for button in config.findChildren(QPushButton)
         if button.text() == "创建").click()

QTimer.singleShot(0, create_pixel_canvas)
win.new_document()
d = win.doc
assert d.pixel_art and (d.w, d.h) == (16, 16)
assert canvas.zoom >= 8 and "像素画" in win.layer_count.text()
assert canvas.active_brush().size == 1
assert win.preset_bar.isHidden() and win.brush_panel.isHidden()
print("OK dialog presets, both boundaries, and pixel document creation")

def screen(x, y):
    return canvas.doc_to_screen(QPointF(x, y))

def drag(tool, start, end):
    win.rail.select(tool)
    canvas.pointer_down(screen(*start), 0.3)
    if end != start:
        canvas.pointer_move(screen(*end), 0.7)
    canvas.pointer_up()

canvas.color = QColor("#cf2749")
drag("brush", (2.8, 3.8), (8.1, 3.2))
img = d.layer.image
assert all(img.pixelColor(x, 3) == QColor("#cf2749") for x in range(2, 9))
assert img.pixelColor(1, 3).alpha() == 0 and img.pixelColor(2, 4).alpha() == 0
drag("eraser", (4.2, 3.3), (4.2, 3.3))
assert d.layer.image.pixelColor(4, 3).alpha() == 0
win.undo()
assert d.layer.image.pixelColor(4, 3) == QColor("#cf2749")
win.rail.select("brush")
canvas.set_view_angle(35)
drag("brush", (6.7, 9.9), (6.7, 9.9))
assert d.layer.image.pixelColor(6, 9) == QColor("#cf2749")
canvas.set_view_angle(0)
canvas.center()
grab = canvas.grab()
sample = (screen(6.5, 9.5) * grab.devicePixelRatio()).toPoint()
assert grab.toImage().pixelColor(sample) == QColor("#cf2749")
with tempfile.TemporaryDirectory() as scratch:
    project = str(Path(scratch) / "pixel.pcdraw")
    save_project(d, project)
    restored = load_project(project)
    assert restored.pixel_art and restored.layer.image == d.layer.image
print("OK one-pixel stroke, eraser/undo, rotated drawing, and project persistence")

win._set_rotation_step(27)
assert win.options_bar.isAncestorOf(win.rotation_slider)
win.rotation_slider.setValue(27)
assert canvas.view_angle == 27
win.activateWindow()
canvas.setFocus()
app.processEvents()
QTest.keyClick(canvas, Qt.Key_Left, Qt.AltModifier)
assert canvas.view_angle == 0
QTest.keyClick(canvas, Qt.Key_Right, Qt.AltModifier)
assert canvas.view_angle == 27
QTest.keyClick(canvas, Qt.Key_0, Qt.AltModifier)
assert canvas.view_angle == 0
secondary = MainWindow(secondary=True)
assert secondary.canvas.rotation_step == 27
win._set_rotation_step(15)
assert secondary.canvas.rotation_step == 15
secondary._force_close = True
secondary.close()
win.activateWindow()
canvas.setFocus()
app.processEvents()
print("OK visible rotation, configurable keyboard step, and saved preference")

win.rail.select("eraser")
button = win.rail.buttons["eyedropper"]
QTest.mouseClick(button, Qt.LeftButton)
assert win.current_tool == "eyedropper" and not canvas.temporary_eyedropper
win.rail.select("eraser")
QTest.keyClick(canvas, Qt.Key_I)
assert win.current_tool == "eyedropper"
win.rail.select("brush")
canvas.color = QColor("#1c48b0")
QTest.keyPress(canvas, Qt.Key_I)
QTest.qWait(350)
assert canvas.temporary_eyedropper and win.rail.buttons["eyedropper"].isChecked()
canvas.pointer_down(screen(6.5, 9.5), 1)
canvas.pointer_up()
assert canvas.color == QColor("#cf2749")
QTest.keyRelease(canvas, Qt.Key_I)
assert win.current_tool == "brush" and not canvas.temporary_eyedropper
assert win.rail.buttons["brush"].isChecked()
win.rail.select("eraser")
canvas.color = QColor("#1c48b0")
QTest.mousePress(button, Qt.LeftButton)
QTest.qWait(350)
assert canvas.temporary_eyedropper
target = button.mapFromGlobal(canvas.mapToGlobal(screen(6.5, 9.5))).toPoint()
QTest.mouseRelease(button, Qt.LeftButton, pos=target)
assert canvas.color == QColor("#cf2749")
assert win.current_tool == "eraser" and not canvas.temporary_eyedropper
print("OK short and long eyedropper with keyboard and tool button")

def view_box(width, height):
    doc = MainWindow.make_blank_doc(width, height, QColor("transparent"))
    win._add_doc(doc)
    return canvas.doc_rect()

small = view_box(640, 360)
large = view_box(3840, 2160)
assert abs(small.width() - large.width()) < 0.001
assert abs(small.height() - large.height()) < 0.001
canvas.set_zoom(6)
assert canvas._smooth_view()
canvas.set_zoom(100)
assert canvas.zoom == 64
assert not win.preset_bar.isHidden() and not win.brush_panel.isHidden()
print("OK consistent higher-resolution fit and increased zoom limit")

d = Document(260, 160, QColor("transparent"))
layer = d.layer
layer.image.fill(Qt.transparent)
painter = QPainter(layer.image)
painter.fillRect(40, 25, 66, 110, QColor("#e0343a"))
painter.end()
d.recompose()
win._add_doc(d)
canvas.set_zoom(1)
canvas.smudge_brush.size = 55
before = layer.image.copy()
drag("smudge", (98.0, 70.0), (102.0, 70.0))
assert d.undo_stack and layer.image != before
win.undo()
assert layer.image == before
drag("smudge", (84.0, 70.0), (180.0, 70.0))
assert layer.image.pixelColor(122, 70).alpha() > 0
edge = layer.image.pixelColor(122, 70)
assert edge.red() > 180 and edge.blue() < 85
changed = layer.image.copy()
win.undo()
assert layer.image == before
win.redo()
assert layer.image == changed

path = QPainterPath()
path.addRect(QRectF(50, 50, 95, 45))
d.set_selection(path, record=False)
drag("smudge", (85., 75.), (200., 75.))
assert all(layer.image.pixelColor(x, 35) == changed.pixelColor(x, 35) for x in range(50, 200))
print("OK smudge short stroke, transparent-edge color, selection clip, and undo/redo")
win._force_close = True
win.close()
