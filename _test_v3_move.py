# -*- coding: utf-8 -*-
"""选区移动回归：蚂蚁线跟随偏移 + 局部重绘（拖动不整屏合成）。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt

app = QApplication([])
import theme

theme.apply_theme(app)

import numpy as np
from canvas import Canvas
from core import Document, MoveOp, TransformOp, _qimage_to_np

ok = True


def check(name, cond, extra=""):
    global ok
    ok = ok and bool(cond)
    print(("  OK  " if cond else " FAIL ") + name + ("  " + str(extra) if extra else ""))


def build():
    d = Document(400, 300)
    l = d.add_layer(name="c", above=True, select=True)
    l.image.fill(Qt.transparent)
    p = QPainter(l.image)
    p.fillRect(100, 100, 60, 60, QColor(220, 40, 40))
    p.end()
    d.recompose()
    sel = QPainterPath()
    sel.addRect(QRectF(100, 100, 60, 60))
    d.set_selection(sel, record=False)
    return d, l


doc, layer = build()
op = MoveOp(doc, layer)
op.render(0, 0)
op.render(20, 20)
d3 = op.render(40, 10)

check("脏矩形比整画布小", d3.width() < doc.w or d3.height() < doc.h, (d3.width(), d3.height()))
check("当前偏移记录正确（给蚂蚁线用）",
      abs(op.off[0] - 40) < 0.01 and abs(op.off[1] - 10) < 0.01, op.off)
check("新位置有像素", QColor(layer.image.pixelColor(100 + 40 + 30, 100 + 10 + 30)).alpha() > 200)
check("旧位置已清空", QColor(layer.image.pixelColor(130, 130)).alpha() == 0,
      QColor(layer.image.pixelColor(130, 130)).alpha())

# 局部重绘累积结果应与「一次整层重绘到同一位置」完全一致
doc2, layer2 = build()
op2 = MoveOp(doc2, layer2)
op2.render(40, 10, full=True)
a1 = _qimage_to_np(layer.image, np)
a2 = _qimage_to_np(layer2.image, np)
check("局部重绘结果 == 整层重绘", a1.shape == a2.shape and bool(np.array_equal(a1, a2)))

# 松手后选区真正跟着走
doc3, layer3 = build()
op3 = MoveOp(doc3, layer3)
op3.render(25, 0)
op3.finish(25, 0)
check("松手后选区平移到位", abs(doc3.selection.boundingRect().left() - 125) < 1,
      doc3.selection.boundingRect().left())

# 录屏场景：透明选区和实际画出来的白色像素必须有不同的结果。
def build_overlap():
    doc = Document(240, 130, QColor("#ffffff"))
    layer = doc.add_layer("笔迹", select=True)
    source = QColor("#d83c3c")
    existing = QColor("#19a564")
    p = QPainter(layer.image)
    p.fillRect(19, 29, 8, 12, source)
    p.fillRect(34, 29, 6, 8, QColor("#ffffff"))
    p.fillRect(43, 29, 7, 10, QColor(240, 32, 72, 128))
    p.fillRect(101, 20, 63, 54, existing)
    p.end()
    layer.touch()
    doc.recompose()
    sel = QPainterPath()
    sel.addRect(QRectF(12, 20, 58, 51))
    doc.set_selection(sel, record=False)
    return doc, layer, source, existing


def check_overlay(image, source, existing, label):
    check(label + "保留透明空隙下的原笔迹", image.pixelColor(151, 54) == existing)
    check(label + "搬到不透明笔迹", image.pixelColor(114, 32) == source)
    check(label + "保留实际画出来的白色", image.pixelColor(130, 32) == QColor("#ffffff"))
    blend = image.pixelColor(141, 32)
    check(label + "半透明像素按正常方式叠色",
          blend.alpha() == 255 and 125 < blend.red() < 145 and 85 < blend.green() < 110)
    check(label + "原位置腾空", image.pixelColor(22, 34).alpha() == 0)


doc4, layer4, source4, existing4 = build_overlap()
canvas = Canvas(doc4)
canvas.resize(580, 380)
canvas.show()
app.processEvents()
canvas.set_zoom(1.0)
canvas.set_tool("move")
start = QPointF(22, 34)
canvas.pointer_down(canvas.doc_to_screen(start), 1.0, Qt.LeftButton, Qt.NoModifier)
canvas.pointer_move(canvas.doc_to_screen(start + QPointF(95, 0)), 1.0)
check_overlay(layer4.image, source4, existing4, "移动工具预览")
check("移动预览合成图不露白底", doc4.composite.pixelColor(151, 54) == existing4)
canvas.pointer_up()
check_overlay(layer4.image, source4, existing4, "松手后")
moved = layer4.image.copy()
check("松手后合成图不露白底", doc4.composite.pixelColor(151, 54) == existing4)
check("撤销恢复源笔迹并保留目标旧笔迹",
      doc4.undo() and layer4.image.pixelColor(22, 34) == source4
      and layer4.image.pixelColor(151, 54) == existing4)
check("重做结果与落地时逐像素一致", doc4.redo() and layer4.image == moved)

doc5, layer5, source5, existing5 = build_overlap()
transform = TransformOp(doc5, layer5)
original = layer5.image.copy()
transform.center += QPointF(95, 0)
transform.render()
check_overlay(layer5.image, source5, existing5, "自由变换预览")
transform.finish()
check_overlay(layer5.image, source5, existing5, "自由变换落地")

doc6, layer6, _, _ = build_overlap()
ellipse = QPainterPath()
ellipse.addEllipse(QRectF(12.25, 19.5, 61.5, 51.25))
doc6.set_selection(ellipse, record=False)
before = layer6.image.copy()
op6 = MoveOp(doc6, layer6)
op6.render(95.5, 10.25)
op6.render(0, 0)
check("椭圆选区拖回原位不会重复混合边缘", layer6.image == before)
tf6 = TransformOp(doc6, layer6)
tf6.angle = 24
tf6.render()
tf6.set_state(tf6.home)
tf6.render()
check("自由变换重置精确还原带抗锯齿边缘的选区", layer6.image == before)

doc7, layer7, _, _ = build_overlap()
larger = QImage(270, 130, QImage.Format_ARGB32_Premultiplied)
larger.fill(Qt.transparent)
p = QPainter(larger)
p.drawImage(0, 0, layer7.image)
p.fillRect(248, 40, 9, 7, QColor("#b847b7"))
p.end()
layer7.set_ext(larger, QPoint(0, 0), doc7.w, doc7.h)
tf7 = TransformOp(doc7, layer7)
tf7.center += QPointF(95, 0)
tf7.finish()
outside, offset = layer7.ext()
check("选区变换保留原有的未选画布外像素",
      outside.pixelColor(QPoint(250, 44) - offset) == QColor("#b847b7"))

print("\n结果:", "全部通过" if ok else "有失败项")
sys.exit(0 if ok else 1)
