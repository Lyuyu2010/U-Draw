# -*- coding: utf-8 -*-
"""U Draw - 主窗口（布局沿用 PhotoCraft / Photoshop 习惯：顶部菜单+选项栏，
左侧工具栏，右侧颜色/笔刷/图层面板，中间画布）"""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import ctypes
except Exception:            # 非 Windows 环境没有，功能自动降级
    ctypes = None

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSettings, QSignalBlocker, QSize, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QAction, QColor, QCursor, QFont, QIntValidator,
                           QGuiApplication,
                           QIcon, QImage, QPainter, QPainterPath,
                           QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox,
                               QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QPlainTextEdit, QPushButton,
                               QSpinBox, QSplitter, QStackedWidget, QStatusBar, QStyle,
                               QStyleOptionComboBox, QTabBar,
                               QTextEdit, QToolButton, QVBoxLayout,
                               QWidget)

import dialogs
from brushes import PAPER_ERASER
import fonts as fontlib
import icons
import psd_export
from about_dialogs import AboutDialog, SponsorDialog
from autosave import autosave_service
from canvas import Canvas, load_image_file
from export_progress import run_export
from retouch_tools import LIQUIFY_MODES, LOCAL_RETOUCH_TOOLS, RETOUCH_TOOLS
from core import (CANVAS_SIZE_LIMITS, EXPORT_MAX_SIDE, MAX_LAYERS, SPRAY_KINDS, STAMP_KINDS,
                  SYM_MODES, SYM_NAMES, UHD_8K,
                  Brush, Document, FilterEdit, PixelEdit, StructEdit, copy_layer_name,
                  discard_project_history, export_image, export_size,
                  export_layer_png,
                  image_has_content, ink_bounds, open_image_as_document, save_project,
                  trim_history)
from panels import (BrushPanel, ColorPanel, LabeledSlider, LayersPanel, NoWheelCombo, NoWheelSlider, PresetBar,
                    RecentStore, RecentSwatches)
from reference_window import ReferenceWindow
from tab_strip import DocStrip  # noqa: F401  （测试与外部脚本按 main_window.DocStrip 取）
import filters
from layer_blend import composition_mode
from theme import C, apply_theme, bind_style, bind_surface, mode as theme_mode
from project_format import (NATIVE_PROJECT_SUFFIXES, PROJECT_EXT, PROJECT_FILTER,
                            PROJECT_SAVE_FILTER, PROJECT_SUFFIXES)
from psd_import import open_project_file
from preferences import APP_NAME, APP_VERSION, Preferences, remember_project
from settings_dialog import SettingsDialog

_FILTER_PREVIEW_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="udraw-filter")

# 内部剪贴板：带「从哪张画布、哪个位置复制的」，所以能贴回原位。
# 放在模块级 —— 独立窗口之间共享，拖出来的窗口也能互相粘贴。
PASTE_BUF = {"image": None, "pos": None, "size": None, "title": "", "layer": "",
             "layers": []}      # 整层复制时存图层快照；复制选区时会清空


if ctypes is not None:
    class _WinMSG(ctypes.Structure):
        """Windows 的 MSG 结构（只用 message 字段，用来抓 WM_EXITSIZEMOVE）。"""
        _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                    ("wParam", ctypes.c_void_p), ("lParam", ctypes.c_void_p),
                    ("time", ctypes.c_uint), ("pt_x", ctypes.c_long),
                    ("pt_y", ctypes.c_long)]
else:                        # 非 Windows：占位，标题栏停靠功能自动关闭
    class _WinMSG:
        pass

DEFAULT_W, DEFAULT_H = 1920, 1080
# 必须和 app/version_info.txt 里的 FileVersion 保持一致（标题栏 / 关于窗口都读这里）
# v3.0 开发线：S1~S3（第一梯队）已并入，S4~S9 完成后在 S9 定 3.0.0 正式号

# (组键, 名称, 快捷键, 图标, 子工具列表)  —— 选区三个工具合并成一个按钮
PIXEL_HIDDEN_TOOLS = (*RETOUCH_TOOLS, "text")
TOOL_GROUPS = [
    ("move", "移动图层", "V", "move", None),
    ("brush", "画笔", "B", "brush", None),
    ("eraser", "橡皮擦", "E", "eraser", None),
    ("smudge", "修整", "S", "smudge",
     [("smudge", "涂抹", "S"), ("sharpen", "锐化", ""), ("liquify", "液化", "")]),
    ("bucket", "填充", "G", "bucket", None),
    ("eyedropper", "吸管", "I", "eyedropper", None),
    ("select", "选区", "M", "marquee",
     [("marquee", "矩形选框", "M"), ("ellipse", "椭圆选框", "Shift+M"),
      ("lasso", "套索", "L"), ("selection_brush", "选区画笔", "Shift+B")]),
    ("shape", "形状", "U", "rect",
     [("rect", "矩形", "U"), ("ellipse_shape", "椭圆", "Shift+U"),
      ("line", "直线", "Shift+U")]),
    ("text", "文字", "T", "text", None),
    ("hand", "抓手（移动画布）", "H", "hand", None),
]
SELECT_TOOLS = ["marquee", "ellipse", "lasso", "selection_brush"]
SELECT_NAMES = {"marquee": "矩形", "ellipse": "椭圆", "lasso": "套索", "selection_brush": "选区画笔"}
SHAPE_TOOLS = ["rect", "ellipse_shape", "line"]
SHAPE_NAMES = {"rect": "矩形", "ellipse_shape": "椭圆", "line": "直线"}
SHAPE_ICONS = {"rect": "rect", "ellipse_shape": "ellipse", "line": "line"}
TOOL_NAMES = {}
for _g in TOOL_GROUPS:
    if _g[4]:
        for _sub in _g[4]:
            TOOL_NAMES[_sub[0]] = _sub[1]
    else:
        TOOL_NAMES[_g[0]] = _g[1]


class PressureBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(52, 6)
        self.value = 0.0

    def set_value(self, v):
        self.value = max(0.0, min(1.0, v))
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1A1A1A"))
        p.drawRoundedRect(self.rect(), 2, 2)
        w = int(self.width() * self.value)
        if w > 0:
            p.setBrush(QColor(C.ACCENT))
            p.drawRoundedRect(QRect(0, 0, max(2, w), self.height()), 2, 2)
        p.end()


class GroupButton(QToolButton):
    """工具组按钮：普通点击切工具，按住 0.4s 或点右下角小三角弹出子工具。"""

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.menu() is None:
            return
        # 右下角小三角：表示这一格是可展开的工具组，画在按钮角上（不占图标位置）
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF" if self.isChecked() else C.TEXT_DIM))
        w, h = self.width(), self.height()
        k = 5.2
        p.drawPolygon(QPolygonF([QPointF(w - 4.0 - k, h - 4.0),
                                 QPointF(w - 4.0, h - 4.0 - k),
                                 QPointF(w - 4.0, h - 4.0)]))
        p.end()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.RightButton and self.menu() is not None:
            e.accept()
            self.showMenu()
            return
        if e.button() == Qt.LeftButton:
            gp = e.position()
            r = self.rect()
            if (r.width() - gp.x()) < 10 and (r.height() - gp.y()) < 10 and self.menu():
                self.showMenu()
                return
        super().mouseReleaseEvent(e)


class EyedropperButton(QToolButton):
    holdStarted = Signal()
    holdReleased = Signal(QPointF, bool)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.setDown(True)
        self.holdStarted.emit()
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        self.setDown(False)
        self.holdReleased.emit(event.globalPosition(), self.hitButton(event.position().toPoint()))
        event.accept()


class ToolRail(QWidget):
    toolChanged = Signal(str)
    colorsSwapped = Signal()
    zoomStep = Signal(bool)         # True = 放大
    referenceRequested = Signal()   # 打开参考图窗口

    def __init__(self, parent=None):
        super().__init__(parent)
        # 宽度可拖（42~78）：用大屏 / 触屏的人可以把工具栏拉宽一点
        self.setMinimumWidth(42)
        self.setMaximumWidth(78)
        bind_style(self, lambda: (f"background: {C.CHROME}; border-right: 1px solid {C.SEPARATOR};"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 8, 4, 8)
        lay.setSpacing(4)
        self.buttons = {}
        self._tool_layout = QVBoxLayout()
        self._tool_layout.setSpacing(lay.spacing())
        lay.addLayout(self._tool_layout)
        self._tool_dividers = {}
        self._tool_menu_actions = {}
        self.current = None
        self.current_tool = "brush"
        self.pixel_workspace = False
        self.group_tool = {"select": "marquee", "shape": "rect", "smudge": "smudge"}
        for gkey, name, sc, ic, subs in TOOL_GROUPS:
            if gkey == "eyedropper":
                b = EyedropperButton()
            else:
                b = GroupButton() if subs else QToolButton()
            b.setFixedSize(34, 34)
            b.setIconSize(QSize(21, 21))
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setCursor(Qt.PointingHandCursor)
            bind_style(b, lambda: ("QToolButton { border: none; background: transparent; border-radius: 6px; }"
                f"QToolButton:hover {{ background: {C.HOVER}; }}"
                f"QToolButton:checked {{ background: {C.ACCENT}; }}"
                "QToolButton::menu-indicator { image: none; width: 0px; }"))
            if subs:
                menu = QMenu(b)
                bind_style(menu, lambda: ("QMenu { font-size: 12px; }"))
                for tkey, tname, tsc in subs:
                    act = menu.addAction(icons.icon(tkey, C.ICON, 16), tname)
                    self._tool_menu_actions[tkey] = (act, tname)
                    act.triggered.connect(lambda _=False, k=tkey: self.select(k))
                b.setMenu(menu)
                b.setPopupMode(QToolButton.DelayedPopup)   # 长按 0.4s 弹出子工具
                b.setToolTip(f"{name}\n长按、右键或点右下角切换工具")
            elif gkey == "eyedropper":
                b.setToolTip("吸管（I）\n短按切换；长按拖到画布松开取色，然后返回原工具")
            else:
                b.setToolTip(f"{name}  ({sc})")
            b.clicked.connect(lambda _=False, k=gkey: self.select(self.group_tool.get(k, k)))
            self._tool_layout.addWidget(b, 0, Qt.AlignHCenter)
            self.buttons[gkey] = b
            self._refresh_group_icon(gkey)
            if gkey in ("eyedropper", "select"):
                line = QFrame()
                line.setFixedHeight(1)
                bind_style(line, lambda: (f"background: {C.SEPARATOR}; margin: 2px 3px;"))
                self._tool_layout.addWidget(line, 0, Qt.AlignHCenter)
                self._tool_dividers[gkey] = line
            b.toggled.connect(lambda on, k=gkey: self._refresh_group_icon(k))
        lay.addStretch(1)

        # 放大 / 缩小：数位板、触摸屏没有滚轮，靠这两个按钮缩放
        for ic, tip, up in (("zoom_in", "放大（Ctrl+= / 滚轮上）", True),
                            ("zoom_out", "缩小（Ctrl+- / 滚轮下）", False)):
            zb = QToolButton()
            zb.setFixedSize(34, 26)
            zb.setIconSize(QSize(16, 16))
            zb.setIcon(icons.icon(ic, C.TEXT_DIM, 16))
            zb.setCursor(Qt.PointingHandCursor)
            zb.setToolTip(tip)
            bind_style(zb, lambda: ("QToolButton { border: none; background: transparent; border-radius: 5px; }"
                f"QToolButton:hover {{ background: {C.HOVER}; }}"
                f"QToolButton:pressed {{ background: {C.PRESSED}; }}"))
            zb.clicked.connect(lambda _=False, u=up: self.zoomStep.emit(u))
            lay.addWidget(zb, 0, Qt.AlignHCenter)
            if up:
                self.zoom_in = zb
            else:
                self.zoom_out = zb

        # 参考图窗口：工具栏上的常驻入口。
        # 以前只有「视图」菜单里一项，用户反馈「根本找不到」，所以在最常用的
        # 左栏也放一个 —— 临摹的人第一眼就该看见它。
        rb = QToolButton()
        rb.setFixedSize(34, 30)
        rb.setIconSize(QSize(17, 17))
        rb.setIcon(icons.icon("image", C.TEXT_DIM, 17))
        rb.setCursor(Qt.PointingHandCursor)
        rb.setToolTip("参考图窗口（Ctrl+Shift+R）\n浮在画布上方，可缩放 / 翻转 / 调透明度")
        bind_style(rb, lambda: ("QToolButton { border: none; background: transparent; border-radius: 5px; }"
            f"QToolButton:hover {{ background: {C.HOVER}; }}"
            f"QToolButton:pressed {{ background: {C.PRESSED}; }}"))
        rb.clicked.connect(self.referenceRequested.emit)
        lay.addWidget(rb, 0, Qt.AlignHCenter)

        # 前景 / 背景色块
        holder = QWidget()
        holder.setFixedHeight(46)
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        self.swatch = QToolButton()
        self.swatch.setFixedSize(32, 32)
        self.swatch.setCursor(Qt.PointingHandCursor)
        self.swatch.setToolTip("单击交换前景色 / 背景色（X）")
        self.swatch.clicked.connect(self.colorsSwapped.emit)
        self.swatch.paintEvent = self._paint_swatch
        hl.addWidget(self.swatch)
        lay.addWidget(holder, 0, Qt.AlignHCenter)
        self.fg = QColor(20, 20, 20)
        self.bg = QColor(255, 255, 255)
        self.reference_button = rb

    def apply_preferences(self, prefs):
        lay = self._tool_layout
        while lay.count():
            lay.takeAt(0)
        for key in prefs.order:
            lay.addWidget(self.buttons[key], 0, Qt.AlignHCenter)
            divider = self._tool_dividers.get(key)
            if divider is not None:
                lay.addWidget(divider, 0, Qt.AlignHCenter)

        keys = prefs.keys
        self._shortcut_keys = keys
        names = {"move": "移动图层", "brush": "画笔", "eraser": "橡皮",
                 "bucket": "填充", "eyedropper": "吸管", "text": "文字", "hand": "抓手"}
        for key, label in names.items():
            self.buttons[key].setToolTip(keys.hint(label, label))
        self.buttons["eyedropper"].setToolTip(
            keys.hint("吸管", "吸管") + "\n短按切换，长按临时取色")
        self._refresh_group_tooltips()
        commands = {"marquee": "矩形选框", "ellipse": "椭圆选框", "lasso": "套索",
                    "rect": "矩形工具", "ellipse_shape": "切换形状", "line": "切换形状"}
        for key, (action, label) in self._tool_menu_actions.items():
            action.setText(keys.hint(label, commands.get(key, label)))
            action.setIcon(icons.icon(SHAPE_ICONS.get(key, key), C.ICON, 16))
        for gkey in self.buttons:
            self._refresh_group_icon(gkey)
        self.zoom_in.setToolTip(keys.hint("放大（也可用滚轮）", "放大"))
        self.zoom_out.setToolTip(keys.hint("缩小（也可用滚轮）", "缩小"))
        self.reference_button.setToolTip(keys.hint("参考图窗口", "参考图窗口"))
        self.swatch.setToolTip(keys.hint("单击交换前景色和背景色", "交换前景和背景色"))
        self.zoom_in.setIcon(icons.icon("zoom_in", C.TEXT_DIM, 16))
        self.zoom_out.setIcon(icons.icon("zoom_out", C.TEXT_DIM, 16))
        self.reference_button.setIcon(icons.icon("image", C.TEXT_DIM, 17))

    def _refresh_group_tooltips(self):
        keys = getattr(self, "_shortcut_keys", None)
        if keys is None:
            return
        select_name = {"marquee": "矩形选框", "ellipse": "椭圆选框", "lasso": "套索",
                       "selection_brush": "选区画笔"}
        name = select_name[self.group_tool["select"]]
        self.buttons["select"].setToolTip(
            keys.hint(name, name) + "\n长按、右键或点右下角切换选区工具")
        shape = self.group_tool["shape"]
        name = SHAPE_NAMES[shape]
        self.buttons["shape"].setToolTip(
            keys.hint(name, "矩形工具" if shape == "rect" else "切换形状")
            + "\n长按、右键或点右下角切换形状")
        name = TOOL_NAMES[self.group_tool["smudge"]]
        self.buttons["smudge"].setToolTip(
            keys.hint(name, name) + "\n长按、右键或点右下角切换涂抹／锐化／液化")

    def _paint_swatch(self, e):
        p = QPainter(self.swatch)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 背景色（右下、靠后）
        p.setBrush(self.bg)
        p.setPen(QPen(QColor("#909090"), 1))
        p.drawRoundedRect(QRectF(11, 11, 20, 20), 2.5, 2.5)
        # 前景色（左上、靠前）
        p.setBrush(self.fg)
        p.setPen(QPen(QColor("#C0C0C0"), 1.2))
        p.drawRoundedRect(QRectF(1, 1, 20, 20), 2.5, 2.5)
        # 右上角的交换小箭头，提示可点
        pen = QPen(QColor(C.TEXT_FAINT), 1.3)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(22.5, 3.5), QPointF(29.5, 3.5))
        p.drawLine(QPointF(29.5, 3.5), QPointF(27.5, 1.8))
        p.drawLine(QPointF(29.5, 7.5), QPointF(22.5, 7.5))
        p.drawLine(QPointF(22.5, 7.5), QPointF(24.5, 5.8))
        p.end()

    def set_color(self, c: QColor):
        self.fg = QColor(c)
        self.swatch.update()

    def set_bg(self, c: QColor):
        self.bg = QColor(c)
        self.swatch.update()

    def _refresh_group_icon(self, gkey):
        for g, name, sc, ic, subs in TOOL_GROUPS:
            if g != gkey:
                continue
            b = self.buttons.get(gkey)
            if b is None:
                return
            on = b.isChecked()
            col = "#FFFFFF" if on else C.ICON
            size = 21
            if not subs:
                b.setIcon(icons.icon(ic, col, size))
                return
            dpr = 3.0
            px = int(size * dpr)
            pm = QPixmap(px, px)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            sub_icon = SHAPE_ICONS.get(self.group_tool[gkey], self.group_tool[gkey])
            icons.icon(sub_icon, col, size).paint(p, QRect(0, 0, size, size))
            p.end()
            b.setIcon(QIcon(pm))

    def set_pixel_workspace(self, enabled):
        self.pixel_workspace = enabled
        for key in PIXEL_HIDDEN_TOOLS:
            if key in self.buttons:
                self.buttons[key].setVisible(not enabled)

    def select(self, key):
        """key 可以是具体工具名（brush / marquee…）或组名（select）。"""
        if self.pixel_workspace and key in PIXEL_HIDDEN_TOOLS:
            return
        for gkey, name, sc, ic, subs in TOOL_GROUPS:
            tools = [t[0] for t in subs] if subs else [gkey]
            if key == gkey or key in tools:
                if subs:
                    if key in tools:
                        self.group_tool[gkey] = key
                    tool = self.group_tool[gkey]
                    self._refresh_group_icon(gkey)
                    self._refresh_group_tooltips()
                else:
                    tool = gkey
                self.buttons[gkey].setChecked(True)
                self.current = gkey
                self.current_tool = tool
                self.toolChanged.emit(tool)
                return

    def set_tool(self, tool):
        self.select(tool)


class _RotationSlider(NoWheelSlider):
    """画布角度滑杆：0° / ±90° / ±180° 附近会「粘」一下，方便对准正方向。"""

    SNAP_TARGETS = (0, 90, -90, 180, -180)
    SNAP_PX = 3.0

    def _value_at(self, x):
        hit = None
        for target in self.SNAP_TARGETS:
            if not (self._min <= target <= self._max):
                continue
            d = abs(x - self._x_of(target))
            if d <= self.SNAP_PX and (hit is None or d < hit[0]):
                hit = (d, target)
        if hit is not None:
            return hit[1]
        return super()._value_at(x)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = False
            # 双击回正也走「按下 → 松开」，这样它同样能被撤回
            self.pressed.emit()
            self.setValue(0)
            self.released.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class _ViewEdit:
    """画布视角（旋转）的撤销记录。

    只还原「看的角度」，不动文档像素；silent 让它不算「文档被修改」，
    否则转一下画布就会顶出「未保存」的星号。
    """

    kind = "view"
    silent = True
    from_stroke = False

    def __init__(self, canvas, before, after, label="旋转画布"):
        self.canvas = canvas
        self.before = before
        self.after = after
        self._label = label

    def _apply(self, state):
        self.canvas.restore_view(state)
        # restore_view 不发这个信号，滑杆 / 状态栏的角度得手动同步
        self.canvas.viewRotated.emit(self.canvas.view_angle)
        self.canvas.update()

    def undo(self, doc):
        self._apply(self.before)

    def redo(self, doc):
        self._apply(self.after)

    def label(self):
        return self._label


class _OptionSlider(NoWheelSlider):
    def __init__(self, width):
        super().__init__()
        self._preferred_width = width
        self.setMinimumWidth(18)
        self.setMaximumWidth(width)
        self.setFixedHeight(16)

    def sizeHint(self):
        return QSize(self._preferred_width, self.height())


class SizeTile(QWidget):
    """新建画布的尺寸预设块：大字写尺寸，小字写用途，一眼能挑。"""

    H = 44

    def __init__(self, title: str, sub: str, parent=None):
        super().__init__(parent)
        self.title = title
        self.sub = sub
        self.selected = False
        self.setFixedHeight(self.H)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(150)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setBrush(QColor(C.PRESSED if self.selected else C.FIELD))
        p.setPen(QPen(QColor(C.ACCENT if self.selected else C.FIELD_BORDER),
                      1.4 if self.selected else 1.0))
        p.drawRoundedRect(r, 4, 4)
        f = QFont(self.font())
        f.setPointSizeF(9.4)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(C.TEXT))
        p.drawText(QRectF(8, 5, self.width() - 14, 18),
                   Qt.AlignLeft | Qt.AlignVCenter, self.title)
        f2 = QFont(self.font())
        f2.setPointSizeF(8.2)
        p.setFont(f2)
        p.setPen(QColor(C.TEXT_FAINT))
        p.drawText(QRectF(8, 23, self.width() - 14, 14),
                   Qt.AlignLeft | Qt.AlignVCenter, self.sub)
        p.end()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            cb = getattr(self, "clicked", None)
            if cb is not None:
                cb()


class CanvasOptionCombo(NoWheelCombo):
    """Show a themed disclosure chevron even when the Qt style hides native arrows."""

    def __init__(self, label):
        super().__init__()
        self.setAccessibleName(label)
        self.setStyleSheet("QComboBox::drop-down { width: 24px; }"
                           "QComboBox::down-arrow { image: none; width: 0; height: 0; }")

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, self)
        center = QPointF(arrow.center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(C.TEXT_DIM), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(QPolygonF([center + QPointF(-4, -1.5), center + QPointF(0, 2.5),
                                        center + QPointF(4, -1.5)]))
        painter.end()


class NewDocDialog(QDialog):
    PRESETS = [
        ("1920 × 1080", 1920, 1080, "屏幕 / 全高清"),
        ("1080 × 1080", 1080, 1080, "方形 · 社交"),
        ("1080 × 1920", 1080, 1920, "竖屏 · 手机"),
        ("2048 × 2048", 2048, 2048, "方图大画布"),
        ("2560 × 1440", 2560, 1440, "2K 屏"),
        ("3840 × 2160", 3840, 2160, "4K 屏"),
        ("3508 × 2480", 3508, 2480, "A4 横 · 300dpi"),
        ("2480 × 3508", 2480, 3508, "A4 竖 · 300dpi"),
        ("7680 × 4320", *UHD_8K, "8K 超高清"),
    ]
    PIXEL_PRESETS = [
        ("32 × 32", 32, 32, "精灵"),
        ("8 × 8", 8, 8, "小图块"),
        ("16 × 16", 16, 16, "图标"),
        ("64 × 64", 64, 64, "角色"),
        ("128 × 128", 128, 128, "头像"),
        ("256 × 144", 256, 144, "横幅"),
        ("320 × 180", 320, 180, "场景"),
        ("512 × 512", 512, 512, "方形插画"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建画布")
        self.setFixedWidth(392)
        bind_style(self, lambda: (f"QDialog {{ background: {C.DOCK}; }}"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        title = QLabel("新建画布")
        f = QFont(title.font())
        f.setPointSizeF(11)
        f.setBold(True)
        title.setFont(f)
        lay.addWidget(title)

        # 画布名称：会显示在文档标签上，之后「另存为」也用这个名字
        self.name = QLineEdit()
        self.name.setPlaceholderText("画布名称（显示在标签上，可留空）")
        self.name.setFixedHeight(26)
        bind_style(self.name, lambda: (f"QLineEdit {{ background: {C.FIELD}; color: {C.TEXT}; border: 1px solid "
            f"{C.FIELD_BORDER}; border-radius: 4px; padding: 0 8px; font-size: 12px; }}"
            f"QLineEdit:focus {{ border-color: {C.ACCENT}; }}"))
        lay.addWidget(self.name)

        self.mode = CanvasOptionCombo("画布模式")
        self.mode.addItems(["普通", "像素画"])
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("模式"))
        mode_row.addWidget(self.mode, 1)
        lay.addLayout(mode_row)
        self.size_limits = QLabel()
        bind_style(self.size_limits, lambda: (f"color: {C.TEXT_DIM}; font-size: 11px;"))
        lay.addWidget(self.size_limits)

        pick = QLabel("选一个常用尺寸（也可以直接改下面的宽高）")
        bind_style(pick, lambda: (f"color: {C.TEXT_FAINT}; font-size: 10px;"))
        lay.addWidget(pick)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.tiles = []
        for i, (name, _w, _h, sub) in enumerate(self.PRESETS):
            tile = SizeTile(name, sub)
            self.tiles.append(tile)
            grid.addWidget(tile, i // 2, i % 2, 1, 2 if i == len(self.PRESETS) - 1 else 1)
        lay.addLayout(grid)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setSpacing(8)
        self.w = QSpinBox()
        self.h = QSpinBox()
        self.w.setAccessibleName("宽度（像素）")
        self.h.setAccessibleName("高度（像素）")
        self.w.valueChanged.connect(self._manual)
        self.h.valueChanged.connect(self._manual)
        form.addRow("宽度（px）", self.w)
        form.addRow("高度（px）", self.h)
        self.bg = CanvasOptionCombo("画布背景")
        self.bg.addItems(["白色", "透明"])
        form.addRow("背景", self.bg)
        lay.addLayout(form)

        btns = QDialogButtonBox()
        ok = QPushButton("创建")
        ok.setObjectName("primary")
        cancel = QPushButton("取消")
        btns.addButton(ok, QDialogButtonBox.AcceptRole)
        btns.addButton(cancel, QDialogButtonBox.RejectRole)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        lay.addWidget(btns)

        self._pixel_mode = None
        self._mode_index = None
        self._dimensions = {}
        self.mode.currentIndexChanged.connect(self._set_mode)
        self._set_mode(0)

    def _set_mode(self, index):
        if self._mode_index is not None:
            self._dimensions[self._mode_index] = (self.w.value(), self.h.value())
        self._mode_index = index
        pixel_mode = index == 1
        self._pixel_mode = pixel_mode
        lo, hi = CANVAS_SIZE_LIMITS[pixel_mode]
        for box in (self.w, self.h):
            box.setRange(lo, hi)
        self.size_limits.setText(f"宽、高各 {lo:,}–{hi:,} 像素")
        presets = self.PIXEL_PRESETS if pixel_mode else self.PRESETS
        width, height = self._dimensions.get(index, presets[0][1:3])
        selected = None
        for i, tile in enumerate(self.tiles):
            tile.setVisible(i < len(presets))
        for tile, (name, w, h, sub) in zip(self.tiles, presets):
            tile.title, tile.sub = name, sub
            tile.clicked = lambda ww=w, hh=h, tt=tile: self._pick_preset(ww, hh, tt)
            if (width, height) == (w, h):
                selected = tile
        self._pick_preset(width, height, selected)
        if self.isVisible():
            self.adjustSize()

    def _pick_preset(self, w, h, tile):
        for t in self.tiles:
            t.selected = (t is tile)
            t.update()
        for box, v in ((self.w, w), (self.h, h)):
            box.blockSignals(True)
            box.setValue(v)
            box.blockSignals(False)

    def _manual(self, *_):
        # 手改了宽高就不算预设了
        for t in self.tiles:
            if t.selected:
                t.selected = False
                t.update()

    def values(self):
        bg = QColor(255, 255, 255, 255) if self.bg.currentIndex() == 0 else QColor(0, 0, 0, 0)
        name = (self.name.text() or "").strip() or "未命名"
        return self.w.value(), self.h.value(), bg, name, self._pixel_mode

class MainWindow(QWidget):
    # 从标签拖出来的独立窗口：不参与「记住窗口大小 / 布局」那套设置
    _secondary = False
    # 最后一个文档被搬走时，关窗口不要弹「还有未保存的修改」
    _force_close = False
    # 标题栏拖动的落点提示（拖到别的窗口标签条上会亮）
    _dock_target = None

    def __init__(self, secondary: bool = False, *, initial_doc=None, return_to_start=None,
                 editor_handoff=None):
        super().__init__()
        self._secondary = bool(secondary)
        self._return_to_start = return_to_start
        self._editor_handoff = editor_handoff
        self.preferences = Preferences(self._qsettings())
        self.keys = self.preferences.keys
        self._shortcut_actions = {}
        # 画布旋转的撤销：一次拖动 / 一次快捷键 = 一步
        self._rot_before = None
        self._rot_timer = QTimer(self)
        self._rot_timer.setSingleShot(True)
        self._rot_timer.setInterval(450)      # Alt+滚轮连转，停下来再合并成一步
        self._rot_timer.timeout.connect(self._commit_view_rotation)
        self._held_shortcuts = {}
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1000, 760)
        self.resize(1440, 900)
        bind_style(self, lambda: (f"background: {C.DOCK};"))
        self.doc = (initial_doc if initial_doc is not None else
                    self.make_blank_doc(DEFAULT_W, DEFAULT_H, QColor(255, 255, 255, 255)))
        self.docs = [self.doc]
        self.doc_index = 0
        self._views = {}          # 文档的视图缩放、角度、中心和适配状态
        self.brush = Brush()
        self.current_tool = "brush"
        # 洋葱皮是「看图的习惯」而不是文档属性：窗口里存一份，切文档时同步给每份文档
        self._onion = False
        self._onion_dim = 0.35
        self._refwin = None          # 参考图窗口（第一次点菜单才创建）
        self._zoom_target = "canvas"  # 缩放快捷键作用在谁身上：canvas / ref
        self._normal_split_states = None
        self._normal_inspector_tab = 0
        self._layout_ready = False
        self._layout_session_key, self._layout_session = self._workspace_session()
        self._normal_tool = None
        self._eyedropper_press = None
        self._eyedropper_timer = QTimer(self)
        self._eyedropper_timer.setSingleShot(True)
        self._eyedropper_timer.setInterval(280)
        self._eyedropper_timer.timeout.connect(self._activate_temporary_eyedropper)
        self._filter_state = None     # 滤镜预览状态（None = 没在预览）
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(50)
        self._filter_timer.timeout.connect(self._filter_refresh)
        self._filter_job = None
        self._filter_poll = QTimer(self)
        self._filter_poll.setInterval(12)
        self._filter_poll.timeout.connect(self._finish_filter_preview)
        self._syncing_brush_sliders = False
        # 文字颜色 + 它自己的一排「最近使用」（跟颜色面板那份分开存）
        self._text_store = RecentStore("color/recent_text", 8)
        self._text_recent = self._text_store.load()
        self._text_color_saved = QColor(
            self._qsettings().value("text/color", "#141414"))
        self._build_ui()
        self._build_actions()
        self._bind()
        self._restore_window_state()
        self._restore_prefs()
        self._set_pixel_workspace(self.doc.pixel_art)
        if self.doc.pixel_art and self.current_tool in PIXEL_HIDDEN_TOOLS:
            self.rail.select("brush")
        self._sync_stroke_controls()
        self.apply_preferences(self.preferences)
        QApplication.instance().installEventFilter(self)
        self._bind_layout_save()
        # 首帧自适应画布。注意：拖出独立窗口时文档会带着自己的缩放进来，
        # 这一下 fit 会把刚还原的缩放冲掉（用户反馈「拖进去画布位置变了」），
        # 所以拖出时用 _skip_initial_fit 跳过。
        self._skip_initial_fit = False
        QTimer.singleShot(0, self._initial_fit)

    def _initial_fit(self):
        """首帧自适应画布（拖出窗口时跳过，别把文档自带的缩放冲掉）。"""
        if self._skip_initial_fit:
            self._skip_initial_fit = False
            return
        self.canvas.fit()

    def _bind_layout_save(self):
        """工作区一改就（防抖 600ms）存盘，关掉软件再打开还是上次的样子。"""
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(600)
        self._layout_timer.timeout.connect(self._save_window_state)
        for key in self.SPLIT_KEYS:
            sp = getattr(self, key, None)
            if sp is not None:
                sp.splitterMoved.connect(lambda *_: self._layout_timer.start())
        for sec in (self.color_panel, self.brush_panel):
            try:
                sec.chev.clicked.connect(lambda *_: self._layout_timer.start())
            except Exception:
                pass
        self.inspector_tabs.currentChanged.connect(lambda _: self._layout_timer.start())

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶部菜单条
        bar = QWidget()
        bar.setFixedHeight(26)
        bind_surface(bar, "CHROME")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(2, 0, 8, 0)
        bl.setSpacing(2)
        self.menu_holder = bl
        root.addWidget(bar)

        # 选项栏（高度可拖：顶栏 ↔ 画布）
        self.options_bar = QWidget()
        self.options_bar.setMinimumHeight(30)
        self.options_bar.setMaximumHeight(110)
        bind_surface(self.options_bar, "CHROME")
        bar_lay = QVBoxLayout(self.options_bar)
        bar_lay.setContentsMargins(0, 0, 0, 0)
        bar_lay.setSpacing(0)
        self.options_inner = QWidget()
        self.options_layout = QHBoxLayout(self.options_inner)
        self.options_layout.setContentsMargins(10, 0, 10, 0)
        self.options_layout.setSpacing(5)
        bar_lay.addStretch(1)                       # 拖高以后内容仍然居中
        # 选项和右侧常驻按钮必须同处**一行**：bar_lay 是 QVBoxLayout，
        # 直接把按钮 addWidget 进来会掉到第二行去（第一版就这么翻的车）。
        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(0)
        row_lay.addWidget(self.options_inner, 1)
        self.canvas = Canvas(self.doc, use_gpu=bool(QApplication.instance().property("udraw_gpu_canvas")))
        # Alt+滚轮旋转也要能撤销：画布先发「要转了」，窗口记下起点
        self.canvas.rotationRequested.connect(self._on_rotation_requested)
        row_lay.addWidget(self._build_rotation_controls(), 0)
        row_lay.addWidget(self._build_sel_tools(), 0)
        bar_lay.addWidget(row)
        bar_lay.addStretch(1)

        # 中部
        mid = QWidget()
        ml = QHBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(0)

        self.rail = ToolRail()
        ml.addWidget(self.rail)

        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.strip = DocStrip()
        cl.addWidget(self.strip)
        # 画笔参数面板（放右栏）
        self.brush_panel = BrushPanel(self.brush)
        # 画布下方：画笔预设条（只挑笔，参数在右栏）
        self.preset_bar = PresetBar(self.brush_panel)
        self.brush_panel.bar = self.preset_bar
        # 关键：画布与右侧笔刷面板必须共用同一个 Brush 对象，
        # 否则面板/选项栏上的参数永远传不到实际落笔的引擎里。
        self.canvas.brush = self.brush
        # 橡皮 / 涂抹的笔尖参数是分开存的，读回上次调好的样子
        self._restore_tool_brushes()
        if self._text_color_saved.isValid():
            self.canvas.text_color = QColor(self._text_color_saved)
        # 文字工具编辑时点选项栏改字体/字号不算「离开」，别急着落字
        self.canvas.text_keep_parent = self.options_bar
        # 上下可拖：画布 ←→ 画笔工作区
        self.canvas_split = QSplitter(Qt.Vertical)
        self.canvas_split.setChildrenCollapsible(False)
        self.canvas_split.setHandleWidth(4)
        self.canvas_split.addWidget(self.canvas)
        self.canvas_split.addWidget(self.preset_bar)
        self.canvas_split.setStretchFactor(0, 1)
        self.canvas_split.setStretchFactor(1, 0)
        self.canvas_split.setSizes([520, PresetBar.DEFAULT_HEIGHT])
        cl.addWidget(self.canvas_split, 1)

        # 右侧面板：颜色 + 画笔（可上下滚动） / 图层
        dock = QWidget()
        dock.setMinimumWidth(248)
        bind_surface(dock, "DOCK")
        dl = QVBoxLayout(dock)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)

        # 一律带 parent 建：无父控件的面板在构造期间只要有子控件调了 show()，
        # 就会自己变成一个独立小窗口闪一下（启动时那个 215×193 的小窗就是这么来的）。
        self.color_panel = ColorPanel(self)
        self.layers_panel = LayersPanel(self)

        inspector = QWidget()
        il = QVBoxLayout(inspector)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(0)
        self.stroke_controls = self._build_stroke_controls()
        self.inspector_tabs = QTabBar()
        self.inspector_tabs.setAccessibleName("工作区面板")
        self.inspector_tabs.setExpanding(True)
        self.inspector_tabs.setDrawBase(False)
        bind_style(self.inspector_tabs, lambda: (
            f"QTabBar {{ background: {C.TAB_STRIP}; }}"
            f"QTabBar::tab {{ color: {C.TEXT_DIM}; font-size: 12px; min-height: 28px;"
            "padding: 0 8px; border-bottom: 2px solid transparent; }"
            f"QTabBar::tab:selected {{ color: {C.TEXT}; border-bottom-color: {C.ACCENT}; }}"
            f"QTabBar::tab:hover {{ background: {C.HOVER}; }}"
        ))
        pages = self.inspector_pages = QStackedWidget()
        for label, panel in (("颜色", self.color_panel), ("工具参数", self.brush_panel)):
            self.inspector_tabs.addTab(label)
            self.inspector_tabs.setTabToolTip(pages.count(), label)
            panel.title_label.hide()
            panel.chev.hide()
            # Some panels have contextual commands in their header.
            if panel is self.color_panel:
                panel.head_layout.parentWidget().hide()
            pages.addWidget(panel)
        self.inspector_tabs.currentChanged.connect(pages.setCurrentIndex)
        il.addWidget(self.inspector_tabs)
        il.addWidget(pages, 1)
        il.addWidget(self.stroke_controls)

        # Keep layers visible while looking at other tool settings.
        self.dock_split = QSplitter(Qt.Vertical)
        self.dock_split.setChildrenCollapsible(False)
        self.dock_split.setHandleWidth(4)
        self.dock_split.addWidget(inspector)
        self.dock_split.addWidget(self.layers_panel)
        self.dock_split.setStretchFactor(0, 0)
        self.dock_split.setStretchFactor(1, 1)
        self.dock_split.setSizes([310, 280])
        self.brush_panel.setMinimumHeight(150)
        self.layers_panel.setMinimumHeight(167)
        dl.addWidget(self.dock_split)

        # 左右可拖：画布 ←→ 右面板（像原版那样自己调宽度）
        self.main_split = QSplitter(Qt.Horizontal)
        self.main_split.setChildrenCollapsible(False)
        self.main_split.setHandleWidth(4)
        self.main_split.addWidget(center)
        self.main_split.addWidget(dock)
        self.main_split.setStretchFactor(0, 1)
        self.main_split.setStretchFactor(1, 0)
        self.main_split.setSizes([1000, 282])

        # 左右可拖：左侧工具栏 ←→ 画布
        self.left_split = QSplitter(Qt.Horizontal)
        self.left_split.setChildrenCollapsible(False)
        self.left_split.setHandleWidth(4)
        self.left_split.addWidget(self.rail)
        self.left_split.addWidget(self.main_split)
        self.left_split.setStretchFactor(0, 0)
        self.left_split.setStretchFactor(1, 1)
        self.left_split.setSizes([42, 1200])
        ml.addWidget(self.left_split, 1)

        # 上下可拖：顶部选项栏 ←→ 画布
        self.top_split = QSplitter(Qt.Vertical)
        self.top_split.setChildrenCollapsible(False)
        self.top_split.setHandleWidth(4)
        self.top_split.addWidget(self.options_bar)
        self.top_split.addWidget(mid)
        self.top_split.setStretchFactor(0, 0)
        self.top_split.setStretchFactor(1, 1)
        self.top_split.setSizes([30, 800])
        root.addWidget(self.top_split, 1)

        # 状态栏
        self.status = QStatusBar()
        self.status.setFixedHeight(28)
        self.status.setSizeGripEnabled(False)
        root.addWidget(self.status)
        self.hint = QLabel("就绪")
        bind_style(self.hint, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px; padding-left: 8px;"))
        self.status.addWidget(self.hint)
        self.pos_label = QLabel("x: —   y: —")
        bind_style(self.pos_label, lambda: (f"color: {C.TEXT_DIM}; font-size: 11px; padding-left: 14px;"))
        self.status.addWidget(self.pos_label)

        self.pressure_label = QLabel("笔压")
        bind_style(self.pressure_label, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px;"))
        self.status.addPermanentWidget(self.pressure_label)
        self.pressure_bar = PressureBar()
        self.status.addPermanentWidget(self.pressure_bar)
        self.pressure_val = QLabel("—")
        self.pressure_val.setFixedWidth(34)
        bind_style(self.pressure_val, lambda: (f"color: {C.TEXT_DIM}; font-size: 11px;"))
        self.status.addPermanentWidget(self.pressure_val)

        self.layer_count = QLabel("1 图层")
        bind_style(self.layer_count, lambda: (f"color: {C.TEXT_DIM}; font-size: 11px; padding: 0 10px;"))
        self.status.addPermanentWidget(self.layer_count)

        self.zoom_label = QLabel("100%")
        bind_style(self.zoom_label, lambda: (f"color: {C.TEXT}; font-size: 11px; padding: 0 12px;"))
        self.status.addPermanentWidget(self.zoom_label)

        self._build_options()
        QTimer.singleShot(0, self.canvas.warm_brush_cache)
        self.layers_panel.controller = self
        self.layers_panel.set_document(self.doc)
        self.rail.select("brush")
        self._refresh_title()
        # 分隔条样式：窗口级一次下发（以前 5 个分栏各设一次，每次都要重新 polish
        # 整棵子树，合计 86ms；这样只要 17ms，新建窗口 / 拖出独立窗口都更快）
        bind_style(self, lambda: (f"MainWindow {{ background: {C.DOCK}; }}"
            f"QSplitter::handle {{ background: #3C3C3C; }}"
            f"QSplitter::handle:hover {{ background: #4E4E4E; }}"
            f"QSplitter::handle:pressed {{ background: {C.ACCENT}; }}"
            f"QSplitter::handle:vertical {{ height: 4px; }}"
            f"QSplitter::handle:horizontal {{ width: 4px; }}"))
        self.hint.setText("提示：画笔 / 橡皮 / 涂抹的选项栏里有「对称」下拉，选中即开镜像绘图；"
                          "图层右键可新建组 / 解散组；背景层固定在最底层，铺满画布的色块"
                          "拖动时会自动吸附对齐")

    def _build_rotation_controls(self):
        controls = QWidget()
        self.rotation_bar = controls
        lay = QHBoxLayout(controls)
        lay.setContentsMargins(6, 0, 9, 0)
        lay.setSpacing(6)
        lay.addWidget(QLabel("画布旋转"))
        self.rotation_slider = _RotationSlider()
        self.rotation_slider.setRange(-180, 180)
        self.rotation_slider.setFixedWidth(105)
        self.rotation_slider.setAccessibleName("画布角度")
        self.rotation_slider.valueChanged.connect(self.canvas.set_view_angle)
        # 一次拖动 = 一步撤销：按下记下角度，松手才记进撤销栈
        self.rotation_slider.pressed.connect(self._begin_view_rotation)
        self.rotation_slider.released.connect(self._commit_view_rotation)
        lay.addWidget(self.rotation_slider)
        return controls

    def _qsettings(self):
        # 键名沿用旧的 PhotoCraftDraw：改名 U Draw 后，用户原有的窗口尺寸、
        # 面板布局、最近文件仍能读回来，不会像第一次启动那样重置。
        return QSettings("PhotoCraftDraw", "PhotoCraftDraw")

    # 右侧面板改版后，旧的分栏比例会把画笔面板压得太窄，这里只在版本一致时恢复
    # v11：预设区去掉了分类标签、末尾多了「新建画笔」格子，旧比例会把格子挤成一条缝
    LAYOUT_VERSION = 14
    PRESET_HEIGHT_VERSION = 2

    SPLIT_KEYS = ("main_split", "dock_split", "left_split", "top_split",
                  "canvas_split")

    @staticmethod
    def _workspace_session():
        if not getattr(sys, "frozen", False):
            return "", ""
        try:
            stamp = Path(sys.executable).with_name("workspace-install.stamp").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            stamp = ""
        if stamp:
            return "workspace/install_stamp", stamp
        return "workspace/portable_version", APP_VERSION

    def _splitter_defaults(self, sp):
        """各分栏的默认尺寸（「复位工作区」用）。"""
        if sp is self.main_split:
            return [1000, 282]
        if sp is self.dock_split:
            available = sp.height() - sp.handleWidth() * (sp.count() - 1)
            color = self.color_panel.preferred_height(available)
            shortcuts = 0 if self.stroke_controls.isHidden() else self.stroke_controls.sizeHint().height()
            inspector = max(230, color + self.inspector_tabs.sizeHint().height() + shortcuts)
            return [inspector, max(167, available - inspector)]
        if sp is self.canvas_split:
            total = sp.height() - sp.handleWidth()
            brushes = (25 if self.preset_bar._collapsed else
                       min(PresetBar.DEFAULT_HEIGHT, max(122, round(total * .23))))
            return [max(240, total - brushes), brushes]
        if sp is self.left_split:
            return [42, 1200]
        if sp is self.top_split:
            return [30, 800]
        return sp.sizes()

    def _restore_window_state(self):
        if getattr(self, "_secondary", False):
            return          # 独立窗口用默认大小，别把主窗口的位置抄过来
        st = self._qsettings()
        fresh = self._layout_session_key and st.value(self._layout_session_key) != self._layout_session
        if fresh or st.value("window/layout_version", 0, type=int) != self.LAYOUT_VERSION:
            return
        geo = st.value("window/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        restore_preset_size = (st.value("window/preset_height_version", 0, type=int)
                               == self.PRESET_HEIGHT_VERSION)
        expanded = (st.value("window/presets_expanded_height", PresetBar.DEFAULT_HEIGHT, type=int)
                    if restore_preset_size else PresetBar.DEFAULT_HEIGHT)
        if expanded >= self.preset_bar._min_h:
            self.preset_bar._hint_h = expanded
            self.preset_bar._hint_real = True
        # 折叠状态要先恢复：它会改分栏高度，晚于 setSizes 就会把比例冲掉
        val = st.value("window/collapsed_presets")
        if val is not None:
            self.preset_bar.set_collapsed(str(val).lower() in ("true", "1"))
        tab = st.value("window/inspector_tab", 0, type=int)
        if 0 <= tab < self.inspector_tabs.count():
            self.inspector_tabs.setCurrentIndex(tab)
        for key in self.SPLIT_KEYS:
            if key == "canvas_split" and not restore_preset_size:
                continue
            sp = getattr(self, key, None)
            data = st.value("window/" + key)
            if sp is not None and data is not None:
                sp.restoreState(data)
        self._layout_ready = True

    def showEvent(self, event):
        super().showEvent(event)
        if not self._layout_ready:
            self.layout().activate()
            self._apply_workspace_defaults()
            self._layout_ready = True
            self._save_window_state()

    def _save_window_state(self):
        if self._secondary or not self._layout_ready:
            return          # 独立窗口不写「主窗口大小 / 布局」，免得把主窗口的设置冲掉
        st = self._qsettings()
        st.setValue("window/geometry", self.saveGeometry())
        for key in self.SPLIT_KEYS:
            sp = getattr(self, key, None)
            if sp is not None:
                normal = self._normal_split_states or {}
                st.setValue("window/" + key, normal[key] if key in normal else sp.saveState())
        st.setValue("window/collapsed_presets", self.preset_bar._collapsed)
        tab = self._normal_inspector_tab if self._normal_split_states else self.inspector_tabs.currentIndex()
        st.setValue("window/inspector_tab", tab)
        presets_h = (self.preset_bar._hint_h if self.preset_bar._collapsed or self.preset_bar.isHidden()
                     else self.preset_bar.height())
        st.setValue("window/presets_expanded_height", presets_h)
        st.setValue("window/layout_version", self.LAYOUT_VERSION)
        st.setValue("window/preset_height_version", self.PRESET_HEIGHT_VERSION)
        if self._layout_session_key:
            st.setValue(self._layout_session_key, self._layout_session)
        st.sync()

    # ------------------------------------------------------------ 使用偏好
    # 这些是「关掉软件再打开应该还是老样子」的东西：颜色、当前工具、对称、
    # 形状参数、文字参数、模拟压感 / 移动自动选择。
    def set_smooth_zoom(self, on: bool):
        """放大时是否始终平滑插值（默认关 = 400% 以下自动平滑）。"""
        self.canvas.smooth_zoom = bool(on)
        self.canvas.update()
        self.hint.setText("放大显示：始终平滑（任何倍率边缘都不会出现阶梯）" if on
                          else "放大显示：按画布分辨率和倍率自动平滑")

    # ------------------------------------------------------------ 视图状态同步
    def _sync_view_actions(self):
        """把「洋葱皮」的开关状态同步到菜单项和图层面板按钮。"""
        a = getattr(self, "a_onion", None)
        if a is not None:
            a.setChecked(bool(self._onion))
        panel = getattr(self, "layers_panel", None)
        if panel is not None and hasattr(panel, "set_onion"):
            panel.set_onion(self._onion)

    # ------------------------------------------------------------ 缩放路由
    def _zoom_on_ref(self) -> bool:
        return (self._zoom_target == "ref" and self._refwin is not None
                and self._refwin.isVisible())

    def zoom_step(self, up: bool):
        """Ctrl+= / Ctrl+-：作用在最后点击的那个窗口上。"""
        if self._zoom_on_ref():
            self._refwin.zoom_step(up)
        else:
            self.canvas.zoom_step(up)

    def zoom_fit(self):
        """Ctrl+0。"""
        if self._zoom_on_ref():
            self._refwin.fit_window()
        else:
            self.fit_view()

    def zoom_100(self):
        """Ctrl+1。"""
        if self._zoom_on_ref():
            self._refwin.zoom_100()
        else:
            self.canvas.set_zoom(1.0)

    def open_reference(self):
        """参考图窗口：浮在画布上方，临摹时对着看。"""
        if self._refwin is None:
            self._refwin = ReferenceWindow(self)
            self._refwin.closed.connect(self._on_reference_closed)
            # 点了参考图窗口 → 缩放快捷键切到参考图
            self._refwin.activated.connect(
                lambda: setattr(self, "_zoom_target", "ref"))
        self._refwin.show()
        self._refwin.raise_()
        self._refwin.activateWindow()
        self.hint.setText("参考图窗口：把图片拖进去，或点左上角载入　"
                          "滚轮缩放 · Ctrl+滚轮调透明度 · 双击标题栏适配")

    def _on_reference_closed(self):
        self._zoom_target = "canvas"
        self.hint.setText("参考图窗口已关闭　视图 → 参考图窗口 可以再打开")

    def toggle_onion(self, on: bool):
        """洋葱皮：当前图层正常，其余图层压暗。纯显示效果，不影响导出。"""
        self._onion = bool(on)
        for d in self.docs:
            d.onion = self._onion
            d.onion_dim = self._onion_dim
        self.canvas.update()
        self._sync_view_actions()
        if self._onion:
            self.hint.setText(
                f"洋葱皮已开：当前图层正常，其余图层压暗到 {round(self._onion_dim * 100)}%"
                "（导出 / PSD 不受影响）")
        else:
            self.hint.setText("洋葱皮已关，所有图层恢复正常显示")

    def set_onion_dim(self, v: float):
        self._onion_dim = max(0.05, min(0.95, float(v)))
        for d in self.docs:
            d.onion_dim = self._onion_dim
        if self._onion:
            self.canvas.update()

    def _save_prefs(self):
        st = self._qsettings()
        c = self.canvas
        st.setValue("color/fg", QColor(c.color).name())
        st.setValue("color/bg", QColor(c.secondary).name())
        st.setValue("tool/current", self._normal_tool or self.current_tool)
        st.setValue("sym/mode", str(c.symmetry.get("mode", "off")))
        st.setValue("sym/count", int(c.symmetry.get("count", 6)))
        st.setValue("shape/fill", bool(c.shape_fill))
        st.setValue("shape/width", float(c.shape_width))
        st.setValue("shape/pixel_width", c.pixel_shape_width)
        st.setValue("text/size", float(c.text_size))
        st.setValue("text/family", str(c.text_family))
        st.setValue("text/align", str(c.text_align))
        st.setValue("text/bold", bool(c.text_bold))
        st.setValue("text/italic", bool(c.text_italic))
        st.setValue("canvas/simulate_pressure", bool(c.simulate_pressure))
        st.setValue("canvas/smooth_zoom", bool(c.smooth_zoom))
        st.setValue("canvas/wheel_pan", bool(c.wheel_pan))
        st.setValue("view/onion", bool(self._onion))
        st.setValue("view/onion_dim", float(self._onion_dim))
        st.setValue("move/auto_select", bool(c.move_auto_select))
        st.sync()

    def _restore_prefs(self):
        st = self._qsettings()
        c = self.canvas

        def _flag(key, default=False):
            v = st.value(key)
            if v is None:
                return default
            return str(v).lower() in ("true", "1")

        def _num(key, default, cast=float):
            v = st.value(key)
            if v is None:
                return default
            try:
                return cast(v)
            except (TypeError, ValueError):
                return default

        # 前景 / 背景色
        for key, setter in (("color/fg", "fg"), ("color/bg", "bg")):
            raw = st.value(key)
            if not raw:
                continue
            col = QColor(raw)
            if not col.isValid():
                continue
            if setter == "fg":
                self.color_panel.set_color(col)      # 会走 _on_color 同步到画布
            else:
                c.secondary = QColor(col)
                self.rail.set_bg(c.secondary)

        # 形状 / 文字 / 开关
        c.shape_fill = _flag("shape/fill", c.shape_fill)
        c.shape_width = max(0.5, min(200.0, _num("shape/width", c.shape_width)))
        c.pixel_shape_width = max(1, min(200, _num("shape/pixel_width", 1, int)))
        c.text_size = max(4.0, min(400.0, _num("text/size", c.text_size)))
        fam = st.value("text/family")
        if isinstance(fam, str) and fam:
            c.text_family = fam
        align = st.value("text/align")
        if isinstance(align, str) and align in ("left", "center", "right"):
            c.text_align = align
        c.text_bold = _flag("text/bold", c.text_bold)
        c.text_italic = _flag("text/italic", c.text_italic)
        c.simulate_pressure = _flag("canvas/simulate_pressure", c.simulate_pressure)
        c.move_auto_select = _flag("move/auto_select", c.move_auto_select)
        c.smooth_zoom = _flag("canvas/smooth_zoom", False)
        if hasattr(self, "a_smooth"):
            self.a_smooth.setChecked(c.smooth_zoom)
        c.wheel_pan = _flag("canvas/wheel_pan")
        self.a_wheel_pan.setChecked(c.wheel_pan)
        c.rotation_step = max(1, min(180, _num("canvas/rotation_step", 15, int)))

        # 洋葱皮：窗口级偏好，切文档时再同步给每份文档
        self._onion = _flag("view/onion", False)
        self._onion_dim = max(0.05, min(0.95, _num("view/onion_dim", 0.35)))
        for d in self.docs:
            d.onion = self._onion
            d.onion_dim = self._onion_dim
        self._sync_view_actions()
        self.canvas.update()

        # 对称：只恢复模式 / 份数，轴心还是用当前画布的中心
        mode = st.value("sym/mode")
        if isinstance(mode, str) and mode in SYM_MODES:
            c.symmetry["mode"] = mode
            c.symmetry["count"] = max(2, min(24, _num("sym/count", 6, int)))
            c.symmetry["guides"] = mode != "off"
            self._sync_sym_bar()

        # 当前工具：放在最后（它会重建选项栏、切面板绑定）
        tool = st.value("tool/current")
        if isinstance(tool, str) and tool in TOOL_NAMES and tool != self.current_tool:
            self.rail.select(tool)

    # ------------------------------------------------------------ 菜单/动作
    def _act(self, text, slot, command=None, checkable=False):
        a = QAction(text, self)
        if command:
            self._shortcut_actions[command] = (a, text)
        if checkable:
            a.setCheckable(True)
        a.triggered.connect(slot)
        self.addAction(a)
        return a

    def _build_actions(self):
        m_file = QMenu("文件", self)
        a_new = self._act("新建…", self.new_document, "新建画布")
        a_open = self._act("打开项目…", self.open_project, "打开项目")
        a_import = self._act("打开图片为新文档…", self.import_image, "打开图片")
        a_import_layer = self._act("导入图片为图层…", self.import_image_as_layer)
        a_save = self._act("保存", self.save_project, "保存")
        a_saveas = self._act("另存为…", self.save_project_as, "另存为")
        a_export = self._act("导出 PNG / JPG…", self.export, "导出图片")
        a_export_layer = self._act("导出单个图层为 PNG…", lambda: self.export_single_layer())
        a_psd = self._act("导出 PSD 工程（分层）…", self.export_psd_file)
        a_close = self._act("关闭当前文档", lambda: self._close_doc(self.doc_index), "关闭文档")
        a_quit = self._act("退出", self.close, "退出")
        for w in (a_new, a_open, a_import, a_import_layer):
            m_file.addAction(w)
        m_file.addSeparator()
        for w in (a_save, a_saveas, a_export, a_export_layer, a_psd):
            m_file.addAction(w)
        m_file.addSeparator()
        m_file.addAction(a_close)
        m_file.addSeparator()
        m_file.addAction(a_quit)

        m_edit = QMenu("编辑", self)
        self.a_undo = self._act("撤销", self.undo, "撤销")
        self.a_redo = self._act("重做", self.redo, "重做")
        a_tf = self._act("自由变换…", self.free_transform, "自由变换")
        a_clear = self._act("清除图层内容", self.clear_area, "清除内容")
        # 快捷键只做展示、不注册成 QAction：否则在图层改名输入框里按回退键
        # 会先被窗口级快捷键截走，把整层删掉。实际处理在 keyPressEvent 里，
        # 那里会先判断焦点是不是在输入框（_typing）。
        a_fill = self._act("用前景色填充", self.fill_foreground, "用前景色填充")
        m_edit.addAction(self.a_undo)
        m_edit.addAction(self.a_redo)
        m_edit.addSeparator()
        a_cut = self._act("剪切", self.cut_selection, "剪切")
        a_copy = self._act("复制", self.copy_selection, "复制")
        a_paste = self._act("粘贴为新图层", self.paste_clipboard, "粘贴")
        a_move_layer = self._act("将选区移到新图层", self.move_to_new_layer, "移到新层")
        m_edit.addAction(a_cut)
        m_edit.addAction(a_copy)
        m_edit.addAction(a_paste)
        m_edit.addSeparator()
        m_edit.addAction(a_move_layer)
        m_edit.addSeparator()
        m_edit.addAction(a_tf)
        m_edit.addAction(a_clear)
        m_edit.addAction(a_fill)
        m_edit.addSeparator()
        m_edit.addAction(self._act("设置…", lambda: self.show_settings()))

        m_sel = QMenu("选择", self)
        a_all = self._act("全选像素", self.select_all, "全选")
        a_all_layers = self._act("全选图层", self.layers_panel.select_all_layers, "全选图层")
        a_layer_pixels = self._act("选择当前图层绘制区域", self.select_layer_pixels)
        a_none = self._act("取消选择", self.deselect, "取消选择")
        a_inv = self._act("反选", self.invert_selection, "反选")
        a_tolayer = self._act("把选区内容搬到当前图层", self.move_selection_to_layer)
        for w in (a_all_layers, a_all, a_layer_pixels, a_none, a_inv):
            m_sel.addAction(w)
        m_sel.addSeparator()
        m_sel.addAction(a_tolayer)

        m_layer = QMenu("图层", self)
        a_newlayer = self._act("新建图层", lambda: self.layer_action(1), "新建图层")
        a_dup = self._act("复制图层", lambda: self.layer_action(2), "复制图层")
        a_del = self._act("删除图层", lambda: self.layer_action(3), "删除")
        # 菜单里把实际按键标出来（图层面板接收 Backspace / Delete）
        a_merge = self._act("合并图层", lambda: self.layer_action(4), "合并图层")
        a_up = self._act("上移图层", lambda: self.layer_action(5), "上移图层")
        a_down = self._act("下移图层", lambda: self.layer_action(6), "下移图层")
        a_group = self._act("新建组…", lambda: self.layer_action(7), "新建组")
        a_ungroup = self._act("解散组", self.ungroup, "解散组")
        for w in (a_newlayer, a_dup, a_del):
            m_layer.addAction(w)
        m_layer.addAction(a_all_layers)
        m_layer.addSeparator()
        for w in (a_merge, a_up, a_down):
            m_layer.addAction(w)
        m_layer.addSeparator()
        m_layer.addAction(a_group)
        m_layer.addAction(a_ungroup)

        m_view = QMenu("视图", self)
        # 这四个缩放是「跟随最后点击的窗口」的：点过参考图窗口就作用在参考图上，
        # 点回画布又切回画布；两处都使用统一的快捷键映射。
        a_fit = self._act("适应窗口", self.zoom_fit, "适应窗口")
        a_100 = self._act("实际像素 100%", self.zoom_100, "实际像素")
        a_zin = self._act("放大", lambda: self.zoom_step(True), "放大")
        a_zout = self._act("缩小", lambda: self.zoom_step(False), "缩小")
        for w in (a_fit, a_100, a_zin, a_zout):
            m_view.addAction(w)
        m_view.addSeparator()
        m_view.addAction(self._act("画布逆时针旋转", lambda: self.rotate_canvas(-1), "画布逆时针旋转"))
        m_view.addAction(self._act("画布顺时针旋转", lambda: self.rotate_canvas(1), "画布顺时针旋转"))
        m_view.addAction(self._act("重置画布旋转", self.reset_canvas_rotation, "重置画布旋转"))
        m_view.addAction(self._act("旋转步长设置…", self.configure_rotation_step))
        m_view.addSeparator()
        self.a_wheel_pan = self._act("滚轮平移画布（触摸板兼容）", self.set_wheel_pan,
                                     checkable=True)
        self.a_wheel_pan.setToolTip("兼容把双指滑动识别成滚轮的驱动，Ctrl+滚轮仍可缩放")
        m_view.addAction(self.a_wheel_pan)
        # 放大时的显示方式：默认「像素清晰」（关掉平滑），描线看边缘用这个
        self.a_smooth = QAction("放大时始终平滑显示", self)
        self.a_smooth.setCheckable(True)
        self.a_smooth.setChecked(False)
        self.a_smooth.setToolTip("关（默认）：普通画布在较低倍率自动平滑，高分辨率画布可平滑到更高倍率\n"
                                 "开：任何倍率都平滑，边缘不会出现阶梯（看细节会略糊）")
        self.a_smooth.toggled.connect(self.set_smooth_zoom)
        m_view.addAction(self.a_smooth)

        # 洋葱皮：聚焦当前图层
        m_view.addSeparator()
        self.a_onion = self._act("洋葱皮（聚焦当前图层）", self.toggle_onion,
                                 "洋葱皮", checkable=True)
        m_view.addAction(self.a_onion)

        # 参考图窗口（临摹用）
        self.a_ref = self._act("参考图窗口…", self.open_reference, "参考图窗口")
        m_view.addAction(self.a_ref)

        # 工作区：几块面板都能拖，拖乱了用这一项一键还原
        m_view.addSeparator()
        a_reset = self._act("复位工作区", self.reset_workspace)
        m_view.addAction(a_reset)

        m_filter = QMenu("滤镜", self)
        for _key, _label, _fn, _p in filters.FILTERS:
            if _key == "sharpen":
                continue
            # triggered 会塞一个 checked=False 进来，必须用 checked 占住第一个位置，
            # 否则它会把 _k 的默认值覆盖掉 —— 之前「所有滤镜都没效果、换一个也不变」
            # 就是栽在这：每次都在调 apply_filter(False)。
            m_filter.addAction(
                self._act(_label, lambda checked=False, _k=_key: self.open_filter(_k)))

        m_help = QMenu("帮助", self)
        a_keys = self._act("快捷键一览", self.show_shortcuts)
        a_about = self._act(f"关于 {APP_NAME}", self.show_about)
        m_help.addAction(a_keys)
        m_help.addSeparator()
        m_help.addAction(a_about)

        for menu in (m_file, m_edit, m_sel, m_layer, m_view, m_filter, m_help):
            self.menu_holder.addWidget(self._menu_button(menu))
        # 「赞助」不是下拉菜单，点一下就开：入口要显眼，但不该占用户两下手
        self.support_btn = self._menu_button(None, "赞助", self.show_sponsor)
        self.menu_holder.addWidget(self.support_btn)
        self.menu_holder.addStretch(1)
        brand = QLabel(f"{APP_NAME} · 绘画版")
        bind_style(brand, lambda: (f"color: {C.TEXT_FAINT}; font-size: 10px; padding-right: 4px;"))
        self.menu_holder.addWidget(brand)
        self.menus = (m_file, m_edit, m_sel, m_layer, m_view, m_filter, m_help)

        # 压感的两个开关给纯键盘快捷键（不进菜单，挂在窗口上就能生效）
        self.a_psize = self._act("压感控制大小（开 / 关）",
                                 lambda: self._toggle_pressure("size"), "压感控制大小")
        self.a_popacity = self._act("压感控制浓淡（开 / 关）",
                                    lambda: self._toggle_pressure("opacity"), "压感控制浓淡")

    def _toggle_pressure(self, which: str):
        """Shift+P / Shift+O：不开面板也能切压感。"""
        bp = getattr(self, "brush_panel", None)
        if bp is None or self.doc.pixel_art:
            return
        cb = bp.cb_psize if which == "size" else bp.cb_popacity
        cb.toggle()                  # 触发 toggled -> 写回笔刷
        name = "压感控制大小" if which == "size" else "压感控制浓淡"
        self.hint.setText(self.keys.hint(f"{name}：{'开' if cb.isChecked() else '关'}", name))

    def _menu_button(self, menu: QMenu, title: str = None, slot=None) -> QToolButton:
        b = QToolButton()
        b.setText(title or menu.title())
        if slot is not None:
            b.clicked.connect(slot)
            b.setCursor(Qt.PointingHandCursor)
        else:
            b.setMenu(menu)
            b.setPopupMode(QToolButton.InstantPopup)
        bind_style(b, lambda: ("QToolButton { border: none; background: transparent; color: " + C.TEXT +
            "; padding: 3px 10px; font-size: 12px; }"
            f"QToolButton:hover {{ background: {C.HOVER}; border-radius: 3px; }}"
            f"QToolButton::menu-indicator {{ image: none; }}"))
        return b

    # ------------------------------------------------------------ 选项栏
    def _build_sel_tools(self) -> QWidget:
        """选项栏右侧常驻：剪切 / 复制 / 移到新层。

        这三个以前只在「编辑」菜单里，用户反馈「怎么没有可视化按钮」。
        没有选区时它们作用于整层，所以不存在「点了没反应」的空转状态。
        """
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(3)

        def mk(text, tip, slot, width, command):
            b = QToolButton(box)
            b.setText(text)
            self._set_shortcut_hint(b, command, tip)
            b.setFixedHeight(22)
            b.setFixedWidth(width)
            b.setCursor(Qt.PointingHandCursor)
            bind_style(b, lambda: ("QToolButton { border: 1px solid transparent; border-radius: 3px;"
                f" background: transparent; color: {C.TEXT_DIM}; font-size: 11px;"
                " padding: 0 6px; }"
                f"QToolButton:hover {{ background: {C.HOVER}; color: {C.TEXT}; }}"
                f"QToolButton:pressed {{ background: {C.PRESSED}; }}"))
            b.clicked.connect(lambda _=False: slot())
            lay.addWidget(b)
            return b

        mk("剪切", "剪到新图层并写入剪贴板，可直接拖动",
           self.cut_selection, 44, "剪切")
        mk("复制", "在当前图层生成可拖动副本。Enter 确认，Esc 取消",
           self.copy_selection, 44, "复制")
        mk("移到新层", "在原位置把选区内容移到新图层，旧层对应内容会被移除",
           self.move_to_new_layer, 80, "移到新层")
        self.sel_tools_box = box
        box.setVisible(bool(self.doc.has_selection()))
        return box

    def _build_options(self):
        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                # 必须立刻摘掉父级并隐藏：只 deleteLater 的话在事件循环轮到之前
                # 旧控件仍会画在选项栏上，出现「两套控件叠在一起」
                w.hide()
                w.setParent(None)
                w.deleteLater()
        # 选项栏重建后旧控件就没了，引用必须一起清掉，否则 _sync_sym_bar 会摸到野指针
        self.sym_combo = None
        self.sym_axes = None
        self.sym_count_controls = None
        self.sym_count_field = None
        self._screen_dot_slider = None
        self._multi_draw_check = None
        # 滤镜预览期间，选项栏整个换成滤镜控件（滑杆 + 应用 / 取消）
        if self._filter_state is not None:
            self._build_filter_options()
            return
        self.text_color_btn = None
        self.text_recent = None

        # 自由变换进行中：选项栏换成「应用 / 取消 + 旋转 + 缩放 + 翻转」
        if self.canvas.has_transform():
            cap = QLabel("自由变换")
            f = QFont(cap.font())
            f.setBold(True)
            f.setPointSizeF(9.2)
            cap.setFont(f)
            bind_style(cap, lambda: (f"color: {C.ACCENT}; padding-right: 6px;"))
            self.options_layout.addWidget(cap)

            modes = QWidget()
            modes.setObjectName("transformModes")
            mode_row = QHBoxLayout(modes)
            mode_row.setContentsMargins(3, 2, 3, 2)
            mode_row.setSpacing(2)
            group = QButtonGroup(modes)
            current = "mesh" if self.canvas.tf_mesh_mode else "corner" if self.canvas.tf_corner_mode else "normal"
            buttons = {}
            for key, label, tip in (("normal", "缩放／旋转", "拖动手柄缩放，框外拖动旋转"),
                                    ("corner", "四角变形", "独立调整四个角点"),
                                    ("mesh", "网格变形", "拖动 3×3 网格的控制点局部变形")):
                button = QToolButton()
                button.setText(label)
                button.setToolTip(tip)
                button.setCursor(Qt.PointingHandCursor)
                button.setCheckable(True)
                group.addButton(button)
                button.setChecked(key == current)
                button.clicked.connect(lambda _=False, choice=key: self._set_transform_mode(choice))
                mode_row.addWidget(button)
                buttons[key] = button
            self._tf_corner_button, self._tf_mesh_button = buttons["corner"], buttons["mesh"]
            bind_style(modes, lambda: (
                f"QWidget#transformModes {{ background: {C.FIELD}; border: 1px solid {C.FIELD_BORDER}; border-radius: 7px; }}"
                f"QToolButton {{ color: {C.TEXT_DIM}; background: transparent; border: 0; border-radius: 4px; padding: 4px 8px; }}"
                f"QToolButton:hover {{ color: {C.TEXT}; background: {C.HOVER}; }}"
                f"QToolButton:checked {{ color: #FFFFFF; background: {C.ACCENT}; }}"))
            self.options_layout.addWidget(modes)

            self._opt_slider("旋转", -180, 180, int(round(self.canvas._tf.angle)), "°",
                             self.canvas.tf_set_angle, width=104)
            self._opt_slider("缩放", 5, 400, int(round(self.canvas.tf_scale_pct())), " %",
                             self.canvas.tf_set_scale, width=104)
            for text, horiz in (("水平翻转", True), ("垂直翻转", False)):
                b = QPushButton(text)
                b.setFixedHeight(24)
                b.clicked.connect(lambda _=False, h=horiz: self.canvas.tf_flip(h))
                self.options_layout.addWidget(b)

            self.options_layout.addStretch(1)
            tip = QLabel("Enter 应用 · Esc 取消")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 10px;"))
            self.options_layout.addWidget(tip)

            b_cancel = QPushButton("取消")
            b_cancel.setFixedHeight(24)
            self._set_shortcut_hint(b_cancel, "撤销", "放弃这次变换（Esc）")
            b_cancel.clicked.connect(self.canvas.cancel_transform)
            self.options_layout.addWidget(b_cancel)

            b_ok = QPushButton("✔ 应用")
            b_ok.setFixedHeight(24)
            b_ok.setToolTip("确认变换（Enter 同效）")
            bind_style(b_ok, lambda: (f"QPushButton {{ background: {C.ACCENT}; color: #FFFFFF; border: none; "
                f"border-radius: 3px; padding: 0 12px; font-size: 11px; font-weight: bold; }}"
                f"QPushButton:hover {{ background: #4A9CF5; }}"))
            b_ok.clicked.connect(self.canvas.commit_transform)
            self.options_layout.addWidget(b_ok)
            return

        cap = QLabel(self._tool_label())
        f = QFont(cap.font())
        f.setBold(True)
        f.setPointSizeF(9.2)
        cap.setFont(f)
        bind_style(cap, lambda: (f"color: {C.TEXT}; padding-right: 6px;"))
        self.options_layout.addWidget(cap)

        if self.canvas.uses_pixel_pen():
            self._range_slider = None
            self._size_slider = self._opt_slider("大小", 1, 400, int(self._tool_brush().size),
                                                 " px", self._set_size, width=112)
            self._build_sym_options()
        elif self.current_tool in ("brush", "eraser"):
            b = self._tool_brush()
            if self.current_tool == "eraser":
                eraser = NoWheelCombo()
                eraser.setAccessibleName("橡皮类型")
                for key, label in (("hard", "硬边橡皮"), ("soft", "柔边橡皮"),
                                   ("paper", "纸纹提亮橡皮")):
                    eraser.addItem(label, key)
                eraser.setCurrentIndex(eraser.findData(self.canvas.eraser_mode))
                eraser.activated.connect(lambda index: self._set_eraser_mode(eraser.itemData(index)))
                self.options_layout.addWidget(eraser)
            self._size_slider = self._opt_slider("大小", 1, 400, int(b.size), " px",
                                                 self._set_size, width=112)
            self._range_slider = None
            # 图章笔 / 喷点笔才显示「密度」；普通圆笔、铅笔等不占这一栏。
            if b.kind in STAMP_KINDS or b.kind in SPRAY_KINDS:
                s = self._opt_slider("密度", 0, 100,
                                     int(round(b.density * 100)), " %",
                                     self._set_density, width=76)
                s.setToolTip("图章笔：越大图章排得越密；喷点笔：越大点更多、更聚拢")
            if b.kind in SPRAY_KINDS:
                self._range_slider = self._opt_slider(
                    "范围", 0, 600, int(round(b.range_diameter())), " px",
                    self._set_spread, width=76)
                self._range_slider.setToolTip(
                    "喷点范围（外圈直径，像素）：调大只扩大喷洒面积，不放大喷点。\n"
                    "笔尖大小会被限制在这个范围内；画布上会显示范围光圈。")
            self._opt_slider("不透明度", 1, 100, int(b.opacity * 100), " %",
                             self._set_opacity, width=84)
            self._opt_slider("硬度", 0, 100, round(b.hardness * 100), " %",
                             self._set_hardness, width=72)
            if self.current_tool == "brush":
                self._opt_slider("流量", 1, 100, int(b.flow * 100), " %",
                                 self._set_flow, width=72)
                if b.grain_type == "screen":
                    self._screen_dot_slider = self._opt_slider(
                        "网点大小", 0, 100, round(b.screen_coverage * 100), " %",
                        self._set_screen_dots, width=76)
                    self._screen_dot_slider.setToolTip(
                        "改变单个网点的大小。笔刷大小控制涂绘范围，图案尺度控制网点间距。")
            self._build_sym_options()
        elif self.current_tool == "smudge":
            b = self._tool_brush()
            self._size_slider = self._opt_slider("大小", 1, 400, int(b.size), " px",
                                                 self._set_size, width=112)
            self._range_slider = None
            s = self._opt_slider("力度", 6, 100,
                                 int(round(self.canvas.smudge_strength * 100)), " %",
                                 self._set_smudge, width=96)
            s.setToolTip(
                "涂抹力度 = 笔走过一个笔径之后，颜色被带走多少。\n"
                "20% 左右接近 PS 的默认手感：颜色能拖出一段距离再慢慢淡掉；\n"
                "往右拖带得更狠（像手指用力抹），往左更轻（只把边缘揉柔）。")
            self._opt_slider("硬度", 0, 100, int(b.hardness * 100), " %",
                             self._set_hardness, width=72)
            self._build_sym_options()
            finger = QCheckBox("指绘（带前景色）")
            finger.setToolTip("起笔时先拾取当前图层的颜色，再混入少量前景色。空白处起笔时不会凭空上色。")
            finger.setChecked(self.canvas.smudge_finger)
            finger.toggled.connect(lambda on: setattr(self.canvas, "smudge_finger", on))
            self.options_layout.addWidget(finger)
        elif self.current_tool in LOCAL_RETOUCH_TOOLS:
            cv = self.canvas
            tool = self.current_tool
            self._range_slider = None
            if tool == "liquify":
                mode = NoWheelCombo()
                mode.setAccessibleName("液化方式")
                for key, name in LIQUIFY_MODES.items():
                    mode.addItem(name, key)
                mode.setCurrentIndex(mode.findData(cv.liquify_mode))
                mode.currentIndexChanged.connect(lambda _: setattr(cv, "liquify_mode", mode.currentData()))
                self.options_layout.addWidget(mode)
            self._size_slider = self._opt_slider("大小", 4, 600, round(self._tool_brush().size), " px",
                                                 self._set_size, width=112)
            field = tool + "_strength"
            self._opt_slider("强度", 1, 100, getattr(cv, field), " %",
                             lambda value: setattr(cv, field, value), width=112)
            if tool == "sharpen":
                self._opt_slider("细节半径", 1, 12, cv.sharpen_radius, " px",
                                 lambda value: setattr(cv, "sharpen_radius", value), width=80)
                protect = QCheckBox("保护细节")
                protect.setChecked(cv.sharpen_protect)
                protect.toggled.connect(lambda on: setattr(cv, "sharpen_protect", on))
                self.options_layout.addWidget(protect)
        elif self.current_tool == "text":
            self._build_text_options()
        elif self.current_tool in SELECT_TOOLS:
            seg = QWidget()
            sl = QHBoxLayout(seg)
            sl.setContentsMargins(0, 0, 0, 0)
            sl.setSpacing(2)
            for tkey in SELECT_TOOLS:
                b = QToolButton()
                b.setText(SELECT_NAMES[tkey])
                b.setIcon(icons.icon(tkey, C.ICON, 15))
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                b.setCheckable(True)
                b.setAutoExclusive(True)
                b.setChecked(self.current_tool == tkey)
                b.setFixedHeight(24)
                bind_style(b, lambda: (f"QToolButton {{ border: 1px solid {C.FIELD_BORDER}; "
                    f"background: {C.FIELD}; color: {C.TEXT_DIM}; padding: 2px 7px; "
                    f"border-radius: 3px; font-size: 11px; }}"
                    f"QToolButton:hover {{ background: {C.HOVER}; }}"
                    f"QToolButton:checked {{ background: {C.ACCENT}; color: #FFFFFF; "
                    f"border-color: #2B7BD8; }}"))
                b.clicked.connect(lambda _=False, k=tkey: self.rail.select(k))
                sl.addWidget(b)
            self.options_layout.addWidget(seg)
            if self.current_tool == "selection_brush":
                self._opt_slider("笔径", 1, 600, self.canvas.selection_brush_size, " px",
                                 self._set_selection_brush_size, width=100)
            tip = QLabel("Alt 减选" if self.current_tool == "selection_brush" else "Shift 加选　Alt 减选")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px; padding-left: 6px;"))
            self.options_layout.addWidget(tip)
            for text, slot in (("选中图层笔迹", self.select_layer_pixels), ("取消选择", self.deselect),
                               ("反选", self.invert_selection), ("全选", self.select_all)):
                b = QPushButton(text)
                b.setFixedHeight(24)
                self._set_shortcut_hint(b, text, text)
                b.clicked.connect(slot)
                self.options_layout.addWidget(b)
        elif self.current_tool in SHAPE_TOOLS:
            seg = QWidget()
            sl = QHBoxLayout(seg)
            sl.setContentsMargins(0, 0, 0, 0)
            sl.setSpacing(2)
            for tkey in SHAPE_TOOLS:
                b = QToolButton()
                b.setText(SHAPE_NAMES[tkey])
                b.setIcon(icons.icon(SHAPE_ICONS[tkey], C.ICON, 15))
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                b.setCheckable(True)
                b.setAutoExclusive(True)
                b.setChecked(self.current_tool == tkey)
                b.setFixedHeight(24)
                bind_style(b, lambda: (f"QToolButton {{ border: 1px solid {C.FIELD_BORDER}; "
                    f"background: {C.FIELD}; color: {C.TEXT_DIM}; padding: 2px 7px; "
                    f"border-radius: 3px; font-size: 11px; }}"
                    f"QToolButton:hover {{ background: {C.HOVER}; }}"
                    f"QToolButton:checked {{ background: {C.ACCENT}; color: #FFFFFF; "
                    f"border-color: #2B7BD8; }}"))
                b.clicked.connect(lambda _=False, k=tkey: self.rail.select(k))
                sl.addWidget(b)
            self.options_layout.addWidget(seg)

            width = self.canvas.pixel_shape_width if self.doc.pixel_art else self.canvas.shape_width
            self._opt_slider("粗细", 1, 200, int(width), " px",
                             self._set_shape_width, width=84)
            cb = QCheckBox("填充")
            cb.setChecked(self.canvas.shape_fill)
            cb.toggled.connect(self._set_shape_fill)
            self.options_layout.addWidget(cb)

            tip = QLabel("Shift 约束正方形 / 45°")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px; padding-left: 4px;"))
            self.options_layout.addWidget(tip)
        elif self.current_tool == "move":
            from panels import CheckBox
            cb = CheckBox("自动选择", self.canvas.move_auto_select)
            cb.setToolTip("勾选后：在画布上按下时自动选中光标下最上层有内容的图层\n"
                          "图层面板里 Ctrl / Shift 多选后，拖动会一起移动这些图层")
            cb.toggled.connect(self._set_move_auto)
            self.options_layout.addWidget(cb)
            tip = QLabel("拖动移动图层内容；多选图层时一起移动；有选区时只移动选区内的像素")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px; padding-left: 4px;"))
            self.options_layout.addWidget(tip)
        elif self.current_tool == "hand":
            tip = QLabel("拖动画布　空格键可临时切换到抓手")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px;"))
            self.options_layout.addWidget(tip)
        elif self.current_tool == "bucket":
            tip = QLabel("点击填充相近颜色区域（容差 32）")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px;"))
            self.options_layout.addWidget(tip)
            b = QPushButton("用前景色填满整层")
            b.setFixedHeight(24)
            b.clicked.connect(self.fill_foreground)
            self.options_layout.addWidget(b)
        elif self.current_tool == "eyedropper":
            tip = QLabel("点击画布取色，取到的颜色即前景色")
            bind_style(tip, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px;"))
            self.options_layout.addWidget(tip)

        if self.current_tool in ("brush", "eraser"):
            draw = self._multi_draw_check = QCheckBox("多层绘制")
            draw.setChecked(self.canvas.multi_draw)
            draw.setToolTip("把同一笔画到选中且可见的未锁定图层，可一步撤销。")
            draw.toggled.connect(lambda enabled: setattr(self.canvas, "multi_draw", enabled))
            self.options_layout.addWidget(draw)
            self._sync_layer_edit_options()
        self.options_layout.addStretch(1)
        b_tf = QToolButton()
        b_tf.setText("自由变换")
        b_tf.setIcon(icons.icon("transform", C.ICON, 14))
        b_tf._themed_icon = "transform", 14
        b_tf.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b_tf.setFixedHeight(24)
        self._set_shortcut_hint(b_tf, "自由变换", "自由变换当前图层")
        bind_style(b_tf, lambda: (f"QToolButton {{ border: 1px solid {C.FIELD_BORDER}; background: {C.FIELD}; "
            f"color: {C.TEXT_DIM}; border-radius: 3px; padding: 0 8px; font-size: 11px; }}"
            f"QToolButton:hover {{ background: {C.HOVER}; color: {C.TEXT}; }}"))
        b_tf.clicked.connect(self.free_transform)
        self.options_layout.addWidget(b_tf)

    def _build_text_options(self):
        """文字工具选项栏：文字库（字体）+ 字号 + 粗斜体 + 对齐。"""
        combo = NoWheelCombo()
        combo.setFixedHeight(24)
        combo.setMinimumWidth(196)
        combo.setMaxVisibleItems(16)
        bind_style(combo, lambda: (f"QComboBox {{ background: {C.FIELD}; color: {C.TEXT}; border: 1px solid "
            f"{C.FIELD_BORDER}; border-radius: 3px; padding: 1px 6px; font-size: 11px; }}"
            f"QComboBox QAbstractItemView {{ background: {C.CARD}; color: {C.TEXT}; "
            f"selection-background-color: {C.ACCENT}; outline: none; font-size: 12px; }}"))
        combo.setToolTip("文字库：原版 PhotoCraft 内置字体 + 本机中文字体\n"
                         "每一项都用它自己的字体显示，挑字体不用猜")
        cur = 0
        for i, e in enumerate(fontlib.entries()):
            combo.addItem(e["label"])
            combo.setItemData(i, QFont(e["family"]), Qt.ItemDataRole.FontRole)
            combo.setItemData(i, e["family"], Qt.ItemDataRole.UserRole)
            if e["family"] == self.canvas.text_family:
                cur = i
        combo.blockSignals(True)
        combo.setCurrentIndex(cur)
        combo.blockSignals(False)
        combo.currentIndexChanged.connect(self._set_text_font)
        self.text_combo = combo
        self.options_layout.addWidget(combo)

        self._opt_slider("字号", 6, 400, int(self.canvas.text_size), " px",
                         self._set_text_size, width=96)

        # 文字自己的颜色：不跟前景色走，旁边配一排「最近用过的文字颜色」
        lbl = QLabel("颜色")
        bind_style(lbl, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px;"))
        self.options_layout.addWidget(lbl)
        self.text_color_btn = QToolButton()
        self.text_color_btn.setFixedSize(34, 24)
        self.text_color_btn.setToolTip("文字颜色（和前景色互不影响）\n点一下打开调色板")
        self.text_color_btn.setCursor(Qt.PointingHandCursor)
        bind_style(self.text_color_btn, lambda: (f"QToolButton {{ background: {self.canvas.text_color.name()}; "
            f"border: 1px solid {C.FIELD_BORDER}; border-radius: 3px; }}"
            f"QToolButton:hover {{ border-color: {C.ACCENT}; }}"), False)
        self.text_color_btn.clicked.connect(self._pick_text_color)
        self.options_layout.addWidget(self.text_color_btn)

        self.text_recent = RecentSwatches(self._text_recent, 8)
        self.text_recent.setFixedWidth(150)
        self.text_recent.picked.connect(self._set_text_color)
        self.text_recent.setToolTip("最近用过的文字颜色：点一下直接套用\n"
                                    "与右侧「颜色」面板的最近使用分开记录")
        self.options_layout.addWidget(self.text_recent)

        for text, tip, attr in (("B", "粗体", "text_bold"), ("I", "斜体", "text_italic")):
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(bool(getattr(self.canvas, attr)))
            b.setFixedSize(27, 24)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            bind_style(b, lambda: (f"QToolButton {{ border: 1px solid {C.FIELD_BORDER}; background: {C.FIELD}; "
                f"color: {C.TEXT_DIM}; border-radius: 3px; font-size: 12px; }}"
                f"QToolButton:hover {{ background: {C.HOVER}; color: {C.TEXT}; }}"
                f"QToolButton:checked {{ background: {C.ACCENT}; color: #FFFFFF; "
                f"border-color: #2B7BD8; }}"))
            f = QFont(b.font())
            f.setBold(text == "B")
            f.setItalic(text == "I")
            f.setPointSizeF(10.5)
            b.setFont(f)
            b.toggled.connect(lambda on, a=attr: self._set_text_flag(a, on))
            self.options_layout.addWidget(b)

        self.options_layout.addStretch(1)

        # 手动确认：✓ 落字 / × 放弃这次编辑（和 PS 文字工具一致）
        editing = self.canvas.has_text()

        def confirm_style(color):
            # 两个按钮必须同一套边框/底色，只让图标颜色不同；
            # 否则一个实心、一个描边，看起来像两种控件。
            return (
                f"QToolButton {{ background: {C.FIELD}; color: {color}; "
                f"border: 1px solid {C.FIELD_BORDER}; border-radius: 3px; "
                "font-size: 16px; font-weight: bold; padding: 0; }"
                f"QToolButton:hover {{ background: {C.HOVER}; border-color: {C.ACCENT}; }}"
                f"QToolButton:disabled {{ background: {C.FIELD}; color: {C.TEXT_FAINT}; "
                f"border-color: {C.SEPARATOR}; }}")

        b_ok = QToolButton()
        b_ok.setText("✓")
        b_ok.setFixedSize(28, 24)
        b_ok.setToolTip("落字：把这段文字定到画布上\n快捷键：Esc（或 Ctrl+Enter）")
        b_ok.setCursor(Qt.PointingHandCursor)
        b_ok.setFocusPolicy(Qt.NoFocus)
        b_ok.setEnabled(editing)
        bind_style(b_ok, lambda confirm_style=confirm_style: (confirm_style(C.ACCENT)))
        b_ok.clicked.connect(self._commit_text)
        self.options_layout.addWidget(b_ok)

        b_cancel = QToolButton()
        b_cancel.setText("×")
        b_cancel.setFixedSize(28, 24)
        b_cancel.setToolTip("取消落字：放弃这次编辑，画布上不留字\n快捷键：Shift+Esc")
        b_cancel.setCursor(Qt.PointingHandCursor)
        b_cancel.setFocusPolicy(Qt.NoFocus)
        b_cancel.setEnabled(editing)
        bind_style(b_cancel, lambda confirm_style=confirm_style: (confirm_style("#D66A6A")))
        b_cancel.clicked.connect(self._cancel_text)
        self.options_layout.addWidget(b_cancel)
        self.text_ok_btn = b_ok
        self.text_cancel_btn = b_cancel

    def _build_sym_options(self):
        label = QLabel("对称")
        bind_style(label, lambda: f"color: {C.TEXT_DIM}; font-size: 11px;")
        self.options_layout.addWidget(label)
        combo = CanvasOptionCombo("对称模式")
        combo.setFixedHeight(24)
        combo.setMinimumWidth(88)
        combo.setToolTip("切换对称模式 · 径向份数可在旁边调节")
        for key in SYM_MODES:
            combo.addItem(SYM_NAMES.get(key, key))
            combo.setItemData(combo.count() - 1, key, Qt.ItemDataRole.UserRole)
        mode = self.canvas.symmetry.get("mode", "off")
        idx = SYM_MODES.index(mode) if mode in SYM_MODES else 0
        combo.blockSignals(True)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        combo.currentIndexChanged.connect(self._set_sym_mode_from_bar)
        self.sym_combo = combo
        self.options_layout.addWidget(combo)
        self.sym_count_controls = QWidget()
        self.sym_count_controls.setObjectName("radialStepper")
        self.sym_count_controls.setAttribute(Qt.WA_StyledBackground)
        self.sym_count_controls.setFixedHeight(24)
        bind_style(self.sym_count_controls, lambda: (
            f"QWidget#radialStepper {{ background: {C.FIELD};"
            f" border: 1px solid {C.FIELD_BORDER}; border-radius: 6px; }}"
            f"QWidget#radialStepper QToolButton {{ background: transparent; color: {C.TEXT_DIM};"
            " border: none; border-radius: 4px; font-weight: 600; }}"
            f"QWidget#radialStepper QToolButton:hover {{ background: {C.HOVER}; color: {C.TEXT}; }}"
            f"QWidget#radialStepper QToolButton:pressed {{ background: {C.PRESSED}; }}"
            f"QWidget#radialStepper QLineEdit {{ background: transparent; color: {C.TEXT};"
            " border: none; padding: 0; font-weight: 600; min-height: 0; }"
            f"QWidget#radialStepper QLineEdit:focus {{ background: {C.HOVER}; border-radius: 3px; }}"))
        count_layout = QHBoxLayout(self.sym_count_controls)
        count_layout.setContentsMargins(2, 2, 2, 2)
        count_layout.setSpacing(0)
        self.sym_count_field = count = QLineEdit()
        count.setValidator(QIntValidator(0, 99, count))
        count.setMaxLength(2)
        count.setAlignment(Qt.AlignCenter)
        count.setFixedSize(28, 20)
        count.setAccessibleName("径向对称份数")
        count.setToolTip("径向对称份数 · 输入 2 至 24，或用两侧按钮调节")
        count.editingFinished.connect(self._commit_sym_count)
        for text, label, delta in (("−", "减少径向对称份数", -1),
                                    ("+", "增加径向对称份数", 1)):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setFixedSize(20, 20)
            button.clicked.connect(lambda _=False, delta=delta: self._set_sym_count(
                self.canvas.symmetry.get("count", 6) + delta))
            count_layout.addWidget(button)
        count_layout.insertWidget(1, count)
        self.options_layout.addWidget(self.sym_count_controls)
        self.sym_axes = QWidget()
        axes = QHBoxLayout(self.sym_axes)
        axes.setContentsMargins(0, 0, 0, 0)
        axes.setSpacing(3)
        self.sym_axis_buttons = {}
        for key, text, tooltip, slot in (
            ("center", "轴心居中", "把对称轴心放回画布正中", self._on_sym_center),
            ("pick", "点选轴心", "在画布内点选轴心，按 Esc 取消", self._on_sym_pick),
            ("lock", "锁定轴心", "锁定后防止误拖，也可用按钮主动调整位置", self._set_sym_locked),
        ):
            button = QToolButton(self.sym_axes)
            button.setText(text)
            button.setToolTip(tooltip)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedHeight(24)
            button.setCheckable(key != "center")
            bind_style(button, lambda: (
                f"QToolButton {{ background: {C.FIELD}; color: {C.TEXT};"
                f" border: 1px solid {C.FIELD_BORDER}; border-radius: 4px; padding: 0 6px; }}"
                f"QToolButton:hover {{ background: {C.HOVER}; }}"
                f"QToolButton:checked {{ background: {C.ACCENT}; color: white; border-color: {C.ACCENT}; }}"))
            if button.isCheckable():
                button.toggled.connect(slot)
            else:
                button.clicked.connect(slot)
            axes.addWidget(button)
            self.sym_axis_buttons[key] = button
        self.options_layout.addWidget(self.sym_axes)
        self._sync_sym_bar()

    def _commit_sym_count(self):
        count = self.sym_count_field
        if count is not None:
            value = int(count.text()) if count.hasAcceptableInput() else self.canvas.symmetry["count"]
            self._set_sym_count(value)

    def _sync_sym_bar(self):
        """把 canvas.symmetry 的状态刷回选项栏（面板改动 / 切文档时用）。"""
        combo = getattr(self, "sym_combo", None)
        if combo is None:
            return
        mode = self.canvas.symmetry.get("mode", "off")
        count = int(self.canvas.symmetry.get("count", 6))
        on = mode != "off"
        # 开着的时候边框变强调色：一眼看出「对称是开着的」
        bind_style(combo, lambda on=on: (f"QComboBox {{ background: {C.FIELD}; color: "
            f"{C.ACCENT if on else C.TEXT}; border: 1px solid "
            f"{C.ACCENT if on else C.FIELD_BORDER}; border-radius: 3px; "
            f"padding: 1px 6px; font-size: 11px; }}"
            "QComboBox::drop-down { width: 24px; }"
            "QComboBox::down-arrow { image: none; width: 0; height: 0; }"
            f"QComboBox QAbstractItemView {{ background: {C.CARD}; color: {C.TEXT}; "
            f"selection-background-color: {C.ACCENT}; outline: none; font-size: 12px; }}"))
        combo.blockSignals(True)
        combo.setCurrentIndex(SYM_MODES.index(mode) if mode in SYM_MODES else 0)
        combo.blockSignals(False)
        if self.sym_count_controls is not None:
            self.sym_count_controls.setVisible(mode == "radial")
            self.sym_count_field.setText(str(count))

        self.sym_axes.setVisible(on)
        for key, state in (("pick", self.canvas.pick_symmetry),
                           ("lock", self.canvas.symmetry["locked"])):
            button = self.sym_axis_buttons[key]
            with QSignalBlocker(button):
                button.setChecked(state)

    def _set_sym_count(self, value):
        self.canvas.symmetry["count"] = max(2, min(24, value))
        self._on_symmetry_changed()

    def _set_sym_locked(self, locked):
        self.canvas.symmetry["locked"] = locked
        self.canvas.refresh_symmetry_cursor()
        self.hint.setText("对称轴心已锁定" if locked else "对称轴心已解锁")

    def _set_sym_mode_from_bar(self, idx):
        combo = getattr(self, "sym_combo", None)
        if combo is None or idx < 0:
            return
        mode = combo.itemData(idx, Qt.ItemDataRole.UserRole)
        if not mode:
            return
        self.canvas.symmetry["mode"] = mode
        self.canvas.symmetry["guides"] = mode != "off"
        self._on_symmetry_changed()
        if mode == "radial":
            self.hint.setText(
                f"径向对称：{self.canvas.symmetry.get('count', 6)} 份"
                "　份数可直接在选项栏调节，轴心按钮在模式右侧")

    def _opt_slider(self, name, lo, hi, val, suffix, slot, width=120):
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lbl = QLabel(name)
        bind_style(lbl, lambda: (f"color: {C.TEXT_FAINT}; font-size: 11px;"))
        lbl.ensurePolished()
        lbl.setMinimumWidth(lbl.sizeHint().width())
        lay.addWidget(lbl)

        s = _OptionSlider(width)
        s.setRange(lo, hi)
        s.setValue(val)
        lay.addWidget(s)

        val_lbl = QLabel(f"{val}{suffix}")
        bind_style(val_lbl, lambda: (f"color: {C.TEXT}; font-size: 11px;"))
        val_lbl.ensurePolished()
        metrics = val_lbl.fontMetrics()
        val_lbl.setFixedWidth(max(metrics.horizontalAdvance(f"{v}{suffix}")
                                  for v in (lo, hi)) + 2)
        lay.addWidget(val_lbl)

        def on_change(v):
            val_lbl.setText(f"{v}{suffix}")
            slot(v)
        s.valueChanged.connect(on_change)
        self.options_layout.addWidget(holder)
        return s

    def _tool_label(self):
        if self.canvas.uses_pixel_pen():
            return "像素橡皮" if self.current_tool == "eraser" else "像素笔"
        if self.current_tool in SELECT_TOOLS:
            return f"选区 · {SELECT_NAMES[self.current_tool]}"
        if self.current_tool in SHAPE_TOOLS:
            return f"形状 · {SHAPE_NAMES[self.current_tool]}"
        return TOOL_NAMES.get(self.current_tool, "")

    # ------------------------------------------------------------ 参数联动
    def _tool_brush(self):
        """当前工具用的那支笔。画笔 / 橡皮 / 涂抹各有独立的一套参数，
        选项栏、快捷键、滚轮都改「当前这支」，不会互相覆盖。"""
        return self.canvas.active_brush()

    TOOL_BRUSH_ATTRS = ("eraser_brush", "smudge_brush", "sharpen_brush", "liquify_brush")

    def _set_eraser_mode(self, mode):
        cv = self.canvas
        if mode == cv.eraser_mode:
            return
        previous = cv.eraser_brush
        brush = PAPER_ERASER.copy() if mode == "paper" else Brush(
            name="橡皮", kind="round", hardness=.18 if mode == "soft" else 1, mode="erase")
        brush.size, brush.stabilize = previous.size, previous.stabilize
        previous.apply_from(brush)
        cv.eraser_mode = mode
        cv.refresh_brush_cursor()
        self._bind_brush_panel("eraser")
        self._build_options()

    def _save_tool_brushes(self):
        """橡皮 / 涂抹的笔尖参数单独存一份（和画笔预设库无关）。"""
        st = self._qsettings()
        for attr in self.TOOL_BRUSH_ATTRS:
            b = getattr(self.canvas, attr, None)
            if b is None:
                continue
            try:
                st.setValue("tool/" + attr, json.dumps(b.as_dict(), ensure_ascii=False))
            except (TypeError, ValueError):
                pass
        st.setValue("tool/smudge_strength", float(self.canvas.smudge_strength))
        st.setValue("tool/eraser_mode", self.canvas.eraser_mode)
        for field in ("smudge_finger", "sharpen_protect"):
            st.setValue("tool/" + field, getattr(self.canvas, field))
        for field in ("sharpen_strength", "sharpen_radius", "liquify_strength", "liquify_mode"):
            st.setValue("tool/" + field, getattr(self.canvas, field))

    def _restore_tool_brushes(self):
        st = self._qsettings()
        eraser_mode = st.value("tool/eraser_mode", "hard", type=str)
        self.canvas.eraser_mode = eraser_mode if eraser_mode in ("hard", "soft", "paper") else "hard"
        for field in ("smudge_finger", "sharpen_protect"):
            default = getattr(self.canvas, field)
            setattr(self.canvas, field, st.value("tool/" + field, default, type=bool))
        for attr in self.TOOL_BRUSH_ATTRS:
            b = getattr(self.canvas, attr, None)
            raw = st.value("tool/" + attr)
            if b is None or not raw:
                continue
            try:
                d = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                continue
            if isinstance(d, dict):
                try:
                    loaded = Brush.from_dict(d)
                    if attr == "eraser_brush" and eraser_mode == "hard" and not st.contains("tool/eraser_mode"):
                        for field in ("size", "opacity", "pressure_size", "pressure_opacity",
                                      "min_size", "min_opacity", "press_curve", "stabilize"):
                            setattr(b, field, getattr(loaded, field))
                    else:
                        b.apply_from(loaded)
                except (TypeError, ValueError):
                    pass
        try:
            v = float(st.value("tool/smudge_strength", self.canvas.smudge_strength))
        except (TypeError, ValueError):
            v = self.canvas.smudge_strength
        self.canvas.smudge_strength = max(0.06, min(1.0, v))
        for field, maximum in (("sharpen_strength", 100), ("sharpen_radius", 12), ("liquify_strength", 100)):
            try:
                value = st.value("tool/" + field, getattr(self.canvas, field), type=int)
                setattr(self.canvas, field, max(1, min(maximum, value)))
            except (TypeError, ValueError):
                pass
        mode = st.value("tool/liquify_mode", "push", type=str)
        if mode in LIQUIFY_MODES:
            self.canvas.liquify_mode = mode

    def _bind_brush_panel(self, tool):
        """右侧「画笔」面板跟着当前工具走：橡皮 / 涂抹显示它们自己的参数。
        这两支笔不属于预设库，所以不把改动写回预设（否则调橡皮会覆盖画笔）。"""
        if tool == "eraser":
            self.brush_panel.bind(self.canvas.eraser_brush, False, "橡皮", simplified=True)
        elif tool == "smudge":
            self.brush_panel.bind(self.canvas.smudge_brush, False, "涂抹")
        elif tool in LOCAL_RETOUCH_TOOLS:
            self.brush_panel.bind(self.canvas.active_brush(), False, TOOL_NAMES[tool], simplified=True)
        else:
            self.brush_panel.bind(self.brush, True, "画笔")
        self._sync_stroke_controls()

    def _build_stroke_controls(self):
        controls = QWidget()
        bind_surface(controls, "CHROME", f"border-top: 1px solid {C.FIELD_BORDER};")
        layout = QVBoxLayout(controls)
        layout.setContentsMargins(10, 7, 10, 6)
        layout.setSpacing(3)
        panel = self.brush_panel
        self.stroke_stabilize = LabeledSlider("抖动修正", 0, 100, 0, " %")
        self.stroke_stabilize.setToolTip(panel.s_stab.toolTip())
        self.stroke_stabilize.slider.setAccessibleName("抖动修正")
        self.stroke_stabilize.slider.valueChanged.connect(panel.s_stab.slider.setValue)
        panel._track_drag(self.stroke_stabilize)
        layout.addWidget(self.stroke_stabilize)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.stroke_pressure_size = QCheckBox("压感大小")
        self.stroke_pressure_opacity = QCheckBox("压感浓淡")
        for quick, original in ((self.stroke_pressure_size, panel.cb_psize),
                                (self.stroke_pressure_opacity, panel.cb_popacity)):
            quick.setAccessibleName(original.text())
            quick.setToolTip(original.toolTip())
            quick.toggled.connect(original.setChecked)
            row.addWidget(quick, 1)
        layout.addLayout(row)
        controls.hide()
        return controls

    def _sync_stroke_controls(self):
        self.stroke_controls.setVisible(not self.doc.pixel_art
                                        and self.current_tool in ("brush", "eraser", "smudge"))
        brush = self.brush_panel.brush
        self.stroke_stabilize.set_value(brush.stabilize * 100)
        with QSignalBlocker(self.stroke_pressure_size), QSignalBlocker(self.stroke_pressure_opacity):
            self.stroke_pressure_size.setChecked(brush.pressure_size)
            self.stroke_pressure_opacity.setChecked(brush.pressure_opacity)

    def _set_size(self, v):
        if getattr(self, "_syncing_brush_sliders", False):
            return
        v = float(v)
        b = self._tool_brush()
        if b.kind in SPRAY_KINDS and b.spread > 0.001 and v > b.spread:
            # 喷点类：笔尖大小不能超过范围外圈。
            v = float(b.spread)
            slider = getattr(self, "_size_slider", None)
            if slider is not None and slider.value() != int(round(v)):
                self._syncing_brush_sliders = True
                slider.setValue(int(round(v)))
                self._syncing_brush_sliders = False
            self.hint.setText(f"喷点笔尖不能大于范围（{int(round(b.spread))} px）")
        b.size = round(v) if self.canvas.uses_pixel_pen() else v
        if b is self.brush:
            self.brush_panel.sync_size(v)
        # 范围还是「跟随大小」时，顶部范围数字跟着笔尖一起变。
        if b.kind in SPRAY_KINDS and b.spread <= 0.001:
            slider = getattr(self, "_range_slider", None)
            if slider is not None and slider.value() != int(round(v)):
                self._syncing_brush_sliders = True
                slider.setValue(int(round(v)))
                self._syncing_brush_sliders = False
        self.canvas.refresh_brush_cursor()

    def _set_density(self, v):
        b = self._tool_brush()
        if b is self.brush:
            self.brush_panel.set_field("density", v / 100.0)
        else:
            b.density = max(0.0, min(1.0, v / 100.0))
        if b.kind in SPRAY_KINDS:
            self.canvas.show_range_preview()

    def _set_spread(self, v):
        if getattr(self, "_syncing_brush_sliders", False):
            return
        v = float(v)
        b = self._tool_brush()
        b.spread = max(0.0, min(600.0, v))
        if b.spread > 0.001 and b.size > b.spread:
            # 范围是外圈：把笔尖压到范围以内，并同步顶部大小滑杆。
            b.size = b.spread
            self.brush_panel.sync_size(b.size)
            slider = getattr(self, "_size_slider", None)
            if slider is not None and slider.value() != int(round(b.size)):
                self._syncing_brush_sliders = True
                slider.setValue(int(round(b.size)))
                self._syncing_brush_sliders = False
        self.brush_panel.set_field("spread", b.spread)
        self.canvas.show_range_preview()
        self.canvas.refresh_brush_cursor()

    def _set_brush_field(self, attr: str, v: float):
        """选项栏的滑杆：改「当前工具那支笔」。

        画笔走 BrushPanel（那边要同步滑杆、预设、试笔条）；
        橡皮 / 涂抹直接写自己那支笔 —— 以前这里一律调 brush_panel，
        结果在橡皮上拖不透明度 / 流量 / 硬度，改的是画笔，橡皮一点反应都没有。
        """
        val = max(0.0, min(1.0, v / 100.0))
        b = self._tool_brush()
        if b is self.brush:
            self.brush_panel.set_param(attr, val)
        else:
            setattr(b, attr, val)
            self.canvas.refresh_brush_cursor()

    def _set_opacity(self, v):
        self._set_brush_field("opacity", v)

    def _set_flow(self, v):
        if self._tool_brush() is self.brush:
            self._set_brush_field("flow", v)

    def _set_hardness(self, v):
        self._set_brush_field("hardness", v)

    def _set_screen_dots(self, value):
        if not self._syncing_brush_sliders:
            self.brush_panel.set_field("screen_coverage", value / 100.0)

    def _sync_screen_dots(self):
        slider = self._screen_dot_slider
        if slider is not None and not self._syncing_brush_sliders:
            self._syncing_brush_sliders = True
            try:
                slider.setValue(round(self.brush.screen_coverage * 100))
            finally:
                self._syncing_brush_sliders = False

    def _set_move_auto(self, on):
        self.canvas.move_auto_select = bool(on)

    def _set_shape_fill(self, on):
        self.canvas.shape_fill = bool(on)

    def _set_shape_width(self, v):
        if self.doc.pixel_art:
            self.canvas.pixel_shape_width = int(v)
        else:
            self.canvas.shape_width = float(v)

    # ------------------------------------------------------------ 涂抹 / 文字 / 对称
    def _set_smudge(self, v):
        # 下限 6%：再低每步混合量不到 1 级色阶，柔边会被 8bit 量化成硬边
        self.canvas.smudge_strength = max(0.06, min(1.0, v / 100.0))

    def _commit_text(self):
        self.canvas.commit_text()
        for b in (getattr(self, "text_ok_btn", None), getattr(self, "text_cancel_btn", None)):
            if b is not None:
                b.setEnabled(False)

    def _cancel_text(self):
        self.canvas.cancel_text()
        for b in (getattr(self, "text_ok_btn", None), getattr(self, "text_cancel_btn", None)):
            if b is not None:
                b.setEnabled(False)

    def _set_text_font(self, idx):
        combo = getattr(self, "text_combo", None)
        if combo is None or idx < 0:
            return
        fam = combo.itemData(idx, Qt.ItemDataRole.UserRole)
        if not fam:
            return
        self.canvas.text_family = fam
        ov = self.canvas.text_overlay()
        if ov is not None:
            ov.set_style(family=fam)

    def _set_text_size(self, v):
        self.canvas.text_size = float(v)
        ov = self.canvas.text_overlay()
        if ov is not None:
            ov.set_style(px=float(v))

    def _set_text_flag(self, attr, on):
        setattr(self.canvas, attr, bool(on))
        ov = self.canvas.text_overlay()
        if ov is not None:
            ov.set_style(bold=self.canvas.text_bold,
                         italic=self.canvas.text_italic)

    def _set_text_align(self, key):
        self.canvas.text_align = key

    def _pick_text_color(self):
        ov = self.canvas.text_overlay()
        if ov is not None:
            ov.hold(True)        # 调色板是模态窗口，别让失焦把正在写的字落下去
        try:
            c = QColorDialog.getColor(
                QColor(self.canvas.text_color), self, "文字颜色",
                QColorDialog.ShowAlphaChannel)
        finally:
            if ov is not None:
                ov.hold(False)
        if c.isValid():
            self._set_text_color(c)
        if ov is not None and self.canvas.text_overlay() is ov:
            ov.setFocus()        # 回到编辑框，接着打字

    def _set_text_color(self, c: QColor):
        c = QColor(c)
        self.canvas.text_color = c
        ov = self.canvas.text_overlay()
        if ov is not None:
            ov.set_color(c)          # 正在打的字立刻变色
        btn = getattr(self, "text_color_btn", None)
        if btn is not None:
            bind_style(btn, lambda c=c: (f"QToolButton {{ background: {c.name()}; "
                f"border: 1px solid {C.FIELD_BORDER}; border-radius: 3px; }}"
                f"QToolButton:hover {{ border-color: {C.ACCENT}; }}"), False)
        self._text_store.push(self._text_recent, c.name())
        rec = getattr(self, "text_recent", None)
        if rec is not None:
            rec.set_colors(self._text_recent)
        try:
            self._qsettings().setValue("text/color", c.name())
        except Exception:
            pass
        self.hint.setText(f"文字颜色 {c.name()}（只影响文字，不动前景色）")

    def _on_symmetry_changed(self):
        self._sync_sym_bar()
        mode = self.canvas.symmetry.get("mode", "off")
        if mode == "off":
            self.canvas.cancel_symmetry_pick()
            self.hint.setText("对称已关闭")
        else:
            self.hint.setText(f"对称：{SYM_NAMES.get(mode, '')}"
                              f"（{self.canvas.symmetry.get('count', 6)} 份）"
                              "　笔迹会同时出现在所有镜像位置上")
        self.canvas.refresh_symmetry_cursor()

    def _on_sym_pick(self, on):
        self.canvas.set_symmetry_picking(on)
        if on:
            self.hint.setText("在画布内点选轴心，按 Esc 取消")
            self.canvas.setFocus()

    def _on_sym_center(self):
        self.canvas.cancel_symmetry_pick()
        self.canvas.symmetry["cx"] = self.doc.w / 2.0
        self.canvas.symmetry["cy"] = self.doc.h / 2.0
        self.canvas.refresh_symmetry_cursor()
        self.hint.setText("对称轴心已放回画布正中")

    def _on_sym_pick_cancelled(self):
        self._sync_sym_bar()
        self.hint.setText("已取消点选轴心")

    def _on_sym_center_picked(self):
        self._sync_sym_bar()
        s = self.canvas.symmetry
        status = "已锁定" if s["locked"] else "可拖动轴心圆点"
        self.hint.setText(f"对称轴心：({int(s['cx'])}, {int(s['cy'])})　{status}")
        self.canvas.refresh_symmetry_cursor()

    def _on_text_committed(self, layer_name: str, index: int = -1):
        # 刚落字 / 刚改完的那段文字自动选中：右下角垃圾桶删的就是它
        idx = index if 0 <= index < len(self.doc.texts) else (
            len(self.doc.texts) - 1 if self.doc.texts else None)
        if idx is not None:
            self.layers_panel.active_text = idx
            self.layers_panel.selected_texts = {idx}
        self.layers_panel.refresh()
        self._refresh_title()
        for b in (getattr(self, "text_ok_btn", None), getattr(self, "text_cancel_btn", None)):
            if b is not None:
                b.setEnabled(False)
        self.hint.setText(f"文字「{layer_name}」已保存为可再编辑的文字对象"
                          "　在图层面板最上面：双击接着改，单击选中后垃圾桶可删")

    def _on_text_editing(self, index: int):
        # 从画布点到某段已有文字：选项栏要显示这段文字自己的字体 / 字号 / 颜色
        self._build_options()
        # 图层面板也跟着高亮这段文字 —— 这样按垃圾桶删的一定是这段字，
        # 不会再去删「列表里下面那个图层」（用户反馈的那个 bug）
        if index is not None and 0 <= index < len(self.doc.texts):
            self.layers_panel.active_text = index
            self.layers_panel.selected_texts = {index}
            self.layers_panel.selected = set()
        self.layers_panel.refresh()

    def edit_text(self, index: int):
        """图层面板里点了文字行：切到文字工具并打开这段文字的编辑框。"""
        if self.doc.pixel_art or not (0 <= index < len(self.doc.texts)):
            return
        self.rail.select("text")
        self.canvas.begin_edit_text(index)
        self.hint.setText("正在编辑这段文字：改字 / 字体 / 字号 / 颜色都立刻生效"
                          "　Enter 换行 · Esc 或点别处完成")

    # ------------------------------------------------------------ 绑定
    def _bind(self):
        self.rail.toolChanged.connect(self._on_tool)
        self.rail.colorsSwapped.connect(self.swap_colors)
        self.rail.zoomStep.connect(self._on_rail_zoom)
        eyedropper = self.rail.buttons["eyedropper"]
        eyedropper.holdStarted.connect(lambda: self._start_eyedropper_press("button"))
        eyedropper.holdReleased.connect(self._release_eyedropper_button)
        self.rail.referenceRequested.connect(self.open_reference)
        self.canvas.zoomChanged.connect(self._on_zoom)
        self.canvas.viewRotated.connect(self._on_view_rotated)
        self.canvas.pressureChanged.connect(self._on_pressure)
        self.canvas.cursorMoved.connect(self._on_cursor)
        self.canvas.docChanged.connect(self._on_doc_paint)
        self.canvas.historyChanged.connect(self._sync_history)
        self.canvas.colorPicked.connect(self._on_color_picked)
        self.canvas.brushSizeChanged.connect(self._on_brush_size_outside)
        self.canvas.brushOpacityChanged.connect(self._on_brush_opacity_outside)
        self.canvas.brushUsed.connect(self.brush_panel.record_recent)
        self.color_panel.colorChanged.connect(self._on_color)
        self.brush_panel.changed.connect(self.canvas.refresh_brush_cursor)
        self.brush_panel.changed.connect(self._sync_screen_dots)
        self.brush_panel.changed.connect(self._sync_stroke_controls)
        self.brush_panel.presetChanged.connect(self._on_preset_changed)
        self.layers_panel.changed.connect(self._on_layers_changed)
        self.layers_panel.activeChanged.connect(self._on_active_layer)
        self.layers_panel.selectionChanged.connect(self._sync_layer_selection)
        self.canvas.layerPicked.connect(self._on_layer_picked)
        self.layers_panel.added.connect(self.layer_action)
        self.layers_panel.exportRequested.connect(self.export_single_layer)
        self.layers_panel.hintRequested.connect(self.hint.setText)
        self.canvas.blocked.connect(lambda msg: self.hint.setText(msg))
        self.canvas.transformChanged.connect(self._on_transform_changed)
        self.canvas.canvasTouched.connect(self._on_canvas_touched)
        self.canvas.selectionChanged.connect(self._sync_sel_tools)
        self.canvas.filter_guard = self._filter_guard
        self.canvas.filter_key = self._filter_key
        # 在画布上落笔/点击 = 把缩放快捷键切回画布
        self.canvas.canvasTouched.connect(
            lambda: setattr(self, "_zoom_target", "canvas"))
        self.canvas.filesDropped.connect(self._on_files_dropped)
        self.canvas.symmetryChanged.connect(self._on_sym_center_picked)
        self.canvas.symmetryPickCancelled.connect(self._on_sym_pick_cancelled)
        self.canvas.textCommitted.connect(self._on_text_committed)
        self.canvas.textEditing.connect(self._on_text_editing)
        self.layers_panel.textEditRequested.connect(self.edit_text)
        self.layers_panel.onionToggled.connect(self.toggle_onion)
        self.strip.tabActivated.connect(self._switch_doc)
        self.strip.tabClosed.connect(self._close_doc)
        self.strip.newRequested.connect(self.new_document)
        self.strip.tabDragEnded.connect(self._on_tab_drag_ended)
        self.strip.tabTearRequested.connect(self._tear_off_here)
        self.strip.thumb_provider = self._tab_thumb
        self._on_color(self.color_panel.color)

    def _on_preset_changed(self):
        # 换笔刷后，选项栏上的大小/不透明度等滑块要跟着变
        self._build_options()
        self.canvas.update()
        QTimer.singleShot(0, self.canvas.warm_brush_cache)

    # 只有这些工具才算「要动内容」，切到它们才值得问一句要不要落地滤镜。
    # 抓手 / 吸管 / 选区这些只是看和量，弹框纯属打扰。
    _CONTENT_TOOLS = ("brush", "eraser", *RETOUCH_TOOLS, "bucket", "text")

    def _start_eyedropper_press(self, source):
        if self._eyedropper_press is None:
            self._eyedropper_press = source
            self._eyedropper_timer.start()

    def _activate_temporary_eyedropper(self):
        if self._eyedropper_press is not None:
            self.rail.buttons["eyedropper"].setChecked(True)
            self.canvas.set_temporary_eyedropper(True)
            hint = (self.keys.hint("松开快捷键返回原工具", "吸管") if self._eyedropper_press == "key"
                    else "拖到画布上松开取色")
            self.hint.setText(f"临时吸管 · {hint}")

    def _release_eyedropper_button(self, global_pos, inside_button):
        if self._eyedropper_press != "button":
            return
        if self.canvas.temporary_eyedropper:
            pos = self.canvas.mapFromGlobal(global_pos)
            if self.canvas.rect().contains(pos.toPoint()):
                self.canvas.sample_color(pos)
        self._finish_eyedropper_press(inside_button)

    def _finish_eyedropper_press(self, select_on_tap=False):
        if self._eyedropper_press is None:
            return
        self._eyedropper_press = None
        self._eyedropper_timer.stop()
        if self.canvas.temporary_eyedropper:
            self.rail.buttons[self.rail.current].setChecked(True)
            self.canvas.set_temporary_eyedropper(False)
            self.hint.setText(f"已返回{self._tool_label()}")
        elif select_on_tap and self.current_tool != "eyedropper":
            self.rail.select("eyedropper")

    def _on_tool(self, key):
        self._finish_eyedropper_press()
        need = (self._filter_state is not None
                and (key in self._CONTENT_TOOLS or key in SHAPE_TOOLS))
        res = self._filter_guard() if need else "none"
        if res == "stay":
            self.rail.blockSignals(True)      # 用户要继续调滤镜：工具栏退回原样
            self.rail.select(self.current_tool)
            self.rail.blockSignals(False)
            return
        self.current_tool = key
        self.canvas.set_tool(key)
        self._bind_brush_panel(key)
        self._build_options()
        hints = {
            "brush": self.keys.hint("左键绘画 · 滚轮缩放 · 临时抓手", "临时抓手"),
            "eraser": "擦除当前图层像素 · 可配合选区限定范围",
            "smudge": "按住拖动把颜色抹开 · 力度越大带得越远",
            "sharpen": "在局部涂刷增强细节 · 松手完成一笔",
            "liquify": "拖动笔尖变形 · 松手完成一笔",
            "text": "在画布或画布外点一下就地打字 · Enter 换行 · Esc 落字 · ✓ 确认 / ✕ 取消",
            "bucket": "点击填充相近颜色区域（边缘自动消白边）",
            "eyedropper": self.keys.hint("点击取色 · 长按临时取色", "吸管"),
            "marquee": "拖动创建矩形选区 · Shift 加选 · Alt 减选",
            "ellipse": "拖动创建椭圆选区",
            "lasso": "按住拖动自由套索",
            "selection_brush": "像画画一样添加选区 · Alt 擦除选区",
            "rect": "拖动画矩形/椭圆/直线 · Shift 约束 · 选项栏可切填充",
            "ellipse_shape": "拖动画椭圆 · Shift 变正圆",
            "line": "拖动画直线 · Shift 约束 45°",
            "move": "拖动移动当前图层内容（有选区时只移动选区内）",
            "hand": self.keys.hint("拖动画布 · 滚轮缩放", "临时抓手"),
        }
        self.hint.setText(hints.get(key, ""))

    def _sync_view_label(self, _value):
        z, angle = self.canvas.zoom, self.canvas.view_angle
        if angle == -180 and self.rotation_slider.value() > 0:
            angle = 180
        was_blocked = self.rotation_slider.blockSignals(True)
        self.rotation_slider.setValue(round(angle))
        self.rotation_slider.blockSignals(was_blocked)
        self.rotation_slider.setToolTip(
            f"当前角度 {angle:.1f}°\n在 0° / ±90° 附近会吸附，双击滑杆回正\nAlt+滚轮旋转，"
            + self.keys.hint("回正", "重置画布旋转"))
        label = self._zoom_text(self._relative_zoom())
        if abs(angle) >= 0.05:
            label += f"  ·  {angle:.1f}".removesuffix(".0") + "°"
        self.zoom_label.setText(label)
        self.zoom_label.setToolTip(
            f"适应窗口显示为 100%\n按画布像素计算的倍率为 {self._zoom_text(z)}")

    def _on_zoom(self, z):
        self._sync_view_label(z)
        self._refresh_title()

    def _on_view_rotated(self, angle):
        self._sync_view_label(angle)
        self._refresh_title()

    def _on_pressure(self, p):
        self.pressure_bar.set_value(p)
        self.pressure_val.setText(f"{int(p * 100)}%")
        # 标出这次压力是数位板真实读数还是按速度模拟的 —— 一眼看出驱动有没有生效
        real = getattr(self.canvas, "pressure_source", "mouse") == "tablet"
        want = "笔压·笔" if real else "笔压·模拟"
        if self.pressure_label.text() != want:
            self.pressure_label.setText(want)
            self.pressure_label.setToolTip(
                "数位板压力（已应用设置中的灵敏度曲线）" if real else
                "没收到数位板压力，正按运笔速度模拟。\n"
                "想让真实压感生效：在数位板驱动里打开「Windows Ink」，"
                "然后在画布上重新落笔。")

    def _on_cursor(self, pos: QPointF):
        self.pos_label.setText(f"x: {int(pos.x())}   y: {int(pos.y())}")

    def _doc_structure(self):
        """文档「结构」指纹：图层顺序 / 分组 / 文字数量 / 当前层。

        画一笔只会改内容、不改结构；结构没变就不用把图层面板整表重建。
        """
        doc = self.doc
        return (tuple(id(l) for l in doc.layers), tuple(sorted(doc.groups)),
                len(doc.texts), doc.active)

    def _on_doc_paint(self):
        # 以前这里无条件 layers_panel.refresh()：每抬一次笔就把整个图层列表
        # 销毁重建（40 层要 77ms），画得越久越明显 —— 用户说的「突然卡一下」。
        # 现在只有结构变了才重建，否则只重画当前层的缩略图。
        st = self._doc_structure()
        if st == getattr(self, "_paint_structure", None):
            self.layers_panel.update_active_thumb()
        else:
            self._paint_structure = st
            self.layers_panel.refresh()
        self._refresh_title()

    def _on_transform_changed(self, active: bool):
        self._sync_history()
        self._build_options()
        if active:
            self._show_tf_hint()
        else:
            self.canvas.setFocus()

    def _set_transform_mode(self, mode):
        self.canvas.tf_corner_mode = mode == "corner"
        self.canvas.set_tf_mesh_mode(mode == "mesh")
        self.canvas.setFocus()
        self._show_tf_hint()

    def _show_tf_hint(self):
        if self.canvas.tf_mesh_mode:
            self.hint.setText("网格变形：拖动任一内点或边点 · Enter 应用 · Esc 取消")
        elif self.canvas.tf_corner_mode:
            self.hint.setText("四角变形：独立拖动任意角点 · 框内移动 · Enter 应用 · Esc 取消")
        else:
            self.hint.setText("自由变换：框内移动 · 拖角缩放（Shift 等比）· 框外旋转"
                              "（Shift 15°）· Enter 应用 · Esc 取消")

    def move_selection_to_layer(self):
        """把选区里的像素从「圈选区时那层」搬到当前图层，位置不变。

        典型用法：在 A 层圈一块 → 切到 B 层 → 这一项，内容就搬到 B 了。
        """
        self.canvas.commit_float()
        doc = self.doc
        dst = doc.layer
        src = doc.selection_layer
        if not doc.has_selection():
            self.hint.setText("没有选区：先圈一块再搬")
            return
        if src is None or src not in doc.layers:
            self.hint.setText("不知道这块选区是从哪层圈出来的，重新圈一次再搬")
            return
        if src is dst:
            self.hint.setText("选区内容已经在当前图层了")
            return
        if doc.is_locked(src) or doc.is_locked(dst):
            self.hint.setText("源图层或目标图层已锁定，先解锁")
            return
        got = doc.extract_selection_pixels(src)
        if got is None:
            self.hint.setText("选区里没有像素，没东西可搬")
            return
        img, pos = got
        def apply():
            doc.clear_area(src)
            p2 = QPainter(dst.image)
            p2.drawImage(pos, img)
            p2.end()
            dst.has_content = True
            dst.touch()
            doc.restore_selection((doc.selection, dst))
            doc.recompose()
            return True

        if self.run_struct("选区内容搬到当前图层", apply):
            self.hint.setText(f"已把选区内容从「{src.name}」搬到「{dst.name}」")

    def _sync_layer_selection(self):
        sel = sorted(getattr(self.layers_panel, "selected", set()))
        self.canvas.layer_selection = sel
        self._sync_layer_edit_options()
        # 多选/取消选中会改变洋葱皮里「哪些层保持正常」，画面要跟着变
        if self._onion:
            self.canvas.update()

    def _sync_layer_edit_options(self):
        draw = getattr(self, "_multi_draw_check", None)
        if draw is not None:
            draw.setVisible(len(self.canvas.layer_selection) > 1)

    def _on_layer_picked(self, index, mods=0):
        # 移动工具自动选中：连修饰键一起交给图层面板，Ctrl 加选 / Shift 区间选
        mods = Qt.KeyboardModifiers(mods)
        self.layers_panel.select(index, mods)
        self.canvas.layer_selection = sorted(getattr(self.layers_panel, "selected", {index}))
        sel = self.canvas.layer_selection
        if len(sel) > 1:
            self.hint.setText(f"自动选中 {len(sel)} 个图层，拖动可一起移动")
        else:
            self.hint.setText(f"自动选中「{self.doc.layers[index].name}」")
        skipped = getattr(self.canvas, "_pick_skipped", None)
        if skipped is not None:
            self.hint.setText(self.hint.text() + f"（「{skipped.name}」已锁定，略过）")

    def _on_active_layer(self):
        self._refresh_title()
        # 洋葱皮是「按当前图层现合成」的：切层必须重绘画布，否则画面还停在
        # 上一层的样子，看起来就是「点了没反应」—— 只在别的操作顺带触发重绘
        # 时才生效，所以表现为「有时候有反应有时候没有」。
        if self._onion:
            self.canvas.update()

    def _on_layers_changed(self):
        # 只重绘画布和标题；这里绝不能 refresh 图层列表，
        # 否则鼠标一按下行就被重建，拖动排序会立刻断掉。
        self.canvas.update()
        self._refresh_title()
        self._sync_history()      # 图层面板里删文字 / 改分组也能正确反映撤销按钮状态

    def _on_color_picked(self, c: QColor):
        self.color_panel.set_color(c)

    def _on_color(self, c: QColor):
        self.canvas.color = QColor(c)
        self.rail.set_color(c)
        self._refresh_swatch()

    def _refresh_swatch(self):
        self.rail.swatch.update()

    def swap_colors(self):
        c = self.canvas
        fg, bg = QColor(c.color), QColor(c.secondary)
        c.color, c.secondary = bg, fg
        self.rail.set_bg(c.secondary)
        self.color_panel.set_color(QColor(c.color))
        self.hint.setText(f"前景色 ⇄ 背景色：{c.color.name()} / {c.secondary.name()}")

    def _on_brush_size_outside(self, size):
        if not self.canvas.uses_pixel_pen():
            self.brush_panel.sync_size(size)
        # 触摸板 / Ctrl+Alt+滚轮改大小后，顶部大小和范围数字也跟着走。
        b = self._tool_brush()
        slider = getattr(self, "_size_slider", None)
        if slider is not None and slider.value() != int(round(size)):
            self._syncing_brush_sliders = True
            slider.setValue(int(round(size)))
            self._syncing_brush_sliders = False
        if (b.kind in SPRAY_KINDS and b.spread <= 0.001):
            rslider = getattr(self, "_range_slider", None)
            if rslider is not None and rslider.value() != int(round(size)):
                self._syncing_brush_sliders = True
                rslider.setValue(int(round(size)))
                self._syncing_brush_sliders = False

    def _on_brush_opacity_outside(self, value):
        self.brush_panel.set_param("opacity", value)

    def _sync_history(self):
        a_undo = getattr(self, "a_undo", None)
        a_redo = getattr(self, "a_redo", None)
        if a_undo is not None:
            a_undo.setEnabled(self.doc.can_undo() or self.canvas.has_float()
                              or self.canvas.has_transform() or self._filter_state is not None)
        if a_redo is not None:
            a_redo.setEnabled(self.canvas.can_redo_transform() if self.canvas.has_transform()
                              else not self.canvas.has_float() and self.doc.can_redo())

    # ------------------------------------------------------------ 文档
    def _doc_title(self):
        name = self.doc.title
        return ("• " if self.doc.modified else "") + name

    def _refresh_title(self):
        t = self._doc_title()
        self.setWindowTitle(f"{t} @ {self._zoom_text(self._relative_zoom())} — {APP_NAME}  v{APP_VERSION}")
        self._refresh_tabs()
        label = f"{len(self.doc.layers)} 图层"
        self.layer_count.setText("像素画  ·  " + label if self.doc.pixel_art else label)
        self._sync_history()

    def _refresh_tabs(self):
        items = [{"title": d.title,
                  "zoom_text": self._zoom_text(self._relative_zoom(d)),
                  "modified": d.modified}
                 for d in self.docs]
        self.strip.set_tabs(items, self.doc_index)

    def _relative_zoom(self, doc=None):
        if doc is None or doc is self.doc:
            return self.canvas.zoom / self.canvas.fit_zoom()
        state = self._views.get(id(doc))
        if state is None or state[3]:
            return 1.0
        zoom, angle = state[:2]
        return zoom / self.canvas.fit_zoom(doc, angle)

    @staticmethod
    def _zoom_text(zoom):
        return f"{zoom * 100:.0f}%" if zoom >= .1 else f"{zoom * 100:.1f}%"

    def _save_view(self):
        self._views[id(self.doc)] = self.canvas.view_state()

    def _restore_view(self, doc, fit=False):
        self.canvas.restore_view(None if fit else self._views.get(id(doc)))

    def _set_pixel_workspace(self, enabled):
        # 隐藏面板前保存普通工作区的分栏，关闭像素画时也能写回正常布局。
        keys = ("canvas_split", "dock_split")
        if enabled and self._normal_split_states is None:
            self._normal_split_states = {key: getattr(self, key).saveState() for key in keys}
            self._normal_inspector_tab = self.inspector_tabs.currentIndex()
        brush_tab = self.inspector_pages.indexOf(self.brush_panel)
        if enabled and self.inspector_tabs.currentIndex() == brush_tab:
            self.inspector_tabs.setCurrentIndex(0)
        self.inspector_tabs.setTabVisible(brush_tab, not enabled)
        self.preset_bar.setVisible(not enabled)
        self.rail.set_pixel_workspace(enabled)
        self.a_smooth.setEnabled(not enabled)
        self.a_psize.setEnabled(not enabled)
        self.a_popacity.setEnabled(not enabled)
        if not enabled and self._normal_split_states is not None:
            for key, state in self._normal_split_states.items():
                getattr(self, key).restoreState(state)
            self._normal_split_states = None
            self.inspector_tabs.setCurrentIndex(self._normal_inspector_tab)

    def _apply_doc(self, doc: Document, fit=False):
        """把某个文档接到画布/面板上（不动文档列表）。"""
        self.canvas.finish_retouch()
        self.canvas.commit_float()
        self.canvas.commit_transform()
        self._finish_eyedropper_press()
        if self._filter_state is not None:
            self._filter_cancel()
        self.doc = doc
        doc.set_undo_limit(self.preferences.undo_limit)
        self.canvas.set_document(doc, fit=False)
        self.layers_panel.set_document(doc)
        self._set_pixel_workspace(doc.pixel_art)
        if doc.pixel_art and self.current_tool in PIXEL_HIDDEN_TOOLS:
            self._normal_tool = self.current_tool
            self.rail.select("brush")
        elif not doc.pixel_art and self._normal_tool is not None:
            tool, self._normal_tool = self._normal_tool, None
            self.rail.select(tool)
        else:
            self.canvas.set_tool(self.current_tool)
            self._bind_brush_panel(self.current_tool)
            self._build_options()
        # 洋葱皮按窗口的设置同步给这份文档（它是看图的习惯，不是文档属性）
        doc.onion = self._onion
        doc.onion_dim = self._onion_dim
        self._sync_view_actions()
        self._restore_view(doc, fit=fit)
        self._sync_sym_bar()
        self._refresh_title()

    def _add_doc(self, doc: Document, activate=True):
        self._save_view()
        # 同名文档自动编号，标签上才分得清
        names = {d.title for d in self.docs}
        if doc.title in names:
            n = 2
            while f"{doc.title} {n}" in names:
                n += 1
            doc.title = f"{doc.title} {n}"
        doc.set_undo_limit(self.preferences.undo_limit)
        self.docs.append(doc)
        if activate:
            self.doc_index = len(self.docs) - 1
            self._apply_doc(doc, fit=True)
        else:
            self._refresh_tabs()
        self.hint.setText(f"已打开「{doc.title}」，共 {len(self.docs)} 个文档")

    def _switch_doc(self, index: int):
        if not (0 <= index < len(self.docs)) or index == self.doc_index:
            return
        self._save_view()
        self.doc.clear_session()      # 切走的文档不再占着会话快照（一张整图）
        self.doc_index = index
        self._apply_doc(self.docs[index])
        self.hint.setText(f"切换到「{self.doc.title}」")

    # ------------------------------------------------------------ 标题栏拖到标签条 = 合并
    def _titlebar_rect(self) -> QRect:
        """系统标题栏那一条（全局坐标）。拖动窗口时用户抓的就是这里。"""
        fg = self.frameGeometry()
        border = max(26, self.geometry().top() - fg.top())
        return QRect(fg.left(), fg.top(), fg.width(), border + 6)

    def _dock_candidate(self):
        """标题栏压在哪个窗口的标签条上（没有就 None）。

        双向都行：主窗口拖到独立窗口上、独立窗口拖回主窗口，都可以。
        多个窗口都有重叠时，取重叠面积最大的那个（更符合直觉）。
        """
        bar = self._titlebar_rect()
        best, best_area = None, 0
        for w in QApplication.topLevelWidgets():
            if not isinstance(w, MainWindow) or w is self or not w.isVisible():
                continue
            g = w.strip.mapToGlobal(QPoint(0, 0))
            band = QRect(g.x() - 40, g.y() - 18, w.strip.width() + 80,
                         w.strip.height() + 36)
            inter = band.intersected(bar)
            if inter.isEmpty():
                continue
            area = inter.width() * inter.height()
            if area > best_area:
                best, best_area = w, area
        return best

    def moveEvent(self, e):
        super().moveEvent(e)
        # 拖动窗口时：靠近谁，就把谁的标签条框起来（松手就合并到那儿）
        tgt = self._dock_candidate()
        if tgt is not self._dock_target:
            if self._dock_target is not None:
                self._dock_target.strip.set_drop_hint(False)
            self._dock_target = tgt
            if tgt is not None:
                tgt.strip.set_drop_hint(True)

    def _clear_dock_hint(self):
        if self._dock_target is not None:
            self._dock_target.strip.set_drop_hint(False)
            self._dock_target = None

    def nativeEvent(self, etype, message):
        """松开标题栏（WM_EXITSIZEMOVE）时，如果正压在别的窗口标签条上就合并过去。"""
        if ctypes is not None and (etype == b"windows_generic_MSG"
                                   or etype == b"windows_dispatcher_MSG"):
            try:
                msg = ctypes.cast(int(message), ctypes.POINTER(_WinMSG)).contents
                self._on_native_message(msg.message)
            except Exception:
                pass
        return super().nativeEvent(etype, message)

    def _on_native_message(self, code: int):
        if code == 0x0232:              # WM_EXITSIZEMOVE = 标题栏拖动结束
            QTimer.singleShot(0, self._dock_if_ready)

    def _dock_if_ready(self):
        tgt = self._dock_target or self._dock_candidate()
        self._clear_dock_hint()
        if tgt is None:
            return
        self._dock_into(tgt)

    def _dock_into(self, target):
        """把这个窗口里的文档全部合并到 target（停靠）。"""
        moved = 0
        while self.docs:
            before = len(self.docs)
            self._hand_off_doc(0, target)
            if len(self.docs) >= before:
                break
            moved += 1
        target.raise_()
        target.activateWindow()
        target.hint.setText(f"已合并 {moved} 个文档过来")

    # ------------------------------------------------------------ 标签拖出
    def _tab_thumb(self, index):
        """拖动预览用的缩略图（按文档比例缩到 96px 见方）。"""
        if not (0 <= index < len(self.docs)):
            return None
        img = self.docs[index].composite
        if img is None or img.isNull():
            return None
        return QPixmap.fromImage(img).scaled(96, 56, Qt.KeepAspectRatio,
                                             Qt.SmoothTransformation)

    def _on_tab_drag_ended(self, index: int, gpos: QPoint, inside: bool):
        """从标签条拖开后松手即可独立成窗。"""
        if not inside and 0 <= index < len(self.docs):
            self._tear_off_doc(index, gpos)

    def _tear_off_here(self, index: int):
        """右键菜单「拖出为独立窗口」。"""
        if 0 <= index < len(self.docs):
            self._tear_off_doc(index, QCursor.pos())

    def _tear_off_doc(self, index: int, gpos: QPoint):
        """把标签拖成一个独立窗口。"""
        doc = self.docs[index]
        win = MainWindow(secondary=True, initial_doc=doc)
        win.setAttribute(Qt.WA_DeleteOnClose, True)
        win.setWindowIcon(self.windowIcon())
        win._skip_initial_fit = True      # 别在下一帧把文档的缩放 fit 掉
        win._views.clear()
        win.docs = []
        win.doc_index = 0
        # 别开得比主窗口还大：以前固定 1440×930，一拖出来就把主窗口整个盖住，
        # 用户想拖回去的时候连主窗口的标签条都看不见（就以为「拖不回去」）。
        w = max(860, min(1180, int(self.width() * 0.82)))
        h = max(600, min(860, int(self.height() * 0.82)))
        win.resize(w, h)
        win.show()
        # 落点放在鼠标**右下方**：让主窗口的标签条露出来，随时能拖回去
        scr = QGuiApplication.screenAt(gpos) or QGuiApplication.primaryScreen()
        area = scr.availableGeometry()
        x = min(max(area.left(), gpos.x() - 120), area.right() - w)
        y = min(max(area.top(), gpos.y() + 24), area.bottom() - h)
        win.move(max(area.left(), x), max(area.top(), y))
        win._clear_dock_hint()            # 刚摆好的位置不算「拖到标签条上」
        self._hand_off_doc(index, win)
        win.hint.setText(f"「{doc.title}」已拖成独立窗口"
                         "　将窗口标题栏拖到另一个窗口的标签栏可合并")

    def _hand_off_doc(self, index: int, target):
        """把第 index 个文档交给另一个窗口。"""
        if target is self or not (0 <= index < len(self.docs)):
            return
        doc = self.docs[index]
        if self.doc is doc:
            self._save_view()
        view = self._views.pop(id(doc), None)
        doc.clear_session()
        self.docs.pop(index)
        if self.docs:
            if self.doc_index > index:
                self.doc_index -= 1
            self.doc_index = max(0, min(self.doc_index, len(self.docs) - 1))
            self._apply_doc(self.docs[self.doc_index])
            self._refresh_tabs()
        else:
            # 最后一个文档被搬走了：这个窗口没内容了，直接关掉
            if self._editor_handoff is not None:
                target._return_to_start = self._return_to_start
                target._editor_handoff = self._editor_handoff
                target._editor_handoff(target)
            self._force_close = True
            self.close()
        target._adopt_doc(doc, view)
        target.raise_()
        target.activateWindow()

    def _adopt_doc(self, doc, view=None):
        """从别的窗口接过来一个文档。"""
        names = {d.title for d in self.docs}
        if doc.title in names:
            n = 2
            while f"{doc.title} {n}" in names:
                n += 1
            doc.title = f"{doc.title} {n}"
        self.docs.append(doc)
        if view is not None:
            self._views[id(doc)] = view
        self.doc_index = len(self.docs) - 1
        self._apply_doc(doc, fit=view is None)
        self._refresh_tabs()
        self.hint.setText(f"已接收「{doc.title}」（共 {len(self.docs)} 个文档）")

    def _confirm_document_close(self, index: int):
        if index == self.doc_index:
            if self._filter_guard() == "stay" or self._filter_state is not None:
                return False
            self.canvas.commit_float()
            self.canvas.commit_transform()
            self.canvas.commit_text()

        doc = self.docs[index]
        if not doc.modified:
            self._archive_history_on_close(doc)
            return True
        answer = dialogs.ask(
            self, "关闭文档", f"「{doc.title}」有未保存的修改。要保存吗？",
            [("save", "保存", "primary"),
             ("discard", "不保存", "normal"),
             ("cancel", "取消", "normal")],
            default="save", kind="question")
        if answer == "save":
            self._switch_doc(index)
            if not self.save_project():
                return False
            self._archive_history_on_close(doc)
            return True
        if answer == "discard":
            autosave_service().clear(doc, self.hint)
            discard_project_history(doc)
            return True
        return False

    def _archive_history_on_close(self, doc):
        history = doc.project_history
        if history is None:
            return
        try:
            if self.preferences.project_history_enabled:
                history.publish()
        except OSError as error:
            dialogs.tell(self, "历史备份未完整写入", f"工程已保存。历史备份未完成：\n{error}",
                         kind="warning")
        finally:
            discard_project_history(doc)

    def _close_doc(self, index: int):
        if not (0 <= index < len(self.docs)) or not self._confirm_document_close(index):
            return
        doc = self.docs[index]
        if len(self.docs) == 1:
            if self._return_to_start is not None:
                self._return_to_start()
                self._force_close = True
                self.close()
                return
            blank = self.make_blank_doc(DEFAULT_W, DEFAULT_H, QColor(255, 255, 255, 255))
            self.docs = [blank]
            self.doc_index = 0
            self._views.pop(id(doc), None)
            self._apply_doc(blank, fit=True)
            return
        self._remove_document(index)

    def _remove_document(self, index: int):
        doc = self.docs.pop(index)
        self._views.pop(id(doc), None)
        if not self.docs:
            self.doc_index = 0
            self._refresh_tabs()
            return
        if index < self.doc_index:
            self.doc_index -= 1
        elif self.doc_index >= len(self.docs):
            self.doc_index = len(self.docs) - 1
        self._apply_doc(self.docs[self.doc_index])
        self.hint.setText(f"已关闭「{doc.title}」")

    @staticmethod
    def make_blank_doc(w: int, h: int, bg: QColor, *, pixel_art=False) -> Document:
        """新建画布。

        白底：背景层默认**锁住**，再给一张空图层用来画 —— 一上手就不会误涂到背景上，
        想改背景再点锁头解锁。透明底：保持原样（就一层，直接画）。
        """
        doc = Document(w, h, bg, pixel_art=pixel_art)
        if bg is not None and bg.alpha() > 0:
            doc.layers[0].locked = True
            doc.layers[0].name = "背景（已锁定）"
            doc.add_layer(name="图层 1", above=True, select=True)
        doc.modified = False
        return doc

    def new_document(self):
        dlg = NewDocDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        w, h, bg, name, pixel_art = dlg.values()
        try:
            doc = self.make_blank_doc(w, h, bg, pixel_art=pixel_art)
        except MemoryError:
            dialogs.tell(self, "无法创建画布", f"当前可用内存不足以创建 {w} × {h} 的画布。")
            return
        doc.title = name
        self._add_doc(doc)
        if pixel_art:
            self.rail.select("brush")
        mode = "像素画布" if pixel_art else "画布"
        self.hint.setText(f"新建{mode}「{doc.title}」 {w} × {h}（共 {len(self.docs)} 个文档）"
                          + ("　背景层已锁定，直接在新图层上画"
                             if bg.alpha() > 0 else "　透明背景，直接画"))

    def open_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "打开项目", "", PROJECT_FILTER + ";;所有文件 (*)")
        if not path:
            return
        self.open_project_file(path)

    def open_project_file(self, path: str) -> bool:
        """打开指定工程，已打开时切换到已有标签。"""
        if not path or not os.path.isfile(path):
            return False
        # 已经打开过这个文件就切过去，别开两份
        for i, d in enumerate(self.docs):
            source = d.path or getattr(d, "imported_from", None)
            if source and os.path.normcase(os.path.abspath(source)) == os.path.normcase(os.path.abspath(path)):
                self._switch_doc(i)
                remember_project(path, self._qsettings())
                return True
        try:
            doc, notice = open_project_file(path)
        except Exception as e:
            dialogs.tell(self, "打开失败", f"无法读取项目：\n{e}", kind="warning")
            return False
        self._add_doc(doc)
        remember_project(path, self._qsettings())
        self.hint.setText(notice or f"已打开「{doc.title}」")
        if notice:
            dialogs.tell(self, "导入说明", notice)
        return True

    def import_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "打开图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff);;所有文件 (*)")
        if not path:
            return
        doc = open_image_as_document(path)
        if doc is None:
            dialogs.tell(self, "打开失败", "这个图片格式无法读取。", kind="warning")
            return
        self._add_doc(doc)

    def save_project(self):
        self.canvas.finish_retouch()
        if not self.doc.path:
            return self.save_project_as()
        try:
            save_project(self.doc, self.doc.path,
                         preserve_previous=self.preferences.project_history_enabled)
        except Exception as e:
            dialogs.tell(self, "保存失败", str(e), kind="warning")
            return
        autosave_service().clear(self.doc, self.hint)
        remember_project(self.doc.path, self._qsettings())
        self._refresh_title()
        self.hint.setText(f"已保存 {os.path.basename(self.doc.path)}")
        return True

    def save_project_as(self):
        self.canvas.finish_retouch()
        title = self.doc.title
        if title.lower().endswith(NATIVE_PROJECT_SUFFIXES):
            title = os.path.splitext(title)[0]
        path, _ = QFileDialog.getSaveFileName(self, "另存为", title + PROJECT_EXT,
                                              PROJECT_SAVE_FILTER)
        if not path:
            return False
        if not path.lower().endswith(PROJECT_EXT):
            stem = os.path.splitext(path)[0] if path.lower().endswith(NATIVE_PROJECT_SUFFIXES) else path
            path = stem + PROJECT_EXT
            if os.path.exists(path) and dialogs.ask(
                    self, "替换文件", f"「{os.path.basename(path)}」已存在。要替换吗？",
                    [("replace", "替换", "normal"), ("cancel", "取消", "primary")],
                    default="cancel", kind="question") != "replace":
                return False
        try:
            save_project(self.doc, path,
                         preserve_previous=self.preferences.project_history_enabled)
        except Exception as e:
            dialogs.tell(self, "保存失败", str(e), kind="warning")
            return False
        autosave_service().clear(self.doc, self.hint)
        remember_project(path, self._qsettings())
        self._refresh_title()
        self.hint.setText(f"已保存 {os.path.basename(path)}")
        return True

    def _export_percent(self, *, layer=None):
        doc = self.doc
        dialog = QDialog(self)
        dialog.setWindowTitle("导出尺寸")
        form = QFormLayout(dialog)
        scale = QSpinBox()
        scale.setAccessibleName("导出比例")
        long_edge = max(doc.w, doc.h)
        maximum = EXPORT_MAX_SIDE * 100 // long_edge
        preview = None
        if doc.pixel_art:
            scale.setRange(1, min(64, max(1, maximum // 100)))
            scale.setSuffix(" 倍")
            scale.setValue((512 + long_edge - 1) // long_edge)
            scale.setToolTip("小图默认放大到长边至少 512 像素；选择 1 倍可保留原像素尺寸。")
            if long_edge < 512:
                preview = QLabel()
                preview.setAccessibleName("导出预览")
                preview.setAlignment(Qt.AlignCenter)
                preview.setMinimumSize(232, 144)
                bind_style(preview, lambda: f"background: {C.FIELD}; border: 1px solid {C.FIELD_BORDER};")
                preview_image = layer.rendered_image() if layer is not None else doc.composite
        else:
            scale.setRange(1, min(1600, max(1, maximum)))
            scale.setSuffix("%")
            scale.setValue(100)
        form.addRow("导出比例", scale)
        dimensions = QLabel()
        form.addRow("输出尺寸", dimensions)
        if preview is not None:
            form.addRow("预览", preview)
        factor = 100 if doc.pixel_art else 1

        def show_size():
            size = export_size(doc, scale.value() * factor)
            dimensions.setText(f"{size.width()} × {size.height()} 像素")
            if preview is not None:
                if size.width() > 232 or size.height() > 144:
                    size.scale(232, 144, Qt.KeepAspectRatio)
                size.setWidth(max(1, size.width()))
                size.setHeight(max(1, size.height()))
                preview.setPixmap(QPixmap.fromImage(preview_image.scaled(
                    size, Qt.IgnoreAspectRatio, Qt.FastTransformation)))

        scale.valueChanged.connect(show_size)
        show_size()
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("继续")
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        form.addRow(box)
        dialog.setMinimumWidth(290)
        return scale.value() * factor if dialog.exec() == QDialog.Accepted else None

    def export(self):
        if self._filter_state is not None:
            if self._filter_guard() == "stay" or self._filter_state is not None:
                return
        percent = self._export_percent()
        if percent is None:
            return
        base = self.doc.title.rsplit(".", 1)[0]
        path, flt = QFileDialog.getSaveFileName(
            self, "导出图片", base + ".png", "PNG 图片 (*.png);;JPEG 图片 (*.jpg)")
        if not path:
            return
        if "*.jpg" in flt and not path.lower().endswith((".jpg", ".jpeg")):
            path = (path[:-4] if path.lower().endswith(".png") else path) + ".jpg"
        elif not path.lower().endswith((".png", ".jpg", ".jpeg")):
            path += ".png"
        doc = self.doc
        saved = run_export(self, "正在导出图片", 0,
                           lambda *_: export_image(doc, path, percent=percent), cancellable=False)
        if saved:
            self._show_exported_size(path, percent)
        elif saved is False:
            dialogs.tell(self, "导出失败", "无法写入文件。", kind="warning")

    def export_single_layer(self, layer=None):
        if self._filter_state is not None:
            if self._filter_guard() == "stay" or self._filter_state is not None:
                return
        doc = self.doc
        if layer is None:
            if doc.active not in self.layers_panel.selected:
                self.hint.setText("请先在图层面板选中一个像素图层")
                return
            layer = doc.layer
        if layer is None or layer not in doc.layers:
            return
        percent = self._export_percent(layer=layer)
        if percent is None:
            return
        name = "".join(c if c not in '<>:"/\\|?*' and ord(c) >= 32 else "_"
                       for c in layer.name).strip(" .")[:120] or "未命名"
        dialog = QFileDialog(self, "导出单个图层", os.path.dirname(doc.path or ""),
                             "PNG 图片 (*.png)")
        dialog.setAcceptMode(QFileDialog.AcceptSave)
        dialog.setFileMode(QFileDialog.AnyFile)
        dialog.setDefaultSuffix("png")
        dialog.selectFile(f"图层 - {name}.png")
        if dialog.exec() != QDialog.Accepted:
            return
        path = dialog.selectedFiles()[0]
        if not path.lower().endswith(".png"):
            dialogs.tell(self, "导出失败", "请使用 .png 文件扩展名。", kind="warning")
            return
        saved = run_export(self, "正在导出图层 PNG", 0,
                           lambda *_: export_layer_png(doc, layer, path, percent=percent),
                           cancellable=False)
        if saved:
            self._show_exported_size(path, percent)
        elif saved is False:
            dialogs.tell(self, "导出失败", "无法写入 PNG 文件。", kind="warning")

    def _show_exported_size(self, path, percent):
        size = export_size(self.doc, percent)
        self.hint.setText(f"已导出 {os.path.basename(path)}（{size.width()} × {size.height()} 像素）")

    def export_psd_file(self):
        """导出 Photoshop 工程：图层顺序 / 位置 / 可见性 / 不透明度都保留。"""
        if self._filter_state is not None:
            if self._filter_guard() == "stay" or self._filter_state is not None:
                return
        base = self.doc.title.rsplit(".", 1)[0]
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 PSD 工程", base + ".psd", "Photoshop 工程 (*.psd)")
        if not path:
            return
        if not path.lower().endswith(".psd"):
            path += ".psd"
        doc = self.doc
        n = run_export(self, "正在导出 PSD", 0, lambda *_: psd_export.export_psd(doc, path),
                       cancellable=False)
        if n is None:
            return
        self.hint.setText(
            f"已导出 {os.path.basename(path)}（{n / 1048576:.1f} MB，"
            f"{len(self.doc.layers)} 层，可用 Photoshop 直接打开继续修）")

    # ------------------------------------------------------------ 编辑
    def paste_clipboard(self):
        """粘贴：贴成新图层（原位置优先，尺寸不同就居中）。

        Ctrl+C 复制的是整层时，这里连同图层属性（不透明度 / 混合模式 /
        显示状态 / 锁定）一起还原，等于「把这个图层复制一份」。
        """
        if not self._finish_selection_preview():
            return
        doc = self.doc
        if len(doc.layers) >= MAX_LAYERS:
            dialogs.tell(self, "图层已满", f"当前版本上限 {MAX_LAYERS} 个图层。")
            return
        img = None
        pos = None
        # 内部缓冲区优先（它带着「从哪儿复制的」位置信息）；
        # 但系统剪贴板里的图如果换过了（比如刚从别的软件复制了一张），就用那一张。
        buf_img = PASTE_BUF.get("image")
        clip_img = QApplication.clipboard().image()
        src_name = ""
        layers_buf = PASTE_BUF.get("layers") or []
        if buf_img is not None and not buf_img.isNull() and (
                clip_img.isNull() or (clip_img.size() == buf_img.size()
                                      and clip_img.convertToFormat(buf_img.format()) == buf_img)):
            img = buf_img
            src_name = PASTE_BUF.get("layer") or ""
            if PASTE_BUF.get("size") == (doc.w, doc.h):
                pos = PASTE_BUF.get("pos") or QPoint(0, 0)
            # 整层复制：走图层粘贴，把名字和属性一起带上
            if layers_buf:
                self._paste_layers(layers_buf)
                return
        elif not clip_img.isNull():
            img = clip_img
        if img is None or img.isNull():
            self.hint.setText("剪贴板里没有可粘贴的图片　先 Ctrl+C 复制图层或选区")
            return
        if pos is None:
            pos = QPoint(int((doc.w - img.width()) / 2), int((doc.h - img.height()) / 2))

        # 名字跟着「从哪个图层复制的」走：图层 1 → 图层 1（副本 1）。
        # 从别的软件贴进来的图没有来源图层，就按「图片 N」排。
        if src_name:
            name = copy_layer_name(src_name, [l.name for l in doc.layers])
        else:
            name = self._new_layer_name("图片")
        holder = {}

        def apply():
            layer = doc.add_layer(name=name, above=True, select=True)
            layer.set_ext(img, (pos.x(), pos.y()), doc.w, doc.h)
            layer.has_content = True
            layer.touch()
            doc.recompose()
            holder["layer"] = layer
            return True

        if self.run_struct("粘贴", apply):
            self.canvas.update()
            self.hint.setText(
                f"已粘贴为「{name}」（{img.width()}×{img.height()}）"
                "　移动工具可以接着摆位置")

    def _paste_layers(self, items):
        """把整层复制下来的图层贴回去：像素、位置、名字、属性一起还原。"""
        doc = self.doc
        if len(doc.layers) + len(items) > MAX_LAYERS:
            dialogs.tell(self, "图层已满",
                         f"这次要贴 {len(items)} 个图层，超过上限 {MAX_LAYERS} 个。")
            return
        # 尺寸不同的文档：整组按「有内容的范围」居中，相对位置不变，
        # 也不会因为画布差太大把内容挪到画布外面去
        dx = dy = 0
        src_size = PASTE_BUF.get("size")
        if src_size and tuple(src_size) != (doc.w, doc.h):
            box = QRect()
            for it in items:
                ink = ink_bounds(it["image"])
                if not ink.isNull():
                    box = box.united(ink.translated(it.get("pos") or QPoint(0, 0)))
            if not box.isNull():
                dx = int((doc.w - box.width()) / 2) - box.x()
                dy = int((doc.h - box.height()) / 2) - box.y()
            else:
                dx = int((doc.w - src_size[0]) / 2)
                dy = int((doc.h - src_size[1]) / 2)
        names = [l.name for l in doc.layers]
        plans = []
        for it in items:
            name = copy_layer_name(it.get("name") or "图层", names)
            names.append(name)
            plans.append((name, it))
        made = []

        def apply():
            for name, it in plans:
                layer = doc.add_layer(name=name, above=True, select=True)
                pos = it.get("pos") or QPoint(0, 0)
                layer.set_ext(it["image"], (pos.x() + dx, pos.y() + dy), doc.w, doc.h)
                layer.opacity = it.get("opacity", 1.0)
                layer.blend = it.get("blend", "正常")
                layer.visible = it.get("visible", True)
                layer.locked = it.get("locked", False)
                layer.has_content = it.get("has_content", True)
                if it.get("mask") is not None:
                    pixels, origin, enabled = it["mask"]
                    layer.add_mask()
                    layer.mask.set_ext(pixels, origin + QPoint(dx, dy), doc.w, doc.h)
                    layer.mask.visible = enabled
                layer.touch()
                made.append(layer)
            doc.recompose()
            return True

        if not self.run_struct("粘贴图层", apply):
            return
        # 贴完把新图层全部选中，方便直接拖动 / 合并
        self.layers_panel.selected = {i for i, l in enumerate(doc.layers) if l in made}
        self.layers_panel.refresh()
        self.canvas.update()
        if len(made) == 1:
            self.hint.setText(f"已粘贴图层「{made[0].name}」　属性 / 位置跟原来一样")
        else:
            self.hint.setText(f"已粘贴 {len(made)} 个图层（名字带「副本」，属性 / 位置不变）")

    # ------------------------------------------------------------ 选区 → 图层
    def _new_layer_name(self, base: str) -> str:
        existing = {l.name for l in self.doc.layers}
        n = 1
        while f"{base} {n}" in existing:
            n += 1
        return f"{base} {n}"

    def _finish_selection_preview(self):
        if self._filter_state is not None and self._filter_guard() == "stay":
            return False
        self.canvas.commit_float()
        self.canvas.commit_transform()
        return True

    def _grab_pixels(self, action: str, *, include_outside=False):
        doc = self.doc
        layer = doc.layer
        if layer is None:
            return None
        if doc.is_locked(layer):
            self.hint.setText(f"「{layer.name}」已锁定，先解锁再{action}")
            return None
        if not self._finish_selection_preview():
            return None
        if doc.has_selection():
            pixels = doc.extract_selection_pixels(layer)
            what = "选区"
        else:
            pixels = layer.ext() if include_outside else (layer.image, QPoint())
            what = "整层"
        if pixels is None or not image_has_content(pixels[0]):
            self.hint.setText(f"{what}没有可{action}的像素")
            return None
        image, position = pixels
        return layer, QImage(image), position, what

    def _clipboard_from_pixels(self, image, pos, layer_name=""):
        doc = self.doc
        # 复制的是「一块像素」而不是整层：把整层快照清掉，粘贴才会按图片走
        PASTE_BUF.update(image=image, pos=pos, size=(doc.w, doc.h), title=doc.title,
                         layer=layer_name, layers=[])
        QApplication.clipboard().setImage(image)

    def _move_pixels_to_new_layer(self, source, img, pos, base: str, label: str) -> str:
        doc = self.doc
        if len(doc.layers) >= MAX_LAYERS:
            dialogs.tell(self, "图层已满", f"当前版本上限 {MAX_LAYERS} 个图层。")
            return ""
        name = self._new_layer_name(base)

        def apply():
            doc.clear_area(source)
            layer = doc.add_layer(name=name, above=True, select=True)
            layer.set_ext(img, pos, doc.w, doc.h)
            layer.group = source.group
            layer.opacity = source.opacity
            layer.visible = source.visible
            layer.has_content = True
            if doc.has_selection():
                doc.restore_selection((doc.selection, layer))
            doc.recompose()
            return True

        return name if self.run_struct(label, apply) else ""

    def copy_selection(self):
        """复制：有选区就复制选区（可拖动的那一份），没选区就整层复制。"""
        if not self.doc.has_selection():
            self.copy_layers()
            return
        got = self._grab_pixels("复制")
        if got is None:
            return
        layer, img, pos, what = got
        self._clipboard_from_pixels(img, pos, layer.name)
        if self.current_tool != "move":
            self.rail.select("move")
        if self.canvas.begin_float(img, pos, layer):
            self.hint.setText(
                f"已在「{layer.name}」复制{what}　拖动摆位置 · Enter 确认 · Esc 取消")

    def copy_layers(self):
        """整层复制：记住像素、位置和图层属性，Ctrl+V 时原样贴成新图层。

        以前没有选区时 Ctrl+C 只是把像素塞进剪贴板（还是「图片」），
        空图层干脆复制不了；这条路径现在按「复制图层」来处理。
        """
        doc = self.doc
        idxs = sorted(i for i in (self.layers_panel.selected or {doc.active})
                      if 0 <= i < len(doc.layers))
        if not idxs:
            idxs = [doc.active]
        if len(doc.layers) + len(idxs) > MAX_LAYERS:
            dialogs.tell(self, "图层已满",
                         f"再贴 {len(idxs)} 个图层就超过上限 {MAX_LAYERS} 个了。")
            return
        items = []
        for i in idxs:
            src = doc.layers[i]
            # ext() 连画布外的内容一起带上，贴回去位置才对
            image, pos = src.ext()
            mask = src.mask
            mask_data = None
            if mask is not None:
                pixels, origin = mask.ext()
                mask_data = QImage(pixels), QPoint(origin), mask.visible
            items.append({
                "name": src.name,
                "image": QImage(image),
                "pos": QPoint(pos),
                "opacity": src.opacity,
                "blend": src.blend,
                "visible": src.visible,
                # 背景层的「锁定」是它自带的，副本贴出来要能画
                "locked": src.locked and not getattr(src, "is_bg", False),
                "has_content": src.has_content,
                "mask": mask_data,
            })
        first = items[0]
        PASTE_BUF.update(image=QImage(first["image"]), pos=QPoint(first["pos"]),
                         size=(doc.w, doc.h), title=doc.title, layer=first["name"],
                         layers=items)
        # 系统剪贴板也放一份，贴到别的软件 / 另一个窗口时是张图
        QApplication.clipboard().setImage(QImage(first["image"]))
        if len(items) == 1:
            self.hint.setText(f"已复制图层「{first['name']}」（含属性）　Ctrl+V 粘贴成新图层")
        else:
            self.hint.setText(
                f"已复制 {len(items)} 个图层（含属性）　Ctrl+V 会一次贴成 {len(items)} 个新图层")

    def cut_selection(self):
        got = self._grab_pixels("剪切", include_outside=True)
        if got is None:
            return
        layer, img, pos, what = got
        name = self._move_pixels_to_new_layer(layer, img, pos, "剪切", "剪切到新图层")
        if name:
            self._clipboard_from_pixels(img, pos, layer.name)
            self.rail.select("move")
            self.hint.setText(f"已把{what}剪到「{name}」，可直接拖动新图层")

    def move_to_new_layer(self):
        got = self._grab_pixels("移动", include_outside=True)
        if got is None:
            return
        layer, img, pos, what = got
        name = self._move_pixels_to_new_layer(layer, img, pos, "选区", "移到新图层")
        if name:
            self.hint.setText(f"已把{what}原位移到「{name}」")

    def undo(self):
        if self.canvas._retouch is not None:
            self.canvas.finish_retouch(cancel=True)
            return
        if self._filter_state is not None:
            # 预览只是挂在图层上的临时效果，撤销栈里没有它。
            # 直接 doc.undo() 会去撤上一条编辑，而预览还留在画面上，看着就是「撤不回去」。
            self._filter_cancel()
            self.hint.setText("已取消滤镜预览（预览本身不进撤销栈，要撤应用后的效果请再按一次）")
            return
        if self.canvas.has_float():
            self.canvas.cancel_float()
            self.hint.setText("已取消这次复制（还没写进图层，不需要还原像素）")
            return
        if self.canvas.has_transform():
            # 自由变换里：一次退一步（回到上一次调整之前），退到头了才取消整个变换
            if self.canvas.tf_step_back():
                self.hint.setText("自由变换：退回上一步（继续按可一路退，退完再按才是取消变换）")
            else:
                self.canvas.cancel_transform()
                self.hint.setText("已撤回到变换前（自由变换取消）")
            return
        self._apply_history(self.doc.undo)

    def redo(self):
        if self._filter_state is not None:
            self._filter_cancel()
            self.hint.setText("已取消滤镜预览")
            return
        if self.canvas.has_float():
            self.hint.setText("先确认或取消浮动副本，再重做")
            return
        if self.canvas.has_transform():
            if self.canvas.tf_step_forward():
                self.hint.setText("自由变换：重做上一步")
            else:
                self.hint.setText("自由变换里没有可以重做的步骤")
            return
        self._apply_history(self.doc.redo)

    def _apply_history(self, operation):
        self.layers_panel.finish_opacity()
        layers = tuple(self.doc.layers)
        active = self.doc.active
        if operation():
            if tuple(self.doc.layers) != layers or self.doc.active != active:
                self.layers_panel._empty_ok = False
                self.layers_panel.selected = {self.doc.active}
                self.layers_panel.selected_texts.clear()
            self.layers_panel.refresh()
            self.canvas.sync_selection_ants()
            self._refresh_title()
            # 撤销的可能是一条「旋转」：切标签时别又从 _views 里拿回旧角度
            self._save_view()
            self._sync_view_label(self.canvas.zoom)

    # ------------------------------------------------------------ 导入图片
    def import_image_as_layer(self):
        """把一张图片导进当前画布，变成一个新图层（同尺寸按原位，否则居中）。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "导入图片为图层", "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.webp *.gif);;所有文件 (*)")
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            dialogs.tell(self, "打不开", "这个文件不是有效的图片。")
            return
        doc = self.doc
        if len(doc.layers) >= MAX_LAYERS:
            dialogs.tell(self, "图层已满", "当前版本上限 %d 个图层。" % MAX_LAYERS)
            return
        name = self._new_layer_name("图片")
        same = (img.width() == doc.w and img.height() == doc.h)
        x = 0 if same else (doc.w - img.width()) // 2
        y = 0 if same else (doc.h - img.height()) // 2

        def apply():
            nl = doc.add_layer(name=name, above=True, select=True)
            p = QPainter(nl.image)
            p.drawImage(x, y, img)
            p.end()
            nl.has_content = True
            nl.touch()
            doc.recompose()
            return True

        if self.run_struct("导入图片", apply):
            self.hint.setText(
                "已导入「%s」（%d×%d）%s" % (name, img.width(), img.height(),
                                          "，按原位放置" if same else "，居中放置"))

    # ------------------------------------------------------------ 滤镜（预览 → 应用）
    def open_filter(self, key: str):
        key = filters.resolve(key)
        if key is None:
            self.hint.setText("未知滤镜")
            return
        self.canvas.commit_float()
        self.canvas.commit_transform()
        doc = self.doc
        st = self._filter_state
        if st is not None:
            if st["key"] == key:
                return
            st["key"], st["params"] = key, filters.default_params(key)
        else:
            selection, _ = doc.selection_state()
            rect = doc.snap()
            if selection is not None:
                rect = rect.intersected(selection.boundingRect().toAlignedRect())
            if rect.isEmpty():
                self.hint.setText("选区是空的，没有可处理的像素")
                return
            targets = [{"layer": layer, "before": QImage(layer.image)}
                       for layer in doc.layers if not doc.is_locked(layer)]
            if not targets:
                self.hint.setText("没有可处理的未锁定像素图层")
                return
            base = next((target for target in targets if target["layer"] is doc.layer), None)
            selected_layers = {doc.layers[i] for i in self.canvas.layer_selection if 0 <= i < len(doc.layers)}
            selected = [target for target in targets if target["layer"] in selected_layers]
            scopes = {"current": [base] if base is not None else [],
                      "selected": selected, "all": targets}
            scope = ("selected" if len(selected_layers) > 1 and selected else
                     "current" if base is not None else "all")
            st = self._filter_state = {
                "key": key, "params": filters.default_params(key), "scopes": scopes,
                "scope": scope, "rect": rect, "selection": selection,
            }
        self._filter_timer.stop()
        self.canvas.filter_view_changed = self._filter_view_changed
        self._build_options()
        self.hint.setText(f"「{filters.label_for(key)}」预览中")
        self._filter_refresh()

    def _filter_param(self, name: str, value: int):
        st = self._filter_state
        if st is not None:
            st["params"][name] = value
            if not self._filter_timer.isActive():
                self._filter_timer.start()

    def _filter_scope(self, scope):
        st = self._filter_state
        if st is None or not st["scopes"].get(scope):
            return
        st["scope"] = scope
        self._filter_timer.stop()
        self._filter_refresh()

    def _filter_result(self, st, target, preview_limit):
        key, rect = st["key"], st["rect"]
        before = target["before"]
        # Include neighbors outside the selection. The maximum Gaussian radius
        # is 30, and 64 pixels cover the support of its three box passes.
        context = rect.adjusted(-64, -64, 64, 64).intersected(before.rect())
        params = st["params"].copy()
        if key == "line_art":
            if "paper" not in target:
                target["paper"] = not filters.has_transparency(before)
            params["paper"] = target["paper"]
        long_edge = max(context.width(), context.height())
        reduced = bool(preview_limit and long_edge > preview_limit)
        if reduced:
            scale = preview_limit / long_edge
            if "blur_preview" not in target or target["blur_preview"][0] != preview_limit:
                src = before if context == before.rect() else before.copy(context)
                target["blur_preview"] = (preview_limit, src.scaled(
                    QSize(preview_limit, preview_limit), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            src = target["blur_preview"][1]
            params["radius"] *= scale
        else:
            src = before if context == before.rect() else before.copy(context)
        out = filters.apply_filter(key, src, **params)
        if out is None or out.isNull() or out.size() != src.size():
            raise ValueError("输出图像无效")
        out.convertTo(QImage.Format_ARGB32_Premultiplied)
        if not reduced and st["selection"] is None:
            return out
        image = QImage(before)
        p = QPainter(image)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        if st["selection"] is not None:
            p.setClipPath(st["selection"])
        p.setRenderHint(QPainter.SmoothPixmapTransform, reduced)
        p.drawImage(QRectF(context), out, QRectF(out.rect()))
        p.end()
        return image

    def _filter_targets(self, st):
        return st["scopes"][st["scope"]]

    def _large_filter_preview(self):
        return self.doc.w * self.doc.h > filters.FILTER_PREVIEW_PIXELS

    def _filter_view_bounds(self, st):
        return self.canvas._visible_doc_rect(QRectF(self.canvas.rect())).toAlignedRect().intersected(st["rect"])

    def _filter_view_changed(self):
        st = self._filter_state
        if (st is not None and self._large_filter_preview()
                and self._filter_view_bounds(st) != st.get("preview_bounds")
                and not self._filter_timer.isActive()):
            self._filter_timer.start()

    def _queue_filter_preview(self, st, targets):
        bounds = self._filter_view_bounds(st)
        st["preview_bounds"] = bounds
        if bounds.isEmpty():
            self.canvas.filter_preview = None
            return True
        if self._filter_job is not None:
            return True
        doc = self.doc
        work = bounds.adjusted(-64, -64, 64, 64).intersected(doc.snap())
        source_key = (work, st["scope"], doc._view_rev, doc.onion, doc.onion_dim,
                      doc.active, tuple(self.canvas.layer_selection))
        signature = (source_key, bounds, st["key"], st["params"].copy())
        if signature == st.get("preview_signature"):
            return True
        originals = {target["layer"]: target["before"] for target in targets}
        layers = []
        keep = set(self.canvas.layer_selection) | {doc.active}
        ordered = list(enumerate(doc.layers))
        if doc.onion:
            ordered.sort(key=lambda entry: entry[0] in keep)
        for index, layer in ordered:
            visible, opacity = doc.layer_state(layer)
            if not visible or opacity <= 0:
                continue
            if doc.onion and index not in keep and not layer.is_bg:
                opacity *= doc.onion_dim
            mask = layer.mask_image()
            layers.append((QImage(originals.get(layer, layer.image)), opacity,
                           composition_mode(layer.blend), layer in originals,
                           QImage(mask) if mask is not None else None))
        previous = st.get("preview_sources") if st.get("preview_sources_key") == source_key else None
        task = _FILTER_PREVIEW_POOL.submit(
            filters.filter_view_preview, st["key"], signature[-1], (bounds, work, layers), previous)
        self._filter_job = (task, st, signature)
        self._filter_poll.start()
        return True

    def _finish_filter_preview(self):
        task, st, signature = self._filter_job
        if not task.done():
            return
        self._filter_job = None
        self._filter_poll.stop()
        current = self._filter_state
        if current is not st:
            if current is not None and self._large_filter_preview():
                self._filter_refresh()
            return
        st["preview_signature"] = signature
        source_key, bounds, key, params = signature
        try:
            image, work, view, sources = task.result()
        except (ValueError, RuntimeError, MemoryError) as exc:
            self.hint.setText(f"滤镜预览失败　{exc}")
            return
        st["preview_sources_key"], st["preview_sources"] = source_key, sources
        if (bounds == self._filter_view_bounds(st) and key == st["key"]
                and params == st["params"] and source_key[1:4] ==
                (st["scope"], self.doc._view_rev, self.doc.onion)):
            if self.doc.texts:
                painter = QPainter(image)
                painter.scale(image.width() / work.width(), image.height() / work.height())
                painter.translate(-work.x(), -work.y())
                self.doc._draw_composite_texts(painter)
                painter.end()
            self.canvas.filter_preview = (image, work, view, st["selection"])
            self.canvas.update()
        else:
            self._filter_refresh()

    def _filter_refresh(self, *, full=False):
        st = self._filter_state
        if st is None:
            return
        targets = self._filter_targets(st)
        large = self._large_filter_preview()
        if large and not full:
            return self._queue_filter_preview(st, targets)
        # Keep the drag cost bounded on large documents and across many layers.
        preview_limit = 0
        if not full and st["key"] == "blur" and self.canvas.zoom < 1:
            visible_count = sum(self.doc.layer_state(t["layer"])[0] for t in targets)
            preview_limit = max(256, round(850 / max(1, visible_count) ** .5))
        signature = (st["key"], st["params"].copy(), st["scope"], preview_limit, full)
        if signature == st.get("rendered"):
            return True
        results = []
        try:
            for target in targets:
                layer = target["layer"]
                if not full and not self.doc.layer_state(layer)[0]:
                    continue
                if "has_content" not in target:
                    target["has_content"] = image_has_content(target["before"])
                if target["has_content"]:
                    if large:
                        params = st["params"].copy()
                        if st["key"] == "line_art":
                            params["paper"] = not filters.has_transparency(target["before"])
                        result = filters.apply_large_filter(st["key"], target["before"],
                                                            st["rect"], st["selection"], params)
                    else:
                        result = self._filter_result(st, target, preview_limit)
                    results.append((target, result))
        except (ValueError, RuntimeError, MemoryError) as exc:
            self.hint.setText(f"滤镜失败　{exc}")
            return False
        for target in st.get("previewed", []):
            target["layer"].image = QImage(target["before"])
            target["layer"].touch()
        for target, image in results:
            target["layer"].image = image
            target["layer"].touch()
        st["previewed"] = [target for target, _ in results]
        st["rendered"] = signature
        self.doc.recompose(st["rect"])
        self.canvas.update()
        return True

    def _filter_apply(self):
        st = self._filter_state
        if st is None or not self._filter_refresh(full=True):
            return
        self._filter_state = None
        self._filter_timer.stop()
        self.canvas.filter_preview = None
        self.canvas.filter_view_changed = None
        self.canvas.update()
        label = filters.label_for(st["key"])
        results = [(target["layer"], target["before"], QImage(target["layer"].image))
                   for target in st["previewed"] if target["layer"].image != target["before"]]
        if results:
            for layer, _, _ in results:
                layer.has_content = True
            self.doc.push(FilterEdit(results, st["rect"], label))
        self._build_options()
        self.layers_panel.refresh()
        self._sync_history()
        self.hint.setText(f"已应用「{label}」到 {len(results)} 个图层" if results else "滤镜没有改变像素")

    def _filter_cancel(self):
        st = self._filter_state
        if st is None:
            return
        self._filter_state = None
        self._filter_timer.stop()
        self.canvas.filter_preview = None
        self.canvas.filter_view_changed = None
        for target in st.get("previewed", []):
            target["layer"].image = QImage(target["before"])
            target["layer"].touch()
        if st.get("previewed"):
            self.doc.recompose(st["rect"])
        self.canvas.update()
        self._build_options()
        self.hint.setText("已放弃滤镜")

    def _filter_guard(self) -> str:
        """预览中用户想干别的：先问要不要应用。

        返回三态：
          "none"  没有预览，调用方照常干活
          "done"  预览已处理完（应用 / 放弃），**这次操作要吞掉**
          "stay"  用户选了「继续调整」，这次操作也要吞掉

        以前只返回 True/False，`pointer_down` 在对话框关掉后还会继续往下跑，
        于是「点一下 → 弹框 → 关掉框 → 凭空落了一笔」。
        """
        if self._filter_state is None:
            return "none"
        key = self._filter_state["key"]
        ans = dialogs.ask(
            self, "滤镜还没应用",
            "「%s」现在只是预览，还没写进图层。\n要现在应用吗？" % filters.label_for(key),
            [("apply", "应用", "primary"),
             ("drop", "放弃", "danger"),
             ("stay", "继续调整", None)],
            default="apply")
        if ans == "apply":
            self._filter_apply()
            return "done"
        if ans == "drop":
            self._filter_cancel()
            return "done"
        return "stay"

    def _sync_sel_tools(self):
        """没有选区就不显示「剪切 / 复制 / 移到新层」——用户反馈平时碍眼。"""
        box = getattr(self, "sel_tools_box", None)
        if box is not None:
            box.setVisible(bool(self.doc.has_selection()))

    def _filter_key(self, key) -> bool:
        """滤镜预览期间的按键：Esc 放弃、Enter 应用。"""
        if self._filter_state is None:
            return False
        if key == Qt.Key_Escape:
            self._filter_cancel()
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._filter_apply()
            return True
        return False

    def _build_filter_options(self):
        """预览期间的选项栏：参数滑杆 + 取消 + 醒目的应用按钮。"""
        st = self._filter_state
        cap = QLabel("滤镜 · %s" % filters.label_for(st["key"]))
        f = QFont(cap.font())
        f.setBold(True)
        f.setPointSizeF(9.2)
        cap.setFont(f)
        bind_style(cap, lambda: ("color: %s; padding-right: 6px;" % C.ACCENT))
        self.options_layout.addWidget(cap)

        for name, label, lo, hi, default in filters.params_for(st["key"]):
            cur = int(st["params"].get(name, default))
            self._opt_slider(label, lo, hi, cur, "",
                             lambda v, n=name: self._filter_param(n, v), width=150)

        scope = NoWheelCombo()
        scope.setAccessibleName("滤镜应用范围")
        scope.setToolTip("设定滤镜应用范围。跳过锁定图层，有选区时只处理选区内。")
        for key, label in (("current", "当前图层"), ("selected", "选中图层"), ("all", "所有图层")):
            scope.addItem(label, key)
            scope.model().item(scope.count() - 1).setEnabled(bool(st["scopes"][key]))
        scope.setCurrentIndex(scope.findData(st["scope"]))
        scope.currentIndexChanged.connect(lambda _: self._filter_scope(scope.currentData()))
        self.options_layout.addWidget(scope)
        self.options_layout.addStretch(1)

        b_cancel = QPushButton("取消")
        b_cancel.setFixedHeight(24)
        b_cancel.setToolTip("放弃这次滤镜，图层恢复原样（Esc 同效）")
        b_cancel.clicked.connect(self._filter_cancel)
        self.options_layout.addWidget(b_cancel)

        b_ok = QPushButton("✔ 应用")
        b_ok.setFixedHeight(26)
        self._set_shortcut_hint(b_ok, "撤销", "把预览结果写进图层（Enter 应用，可撤销）")
        bind_style(b_ok, lambda: ("QPushButton { background: %s; color: #FFFFFF; border: none;"
            " border-radius: 4px; padding: 0 18px; font-size: 12px;"
            " font-weight: bold; }"
            "QPushButton:hover { background: #4A9CF5; }" % C.ACCENT))
        b_ok.clicked.connect(self._filter_apply)
        self.options_layout.addWidget(b_ok)

    def clear_area(self):
        if self.doc.layer is not None and self.doc.is_locked(self.doc.layer):
            self.hint.setText(f"「{self.doc.layer.name}」已锁定，先解锁再清除")
            return
        edit = self.doc.clear_area()
        if edit:
            self.doc.push(edit)
            self.layers_panel.refresh()
            self.canvas.update()
            self._sync_history()

    def fill_foreground(self):
        if self.doc.layer is not None and self.doc.is_locked(self.doc.layer):
            self.hint.setText(f"「{self.doc.layer.name}」已锁定，先解锁再填充")
            return
        edit = self.doc.fill_area(self.canvas.color)
        if edit:
            self.doc.push(edit)
            self.layers_panel.refresh()
            self.canvas.update()
            self._sync_history()

    def select_all(self):
        self.doc.select_all()
        self.canvas.sync_selection_ants()

    def select_layer_pixels(self):
        if not self._finish_selection_preview():
            return
        if self.doc.select_layer_pixels():
            self.canvas.sync_selection_ants()
            self._sync_history()
        else:
            self.hint.setText("当前图层没有可选的笔迹")

    def _set_selection_brush_size(self, value):
        self.canvas.selection_brush_size = int(value)
        self.canvas.update()

    def deselect(self):
        """取消选择。浮动副本也算「正在选中的东西」，一起取消掉 ——
        否则清完选区，那块虚线框还留在画布上，看着就像「没取消掉」。"""
        if self.canvas.has_float():
            self.canvas.cancel_float()
        self.doc.clear_selection()
        self.canvas.sync_selection_ants()      # 顺带把蚂蚁线计时器停掉
        self.canvas.update()

    def invert_selection(self):
        self.doc.invert_selection()
        self.canvas.sync_selection_ants()

    # ------------------------------------------------------------ 图层
    def _panel_focused(self) -> bool:
        """焦点（或它的父级）是不是在图层面板里。"""
        w = QApplication.focusWidget()
        if w is None:
            return False
        return w is self.layers_panel or self.layers_panel.isAncestorOf(w)

    def _on_canvas_touched(self):
        """在画布上开始画 / 移动 / 填充：取消图层面板里的文字选中。"""
        if getattr(self.layers_panel, "active_text", None) is None:
            return
        self.layers_panel.active_text = None
        self.layers_panel._sync_active()

    # ------------------------------------------------------------ 拖入图片
    def _on_files_dropped(self, paths, pos):
        projects = [path for path in paths if os.path.splitext(path)[1].lower() in PROJECT_SUFFIXES]
        images = [path for path in paths if path not in projects]
        if images:
            self._add_dropped_images(images, pos)
        for path in projects:
            self.open_project_file(path)

    def _add_dropped_images(self, paths, pos):
        """从资源管理器拖进来的图片：每张图一个图层，落在鼠标位置。"""
        paths = [p for p in (paths or []) if os.path.isfile(p)]
        if not paths:
            return
        doc = self.doc
        if len(doc.layers) + len(paths) > MAX_LAYERS:
            dialogs.tell(self, "图层已满",
                         f"当前版本上限 {MAX_LAYERS} 个图层，这次拖进来 "
                         f"{len(paths)} 张图放不下了。")
            return
        added, failed = [], []

        def apply():
            for path in paths:
                img = load_image_file(path)
                if img.isNull():
                    failed.append(os.path.basename(path))
                    continue
                name = os.path.splitext(os.path.basename(path))[0].strip() or "图片"
                layer = doc.add_layer(name=name[:24], above=True, select=True)
                # 以落点为中心：拖到哪儿就放哪儿，超出画布的部分也会保留
                x = int(round(pos.x() - img.width() / 2.0))
                y = int(round(pos.y() - img.height() / 2.0))
                layer.set_ext(img, (x, y), doc.w, doc.h)
                layer.has_content = True
                layer.touch()
                added.append((layer, img))
            doc.recompose()
            return bool(added)

        if not self.run_struct("拖入图片", apply):
            self.hint.setText("拖进来的文件读不出图像　支持 png / jpg / bmp / gif / webp / tif")
            return
        first, img = added[0]
        more = f" 等 {len(added)} 张" if len(added) > 1 else ""
        self.hint.setText(
            f"已把「{first.name}」{img.width()}×{img.height()} 拖成新图层{more}"
            "　移动工具可以接着摆位置")
        if failed:
            self.hint.setText(self.hint.text() + f"（{len(failed)} 个文件读不出图像）")
        self.layers_panel.refresh()
        self.canvas.update()

    def run_struct(self, label: str, fn):
        """执行一次图层结构变更，并记录成可撤销的一步。"""
        doc = self.doc
        edit = StructEdit(doc, label)
        ok = fn()
        if ok is False:
            return False
        edit.capture(doc)
        doc.push(edit)
        # 结构变了：允许面板重新自动选中当前图层（比如刚新建的那一层）
        self.layers_panel._empty_ok = False
        self.layers_panel.refresh()
        self.canvas.update()
        self._refresh_title()
        return True

    def layer_action(self, code: int):
        doc = self.doc
        cur = doc.layer
        bg_cur = bool(cur is not None and getattr(cur, "is_bg", False))
        # 正在编辑某段文字时点「垃圾桶」= 删掉这段文字，不是删图层
        if code == 3:
            # 图层面板里选中了文字对象：垃圾桶 / Backspace 删的就是这段字。
            # （以前这里只认「正在编辑」的那段，选中文字后按垃圾桶会删掉
            #   列表里下面那个图层 —— 用户反馈的 bug。）
            if self.layers_panel.remove_selection():
                self._sync_history()
                return
            idx = getattr(self.canvas, "_edit_index", None)
            if idx is not None and 0 <= idx < len(doc.texts):
                from core import TextEdit as _TextEdit
                self.canvas.cancel_text()
                edit = _TextEdit(doc, "删除文字")
                doc.remove_text(idx)
                edit.capture(doc)
                doc.push(edit)
                self.layers_panel.refresh()
                self.canvas.update()
                self._sync_history()
                self.hint.setText("已删除这段文字")
                return
            # 没有选中图层时保留当前画布内容。
            if not (self.layers_panel.selected
                    or getattr(self.layers_panel, "selected_texts", set())):
                self.hint.setText(
                    "没有选中任何图层 / 文字　点一下图层面板里的行选中，再按删除")
                return
        if code == 8:                     # 解散组（工具条按钮 / 右键菜单 / 菜单）
            self.ungroup()
            return
        if code in (1, 2) and len(doc.layers) >= MAX_LAYERS:
            dialogs.tell(self, "图层已满",
                          f"当前版本上限 {MAX_LAYERS} 个图层（远高于 50 个的下限）。")
            return
        if code == 3 and bg_cur:
            self.hint.setText("背景层不能删除；想变白用「用前景色填充」，想清空用「清除图层内容」")
            return
        if code in (5, 6) and bg_cur:
            self.hint.setText("背景层固定在最底层，不能上移 / 下移")
            return
        if code == 3 and len(doc.layers) <= 1:
            self.hint.setText("至少要保留一个图层")
            return
        sel_now = sorted(getattr(self.layers_panel, "selected", set()))
        if code == 4 and len(sel_now) < 2 and doc.active == 0:
            self.hint.setText("最底层无法向下合并（可 Ctrl 多选几个图层再合并）")
            return
        if code == 7:
            # 选中的文字对象（可能多段）也一起装进新组
            tsel = sorted(k for k in getattr(self.layers_panel, "selected_texts", set())
                          if 0 <= k < len(doc.texts))
            at = getattr(self.layers_panel, "active_text", None)
            if not tsel and at is not None and 0 <= at < len(doc.texts):
                tsel = [at]
            sel = sorted(getattr(self.layers_panel, "selected", set()))
            if not sel and not tsel:
                sel = [doc.active]      # 什么都没选就按当前图层来
            # 背景层固定在最底层，不进组：否则整组一隐藏画布就全黑了
            sel = [i for i in sel if not getattr(doc.layers[i], "is_bg", False)]
            if not sel and not tsel:
                self.hint.setText("背景层不能加入组　请先选中组以外的图层")
                return
            name, ok = dialogs.get_text(
                self, "新建图层组", "组名：", text=f"组 {len(doc.groups) + 1}")
            if not ok:
                return
            gname = (name or f"组 {len(doc.groups) + 1}").strip()
            if self.run_struct("新建图层组",
                               lambda: doc.add_group(gname, sel, tsel) is not None):
                bits = []
                if sel:
                    bits.append(f"{len(sel)} 个图层")
                if tsel:
                    bits.append(f"{len(tsel)} 段文字")
                self.hint.setText("已把 " + " + ".join(bits) + f" 放进「{gname}」"
                                  "　右键组标题可重命名 / 解散，双击组名也能改")
            return

        labels = {1: "新建图层", 2: "复制图层", 3: "删除图层",
                  4: "合并图层", 5: "上移图层", 6: "下移图层"}

        def apply():
            if code == 1:
                return doc.add_layer() is not None
            if code == 2:
                return doc.duplicate_layer() is not None
            if code == 3:
                return doc.remove_layer()
            if code == 4:
                sel = sorted(getattr(self.layers_panel, "selected", set()))
                if len(sel) >= 2:
                    return doc.merge_layers(sel)
                return doc.merge_down()
            if code == 5:
                return doc.move_layer(doc.active, 1)
            if code == 6:
                return doc.move_layer(doc.active, -1)
            return False

        if self.run_struct(labels.get(code, "图层操作"), apply):
            self.hint.setText(labels.get(code, ""))

    def ungroup(self):
        doc = self.doc
        at = getattr(self.layers_panel, "active_text", None)
        if at is not None and 0 <= at < len(doc.texts):
            it = doc.texts[at]
            gid = getattr(it, "group", "")
            if not gid or gid not in doc.groups:
                self.hint.setText("这段文字不在任何组里　把它拖到组标题上就能进组")
                return
            g = doc.groups[gid]
            if self.run_struct("解散图层组", lambda: doc.dissolve_group(gid)):
                self.hint.setText(f"已解散「{g.name}」，里面的图层和文字都还在")
            return
        g = doc.group_of(doc.layer)
        if g is None:
            self.hint.setText("当前图层不在任何组里　先在组里选一个图层，"
                              "或用「新建组」把几个图层装起来")
            return
        gid = doc.layer.group
        n = len(doc.group_members(gid)) + len(doc.group_texts(gid))
        if self.run_struct("解散图层组", lambda: doc.dissolve_group(gid)):
            self.hint.setText(f"已解散「{g.name}」，{n} 项内容都还在（只是不再成组）")

    # ------------------------------------------------------------ 自由变换
    def free_transform(self):
        if self._filter_state is not None and self._filter_guard() != "none":
            return
        if self.canvas.begin_transform():
            self.canvas.setFocus()

    # ------------------------------------------------------------ 视图
    def fit_view(self):
        self.canvas.fit()

    def configure_rotation_step(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("旋转步长设置")
        dialog.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        layout = QVBoxLayout(dialog)
        keys = [self.keys.label(name) for name in ("画布逆时针旋转", "画布顺时针旋转")]
        layout.addWidget(QLabel("适用于 " + "、".join([label for label in keys if label] + ["Alt+滚轮"])))
        form = QFormLayout()
        box = QSpinBox()
        box.setRange(1, 180)
        box.setSuffix("°")
        box.setValue(self.canvas.rotation_step)
        box.setAccessibleName("快捷键每次旋转角度")
        form.addRow("每次旋转", box)
        layout.addLayout(form)
        buttons = QDialogButtonBox()
        ok = buttons.addButton("确定", QDialogButtonBox.AcceptRole)
        ok.setObjectName("primary")
        buttons.addButton("取消", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            self._set_rotation_step(box.value())
        dialog.deleteLater()

    def _set_rotation_step(self, step):
        self._qsettings().setValue("canvas/rotation_step", step)
        for window in QApplication.topLevelWidgets():
            if isinstance(window, MainWindow):
                window.canvas.rotation_step = step

    # -- 画布视角的撤销 ------------------------------------------------
    def _begin_view_rotation(self):
        """开始一次旋转手势：把当前视角记下来（已经有记录就不覆盖）。"""
        if self._rot_before is None:
            self._rot_before = self.canvas.view_state()

    def _commit_view_rotation(self, label="旋转画布"):
        """结束旋转：角度真的变了才记一条撤销。"""
        self._rot_timer.stop()
        before = self._rot_before
        self._rot_before = None
        if before is None or self.doc is None:
            return
        after = self.canvas.view_state()
        if abs(after[1] - before[1]) < 1e-6:      # 角度没变，不用记
            return
        self.doc.push(_ViewEdit(self.canvas, before, after, label))
        self._sync_history()
        self._save_view()
        self.hint.setText(f"{label}：{after[1]:.1f}°（Ctrl+Z 可以撤回）")

    def _on_rotation_requested(self, _delta=0.0):
        """Alt+滚轮：先记下起点，等停下来再合并成一步撤销。"""
        self._begin_view_rotation()
        self._rot_timer.start()

    def rotate_canvas(self, direction):
        self._begin_view_rotation()
        self.canvas.rotate_view(direction)
        self._commit_view_rotation()

    def reset_canvas_rotation(self):
        if abs(self.canvas.view_angle) < 1e-6:
            return
        self._begin_view_rotation()
        self.canvas.set_view_angle(0.0)
        self._commit_view_rotation("画布回正")

    def set_wheel_pan(self, enabled):
        self.canvas.wheel_pan = bool(enabled)
        self._qsettings().setValue("canvas/wheel_pan", self.canvas.wheel_pan)

    def _on_rail_zoom(self, up: bool):
        self.canvas.zoom_step(bool(up))
        self.hint.setText(f"缩放 {self._zoom_text(self._relative_zoom())}"
                          "　（触摸板双指捏合也能缩放，双指滑动平移画布）")

    def reset_workspace(self):
        """复位工作区：左侧工具栏宽度、顶部选项栏高度、右侧各栏比例都回到默认。"""
        self._apply_workspace_defaults()
        self._save_window_state()
        self.hint.setText("工作区已复位（左侧工具栏 / 顶部选项栏 / 右侧面板比例都回到默认）")

    def _apply_workspace_defaults(self):
        # 恢复默认折叠状态，再按实际内容分配分栏尺寸。
        if self.doc.pixel_art:
            self._set_pixel_workspace(False)
        self.color_panel.set_collapsed(False)
        self.brush_panel.set_collapsed(False)
        self.preset_bar.set_collapsed(False)
        self.inspector_tabs.setCurrentIndex(0)
        if self.brush_panel._scroll is not None:
            self.brush_panel._scroll.verticalScrollBar().setValue(0)
        for sp in (self.main_split, self.dock_split,
                   self.top_split, self.left_split, self.canvas_split):
            if sp is not None:
                sp.setSizes(self._splitter_defaults(sp))
        if self.doc.pixel_art:
            self._set_pixel_workspace(True)
        self.canvas.update()

    # ------------------------------------------------------------ 其它
    def show_settings(self, page=0):
        prefs = Preferences(self._qsettings())
        dialog = SettingsDialog(prefs, self, page)
        if dialog.exec() == QDialog.Accepted:
            prefs.save()
            if theme_mode() != prefs.appearance:
                apply_theme(QApplication.instance(), prefs.appearance)
            for window in QApplication.topLevelWidgets():
                if isinstance(window, MainWindow):
                    window.apply_preferences(prefs)
        dialog.deleteLater()

    def show_shortcuts(self):
        self.show_settings(page=2)

    def _set_shortcut_hint(self, widget, command, text):
        widget._shortcut_hint = command, text
        widget.setToolTip(self.keys.hint(text, command))

    def autosave_documents(self):
        canvas = self.canvas
        in_progress = (self._filter_state is not None
                       or self.layers_panel._opacity_edit is not None or canvas.has_transform()
                       or canvas.has_float() or canvas.has_text()
                       or canvas._stroke is not None or canvas._smudge is not None or canvas._retouch is not None
                       or canvas._move is not None or canvas._text_move is not None)
        return (doc for doc in self.docs if doc is not self.doc or not in_progress)

    def apply_preferences(self, prefs):
        self.preferences, self.keys = prefs, prefs.keys
        self.canvas.tablet_profile = prefs.tablet
        self.canvas.set_refresh_mode(prefs.canvas_refresh)
        self.color_panel.set_picker_style(prefs.color_picker)
        autosave_service().configure(prefs.autosave_enabled, prefs.autosave_minutes,
                                     prefs.project_history_enabled)
        for doc in self.docs:
            doc.set_undo_limit(prefs.undo_limit)
            if not prefs.project_history_enabled:
                discard_project_history(doc)
        if self.canvas.has_transform():
            tf = self.canvas._tf
            trim_history(tf.steps, tf.redo_steps, prefs.undo_limit)
        self._sync_history()
        for command, (action, text) in self._shortcut_actions.items():
            label = self.keys.label(command)
            action.setText(f"{text}\t{label}" if label else text)
        self.rail.apply_preferences(prefs)
        for widget in self.findChildren(QWidget):
            hint = getattr(widget, "_shortcut_hint", None)
            if hint is not None:
                self._set_shortcut_hint(widget, *hint)
            icon = getattr(widget, "_themed_icon", None)
            if icon is not None:
                widget.setIcon(icons.icon(icon[0], C.ICON, icon[1]))
        self.layers_panel.update_shortcut_hints(self.keys)
        self.brush_panel.update_shortcut_hints(self.keys)
        self._sync_sym_bar()
        self._sync_view_label(None)

    def show_about(self):
        AboutDialog(APP_NAME, APP_VERSION, self).exec()

    def show_sponsor(self):
        SponsorDialog(self).exec()

    def _typing(self):
        widget = QApplication.focusWidget()
        return isinstance(widget, (QLineEdit, QSpinBox, QTextEdit, QPlainTextEdit))

    def _nudge_size(self, up: bool):
        # 改的是「当前工具那支笔」：橡皮 / 涂抹 各有自己的笔径，
        # 以前这里写死 self.brush，所以在橡皮上按 [ ] 改的其实是画笔。
        b = self._tool_brush()
        if self.canvas.uses_pixel_pen():
            size = b.size + (1 if up else -1)
        else:
            size = b.size * (1.18 if up else 0.85)
        size = max(1.0, min(400.0, size))
        # 喷点类的笔尖不能超过范围；键盘调大时也守这个规则。
        if b.kind in SPRAY_KINDS and b.spread > 0.001:
            size = min(size, b.spread)
        self._set_size(size)
        self._build_options()
        self.canvas.update()
        self.hint.setText(f"笔刷大小 {int(round(size))} px")

    def _press_command(self, event, *, layer_panel=False, reference_only=False):
        command = self.keys.command(event)
        if self._typing():
            return False
        if reference_only and command not in ("放大", "缩小", "适应窗口", "实际像素"):
            return False
        if command is None:
            return False
        if command in ("删除", "清除内容"):
            if self.canvas.has_transform():
                return True
            if not event.isAutoRepeat():
                if command == "清除内容" or (self.doc.has_selection() and not layer_panel):
                    self.clear_area()
                else:
                    self.layer_action(3)
            return True
        if command in ("临时抓手", "吸管"):
            if not event.isAutoRepeat():
                self._held_shortcuts[event.key()] = command
                if command == "吸管":
                    self._start_eyedropper_press("key")
                else:
                    self.canvas.set_space_pan(True)
            return True
        if command in ("撤销", "重做"):
            if not event.isAutoRepeat():
                (self.undo if command == "撤销" else self.redo)()
            return True
        if command in self._shortcut_actions:
            action = self._shortcut_actions[command][0]
            if action.isEnabled() and (not event.isAutoRepeat() or command in (
                    "画布顺时针旋转", "画布逆时针旋转", "放大", "缩小")):
                action.trigger()
            return True
        tool_keys = {
            "移动图层": "move", "画笔": "brush", "橡皮": "eraser", "涂抹": "smudge",
            "锐化": "sharpen", "液化": "liquify", "选区画笔": "selection_brush",
            "填充": "bucket", "矩形选框": "marquee", "椭圆选框": "ellipse",
            "套索": "lasso", "矩形工具": "rect", "文字": "text", "抓手": "hand",
        }
        if command in tool_keys:
            self.rail.select(tool_keys[command])
        elif command == "切换形状":
            index = SHAPE_TOOLS.index(self.current_tool) if self.current_tool in SHAPE_TOOLS else 0
            self.rail.select(SHAPE_TOOLS[(index + 1) % len(SHAPE_TOOLS)])
        elif command in ("缩小笔径", "放大笔径"):
            self._nudge_size(command == "放大笔径")
        elif command == "交换前景和背景色":
            self.swap_colors()
        else:
            return False
        return True

    def handle_delete_key(self, event, *, from_layers=False):
        return (self.keys.command(event) in ("删除", "清除内容")
                and self._press_command(event, layer_panel=from_layers))

    def _release_command(self, event):
        if event.key() not in self._held_shortcuts:
            return False
        if not event.isAutoRepeat():
            command = self._held_shortcuts.pop(event.key())
            if command == "吸管":
                if self._eyedropper_press == "key":
                    self._finish_eyedropper_press(True)
            else:
                self.canvas.set_space_pan(False)
        return True

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (QEvent.Enter, QEvent.TabletMove):
            canvas = self.canvas
            if (canvas._inside and not canvas._tablet_contact and isinstance(obj, QWidget)
                    and obj is not canvas and not canvas.isAncestorOf(obj)
                    and not obj.isAncestorOf(canvas)):
                canvas._mark_inside(False)
        if kind in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease) and isinstance(obj, QWidget):
            target = obj.window()
            if target is self or (self._refwin is not None and target is self._refwin):
                if kind == QEvent.ShortcutOverride:
                    command = self.keys.command(event)
                    allowed = (target is self or
                               command in ("放大", "缩小", "适应窗口", "实际像素"))
                    handled = bool(command) and allowed and not self._typing()
                elif kind == QEvent.KeyPress:
                    handled = self._press_command(event, layer_panel=(
                        obj is self.layers_panel or self.layers_panel.isAncestorOf(obj)),
                        reference_only=target is not self)
                else:
                    handled = self._release_command(event)
                if handled:
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if self._press_command(event):
            event.accept()
            return
        if self.canvas.has_transform() and not self._typing():
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.canvas.commit_transform()
                return
            if event.key() == Qt.Key_Escape:
                self.canvas.cancel_transform()
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self._release_command(event):
            event.accept()
            return
        super().keyReleaseEvent(event)

    def event(self, event):
        if event.type() == QEvent.WindowDeactivate and getattr(self, "canvas", None) is not None:
            self._held_shortcuts.clear()
            self.canvas.set_space_pan(False)
            self._finish_eyedropper_press()
        return super().event(event)

    def closeEvent(self, e):
        while self.docs and not self._force_close:
            index = self.doc_index
            if not self._confirm_document_close(index):
                e.ignore()
                return
            self._remove_document(index)
        self._layout_timer.stop()
        self._save_window_state()
        if self._refwin is not None:
            try:
                self._refwin._save()          # 参考图窗口的位置 / 透明度
            except Exception:
                pass
        self._save_tool_brushes()             # 橡皮 / 涂抹的笔径、硬度
        self._save_prefs()                    # 前景/背景色、当前工具、对称…
        try:
            self.brush_panel.flush_save()     # 画笔调过的参数要存下来
        except Exception:
            pass
        e.accept()
