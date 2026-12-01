# -*- coding: utf-8 -*-
"""Multi-layer operations and compatibility with existing raster masks."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox
from psd_tools import PSDImage

import brushes
import filters
import preferences
from core import Document, export_layer_png, load_project, save_project
from main_window import MainWindow
from psd_export import export_psd
from psd_import import import_psd


def paint_rect(image, rect, color):
    painter = QPainter(image)
    painter.fillRect(rect, QColor(color))
    painter.end()


def main(scratch):
    app = QApplication([])
    preferences.settings = lambda: QSettings(str(scratch / "prefs.ini"), QSettings.IniFormat)
    MainWindow._qsettings = lambda self: preferences.settings()
    brushes.user_file = lambda: str(scratch / "brushes.json")
    win = MainWindow()
    doc = Document(256, 256, QColor(Qt.transparent), pixel_art=True)
    win._add_doc(doc)
    win.resize(1400, 900)
    win.show()
    app.processEvents()
    canvas, panel = win.canvas, win.layers_panel
    bottom = doc.layer
    top = doc.add_layer("上层")
    locked = doc.add_layer("锁定层", select=False)
    hidden = doc.add_layer("隐藏层", select=False)
    hidden.visible = False
    locked.locked = True
    paint_rect(bottom.image, QRect(30, 30, 30, 25), "blue")
    paint_rect(top.image, QRect(90, 55, 24, 24), "red")
    paint_rect(locked.image, QRect(182, 32, 10, 10), "cyan")
    paint_rect(hidden.image, QRect(210, 35, 10, 10), "yellow")
    doc.recompose()
    panel.refresh()

    canvas.setFocus()
    QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier)
    assert panel.selected == set(range(len(doc.layers))) and not doc.has_selection()
    QTest.keyClick(canvas, Qt.Key_A, Qt.ControlModifier | Qt.AltModifier)
    assert doc.has_selection() and len(panel.selected) == len(doc.layers)
    win.deselect()
    print("OK layer and pixel selection shortcuts")

    def dot(x, y):
        canvas.pointer_down(canvas.doc_to_screen(QPointF(x + .5, y + .5)), 1)
        canvas.pointer_up()

    win.rail.select("brush")
    canvas.brush.size = 1
    canvas.color = QColor("green")
    before = [QImage(layer.image) for layer in doc.layers]
    count = len(doc.undo_stack)
    assert win._multi_draw_check.isEnabled()
    win._multi_draw_check.setChecked(True)
    dot(20, 20)
    assert all(layer.image.pixelColor(20, 20) == QColor("green") for layer in (bottom, top))
    assert locked.image == before[locked_index := doc.layers.index(locked)]
    assert hidden.image == before[hidden_index := doc.layers.index(hidden)]
    assert len(doc.undo_stack) == count + 1 and doc.undo()
    assert all(layer.image == image for layer, image in zip(doc.layers, before))
    assert doc.redo() and top.image.pixelColor(20, 20) == QColor("green")
    assert doc.undo()
    print("OK batched painting, locked and hidden targets, undo and redo")

    panel.select(doc.layers.index(top))
    mask = top.add_mask()
    mask.image.setPixelColor(100, 65, QColor("black"))
    mask.image.setPixelColor(101, 65, QColor(128, 128, 128))
    doc.recompose()
    panel.refresh()
    assert "mask" not in panel.tb
    assert not any("蒙版" in action.text() for action in win.actions())
    assert not win._multi_draw_check.isVisible()
    assert top.image.pixelColor(100, 65) == QColor("red")
    assert doc.composite.pixelColor(100, 65).alpha() == 0
    assert doc.flatten().pixelColor(101, 65).alpha() == 128
    assert doc.view_image().pixelColor(101, 65).alpha() == 128
    index = doc.layers.index(top)
    print("OK archived mask compositing and removed mask editing commands")

    panel.select_all_layers()
    old = QImage(doc.composite)
    assert canvas.begin_transform()
    assert canvas._tf.src_rect.toAlignedRect() == QRect(30, 30, 84, 49)
    canvas._tf.center += QPointF(12, 10)
    canvas._render_transform_preview()
    assert doc.composite.pixelColor(112, 75).alpha() == 0, (
        canvas._tf.transform(), top.mask.image.pixelColor(112, 75).getRgb(),
        [doc.composite.pixelColor(x, 75).getRgb() for x in range(110, 116)])
    assert doc.composite.pixelColor(113, 75).alpha() == 128
    assert doc.composite.pixelColor(46, 48) == QColor("blue")
    canvas.cancel_transform()
    assert doc.composite == old
    assert canvas.begin_transform()
    canvas._tf.center += QPointF(12, 10)
    count = len(doc.undo_stack)
    canvas.commit_transform()
    moved = QImage(doc.composite)
    assert moved.pixelColor(113, 75).alpha() == 128
    assert len(doc.undo_stack) == count + 1 and doc.undo() and doc.composite == old
    assert doc.redo() and doc.composite == moved
    assert locked.image == before[locked_index] and hidden.image == before[hidden_index]
    print("OK shared transform frame, linked mask movement, cancel and undo")

    panel.select(doc.layers.index(bottom))
    panel.select(index, Qt.ControlModifier)
    win.open_filter("bw")
    app.processEvents()
    scope = next(combo for combo in win.findChildren(QComboBox)
                 if combo.accessibleName() == "滤镜应用范围" and combo.isVisible())
    assert scope.currentData() == "selected"
    assert len(win._filter_targets(win._filter_state)) == 2
    count = len(doc.undo_stack)
    win._filter_apply()
    color = top.image.pixelColor(114, 75)
    assert color.red() == color.green() == color.blue()
    assert len(doc.undo_stack) == count + 1 and doc.undo() and doc.composite == moved
    assert hidden.image == before[hidden_index]
    print("OK selected filter scope and single undo")

    ud, psd, png = (scratch / name for name in ("mask.ud", "mask.psd", "mask.png"))
    save_project(doc, str(ud))
    loaded = load_project(str(ud))
    assert loaded.composite == doc.composite and loaded.layers[index].mask.image == top.mask.image
    assert export_layer_png(doc, top, str(png)) and QImage(str(png)).pixelColor(113, 75).alpha() == 128
    bounds = QRect(100, 63, 35, 35)
    sources = [(top.image, 1.0, QPainter.CompositionMode_SourceOver, True, top.mask.image)]
    preview, _, _, cache = filters.filter_view_preview("bw", {}, (bounds, bounds, sources), None)
    assert preview.pixelColor(13, 12).alpha() == 128
    repeat, _, _, _ = filters.filter_view_preview("bw", {}, (bounds, bounds, sources), cache)
    assert preview == repeat
    top.mask.visible = False
    export_psd(doc, str(psd))
    photoshop = PSDImage.open(psd)
    psd_mask = next(layer.mask for layer in photoshop if layer.name == top.name)
    assert psd_mask.disabled and psd_mask.topil().getpixel((113, 75)) == 128
    reopened, _ = import_psd(psd)
    assert not reopened.layers[index].mask.visible
    assert reopened.layers[index].image == top.image
    print("OK live native mask, single layer PNG and disabled PSD mask round trip")

    screenshot = os.environ.get("UDRAW_MASK_SCREENSHOT")
    if screenshot:
        top.mask.visible = True
        doc.recompose()
        panel.refresh()
        app.processEvents()
        win.grab().save(screenshot)
    win._force_close = True
    win.close()
    app.processEvents()
    test_normal_canvas(app)


def test_normal_canvas(app):
    win = MainWindow()
    doc = Document(384, 256, QColor(Qt.transparent))
    win._add_doc(doc)
    win.show()
    app.processEvents()
    canvas, panel = win.canvas, win.layers_panel
    bottom = doc.layer
    upper = doc.add_layer("上层")
    paint_rect(bottom.image, QRect(30, 60, 44, 50), "blue")
    paint_rect(upper.image, QRect(90, 70, 75, 60), "red")
    doc.recompose()
    panel.refresh()
    paint_rect(upper.add_mask().image, QRect(100, 84, 46, 12), "black")
    doc.recompose()

    def point(x, y):
        return canvas.doc_to_screen(QPointF(x + .5, y + .5))

    assert doc.composite.pixelColor(122, 90).alpha() < 5
    assert upper.image.pixelColor(122, 90) == QColor("red")
    base = QImage(doc.composite)
    panel.select_all_layers()
    win.rail.select("move")
    canvas.pointer_down(point(120, 90), 1)
    canvas.pointer_move(point(140, 106), 1)
    canvas.pointer_up()
    assert doc.composite.pixelColor(142, 106).alpha() < 5
    assert doc.composite.pixelColor(125, 91) == QColor("red")
    assert doc.composite.pixelColor(60, 90) == QColor("blue")
    assert doc.undo() and doc.composite == base
    assert canvas.begin_transform()
    canvas._tf.set_mesh_node(5, canvas._tf.mesh_points()[5] + QPointF(9, 11))
    canvas._render_transform_preview()
    assert doc.composite != base
    canvas.commit_transform()
    assert doc.composite != base and doc.undo() and doc.composite == base
    print("OK archived mask linked move, mesh and undo")
    win._force_close = True
    win.close()
    app.processEvents()


if __name__ == "__main__":
    with TemporaryDirectory() as temporary:
        main(Path(temporary))
