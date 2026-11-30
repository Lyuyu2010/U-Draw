# -*- coding: utf-8 -*-
"""End-to-end regressions for the V3.2 development build."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QToolButton

import brushes
import filters
import preferences
from brush_tip import import_tip, read_tip
from color_picker import parse_rgb
from core import Brush, Document, Stroke, load_project, save_project
from deform import image_pixels
from main_window import MainWindow
from panels import PresetChip, RecentStore
from psd_export import export_psd
from psd_import import import_psd
from settings_dialog import SettingsDialog


def test_document(win, pixel_art=False):
    doc = Document(320, 256, QColor("white"), pixel_art=pixel_art)
    doc.add_layer("测试层")
    paint = QPainter(doc.layer.image)
    paint.fillRect(64, 61, 52, 105, QColor(180, 75, 35, 150))
    paint.fillRect(81, 68, 11, 90, QColor(160, 70, 38, 150))
    paint.fillRect(120, 68, 42, 92, QColor(23, 138, 166, 235))
    paint.fillRect(245, 183, 32, 21, QColor("blue"))
    paint.end()
    doc.layer.has_content = True
    doc.recompose()
    win._add_doc(doc)
    win.canvas.set_zoom(1)
    return doc


def test_mesh(win):
    for pixel_art in (False, True):
        doc = test_document(win, pixel_art)
        path = QPainterPath()
        path.addRect(QRectF(51, 50, 144, 126))
        doc.restore_selection((path, doc.layer))
        before = doc.layer.image.copy()
        win.free_transform()
        QApplication.processEvents()
        canvas = win.canvas
        button = next(b for b in win.findChildren(QToolButton) if b.text() == "网格变形" and b.isVisible())
        button.click()
        op = canvas._tf
        assert canvas.tf_mesh_mode and len(op.mesh_points()) == 16
        corner = op.mesh_points()[0]

        for idx, shift in ((5, QPointF(17, 12)), (1, QPointF(0, -15))):
            start = op.mesh_points()[idx]
            canvas.pointer_down(canvas.doc_to_screen(start), 1)
            canvas.pointer_move(canvas.doc_to_screen(start + shift), 1)
            canvas.pointer_up()
            assert (op.mesh_points()[idx] - start - shift).manhattanLength() < 1e-6
        assert op.mesh_points()[0] == corner and doc.layer.image != before
        preview = doc.layer.image.copy()
        assert preview.pixelColor(250, 190) == QColor("blue")
        assert op.target_selection().boundingRect().top() < path.boundingRect().top()
        assert not op.set_mesh_node(5, QPointF(500, 500))
        if pixel_art:
            assert set(map(tuple, image_pixels(preview).reshape(-1, 4))) <= set(
                map(tuple, image_pixels(before).reshape(-1, 4)))
        assert canvas.tf_step_back() and doc.layer.image != preview
        assert canvas.tf_step_forward() and doc.layer.image == preview
        canvas.commit_transform()
        assert doc.layer.image == preview and doc.undo() and doc.layer.image == before
        assert doc.redo() and doc.layer.image == preview
    print("OK grid interior/edge, fixed corners, selection, preview/commit and pixel-art undo/redo")


def test_liquify_and_filters(win):
    doc = test_document(win)
    before = doc.layer.image.copy()
    canvas = win.canvas
    for mode in ("push", "expand", "pinch", "clockwise", "counterclockwise"):
        win.rail._tool_menu_actions["liquify"][0].trigger()
        assert win.current_tool == "liquify" and win._filter_state is None
        canvas.liquify_mode, canvas.liquify_strength = mode, 85
        canvas.liquify_brush.size = 120
        canvas.pointer_down(canvas.doc_to_screen(QPointF(100, 111)), 1)
        canvas.pointer_move(canvas.doc_to_screen(QPointF(133, 121)), 1)
        canvas._flush_stroke_move()
        assert doc.layer.image != before and doc.layer.image.pixelColor(250, 190) == QColor("blue")
        if mode == "pinch":
            QTest.keyClick(canvas, Qt.Key_Escape)
            assert canvas._retouch is None and doc.layer.image == before
        else:
            canvas.pointer_up()
            after = doc.layer.image.copy()
            assert canvas._retouch is None and doc.undo() and doc.layer.image == before
            assert doc.redo() and doc.layer.image == after
            assert doc.undo()
    for key in ("sharpen", "brightness_contrast", "saturation", "sepia"):
        options = {"contrast": 40} if key == "brightness_contrast" else {}
        result = filters.apply_filter(key, before, **options)
        assert result != before
        assert np.array_equal(image_pixels(result)[..., 3], image_pixels(before)[..., 3])
    win.rail._tool_menu_actions["sharpen"][0].trigger()
    assert win.current_tool == "sharpen" and win._filter_state is None
    canvas.sharpen_strength, canvas.sharpen_radius = 100, 5
    canvas.pointer_down(canvas.doc_to_screen(QPointF(85, 111)), 1)
    canvas.pointer_move(canvas.doc_to_screen(QPointF(97, 129)), 1)
    canvas.pointer_up()
    assert doc.layer.image != before and doc.layer.image.pixelColor(250, 190) == QColor("blue")
    assert not np.array_equal(image_pixels(doc.layer.image)[..., 3], image_pixels(before)[..., 3])
    assert doc.undo() and doc.layer.image == before
    print("OK grouped liquify and sharpen operate locally, finish per stroke, undo and sharpen alpha edges")


def test_color(win):
    prefs = preferences.Preferences()
    dialog = SettingsDialog(prefs, win)
    dialog.picker.setCurrentIndex(dialog.picker.findData("triangle"))
    dialog.accept()
    prefs.save()
    win.apply_preferences(preferences.Preferences())
    panel = win.color_panel
    wheel = panel.wheel
    assert wheel.mode == "triangle" and wheel.isVisible() and not panel.sv.isVisible()
    center, radius = wheel._geometry()
    wheel._drag = "triangle"
    wheel._pick(center + wheel._triangle(radius)[0] * .996)
    assert panel.color.red() > 245 and panel.color.green() < 10
    prefs.color_picker = "disc"
    win.apply_preferences(prefs)
    assert wheel.mode == "disc" and panel.brightness.isVisible() and not wheel.grab().isNull()
    panel.set_picker_style("square")
    assert panel.sv.isVisible() and not wheel.isVisible()
    assert parse_rgb("255,0,0").name() == "#ff0000"
    assert parse_rgb("rgb(255, 0, 0)").name() == "#ff0000"
    assert parse_rgb("#ff0000") is None and parse_rgb("330, blue, -1") is None
    win.resize(1000, 760)
    for style in ("square", "triangle", "disc"):
        panel.set_picker_style(style)
        win.dock_split.setSizes([150, 160, 170, 240])
        QApplication.processEvents()
        for child in (panel.rgb, panel.swatches, panel.recent):
            rect = QRectF(child.mapTo(panel.body, child.rect().topLeft()), child.size())
            assert QRectF(panel.body.rect()).contains(rect), (style, child, rect, panel.body.rect())
        assert panel._scroll is None
    print("OK all palette controls fit minimum window, single RGB field and persisted palette style")


def test_beta3_workspace_and_eraser(win):
    win.resize(1360, 840)
    app.processEvents()
    win.rail.select("brush")
    for style in ("triangle", "square", "disc"):
        win.color_panel.set_picker_style(style)
        win.dock_split.setSizes([480, 125, 150, 167])
        win.reset_workspace()
        app.processEvents()
        panel = win.color_panel
        picker = panel.sv if style == "square" else panel.wheel
        assert 74 <= picker.height() <= 174 and panel.recent.visibleRegion().boundingRect() == panel.recent.rect()
        slider = win.brush_panel.s_stab
        assert slider.visibleRegion().boundingRect() == slider.rect()
        win.dock_split.setSizes([panel.minimumHeight(), 125, 150, 300])
        app.processEvents()
        assert 52 <= picker.height() < 85
        assert panel.recent.visibleRegion().boundingRect() == panel.recent.rect()
    slider = win.rotation_slider
    assert slider._value_at(slider.width() / 2 + 2) == 0
    assert slider._value_at(slider.width() / 2 + 8) > 0
    assert all(not chip.toolTip() for chip in win.preset_bar.findChildren(PresetChip))
    doc = test_document(win)
    alpha0 = doc.layer.image.pixelColor(88, 108).alpha()
    win.rail.select("eraser")
    for kind in ("soft", "paper"):
        win._set_eraser_mode(kind)
        brush = win.canvas.active_brush()
        assert brush.mode == "erase" and brush.hardness < .5
        win.canvas.pointer_down(win.canvas.doc_to_screen(QPointF(79, 108)), 1)
        win.canvas.pointer_move(win.canvas.doc_to_screen(QPointF(107, 108)), 1)
        win.canvas.pointer_up()
        assert doc.layer.image.pixelColor(88, 108).alpha() < alpha0
        assert doc.undo()
    assert not any(b.name == "纸纹提亮橡皮" for b in brushes.DEFAULTS)
    print("OK reset/default/minimum picker layout, accessible stabilizer, one hover preview, and both erasers")


def test_brush_and_blend(win, folder):
    presets = brushes.DEFAULTS
    assert len(presets) == 60 and len({p.name for p in presets}) == len(presets)
    assert any(b.kind == "roller" for b in presets)
    doc = Document(240, 240, QColor("white"))
    doc.add_layer("笔锋")
    flat = brushes.BUILTIN["窄平刷修边"].copy()
    flat.pressure_size = False
    stroke = Stroke(doc, doc.layer, flat, QColor("#b92035"))
    stroke.begin(QPointF(100, 100), 1)
    stroke.move(QPointF(100.2, 100.05), 1)
    assert not image_pixels(doc.layer.image)[..., 3].any()
    for y in range(102, 201, 2):
        stroke.move(QPointF(100, y), 1)
    stroke.end()
    alpha = image_pixels(doc.layer.image)[..., 3]
    start = np.flatnonzero(alpha[100] > 45)
    assert len(start) and np.abs(start - 100).max() < 9
    edge = alpha[95:198, 92:108]
    assert np.any((edge > 0) & (edge < 250))
    image = QImage(50, 30, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.fillRect(5, 3, 38, 22, QColor("red"))
    painter.end()
    path = str(folder / "笔尖.png")
    assert image.save(path)
    for kind, expected in (("custom_shape", "blue"), ("custom_stamp", "red")):
        doc = test_document(win)
        doc.layer.image.fill(Qt.transparent)
        brush = Brush(kind=kind, tip_png=import_tip(path, kind), size=90,
                      pressure_size=False, build_up=True)
        pack = str(folder / (kind + ".pcbrush"))
        assert brushes.export_brush(brush, pack)
        _, items = brushes.import_pack(pack)
        restored = items[0]
        assert not read_tip(restored.tip_png).isNull() and restored.kind == kind
        stroke = Stroke(doc, doc.layer, restored, QColor("blue"))
        stroke.begin(QPointF(110, 100), 1)
        stroke.end()
        assert doc.layer.image.pixelColor(110, 100).name() == QColor(expected).name()
    doc = test_document(win)
    doc.layers[0].image.fill(QColor(100, 180, 200))
    doc.recompose()
    composite = doc.composite.copy()
    win.layers_panel._change_blend(win.layers_panel.blend.findText("正片叠底"))
    assert doc.layer.blend == "正片叠底" and doc.composite != composite
    project = str(folder / "blend.ud")
    psd = str(folder / "blend.psd")
    save_project(doc, project)
    export_psd(doc, psd)
    assert load_project(project).layer.blend == "正片叠底"
    assert import_psd(psd)[0].layers[-1].blend == "正片叠底"
    assert doc.undo() and doc.layer.blend == "正常" and doc.composite == composite
    print("OK preset library, colored and monochrome tips through packs, blend undo and UD/PSD round trips")


def test_brush_categories(win, folder):
    from brush_studio import BrushStudio

    panel = win.brush_panel

    def save_new():
        editor = QApplication.activeModalWidget()
        assert isinstance(editor, BrushStudio)
        assert editor.group_combo.findText("油画") >= 0
        editor.name_edit.setText("分类测试笔")
        editor.group_combo.setEditText("人物色稿")
        editor.save_button.click()

    QTimer.singleShot(0, save_new)
    panel.new_preset()
    assert panel.presets[-1].group == "人物色稿"
    path = str(folder / "自己的分类.pcbrush")
    assert brushes.export_brush(panel.presets[-1], path)
    original = QFileDialog.getOpenFileName
    QFileDialog.getOpenFileName = staticmethod(lambda *args: (path, ""))
    try:
        panel.import_preset()
    finally:
        QFileDialog.getOpenFileName = original
    assert panel.presets[-1].group == "人物色稿"
    assert len([b for b in brushes.load_library()[0] if b.group == "人物色稿"]) == 2
    print("OK editable category list and individual export/import preserve custom categories")


app = QApplication([])
with TemporaryDirectory() as temp:
    folder = Path(temp)
    preferences.settings = lambda: QSettings(str(folder / "settings.ini"), QSettings.IniFormat)
    MainWindow._qsettings = lambda self: preferences.settings()
    RecentStore._settings = staticmethod(preferences.settings)
    brushes.user_file = lambda: str(folder / "brushes.json")
    win = MainWindow()
    win.resize(1350, 850)
    win.show()
    app.processEvents()
    test_mesh(win)
    test_liquify_and_filters(win)
    test_color(win)
    test_beta3_workspace_and_eraser(win)
    test_brush_and_blend(win, folder)
    test_brush_categories(win, folder)
