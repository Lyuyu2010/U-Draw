# -*- coding: utf-8 -*-
"""画布旋转、像素画工作区和线稿滤镜回归。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QSpinBox, QToolButton

import filters
from core import Document
from main_window import MainWindow

app = QApplication([])
window = MainWindow()
window.resize(1150, 830)
window.show()
window.activateWindow()
app.processEvents()
canvas = window.canvas
original = window.doc
window.rail.select("smudge")
original_panels = window.canvas_split.sizes()
doc = Document(24, 24, QColor("transparent"), pixel_art=True)
window._add_doc(doc)
app.processEvents()
assert window.current_tool == "brush" and canvas.tool == "brush"
assert window.preset_bar.isHidden() and window.brush_panel.isHidden()
assert window.rail.buttons["text"].isHidden() and window.rail.buttons["smudge"].isHidden()
for key in (Qt.Key_S, Qt.Key_T):
    QTest.keyClick(canvas, key)
    assert window.current_tool == "brush"
assert window.canvas_split.sizes()[1] == 0
assert window.rotation_slider.isVisible() and window.options_bar.isAncestorOf(window.rotation_slider)
assert not window.rotation_bar.findChildren(QToolButton)
assert not window.rotation_bar.findChildren(QSpinBox)
slider = window.rotation_slider
QTest.mousePress(slider, Qt.LeftButton, pos=QPoint(slider.width() // 2, slider.height() // 2))
QTest.mouseMove(slider, QPoint(slider.width() * 2 // 3, slider.height() // 2))
QTest.mouseRelease(slider, Qt.LeftButton, pos=QPoint(slider.width() * 2 // 3, slider.height() // 2))
assert 30 < canvas.view_angle < 90 and "°" in slider.toolTip()
window.reset_canvas_rotation()
def accept_step():
    dialog = QApplication.activeModalWidget()
    assert dialog.windowTitle() == "旋转步长设置"
    dialog.findChild(QSpinBox).setValue(27)
    next(button for button in dialog.findChildren(QPushButton) if button.text() == "确定").click()

QTimer.singleShot(0, accept_step)
next(action for action in window.menus[4].actions() if "旋转步长设置" in action.text()).trigger()
assert window.canvas.rotation_step == 27
window.activateWindow()
canvas.setFocus()
app.processEvents()
QTest.keyClick(canvas, Qt.Key_Right, Qt.AltModifier)
assert canvas.view_angle == 27.0 and slider.value() == 27
pos = canvas.view_center()
event = QWheelEvent(pos, canvas.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                    Qt.NoButton, Qt.AltModifier, Qt.NoScrollPhase, False)
QApplication.sendEvent(canvas, event)
assert canvas.view_angle == 54.0 and slider.value() == 54
QTest.keyClick(canvas, Qt.Key_0, Qt.AltModifier)
assert slider.value() == 0
window._switch_doc(window.docs.index(original))
app.processEvents()
assert not window.preset_bar.isHidden() and window.inspector_tabs.isTabVisible(
    window.inspector_pages.indexOf(window.brush_panel))
assert not window.rail.buttons["smudge"].isHidden() and window.current_tool == "smudge"
assert abs(window.canvas_split.sizes()[1] - original_panels[1]) <= 3
window._switch_doc(window.docs.index(doc))
print("OK drag rotation, Alt+wheel, one step setting, and per-mode panels")

layer = doc.layer
assert not canvas.begin_transform()
layer.image.setPixelColor(9, 8, QColor("red"))
doc.recompose()
assert canvas.begin_transform()
tf = canvas._tf
assert tf.src_rect.size().toSize().width() == 1
assert canvas._tf_hit(canvas.doc_to_screen(tf.geometry()[0]))[0] == "move"
canvas.tf_set_scale(200)
preview = layer.image.copy()
assert sum(preview.pixelColor(x, y).alpha() == 255 for x in range(24) for y in range(24)) == 4
assert {preview.pixelColor(x, y).alpha() for x in range(24) for y in range(24)} == {0, 255}
canvas.commit_transform()
assert layer.image == preview
window.undo()
assert layer.image.pixelColor(9, 8) == QColor("red") and layer.image != preview
window.redo()
assert layer.image == preview
layer.image.fill(Qt.transparent)
layer.image.setPixelColor(8, 9, QColor("red"))
layer.image.setPixelColor(9, 9, QColor("blue"))
doc.recompose()
selection = QPainterPath()
selection.addRect(QRectF(7, 8, 4, 3))
doc.set_selection(selection, record=False)
assert canvas.begin_transform()
canvas.tf_set_angle(90)
preview = layer.image.copy()
canvas.commit_transform()
points = {(x, y) for y in range(24) for x in range(24) if layer.image.pixelColor(x, y).alpha()}
assert layer.image == preview and len(points) == 2 and len({x for x, y in points}) == 1
assert all(doc.selection.contains(QPointF(x+.5, y+.5)) for x, y in points)
window.undo()
assert doc.selection == selection and layer.image.pixelColor(8,9) == QColor("red")
doc.clear_selection()
print("OK transform tight bounds, move hit-test, hard-edged scale, round-trip, and selection")

def shape(tool, start, end, fill=False):
    global layer
    layer.image.fill(Qt.transparent)
    doc.recompose()
    window.rail.select(tool)
    canvas.shape_fill = fill
    canvas.pixel_shape_width = 1
    canvas.color = QColor("#ef203c")
    canvas.pointer_down(canvas.doc_to_screen(QPointF(*start)), 1.0)
    canvas.pointer_move(canvas.doc_to_screen(QPointF(*end)), 1.0)
    box, preview = canvas._pixel_shape()
    canvas.pointer_up()
    assert layer.image.copy(box) == preview
    return {(x, y) for y in range(24) for x in range(24)
            if layer.image.pixelColor(x, y).alpha()}

rectangle = shape("rect", (3.8, 4.8), (7.7, 8.7))
assert rectangle == {(x, y) for x in range(3, 8) for y in range(4, 9)
                     if x in (3, 7) or y in (4, 8)}
filled = shape("rect", (7.7, 8.7), (3.8, 4.8), True)
assert len(filled) == 25 and (5, 6) in filled
ellipse = shape("ellipse_shape", (2.8, 2.8), (8.2, 8.2))
assert (5, 2) in ellipse and (2, 5) in ellipse and (2, 2) not in ellipse and (5, 5) not in ellipse
canvas.set_view_angle(37)
line = shape("line", (3.8, 4.8), (7.7, 8.7))
assert line == {(x, x + 1) for x in range(3, 8)}
line = shape("line", (4.8, 6.2), (4.8, 6.2))
assert line == {(4, 6)}
print("OK pixel-aligned shape previews and commits for rectangle, ellipse, and line")


# 选区预览、图层实际像素和后续移动必须以同一套格子为准。
doc.clear_selection()
layer.image.fill(QColor("#294869"))
doc.recompose()
canvas.set_view_angle(32)

def select_cells(tool, points, mods=Qt.NoModifier):
    window.rail.select(tool)
    canvas.pointer_down(canvas.doc_to_screen(QPointF(*points[0])), 1, Qt.LeftButton, mods)
    for point in points[1:]:
        canvas.pointer_move(canvas.doc_to_screen(QPointF(*point)), 1)
    preview = canvas._pixel_selection_preview()
    canvas.pointer_up()
    assert preview == doc.selection
    return preview

def cells_of(path):
    return {(x, y) for y in range(doc.h) for x in range(doc.w)
            if path.contains(QPointF(x+.5, y+.5))}

def uses_full_cells(path, cells):
    for index in range(path.elementCount()):
        point = path.elementAt(index)
        assert point.x == round(point.x) and point.y == round(point.y)
    for y in range(doc.h):
        for x in range(doc.w):
            for fx, fy in ((.05, .05), (.95, .05), (.05, .95), (.95, .95)):
                assert path.contains(QPointF(x+fx, y+fy)) == ((x, y) in cells)

rect = select_cells("marquee", ((3.85, 4.6), (7.18, 8.15)))
base_cells = {(x, y) for x in range(3, 8) for y in range(4, 9)}
assert cells_of(rect) == base_cells
uses_full_cells(rect, base_cells)
plus = select_cells("marquee", ((8.9, 5.7),), Qt.ShiftModifier)
assert cells_of(plus) == base_cells | {(8,5)}
minus = select_cells("marquee", ((4.9, 6.2),), Qt.AltModifier)
assert cells_of(minus) == (base_cells | {(8,5)}) - {(4,6)}
uses_full_cells(minus, cells_of(minus))
oval = select_cells("ellipse", ((4.18, 3.72), (11.84, 11.65)))
oval_cells = cells_of(oval)
assert (4,3) not in oval_cells and (8,7) in oval_cells
uses_full_cells(oval, oval_cells)
lasso = select_cells("lasso", ((1.8, 1.9), (11.4, 4.8), (5.1, 10.4)))
lasso_cells = cells_of(lasso)
assert (5,6) in lasso_cells and (9,8) not in lasso_cells
uses_full_cells(lasso, lasso_cells)
part, origin = doc.extract_selection_pixels(layer)
assert lasso_cells == {(x + origin.x(), y + origin.y())
                       for y in range(part.height()) for x in range(part.width())
                       if part.pixelColor(x, y).alpha()}
assert all(part.pixelColor(x, y).alpha() in (0, 255)
           for y in range(part.height()) for x in range(part.width()))
edit = doc.clear_area()
assert {(x, y) for y in range(doc.h) for x in range(doc.w)
        if not layer.image.pixelColor(x, y).alpha()} == lasso_cells
edit.undo(doc)
assert layer.image.pixelColor(5, 6).alpha() == 255

# 复制和移动经过小数坐标时，选区轮廓仍与整格内容同向移动。
window.copy_selection()
p0 = canvas.doc_to_screen(QPointF(origin.x()+2.2, origin.y()+2.6))
p1 = canvas.doc_to_screen(QPointF(origin.x()+6.64, origin.y()+4.34))
canvas.pointer_down(p0, 1)
canvas.pointer_move(p1, 1)
canvas.pointer_up()
assert cells_of(doc.selection) == {(x+4, y+2) for x,y in lasso_cells}
canvas.cancel_float()
assert doc.selection == lasso
window.rail.select("move")
canvas.pointer_down(p0, 1)
canvas.pointer_move(p1, 1)
canvas.pointer_up()
assert cells_of(doc.selection) == {(x+4, y+2) for x,y in lasso_cells}
window.undo()
assert doc.selection == lasso

# 旋转不规则选区时，最近邻变换后的像素也要对应台阶轮廓。
layer.image.fill(Qt.transparent)
painter = QPainter(layer.image)
painter.fillPath(lasso, QColor("red"))
painter.end()
doc.recompose()
assert canvas.begin_transform()
canvas.tf_set_angle(41)
tf = canvas._tf
outline = tf.target_selection()
expected = {(x,y) for y in range(doc.h) for x in range(doc.w)
            if layer.image.pixelColor(x, y).alpha()}
assert expected and cells_of(outline) == expected
uses_full_cells(outline, expected)
canvas.commit_transform()
assert doc.selection == outline
window.undo()
assert doc.selection == lasso
print("OK pixel-cell rectangle, ellipse, lasso, add/subtract, extract, move and rotate")

source = QImage(1040, 80, QImage.Format_ARGB32_Premultiplied)
source.fill(QColor("white"))
p = QPainter(source)
p.fillRect(14, 8, 1, 20, QColor("#222222"))
p.fillRect(31, 8, 1, 20, QColor("#dedede"))
p.fillRect(50, 8, 20, 20, QColor(170, 0, 0))
p.fillRect(70, 8, 20, 20, QColor(0, 87, 0))
p.fillRect(510, 40, 1, 20, QColor("#aaa"))
p.fillRect(514, 40, 1, 20, QColor("#aaa"))
p.end()
soft = filters.line_art(source, 10)
hard = filters.line_art(source, 100)
assert hard.pixelColor(14, 16).value() < 30
assert hard.pixelColor(31, 16).value() < soft.pixelColor(31, 16).value() - 10
assert hard.pixelColor(0, 40) == QColor("white")
assert hard.pixelColor(69, 16).value() < 160
assert hard.pixelColor(510, 48) == hard.pixelColor(514, 48)
transparent = QImage(32, 32, QImage.Format_ARGB32_Premultiplied)
transparent.fill(Qt.transparent)
p = QPainter(transparent)
p.fillRect(8, 8, 16, 16, QColor("white"))
p.end()
ink = filters.line_art(transparent)
assert ink.pixelColor(8, 16).alpha() > 80 and ink.pixelColor(8, 16).value() == 0
assert ink.pixelColor(0, 0).alpha() == 0 and ink.pixelColor(16, 16).alpha() == 0

demo = Document(source.width(), source.height(), QColor("white"))
layer = demo.add_layer()
layer.image = source
demo.recompose()
window._add_doc(demo)
menu = next(action for action in window.menus[5].actions() if action.text() == "线稿")
selection = QPainterPath()
selection.addRect(QRectF(25, 1, 70, 35))
demo.set_selection(selection, record=False)
menu.trigger()
assert window._filter_state["key"] == "line_art" and len(demo.undo_stack) == 0
window._filter_param("strength", 100)
window._filter_apply()
assert len(demo.undo_stack) == 1
assert layer.image.pixelColor(13, 16) == source.pixelColor(13, 16)
assert layer.image.pixelColor(31, 16) == hard.pixelColor(31, 16)
window.undo()
assert layer.image == source
menu.trigger()
window._switch_doc(window.docs.index(doc))
assert window._filter_state is None and layer.image == source
print("OK line extraction, weak lines, color edges, transparency, tile boundaries, selection and undo")
window._force_close = True
window.close()
