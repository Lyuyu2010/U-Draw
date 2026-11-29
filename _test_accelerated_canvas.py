# -*- coding: utf-8 -*-
"""Regression checks for native compositing and the OpenGL viewport."""
import os
import sys

if "--gpu" not in sys.argv:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from canvas import Canvas
from core import Document, FORMAT_ARGB
from render_workers import _paint_layers, available_workers, composite_layers

app = QApplication([])


def check_native_composite():
    if available_workers() < 2:
        assert "--require-native" not in sys.argv, "Native library not available"
        print("Skipped native raster path (library unavailable)", flush=True)
        return
    w, h = 1683, 1441
    rng = np.random.default_rng(20)
    def layer():
        data = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
        color = data[..., :3].astype(np.uint16)
        data[..., :3] = ((color * data[..., 3, None] + 127) // 255).astype(np.uint8)
        return QImage(data, w, h, w * 4, FORMAT_ARGB).copy()

    images = [layer() for _ in range(4)]
    raster, native = QImage(w, h, FORMAT_ARGB), QImage(w, h, FORMAT_ARGB)
    rect = QRect(17, 17, 1633, 1395)
    for values in ((1, 1, 1, 1), (1, .73, .38, .99), (.21, .12, .08, .01)):
        sources = list(zip(images, values))
        for clip in (None, QRegion(rect).subtracted(QRegion(29, 81, 114, 57))):
            raster.fill(Qt.white)
            native.fill(Qt.white)
            _paint_layers(raster, rect, clip, sources)
            composite_layers(native, rect, clip, sources)
            assert raster.constBits() == native.constBits()
    print("OK native composition and Qt agree on pixels, opacity, and clipped regions", flush=True)


def check_gpu():
    doc = Document(1200, 720, QColor("white"))
    doc.add_layer("rgba")
    region = QRect(90, 40, 920, 550)
    changed = QRect(248, 195, 24, 15)
    painter = QPainter(doc.layer.image)
    painter.fillRect(region, QColor("blue"))
    painter.end()
    doc.recompose()
    view = Canvas(doc, use_gpu=True)
    view.resize(850, 600)
    view.show()
    QTest.qWait(160)
    backend, device = view.rendering_backend()
    if "--gpu" not in sys.argv:
        assert backend == "CPU"
        assert view._gpu_view is None and not view.grab().isNull()
        print("OK raster fallback on offscreen Qt", flush=True)
        view.close()
        return
    assert backend == "OpenGL" and device, (backend, device)
    view.set_zoom(0.8)
    view.set_view_angle(13)
    QTest.qWait(100)

    def sample(image, x, y):
        screen = view.doc_to_screen(QPointF(x, y)) * view.devicePixelRatioF()
        return image.pixelColor(int(screen.x()), int(screen.y()))

    image = view._gpu_view.grabFramebuffer()
    for x in range(250, 263):
        assert sample(image, x, 200) == QColor("blue")
    for y in range(250, 263):
        assert sample(image, 250, y) == QColor("blue")
    painter = QPainter(doc.layer.image)
    painter.fillRect(changed, QColor("red"))
    painter.end()
    view._refresh(changed)
    QTest.qWait(100)
    image = view._gpu_view.grabFramebuffer()
    assert sample(image, 248 + 6, 200) == QColor("red")
    assert sample(image, 248 + 12, 200) == QColor("red")
    assert sample(image, 310, 200) == QColor("blue")
    other = Document(1200, 720, QColor("green"))
    view.set_document(other, fit=False)
    QTest.qWait(100)
    assert doc.gpu_damage is None
    image = view._gpu_view.grabFramebuffer()
    assert sample(image, 260, 200) == QColor("green")
    view._disable_gpu()
    QTest.qWait(50)
    assert view.rendering_backend()[0] == "CPU" and not view.grab().isNull()
    print("OK GPU framebuffer, rotated tile edges, partial updates and CPU fallback:", device,
          flush=True)
    view.close()


check_native_composite()
check_gpu()
