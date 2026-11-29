# -*- coding: utf-8 -*-
"""选区撤销 + 变换撤销的交互"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

app = QApplication([])
import theme

theme.apply_theme(app)
from main_window import MainWindow
from core import Document

ok = True


def check(name, cond, extra=""):
    global ok
    ok = ok and bool(cond)
    print(("  OK  " if cond else " FAIL ") + name + ("  " + str(extra) if extra else ""))


win = MainWindow()
win.resize(1000, 700)
win.show()
app.processEvents()
doc = win.doc
p = QPainter(doc.layer.image)
p.fillRect(0, 0, 300, 200, QColor(30, 120, 200))
p.end()
doc.recompose()

path = QPainterPath()
path.addRect(QRectF(10, 10, 50, 50))

doc.set_selection(path)
app.processEvents()
check("框选后选区存在", doc.has_selection())
check("选区变化进了撤销栈", len(doc.undo_stack) == 1, len(doc.undo_stack))

win.canvas.setFocus()
app.processEvents()
QTest.keyClick(win.canvas, Qt.Key_Z, Qt.ControlModifier)
app.processEvents()
check("Ctrl+Z 撤销选区", not doc.has_selection())

QTest.keyClick(win.canvas, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
app.processEvents()
check("Ctrl+Shift+Z 重做选区", doc.has_selection())

QTest.keyClick(win.canvas, Qt.Key_Y, Qt.ControlModifier)
app.processEvents()
check("Ctrl+Y 也是重做", doc.has_selection())

# 取消选择本身也可撤销
doc.clear_selection()
app.processEvents()
check("取消选择后没有选区", not doc.has_selection())
win.undo()
app.processEvents()
check("撤销「取消选择」能恢复选区", doc.has_selection())

# 反选
doc.set_selection(path)
doc.invert_selection()
app.processEvents()
inner = doc.selection.contains(QRectF(30, 30, 5, 5).center())
check("反选后原来的选区内部被排除", not inner)
win.undo()
app.processEvents()
check("撤销反选回到原选区", doc.selection.contains(QRectF(30, 30, 5, 5).center()))

def paint_rect(layer, x, y, w, h, color):
    p = QPainter(layer.image)
    p.fillRect(x, y, w, h, QColor(color))
    p.end()
    layer.touch()


def sample_doc():
    doc = Document(260, 160, QColor("#ffffff"))
    main = doc.add_layer("笔迹")
    paint_rect(main, 26, 26, 20, 20, "#c82020")
    cover = doc.add_layer("上层")
    paint_rect(cover, 96, 26, 20, 20, "#227b47")
    doc.active = 1
    doc.recompose()
    win._add_doc(doc)
    win.canvas.set_zoom(1.0)
    region = QPainterPath()
    region.addRect(QRectF(20, 20, 34, 34))
    doc.set_selection(region, record=False)
    win.canvas.sync_selection_ants()
    return doc, main, cover, region


def click_action(label):
    for button in win.sel_tools_box.children():
        if hasattr(button, "text") and button.text() == label:
            button.click()
            app.processEvents()
            return
    raise AssertionError(label)


def drag(start, delta):
    canvas = win.canvas
    canvas.pointer_down(canvas.doc_to_screen(start), 1.0, Qt.LeftButton, Qt.NoModifier)
    canvas.pointer_move(canvas.doc_to_screen(start + delta), 1.0)
    canvas.pointer_up()


d, layer, cover, initial = sample_doc()
win.rail.select("move")
win.canvas.move_auto_select = True
drag(QPointF(34, 35), QPointF(70, 0))
moved = d.selection_state()
check("移动记录一条历史并移动选区", len(d.undo_stack) == 1 and moved[0] == initial.translated(70, 0))
win.undo()
check("撤销移动时像素、选区和归属同步恢复",
      d.selection_state() == (initial, layer) and layer.image.pixelColor(32, 32) == QColor("#c82020"))
win.redo()
check("重做移动同步恢复选区", d.selection_state() == moved and layer.image.pixelColor(32, 32).alpha() == 0)

d, layer, cover, initial = sample_doc()
win.rail.select("marquee")
click_action("复制")
check("复制同步切换画布与工具栏，尚未新增图层或历史",
      win.current_tool == win.canvas.tool == "move" and len(d.layers) == 3 and not d.undo_stack)
drag(QPointF(34, 35), QPointF(70, 0))
floating = win.canvas._float
patch = d.floating_preview(QRect(88, 20, 42, 42), layer, floating["img"], floating["pos"])
check("浮动副本在目标层内预览，保留上层覆盖", patch.pixelColor(13, 12) == QColor("#227b47"))
click_action("复制")
check("再次复制先落地上一份，并能从新位置再复制",
      len(d.undo_stack) == 1 and win.canvas.has_float()
      and win.canvas._float["img"].pixelColor(12, 12) == QColor("#c82020"))
win.undo()
check("第一次撤销只取消还在浮动的复制", not win.canvas.has_float() and len(d.undo_stack) == 1)
win.undo()
check("第二次撤销同时恢复选区与已落地的复制", d.selection == initial
      and layer.image.pixelColor(102, 32).alpha() == 0)
win.redo()
check("重做复制恢复落点和选区", d.selection == initial.translated(70, 0)
      and layer.image.pixelColor(102, 32) == QColor("#c82020"))

for action in ("剪切", "移到新层"):
    d, layer, cover, initial = sample_doc()
    win.rail.select("marquee")
    click_action(action)
    created = d.layer
    check(action + "原位生成新层并接管选区", created is not layer and len(d.layers) == 4
          and d.selection_state() == (initial, created) and len(d.undo_stack) == 1)
    check(action + "清除旧层里的笔迹并转到新层", layer.image.pixelColor(32, 32).alpha() == 0
          and created.image.pixelColor(32, 32) == QColor("#c82020"))
    win.undo()
    check(action + "一次撤销恢复原层、像素和选区来源", len(d.layers) == 3 and d.layer is layer
          and d.selection_state() == (initial, layer) and layer.image.pixelColor(32, 32).alpha() == 255)
    win.redo()
    check(action + "重做时同步恢复图层、像素与选区来源", d.layer is created
          and d.selection_layer is created and layer.image.pixelColor(32, 32).alpha() == 0
          and created.image.pixelColor(32, 32) == QColor("#c82020"))

d, layer, cover, initial = sample_doc()
empty = initial.translated(130, 0)
d.set_selection(empty, record=False)
for action in ("剪切", "复制", "移到新层"):
    click_action(action)
check("纯透明选区不创建空图层、浮动副本或历史", len(d.layers) == 3
      and not d.undo_stack and not win.canvas.has_float() and d.selection == empty)

d, layer, cover, initial = sample_doc()
win.free_transform()
win.canvas.tf_set_angle(22)
win.canvas.tf_set_scale(130)
win.undo()
check("角度和缩放各撤销一步", win.canvas._tf.angle == 22 and abs(win.canvas.tf_scale_pct() - 100) < .01)
win.redo()
check("自由变换内重做不会操作全局历史", abs(win.canvas.tf_scale_pct() - 130) < .01 and not d.undo_stack)
transformed = win.canvas._tf.transform().map(initial)
win.canvas.commit_transform()
check("自由变换落地时更新选区形状", d.selection == transformed)
win.undo()
check("撤销已落地变换，选区回到原位", d.selection == initial)
win.redo()
check("重做已落地变换，选区回到变换后", d.selection == transformed)

d, layer, cover, initial = sample_doc()
win.copy_selection()
drag(QPointF(34, 35), QPointF(70, 0))
alternate = Document(220, 120)
alternate.add_layer("另一份作品")
win._add_doc(alternate)
check("切换标签先把副本落在原文档，历史不会串到新标签", not alternate.undo_stack
      and not win.canvas.has_float() and len(d.undo_stack) == 1 and d.selection == initial.translated(70, 0))
win._switch_doc(win.docs.index(d))
win.undo()
check("返回原标签后选区和浮动落地仍可撤销", d.selection == initial)

d, layer, cover, initial = sample_doc()
win.layers_panel.toggle_visible(1)
win.undo()
check("图层显隐支持撤销", layer.visible)
win.redo()
check("图层显隐支持重做", not layer.visible)
win.undo()
win.layers_panel.toggle_lock(1)
win.undo()
check("图层锁定支持撤销", not layer.locked)
win.layers_panel.rename(1, "新名字")
win.undo()
check("图层改名支持撤销", layer.name == "笔迹")
history_len = len(d.undo_stack)
win.layers_panel.opacity._drag = True
win.layers_panel._on_opacity(30)
win.layers_panel._on_opacity(51)
win.layers_panel.opacity._drag = False
win.layers_panel.finish_opacity()
check("拖动不透明度只记一步", len(d.undo_stack) == history_len + 1 and layer.opacity == .51)
win.undo()
check("不透明度撤销恢复拖动前的值", layer.opacity == 1.0)

d, layer, cover, initial = sample_doc()
full = QImage(300, 160, QImage.Format_ARGB32_Premultiplied)
full.fill(Qt.transparent)
p = QPainter(full)
p.drawImage(0, 0, layer.image)
p.fillRect(272, 30, 16, 12, QColor("#23427a"))
p.end()
layer.set_ext(full, QPoint(), d.w, d.h)
d.set_selection(None, record=False)
win.clear_area()
win.undo()
extended, origin = layer.ext()
check("整层清除后撤销同时恢复画布外像素", extended.pixelColor(QPoint(278, 35) - origin) == QColor("#23427a"))
win.redo()
check("重做整层清除同步移除画布外像素", layer.off is None and layer.image.pixelColor(32, 32).alpha() == 0)

print("\n结果:", "全部通过" if ok else "有失败项")
sys.exit(0 if ok else 1)
