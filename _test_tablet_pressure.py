"""Check physical-pen sampling, pressure ramps, and preset reset."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QEnterEvent, QMouseEvent, QPointingDevice, QTabletEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import brushes
import dialogs
from core import Brush, Document, Stroke
from main_window import MainWindow
from preferences import Preferences
from settings_dialog import SettingsDialog
from tablet_profile import CURVES, LINEAR, TabletProfile


def column_alpha(image, x):
    return sum(image.pixelColor(x, y).alpha() for y in range(image.height()))


def check_presets():
    pressures = (.01, .03, .12, .25, .4, .65, .85, 1, .85, .65, .4, .25, .12, .03, .01)
    samples = [(QPointF(50 + i * 14, 80), pressure) for i, pressure in enumerate(pressures)]
    for preset in brushes.DEFAULTS:
        doc = Document(360, 160, QColor("transparent"))
        brush = preset.copy()
        if brush.mode == "erase":
            doc.layer.image.fill(QColor("#526278"))
        stroke = Stroke(doc, doc.layer, brush, QColor("#912633"), tablet=True)
        stroke.begin(QPointF(36, 80), 0)
        stroke.move_many(samples)
        assert stroke.end(tablet_endpoint=(QPointF(248, 80), 0)) is not None, brush.name

    for name in ("G 笔", "平涂圆笔", "方头马克笔", "2B 铅笔"):
        doc = Document(360, 160, QColor("transparent"))
        brush = brushes.BUILTIN[name].copy()
        brush.size, brush.stabilize, brush.taper = 56, 0, 0
        brush.min_size, brush.min_opacity = .02, .03
        brush.pressure_size = brush.pressure_opacity = True
        stroke = Stroke(doc, doc.layer, brush, QColor("#912633"), tablet=True)
        assert stroke.begin(QPointF(36, 80), 0).isEmpty()
        stroke.move_many(samples)
        stroke.move(QPointF(248, 80), 0)
        stroke.move(QPointF(300, 80), 0)
        doc.push(stroke.end(tablet_endpoint=(QPointF(325, 80), 0)))
        image = doc.layer.image
        head = [column_alpha(image, x) for x in (36, 64, 90, 148)]
        tail = [column_alpha(image, x) for x in (148, 204, 234, 275)]
        assert 0 == head[0] < head[1] < head[2] < head[3], (name, head)
        assert tail[0] > tail[1] > tail[2] > tail[3] == 0, (name, tail)
        assert doc.undo() and column_alpha(doc.layer.image, 148) == 0
        assert doc.redo() and column_alpha(doc.layer.image, 148) == head[3]
    print(f"PASS {len(brushes.DEFAULTS)} built-in presets, tapered ends and undo/redo")


def check_tablet_events(win):
    doc = Document(480, 240, QColor("transparent"))
    win._add_doc(doc)
    win.rail.select("brush")
    canvas = win.canvas
    canvas.brush = Brush(size=42, min_size=.01, min_opacity=.02, pressure_size=True,
                         pressure_opacity=True, stabilize=0)
    canvas.color = QColor("#912633")
    tablet = QPointingDevice.primaryPointingDevice()

    def pen(kind, x, pressure):
        pos = canvas.doc_to_screen(QPointF(x, 100))
        button = Qt.NoButton if kind == QEvent.TabletMove else Qt.LeftButton
        buttons = Qt.NoButton if kind == QEvent.TabletRelease else Qt.LeftButton
        event = QTabletEvent(kind, tablet, pos, pos, pressure, 0, 0, 0, 0, 0,
                             Qt.NoModifier, button, buttons)
        QApplication.sendEvent(canvas, event)
        assert event.isAccepted()

    pen(QEvent.TabletPress, 40, .96)
    pen(QEvent.TabletRelease, 40, 0)
    assert column_alpha(doc.layer.image, 40) > 0
    pen(QEvent.TabletPress, 100, 0)
    assert column_alpha(doc.layer.image, 100) == 0
    pen(QEvent.TabletMove, 110, .035)
    synthetic = canvas.doc_to_screen(QPointF(300, 160))
    QApplication.sendEvent(canvas, QMouseEvent(QEvent.MouseMove, synthetic, synthetic,
                                               Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    QApplication.sendEvent(canvas, QMouseEvent(QEvent.MouseButtonRelease, synthetic, synthetic,
                                               Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert canvas._stroke is not None and len(canvas._stroke_pending) == 1
    pen(QEvent.TabletMove, 150, .8)
    pen(QEvent.TabletMove, 190, .13)
    pen(QEvent.TabletMove, 195, 0)
    pen(QEvent.TabletRelease, 250, 0)
    image = doc.layer.image
    assert column_alpha(image, 150) > column_alpha(image, 190) > 0
    assert column_alpha(image, 100) == column_alpha(image, 250) == 0
    assert not canvas._tablet_contact and canvas._stroke is None
    assert canvas._pressure == 0 and len(doc.undo_stack) == 2
    print("PASS Qt tablet press/move/release and overlapping mouse events")


def check_abrupt_contact():
    brush = Brush(size=48, hardness=1, min_size=.05, stabilize=0)
    for lift_x in (240, 245, 310):
        doc = Document(340, 100, QColor("transparent"))
        stroke = Stroke(doc, doc.layer, brush, QColor("black"), tablet=True)
        stroke.begin(QPointF(40, 50), .95)
        stroke.move_many([(QPointF(x, 50), .95) for x in (64, 90, 130, 168, 200, 240)])
        doc.push(stroke.end(tablet_endpoint=(QPointF(lift_x, 50), 0)))
        img = doc.layer.image
        assert column_alpha(img, 36) < column_alpha(img, 40) < column_alpha(img, 65) < column_alpha(img, 100)
        assert column_alpha(img, 218) > column_alpha(img, 235) > column_alpha(img, 241)
        assert column_alpha(img, 270) == 0
    tap = Document(110, 110, QColor("transparent"))
    stroke = Stroke(tap, tap.layer, brush, QColor("black"), tablet=True)
    stroke.begin(QPointF(55, 55), 1)
    stroke.end(tablet_endpoint=(QPointF(55, 55), 0))
    assert 44 <= column_alpha(tap.layer.image, 55) / 255 <= 49
    print("PASS high initial pressure, same-position release, nearby lift, distant hover and full-size tap")


def check_calibration(win, folder):
    store = QSettings(str(folder / "tablet.ini"), QSettings.IniFormat)
    prefs = Preferences(store)
    dlg = SettingsDialog(prefs, win)
    dlg.navigation.setCurrentItem(dlg.navigation.findItems("数位板", Qt.MatchExactly)[0])
    dlg.show()
    QApplication.processEvents()
    page = dlg.tablet_controls
    page.presets.textActivated.emit("轻柔")
    assert page.profile.map(.25) > .25
    graph = page.graph
    start = graph.at(*graph.points[0]).toPoint()
    QTest.mousePress(graph, Qt.LeftButton, pos=start)
    QTest.mouseMove(graph, start + QPoint(4, -5))
    QTest.mouseRelease(graph, Qt.LeftButton, pos=start + QPoint(4, -5))
    assert page.presets.currentText() == "自定义" and page.profile.points != CURVES["轻柔"]
    page.range_toggle.setChecked(True)
    page.heavy.setValue(40)
    page.light.setValue(20)
    xs = [page.profile.map(i / 1000) for i in range(1001)]
    assert xs[0] == 0 and xs[-1] == 1 and all(a <= b for a, b in zip(xs, xs[1:]))
    for x, y in page.profile.points:
        assert abs(page.profile.map(x) - y) < 1e-9
    for kind, x, pr in ((QEvent.TabletPress, 22, .25), (QEvent.TabletMove, 60, .6),
                        (QEvent.TabletMove, 110, .97), (QEvent.TabletRelease, 120, 0)):
        pos = QPointF(x, 70)
        button = Qt.NoButton if kind == QEvent.TabletMove else Qt.LeftButton
        buttons = Qt.NoButton if kind == QEvent.TabletRelease else Qt.LeftButton
        event = QTabletEvent(kind, QPointingDevice.primaryPointingDevice(), pos, pos, pr,
                             0, 0, 0, 0, 0, Qt.NoModifier, button, buttons)
        QApplication.sendEvent(page.pad, event)
        if kind == QEvent.TabletMove:
            assert page.pad.stroke.brush._tablet_size_range == (20, 40)
            assert f"{page.profile.map(pr):.0%}" in page.reading.text()
    assert column_alpha(page.pad.layer.image, 60) > 0
    dlg.accept()
    prefs.save()
    saved = Preferences(store)
    assert saved.tablet == page.profile
    dlg = SettingsDialog(saved, win, page=6)
    dlg.tablet_controls.presets.textActivated.emit("线性")
    dlg.reject()
    assert saved.tablet.points != LINEAR
    win.apply_preferences(saved)
    c = win.canvas
    c.brush = Brush(size=50, hardness=1, press_curve=.45, pressure_size=True, stabilize=0)
    for physical, low, high in ((True, 10., 20.), (False, 7.5, 50.)):
        doc = Document(220, 100, QColor("transparent"))
        win._add_doc(doc)
        pos = c.doc_to_screen(QPointF(30, 50))
        c.pointer_down(pos, 1., tablet=physical)
        used = c._stroke.brush
        assert used.diameter(0) == low and used.diameter(1) == high
        c.pointer_move(c.doc_to_screen(QPointF(160, 50)), 1.)
        c.pointer_up()
        assert abs(column_alpha(doc.layer.image, 105) / 255 - high) < 3
    print("PASS draggable curve, pressure readout, saved settings, cancel and tablet-only rendered diameters")


def check_panel_cursor(win):
    c = win.canvas
    c.set_tool("brush")
    pos = QPointF(150, 100)
    def enter(widget, point):
        window_pos = QPointF(widget.mapTo(widget.window(), point.toPoint()))
        event = QEnterEvent(point, window_pos, QPointF(widget.mapToGlobal(point.toPoint())))
        QApplication.sendEvent(widget, event)

    for panel in (win.brush_panel, win.layers_panel, win.color_panel):
        enter(c, pos)
        assert c._inside and c.cursor().shape() == Qt.BlankCursor
        enter(panel, QPointF(2, 2))
        assert not c._inside and c._cursor_region().isEmpty()
        c.setCursor(Qt.SplitVCursor)
        hover = QTabletEvent(QEvent.TabletMove, QPointingDevice.primaryPointingDevice(),
                             pos, QPointF(c.mapToGlobal(pos.toPoint())), 0, 0, 0, 0, 0, 0,
                             Qt.NoModifier, Qt.NoButton, Qt.NoButton)
        QApplication.sendEvent(c, hover)
        assert c._inside and c.cursor().shape() == Qt.BlankCursor and c._stroke is None
    print("PASS pen hover returns from brush, layer and color panels without splitter cursor or ink")


def check_preset_reset(win):
    panel = win.brush_panel
    panel.select_index(0, remember=False)
    preset = panel.presets[1]
    default = brushes.BUILTIN[brushes.builtin_origin(preset)]
    preset.size = default.size + 37
    original_name, original_group = preset.name, preset.group
    history = list(panel.meta.get("recent", []))
    chip = next(chip for chip in panel.bar.chips if chip.idx == 1)
    menu = panel.bar._build_chip_menu(chip)
    action = next(action for action in menu.actions() if action.text() == "重置画笔参数…")
    ask = dialogs.ask
    try:
        dialogs.ask = lambda *args, **kwargs: "cancel"
        action.trigger()
        assert preset.size == default.size + 37
        dialogs.ask = lambda *args, **kwargs: "reset"
        action.trigger()
        assert preset.size == default.size and panel.current == 0
        assert (preset.name, preset.group) == (original_name, original_group)
        assert panel.meta.get("recent", []) == history
    finally:
        dialogs.ask = ask
    print("PASS right-click reset targets its own preset and preserves the current preset")


app = QApplication([])
check_presets()
check_abrupt_contact()
with TemporaryDirectory() as directory:
    folder = Path(directory)
    MainWindow._qsettings = lambda _self: QSettings(str(folder / "settings.ini"), QSettings.IniFormat)
    brushes.user_file = lambda: str(folder / "brushes.json")
    win = MainWindow()
    win.resize(1200, 850)
    win.show()
    app.processEvents()
    check_tablet_events(win)
    check_preset_reset(win)
    check_calibration(win, folder)
    check_panel_cursor(win)
    win._force_close = True
    win.close()
