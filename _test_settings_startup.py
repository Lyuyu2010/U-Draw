# -*- coding: utf-8 -*-
"""Verify welcome flow, user settings, key dispatch, and live theming."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QPoint, QSettings, QTimer, Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLineEdit, QPushButton

import dialogs
import preferences
import theme
from settings_dialog import SettingsDialog
from main import app_icon
from startup import StartWindow

scratch = tempfile.TemporaryDirectory()
base = Path(scratch.name)
preferences.settings = lambda: QSettings(str(base / "udraw.ini"), QSettings.IniFormat)
app = QApplication([])
theme.apply_theme(app, "dark")
store = preferences.settings()
store.setValue("ui/tool_order", json.dumps(["colors", "move", "zoom_out", "brush",
                                            "reference", "zoom_in"]))
store.sync()
welcome = StartWindow(app_icon())
assert welcome.preferences.order == list(preferences.TOOL_ORDER)
welcome.show()
app.processEvents()
assert welcome.editor is None and "main_window" not in sys.modules and "core" not in sys.modules
assert not welcome.illustration.art.isNull()
assert welcome.buttons["新建画布"].height() >= 46
assert welcome.buttons["打开项目"].height() >= 38
assert welcome.edit_menu.actions()[-1].text() == "设置…"
assert "打开或保存" in welcome.recent_rows.itemAt(0).widget().text()
screen_test = os.environ.get("UDRAW_SCREEN_TEST")
if screen_test:
    assert welcome.grab().save(os.path.join(screen_test, "beta11-welcome-dark.png"))

def accept_start_settings():
    panel = QApplication.activeModalWidget()
    assert isinstance(panel, SettingsDialog)
    panel.theme.setCurrentIndex(panel.theme.findData("light"))
    panel.accept()

QTimer.singleShot(0, accept_start_settings)
welcome.edit_menu.actions()[-1].trigger()
assert theme.mode() == "light" and welcome.editor is None and "main_window" not in sys.modules
if screen_test:
    assert welcome.grab().save(os.path.join(screen_test, "beta11-welcome-light.png"))
    welcome.resize(welcome.minimumSize())
    app.processEvents()
    assert welcome.grab().save(os.path.join(screen_test, "beta11-welcome-small.png"))
    assert welcome.buttons["打开图片"].height() >= 38
    welcome.resize(950, 575)
theme.apply_theme(app, "dark")


def cancel_new():
    dialog = QApplication.activeModalWidget()
    assert dialog.windowTitle() == "新建画布"
    dialog.reject()

QTimer.singleShot(0, cancel_new)
welcome.buttons["新建画布"].click()
assert welcome.isVisible() and welcome.editor is None
import brushes
from main_window import MainWindow
MainWindow._qsettings = lambda self: preferences.settings()
brushes.user_file = lambda: str(base / "brushes.json")

def accept_new():
    dialog = QApplication.activeModalWidget()
    dialog.mode.setCurrentIndex(1)
    dialog.name.setText("像素测试")
    dialog.tiles[1].clicked()
    dialog.accept()

QTimer.singleShot(0, accept_new)
welcome.buttons["新建画布"].click()
editor = welcome.editor
assert editor is not None and editor.isVisible() and not welcome.isVisible()
assert len(editor.docs) == 1 and editor.doc.pixel_art and editor.doc.w == 8 and editor.doc.h == 8
assert not editor.brush_panel.isVisible()
doc = editor.doc
path = str(base / "像素测试.ud")
old_get_save = QFileDialog.getSaveFileName
QFileDialog.getSaveFileName = staticmethod(lambda *_: (path, ""))
try:
    assert editor.save_project_as()
finally:
    QFileDialog.getSaveFileName = old_get_save
assert editor.save_project()
editor._close_doc(0)
app.processEvents()
assert welcome.isVisible() and welcome.editor is None
assert preferences.recent_projects(preferences.settings()) == [path]
recent = welcome.recent_rows.itemAt(0).widget().layout()
assert recent.itemAt(0).widget().toolTip() == path
locate = recent.itemAt(1).widget()
assert "在文件夹中显示" in locate.toolTip()
locations = []
original_locate = welcome._locate_recent
welcome._locate_recent = locations.append
locate.click()
welcome._locate_recent = original_locate
assert locations == [path] and welcome.editor is None
recent.itemAt(0).widget().click()
editor = welcome.editor
assert len(editor.docs) == 1 and editor.doc.pixel_art
print("OK lightweight start, cancel, pixel canvas, project open, and return to start", flush=True)

editor.canvas.setFocus()
prefs = preferences.Preferences()
dialog = SettingsDialog(prefs, editor, 2)
dialog.editors["画笔"][0].setKeySequence(QKeySequence("E"))
dialog.accept()
assert dialog.result() != QDialog.Accepted and "重复" in dialog.error.text()
dialog.reject()

def edit_settings():
    panel = QApplication.activeModalWidget()
    assert isinstance(panel, SettingsDialog)
    panel.theme.setCurrentIndex(panel.theme.findData("light"))
    assert panel.order_list.count() == len(preferences.TOOL_ORDER)
    assert not {"zoom_in", "zoom_out", "reference", "colors"} & {
        panel.order_list.item(i).data(Qt.UserRole) for i in range(panel.order_list.count())}
    panel.gpu.setCurrentIndex(panel.gpu.findData(False))
    panel.order_list.setCurrentRow(1)
    panel._move_tool(-1)
    panel.editors["画笔"][0].setKeySequence(QKeySequence("F6"))
    panel.editors["吸管"][0].setKeySequence(QKeySequence("F7"))
    panel.editors["临时抓手"][0].setKeySequence(QKeySequence("F8"))
    panel.editors["重置画布旋转"][0].setKeySequence(QKeySequence("F9"))
    panel.editors["复制"][0].setKeySequence(QKeySequence("Ctrl+K"))
    panel.editors["新建图层"][0].setKeySequence(QKeySequence("F10"))
    panel.accept()

doc = editor.doc
QTimer.singleShot(0, edit_settings)
edit_settings_action = editor.menus[1].actions()[-1]
assert edit_settings_action.text() == "设置…"
assert not hasattr(editor, "settings_btn")
edit_settings_action.trigger()
assert theme.mode() == "light" and editor.doc is doc
assert QColor(theme.C.CANVAS).lightness() > 200
assert theme.C.CARD in editor.layers_panel.list_host.styleSheet()
assert preferences.Preferences().appearance == "light"
assert not preferences.Preferences().gpu_canvas
assert preferences.Preferences().order[0] == "brush"
assert editor.rail._tool_layout.itemAt(0).widget() is editor.rail.buttons["brush"]
rail = editor.rail
assert [rail.layout().itemAt(i).widget() for i in range(2, 6)] == [
    rail.zoom_in, rail.zoom_out, rail.reference_button, rail.swatch.parentWidget()]
assert "F6" in editor.rail.buttons["brush"].toolTip()
assert "F7" in editor.rail.buttons["eyedropper"].toolTip()
assert "F9" in editor.rotation_slider.toolTip()
assert "F10" in editor.layers_panel.tb["plus"].toolTip()
assert any("复制\tCtrl+K" == a.text() for a in editor.menus[1].actions())
assert not any(r"\t" in a.text() for a in editor.menus[1].actions())
print("OK theme switch, persisted tool order, conflict reporting, and tooltips", flush=True)

editor.activateWindow()
editor.canvas.setFocus()
editor.rail.select("eraser")
app.processEvents()
QTest.keyClick(editor.canvas, Qt.Key_B)
assert editor.current_tool == "eraser"
QTest.keyClick(editor.canvas, Qt.Key_F6)
assert editor.current_tool == "brush"
QTest.keyPress(editor.canvas, Qt.Key_F7)
QTest.qWait(310)
assert editor.canvas.temporary_eyedropper
QTest.keyRelease(editor.canvas, Qt.Key_F7)
assert not editor.canvas.temporary_eyedropper and editor.current_tool == "brush"
QTest.keyPress(editor.canvas, Qt.Key_F8)
assert editor.canvas._space
QTest.keyRelease(editor.canvas, Qt.Key_F8)
assert not editor.canvas._space
editor.canvas.set_view_angle(30)
QTest.keyClick(editor.canvas, Qt.Key_F9)
assert editor.canvas.view_angle == 0
n = len(doc.layers)
QTest.keyClick(editor.canvas, Qt.Key_F10)
assert len(doc.layers) == n + 1
line = QLineEdit(editor)
line.show()
line.setFocus()
app.processEvents()
QTest.keyClicks(line, "be")
QTest.keyClick(line, Qt.Key_Backspace)
assert line.text() == "b" and len(doc.layers) == n + 1 and editor.current_tool == "brush"
line.hide()
print("OK remapped tools, press-and-hold commands, old key removal, and text input", flush=True)

if screen_test:
    editor.menus[1].popup(editor.mapToGlobal(editor.rect().topLeft()) + QPoint(60, 50))
    app.processEvents()
    assert editor.menus[1].grab().save(os.path.join(screen_test, "beta11-edit-menu.png"))
    editor.menus[1].hide()
# Moving the only document through the canvas transfers the start page connection.
assert editor.save_project()
position = editor.strip.mapToGlobal(QPoint(80, editor.strip.height() + 6))
editor._on_tab_drag_ended(0, position, False)
app.sendPostedEvents(None, QEvent.DeferredDelete)
replacement = welcome.editor
assert replacement is not None and replacement is not editor and replacement.doc is doc
replacement._close_doc(0)
assert welcome.isVisible() and welcome.editor is None
print("OK fixed utility buttons and launcher ownership after the last tab detaches", flush=True)

def create_tab(title, modified=True):
    tab = MainWindow.make_blank_doc(16, 16, QColor("white"), pixel_art=True)
    tab.title, tab.modified = title, modified
    return tab

left = create_tab("左侧作品")
first_title = "当前作品"
first = create_tab(first_title)
discarded = create_tab("放弃修改")
clean = create_tab("未修改", modified=False)
last = create_tab("最后询问")
window = welcome.show_editor(left)
for tab in (first, discarded, clean, last):
    window._add_doc(tab)
window._switch_doc(1)
app.processEvents()

save_path = base / "逐张关闭.ud"
original_ask = dialogs.ask
states = []
choices = []

def answer_close(parent, title, message, buttons, **kwargs):
    assert parent is window and title == "关闭文档"
    assert [button[0] for button in buttons] == ["save", "discard", "cancel"]
    assert message.startswith(f"「{window.doc.title}」")
    assert window.doc is window.canvas.doc
    assert window.strip.active == window.doc_index
    assert [tab["title"] for tab in window.strip.tabs] == [doc.title for doc in window.docs]
    states.append((window.doc.title, [doc.title for doc in window.docs], save_path.is_file()))
    expected = choices.pop(0)

    def click_button():
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            for button in dialog.findChildren(QPushButton):
                if button.text() == expected:
                    button.click()
                    return
            dialog.reject()

    QTimer.singleShot(0, click_button)
    result = original_ask(parent, title, message, buttons, **kwargs)
    assert result == {"保存": "save", "不保存": "discard", "取消": "cancel"}[expected]
    return result

dialogs.ask = answer_close
try:
    choices[:] = ["保存", "不保存", "取消"]
    QFileDialog.getSaveFileName = staticmethod(lambda *_: (str(save_path), ""))
    assert not window.close()
    assert not choices and states == [
        (first_title, [left.title, first_title, discarded.title, clean.title, last.title], False),
        (discarded.title, [left.title, discarded.title, clean.title, last.title], True),
        (last.title, [left.title, last.title], True),
    ], (choices, states)
    assert window.isVisible() and window.doc is last and window.docs == [left, last]
    assert not first.modified and discarded.modified and last.modified

    states.clear()
    choices[:] = ["保存"]
    QFileDialog.getSaveFileName = staticmethod(lambda *_: ("", ""))
    assert not window.close()
    assert not choices and states == [(last.title, [left.title, last.title], True)]
    assert window.isVisible() and window.doc is last and window.docs == [left, last]

    states.clear()
    choices[:] = ["不保存", "不保存"]
    assert window.close()
    assert not choices and states == [(last.title, [left.title, last.title], True),
                                     (left.title, [left.title], True)]
    assert not window.isVisible() and not window.docs and not window.strip.tabs
    assert not welcome.isVisible()
finally:
    dialogs.ask = original_ask
    QFileDialog.getSaveFileName = old_get_save

print("OK close removes each confirmed tab immediately, skips clean tabs, and stops on cancel",
      flush=True)
welcome.close()
app.sendPostedEvents(None, QEvent.DeferredDelete)
scratch.cleanup()
