"""Verify dock interactions, persistence and install-bound workspace reset."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import brushes
import main_window
from main_window import MainWindow
from preferences import Preferences


def open_editor(stamp, *, pixel=False):
    doc = MainWindow.make_blank_doc(32, 32, QColor("white"), pixel_art=pixel)
    with patch.object(sys, "frozen", True, create=True), patch.object(main_window, "install_stamp", return_value=stamp):
        win = MainWindow(initial_doc=doc)
    win.show()
    app.processEvents()
    return win


def close_editor(win):
    win._force_close = True
    win.close()
    app.processEvents()


app = QApplication([])
with TemporaryDirectory() as folder:
    root = Path(folder)
    store = QSettings(str(root / "settings.ini"), QSettings.IniFormat)
    MainWindow._qsettings = lambda _self: store
    brushes.user_file = lambda: str(root / "brushes.json")
    prefs = Preferences(store)
    prefs.canvas_refresh = "60"
    prefs.save()

    win = open_editor("install-a")
    docks = win.workspace_docks
    assert len(docks) == 8 and len(win.tabifiedDockWidgets(docks["color"])) == 1
    for key, dock in docks.items():
        dock.show()
        dock.setFloating(True)
        assert dock.isWindow() and dock.isFloating(), key
        assert dock.widget().isVisible(), key
        dock.setFloating(False)
        assert not dock.isFloating(), key
    win.reset_workspace()
    presets = docks["presets"]
    assert presets.titleBarWidget().isVisible() and win.preset_bar.chips
    QTest.mouseClick(win.preset_bar.chev, Qt.LeftButton)
    app.processEvents()
    assert win.preset_bar._collapsed
    QTest.mouseClick(win.preset_bar.chev, Qt.LeftButton)
    assert not win.preset_bar._collapsed
    tools, color, layers = (docks[name] for name in ("tools", "color", "layers"))
    title = layers.titleBarWidget()
    start = QPoint(16, 10)
    QTest.mousePress(title, Qt.LeftButton, pos=start)
    QTest.mouseMove(title, start + QPoint(0, 25), delay=15)
    QTest.mouseMove(title, start + QPoint(-200, 620), delay=20)
    QTest.mouseRelease(title, Qt.LeftButton, pos=start + QPoint(-200, 620), delay=20)
    assert layers.isFloating()
    layers.setFloating(False)
    win.addDockWidget(Qt.BottomDockWidgetArea, tools)
    assert win.rail._horizontal
    win.addDockWidget(Qt.LeftDockWidgetArea, layers)
    win.addDockWidget(Qt.RightDockWidgetArea, color)
    QTest.mouseDClick(color.titleBarWidget(), Qt.LeftButton, pos=QPoint(15, 10))
    assert color.isFloating()
    color.move(win.screen().availableGeometry().topLeft() + QPoint(110, 120))
    app.processEvents()
    saved_position = color.pos()
    docks["stroke"].hide()
    close_editor(win)

    win = open_editor("install-a", pixel=True)
    docks = win.workspace_docks
    assert docks["color"].isFloating() and docks["color"].pos() == saved_position
    assert win.dockWidgetArea(docks["layers"]) == Qt.LeftDockWidgetArea
    assert win.dockWidgetArea(docks["tools"]) == Qt.BottomDockWidgetArea
    assert docks["presets"].isHidden() and not docks["presets"].toggleViewAction().isEnabled()
    close_editor(win)

    win = open_editor("install-a")
    docks = win.workspace_docks
    assert not docks["presets"].isHidden() and docks["stroke"].isHidden()
    docks["stroke"].toggleViewAction().trigger()
    assert not docks["stroke"].isHidden()
    close_editor(win)

    win = open_editor("install-b")
    docks = win.workspace_docks
    assert not docks["color"].isFloating() and win.dockWidgetArea(docks["layers"]) == Qt.RightDockWidgetArea
    assert win.dockWidgetArea(docks["tools"]) == Qt.LeftDockWidgetArea and not win.rail._horizontal
    assert docks["symmetry"].isHidden() and not docks["presets"].isHidden()
    assert store.value("workspace/install_stamp") == "install-b"
    assert Preferences(store).canvas_refresh == "60"
    close_editor(win)
print("OK eight detachable docks, default tabs, panel folding, redocking, floating geometry, pixel visibility and reinstall defaults")
