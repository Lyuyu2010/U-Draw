"""Regression checks for the V3.1 stroke, layer export and transform workflows."""
import os
import random
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QToolButton

from brushes import DEFAULTS
from core import Document, Stroke, StrokeBuffer, TiledStrokeEdit
from main_window import MainWindow
from preferences import Preferences
from settings_dialog import SettingsDialog


app = QApplication([])


def check_stroke():
    brush = next(preset.copy() for preset in DEFAULTS if preset.name == "刀锋刮痕")
    brush.size = 97
    sym = {"mode": "radial", "count": 7, "cx": 840, "cy": 840}

    def paint(tiled):
        doc = Document(1680, 1680, QColor("white"))
        doc.add_layer()
        random.seed(618)
        initial = QImage(doc.layer.image)
        dense = StrokeBuffer(doc.w, doc.h)
        for line in range(3):
            stroke = Stroke(doc, doc.layer, brush, QColor("navy"), sym=sym if line else None)
            if not tiled:
                stroke.buf = stroke._session["buf"] = dense
            start = QPointF(1350, 1010 + 12 * line)
            stroke.begin(start, 0.72)
            for i in range(1, 18):
                stroke.move(start + QPointF(i * 9, i % 5 * 8), 0.78)
            doc.push(stroke.end())
        final = QImage(doc.layer.image)
        assert isinstance(doc.undo_stack[-1], TiledStrokeEdit)
        assert all(doc.undo() for _ in range(3)) and doc.layer.image == initial
        assert all(doc.redo() for _ in range(3)) and doc.layer.image == final
        return final

    tiled, dense = paint(True), paint(False)
    reference = np.frombuffer(dense.constBits(), dtype=np.uint8).reshape(-1, 4)
    actual = np.frombuffer(tiled.constBits(), dtype=np.uint8).reshape(-1, 4)
    diff = np.abs(actual.astype(np.int16) - reference)
    assert diff.max() <= 1 and np.count_nonzero(diff.any(axis=1)) < np.count_nonzero(reference[:, 3]) * 0.005
    print("OK radial brush raster within Qt rounding tolerance, with exact undo/redo")


def check_transform(win):
    for pixel_art in (False, True):
        doc = Document(320, 256, QColor("white"), pixel_art=pixel_art)
        doc.add_layer("变形测试")
        painter = QPainter(doc.layer.image)
        painter.fillRect(55, 40, 70, 60, QColor(240, 22, 66, 120))
        painter.fillRect(220, 140, 20, 30, QColor("blue"))
        painter.end()
        selection = QPainterPath()
        selection.addRect(QRectF(50, 34, 90, 86))
        doc.restore_selection((selection, doc.layer))
        doc.recompose()
        canvas = win.canvas
        win._add_doc(doc)
        canvas.set_zoom(1)
        before = QImage(doc.layer.image)
        win.free_transform()
        button = next(b for b in win.findChildren(QToolButton) if b.text() == "四角变形")
        button.click()
        tf = canvas._tf
        start = tf.handles()[0]
        goal = start + QPointF(27, 11)
        fixed = tf.handles()[2]
        canvas.pointer_down(canvas.doc_to_screen(start), 1)
        canvas.pointer_move(canvas.doc_to_screen(goal), 1)
        canvas.pointer_up()
        assert tf.distorted and tf.handles()[0] == goal and tf.handles()[2] == fixed
        assert (tf.transform().map(tf.src_rect.topLeft()) - goal).manhattanLength() < 1e-6
        assert doc.layer.image != before
        assert doc.layer.image.pixelColor(225, 145) == QColor("blue")
        assert not tf.set_corner(0, tf.handles()[4]), "Accepted a collapsed quadrilateral"
        preview = QImage(doc.layer.image)
        if pixel_art:
            colors = {doc.layer.image.pixelColor(x, y).rgba() for y in range(125)
                      for x in range(160)}
            assert colors <= {0, before.pixelColor(60, 50).rgba()}
        assert canvas.tf_step_back() and doc.layer.image == before
        assert canvas.tf_step_forward() and doc.layer.image == preview
        canvas.commit_transform()
        assert doc.layer.image == preview and doc.selection != selection
        assert doc.undo() and doc.layer.image == before and doc.selection == selection
        assert doc.redo() and doc.layer.image == preview and doc.selection != selection
        assert canvas.begin_transform()
        canvas.cancel_transform()
        assert doc.layer.image == preview
    print("OK corner handles, raster/selection preview, undo, redo, cancel and pixel-art edges")


def check_export(win):
    doc = Document(320, 256, QColor("green"), ppi=127)
    doc.add_layer("A/B")
    layer = doc.layer
    painter = QPainter(layer.image)
    painter.fillRect(80, 90, 12, 16, QColor(255, 0, 0, 200))
    painter.end()
    layer.visible = False
    layer.opacity = 0.5
    doc.recompose()
    win._add_doc(doc)
    win.layers_panel.select(doc.active)
    modified = doc.modified
    before = QImage(layer.image)
    with TemporaryDirectory() as folder:
        path = str(Path(folder) / "图层.png")
        original_exec = QFileDialog.exec
        original_selected = QFileDialog.selectedFiles
        original_percent = win._export_percent
        QFileDialog.exec = lambda self: QDialog.Accepted
        QFileDialog.selectedFiles = lambda self: [path]
        win._export_percent = lambda **kwargs: 100
        try:
            action = next(a for a in win.actions() if a.text() == "导出单个图层为 PNG…")
            action.trigger()
        finally:
            QFileDialog.exec = original_exec
            QFileDialog.selectedFiles = original_selected
            win._export_percent = original_percent
        png = QImage(path)
        assert png.size() == layer.image.size()
        assert png.dotsPerMeterX() == 5000
        assert png.pixelColor(10, 10).alpha() == 0
        assert png.pixelColor(85, 95) == QColor(255, 0, 0, 100)
        assert layer.image == before and doc.modified == modified
    print("OK File menu exports a hidden layer with opacity, placement, transparency and DPI")


class Screen(QObject):
    refreshRateChanged = Signal(float)

    def __init__(self, rate):
        super().__init__()
        self.rate = rate

    def refreshRate(self):
        return self.rate


class Window(QObject):
    screenChanged = Signal(object)

    def __init__(self, screen):
        super().__init__()
        self.screen_object = screen

    def screen(self):
        return self.screen_object

    def move_to(self, screen):
        self.screen_object = screen
        self.screenChanged.emit(screen)


def check_refresh(win):
    fast_screen, slow_screen = Screen(165), Screen(59.94)
    monitor_window = Window(fast_screen)
    canvas = win.canvas
    canvas._display_refresh.bind(monitor_window)
    with TemporaryDirectory() as folder:
        store = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        prefs = Preferences(store)
        assert prefs.canvas_refresh == "auto" and canvas.refresh_hz == 165
        dialog = SettingsDialog(prefs, win, 5)
        dialog._display_refresh.bind(monitor_window)
        high = dialog.refresh.findData("120")
        assert dialog.refresh.model().item(high).isEnabled()
        assert "推荐 120 Hz" in dialog.refresh_note.text()
        dialog.refresh.setCurrentIndex(high)
        dialog.accept()
        assert dialog.result() == QDialog.Accepted
        prefs.save()
        win.apply_preferences(Preferences(store))
        assert canvas.refresh_mode == "120" and canvas.refresh_hz == 120
        assert canvas._stroke_timer.interval() == 8
        monitor_window.move_to(slow_screen)
        assert not dialog.refresh.model().item(high).isEnabled()
        assert "59.94 Hz" in dialog.refresh_note.text()
        assert canvas.refresh_hz == 59.94 and canvas.refresh_mode == "120"
        monitor_window.move_to(fast_screen)
        assert canvas.refresh_hz == 120
        fast_screen.rate = 90
        fast_screen.refreshRateChanged.emit(90)
        assert canvas.refresh_hz == 90 and canvas.refresh_mode == "120"
        assert not dialog.refresh.model().item(high).isEnabled()
        fast_screen.rate = 144
        fast_screen.refreshRateChanged.emit(144)
        assert canvas.refresh_hz == 120 and dialog.refresh.model().item(high).isEnabled()
        fast_screen.rate = 75
        fast_screen.refreshRateChanged.emit(75)
        assert canvas.refresh_hz == 75 and not dialog.refresh.model().item(high).isEnabled()
        canvas.set_refresh_mode("vsync")
        assert canvas.refresh_hz == 75
        monitor_window.move_to(None)
        assert canvas.refresh_hz == 60
    print("OK refresh choices, persistence, application, monitor change and fallback")


check_stroke()
window = MainWindow()
window.resize(1200, 800)
window.show()
app.processEvents()
check_transform(window)
check_export(window)
check_refresh(window)
