# -*- coding: utf-8 -*-
"""3.2.1 界面 / 图层复制的回归：

1. 笔型 / 混合模式下拉框鼠标划过滚动不再换项（滚轮交给外层滚动区）；
2. 整层复制粘贴：Ctrl+C 记下图层（像素 + 名字 + 属性），Ctrl+V 贴成「图层 1（副本 1）」，
   空图层也能复制，多选可一次贴多个；
3. 混合模式挪进图层面板标题条腾出列表空间，但**不许**再从调色板里挪高度。
"""
import os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

app = QApplication([])
from main_window import MainWindow, PASTE_BUF

# 用临时配置：别把测试里的分栏尺寸写进用户真实的 QSettings
_scratch = tempfile.mkdtemp()
MainWindow._qsettings = lambda self: QSettings(os.path.join(_scratch, "ui.ini"), QSettings.IniFormat)

ok = True


def check(name, cond, extra=""):
    global ok
    ok = ok and bool(cond)
    print(("  OK  " if cond else " FAIL ") + name + ("  " + str(extra) if extra else ""))


def wheel(widget, delta=-120):
    pos = QPointF(widget.width() / 2, widget.height() / 2)
    ev = QWheelEvent(pos, widget.mapToGlobal(pos.toPoint()), QPoint(0, delta), QPoint(0, delta),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, ev)
    app.processEvents()


def paint(layer, rect, color):
    p = QPainter(layer.image)
    p.fillRect(rect, QColor(*color))
    p.end()
    layer.has_content = True


win = MainWindow()
win.resize(1082, 714)
win.show()
app.processEvents()
doc = win.doc
lp = win.layers_panel

# ---------------------------------------------------------------- 1. 滚轮不换项
before = lp.blend.currentText()
wheel(lp.blend)
wheel(lp.blend, 120)
check("混合模式：滚轮不再换项", lp.blend.currentText() == before, lp.blend.currentText())

win.inspector_tabs.setCurrentIndex(win.inspector_pages.indexOf(win.brush_panel))
win.dock_split.setSizes([230, 400])
app.processEvents()
kind_before = win.brush_panel.kind_combo.currentIndex()
for _ in range(3):
    wheel(win.brush_panel.kind_combo)
check("笔型：滚轮不再换项", win.brush_panel.kind_combo.currentIndex() == kind_before,
      f"{kind_before}->{win.brush_panel.kind_combo.currentIndex()}")
check("笔型：滚轮改成滚动画笔面板",
      win.brush_panel._scroll.verticalScrollBar().value() > 0,
      win.brush_panel._scroll.verticalScrollBar().value())

# ---------------------------------------------------------------- 2. 整层复制粘贴
a = doc.layer
a.name = "线稿"
paint(a, QRect(100, 100, 200, 100), (220, 40, 40))
a.opacity = 0.5
a.blend = "正片叠底"
doc.recompose()
lp.refresh()

win.copy_selection()
check("复制：剪贴板里存的是图层快照", bool(PASTE_BUF.get("layers")), len(PASTE_BUF.get("layers") or []))
n0 = len(doc.layers)
win.paste_clipboard()
copy1 = doc.layer
check("粘贴出一个新图层", len(doc.layers) == n0 + 1, f"{n0}->{len(doc.layers)}")
check("名字叫「线稿（副本 1）」", copy1.name == "线稿（副本 1）", copy1.name)
check("不透明度一起带过来", abs(copy1.opacity - 0.5) < 1e-6, copy1.opacity)
check("混合模式一起带过来", copy1.blend == "正片叠底", copy1.blend)
check("像素原位置复制",
      copy1.image.pixelColor(150, 150).red() > 180, copy1.image.pixelColor(150, 150).name())

win.paste_clipboard()
check("再粘贴：副本序号往后排", doc.layer.name == "线稿（副本 2）", doc.layer.name)
doc.undo()

# 真实按键路径：Ctrl+C / Ctrl+V 要能走到图层复制（菜单上写着这两个键）
win.canvas.setFocus()
QTest.keyClick(win.canvas, Qt.Key_C, Qt.ControlModifier)
app.processEvents()
check("Ctrl+C 走的是整层复制", "已复制图层" in win.hint.text(), win.hint.text())
QTest.keyClick(win.canvas, Qt.Key_V, Qt.ControlModifier)
app.processEvents()
check("Ctrl+V 贴出图层副本", doc.layer.name == "线稿（副本 2）", doc.layer.name)
doc.undo()
doc.undo()
check("粘贴两次一起撤销回原样", len(doc.layers) == n0, len(doc.layers))

# 空图层也能复制（以前会提示「整层没有可复制的像素」）
blank = doc.add_layer(name="空层", above=True, select=True)
lp.refresh()
win.copy_selection()
check("空图层也能复制", bool(PASTE_BUF.get("layers")), win.hint.text())
win.paste_clipboard()
check("空图层粘贴成副本", doc.layer.name == "空层（副本 1）", doc.layer.name)
doc.undo()
doc.remove_layer(doc.layers.index(blank))

# 多选：一次复制 / 粘贴多个图层，顺序和属性都对
b = doc.add_layer(name="上色", above=True, select=True)
paint(b, QRect(300, 300, 60, 60), (30, 120, 200))
b.opacity = 0.8
doc.recompose()
lp.selected = {doc.layers.index(a), doc.layers.index(b)}
win.copy_selection()
check("多选复制：快照里有两个图层", len(PASTE_BUF.get("layers") or []) == 2,
      len(PASTE_BUF.get("layers") or []))
n1 = len(doc.layers)
win.paste_clipboard()
names = [l.name for l in doc.layers[n1:]]
check("一次贴出两个图层", len(doc.layers) == n1 + 2, f"{n1}->{len(doc.layers)}")
check("顺序和名字都对", names == ["线稿（副本 1）", "上色（副本 1）"], names)
check("多贴时属性也带着", abs(doc.layers[n1 + 1].opacity - 0.8) < 1e-6,
      doc.layers[n1 + 1].opacity)
doc.undo()

# 背景层：副本不带「（已锁定）」也不锁
doc.active = 0
lp.refresh()
win.copy_selection()
win.paste_clipboard()
bgcopy = doc.layer
check("背景副本名字干净", bgcopy.name == "背景（副本 1）", bgcopy.name)
check("背景副本可以直接画（没锁）", not bgcopy.locked)
doc.undo()

# 选区复制还是老行为：只贴那一块
doc.active = doc.layers.index(a)
doc.selection = QPainterPath()
doc.selection.addRect(QRect(100, 100, 60, 50))
win.copy_selection()
check("选区复制会浮动一份（可拖动）", win.canvas.has_float())
win.paste_clipboard()
sel_layer = doc.layer
check("选区粘贴只有那一块",
      sel_layer.image.pixelColor(120, 120).red() > 180
      and sel_layer.image.pixelColor(400, 400).red() < 40,
      sel_layer.image.pixelColor(400, 400).name())
doc.selection = None

# 外部图片（剪贴板被别的软件换过）仍然走「图片 N」
ext = QImage(40, 30, QImage.Format_ARGB32)
ext.fill(QColor(20, 200, 60))
QApplication.clipboard().setImage(ext)
win.paste_clipboard()
check("外部图片还是按图片贴", doc.layer.name.startswith("图片 "), doc.layer.name)

# 跨尺寸文档：内容居中，不会贴到画布外面去
doc.active = doc.layers.index(a)
lp.refresh()
win.copy_selection()
win._add_doc(win.make_blank_doc(600, 400, QColor(255, 255, 255, 255)))
win._switch_doc(1)
win.paste_clipboard()
pasted = win.doc.layer
check("跨尺寸粘贴：内容落在画布中间",
      pasted.image.pixelColor(300, 200).red() > 180,
      pasted.image.pixelColor(300, 200).name())
win.doc.modified = False
win._switch_doc(0)

# ---------------------------------------------------------------- 3. 面板空间
lp.refresh()
app.processEvents()
list_h = lp.scroll.height()
check("混合模式挪到了标题条（在不透明度行上面）",
      lp.blend.mapTo(lp, QPoint(0, 0)).y() < lp.opacity.mapTo(lp, QPoint(0, 0)).y())
check("图层列表拿到了腾出来的高度", list_h >= 80, f"{list_h}px")
win.reset_workspace()
app.processEvents()
sizes = win.dock_split.sizes()
check("复位工作区：调色板与图层列表都可见",
      len(sizes) == 2 and win.color_panel.isVisible() and win.layers_panel.isVisible(),
      f"右栏分区 {sizes}")
check("复位工作区：列表高度不回退", lp.scroll.height() >= 80, f"{lp.scroll.height()}px")

print("\n结果:", "全部通过" if ok else "有失败项")
sys.stdout.flush()
os._exit(0 if ok else 1)
