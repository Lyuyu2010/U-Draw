# -*- coding: utf-8 -*-
"""U Draw - 画布视图：绘画 / 压感 / 移动 / 缩放 / 选区"""

import math
import os
import time

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSizeF,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QCursor, QImage, QImageReader, QInputDevice,
                           QKeyEvent, QPainter, QPainterPath, QPainterPathStroker, QPen, QPixmap,
                           QPolygonF, QRegion, QTextCursor, QTransform)
from PySide6.QtWidgets import QApplication, QWidget

from canvas_refresh import DisplayRefresh, REFRESH_MODES, effective_refresh_rate
from deform import MESH_SIDE, mesh_outline
from core import (Brush, Document, GroupEdit, LayerStrokes, MoveOp, PixelEdit, PixelStroke, SPRAY_KINDS,
                  ReducedComposite, SmudgeStroke, Stroke, TextEdit, TextItem, TransformOp,
                  flood_fill, image_has_content, layer_transform_bounds, new_symmetry, pixel_line,
                  pixel_selection_path, pixel_stamp_rect, symmetry_targets)
from project_format import PROJECT_SUFFIXES
import text_tool
import fonts as fontlib
from theme import C
from tablet_profile import TabletProfile
from retouch_tools import LOCAL_RETOUCH_TOOLS, RETOUCH_TOOLS, LiquifyStroke, SharpenStroke

MIN_ZOOM, MAX_ZOOM = 0.005, 32.0
HIRES_EDGE, HIRES_MAX_ZOOM, PIXEL_MAX_ZOOM = 3840, 64.0, 128.0
# 放大到这个倍率以上才切成「像素清晰」（不平滑）。见 paintEvent 里的说明。
SMOOTH_ZOOM_LIMIT = 4.0

# 拖进来就能当图层用的图片后缀
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff",
              ".ppm", ".pgm", ".jp2", ".ico")


def load_image_file(path: str) -> QImage:
    """读一张图片（自动按 EXIF 方向摆正）。读不出来返回空图。"""
    r = QImageReader(path)
    r.setAutoTransform(True)
    img = r.read()
    if img.isNull():
        img = QImage(path)          # 少数格式 QImageReader 不认，再兜一次
    return img



def _checker() -> QPixmap:
    pm = QPixmap(16, 16)
    pm.fill(QColor("#5E5E5E"))
    p = QPainter(pm)
    p.fillRect(0, 0, 8, 8, QColor("#767676"))
    p.fillRect(8, 8, 8, 8, QColor("#767676"))
    p.end()
    return pm


CHECKER = None


class Canvas(QWidget):
    zoomChanged = Signal(float)
    viewRotated = Signal(float)
    rotationRequested = Signal(float)   # Alt+滚轮要转了：先通知窗口记一步撤销
    pressureChanged = Signal(float)
    cursorMoved = Signal(QPointF)
    docChanged = Signal()
    historyChanged = Signal()
    selectionChanged = Signal()   # 选区有任何变化（新建 / 取消 / 撤销）
    colorPicked = Signal(QColor)
    brushSizeChanged = Signal(float)
    brushOpacityChanged = Signal(float)
    brushUsed = Signal()              # 实际落笔后记录最近使用，而非移动 / 缩放等操作
    blocked = Signal(str)
    transformChanged = Signal(bool)
    layerPicked = Signal(int, int)      # (图层索引, 修饰键)
    symmetryChanged = Signal()
    symmetryPickCancelled = Signal()
    textCommitted = Signal(str, int)    # 文字落定后带上它的名字和下标
    canvasTouched = Signal()            # 在画布上开始操作了（图层面板据此取消文字选中）
    filesDropped = Signal(list, QPointF)  # 从外面拖进来的图片（路径列表, 落点文档坐标）
    textEditing = Signal(int)           # 开始编辑第 N 段文字（选项栏要跟着刷新）

    def __init__(self, doc: Document, parent=None, *, use_gpu=False):
        super().__init__(parent)
        self._gpu_view = None
        global CHECKER
        if CHECKER is None:
            CHECKER = _checker()
        self.doc = doc
        self._reduced_onion = ReducedComposite()
        self._onion_source_key = None
        self.zoom = 1.0
        self.ox = 0.0
        self.oy = 0.0
        self._angle = 0.0
        self._cos, self._sin = 1.0, 0.0
        self.wheel_pan = False
        self.rotation_step = 15
        self.tool = "brush"
        self.brush = Brush()
        self.pixel_brush = Brush(size=1, pressure_size=False)
        self.pixel_eraser = Brush(size=1, pressure_size=False)
        # 橡皮 / 涂抹各有自己的一套笔尖参数（大小、硬度、不透明度、流量…）。
        # 以前三把工具共用一个 Brush，换橡皮就把画笔的大小也改了；
        # 这里分开存，切回画笔时原来的大小还在（和 PS 一样）。
        self.eraser_brush = Brush(name="橡皮", kind="round", size=40, hardness=1.0,
                                  opacity=1.0, flow=1.0, spacing=0.05, build_up=True,
                                  min_size=0.5, pressure_size=True)
        self.smudge_brush = Brush(kind="round", size=100, hardness=0.8,
                                  opacity=1.0, flow=1.0, spacing=0.06,
                                  min_size=0.6, pressure_size=True)
        self.color = QColor(20, 20, 20)
        self.secondary = QColor(255, 255, 255)
        self.simulate_pressure = False  # 鼠标默认等粗；需要时可手动开（数位板始终用真实压力）

        self._stroke = None
        # 浮动副本：复制出来的那一份还没落地时挂在这里
        self._float = None
        self._float_drag = None
        # 主窗口挂上来的钩子：滤镜预览期间拦住「想干别的」的操作
        self.filter_guard = None     # 返回 False = 吞掉这次操作
        self.filter_key = None       # 返回 True = 这次按键已被滤镜处理
        self._retouch = None
        self.eraser_mode = "hard"
        self.sharpen_brush = Brush(size=90, pressure_size=False)
        self.liquify_brush = Brush(size=100, pressure_size=False)
        self.sharpen_strength, self.sharpen_radius = 65, 2
        self.sharpen_protect = True
        self.liquify_strength, self.liquify_mode = 45, "push"
        self._panning = False
        self._pan_from = QPointF()
        self._pan_origin = (0.0, 0.0)
        self._space = False
        self.temporary_eyedropper = False
        self._mouse = QPointF(-100, -100)
        self._inside = False
        self._pressure = 1.0
        self._last_pressure = 1.0
        self._tablet_contact = False
        self.tablet_profile = TabletProfile()
        self._tablet_last = None
        self._tablet_time = 0.0
        self._tablet_erase = False
        # 最近一次压力的来源："tablet" 数位板真实压力 / "mouse" 按速度模拟
        # 状态栏据此显示「笔压·笔」还是「笔压·模拟」，用户一眼能看出驱动有没有送压力
        self.pressure_source = "mouse"
        # 视图在「适应窗口」状态时会跟着窗口大小自动居中；
        # 用户一旦自己缩放 / 平移就不再干预。
        self._auto_fit = True

        self._move = None
        self._moves = None
        self.move_auto_select = False
        self._pick_skipped = None    # 自动选择时略过的锁定图层（只用于提示）
        self.layer_selection = []
        self.multi_draw = False
        self.filter_preview = None
        self.filter_view_changed = None
        self._move_start = None
        self._shape_start = None
        self._shape_end = None
        self._shape_before = None
        self._pixel_shape_preview = None
        self.pixel_shape_width = 1
        self.shape_fill = False
        self.shape_width = 8.0
        self._tf = None
        self._tf_peers = []
        self._tf_mode = None
        self.tf_corner_mode = False
        self.tf_mesh_mode = False
        self._tf_handle = -1
        self._tf_start = None
        self._tf_saved = None
        self._tf_preview = QTimer(self)
        self._tf_preview.setInterval(16)
        self._tf_preview.setTimerType(Qt.PreciseTimer)
        self._tf_preview.setSingleShot(True)
        self._tf_preview.timeout.connect(self._render_transform_drag)

        self._sel_start = None
        self._sel_path = None
        self._pixel_sel_preview = None
        self._sel_mode = "new"
        self._sel_points = []
        self.selection_brush_size = 40

        # ---- 对称 / 涂抹 / 文字 ----
        self.symmetry = new_symmetry(doc.w, doc.h)
        self.pick_symmetry = False        # 等待用户点一下设定对称轴心
        self._sym_drag = False            # 正在拖对称轴心
        self._sym_hot = False             # 光标停在轴心手柄上（换手形光标）
        self.smudge_strength = 0.35       # 涂抹力度（PS 的默认手感约 20%，这里给足一点）
        self.smudge_finger = False
        self._smudge = None
        self.text_family = fontlib.default_family()
        self.text_size = 48.0
        self.text_bold = False
        self.text_italic = False
        self.text_align = "left"
        # 文字有自己的一份颜色，不跟前景色走：改前景色不会把正在打的字染成别的颜色
        self.text_color = QColor(20, 20, 20)
        self.text_keep_parent = None      # 选项栏（改字体时不落字）
        self._text = None                 # text_tool.TextOverlay
        self._edit_index = None           # 正在改的是第几段文字（None = 新建）
        self._text_move = None            # [TextItem, 起点, 原 x, 原 y]
        self._prev_cursor = QRegion()       # 上一次画笔光标圈的位置（局部刷新时要擦）
        self._range_preview_until = 0.0   # 调范围时在画布上临时显示光圈
        self._range_preview_pos = QPointF(-100, -100)
        self._text_edit = None            # 拖动文字时的撤销记录

        self._ants = 0
        self._ants_timer = QTimer(self)
        self._ants_timer.setInterval(110)
        self._ants_timer.timeout.connect(self._tick_ants)
        self._last_speed = 0.0
        # 用一次合成呈现同一帧采集的笔迹，保留中间拐点和压力。
        self._stroke_pending = None
        self._stroke_timer = QTimer(self)
        self._stroke_timer.setSingleShot(True)
        self._stroke_timer.setTimerType(Qt.PreciseTimer)
        self._stroke_timer.timeout.connect(self._flush_stroke_move)
        self._frame_damage = QRegion()
        self._frame_due = 0.0
        self._swap_due = 0.0
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setTimerType(Qt.PreciseTimer)
        self._frame_timer.timeout.connect(self._flush_frame)
        self._display_refresh = DisplayRefresh(self)
        self._display_refresh.changed.connect(self._update_refresh_rate)
        self.set_refresh_mode("auto")
        # 悬停看门狗：数位板移出画布时 leaveEvent 不一定来，靠它兜底把笔尖圈擦掉
        self._hover_watch = QTimer(self)
        self._hover_watch.setInterval(200)
        self._hover_watch.timeout.connect(self._check_pointer_over)
        self._cursor_shape = None

        self.setMouseTracking(True)
        self.setTabletTracking(True)
        self.grabGesture(Qt.PinchGesture)      # 触摸板 / 触摸屏捏合缩放
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setCursor(Qt.CrossCursor)
        self.setMinimumSize(320, 240)
        # 从资源管理器拖图片进来 = 新建一个图层
        self.setAcceptDrops(True)
        self._drop_hot = False
        # 放大时是否平滑插值。默认关：100% 以上每个文档像素就是屏幕上的一块方块，
        # 硬笔描线的边缘才是它真正的样子（视图菜单里可以打开）。
        self.smooth_zoom = False
        if use_gpu:
            self._initialize_gpu()

    def _initialize_gpu(self):
        try:
            from gpu_view import GLViewport, hardware_renderer
            renderer = hardware_renderer()
            if renderer:
                self._gpu_view = GLViewport(self, renderer)
                self._gpu_view.frameSwapped.connect(self._frame_swapped)
                self._gpu_view.setGeometry(self.rect())
                self._gpu_view.lower()
        except (ImportError, RuntimeError):
            self._gpu_view = None

    def showEvent(self, event):
        super().showEvent(event)
        self._display_refresh.bind(self.window().windowHandle())
        self.update()
        if self._gpu_view is not None:
            QTimer.singleShot(0, self._check_gpu)

    def _check_gpu(self):
        view = self._gpu_view
        if view is not None and self.isVisible() and not view.isValid():
            self._disable_gpu()

    def _disable_gpu(self):
        view, self._gpu_view = self._gpu_view, None
        if view is not None:
            self._swap_due = 0.0
            view.clear_document()
            view.hide()
            view.deleteLater()
            self.update()

    def set_refresh_mode(self, mode):
        self.refresh_mode = mode if mode in REFRESH_MODES else "auto"
        self._update_refresh_rate()

    def _update_refresh_rate(self):
        self.refresh_hz = effective_refresh_rate(self.refresh_mode, self._display_refresh.rate)
        self._frame_period = 1.0 / self.refresh_hz
        self._stroke_timer.setInterval(max(1, min(10, int(self._frame_period * 1000))))
        self._frame_due = self._swap_due = 0.0
        self._frame_timer.stop()
        self._flush_frame()

    def update(self, *args):
        if not hasattr(self, "_frame_timer"):
            super().update(*args)
            return
        region = self.rect() if not args else args[0] if len(args) == 1 else QRect(*args)
        self._frame_damage |= QRegion(region)
        if not self._frame_timer.isActive():
            self._flush_frame()

    def _flush_frame(self):
        if self._frame_damage.isEmpty() or not self.isVisible():
            return
        now = time.monotonic()
        view = self._gpu_view
        gpu = view is not None and view.isValid()
        vsync = gpu and self.refresh_mode == "vsync"
        deadline = max(self._frame_due, self._swap_due) if vsync else self._frame_due
        if deadline > now:
            self._frame_timer.start(max(1, math.ceil((deadline - now) * 1000)))
            return
        # Keep the fractional interval so a 120 Hz target can alternate 8 and 9 ms waits.
        next_frame = self._frame_due + self._frame_period
        self._frame_due = next_frame if next_frame > now else now + self._frame_period
        damage, self._frame_damage = self._frame_damage, QRegion()
        if gpu:
            if vsync:
                # A missing swap notification must not strand a pending update.
                self._swap_due = now + 2 * self._frame_period
            view.update(damage)
        else:
            super().update(damage)

    def _frame_swapped(self):
        if not self._swap_due:
            return
        self._swap_due = 0.0
        self._frame_timer.stop()
        self._flush_frame()

    def rendering_backend(self):
        view = self._gpu_view
        return ("OpenGL", view.renderer) if view is not None and view.isValid() else ("CPU", "")

    # ------------------------------------------------------------ 状态
    def set_document(self, doc: Document, fit: bool = True):
        self.cancel_symmetry_pick()
        self.finish_retouch()
        self.commit_float()
        self.commit_transform()
        self.commit_text()               # 换文档前先把正在写的字落到旧文档上
        if self.doc is not doc:
            self.doc.reduced_composite.clear()
            self._reduced_onion.clear()
            if self._gpu_view is not None:
                self._gpu_view.clear_document()
        self.doc = doc
        self._stroke = None
        self._smudge = None
        self._tf = None
        self._shape_start = self._shape_end = self._shape_before = None
        self._pixel_shape_preview = None
        self._sel_start = self._sel_path = self._pixel_sel_preview = None
        self._sel_points.clear()
        self._edit_index = None
        self.sync_selection_ants()
        # 对称轴心跟着画布走：换文档时回到新画布的中心，不然轴心会飘到画布外
        self.symmetry["cx"] = doc.w / 2.0
        self.symmetry["cy"] = doc.h / 2.0
        if fit:
            self.fit()
        self.update()

    # ------------------------------------------------------------ 文字
    def _open_overlay(self, anchor: QPointF, text: str, family: str, px: float,
                      bold: bool, italic: bool, color: QColor, index,
                      html: str = ""):
        """开编辑框：index=None 是新建，否则是在改第 index 段文字。"""
        self._edit_index = index
        ov = text_tool.TextOverlay(self, color)
        ov.setup(anchor, self.zoom, family, px, bold, italic, color, 1.0,
                 to_screen=self.doc_to_screen)
        ov.committed.connect(self._text_done)
        ov.cancelled.connect(self._text_cleared)
        ov.keep_parent = self.text_keep_parent
        if html:
            # 这段文字之前按选区改过样式：连样式一起放回编辑框
            ov.setHtml(html)
            ov.mark_per_char()
            ov.moveCursor(QTextCursor.MoveOperation.End)
            ov.reposition()
        elif text:
            ov.setPlainText(text)
            ov.moveCursor(QTextCursor.MoveOperation.End)
            ov.reposition()
        ov.show()
        ov.setFocus()
        self._text = ov

    def _begin_text(self, pos: QPointF):
        if self.doc.layer is None:
            return
        self.commit_text()
        anchor = self.screen_to_doc(pos)
        # 点在已有文字上 = 接着改那一段（PS 的用法），点空白处 = 新建
        idx, hit = self.doc.text_at(anchor.x(), anchor.y())
        if hit is not None:
            hit.editing = True            # 先藏起来，免得编辑框和本体重影
            self.doc.recompose()
            self.text_family = hit.family
            self.text_size = hit.px
            self.text_bold = hit.bold
            self.text_italic = hit.italic
            self.text_color = QColor(hit.color)
            self._open_overlay(QPointF(hit.x, hit.y), hit.text, hit.family, hit.px,
                               hit.bold, hit.italic, hit.color, idx, hit.html)
            self.textEditing.emit(idx)
            return
        self._open_overlay(anchor, "", self.text_family, self.text_size,
                           self.text_bold, self.text_italic, self.text_color, None)
        # 新建文字也要刷新选项栏：让顶部的 ✓ / ✕ 从禁用变成可点。
        self.textEditing.emit(-1)

    def begin_edit_text(self, index: int):
        """从图层面板点进来：选中某段文字，直接开始改。"""
        doc = self.doc
        if doc.pixel_art or not (0 <= index < len(doc.texts)):
            return
        self.commit_text()
        it = doc.texts[index]
        it.editing = True
        self.text_family = it.family
        self.text_size = it.px
        self.text_bold = it.bold
        self.text_italic = it.italic
        self.text_color = QColor(it.color)
        doc.recompose()
        self._open_overlay(QPointF(it.x, it.y), it.text, it.family, it.px,
                           it.bold, it.italic, it.color, index, it.html)
        self.textEditing.emit(index)
        self.update()

    def _text_cleared(self):
        self._text = None
        idx = self._edit_index
        self._edit_index = None
        if idx is not None and 0 <= idx < len(self.doc.texts):
            self.doc.texts[idx].editing = False
            self.doc.recompose()
            self.update()

    def _text_done(self, text: str):
        ov = self._text
        self._text = None
        if ov is None:
            return
        html = ov.rich_html()
        idx = self._edit_index
        self._edit_index = None
        self._commit_text_object(str(text), ov.doc_anchor(), idx, html)

    def _commit_text_object(self, text: str, anchor: QPointF, idx, html: str = ""):
        doc = self.doc
        if not text.strip():
            # 内容被删光了：原来那段就删掉，新建的就当没发生
            if idx is not None and 0 <= idx < len(doc.texts):
                edit = TextEdit(doc, "删除文字")
                doc.remove_text(idx)
                edit.capture(doc)
                doc.push(edit)
                self.update()
                self.historyChanged.emit()
                self.docChanged.emit()
            return
        edit = TextEdit(doc, "编辑文字" if idx is not None else "新建文字")
        if idx is not None and 0 <= idx < len(doc.texts):
            it = doc.texts[idx]
            it.editing = False
            it.text = text
            it.family = self.text_family
            it.px = self.text_size
            it.bold = self.text_bold
            it.italic = self.text_italic
            it.color = QColor(self.text_color)
            it.html = html
            it.name = it.auto_name()
            doc.modified = True
            new_idx = idx
        else:
            it = TextItem(text, anchor.x(), anchor.y(), self.text_family,
                          self.text_size, self.text_bold, self.text_italic,
                          self.text_color, html=html)
            new_idx = doc.add_text(it)
        doc.recompose()
        edit.capture(doc)
        doc.push(edit)
        self.update()
        self.historyChanged.emit()
        self.docChanged.emit()
        self.textCommitted.emit(it.name, new_idx)

    def commit_text(self):
        if self._text is not None:
            self._text.commit()

    def cancel_text(self):
        if self._text is not None:
            self._text.cancel()

    def has_text(self) -> bool:
        return self._text is not None

    def text_overlay(self):
        return self._text

    def _text_follow(self):
        if self._text is not None:
            self._text.set_zoom(self.zoom)
            self._text.reposition()

    # ------------------------------------------------------------ 浮动副本
    def _draw_float(self, p: QPainter):
        f = self._float
        if f is None:
            return
        img = f["img"]
        box = self.float_rect()
        rect = box.toAlignedRect().adjusted(-2, -2, 2, 2)
        visible = self._visible_doc_rect(QRectF(self.rect()))
        rect = rect.intersected(visible.toAlignedRect()).intersected(self.doc.snap())
        p.save()
        p.setTransform(self.view_transform())
        if f["layer"] in self.doc.layers and not rect.isEmpty():
            focus = None
            if self.doc.onion and len(self.doc.layers) > 1:
                focus = set(self.layer_selection)
                focus.add(self.doc.active)
            patch = self.doc.floating_preview(rect, f["layer"], img, f["pos"], focus)
            p.fillRect(rect, self._checker_brush())
            p.drawImage(rect.topLeft(), patch)
        # 虚线框表示副本仍在浮动。
        p.setRenderHint(QPainter.Antialiasing, self._angle != 0)
        pen = QPen(QColor(C.ACCENT), 1, Qt.DashLine)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(box)
        p.restore()

    def float_rect(self) -> QRectF:
        f = self._float
        if f is None:
            return QRectF()
        img = f["img"]
        return QRectF(f["pos"], QSizeF(img.width(), img.height()))

    def begin_float(self, img: QImage, pos: QPointF, layer) -> bool:
        """在当前图层上建立一份可拖动的预览，确认后才写入像素。"""
        if img is None or img.isNull() or layer is None:
            return False
        if self.tool != "move":
            self.set_tool("move")
        else:
            self.commit_float()
        pos = QPointF(pos)
        if self.doc.pixel_art:
            pos = QPointF(pos.toPoint())
        self._float = {"img": img, "pos": pos, "layer": layer,
                       "origin": QPointF(pos), "selection": self.doc.selection_state()}
        self._float_drag = None
        self.update()
        self.historyChanged.emit()
        return True

    def commit_float(self):
        """把副本的落点和选区变化一起写入历史。"""
        f = self._float
        if f is None:
            return None
        self._float = None
        self._float_drag = None
        layer = f["layer"]
        r = QRectF(f["pos"], QSizeF(f["img"].width(), f["img"].height())).toAlignedRect()
        r = r.intersected(self.doc.snap())
        if r.isEmpty() or layer not in self.doc.layers or self.doc.is_locked(layer):
            self.doc.restore_selection(f["selection"])
            self.sync_selection_ants()
            self.historyChanged.emit()
            return None
        before = layer.image.copy(r)
        p = QPainter(layer.image)
        p.drawImage(f["pos"], f["img"])
        p.end()
        after = layer.image.copy(r)
        state_after = self.doc.selection_state()
        selection_change = (f["selection"], state_after) if state_after != f["selection"] else None
        self.sync_selection_ants()
        if before == after and selection_change is None:
            self.historyChanged.emit()
            return None
        layer.touch()
        layer.has_content = True
        self.doc.recompose(r)
        edit = PixelEdit(layer, r, before, after, selection_change=selection_change)
        self.doc.push(edit)
        self.historyChanged.emit()
        self.docChanged.emit()
        return edit

    def cancel_float(self):
        if self._float is None:
            return
        self.doc.restore_selection(self._float["selection"])
        self._float = None
        self._float_drag = None
        self.sync_selection_ants()
        self.historyChanged.emit()

    def has_float(self) -> bool:
        return self._float is not None

    def set_tool(self, tool: str):
        self.finish_retouch()
        self.commit_float()              # 切工具 = 浮动副本落地
        if getattr(self, "_tf", None) is not None:
            self.commit_transform()      # 切工具时先把变换落地
        if tool != "text":
            self.commit_text()           # 切走文字工具 = 落字
        self.tool = "brush" if self.doc.pixel_art and tool in (*RETOUCH_TOOLS, "text") else tool
        self._sym_hot = False
        self._sym_drag = False
        self._prev_cursor = QRegion()      # 换工具 = 换笔径，旧光标圈整块作废
        self._cursor_shape = None
        self._sync_cursor()
        if self.doc.has_selection() or tool in self._sel_tools():
            self._ants_timer.start()
        self.update()

    # ------------------------------------------------------------ 坐标
    def uses_pixel_pen(self):
        return self.doc.pixel_art and self.tool in ("brush", "eraser")

    def active_brush(self):
        """当前工具用的那支「笔」：画笔 / 橡皮 / 涂抹各自独立。"""
        if self.uses_pixel_pen():
            return self.pixel_eraser if self.tool == "eraser" else self.pixel_brush
        if self.tool == "eraser":
            return self.eraser_brush
        if self.tool == "smudge":
            return self.smudge_brush
        if self.tool in LOCAL_RETOUCH_TOOLS:
            return getattr(self, self.tool + "_brush")
        return self.brush

    @property
    def view_angle(self):
        return self._angle

    def _set_view_angle(self, angle: float):
        self._angle = (angle + 180.0) % 360.0 - 180.0
        rad = math.radians(self._angle)
        self._cos, self._sin = math.cos(rad), math.sin(rad)

    def view_transform(self) -> QTransform:
        a, b = self._cos * self.zoom, self._sin * self.zoom
        return QTransform(a, b, -b, a, self.ox, self.oy)

    def doc_to_screen(self, p: QPointF) -> QPointF:
        x, y = p.x(), p.y()
        return QPointF((self._cos * x - self._sin * y) * self.zoom + self.ox,
                       (self._sin * x + self._cos * y) * self.zoom + self.oy)

    def screen_to_doc(self, p: QPointF) -> QPointF:
        x, y = p.x() - self.ox, p.y() - self.oy
        return QPointF((self._cos * x + self._sin * y) / self.zoom,
                       (-self._sin * x + self._cos * y) / self.zoom)

    def _visible_doc_rect(self, screen: QRectF) -> QRectF:
        inverse, _ = self.view_transform().inverted()
        return inverse.mapRect(screen)

    def doc_rect(self) -> QRectF:
        return self.view_transform().mapRect(QRectF(self.doc.snap()))

    def view_center(self) -> QPointF:
        return QPointF(self.width() / 2.0, self.height() / 2.0)

    def _align_view_point(self, doc_point: QPointF, screen_point: QPointF):
        delta = screen_point - self.doc_to_screen(doc_point)
        self.ox += delta.x()
        self.oy += delta.y()

    def fit_zoom(self, doc=None, angle=None):
        doc = self.doc if doc is None else doc
        cos, sin = (self._cos, self._sin) if angle is None else (
            math.cos(math.radians(angle)), math.sin(math.radians(angle)))
        w = abs(cos) * doc.w + abs(sin) * doc.h
        h = abs(sin) * doc.w + abs(cos) * doc.h
        sx = (self.width() - 64) / w
        sy = (self.height() - 64) / h
        zoom = min(sx, sy)
        if doc.pixel_art and zoom >= 1:
            zoom = math.floor(zoom)
        limit = PIXEL_MAX_ZOOM if doc.pixel_art else (
            HIRES_MAX_ZOOM if max(doc.w, doc.h) >= HIRES_EDGE else MAX_ZOOM)
        return max(MIN_ZOOM, min(limit, zoom))

    def fit(self):
        if not self.width() or not self.height():
            return
        self._auto_fit = True
        self.zoom = self.fit_zoom()
        self.center()
        self.zoomChanged.emit(self.zoom)
        self._text_follow()
        self.update()

    def center(self):
        self._align_view_point(QPointF(self.doc.w / 2.0, self.doc.h / 2.0),
                               self.view_center())

    def view_state(self):
        return self.zoom, self.view_angle, self.screen_to_doc(self.view_center()), self._auto_fit

    def restore_view(self, state):
        if state is None:
            self._set_view_angle(0.0)
            self.fit()
        else:
            self.zoom, angle, center, self._auto_fit = state
            self._set_view_angle(angle)
            self._align_view_point(center, self.view_center())
            self.zoomChanged.emit(self.zoom)
            self._text_follow()
            self.update()
        self.viewRotated.emit(self.view_angle)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._gpu_view is not None:
            self._gpu_view.setGeometry(self.rect())
        # 启动那一瞬间控件宽度还不是最终值（右侧面板的宽度要等布局算完），
        # 之前只在 timer 里 fit 一次，于是画布会偏在左边。
        # 只要还处在「适应窗口」状态，就跟着窗口尺寸重新算一次。
        if getattr(self, "_auto_fit", True):
            self.fit()
        else:
            self.zoomChanged.emit(self.zoom)
            self.update()

    def _bounded_zoom(self, zoom):
        limit = MAX_ZOOM
        if self.doc.pixel_art:
            limit = PIXEL_MAX_ZOOM
        elif self._high_resolution():
            limit = HIRES_MAX_ZOOM
        return max(MIN_ZOOM, min(limit, zoom))

    def _high_resolution(self):
        return max(self.doc.w, self.doc.h) >= HIRES_EDGE

    def _smooth_view(self):
        limit = SMOOTH_ZOOM_LIMIT * (2 if self._high_resolution() else 1)
        return not self.doc.pixel_art and (self.smooth_zoom or self.zoom < limit)

    def _settle_stroke(self):
        """视角要变了，先把攒着还没画的那一小段笔迹落下去。

        笔迹段是把「屏幕点」按当前视角换算成文档点之后画上去的。如果旋转 /
        缩放发生时还有一段攒在 _stroke_pending 里，等视角换完再换算，这一段
        就会画到别的位置（用户反馈：一边画一边按快捷键旋转，笔迹要再动一下
        才出现，而且位置对不上）。
        """
        if self._stroke is not None or self._smudge is not None or self._retouch is not None:
            self._flush_stroke_move()

    def _repaint_now(self):
        """视角变了就别等下一帧：把这一帧立刻画出来。"""
        if not hasattr(self, "_frame_timer"):
            self.update()
            return
        self._frame_timer.stop()
        self._frame_due = 0.0
        self._frame_damage |= QRegion(self.rect())
        self._flush_frame()

    def set_zoom(self, zoom: float, anchor: QPointF = None):
        zoom = self._bounded_zoom(zoom)
        if abs(zoom - self.zoom) < 1e-9:
            return
        self._settle_stroke()
        self._auto_fit = False
        anchor = self.view_center() if anchor is None else anchor
        before = self.screen_to_doc(anchor)
        self.zoom = zoom
        self._align_view_point(before, anchor)
        self.zoomChanged.emit(self.zoom)
        self._text_follow()
        self._repaint_now()

    def set_view_angle(self, angle: float, anchor: QPointF = None):
        if abs((angle - self._angle + 180.0) % 360.0 - 180.0) < 1e-9:
            return
        self._settle_stroke()
        anchor = self.view_center() if anchor is None else anchor
        before = self.screen_to_doc(anchor)
        self._set_view_angle(angle)
        self._auto_fit = False
        self._align_view_point(before, anchor)
        self.viewRotated.emit(self.view_angle)
        self._text_follow()
        if self._tf is not None:
            self._tf_apply_cursor(self._mouse)
        self._repaint_now()

    def rotate_view(self, steps):
        self.set_view_angle(self.view_angle + self.rotation_step * steps)

    def pan_view(self, delta: QPointF):
        if delta.isNull():
            return
        self._settle_stroke()
        self._auto_fit = False
        self.ox += delta.x()
        self.oy += delta.y()
        self._text_follow()
        self._repaint_now()

    def zoom_step(self, up: bool, anchor: QPointF = None):
        # 没指定锚点就跟着鼠标走：缩放前后光标底下的那个像素不动，
        # 想放大哪块就把鼠标放哪块，不用放大完再拖回来。
        if anchor is None:
            anchor = self.pointer_anchor()
        self.set_zoom(self.zoom * (1.25 if up else 0.8), anchor)

    def pointer_anchor(self):
        """当前鼠标在画布上的位置（鼠标不在画布上就返回 None = 以中心缩放）。"""
        p = getattr(self, "_hover_pos", None)
        if p is not None and self.rect().contains(p.toPoint()):
            return QPointF(p)
        return None

    # ------------------------------------------------------------ 绘制
    def _checker_brush(self):
        brush = QBrush(CHECKER)
        brush.setTransform(QTransform().scale(1.0 / self.zoom, 1.0 / self.zoom))
        return brush

    def paintEvent(self, ev):
        if self._gpu_view is not None and self._gpu_view.isValid():
            return
        p = QPainter(self)
        try:
            self._paint_scene(p, ev.rect())
        finally:
            p.end()

    def _paint_scene(self, p, damage, gpu=None):
        p.fillRect(damage, QColor(C.CANVAS))
        paper = QRectF(self.doc.snap())
        view = self.view_transform()
        pad = 1.0 / self.zoom

        # 投影向屏幕下方偏移，始终贴着旋转后的画布。
        shadow = QPainterPath()
        shadow.addRect(paper.adjusted(-2 * pad, 0, 2 * pad, 6 * pad))
        p.setRenderHint(QPainter.Antialiasing, self._angle != 0)
        p.fillPath(view.map(shadow).translated(0, 4), QColor(0, 0, 0, 60))

        p.save()
        p.setTransform(view)
        backdrop = QPainterPath()
        backdrop.addRect(paper)
        p.fillPath(backdrop, self._checker_brush())
        p.setRenderHint(QPainter.SmoothPixmapTransform,
                        self._smooth_view())
        visible = self._visible_doc_rect(QRectF(damage))
        self._draw_composite(p, visible, paper, gpu)
        if self.filter_view_changed is not None:
            self.filter_view_changed()
        if self.filter_preview is not None:
            image, work, view_bounds, selection = self.filter_preview
            if visible.intersects(QRectF(view_bounds)):
                p.save()
                p.setClipRect(view_bounds, Qt.IntersectClip)
                if selection is not None:
                    p.setClipPath(selection, Qt.IntersectClip)
                p.fillRect(view_bounds, self._checker_brush())
                p.setRenderHint(QPainter.SmoothPixmapTransform, not self.doc.pixel_art)
                p.drawImage(QRectF(work), image, QRectF(image.rect()))
                p.restore()
        p.restore()

        self._draw_texts_outside(p)
        p.setRenderHint(QPainter.SmoothPixmapTransform,
                        self._smooth_view())
        self._draw_float(p)
        if self.doc.pixel_art:
            self._draw_pixel_shape_preview(p)
            if self.zoom >= 8.0:
                self._draw_pixel_grid(p, visible)

        p.save()
        p.setTransform(view)
        rotated = self._angle % 90 != 0
        pen = QPen(QColor(19, 19, 19) if rotated else QColor(0, 0, 0, 200),
                   2.0 if rotated else 1.0)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(paper if rotated else paper.adjusted(-0.5 * pad, -0.5 * pad,
                                                       0.5 * pad, 0.5 * pad))
        if self._drop_hot:
            pen = QPen(QColor(C.ACCENT), 2, Qt.DashLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawRect(paper.adjusted(-2.5 * pad, -2.5 * pad, 2.5 * pad, 2.5 * pad))
        p.restore()

        # 自由变换框
        self._draw_transform(p)
        # 对称参考线
        self._draw_symmetry(p)
        # 形状预览
        if not self.doc.pixel_art:
            self._draw_shape_preview(p)
        # 选区蚂蚁线
        self._draw_selection(p)
        self._draw_cursor(p)

    def _draw_composite(self, p, visible, paper, gpu=None):
        scale = self.zoom * self.devicePixelRatioF()
        factor = 1 << int(math.log2(1 / scale)) if not self.doc.pixel_art and scale <= 0.5 else 1
        pad = 2 * factor
        source = visible.toAlignedRect().adjusted(-pad, -pad, pad, pad).intersected(self.doc.snap())
        if source.isEmpty():
            return
        src = self.doc.composite
        cache = self.doc.reduced_composite
        if self.doc.onion and len(self.doc.layers) > 1:
            keep = set(self.layer_selection)
            keep.add(self.doc.active)
            src = self.doc.view_image(self.doc.active, self.doc.onion_dim, keep=keep)
            if factor > 1:
                cache = self._reduced_onion
                key = src.cacheKey()
                if key != self._onion_source_key:
                    cache.clear()
                    self._onion_source_key = key
        if factor > 1:
            image, bounds = cache.image(src, source, factor)
            if not image.isNull():
                p.setClipRect(paper, Qt.IntersectClip)
                p.drawImage(QRectF(bounds), image, QRectF(image.rect()))
                return
        if gpu is not None:
            gpu.draw_source(p, src, source, self.doc)
        else:
            p.drawImage(source, src, source)

    def _draw_pixel_grid(self, p, visible):
        rect = visible.toAlignedRect().intersected(self.doc.snap())
        if rect.isEmpty():
            return
        p.save()
        p.setTransform(self.view_transform())
        p.setClipRect(QRectF(self.doc.snap()))
        p.setRenderHint(QPainter.Antialiasing, self.view_angle != 0)
        pen = QPen(QColor(95, 108, 128, 95), 1)
        pen.setCosmetic(True)
        p.setPen(pen)
        for x in range(rect.left(), rect.right() + 2):
            p.drawLine(x, rect.top(), x, rect.bottom() + 1)
        for y in range(rect.top(), rect.bottom() + 2):
            p.drawLine(rect.left(), y, rect.right() + 1, y)
        p.restore()

    def _draw_transform(self, p: QPainter):
        if self._tf is None:
            return
        tf = self._tf
        pts = tf.handles()
        grid = tf.mesh_points() if self.tf_mesh_mode or tf.mesh is not None else None
        corners = mesh_outline(grid) if grid else pts[::2]
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(C.ACCENT), 1.6)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(QPolygonF([self.doc_to_screen(point) for point in corners]))
        if self.tf_mesh_mode:
            guide = QColor(C.ACCENT)
            guide.setAlpha(150)
            p.setPen(QPen(guide, 1.0))
            for row in range(1, MESH_SIDE - 1):
                p.drawPolyline(QPolygonF([self.doc_to_screen(node)
                                          for node in grid[row*MESH_SIDE:(row+1)*MESH_SIDE]]))
            for col in range(1, MESH_SIDE - 1):
                p.drawPolyline(QPolygonF([self.doc_to_screen(node) for node in grid[col::MESH_SIDE]]))
        center, w, h = tf.geometry()
        size = min(w, h) * self.zoom
        handle = max(3, min(8, size * 0.34)) if self.doc.pixel_art else 8
        handles = grid if self.tf_mesh_mode else (pts[::2] if self.tf_corner_mode else pts)
        for index, hp in enumerate(handles):
            sp = self.doc_to_screen(hp)
            target = index * 2 if self.tf_corner_mode else index
            active = self._tf_mode in ("scale", "distort", "mesh") and target == self._tf_handle
            edge = handle + 2 if active else handle
            dot = QRectF(sp.x() - edge / 2, sp.y() - edge / 2, edge, edge)
            p.setPen(QPen(QColor(C.ACCENT), 1.2))
            p.setBrush(QColor(C.ACCENT) if active else QColor("#ffffff"))
            if self.tf_mesh_mode and index // MESH_SIDE in (1, 2) and index % MESH_SIDE in (1, 2):
                p.drawEllipse(dot)
            else:
                p.drawRoundedRect(dot, 2, 2)
        if not self.tf_mesh_mode and (size >= 14 or not self.doc.pixel_art):
            c = self.doc_to_screen(center)
            p.setPen(QPen(QColor(C.ACCENT), 1.0))
            p.drawLine(QPointF(c.x() - 5, c.y()), QPointF(c.x() + 5, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 5), QPointF(c.x(), c.y() + 5))
        p.restore()

    def _draw_symmetry(self, p: QPainter):
        """对称参考线：虚线画轴，轴心一个小十字。"""
        sym = self.symmetry
        mode = sym.get("mode", "off")
        if mode == "off":            # 开了对称就一定画参考线，不给单独开关
            return
        # 只有真的会用到对称的工具才画参考线（以及「点选轴心」时，得看得见轴）
        if self.tool not in ("brush", "eraser", "smudge") and not self.pick_symmetry:
            return
        dr = QRectF(self.doc.snap())
        center = QPointF(sym["cx"], sym["cy"])
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setTransform(self.view_transform())
        p.setClipRect(dr)
        pen = QPen(QColor(84, 168, 255, 165), 1.0)
        pen.setCosmetic(True)
        pen.setStyle(Qt.CustomDashLine)
        pen.setDashPattern([6, 4])
        p.setPen(pen)
        if mode in ("vertical", "quad"):
            p.drawLine(QPointF(center.x(), dr.top()), QPointF(center.x(), dr.bottom()))
        if mode in ("horizontal", "quad"):
            p.drawLine(QPointF(dr.left(), center.y()), QPointF(dr.right(), center.y()))
        if mode == "radial":
            n = max(2, min(24, int(sym.get("count", 6))))
            rad = (dr.width() ** 2 + dr.height() ** 2) ** 0.5
            for k in range(n):
                a = math.pi * k / n
                dx, dy = math.cos(a) * rad, math.sin(a) * rad
                p.drawLine(center - QPointF(dx, dy), center + QPointF(dx, dy))
        p.resetTransform()
        c = self.doc_to_screen(center)
        p.setPen(QPen(QColor(84, 168, 255, 235), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(c.x() - 9, c.y()), QPointF(c.x() + 9, c.y()))
        p.drawLine(QPointF(c.x(), c.y() - 9), QPointF(c.x(), c.y() + 9))
        if sym.get("locked", False):
            # 固定状态：画个小点表示「轴心在这儿」，不做成能抓的样子
            p.setPen(QPen(QColor(84, 168, 255, 235), 1.0))
            p.setBrush(QColor(84, 168, 255, 200))
            p.drawEllipse(c, 2.6, 2.6)
        else:
            # 轴心画成实心圆点：它是可以按住拖的，空心的看不出「能抓」
            p.setPen(QPen(QColor(255, 255, 255, 235), 1.2))
            p.setBrush(QColor(84, 168, 255, 255 if self._sym_hot or self._sym_drag else 215))
            p.drawEllipse(c, 5.0, 5.0)
        p.restore()

    # ------------------------------------------------------------ 对称轴心拖动
    def _sym_handle_hit(self, pos: QPointF) -> bool:
        """光标是否落在对称轴心手柄上（半径 11 屏幕像素）。"""
        sym = self.symmetry
        if sym.get("mode", "off") == "off":
            return False
        # 面板上点了「固定」：轴心锁死，不该再出现抓手光标和可拖热区
        # （用户反馈：已经固定了还显示抓手，看着像能拖）
        if sym.get("locked", False):
            return False
        if self.tool not in ("brush", "eraser", "smudge"):
            return False
        if sym.get("mode", "off") == "off":
            return False          # 参考线关掉时轴心也不画，别再留一个看不见的热区
        c = self.doc_to_screen(QPointF(sym["cx"], sym["cy"]))
        return math.hypot(pos.x() - c.x(), pos.y() - c.y()) <= 11.0

    def refresh_symmetry_cursor(self):
        self._sym_hot = self._inside and not self.pick_symmetry and self._sym_handle_hit(self._mouse)
        self._sync_cursor()
        self.update()

    def set_symmetry_picking(self, enabled):
        self.pick_symmetry = enabled
        self.refresh_symmetry_cursor()

    def cancel_symmetry_pick(self):
        if not self.pick_symmetry:
            return False
        self.set_symmetry_picking(False)
        self.symmetryPickCancelled.emit()
        return True

    def set_temporary_eyedropper(self, enabled):
        self.temporary_eyedropper = enabled
        self._cursor_shape = self._cursor_key = None
        if self._tf is not None and not enabled:
            self._tf_apply_cursor(self._mouse)
        else:
            self._sync_cursor()
        self.update()

    def sample_color(self, pos):
        point = self.screen_to_doc(pos)
        color = self.doc.sample(math.floor(point.x()), math.floor(point.y()))
        if color.alpha() > 0:
            self.color = QColor(color)
            self.colorPicked.emit(self.color)

    def _tool_cursor(self):
        if self.tool in ("brush", "eraser", "selection_brush", *RETOUCH_TOOLS):
            return Qt.BlankCursor
        if self.tool == "hand":
            return Qt.OpenHandCursor
        if self.tool == "move":
            return Qt.SizeAllCursor
        if self.tool == "text":
            return Qt.IBeamCursor
        return Qt.CrossCursor

    def _draw_shape_preview(self, p: QPainter):
        if self._shape_start is None or self._shape_end is None:
            return
        start, end = self._shape_start, self._shape_end
        r = self._shape_rect()
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setTransform(self.view_transform())

        path = QPainterPath()
        if self.tool == "rect":
            path.addRect(r)
        elif self.tool == "ellipse_shape":
            path.addEllipse(r)
        else:
            path.moveTo(start)
            path.lineTo(end)

        if self.tool == "line":
            # 直线直接按真实粗细预览
            pen = QPen(self.color, max(0.6, self.shape_width))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        else:
            if self.shape_fill:
                c = QColor(self.color)
                c.setAlpha(80)
                p.fillPath(path, QBrush(c))
            # 黑 + 白 双色虚线，白底 / 深色底都看得清
            for color, off in ((QColor(0, 0, 0, 210), 0.0),
                               (QColor(255, 255, 255, 245), 4.0)):
                pen = QPen(color)
                pen.setWidthF(1.3)
                pen.setCosmetic(True)
                pen.setStyle(Qt.CustomDashLine)
                pen.setDashPattern([4, 4])
                pen.setDashOffset(off)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
        p.restore()

        # 尺寸标注
        p.save()
        label = f"{int(abs(end.x() - start.x()))} × {int(abs(end.y() - start.y()))}"
        if self.tool == "line":
            dist = ((end.x() - start.x()) ** 2 + (end.y() - start.y()) ** 2) ** 0.5
            label = f"{int(dist)} px"
        sp = self.doc_to_screen(end) + QPointF(14, 16)
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(label) + 10
        box = QRectF(sp.x(), sp.y(), w, 18)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(box, 3, 3)
        p.setPen(QColor(255, 255, 255))
        p.drawText(box, Qt.AlignCenter, label)
        p.restore()

    def _draw_selection(self, p: QPainter):
        paths = []
        if self._move is not None and self.doc.has_selection():
            # 拖动选区内容时，蚂蚁线要跟着内容走（松手后才真正落到 doc.selection）
            ox, oy = getattr(self._move, "off", (0.0, 0.0))
            paths.append(self.doc.selection.translated(ox, oy))
        elif self._tf is not None and self._tf.sel is not None:
            paths.append(self._tf.target_selection(preview=(self._tf_mode == "mesh"
                                                          or self._tf._mesh_preview is not None)))
        elif self.doc.pixel_art and self._sel_path is not None:
            paths.append(self._pixel_selection_preview())
        elif self.tool == "selection_brush" and self._sel_path is not None:
            paths.append(self._sel_path)
        else:
            if self.doc.has_selection():
                paths.append(self.doc.selection)
            if self._sel_path is not None:
                paths.append(self._sel_path)
        if not paths:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setTransform(self.view_transform())
        for path in paths:
            pen = QPen(QColor(0, 0, 0, 220))
            pen.setWidthF(0)
            pen.setCosmetic(True)
            pen.setStyle(Qt.CustomDashLine)
            pen.setDashPattern([4, 4])
            pen.setDashOffset(self._ants)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            pen2 = QPen(QColor(255, 255, 255, 235))
            pen2.setWidthF(0)
            pen2.setCosmetic(True)
            pen2.setStyle(Qt.CustomDashLine)
            pen2.setDashPattern([4, 4])
            pen2.setDashOffset(self._ants + 4)
            p.setPen(pen2)
            p.drawPath(path)
        p.restore()

    def _draw_texts_outside(self, p: QPainter):
        """把落在画布外的文字补画到灰色工作区；画布内的部分仍由合成图负责。"""
        texts = getattr(self.doc, "texts", None)
        if not texts:
            return
        paper = QRectF(self.doc.snap())
        visible = self._visible_doc_rect(QRectF(self.rect()))
        if paper.contains(visible):
            return
        outside = QPainterPath()
        outside.setFillRule(Qt.OddEvenFill)
        outside.addRect(visible.united(paper).adjusted(-1, -1, 1, 1))
        outside.addRect(paper)
        p.save()
        p.setTransform(self.view_transform())
        p.setClipPath(outside)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        for it in texts:
            if it.editing or not it.text.strip():
                continue
            vis, op = self.doc.text_state(it)
            if not vis or op <= 0.0:
                continue
            p.setOpacity(op)
            it.draw(p)
        p.setOpacity(1.0)
        p.restore()

    # ------------------------------------------------------------ 拖入图片
    @staticmethod
    def _drop_files(mime) -> list:
        """从拖放数据里挑出能当图层用的图片文件。"""
        if not mime.hasUrls():
            return []
        out = []
        for u in mime.urls():
            if not u.isLocalFile():
                continue
            path = u.toLocalFile()
            if os.path.splitext(path)[1].lower() in IMAGE_EXTS + PROJECT_SUFFIXES and os.path.isfile(path):
                out.append(path)
        return out

    def dragEnterEvent(self, e):
        if self._drop_files(e.mimeData()):
            e.acceptProposedAction()
            if not self._drop_hot:
                self._drop_hot = True
                self.update()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if self._drop_files(e.mimeData()):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        if self._drop_hot:
            self._drop_hot = False
            self.update()

    def dropEvent(self, e):
        paths = self._drop_files(e.mimeData())
        self._drop_hot = False
        self.update()
        if not paths:
            e.ignore()
            return
        e.acceptProposedAction()
        p = self.screen_to_doc(QPointF(e.position()))
        self.filesDropped.emit(paths, p)

    def _pixel_tips(self):
        pos = self.screen_to_doc(self._mouse)
        center = QPointF(math.floor(pos.x()) + 0.5, math.floor(pos.y()) + 0.5)
        size = int(round(self.active_brush().size))
        return [QRectF(pixel_stamp_rect(QPointF(x, y), size))
                for x, y, _, _ in symmetry_targets(self.symmetry, center.x(), center.y())]

    def _draw_cursor(self, p: QPainter):
        if self._tf is not None:
            return
        preview = (not self._inside and
                   time.monotonic() < getattr(self, "_range_preview_until", 0.0))
        if self.pick_symmetry or self.temporary_eyedropper or self._panning or self._space or (not self._inside and not preview):
            return
        if self.tool in LOCAL_RETOUCH_TOOLS or self.tool == "selection_brush":
            if self._inside and not self._panning:
                p.setRenderHint(QPainter.Antialiasing)
                p.setBrush(Qt.NoBrush)
                size = self.selection_brush_size if self.tool == "selection_brush" else self.active_brush().size
                radius = max(2, size * self.zoom / 2)
                for color, width in ((QColor("black"), 2.5), (QColor("white"), 1)):
                    p.setPen(QPen(color, width))
                    p.drawEllipse(self._mouse, radius, radius)
            return
        if self.tool not in ("brush", "eraser", "smudge"):
            return
        if self._inside and (self._sym_hot or self._sym_drag):
            return          # 光标在对称轴心上：这时是手形，别再画笔尖圈
        if self.uses_pixel_pen():
            self._draw_pixel_cursor(p)
            return
        b = self.active_brush()
        pen = self.pressure_source == "tablet"
        pressure = self._pressure
        if (pen and not self._tablet_contact) or (not pen and self.tool == "eraser"):
            pressure = 1.
        d = b.diameter(pressure, self.tablet_profile.size_range if pen else None) * self.zoom
        if d < 2:
            d = 2
        range_d = 0.0
        if b.kind in SPRAY_KINDS:
            range_d = max(d, b.range_diameter() * self.zoom)
        # 开了对称就把镜像位置的笔尖一起画出来 —— 落笔前就知道会画到哪儿
        if preview:
            centers = [self._range_preview_pos]
        else:
            centers = [self._mouse]
            sym = self.symmetry
            if sym.get("mode", "off") != "off":
                m = self.screen_to_doc(self._mouse)
                for tx, ty, _a, _f in symmetry_targets(sym, m.x(), m.y()):
                    if abs(tx - m.x()) > 0.01 or abs(ty - m.y()) > 0.01:
                        centers.append(self.doc_to_screen(QPointF(tx, ty)))
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(Qt.NoBrush)
        for i, c in enumerate(centers):
            r = QRectF(c.x() - d / 2, c.y() - d / 2, d, d)
            if i == 0:
                if range_d > d + 1:
                    # 喷点外圈：范围直径。浅蓝色，和笔尖内圈区分开。
                    rr = QRectF(c.x() - range_d / 2, c.y() - range_d / 2,
                                range_d, range_d)
                    p.setPen(QPen(QColor(84, 168, 255, 205), 1.3))
                    p.drawEllipse(rr)
                p.setPen(QPen(QColor(0, 0, 0, 170), 1.6))
                p.drawEllipse(r.adjusted(-0.7, -0.7, 0.7, 0.7))
                p.setPen(QPen(QColor(255, 255, 255, 210), 1.0))
                p.drawEllipse(r)
            else:
                # 镜像笔尖画淡一点：看得见，但不抢主体
                p.setPen(QPen(QColor(84, 168, 255, 190), 1.0))
                p.drawEllipse(r)

    def _draw_pixel_cursor(self, p):
        p.save()
        p.setRenderHint(QPainter.Antialiasing, self.view_angle != 0)
        p.setBrush(Qt.NoBrush)
        view = self.view_transform()
        for color, width in ((QColor(0, 0, 0, 188), 2.5),
                             (QColor(255, 255, 255, 235), 1)):
            p.setPen(QPen(color, width))
            for tip in self._pixel_tips():
                p.drawPolygon(view.map(QPolygonF(tip)))
        p.restore()

    def _tick_ants(self):
        self._ants = (self._ants + 1) % 8
        if self.doc.has_selection() or self._sel_path is not None:
            self.update()

    # ------------------------------------------------------------ 刷新
    def _cursor_rect(self) -> QRect:
        return self._cursor_region().boundingRect()

    def _cursor_region(self) -> QRegion:
        """单独刷新每个对称光标，避免扫过光标之间的空白区域。"""
        if self._inside and (self.tool in LOCAL_RETOUCH_TOOLS or self.tool == "selection_brush"):
            size = self.selection_brush_size if self.tool == "selection_brush" else self.active_brush().size
            radius = max(2, size * self.zoom / 2) + 3
            return QRegion(QRectF(self._mouse.x() - radius, self._mouse.y() - radius,
                                  radius * 2, radius * 2).toAlignedRect())
        if not self._inside or self.tool not in ("brush", "eraser", "smudge"):
            return QRegion()
        if self.uses_pixel_pen():
            out = QRegion()
            view = self.view_transform()
            for tip in self._pixel_tips():
                rect = view.mapRect(tip).toAlignedRect().adjusted(-3, -3, 3, 3)
                out = out.united(QRegion(rect))
            return out
        b = self.active_brush()
        d = b.diameter(1.0) * self.zoom
        if self.tool != "eraser":
            # 压感一变笔径就变，旧圈得按最大的那个擦，否则压力变大时会留边
            d = max(d, b.diameter(max(0.05, self._pressure)) * self.zoom)
        if b.kind in SPRAY_KINDS:
            d = max(d, b.range_diameter() * self.zoom)
        d += 8
        centers = [self._mouse]
        sym = self.symmetry
        if sym.get("mode", "off") != "off":
            m = self.screen_to_doc(self._mouse)
            for tx, ty, _a, _f in symmetry_targets(sym, m.x(), m.y()):
                c = self.doc_to_screen(QPointF(tx, ty))
                if abs(c.x() - self._mouse.x()) > 0.5 or \
                        abs(c.y() - self._mouse.y()) > 0.5:
                    centers.append(c)
        out = QRegion()
        for c in centers:
            r = QRect(int(c.x() - d / 2), int(c.y() - d / 2), int(d) + 1, int(d) + 1)
            out = out.united(QRegion(r))
        return out

    def show_range_preview(self):
        """调范围 / 密度时在画布上亮一下光圈，让用户看到范围直径。"""
        self._range_preview_until = time.monotonic() + 1.2
        if self._inside:
            self._range_preview_pos = QPointF(self._mouse)
        else:
            self._range_preview_pos = self.doc_to_screen(
                QPointF(self.doc.w / 2.0, self.doc.h / 2.0))
        self.update()
        QTimer.singleShot(1250, self.update)

    def _refresh(self, doc_rect: QRect | QRegion):
        cursor = self._cursor_region()
        update = cursor.united(self._prev_cursor)
        self._prev_cursor = cursor
        if doc_rect is not None and not doc_rect.isEmpty():
            self.doc.recompose(doc_rect)
            regions = doc_rect if isinstance(doc_rect, QRegion) else (doc_rect,)
            view = self.view_transform()
            for rect in regions:
                margin = view.mapRect(QRectF(rect)).toAlignedRect().adjusted(-3, -3, 3, 3)
                update = update.united(QRegion(margin))
        update = update.intersected(self.rect())
        if not update.isEmpty():
            pixels = sum(r.width() * r.height() for r in update)
            if pixels > self.width() * self.height() * 0.35:
                self.update()
            else:
                self.update(update)

    # ------------------------------------------------------------ 指针
    def _pressure_for_mouse(self, pos: QPointF) -> float:
        """鼠标 / 驱动没送压力的数位板：按运笔速度模拟压力。

        数位板送 real pressure 时走 tabletEvent，不会到这里。
        这里必须也能给出粗细变化 —— 否则用户一张开手就是一条等粗的线，
        会以为「压感没了」。
        """
        # 只要开了「压感控制大小」或「压感控制浓淡」之一，鼠标就要送出
        # 模拟压力；否则只开浓淡时会被这里直接按成 1.0，看起来完全不生效。
        if not (self.active_brush().pressure_size or self.active_brush().pressure_opacity):
            return 1.0
        speed = self._last_speed
        # 越快越细，慢笔最粗（收窄范围，保证参数差异看得出来）
        return max(0.35, min(1.0, 1.0 - min(1.0, speed / 45.0) * 0.55))

    def _paint_tools(self):
        return ("brush", "eraser", "bucket", "eyedropper")

    def _sel_tools(self):
        return ("marquee", "ellipse", "lasso", "selection_brush")

    def pointer_down(self, pos: QPointF, pressure: float, button=Qt.LeftButton,
                     mods=Qt.NoModifier, *, tablet=False):
        self.setFocus()
        # 滤镜预览中：只有「会改动内容」的操作才拦（落笔 / 填充 / 选色之外的工具）。
        # 平移画布（空格拖、中键、抓手）和吸管不该弹框 —— 用户只是想看看别处。
        if self.filter_guard is not None:
            moving = (button != Qt.LeftButton or self._space or self.temporary_eyedropper
                      or self.tool in ("hand", "eyedropper"))
            if not moving and self.filter_guard() != "none":
                return
        if button == Qt.MiddleButton or self._space or self.tool == "hand":
            self._panning = True
            self._auto_fit = False
            self._pan_from = pos
            self._pan_origin = (self.ox, self.oy)
            self.setCursor(Qt.ClosedHandCursor)
            return

        if self.temporary_eyedropper:
            if button == Qt.LeftButton:
                self.sample_color(pos)
            return
        # 在画布上动手了：图层面板里「选中的文字」要取消，
        # 否则之后按 Backspace 会去删上一次选的那段字，而不是当前图层。
        if self.tool != "text":
            self.canvasTouched.emit()
        # 浮动副本：点在它上面就开始拖，点别处就落地
        if self._float is not None:
            dp = self.screen_to_doc(pos)
            if self.float_rect().contains(dp):
                self._float_drag = dp - self._float["pos"]
                self.setCursor(Qt.ClosedHandCursor)
                self._cursor_key = Qt.ClosedHandCursor
                return
            self.commit_float()
        if self._tf is not None:
            mode, idx = self._tf_hit(pos)
            if mode is None:
                return
            self._tf_mode = mode
            self._tf_handle = idx
            if mode == "move":
                self.setCursor(Qt.ClosedHandCursor)   # 抓着走：抓手，松手回到十字箭头
                self._cursor_key = Qt.ClosedHandCursor
            self._tf_pre = self._tf.state()            # 这一步调整之前的样子
            self._tf_start = self.screen_to_doc(pos)
            if mode in ("distort", "mesh"):
                controls = self._tf.mesh_points() if mode == "mesh" else self._tf.handles()
                self._tf_start_handle = controls[idx]
            center, w, h = self._tf.geometry()
            self._tf_saved = (QPointF(center), w, h, self._tf.angle)
            return
        if button == Qt.RightButton:
            return

        if self.pick_symmetry:
            d = self.screen_to_doc(pos)
            if button == Qt.LeftButton and QRectF(0, 0, self.doc.w, self.doc.h).contains(d):
                self.symmetry["cx"] = d.x()
                self.symmetry["cy"] = d.y()
                self.set_symmetry_picking(False)
                self.symmetryChanged.emit()
            return

        if self.tool in LOCAL_RETOUCH_TOOLS and not self._tablet_erase:
            self._begin_retouch(pos, pressure)
            return

        if self.tool == "text":
            self._begin_text(pos)
            return

        # 按住对称轴心直接拖：轴心位置随时可调，不用再去面板点「点选轴心」
        # 面板上开了「固定」就不让拖 —— 画的时候手滑碰到轴心不会把对称挪走。
        if self._sym_handle_hit(pos) and not self.symmetry.get("locked", False):
            self._sym_drag = True
            self.setCursor(Qt.ClosedHandCursor)
            self.update()
            return

        if self.tool == "zoom":
            self.zoom_step(not (mods & Qt.AltModifier), pos)
            return

        if self.tool == "eyedropper":
            self.sample_color(pos)
            return

        if self.tool == "bucket":
            d = self.screen_to_doc(pos)
            layer = self.doc.layer
            if layer is None:
                return
            if self.doc.is_locked(layer):
                self.blocked.emit(f"「{layer.name}」已锁定，先解锁再填充")
                return
            edit = flood_fill(self.doc, int(d.x()), int(d.y()), self.color)
            if edit:
                self.doc.push(edit)
                self._refresh(edit.rect)      # 立刻重绘，不用等切换图层
                self.historyChanged.emit()
                self.docChanged.emit()
            return

        if self.tool in ("brush", "eraser"):
            layer = self.doc.layer
            if layer is None:
                return
            batch = self.multi_draw and len(self.layer_selection) > 1
            targets = self._selected_editable_layers() if batch else [layer]
            if not targets or (not batch and self.doc.is_locked(layer)):
                self.blocked.emit("请选择可编辑的图层再绘画")
                return
            self._stroke_pending = None
            self._stroke_timer.stop()
            erase = self.tool == "eraser" or self._tablet_erase
            brush = self.active_brush()
            color = self.color
            strokes = []
            for target in targets:
                if self.uses_pixel_pen():
                    strokes.append(PixelStroke(self.doc, target, int(round(brush.size)),
                                               color, erase, self.symmetry))
                else:
                    strokes.append(Stroke(self.doc, target, brush, color, erase=erase,
                                          sym=self.symmetry, tablet=tablet,
                                          tablet_size_range=self.tablet_profile.size_range))
            self._stroke = strokes[0] if len(strokes) == 1 else LayerStrokes(strokes)
            r = self._stroke.begin(self.screen_to_doc(pos), pressure)
            if not r.isEmpty() and not self.uses_pixel_pen():
                self.brushUsed.emit()
            self._refresh(self._stroke.changed_region if self._stroke.changed_region is not None else r)
            return

        if self.tool == "smudge":
            layer = self.doc.layer
            if layer is None:
                return
            if self.doc.is_locked(layer):
                self.blocked.emit(f"「{layer.name}」已锁定，先解锁再涂抹")
                return
            self._stroke_pending = None
            self._stroke_timer.stop()
            brush = self.active_brush()
            if tablet and self.tablet_profile.size_range is not None:
                brush = brush.copy()
                brush._tablet_size_range = self.tablet_profile.size_range
            self._smudge = SmudgeStroke(self.doc, layer, brush,
                                        self.smudge_strength, self.symmetry,
                                        foreground=self.color if self.smudge_finger else None)
            r = self._smudge.begin(self.screen_to_doc(pos), pressure)
            self._refresh(r)
            return

        if self.tool == "move":
            # 点在文字对象上 = 挪这段文字（它不在图层里，所以优先于图层移动）
            d0 = self.screen_to_doc(pos)
            _ti, _hit = self.doc.text_at(d0.x(), d0.y())
            if _hit is not None:
                self._text_edit = TextEdit(self.doc, "移动文字")
                self._text_move = [_hit, d0, _hit.x, _hit.y]
                self.setCursor(Qt.ClosedHandCursor)
                return
            if self.move_auto_select and not self.doc.has_selection() and len(self.layer_selection) < 2:
                picked = self.pick_layer_at(self.screen_to_doc(pos))
                if picked is None and self._pick_skipped is not None:
                    self.blocked.emit(
                        f"「{self._pick_skipped.name}」已锁定，自动选择已跳过")
                if picked is not None:
                    # Ctrl / Shift 跟图层面板一致：加选、区间选。
                    # 所以这里把修饰键一起发出去，由面板决定是替换还是追加。
                    self.doc.active = picked
                    self.layerPicked.emit(picked, int(getattr(mods, "value", mods)))
            layer = self.doc.layer
            if layer is None:
                return
            targets = self._selected_editable_layers()
            if not targets:
                self.blocked.emit("请选择可编辑的图层再移动")
                return
            self._moves = [MoveOp(self.doc, l) for l in targets]
            if len(self._moves) > 1:
                for op in self._moves:
                    op.snap = False
            self._move = self._moves[0]
            self._move_start = self.screen_to_doc(pos)
            self.setCursor(Qt.ClosedHandCursor)
            return

        if self.tool in ("rect", "ellipse_shape", "line"):
            layer = self.doc.layer
            if layer is None:
                return
            if self.doc.is_locked(layer):
                self.blocked.emit(f"「{layer.name}」已锁定，先解锁再画形状")
                return
            self._shape_start = self.screen_to_doc(pos)
            self._shape_end = QPointF(self._shape_start)
            self._shape_before = QImage(layer.image)
            self._pixel_shape_preview = None
            self.update()
            return

        if self.tool in self._sel_tools():
            self._sel_start = self.screen_to_doc(pos)
            if mods & Qt.AltModifier:
                self._sel_mode = "sub"
            elif mods & Qt.ShiftModifier or self.tool == "selection_brush":
                self._sel_mode = "add"
            else:
                self._sel_mode = "new"
            self._sel_points = [self._sel_start]
            self._sel_path = QPainterPath()
            self._pixel_sel_preview = None
            if self.tool == "selection_brush" or (self.doc.pixel_art and self.tool != "lasso"):
                self._build_sel_preview(self._sel_start)
            self._ants_timer.start()
            self.update()

    def pointer_move(self, pos: QPointF, pressure: float):
        dt = QPointF(pos.x() - self._mouse.x(), pos.y() - self._mouse.y())
        self._last_speed = (dt.x() ** 2 + dt.y() ** 2) ** 0.5
        self._mouse = QPointF(pos)
        self._pressure = pressure
        self._last_ptr = time.monotonic()
        # 这里不能无条件写 True：笔从画布边缘拖出去时仍会收到 move 事件，
        # 一旦把 _inside 设成 True，松手后光标圈就再也没人擦掉，
        # 会一直留在画布边缘（用户反馈的「光标卡在边缘」）。
        self._inside = self.rect().contains(QPoint(int(pos.x()), int(pos.y())))

        if self.temporary_eyedropper and not self._panning:
            self.cursorMoved.emit(self.screen_to_doc(pos))
            return
        if self._tf is not None:
            self._tf_apply_cursor(pos)      # 框内/边/角/框外 各有各的光标

        if self._panning:
            self.ox = self._pan_origin[0] + (pos.x() - self._pan_from.x())
            self.oy = self._pan_origin[1] + (pos.y() - self._pan_from.y())
            self._text_follow()
            self.update()
            return


        if self._float_drag is not None and self._float is not None:
            f = self._float
            drop = self.screen_to_doc(pos) - self._float_drag
            f["pos"] = QPointF(drop.toPoint()) if self.doc.pixel_art else drop
            path, _owner = f["selection"]
            if path is not None:
                delta = f["pos"] - f["origin"]
                self.doc.restore_selection((path.translated(delta.x(), delta.y()), f["layer"]))
            self.update()
            self.cursorMoved.emit(self.screen_to_doc(pos))
            return

        if self._sym_drag:
            d = self.screen_to_doc(pos)
            self.symmetry["cx"] = max(0.0, min(float(self.doc.w), d.x()))
            self.symmetry["cy"] = max(0.0, min(float(self.doc.h), d.y()))
            self.cursorMoved.emit(d)
            self.update()
            return

        if self._tf is not None and self._tf_mode is not None:
            self._tf_drag(pos)
            return

        if self._text_move is not None:
            it, start, ox, oy = self._text_move
            d = self.screen_to_doc(pos)
            it.x = ox + (d.x() - start.x())
            it.y = oy + (d.y() - start.y())
            self.doc.recompose()
            self.update()
            self.cursorMoved.emit(d)
            return

        if self._move is not None:
            d = self.screen_to_doc(pos)
            dx = d.x() - self._move_start.x()
            dy = d.y() - self._move_start.y()
            # 只重绘「上一帧 ∪ 这一帧」的区域：大画布拖动不再整屏合成 → 不卡
            dirty = None
            for op in (self._moves or [self._move]):
                r = op.render(dx, dy)
                if r is not None and not r.isEmpty():
                    dirty = r if dirty is None else dirty.united(r)
            if dirty is not None and not dirty.isEmpty():
                self.doc.recompose(dirty)
            self.update()
            self.cursorMoved.emit(d)
            return

        if self._shape_start is not None:
            d = self.screen_to_doc(pos)
            self._shape_end = self._constrain_shape(d)
            self._pixel_shape_preview = None
            self.update()
            self.cursorMoved.emit(d)
            return

        if self._stroke is not None or self._smudge is not None or self._retouch is not None:
            if self._stroke is not None and self._stroke_pending is not None:
                self._stroke_pending.append((QPointF(pos), pressure))
            else:
                self._stroke_pending = [(QPointF(pos), pressure)]
            if not self._stroke_timer.isActive():
                self._stroke_timer.start()
            return

        if self._sel_start is not None:
            self._build_sel_preview(self.screen_to_doc(pos))
            self.update()

        d = self.screen_to_doc(pos)
        self.cursorMoved.emit(d)
        # 悬停到对称轴心上就换成手形，告诉用户「这个点可以拖」
        hot = self._sym_handle_hit(pos)
        if hot != self._sym_hot:
            self._sym_hot = hot
            self._sync_cursor()
            self.update()
        if self.tool in ("brush", "eraser", "selection_brush", *RETOUCH_TOOLS):
            # 只重画笔尖圈那一小块。整块画布重绘（合成图 + 棋盘 + 所有叠加层）
            # 在 200px 大笔刷下要十几毫秒，鼠标一动就是满帧重画 —— 看起来就是
            # 「圆圈跟不上手、卡卡的」。擦掉旧圈 + 画新圈，两个小方块就够。
            cur = self._cursor_region()
            upd = cur.united(self._prev_cursor)
            if not upd.isEmpty():
                self.update(upd)
            self._prev_cursor = cur

    def _flush_stroke_move(self):
        """Paint every sampled brush point and recompose the combined damage once."""
        stroke = self._stroke or self._smudge or self._retouch
        if stroke is None or self._stroke_pending is None:
            self._stroke_timer.stop()
            return
        pending = self._stroke_pending
        self._stroke_pending = None
        samples = [(self.screen_to_doc(pos), pressure) for pos, pressure in pending]
        region = QRegion()
        if hasattr(stroke, "move_many"):
            rect = stroke.move_many(samples)
            if not rect.isEmpty():
                region = stroke.changed_region if stroke.changed_region is not None else QRegion(rect)
        else:
            for point, pressure in samples:
                rect = stroke.move(point, pressure)
                if not rect.isEmpty():
                    damage = getattr(stroke, "changed_region", None)
                    region |= damage if damage is not None else QRegion(rect)
        self._refresh(region)
        self.pressureChanged.emit(samples[-1][1])

    def _begin_retouch(self, pos, pressure):
        layer = self.doc.layer
        if layer is None or self.doc.is_locked(layer):
            self.blocked.emit("请先选择一个未锁定的像素图层")
            return
        self.finish_retouch()
        size = self.active_brush().size
        if self.tool == "liquify":
            self._retouch = LiquifyStroke(self.doc, layer, size, self.liquify_strength, self.liquify_mode)
        else:
            self._retouch = SharpenStroke(self.doc, layer, size, self.sharpen_strength,
                                          self.sharpen_radius, self.sharpen_protect)
        self._refresh(self._retouch.press(self.screen_to_doc(pos), pressure))

    def finish_retouch(self, *, cancel=False):
        stroke = self._retouch
        if stroke is None:
            return
        if not cancel:
            self._flush_stroke_move()
        self._stroke_timer.stop()
        self._stroke_pending = None
        self._retouch = None
        if cancel:
            self._refresh(stroke.cancel())
            return
        edit = stroke.end()
        if edit is not None:
            self.doc.push(edit)
            self.historyChanged.emit()
            self.docChanged.emit()

    def pointer_up(self, *, tablet_endpoint=None):
        if self._retouch is not None and not self._panning:
            self.finish_retouch()
            return
        if self._float_drag is not None:
            self._float_drag = None
            self.setCursor(Qt.SizeAllCursor)
            self.update()
            return
        if self._text_move is not None:
            it, start, ox, oy = self._text_move
            moved = abs(it.x - ox) > 0.01 or abs(it.y - oy) > 0.01
            self._text_move = None
            self.setCursor(Qt.SizeAllCursor)
            edit = self._text_edit
            self._text_edit = None
            if moved and edit is not None:
                self.doc.modified = True
                edit.capture(self.doc)
                self.doc.push(edit)
                self.historyChanged.emit()
                self.docChanged.emit()
            self.doc.recompose()
            self.update()
            return
        if self._sym_drag:
            self._sym_drag = False
            self._sym_hot = False
            self.setCursor(self._tool_cursor())
            self.symmetryChanged.emit()      # 让状态栏报一下新轴心坐标
            self.update()
            return
        if self._panning:
            self._panning = False
            if self._space:
                self._cursor_key = None
                self.setCursor(Qt.OpenHandCursor)
            elif self._tf is not None:
                self._cursor_key = None
                self._tf_apply_cursor(self._mouse)
            else:
                self.setCursor(self._tool_cursor())
            return
        if self._stroke is not None:
            self._flush_stroke_move()
            self._stroke_timer.stop()
            edit = (self._stroke.end(tablet_endpoint=tablet_endpoint)
                    if tablet_endpoint is not None and isinstance(self._stroke, (Stroke, LayerStrokes))
                    else self._stroke.end())
            damage = self._stroke.changed_region
            self._stroke = None
            if edit is not None:
                if damage is not None and not damage.isEmpty():
                    self._refresh(damage)
                self.doc.push(edit)
                self.historyChanged.emit()
                self.docChanged.emit()
            return

        if self._smudge is not None:
            self._flush_stroke_move()
            self._stroke_timer.stop()
            edit = self._smudge.end()
            self._smudge = None
            if edit is not None:
                self._refresh(edit.rect)
                self.doc.push(edit)
                self.historyChanged.emit()
                self.docChanged.emit()
            return

        if self._tf is not None:
            pre = getattr(self, "_tf_pre", None)
            if pre is not None and (self._tf_preview.isActive() or self._tf._mesh_preview is not None):
                if self._tf.w * self._tf.h <= 180_000:
                    self._render_transform_preview()
                elif self._tf_preview.isActive():
                    self._tf_preview.stop()
                    self._render_transform_drag()
            if pre is not None and self._tf_mode is not None:
                if not self._tf_same(pre, self._tf.state()):
                    self._tf.remember_step(pre)     # 记一步，Ctrl+Z 可以退回来
                    self._tf_step_t = 0.0
                    self.historyChanged.emit()
            self._tf_pre = None
            self._tf_mode = None
            self._tf_handle = -1
            return

        if self._move is not None:
            d = self.screen_to_doc(self._mouse)
            dx = d.x() - self._move_start.x()
            dy = d.y() - self._move_start.y()
            ops = self._moves or [self._move]
            self._move = None
            self._moves = None
            self.setCursor(Qt.SizeAllCursor)
            if abs(dx) > 0.01 or abs(dy) > 0.01:
                edits = [op.finish(dx, dy, update_selection=(i == 0)) for i, op in enumerate(ops)]
                edit = edits[0] if len(edits) == 1 else GroupEdit(edits, "移动图层")
                self.doc.push(edit)
                self.historyChanged.emit()
                self.docChanged.emit()
                if any(getattr(op, "snapped", False) for op in ops):
                    self.blocked.emit("已吸附：色块正好对齐画布")
                elif any(getattr(op, "lost", False) for op in ops):
                    self.blocked.emit(
                        "有内容被推到画布外面了　再拖回来会自动恢复（导出只含画布内）")
            else:
                for op in ops:
                    op.render(0.0, 0.0)
            self.doc.recompose()
            self.sync_selection_ants()
            return

        if self._shape_start is not None:
            self._commit_shape()
            return
        if self._sel_start is not None:
            self._commit_selection()
            self._sel_start = self._sel_path = self._pixel_sel_preview = None
            self._sel_points.clear()
            self.update()

    def pick_layer_at(self, point: QPointF):
        """移动工具的「自动选择」：返回光标下最上层有像素、且没被锁住的图层。

        锁住的图层直接跳过：自动选择是为了「点哪儿移哪儿」，点到一个锁住的
        图层只会弹一句「已锁定」，还不如让给下面那层能动的。
        """
        x, y = int(point.x()), int(point.y())
        self._pick_skipped = None
        for i in range(len(self.doc.layers) - 1, -1, -1):
            layer = self.doc.layers[i]
            if self.doc.is_locked(layer):
                if self._pick_skipped is None:
                    self._pick_skipped = layer
                continue
            vis, op = self.doc.layer_state(layer)
            if not vis or op <= 0.01:
                continue
            if not (0 <= x < layer.image.width() and 0 <= y < layer.image.height()):
                continue
            mask = layer.mask_image()
            coverage = 255
            if mask is not None:
                shade = mask.pixelColor(x, y)
                coverage -= (shade.alpha() * (255 - shade.red()) + 127) // 255
            if layer.image.pixelColor(x, y).alpha() * coverage > 8 * 255:
                return i
        return None

    # ------------------------------------------------------------ 自由变换
    def _selected_editable_layers(self):
        doc = self.doc
        selected = [doc.layers[i] for i in self.layer_selection if 0 <= i < len(doc.layers)]
        if len(selected) < 2:
            return [doc.layer] if doc.layer is not None and not doc.is_locked(doc.layer) else []
        targets = [layer for layer in selected if doc.layer_state(layer)[0] and not doc.is_locked(layer)]
        if doc.layer in targets:
            targets.remove(doc.layer)
            targets.insert(0, doc.layer)
        return targets

    def begin_transform(self) -> bool:
        if self._tf is not None:
            return True
        targets = self._selected_editable_layers()
        if not targets:
            self.blocked.emit("请选择可编辑的图层再变换")
            return False
        self.commit_float()
        bounds = layer_transform_bounds(targets) if len(targets) > 1 and not self.doc.has_selection() else None
        transform = TransformOp(self.doc, targets[0], bounds=bounds)
        shared = transform.src_rect.toAlignedRect()
        peers = [TransformOp(self.doc, layer, bounds=shared) for layer in targets[1:]]
        if self.doc.pixel_art and not any(image_has_content(op.content) for op in [transform, *peers]):
            self.blocked.emit("当前图层或选区没有可变换的像素")
            return False
        peers.extend(TransformOp(self.doc, layer.mask, bounds=shared, is_mask=True)
                     for layer in targets if layer.mask is not None)
        self._tf = transform
        self._tf_peers = peers
        self.tf_corner_mode = False
        self.tf_mesh_mode = False
        self._tf_step_t = 0.0
        self._tf_step_field = None
        self._cursor_key = None
        self.setCursor(Qt.SizeAllCursor)
        self.update()
        self.transformChanged.emit(True)
        return True

    def has_transform(self) -> bool:
        return self._tf is not None

    def set_tf_corner_mode(self, enabled):
        self.tf_corner_mode = enabled
        if enabled:
            self.tf_mesh_mode = False
        self._cursor_key = None
        self._tf_apply_cursor(self._mouse)
        self.update()

    def set_tf_mesh_mode(self, enabled):
        self.tf_mesh_mode = enabled
        if enabled:
            self.tf_corner_mode = False
        self._cursor_key = None
        self._tf_apply_cursor(self._mouse)
        self.update()

    def can_redo_transform(self) -> bool:
        return self._tf is not None and bool(self._tf.redo_steps)

    def tf_base_size(self):
        tf = self._tf
        if tf is None:
            return (1.0, 1.0)
        return (max(1.0, tf.src_rect.width()), max(1.0, tf.src_rect.height()))

    def tf_scale_pct(self) -> float:
        bw, _ = self.tf_base_size()
        return 100.0 * (self._tf.w / bw if self._tf is not None else 1.0)

    def _tf_mark_step(self, field):
        """滑杆类改动：0.8 秒内的连续变化只算一步，免得撤回要按几十次。"""
        tf = self._tf
        if tf is None:
            return
        now = time.monotonic()
        if tf.redo_steps or field != self._tf_step_field or now - self._tf_step_t > 0.8:
            tf.remember_step(tf.state())
            self.historyChanged.emit()
        self._tf_step_t = now
        self._tf_step_field = field

    def tf_set_angle(self, deg: float):
        if self._tf is None:
            return
        self._tf_mark_step("angle")
        self._tf.angle = float(deg)
        self._render_transform_preview()

    def tf_set_scale(self, pct: float):
        if self._tf is None:
            return
        self._tf_mark_step("scale")
        bw, bh = self.tf_base_size()
        k = max(0.02, float(pct) / 100.0)
        self._tf.w = bw * k
        self._tf.h = bh * k
        self._render_transform_preview()

    @staticmethod
    def _tf_same(a, b) -> bool:
        return (abs(a[0].x() - b[0].x()) < 0.01 and abs(a[0].y() - b[0].y()) < 0.01
                and abs(a[1] - b[1]) < 0.01 and abs(a[2] - b[2]) < 0.01
                and abs(a[3] - b[3]) < 0.01 and a[4:] == b[4:])

    def _tf_history_step(self, source, target):
        if not source:
            return False
        tf = self._tf
        target.append(tf.state())
        tf.set_state(source.pop())
        self._tf_step_t = 0.0
        self._render_transform_preview()
        self.transformChanged.emit(True)
        return True

    def tf_step_back(self) -> bool:
        tf = self._tf
        return tf is not None and self._tf_history_step(tf.steps, tf.redo_steps)

    def tf_step_forward(self) -> bool:
        tf = self._tf
        return tf is not None and self._tf_history_step(tf.redo_steps, tf.steps)

    def tf_flip(self, horizontal: bool):
        if self._tf is None:
            return
        self._tf.remember_step(self._tf.state())
        self._tf_step_t = 0.0
        self.historyChanged.emit()
        if horizontal:
            self._tf.flip_h = not self._tf.flip_h
        else:
            self._tf.flip_v = not self._tf.flip_v
        self._render_transform_preview()

    def _render_transform_preview(self):
        self._tf_preview.stop()
        if self._tf is not None:
            scale = (self.zoom * self.devicePixelRatioF()
                     if self._tf.mesh is not None and self._tf.w * self._tf.h > 180_000 else None)
            damage = self._render_transform_layers(scale)
            self.doc.recompose(damage)
            self.update()

    def _render_transform_drag(self):
        if self._tf is not None:
            damage = self._render_transform_layers(self.zoom * self.devicePixelRatioF())
            self.doc.recompose(damage)
            self.update()

    def _render_transform_layers(self, scale):
        damage = self._tf.render(viewport_scale=scale)
        state = self._tf.state()
        for peer in self._tf_peers:
            peer.set_state(state)
            damage = damage.united(peer.render(viewport_scale=scale))
        return damage

    def commit_transform(self):
        if self._tf is None:
            return
        self._tf_preview.stop()
        op = self._tf
        # 落地要按全分辨率重采样（几百毫秒），给个等待光标，
        # 不然用户会以为点空了又点一次
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            edit = op.finish()
            if self._tf_peers:
                edits = [edit]
                for peer in self._tf_peers:
                    peer.set_state(op.state())
                    edits.append(peer.finish(update_selection=False))
                edit = GroupEdit(edits, "自由变换")
        except MemoryError as error:
            self.cancel_transform()
            self.doc.restore_selection(op.selection_before)
            self.blocked.emit(str(error))
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._tf = None
        self._tf_peers = []
        self._tf_mode = None
        self.doc.push(edit)
        self.doc.recompose()
        self.sync_selection_ants()
        self.historyChanged.emit()
        self.docChanged.emit()
        self._cursor_key = None
        self._cursor_shape = None
        self.setCursor(Qt.BlankCursor if self.tool in ("brush", "eraser", "smudge")
                       else Qt.CrossCursor)
        self.transformChanged.emit(False)

    def cancel_transform(self):
        if self._tf is None:
            return
        self._tf_preview.stop()
        op = self._tf
        self._tf = None
        self._tf_mode = None
        for target in [op, *self._tf_peers]:
            target.cancel()
        self._tf_peers = []
        self.doc.recompose()
        self.update()
        self._cursor_key = None
        self._cursor_shape = None
        self.setCursor(Qt.CrossCursor)
        self.transformChanged.emit(False)

    def _rotate_cursor(self):
        """自由变换「框外旋转」用的圆形箭头光标（Qt 没有内置的旋转光标）。"""
        cur = getattr(self, "_rot_cur", None)
        if cur is not None:
            return cur
        pm = QPixmap(30, 30)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(6.0, 6.0, 18.0, 18.0)
        # 先描一圈深色，再叠白色细弧：浅底深底都看得清
        p.setPen(QPen(QColor(0, 0, 0, 170), 4.6, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 60 * 16, 250 * 16)
        p.setPen(QPen(QColor(255, 255, 255, 240), 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 60 * 16, 250 * 16)
        # 弧的末端加个箭头（在 310° 附近，指向上方偏左）
        p.setBrush(QColor(255, 255, 255, 240))
        p.setPen(QPen(QColor(0, 0, 0, 170), 1.2))
        p.drawPolygon([QPointF(20.4, 21.4), QPointF(25.0, 20.2), QPointF(21.6, 16.6)])
        p.end()
        cur = QCursor(pm, 15, 15)
        self._rot_cur = cur
        return cur

    def _tf_cursor(self, pos: QPointF):
        """自由变换模式下按落点给光标：
        框内 = 移动（十字箭头）、边 = 单向缩放、角 = 斜向缩放、框外一圈 = 旋转。

        缩放光标按「手柄相对中心的方向」在**屏幕坐标**里判断 —— 这样变换框转过之后
        光标方向仍然是对的（不能直接按手柄序号给，转过 90° 就全反了）。
        """
        tf = self._tf
        if tf is None:
            return None
        mode, idx = self._tf_hit(pos)
        if mode == "move":
            return Qt.SizeAllCursor
        if mode == "rotate":
            return self._rotate_cursor()
        if mode in ("distort", "mesh"):
            return Qt.SizeAllCursor
        if mode == "scale":
            c = self.doc_to_screen(tf.geometry()[0])
            hp = self.doc_to_screen(tf.handles()[idx])
            ang = math.degrees(math.atan2(hp.y() - c.y(), hp.x() - c.x())) % 180.0
            if ang < 22.5 or ang >= 157.5:
                return Qt.SizeHorCursor
            if ang < 67.5:
                return Qt.SizeFDiagCursor
            if ang < 112.5:
                return Qt.SizeVerCursor
            return Qt.SizeBDiagCursor
        return Qt.CrossCursor

    @staticmethod
    def _cur_key(cur):
        """把 QCursor / Qt.CursorShape 统一成可比较的键。

        PySide6 的 Qt.CursorShape 是普通 Enum：既不是 int 子类，也不能 int() 转换，
        只能取 .value。这里统一处理，别再踩这个坑。
        """
        if isinstance(cur, QCursor):
            return "rotate"
        return getattr(cur, "value", str(cur))

    def _tf_apply_cursor(self, pos: QPointF):
        """只在光标形状真的变了才 setCursor（每个 move 都设一遍会拖慢）。"""
        cur = self._tf_cursor(pos)
        if cur is None:
            return
        key = self._cur_key(cur)
        if getattr(self, "_cursor_key", None) != key:
            self._cursor_key = key
            self._cursor_shape = key
            self.setCursor(cur)

    def _tf_hit(self, pos: QPointF):
        """返回 ('scale', idx) / ('move', -1) / ('rotate', -1) / (None, -1)。"""
        tf = self._tf
        if tf is None:
            return (None, -1)
        center, w, h = tf.geometry()
        limit = min(9, max(2, min(w, h) * self.zoom * 0.28)) if self.doc.pixel_art else 9
        grid = tf.mesh_points() if self.tf_mesh_mode or tf.mesh is not None else None
        handles = grid if self.tf_mesh_mode else tf.handles()
        indices = range(0, len(handles), 2 if self.tf_corner_mode else 1)
        distance = lambda i: (self.doc_to_screen(handles[i]) - pos).manhattanLength()
        index = min(indices, key=distance)
        if distance(index) <= limit:
            mode = "mesh" if self.tf_mesh_mode else ("distort" if self.tf_corner_mode else "scale")
            return mode, index
        # 转成局部坐标判断是否在框内
        d = self.screen_to_doc(pos)
        if tf.distorted or grid is not None:
            quad = QPolygonF(mesh_outline(grid)) if grid is not None else tf.quad()
            if quad.containsPoint(d, Qt.WindingFill):
                return ("move", -1)
            pad = 42 / max(0.05, self.zoom)
            if quad.boundingRect().adjusted(-pad, -pad, pad, pad).contains(d):
                return ("rotate", -1)
            return (None, -1)
        rel = d - center
        rad = math.radians(-tf.angle)
        lx = rel.x() * math.cos(rad) - rel.y() * math.sin(rad)
        ly = rel.x() * math.sin(rad) + rel.y() * math.cos(rad)
        if abs(lx) <= w / 2 and abs(ly) <= h / 2:
            return ("move", -1)
        pad = 42 / max(0.05, self.zoom)
        if abs(lx) <= w / 2 + pad and abs(ly) <= h / 2 + pad:
            return ("rotate", -1)
        return (None, -1)

    def _tf_drag(self, pos: QPointF):
        tf = self._tf
        if tf is None:
            return
        if self._tf_saved is None:
            return
        c0, w0, h0, a0 = self._tf_saved
        cur = self.screen_to_doc(pos)
        if self._tf_mode == "mesh":
            point = self._tf_start_handle + cur - self._tf_start
            if not tf.set_mesh_node(self._tf_handle, point):
                return
        elif self._tf_mode == "distort":
            corner = self._tf_start_handle + cur - self._tf_start
            if not tf.set_corner(self._tf_handle // 2, corner):
                return
        elif self._tf_mode == "move":
            delta = cur - self._tf_start
            if self.doc.pixel_art:
                delta = QPointF(delta.toPoint())
            tf.center = c0 + delta
        elif self._tf_mode == "rotate":
            ang0 = math.atan2(self._tf_start.y() - c0.y(), self._tf_start.x() - c0.x())
            ang1 = math.atan2(cur.y() - c0.y(), cur.x() - c0.x())
            deg = a0 + math.degrees(ang1 - ang0)
            if QApplication.keyboardModifiers() & Qt.ShiftModifier:
                deg = round(deg / 15.0) * 15.0
            tf.angle = deg
        else:
            deformed = tf.distorted or tf.mesh is not None
            rel = cur - (self._tf_start if deformed else c0)
            rad = math.radians(-a0)
            lx = rel.x() * math.cos(rad) - rel.y() * math.sin(rad)
            ly = rel.x() * math.sin(rad) + rel.y() * math.cos(rad)
            idx = self._tf_handle
            hx = 0 if idx in (1, 5) else (-1 if idx in (0, 6, 7) else 1)
            hy = 0 if idx in (3, 7) else (-1 if idx in (0, 1, 2) else 1)
            minimum = 1.0 if self.doc.pixel_art else 4.0
            raw_w = w0 + lx * 2 * hx if deformed else abs(lx) * 2
            raw_h = h0 + ly * 2 * hy if deformed else abs(ly) * 2
            nw = max(minimum, raw_w) if hx else w0
            nh = max(minimum, raw_h) if hy else h0
            if QApplication.keyboardModifiers() & Qt.ShiftModifier and hx and hy:
                k = max(nw / max(1.0, w0), nh / max(1.0, h0))
                nw, nh = w0 * k, h0 * k
            tf.w, tf.h = nw, nh
        if tf.mesh is not None:
            if not self._tf_preview.isActive():
                self._tf_preview.start()
            self.update()
        else:
            self._render_transform_preview()

    # ------------------------------------------------------------ 形状
    def _constrain_shape(self, cur: QPointF) -> QPointF:
        """按住 Shift：矩形/椭圆约束为正方形、圆；直线约束到 45°。"""
        if not (QApplication.keyboardModifiers() & Qt.ShiftModifier):
            return cur
        sx, sy = self._shape_start.x(), self._shape_start.y()
        dx, dy = cur.x() - sx, cur.y() - sy
        if self.tool == "line":
            ang = math.atan2(dy, dx)
            step = math.pi / 4
            ang = round(ang / step) * step
            r = (dx * dx + dy * dy) ** 0.5
            return QPointF(sx + math.cos(ang) * r, sy + math.sin(ang) * r)
        m = max(abs(dx), abs(dy))
        return QPointF(sx + math.copysign(m, dx or 1), sy + math.copysign(m, dy or 1))

    def _shape_rect(self) -> QRectF:
        return QRectF(self._shape_start, self._shape_end).normalized()

    def _pixel_shape(self):
        """同一份按像素格生成的图像用于预览和提交。"""
        if self._pixel_shape_preview is not None:
            return self._pixel_shape_preview
        start, end = self._shape_start, self._shape_end
        x0, x1 = sorted((math.floor(start.x()), math.floor(end.x())))
        y0, y1 = sorted((math.floor(start.y()), math.floor(end.y())))
        width = self.pixel_shape_width
        outer = QRect(QPoint(x0, y0), QPoint(x1, y1))
        draw_line = self.tool == "line"
        bounds = (outer.united(pixel_stamp_rect(start, width))
                  .united(pixel_stamp_rect(end, width))) if draw_line else outer
        bounds = bounds.intersected(self.doc.snap())
        if self.doc.has_selection():
            bounds = bounds.intersected(self.doc.selection.boundingRect().toAlignedRect())
        image = QImage(bounds.size(), QImage.Format_ARGB32_Premultiplied)
        self._pixel_shape_preview = (bounds, image)
        if image.isNull():
            return self._pixel_shape_preview
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.translate(-bounds.x(), -bounds.y())
        if self.doc.has_selection():
            painter.setClipPath(self.doc.selection)
        if draw_line:
            for pos in pixel_line(start, end):
                painter.fillRect(pixel_stamp_rect(pos, width), self.color)
        else:
            painter.setClipRect(outer, Qt.IntersectClip)
            painter.setPen(Qt.NoPen)
            painter.setBrush(self.color)
            ellipse = self.tool == "ellipse_shape"
            self._fill_pixel_shape(painter, outer, ellipse)
            inner = outer.adjusted(width, width, -width, -width)
            if not self.shape_fill and not inner.isEmpty():
                painter.setCompositionMode(QPainter.CompositionMode_Clear)
                self._fill_pixel_shape(painter, inner, ellipse)
        painter.end()
        return self._pixel_shape_preview

    @staticmethod
    def _fill_pixel_shape(painter, rect, ellipse):
        if not ellipse or rect.width() == 1 or rect.height() == 1:
            painter.drawRect(rect)
            return
        # 测试每行像素中心是否落在椭圆内，左右与上下保持对称。
        rx, ry = rect.width() / 2.0, rect.height() / 2.0
        cx, cy = rect.x() + rx, rect.y() + ry
        brush = painter.brush()
        for y in range(rect.top(), rect.bottom() + 1):
            dy = (y + 0.5 - cy) / ry
            dx = rx * math.sqrt(max(0.0, 1.0 - dy * dy))
            left = math.ceil(cx - dx - 0.5)
            right = math.floor(cx + dx - 0.5)
            if right >= left:
                painter.fillRect(left, y, right - left + 1, 1, brush)

    def _draw_pixel_shape_preview(self, painter):
        if self._shape_start is None:
            return
        rect, image = self._pixel_shape()
        if not image.isNull():
            painter.save()
            painter.setTransform(self.view_transform())
            painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
            painter.drawImage(rect.topLeft(), image)
            painter.restore()

    def _commit_shape(self):
        layer = self.doc.layer
        start, end = self._shape_start, self._shape_end
        pixel_shape = self._pixel_shape() if self.doc.pixel_art else None
        self._shape_start = None
        self._shape_end = None
        self._pixel_shape_preview = None
        before = self._shape_before
        self._shape_before = None
        self.update()
        if layer is None or before is None:
            return
        if pixel_shape is not None:
            box, image = pixel_shape
            if not image_has_content(image):
                return
            painter = QPainter(layer.image)
            painter.drawImage(box.topLeft(), image)
            painter.end()
            self._record_shape(layer, box, before)
            return
        w = max(1.0, self.shape_width)
        p = QPainter(layer.image)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(self.color, w)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QBrush(self.color) if self.shape_fill else Qt.NoBrush)
        if self.doc.has_selection():
            p.setClipPath(self.doc.selection)
        r = QRectF(start, end).normalized()
        if self.tool == "rect":
            p.drawRect(r)
        elif self.tool == "ellipse_shape":
            p.drawEllipse(r)
        elif self.tool == "line":
            p.setBrush(Qt.NoBrush)
            p.drawLine(start, end)
        p.end()
        pad = int(w / 2) + 2
        # r 已经是 start/end 归一化后的外接矩形，直线也一样用这个 ——
        # 以前直线单独算了一遍，把「高」写成了 ys[1]-ys[1]（恒为 0），
        # 结果脏矩形只有一条横带，斜线大部分没重绘：画完看不见，
        # 得等下一次别的操作把那一块重画出来才显示。
        box = r.toAlignedRect().adjusted(-pad, -pad, pad, pad)
        box = box.intersected(QRect(0, 0, layer.image.width(), layer.image.height()))
        if not box.isEmpty():
            self._record_shape(layer, box, before)

    def _record_shape(self, layer, box, before):
        layer.touch()
        layer.has_content = True
        self.doc.recompose(box)
        self.update()
        edit = PixelEdit(layer, box, before.copy(box), layer.image.copy(box))
        self.doc.push(edit)
        self.historyChanged.emit()
        self.docChanged.emit()

    # ------------------------------------------------------------ 选区
    def _build_sel_preview(self, cur: QPointF):
        path = QPainterPath()
        if self.tool in ("lasso", "selection_brush"):
            if (self._sel_points[-1] - cur).manhattanLength() >= .25:
                self._sel_points.append(cur)
            poly = QPainterPath(QPointF(self._sel_points[0]))
            for pt in self._sel_points[1:]:
                poly.lineTo(pt)
            if self.tool == "lasso":
                path = poly
            elif len(self._sel_points) == 1:
                radius = self.selection_brush_size / 2
                path.addEllipse(self._sel_points[0], radius, radius)
            else:
                stroker = QPainterPathStroker()
                stroker.setWidth(self.selection_brush_size)
                stroker.setCapStyle(Qt.RoundCap)
                stroker.setJoinStyle(Qt.RoundJoin)
                # The raw stroked path can contain overlapping lobes at tight
                # turns. Simplify the filled region before drawing marching ants.
                path = stroker.createStroke(poly).simplified()
        else:
            if self.doc.pixel_art:
                start = self._sel_start
                x0, x1 = sorted((math.floor(start.x()), math.floor(cur.x())))
                y0, y1 = sorted((math.floor(start.y()), math.floor(cur.y())))
                r = QRectF(x0, y0, x1 - x0 + 1, y1 - y0 + 1)
            else:
                r = QRectF(self._sel_start, cur).normalized()
            if self.tool == "ellipse" and (not self.doc.pixel_art or
                                           (r.width() > 1 and r.height() > 1)):
                path.addEllipse(r)
            else:
                path.addRect(r)
        if self.tool == "selection_brush" and not self.doc.pixel_art:
            bounds = QPainterPath()
            bounds.addRect(QRectF(self.doc.snap()))
            path = self._combine_selection(path.intersected(bounds))
        self._sel_path = path
        self._pixel_sel_preview = None

    def _combine_selection(self, path):
        if self.doc.has_selection():
            region = self.doc.selection
            if self._sel_mode == "add":
                return region.united(path)
            if self._sel_mode == "sub":
                return region.subtracted(path)
        elif self._sel_mode == "sub":
            return QPainterPath()
        return path

    def _pixel_selection_preview(self):
        if self._pixel_sel_preview is None:
            path = pixel_selection_path(self._sel_path, self.doc.snap())
            self._pixel_sel_preview = self._combine_selection(path)
        return self._pixel_sel_preview

    def _commit_selection(self):
        path = self._sel_path
        if self.doc.pixel_art and path is not None:
            self.doc.set_selection(self._pixel_selection_preview())
            self.sync_selection_ants()
            return
        if self.tool == "selection_brush" and path is not None:
            self.doc.set_selection(path)
            self.sync_selection_ants()
            return
        if path is None:
            self.doc.clear_selection()
            self.sync_selection_ants()
            return
        if self.tool == "lasso" and len(self._sel_points) > 2:
            path.closeSubpath()
        if path.isEmpty():
            if self._sel_mode in ("new",):
                self.doc.clear_selection()
                self.sync_selection_ants()
            return
        self.doc.set_selection(self._combine_selection(path))
        self.sync_selection_ants()

    # ------------------------------------------------------------ 事件
    def warm_brush_cache(self):
        """提前生成喷点笔的随机贴图，避免第一笔要等贴图缓存。"""
        b = self.active_brush()
        if b.kind in ("spray", "splatter"):
            from core import STAMPS
            STAMPS.get(b.size, b.hardness, self.color, b.grain,
                       b.grain_scale, b.kind)

    def sync_selection_ants(self):
        """选区变了（含撤销/重做）之后，让蚂蚁线跟着动起来或者停下来。"""
        self.selectionChanged.emit()
        if self.doc.has_selection():
            if not self._ants_timer.isActive():
                self._ants_timer.start()
        else:
            self._ants_timer.stop()
        self.update()

    def refresh_brush_cursor(self):
        """笔刷参数变了：只有光标落在画布上时才需要重画（画的是笔尖圆圈）。

        调参数时光标在右侧面板上，整块画布重绘纯属浪费 —— 拖动滑杆时每帧
        省下十几毫秒，手感就是从「发涩」变成「跟手」。
        """
        if self._inside and self.tool in ("brush", "eraser", "smudge"):
            self._prev_cursor = QRegion()      # 圈的大小变了，旧位置整块重画
            self.update()

    def _mark_inside(self, v: bool):
        if self._inside != v:
            self._inside = v
            self._cursor_shape = self._cursor_key = None
            if not v:
                self._sym_hot = False
            self._prev_cursor = QRegion()      # 进出画布时光标圈整块重画，旧位置作废
            if self.tool in ("brush", "eraser", "smudge"):
                self.update()

    def _sync_cursor(self):
        """把系统光标同步成当前该有的样子。

        数位板（TabletMove 被 accept 之后不会再合成鼠标事件）不会触发
        enterEvent / mouseMoveEvent，光标就会一直停在「上一个工作区」的样子 ——
        用户反馈的「回到画布没切回画笔光标」就是这个。
        """
        if self.temporary_eyedropper and not self._panning:
            want = Qt.CrossCursor
        elif self._tf is not None:
            self._tf_apply_cursor(self._mouse)
            return
        elif self._panning or self._sym_drag:
            want = Qt.ClosedHandCursor
        elif self._space:
            # 固定状态下哪怕 _sym_hot 还是旧的 True，也不能给手形光标
            want = Qt.OpenHandCursor
        elif self.pick_symmetry:
            want = Qt.CrossCursor
        elif self._sym_hot and not self.symmetry.get("locked", False):
            want = Qt.OpenHandCursor
        else:
            want = self._tool_cursor()
        key = self._cur_key(want)
        if getattr(self, "_cursor_shape", None) != key or self.cursor().shape() != want:
            self._cursor_shape = key
            self.setCursor(want)

    def _check_pointer_over(self):
        """看门狗：确认系统光标真的还在画布上。

        leaveEvent 在数位板上不一定来（笔悬停移出画布时常常没有），
        于是笔尖圈会一直留在最后那个位置，人已经去点下面的笔刷了 ——
        用户反馈的「光标卡在工作区边缘」。这里每 200ms 用 widgetAt 复核一次。
        """
        if not self._inside or self._stroke is not None or self._smudge is not None or self._retouch is not None:
            return
        # 只处理「笔已经停住」的情况：运笔过程中每 200ms 判一次会白白触发整块重绘，
        # 反而制造卡顿。指针事件刚过去 0.4 秒内一律不管。
        if time.monotonic() - getattr(self, "_last_ptr", 0.0) < 0.4:
            return
        try:
            w = QApplication.widgetAt(QCursor.pos())
        except Exception:
            return
        if w is self or (w is not None and self.isAncestorOf(w)):
            return
        self._mark_inside(False)
        self._prev_cursor = QRegion()
        self.update()

    def enterEvent(self, e):
        self._mouse = QPointF(e.position())
        self._mark_inside(True)
        self._cursor_shape = self._cursor_key = None
        self._sync_cursor()
        if not self._hover_watch.isActive():
            self._hover_watch.start()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover_watch.stop()
        self._mark_inside(False)
        # 无条件重绘一次：贴着边缘出去时，最后一次局部刷新只擦了光标圈那一小块，
        # 圈正好压在边界上就会留半圈在那儿。整块重画一次最省心（只在离开时发生）。
        self._prev_cursor = QRegion()
        self.update()
        super().leaveEvent(e)

    def _mouse_shadowed(self, event) -> bool:
        """数位板工作时，部分驱动会同时补发鼠标事件，这里屏蔽，避免双重描边。"""
        return self._tablet_contact or (event.source() != Qt.MouseEventNotSynthesized
                                        and time.monotonic() - self._tablet_time < .35)

    def mousePressEvent(self, e):
        if self._mouse_shadowed(e) and e.button() == Qt.LeftButton:
            return
        self.pressure_source = "mouse"
        self.pointer_down(QPointF(e.position()), self._pressure_for_mouse(QPointF(e.position())),
                          e.button(), e.modifiers())

    def mouseMoveEvent(self, e):
        self._hover_pos = QPointF(e.position())     # 缩放时以它为锚点
        if self._mouse_shadowed(e):
            return
        self.pressure_source = "mouse"
        self.pointer_move(QPointF(e.position()), self._pressure_for_mouse(QPointF(e.position())))

    def mouseDoubleClickEvent(self, e):
        if self._tf is not None:
            self.commit_transform()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._mouse_shadowed(e):
            return
        if (e.button() == Qt.LeftButton and (self._stroke is not None or self._sel_start is not None)
                and (e.position() - self._mouse).manhattanLength() >= .25):
            self.pointer_move(e.position(), self._pressure_for_mouse(e.position()))
        self.pointer_up()

    def tabletEvent(self, e):
        t = e.type()
        self._tablet_time = time.monotonic()
        self.pressure_source = "tablet"
        pos = QPointF(e.position())
        # 数位板不走 enterEvent：这里手动补上「在画布内」和光标形状
        self._mark_inside(self.rect().contains(pos.toPoint()))
        self._sync_cursor()
        self._last_ptr = time.monotonic()
        if not self._hover_watch.isActive():
            self._hover_watch.start()
        pressure = self.tablet_profile.contact_pressure(e.pressure())
        if t == QEvent.TabletPress:
            self._tablet_contact = True
            self._last_pressure = pressure
        elif pressure > 0 and t == QEvent.TabletMove:
            self._last_pressure = pressure
        self._pressure = pressure
        if t == QEvent.TabletPress:
            self._tablet_erase = self._eraser_tip(e)
            if self._tablet_erase and self.tool not in ("brush", "eraser", "smudge"):
                self.set_tool("eraser")
            self.pointer_down(pos, pressure, Qt.LeftButton, e.modifiers(), tablet=True)
        elif t == QEvent.TabletMove:
            if self._smudge is not None or self._retouch is not None:
                pressure = self._last_pressure
            self.pointer_move(pos, pressure)
            if not self._tablet_contact and e.buttons() == Qt.NoButton:
                # Let Qt update the native widget under the pen, including splitter
                # handles. Its synthesized mouse move is already filtered above.
                e.ignore()
                return
        elif t == QEvent.TabletRelease:
            brush = self.active_brush()
            if (isinstance(self._stroke, (Stroke, LayerStrokes)) and not self.uses_pixel_pen()
                    and (brush.pressure_size or brush.pressure_opacity)):
                self.pointer_up(tablet_endpoint=(self.screen_to_doc(pos), pressure))
            else:
                if ((self._stroke is not None or self._sel_start is not None)
                    and (pos - self._mouse).manhattanLength() >= .25):
                    self.pointer_move(pos, self._last_pressure)
                self.pointer_up()
            self._pressure = pressure
            self.pressureChanged.emit(pressure)
            self._tablet_erase = False
            self._tablet_contact = False
            self.refresh_brush_cursor()
        e.accept()

    @staticmethod
    def _eraser_tip(e) -> bool:
        """笔尾橡皮（Wacom / XPPen 都有）；拿不到就当作普通笔尖。"""
        try:
            from PySide6.QtGui import QPointingDevice
            return e.pointerType() == QPointingDevice.PointerType.Eraser
        except Exception:
            return False

    def event(self, e):
        if e.type() == QEvent.NativeGesture:
            kind = e.gestureType()
            anchor = e.position()
            if kind in (Qt.ZoomNativeGesture, Qt.SmartZoomNativeGesture):
                factor = max(0.2, min(5.0, 1.0 + e.value()))
                self.set_zoom(self.zoom * factor, anchor)
            elif kind == Qt.PanNativeGesture:
                self.pan_view(e.delta())
            elif kind == Qt.RotateNativeGesture:
                self.set_view_angle(self.view_angle + e.value(), anchor)
            else:
                return super().event(e)
            e.accept()
            return True
        if e.type() == QEvent.Gesture:
            pinch = e.gesture(Qt.PinchGesture)
            if pinch is not None:
                if pinch.state() == Qt.GestureUpdated:
                    flags = pinch.changeFlags()
                    anchor = self.mapFromGlobal(pinch.centerPoint())
                    if flags & pinch.CenterPointChanged:
                        self.pan_view(pinch.centerPoint() - pinch.lastCenterPoint())
                    if flags & pinch.ScaleFactorChanged:
                        self.set_zoom(self.zoom * pinch.scaleFactor(), anchor)
                    if flags & pinch.RotationAngleChanged:
                        turn = math.remainder(pinch.rotationAngle() - pinch.lastRotationAngle(), 360)
                        self.set_view_angle(self.view_angle + turn, anchor)
                e.accept(pinch)
                return True
        return super().event(e)

    def wheelEvent(self, e):
        e.accept()
        pos, mods = e.position(), e.modifiers()
        angles, pixels = e.angleDelta(), e.pixelDelta()
        if angles.isNull() and pixels.isNull():
            return

        # Windows 的滚动消息可能没有滚动相位或像素增量。
        touchpad = (e.deviceType() == QInputDevice.DeviceType.TouchPad
                    or e.phase() != Qt.NoScrollPhase or not pixels.isNull()
                    or e.source() == Qt.MouseEventSynthesizedBySystem
                    or angles.x() % 120 != 0 or angles.y() % 120 != 0)
        delta = QPointF(pixels) if not pixels.isNull() else QPointF(angles) * 0.5
        step = delta.y()
        ctrl, alt, shift = (bool(mods & key) for key in
                            (Qt.ControlModifier, Qt.AltModifier, Qt.ShiftModifier))

        if alt and not (ctrl or shift):
            # 先让窗口把「转之前的角度」记下来（它据此进撤销栈），再真的转
            self.rotationRequested.emit(step / 60.0)
            self.rotate_view(step / 60.0)
        elif step and ctrl and alt:
            brush = self.active_brush()
            if self.uses_pixel_pen():
                size = max(1, min(400, int(round(brush.size)) + (1 if step > 0 else -1)))
            else:
                size = max(1.0, min(400.0, brush.size * math.exp(max(-2.0, min(2.0, step / 300)))))
            if brush.kind in SPRAY_KINDS and brush.spread > 0.001:
                size = min(size, brush.spread)
            brush.size = size
            self.brushSizeChanged.emit(size)
            self.update()
        elif ctrl:
            # 部分 Windows 驱动把捏合直接发成无相位的 Ctrl+滚轮。
            factor = math.exp(max(-2.0, min(2.0, step / 210.0)))
            self.set_zoom(self.zoom * factor, pos)
        elif self._space or self.wheel_pan:
            self.pan_view(delta)
        elif touchpad and shift and step and not self.uses_pixel_pen():
            brush = self.active_brush()
            brush.opacity = max(0.01, min(1.0, brush.opacity + step / 600.0))
            self.brushOpacityChanged.emit(brush.opacity)
            self.update()
        elif touchpad or delta.x():
            self.pan_view(delta)
        elif shift:
            self.pan_view(QPointF(step * 1.2, 0))
        else:
            factor = math.exp(max(-2.0, min(2.0, step / 600.0)))
            self.set_zoom(self.zoom * factor, pos)

    def keyPressEvent(self, e: QKeyEvent):
        if e.key() == Qt.Key_Escape and self.cancel_symmetry_pick():
            e.accept()
            return
        if e.key() == Qt.Key_Escape and self._retouch is not None:
            self.finish_retouch(cancel=True)
            e.accept()
            return
        if self.filter_key is not None and self.filter_key(e.key()):
            e.accept()
            return
        if self._float is not None:
            if e.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.commit_float()
                e.accept()
                return
            if e.key() == Qt.Key_Escape:
                self.cancel_float()
                e.accept()
                return
        if self._tf is not None:
            if e.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.commit_transform()
                e.accept()
                return
            if e.key() == Qt.Key_Escape:
                self.cancel_transform()
                e.accept()
                return
        # Esc：没有浮动副本 / 变换 / 文字编辑时，取消选区（比记 Ctrl+D 更符合直觉）。
        # 文字工具下**不接管** —— 那边 Esc 是「结束这段文字」，不能被选区抢走。
        if e.key() == Qt.Key_Escape and self._sel_start is not None:
            self._sel_start = self._sel_path = self._pixel_sel_preview = None
            self._sel_points.clear()
            self.sync_selection_ants()
            e.accept()
            return
        if (e.key() == Qt.Key_Escape and self.tool != "text"
                and getattr(self, "_text", None) is None
                and self.doc.has_selection()):
            self.doc.clear_selection()
            self.sync_selection_ants()
            self.update()
            e.accept()
            return
        super().keyPressEvent(e)

    def set_space_pan(self, enabled):
        if self._space == enabled:
            return
        self._space = enabled
        if self._panning:
            return
        if enabled:
            self.setCursor(Qt.OpenHandCursor)
        elif self._tf is not None:
            self._cursor_key = None
            self._tf_apply_cursor(self._mouse)
        else:
            self.setCursor(self._tool_cursor())

    def focusOutEvent(self, e):
        self.finish_retouch()
        if self._space:
            self._space = False
            if not self._panning:
                if self._tf is not None:
                    self._cursor_key = None
                    self._tf_apply_cursor(self._mouse)
                else:
                    self.setCursor(self._tool_cursor())
        super().focusOutEvent(e)
