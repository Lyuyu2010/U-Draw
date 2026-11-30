# -*- coding: utf-8 -*-
"""3.3.2 的改动回归：

1. 画布角度滑杆在 0° / ±90° 附近也会吸附，方便对准正方向；
2. 一边画一边按快捷键旋转：攒着的那段笔迹要在旋转「之前」落地，并且立刻重画；
3. 图层面板标题条：混合模式带「混合模式」字样放中间，洋葱皮和层数回到右边。
"""
import os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

app = QApplication([])
import main_window as mw
from main_window import MainWindow

_scratch = tempfile.mkdtemp()
MainWindow._qsettings = lambda self: QSettings(os.path.join(_scratch, "ui.ini"), QSettings.IniFormat)

ok = True


def check(name, cond, extra=""):
    global ok
    ok = ok and bool(cond)
    print(("  OK  " if cond else " FAIL ") + name + ("  " + str(extra) if extra else ""))


# ---------------------------------------------------------------- 1. 滑杆吸附
slider = mw._RotationSlider()
slider.setRange(-180, 180)
slider.resize(105, 16)
x0, x90, xm90 = slider._x_of(0), slider._x_of(90), slider._x_of(-90)
check("0° 附近吸附", slider._value_at(x0 + 2) == 0, slider._value_at(x0 + 2))
check("+90° 附近吸附", slider._value_at(x90 - 2) == 90 and slider._value_at(x90 + 2) == 90,
      (slider._value_at(x90 - 2), slider._value_at(x90 + 2)))
check("-90° 附近吸附", slider._value_at(xm90 + 2) == -90 and slider._value_at(xm90 - 2) == -90,
      (slider._value_at(xm90 + 2), slider._value_at(xm90 - 2)))
check("离得远就不吸（按比例走）", slider._value_at(x90 + 14) > 100,
      slider._value_at(x90 + 14))
check("±180° 也吸", slider._value_at(105) == 180 and slider._value_at(0) == -180,
      (slider._value_at(0), slider._value_at(105)))

# ---------------------------------------------------------------- 2. 画着画着旋转
win = MainWindow()
win.resize(1100, 780)
win.show()
app.processEvents()
doc = win.doc
cv = win.canvas
layer = doc.layer

order = []
orig_flush = cv._flush_stroke_move
orig_set = cv._set_view_angle


def spy_flush():
    order.append("flush")
    return orig_flush()


def spy_set(a):
    order.append("rotate")
    return orig_set(a)


cv._flush_stroke_move = spy_flush
cv._set_view_angle = spy_set

cv.setFocus()
start = QPoint(300, 300)
mid = QPoint(420, 340)
QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, start)
QTest.mouseMove(cv, mid)                       # 只是攒进 _stroke_pending，还没画
check("移动先进了待画缓冲", cv._stroke_pending is not None, cv._stroke_pending)
expect = cv.screen_to_doc(QPointF(mid))        # 旋转前它对应的文档坐标
cv.set_view_angle(45.0)
check("旋转前先把这段笔迹落地", order[:2] == ["flush", "rotate"], order[:3])
check("旋转本身生效", abs(cv.view_angle - 45.0) < 1e-6, cv.view_angle)
check("旋转后这一帧已经画出去了", cv._frame_damage.isEmpty(), cv._frame_damage)
QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, mid)
app.processEvents()

px = layer.image.pixelColor(int(expect.x()), int(expect.y()))
check("笔迹落在旋转前算好的位置", px.alpha() > 0,
      f"{px.name()} @ {int(expect.x())},{int(expect.y())}")

cv._flush_stroke_move = orig_flush
cv._set_view_angle = orig_set

# ---------------------------------------------------------------- 3. 标题条排布
lp = win.layers_panel
top = lp.layout().itemAt(0).widget()
hl = top.head_layout


def order_of(layout):
    seq = []
    for i in range(layout.count()):
        it = layout.itemAt(i)
        if it.spacerItem() is not None:
            seq.append("stretch")
        elif it.layout() is not None:
            seq.append("extra")
        elif it.widget() is not None:
            seq.append(it.widget())
    return seq


seq = order_of(hl)
check("标题条顺序：标题 → 弹簧 → 混合模式 → 下拉 → 弹簧 → 右侧小控件",
      len(seq) == 7 and seq[0] is top.title_label and seq[1] == "stretch"
      and seq[2] is lp.blend_label and seq[3] is lp.blend
      and seq[4] == "stretch" and seq[5] == "extra",
      [s if isinstance(s, str) else type(s).__name__ for s in seq])
extra = order_of(top.head_extra)
check("洋葱皮和层数还在右边", extra == [lp.onion_btn, lp.count],
      [type(w).__name__ for w in extra])
check("混合模式前面有「混合模式」字样", lp.blend_label.text() == "混合模式", lp.blend_label.text())
check("混合模式在下拉左侧、且都在中间", lp.blend.geometry().x() > lp.blend_label.geometry().x()
      and lp.blend.geometry().x() < lp.count.geometry().x(),
      (lp.blend_label.geometry().x(), lp.blend.geometry().x(), lp.count.geometry().x()))
check("下拉框没被挤掉", lp.blend.width() >= 66, lp.blend.width())
check("图层列表高度没退步", lp.scroll.height() >= 80, f"{lp.scroll.height()}px")

# ---------------------------------------------------------------- 4. 旋转可撤销
cv.set_view_angle(0.0)
doc.modified = False
QTest.keyClick(cv, Qt.Key_Right, Qt.AltModifier)
check("Alt+Right 转了一步", abs(cv.view_angle - 15.0) < 1e-6, cv.view_angle)
check("旋转不算「文档被修改」", doc.modified is False)
win.undo()
check("撤销把角度退回去", abs(cv.view_angle) < 1e-6, cv.view_angle)
win.redo()
check("重做又转回来", abs(cv.view_angle - 15.0) < 1e-6, cv.view_angle)
win.undo()

# 滑杆：一次拖动 = 一步
sl = win.rotation_slider
sl.pressed.emit()
for v in (10, 20, 35, 40):
    sl.setValue(v)
sl.released.emit()
check("拖滑杆到位", abs(cv.view_angle - 40.0) < 1e-6, cv.view_angle)
check("一次拖动只记一步", sum(1 for e in doc.undo_stack if getattr(e, "kind", "") == "view") == 1,
      [getattr(e, "kind", "?") for e in doc.undo_stack])
win.undo()
check("拖滑杆也能撤回", abs(cv.view_angle) < 1e-6, cv.view_angle)

# Alt+滚轮：转完停一下合并成一步
from PySide6.QtGui import QWheelEvent
pos = QPointF(cv.width() / 2, cv.height() / 2)
for _ in range(3):
    ev = QWheelEvent(pos, cv.mapToGlobal(pos.toPoint()), QPoint(0, 120), QPoint(0, 120),
                     Qt.NoButton, Qt.AltModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(cv, ev)
check("Alt+滚轮转了", abs(cv.view_angle) > 1.0, cv.view_angle)
QTest.qWait(700)          # 等合并计时器结算
views = [e for e in doc.undo_stack if getattr(e, "kind", "") == "view"]
check("Alt+滚轮连转只算一步", len(views) == 1, len(views))
win.undo()
check("滚轮转的也能撤回", abs(cv.view_angle) < 1e-6, cv.view_angle)

# 双击滑杆回正，也能撤
sl.setValue(60)
sl.pressed.emit()
sl.setValue(0)
sl.released.emit()
check("回正生效", abs(cv.view_angle) < 1e-6, cv.view_angle)
win.undo()
check("回正也能撤回", abs(cv.view_angle - 60.0) < 1e-6, cv.view_angle)
win.redo()

# ---------------------------------------------------------------- 5. 撤销上限与内存
class _BigEdit:
    """假编辑：每条挂一张大图，用来验证「上限」真的会丢掉旧记录。"""

    kind = "fake"

    def __init__(self, img):
        self.img = img

    def undo(self, doc):
        pass

    def redo(self, doc):
        pass

    def label(self):
        return "fake"


import gc
import weakref

qimg = QImage(2000, 2000, QImage.Format_ARGB32)
qimg.fill(QColor(10, 20, 30))
refs = []
doc.set_undo_limit(5)
doc.undo_stack.clear()
doc.redo_stack.clear()
for _ in range(12):
    e = _BigEdit(QImage(qimg))
    refs.append(weakref.ref(e))
    doc.push(e)
check("上限 5：只留 5 条", len(doc.undo_stack) == 5, len(doc.undo_stack))
gc.collect()
alive = sum(1 for r in refs[:7] if r() is not None)
check("被挤掉的 7 条已经释放（没有别的引用挂着）", alive == 0, f"还活着 {alive} 条")
check("留下的 5 条还在", sum(1 for r in refs[7:] if r() is not None) == 5)
del e                              # 循环变量还挂着最后一条，别让它干扰后面的释放检查

# 撤销后再压一条新的：重做栈被清空，那些记录也该释放
for _ in range(3):
    doc.undo()
gc.collect()
redo_refs = list(doc.redo_stack)
check("撤销后进重做栈（还留着，供重做）", len(redo_refs) == 3, len(redo_refs))
wk = weakref.ref(redo_refs[0])
del redo_refs                     # 自己别再拿着引用
doc.push(_BigEdit(QImage(qimg)))
gc.collect()
check("压新编辑后重做栈被清空并释放", wk() is None and not doc.redo_stack)

from preferences import DEFAULT_UNDO_LIMIT
doc.set_undo_limit(DEFAULT_UNDO_LIMIT)

print("\n结果:", "全部通过" if ok else "有失败项")
sys.stdout.flush()
os._exit(0 if ok else 1)
