# -*- coding: utf-8 -*-
"""图层删除按键、触摸板事件和旋转视图的交互回归。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QNativeGestureEvent, QPainter, QPointingDevice, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core import Document
from main_window import MainWindow
from panels import LayerRow

app = QApplication([])
win = MainWindow()
win.resize(1150, 820)
win.show()
win.activateWindow()
app.processEvents()
doc = Document(240, 160, QColor("white"))
layer = doc.add_layer("测试笔迹")
painter = QPainter(layer.image)
painter.fillRect(25, 20, 30, 22, QColor("#d83250"))
painter.end()
layer.touch()
doc.recompose()
win._add_doc(doc)
app.processEvents()

canvas = win.canvas
panel = win.layers_panel
index = doc.active


def row_for(index):
    app.processEvents()
    return next(row for row in panel.findChildren(LayerRow)
                if row.index == index and row.isVisible())


row = row_for(index)
for _ in range(2):
    QTest.mouseClick(row, Qt.LeftButton, pos=QPoint(row.width() - 15, row.height() - 4))
assert panel.selected == {index}
assert panel.hasFocus()
QTest.keyClick(panel, Qt.Key_Delete)
assert layer not in doc.layers
win.undo()
assert layer in doc.layers
QTest.keyClick(panel, Qt.Key_Backspace)
assert layer not in doc.layers
win.undo()
assert layer in doc.layers

row = row_for(index)
row._start_rename()
row.name_edit.setText("abc")
row.name_edit.setCursorPosition(3)
QTest.keyClick(row.name_edit, Qt.Key_Backspace)
assert row.name_edit.text() == "ab" and layer in doc.layers
row.name_edit.setText(layer.name)
QTest.keyClick(row.name_edit, Qt.Key_Return)
canvas.setFocus()
app.processEvents()
print("OK repeated row click, one-key deletion, undo, and rename")

canvas.set_zoom(1.3)
canvas.center()
anchor = QPointF(canvas.width() * .38, canvas.height() * .45)


def at(point):
    return canvas.screen_to_doc(point)


def close(a, b):
    return (a - b).manhattanLength() < 1e-7


def wheel(angles=(0, 0), pixels=(0, 0), mods=Qt.NoModifier, phase=Qt.NoScrollPhase):
    event = QWheelEvent(anchor, canvas.mapToGlobal(anchor), QPoint(*pixels),
                        QPoint(*angles), Qt.NoButton, mods, phase, False)
    QApplication.sendEvent(canvas, event)
    assert event.isAccepted()


def native(kind, value=0, delta=QPointF()):
    event = QNativeGestureEvent(kind, QPointingDevice.primaryPointingDevice(),
                                2, anchor, anchor, canvas.mapToGlobal(anchor),
                                value, delta)
    QApplication.sendEvent(canvas, event)
    assert event.isAccepted()


def offset():
    return QPointF(canvas.ox, canvas.oy)


z0 = canvas.zoom
start = offset()
wheel(pixels=(12, -8), phase=Qt.ScrollUpdate)
assert close(offset() - start, QPointF(12, -8)) and canvas.zoom == z0
start = offset()
wheel(angles=(30, -48))
assert close(offset() - start, QPointF(15, -24)) and canvas.zoom == z0
start = offset()
wheel(angles=(120, 0))
assert close(offset() - start, QPointF(60, 0)) and canvas.zoom == z0
start = offset()
wheel(phase=Qt.ScrollBegin)
assert close(offset(), start) and canvas.zoom == z0

before = at(anchor)
start_size = canvas.active_brush().size
wheel(angles=(0, 120), mods=Qt.ControlModifier)
assert canvas.zoom > z0 and close(at(anchor), before)
assert canvas.active_brush().size == start_size
wheel(angles=(0, 120), mods=Qt.ControlModifier | Qt.AltModifier)
assert canvas.active_brush().size > start_size
z0 = canvas.zoom
wheel(angles=(0, 120))
assert canvas.zoom > z0
z0 = canvas.zoom
win.a_wheel_pan.trigger()
assert canvas.wheel_pan
start = offset()
wheel(angles=(0, 120))
assert close(offset() - start, QPointF(0, 60)) and canvas.zoom == z0
win.a_wheel_pan.trigger()
assert not canvas.wheel_pan
start = offset()
native(Qt.PanNativeGesture, delta=QPointF(12, 8))
assert close(offset() - start, QPointF(12, 8))
before = at(anchor)
native(Qt.ZoomNativeGesture, value=.15)
assert canvas.zoom > z0 and close(at(anchor), before)
native(Qt.RotateNativeGesture, value=25.)
assert canvas.view_angle == 25 and close(at(anchor), before)
print("OK wheel, touchpad scroll, Windows pinch fallback, native gestures")

canvas.set_zoom(1.4)
canvas.center()
before_doc = doc.flatten()
history = len(doc.undo_stack)
modified = doc.modified
pivot = at(canvas.view_center())
QTest.keyClick(canvas, Qt.Key_Right, Qt.AltModifier)
assert canvas.view_angle == 40 and close(at(canvas.view_center()), pivot)
QTest.keyClick(canvas, Qt.Key_Left, Qt.AltModifier)
assert canvas.view_angle == 25
QTest.keyClick(canvas, Qt.Key_0, Qt.AltModifier)
assert canvas.view_angle == 0
for _ in range(6):
    QTest.keyClick(canvas, Qt.Key_Right, Qt.AltModifier)
assert canvas.view_angle == 90 and "90°" in win.zoom_label.text()
# 旋转现在会进撤销栈（但只记「视角」，文档内容和「已修改」都不该变）
view_edits = [e for e in doc.undo_stack[history:] if getattr(e, "kind", "") == "view"]
assert len(view_edits) == 9, len(view_edits)
assert doc.modified == modified and doc.flatten() == before_doc
for _ in range(9):
    win.undo()
# 这 9 步之前的角度是 25°（上面那个手势转出来的），撤完应该回到它
assert canvas.view_angle == 25, canvas.view_angle
screen = canvas.doc_to_screen(QPointF(40, 32))
grab = canvas.grab()
sample = (screen * grab.devicePixelRatio()).toPoint()
assert grab.toImage().pixelColor(sample) == QColor("#d83250")
assert close(at(screen), QPointF(40, 32))

win.rail.select("marquee")
a, b = QPointF(20, 16), QPointF(65, 50)
canvas.pointer_down(canvas.doc_to_screen(a), 1)
canvas.pointer_move(canvas.doc_to_screen(b), 1)
canvas.pointer_up()
assert doc.selection.contains(QPointF(40, 32))
assert not doc.selection.contains(QPointF(90, 80))

# 有选区时，从图层面板删除整层，从画布清除选区内的像素。
canvas.setFocus()
QTest.keyClick(canvas, Qt.Key_Delete)
assert layer in doc.layers and layer.image.pixelColor(40, 32).alpha() == 0
win.undo()
row = row_for(index)
QTest.mouseClick(row, Qt.LeftButton, pos=QPoint(row.width() - 15, row.height() - 4))
QTest.keyClick(panel, Qt.Key_Delete)
assert layer not in doc.layers
win.undo()
assert layer in doc.layers and doc.has_selection()

angle, center = canvas.view_angle, at(canvas.view_center())
win._add_doc(Document(200, 200, QColor("white")))
assert canvas.view_angle == 0
win._switch_doc(win.docs.index(doc))
assert canvas.view_angle == angle and close(at(canvas.view_center()), center)
canvas.set_view_angle(53)
canvas.fit()
assert QRectF(canvas.rect()).contains(canvas.doc_rect())
doc.clear_selection()
win.rail.select("brush")
canvas.brush.kind = "round"
canvas.brush.size = 16
canvas.brush.hardness = 1
canvas.color = QColor("#173c69")
target = QPointF(140.5, 85.5)
canvas.pointer_down(canvas.doc_to_screen(target), 1)
canvas.pointer_up()
assert layer.image.pixelColor(140, 85).alpha() > 0
print("OK rotated rendering, coordinate mapping, clip/delete behavior, and tab view")
win._force_close = True
win.close()
