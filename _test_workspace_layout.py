"""Regression checks for first launch and the symmetry controls in the toolbar."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDockWidget

import brushes
from main_window import MainWindow
from preferences import APP_VERSION, Preferences


def open_window(exe, *, pixel=False):
    doc = MainWindow.make_blank_doc(320, 240, QColor("transparent"), pixel_art=pixel)
    with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)):
        win = MainWindow(initial_doc=doc)
    win.show()
    app.processEvents()
    return win


def close_window(win):
    win._force_close = True
    win.close()
    app.processEvents()


def tweak(win):
    win.inspector_tabs.setCurrentIndex(1)
    win.top_split.setSizes([85, 720])
    win.preset_bar.chev.click()
    app.processEvents()
    assert win.inspector_tabs.currentIndex() == 1 and win.preset_bar._collapsed
    assert win.top_split.sizes()[0] > 65


def check_axes(win):
    canvas = win.canvas
    win.rail.select("brush")
    win.sym_combo.setCurrentIndex(win.sym_combo.findData("off"))
    assert win.sym_axes.isHidden()
    win.sym_combo.setCurrentIndex(win.sym_combo.findData("radial"))
    app.processEvents()
    center, pick, lock = (win.sym_axis_buttons[key] for key in ("center", "pick", "lock"))
    assert win.sym_axes.parentWidget() is win.options_inner
    assert win.sym_axes.x() > win.sym_count_controls.x()
    assert all(button.isVisible() for button in (center, pick, lock))
    QTest.mouseClick(lock, Qt.LeftButton)
    assert canvas.symmetry["locked"] and lock.isChecked()
    QTest.mouseClick(pick, Qt.LeftButton)
    assert canvas.pick_symmetry and pick.isChecked()
    assert canvas.cursor().shape() == Qt.CrossCursor
    point = canvas.doc_to_screen(QPointF(70, 52)).toPoint()
    QTest.mouseClick(canvas, Qt.LeftButton, pos=point)
    assert abs(canvas.symmetry["cx"] - 70) < 1.5
    assert abs(canvas.symmetry["cy"] - 52) < 1.5
    assert not canvas.pick_symmetry and not pick.isChecked()
    assert not canvas.doc.undo_stack

    QTest.mouseClick(center, Qt.LeftButton)
    assert (canvas.symmetry["cx"], canvas.symmetry["cy"]) == (160., 120.)
    assert canvas.symmetry["locked"]

    canvas.set_view_angle(30)
    QTest.mouseClick(pick, Qt.LeftButton)
    QTest.keyClick(canvas, Qt.Key_Escape)
    assert not canvas.pick_symmetry and not pick.isChecked()
    assert (canvas.symmetry["cx"], canvas.symmetry["cy"]) == (160., 120.)
    QTest.mouseClick(lock, Qt.LeftButton)
    point = canvas.doc_to_screen(QPointF(160, 120))
    assert canvas._sym_handle_hit(point)
    canvas.pointer_down(point, 1)
    canvas.pointer_move(canvas.doc_to_screen(QPointF(180, 135)), 1)
    canvas.pointer_up()
    assert abs(canvas.symmetry["cx"] - 180) < .01
    assert abs(canvas.symmetry["cy"] - 135) < .01
    win.sym_combo.setCurrentIndex(win.sym_combo.findData("vertical"))
    assert win.sym_count_controls.isHidden() and win.sym_axes.isVisible()
    win.sym_combo.setCurrentIndex(win.sym_combo.findData("off"))
    assert win.sym_axes.isHidden()


app = QApplication([])
with TemporaryDirectory() as directory:
    folder = Path(directory)
    portable = folder / "U Draw.exe"
    install = folder / "installed" / "U Draw.exe"
    install.parent.mkdir()
    stamp = install.with_name("workspace-install.stamp")
    stamp.write_text("install-A", encoding="ascii")
    store = QSettings(str(folder / "settings.ini"), QSettings.IniFormat)
    MainWindow._qsettings = lambda _self: store
    brushes.user_file = lambda: str(folder / "brushes.json")
    prefs = Preferences(store)
    prefs.canvas_refresh = "60"
    prefs.save()
    store.setValue("window/layout_version", MainWindow.LAYOUT_VERSION)
    store.setValue("window/collapsed_presets", True)
    store.setValue("window/inspector_tab", 1)

    win = open_window(install)
    assert not win.findChildren(QDockWidget)
    assert not win.preset_bar._collapsed and win.inspector_tabs.currentIndex() == 0
    assert store.value("workspace/install_stamp") == "install-A"
    check_axes(win)
    tweak(win)
    close_window(win)

    win = open_window(install, pixel=True)
    assert win.preset_bar.isHidden() and win.inspector_tabs.currentIndex() == 0
    close_window(win)
    win = open_window(install)
    assert win.preset_bar._collapsed and win.inspector_tabs.currentIndex() == 1
    assert win.top_split.sizes()[0] > 65
    close_window(win)

    stamp.write_text("install-B", encoding="ascii")
    win = open_window(install)
    assert not win.preset_bar._collapsed and win.inspector_tabs.currentIndex() == 0
    assert store.value("workspace/install_stamp") == "install-B"
    tweak(win)
    close_window(win)

    win = open_window(portable)
    assert not win.preset_bar._collapsed and win.inspector_tabs.currentIndex() == 0
    assert store.value("workspace/portable_version") == APP_VERSION
    tweak(win)
    close_window(win)
    win = open_window(portable)
    assert win.preset_bar._collapsed and win.inspector_tabs.currentIndex() == 1
    assert Preferences(store).canvas_refresh == "60"
    close_window(win)
print("OK installed first launch, reopen, reinstall, portable migration and toolbar axis actions")
