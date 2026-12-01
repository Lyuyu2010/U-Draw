# -*- coding: utf-8 -*-
"""Export and large-canvas regressions exercised through the editor."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSettings, QTimer, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QSpinBox
from psd_tools import PSDImage

import filters
import preferences
from core import Brush, Document, Stroke, TiledStrokeBuffer, export_image, export_layer_png
from main_window import MainWindow
from psd_export import export_psd


def wait_until(condition):
    for _ in range(250):
        if condition():
            return
        QTest.qWait(12)
    raise AssertionError("filter preview timed out")


def check_exports(win, folder):
    doc = Document(32, 16, QColor("transparent"), pixel_art=True, ppi=127)
    doc.layer.image.setPixelColor(8, 7, QColor("red"))
    doc.recompose()
    win._add_doc(doc)
    win.canvas.fit()
    assert win.zoom_label.text() == "100%"
    assert win.strip.tabs[win.doc_index]["zoom_text"] == "100%"
    native_zoom = win.canvas.zoom
    win.canvas.zoom_step(True)
    assert win.canvas.zoom > native_zoom and win.zoom_label.text() == "125%"
    win.canvas.set_view_angle(25)

    def choose_scale():
        dialog = QApplication.activeModalWidget()
        scale = dialog.findChild(QSpinBox)
        assert scale.value() == 16
        preview = next(label for label in dialog.findChildren(QLabel)
                       if label.accessibleName() == "导出预览")
        assert (preview.pixmap().width(), preview.pixmap().height()) == (232, 116)
        scale.setValue(1)
        assert (preview.pixmap().width(), preview.pixmap().height()) == (32, 16)
        scale.setValue(3)
        assert any(label.text() == "96 × 48 像素" for label in dialog.findChildren(QLabel))
        assert preview.pixmap().toImage().pixelColor(24, 21) == QColor("red")
        dialog.accept()

    path = folder / "pixel.png"
    save = QFileDialog.getSaveFileName
    try:
        QFileDialog.getSaveFileName = staticmethod(lambda *args: (str(path), "PNG 图片 (*.png)"))
        QTimer.singleShot(0, choose_scale)
        win.export()
    finally:
        QFileDialog.getSaveFileName = save
    image = QImage(str(path))
    assert (image.width(), image.height()) == (96, 48)
    assert all(image.pixelColor(x, y) == QColor("red")
               for x in range(24, 27) for y in range(21, 24))
    assert image.pixelColor(27, 21).alpha() == 0
    assert image.dotsPerMeterX() == 5000
    layer_path = folder / "layer.png"
    assert export_layer_png(doc, doc.layer, str(layer_path), percent=200)
    assert QImage(str(layer_path)).width() == 64
    assert not export_image(doc, str(folder / "invalid.png"), percent=150)
    psd_path = folder / "pixel.psd"
    export_psd(doc, str(psd_path))
    assert PSDImage.open(psd_path).size == (32, 16)

    ordinary = Document(513, 301, QColor("#d0a0a0"))
    overlay = ordinary.add_layer("Multiply")
    overlay.blend = "正片叠底"
    overlay.image.fill(QColor("#a0d0a0"))
    ordinary.recompose()
    win._add_doc(ordinary)
    win.canvas.fit()
    assert win.zoom_label.text() == "100%"
    path = folder / "blend.png"
    assert export_image(ordinary, str(path))
    assert QImage(str(path)).pixelColor(23, 31) == ordinary.composite.pixelColor(23, 31)
    path = folder / "ordinary.jpg"
    assert export_image(ordinary, str(path), percent=150)
    jpeg = QImage(str(path))
    assert (jpeg.width(), jpeg.height()) == (770, 452)


def check_filter(win):
    doc = Document(3072, 1536, QColor("transparent"))
    layer = doc.add_layer("Filter target")
    layer.image.fill(QColor("#c04020"))
    layer.image.setPixelColor(767, 600, QColor("#80b8d0"))
    doc.recompose()
    win._add_doc(doc)
    win.canvas.set_zoom(1)
    before = QImage(layer.image)
    win.open_filter("blur")
    for radius in (5, 9, 21, 15):
        win._filter_param("radius", radius)
    wait_until(lambda: win.canvas.filter_preview is not None
               and win._filter_state["preview_signature"][-1] == {"radius": 15})
    assert layer.image == before and not doc.undo_stack
    first_bounds = win.canvas.filter_preview[2]
    win.canvas.pan_view(QPointF(180, 110))
    wait_until(lambda: win.canvas.filter_preview[2] != first_bounds)
    win._filter_cancel()
    assert win.canvas.filter_preview is None and layer.image == before
    win.open_filter("blur")
    win._filter_param("radius", 21)
    win._filter_apply()
    expected = filters.apply_filter("blur", before, radius=21)
    assert layer.image == expected and len(doc.undo_stack) == 1
    assert doc.undo() and layer.image == before


def check_sparse_stroke():
    doc = Document(7680, 1024, QColor("transparent"))
    brush = Brush(size=42, wet=.45, pressure_size=False)
    stroke = Stroke(doc, doc.layer, brush, QColor("red"))
    assert isinstance(stroke.buf, TiledStrokeBuffer)
    stroke.begin(QPointF(100, 470), 1.)
    for x in (400, 950, 1500, 2000):
        stroke.move(QPointF(x, 520), 1.)
    doc.push(stroke.end())
    assert doc.layer.image.pixelColor(1000, 520).alpha() > 0
    assert len(stroke.buf.tiles) <= 18
    assert doc.undo() and doc.layer.image.pixelColor(1000, 520).alpha() == 0


def check_fast_pointer_turn(win):
    for width, height in ((3840, 2160), (7680, 4320)):
        doc = Document(width, height, QColor("transparent"))
        win._add_doc(doc)
        win.rail.select("brush")
        canvas = win.canvas
        canvas.brush.kind = "block"
        canvas.brush.hardness = canvas.brush.flow = canvas.brush.opacity = 1
        canvas.brush.size, canvas.brush.spacing = 108, .02
        canvas.brush.angle, canvas.brush.angle_follow, canvas.brush.roundness = -90, 1, .45
        canvas.brush.stabilize = .28
        canvas.color = QColor("red")
        def screen(x, y):
            return canvas.doc_to_screen(QPointF(x, y))
        canvas.pointer_down(screen(300, 350), 1)
        for x, y in ((750, 375), (1250, 400), (1630, 430), (1880, 830), (1440, 1140), (920, 1060)):
            canvas.pointer_move(screen(x, y), 1)
        assert len(canvas._stroke_pending) == 6 and canvas._stroke._swept_block
        canvas._flush_stroke_move()
        canvas.pointer_up()
        for x in range(820, 1150):
            y = round(375 + (x - 750) * .05)
            assert doc.layer.image.pixelColor(x, y).alpha() > 245
        assert doc.layer.image.pixelColor(1880, 830).alpha() > 240
        assert doc.layer.image.pixelColor(1440, 1140).alpha() > 240
        assert doc.undo() and not doc.layer.image.pixelColor(1050, 390).alpha()
    print("OK 4K/8K rapid pointer samples stay continuous and preserve the turn")


app = QApplication([])
with TemporaryDirectory() as directory:
    folder = Path(directory)
    MainWindow._qsettings = lambda _self: QSettings(str(folder / "settings.ini"), QSettings.IniFormat)
    win = MainWindow()
    win.resize(1200, 850)
    win.show()
    app.processEvents()
    check_exports(win, folder)
    check_filter(win)
    check_sparse_stroke()
    check_fast_pointer_turn(win)
    win._force_close = True
    win.close()
print("OK export size, pixel scaling, layer blend, PSD, fit zoom, filter coalescing and tiled wet strokes")
