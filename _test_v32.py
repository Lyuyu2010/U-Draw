# -*- coding: utf-8 -*-
"""End-to-end regressions for the V3.2 development build."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QHelpEvent, QImage, QPainter, QPainterPath
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QFileDialog, QToolButton, QToolTip

import brushes
import filters
from layer_blend import BLEND_CHOICES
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
    assert np.array_equal(image_pixels(doc.layer.image)[..., 3], image_pixels(before)[..., 3])
    assert doc.undo() and doc.layer.image == before
    print("OK grouped liquify and sharpen operate locally, finish per stroke and undo")

    # Smooth transitions of a single hue stay that hue at maximum radius.
    doc.layer.image.fill(Qt.transparent)
    for x in range(64, 180):
        gray = min(105, max(20, (x - 90) * 7))
        color = QColor(gray + 95, gray + 40, gray + 20, 190)
        painter = QPainter(doc.layer.image)
        painter.fillRect(x, 60, 1, 120, color)
        painter.end()
    before = doc.layer.image.copy()
    canvas.sharpen_radius = 12
    canvas.pointer_down(canvas.doc_to_screen(QPointF(96, 111)), 1)
    canvas.pointer_up()
    assert doc.layer.image != before
    for x in range(75, 160):
        initial, current = (image.pixelColor(x, 111) for image in (before, doc.layer.image))
        assert current.alpha() == initial.alpha()
        assert abs(current.hsvHue() - initial.hsvHue()) <= 2
    assert doc.undo() and doc.layer.image == before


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
    swatches = panel.swatches
    for index, (name, value) in enumerate(swatches.SWATCHES):
        pos = QPoint(int((index % 12 + .5) * swatches.width() / 12), 10 + index // 12 * 21)
        app.sendEvent(swatches, QHelpEvent(QEvent.ToolTip, pos, swatches.mapToGlobal(pos)))
        assert QToolTip.text() == f"{name}  {value}"
    QToolTip.hideText()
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


def test_selection_and_tool_groups(win):
    doc = test_document(win)
    canvas = win.canvas
    assert "soft_light" not in win.rail._tool_menu_actions
    action = next(action for action in win.actions() if action.text() == "选择当前图层绘制区域")
    action.trigger()
    assert doc.selection.contains(QPointF(80.5, 82.5)) and doc.selection.contains(QPointF(251.5, 192.5))
    assert not doc.selection.contains(QPointF(170.5, 75.5))
    assert doc.undo() and not doc.has_selection()
    win.rail.select("brush")
    app.processEvents()
    assert win._multi_draw_check.isHidden()
    win.layers_panel.select_all_layers()
    assert win._multi_draw_check.isVisible()
    win.layers_panel.select(doc.active)
    assert win._multi_draw_check.isHidden()
    canvas.setFocus()
    QTest.keyClick(canvas, Qt.Key_B, Qt.ShiftModifier)
    assert canvas.tool == "selection_brush"
    canvas.selection_brush_size = 14
    start = canvas.doc_to_screen(QPointF(25, 30))
    end = canvas.doc_to_screen(QPointF(70, 31))
    canvas.pointer_down(start, 1)
    canvas.pointer_move(end, 1)
    canvas.pointer_up()
    assert doc.selection.contains(QPointF(50, 30)) and not doc.selection.contains(QPointF(50, 45))
    point = canvas.doc_to_screen(QPointF(50, 30))
    canvas.pointer_down(point, 1, mods=Qt.AltModifier)
    canvas.pointer_up()
    assert not doc.selection.contains(QPointF(50, 30)) and doc.selection.contains(QPointF(30, 30))
    assert doc.undo() and doc.selection.contains(QPointF(50, 30))
    canvas.selection_brush_size = 40
    canvas.pointer_down(canvas.doc_to_screen(QPointF(60, 30)), 1)
    for x, y in ((80, 50), (90, 60), (91, 61), (89, 60), (94, 64), (92, 63), (107, 77)):
        canvas.pointer_move(canvas.doc_to_screen(QPointF(x, y)), 1)
    actual = canvas._sel_path
    assert len(actual.toSubpathPolygons()) == 1
    assert actual.contains(QPointF(28, 30)) and actual.contains(QPointF(100, 70))
    assert not actual.contains(QPointF(78, 98))
    canvas.pointer_up()
    assert doc.selection == actual
    for key in ("select", "shape", "smudge"):
        button = win.rail.buttons[key]
        shown = []
        button.menu().aboutToShow.connect(lambda: shown.append(True))
        QTimer.singleShot(35, button.menu().close)
        QTest.mouseClick(button, Qt.RightButton)
        assert shown
    win.rail.select("rect")
    app.processEvents()
    checkbox = next(w for w in win.findChildren(QCheckBox) if w.text() == "填充" and w.isVisible())
    QTest.mouseClick(checkbox, Qt.LeftButton)
    assert checkbox.isChecked() == canvas.shape_fill
    print("OK canvas content selection, brush add/subtract, tool-group right-click, and shared fill indicator")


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

    combo = win.layers_panel.blend
    assert tuple(combo.itemText(i) for i in range(combo.count())) == BLEND_CHOICES
    top = doc.layer
    top.image.fill(QColor(192, 192, 192))
    backdrop = QColor(96, 96, 96)
    doc.layers[0].image.fill(backdrop)
    samples = {"覆盖": 145, "颜色加深": 44, "滤色": 216, "线性加深": 33,
               "柔光": 126, "颜色减淡": 255, "正片叠底": 72, "添加": 255}
    for mode, expected in samples.items():
        combo.setCurrentText(mode)
        combo.activated.emit(combo.currentIndex())
        actual = doc.composite.pixelColor(64, 64).red()
        assert abs(actual - expected) <= 3, (mode, actual, expected)
    top.blend = "添加"
    top.opacity = .5
    doc.recompose()
    assert abs(doc.sample(40, 40).red() - 176) <= 1
    doc.layers[0].image.fill(Qt.transparent)
    top.image.fill(QColor(192, 120, 60, 100))
    doc.recompose()
    transparent = doc.sample(40, 40)
    assert transparent.alpha() == 50 and abs(transparent.red() - 192) <= 4
    doc.layers[0].image.fill(QColor(180, 70, 70))
    top.image.fill(QColor(70, 160, 70))
    top.opacity, top.blend = 1.0, "色相"
    doc.recompose()
    hue = doc.sample(40, 40)
    assert hue.green() > hue.red() == hue.blue()
    assert abs(.30 * hue.red() + .59 * hue.green() + .11 * hue.blue() - 103) <= 1
    assert doc.flatten() == doc.composite
    assert doc.floating_preview(QRectF(32, 32, 20, 20).toRect(), top, QImage(), QPointF()).pixelColor(8, 8) == hue
    for mode in ("色相", "线性加深", "添加"):
        top.blend = mode
        doc.recompose()
        save_project(doc, project)
        export_psd(doc, psd)
        assert load_project(project).composite == doc.composite
        assert import_psd(psd)[0].composite == doc.composite
    print("OK nine blend choices, source-over alpha, hue luminosity, preview and PSD round trips")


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
    test_selection_and_tool_groups(win)
    test_color(win)
    test_beta3_workspace_and_eraser(win)
    test_brush_and_blend(win, folder)
    test_brush_categories(win, folder)
