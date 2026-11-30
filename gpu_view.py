# -*- coding: utf-8 -*-
"""OpenGL presentation of the canvas, with software fallback in Canvas."""
from collections import OrderedDict
from functools import lru_cache

from PySide6.QtCore import QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QOffscreenSurface, QOpenGLContext, QPainter, QRegion
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QApplication

from theme import C

GL_SCISSOR_TEST = 0x0C11
GL_COLOR_BUFFER_BIT = 0x4000

@lru_cache(maxsize=1)
def hardware_renderer():
    if QApplication.platformName() not in ("windows", "xcb", "cocoa"):
        return ""
    context = QOpenGLContext()
    if not context.create():
        return ""
    surface = QOffscreenSurface()
    surface.setFormat(context.format())
    surface.create()
    if not surface.isValid() or not context.makeCurrent(surface):
        return ""
    try:
        name = context.functions().glGetString(0x1F01) or ""  # GL_RENDERER
        if isinstance(name, bytes):
            name = name.decode(errors="replace")
        software = ("gdi generic", "llvmpipe", "softpipe", "swiftshader",
                    "software", "microsoft basic", "swrast")
        return "" if any(word in name.lower() for word in software) else name
    except (AttributeError, RuntimeError):
        return ""
    finally:
        context.doneCurrent()


class GLViewport(QOpenGLWidget):
    """Render into Qt's framebuffer while the parent handles input and text editing."""
    TILE = 256
    CAPACITY = 128

    def __init__(self, parent, renderer):
        super().__init__(parent)
        self.renderer = renderer
        surface_format = self.format()
        surface_format.setSwapInterval(1)
        surface_format.setSamples(4)
        self.setFormat(surface_format)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setUpdateBehavior(QOpenGLWidget.PartialUpdate)
        self._damage = None
        self._tiles = OrderedDict()
        self._doc = None
        self._revision = -1
        self._onion_key = None

    def resizeGL(self, width, height):
        self._damage = QRegion(self.rect())

    def paintEvent(self, event):
        if self._damage is None:
            self._damage = event.region()
        else:
            self._damage = self._damage.united(event.region())
        super().paintEvent(event)

    def paintGL(self):
        damage = self._damage if self._damage is not None else QRegion(self.rect())
        self._damage = None
        if damage.isEmpty():
            return
        # A logical damage scissor can round inward at a fractional DPI screen edge.
        # Clear all physical pixels before repainting whenever damage touches the fringe.
        full = self.rect()
        bounds = damage.boundingRect()
        repaint_all = (bounds.right() >= full.right() - 1 or bounds.bottom() >= full.bottom() - 1)
        if repaint_all:
            gl = self.context().functions()
            gl.glDisable(GL_SCISSOR_TEST)
            color = QColor(C.CANVAS)
            gl.glClearColor(color.redF(), color.greenF(), color.blueF(), 1.0)
            gl.glClear(GL_COLOR_BUFFER_BIT)
            bounds = full
        painter = QPainter(self)
        if not painter.isActive():
            QTimer.singleShot(0, self.parentWidget()._disable_gpu)
            return
        if not repaint_all:
            painter.setClipRegion(damage)
        try:
            self.parentWidget()._paint_scene(painter, bounds, gpu=self)
        finally:
            painter.end()

    def clear_document(self):
        if self._doc is not None:
            self._doc.gpu_damage = None
        self._doc = None
        self._tiles.clear()

    def _invalidate(self, dirty):
        if dirty.isEmpty() or not self._tiles:
            return
        for key, (sample, _) in list(self._tiles.items()):
            if dirty.intersects(sample):
                del self._tiles[key]

    def draw_source(self, painter, source, visible, doc):
        if doc is not self._doc:
            self._tiles.clear()
            self._doc = doc
            self._revision = doc._view_rev
            doc.gpu_damage = QRegion()
            self._onion_key = None
        onion_key = None if source is doc.composite else source.cacheKey()
        if onion_key != self._onion_key:
            self._tiles.clear()
            self._onion_key = onion_key
        if self._revision != doc._view_rev:
            self._invalidate(doc.gpu_damage)
            doc.gpu_damage = QRegion()
            self._revision = doc._view_rev

        tile = self.TILE
        canvas = source.rect()
        for y in range(visible.top() // tile, visible.bottom() // tile + 1):
            for x in range(visible.left() // tile, visible.right() // tile + 1):
                key = x, y
                cell = QRect(x * tile, y * tile, tile, tile).intersected(canvas)
                if key in self._tiles:
                    sample, image = self._tiles[key]
                    self._tiles.move_to_end(key)
                else:
                    # One pixel of neighboring data keeps filtered zoom continuous at seams.
                    sample = cell.adjusted(-1, -1, 1, 1).intersected(canvas)
                    image = source.copy(sample)
                    self._tiles[key] = sample, image
                    if len(self._tiles) > self.CAPACITY:
                        self._tiles.popitem(last=False)
                painter.save()
                painter.setClipRect(QRectF(cell), Qt.IntersectClip)
                painter.drawImage(sample.topLeft(), image)
                painter.restore()
