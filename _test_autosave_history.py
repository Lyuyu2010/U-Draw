# -*- coding: utf-8 -*-
"""Project autosave, history retention, migration, and settings regression."""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QSettings
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox

import autosave
import brushes
import dialogs
import preferences
from core import Document, load_project, project_snapshot, save_project
from main import app_icon
from main_window import MainWindow
from project_storage import file_version, is_history_backup, write_project_snapshot
from settings_dialog import SettingsDialog
from startup import StartWindow


class Edit:
    def __init__(self, token):
        self.token = token

    def undo(self, doc):
        pass

    def redo(self, doc):
        pass


def paint(doc, color):
    doc.layer.image.setPixelColor(9, 10, QColor(color))
    doc.layer.locked = True
    doc.modified = True


def pixel(path):
    return load_project(str(path)).layer.image.pixelColor(9, 10).name()


with TemporaryDirectory() as directory:
    scratch = Path(directory)
    preferences.settings = lambda: QSettings(str(scratch / "prefs.ini"), QSettings.IniFormat)
    MainWindow._qsettings = lambda self: preferences.settings()
    brushes.user_file = lambda: str(scratch / "brushes.json")
    autosave.recovery_dir = lambda: scratch / "recovery"
    app = QApplication([])
    old = preferences.settings()
    old.setValue("files/autosave_enabled", True)
    old.sync()
    prefs = preferences.Preferences()
    assert not prefs.autosave_enabled and prefs.autosave_minutes == 5
    assert not prefs.project_history_enabled and prefs.undo_limit == 60
    old.setValue("files/project_backups", 6)
    assert preferences.Preferences().project_history_enabled
    dialog = SettingsDialog(prefs)
    navigation = dialog.navigation
    assert [navigation.item(i).text() for i in range(navigation.count())] == [
        "外观", "工具栏", "快捷键", "保存", "撤销", "性能"]
    assert dialog.autosave.parentWidget() is dialog.pages.widget(3)
    assert dialog.undo_limit.parentWidget() is dialog.pages.widget(4)
    buttons = dialog.findChild(QDialogButtonBox).buttons()
    assert len(buttons) == 2 and buttons[0].size() == buttons[1].size()
    assert not dialog.autosave_minutes.isEnabled() and not dialog.project_history.isChecked()
    dialog.autosave.setChecked(True)
    dialog.autosave_minutes.setValue(2)
    dialog.undo_limit.setValue(3)
    dialog.accept()
    assert dialog.result() == QDialog.Accepted
    prefs.save()
    dialog.deleteLater()
    prefs = preferences.Preferences()
    assert prefs.autosave_enabled and prefs.autosave_minutes == 2 and prefs.undo_limit == 3
    assert not prefs.project_history_enabled

    welcome = StartWindow(app_icon())
    welcome.show()
    assert not welcome.recovery_button.isVisible()
    doc = Document(32, 32, QColor("white"))
    unnamed = Document(24, 24, QColor("white"))
    original = scratch / "插画.ud"
    backups = scratch / (original.name + ".backups")
    save_project(doc, original)
    paint(doc, "blue")
    window = welcome.show_editor(doc)
    window._add_doc(unnamed, activate=False)
    paint(unnamed, "orange")
    for i in range(5):
        doc.push(Edit(i))
    assert [e.token for e in doc.undo_stack] == [2, 3, 4]
    assert doc.undo() and doc.undo()
    prefs.undo_limit = 2
    window.apply_preferences(prefs)
    assert doc.undo_limit == unnamed.undo_limit == 2
    assert [e.token for e in doc.redo_stack] == [3]
    assert doc.redo() and not doc.redo()

    service = autosave.autosave_service()
    assert service.tick.isActive() and service.tick.interval() == 120_000
    # Exercise the actual timer and allow Qt to dispatch the writer completion.
    service.tick.start(15)
    for _ in range(150):
        if not doc.modified:
            break
        QTest.qWait(20)
    service.tick.stop()
    assert not doc.modified and pixel(original) == "#0000ff"
    assert doc.file_version == file_version(original)
    assert unnamed.modified and unnamed.path is None
    assert not backups.exists() and not autosave.recovery_files()
    assert load_project(original).layer.locked

    def complete():
        assert service._job is not None
        service._job.future.result(timeout=10)
        service._advance()
        assert service._job is None and not service._waiting

    # Prepare just one previous version. Nothing enters the history directory
    # until this editing session closes.
    prefs.project_history_enabled = True
    window.apply_preferences(prefs)
    service.tick.stop()
    paint(doc, "red")
    assert window.save_project()
    first_pending = doc.project_history.temporary
    assert first_pending.is_file() and not backups.exists()
    paint(doc, "green")
    service._queue()
    complete()
    assert not doc.modified and pixel(original) == "#008000"
    assert doc.project_history.temporary == first_pending and not backups.exists()

    # Changes made during the write remain dirty. Newer manual and external
    # saves must also take precedence over an older staged autosave.
    paint(doc, "yellow")
    service._queue()
    paint(doc, "magenta")
    complete()
    assert doc.modified and pixel(original) == "#ffff00"
    assert doc.layer.image.pixelColor(9, 10).name() == "#ff00ff"
    assert doc.project_history.temporary == first_pending and not backups.exists()
    service._queue()
    paint(doc, "cyan")
    assert window.save_project()
    complete()
    assert not doc.modified and pixel(original) == "#00ffff"
    paint(doc, "white")
    service._queue()
    service._job.future.result(timeout=10)
    external = Document(32, 32, QColor("black"))
    save_project(external, original)
    service._advance()
    assert doc.modified and pixel(original) == "#000000"
    assert "自动保存失败" in window.hint.text() and not backups.exists()
    assert list(scratch.glob(".udraw-*")) == [first_pending]

    old_ask = dialogs.ask
    dialogs.ask = lambda *_args, **_kwargs: "cancel"
    try:
        window._close_doc(window.doc_index)
        assert doc in window.docs and first_pending.exists() and not backups.exists()
        dialogs.ask = lambda *_args, **_kwargs: "save"
        window._close_doc(window.doc_index)
    finally:
        dialogs.ask = old_ask
    assert doc not in window.docs and not first_pending.exists()
    archive1, = list(backups.glob("*.ud"))
    assert pixel(archive1) == "#0000ff"
    assert is_history_backup(archive1) and load_project(archive1).path is None
    assert re.fullmatch(r"插画__\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d\.ud",
                        archive1.name), archive1.name

    # A document that was already autosaved can archive at close without a
    # save prompt. Retention is per project and excludes unrelated files.
    unrelated = backups / "笔刷试验.pcdraw"
    unrelated.write_bytes(b"keep")
    legacy_archive = backups / "插画__2025-01-01_12-00-00-2.pcdraw"
    legacy_archive.write_bytes(archive1.read_bytes())
    assert is_history_backup(legacy_archive) and load_project(legacy_archive).path is None
    for color in ("black", "blue", "red"):
        doc = load_project(original)
        window._add_doc(doc)
        paint(doc, color)
        service._queue()
        complete()
        assert not doc.modified
        window._close_doc(window.doc_index)
    assert not legacy_archive.exists()
    assert len(list(backups.glob("插画__*.ud"))) == 1
    assert unrelated.read_bytes() == b"keep"

    # Discarding later unsaved edits leaves the previously saved disk state
    # and does not make an exit archive.
    old_archives = set(backups.glob("插画__*.ud"))
    doc = load_project(original)
    window._add_doc(doc)
    paint(doc, "magenta")
    assert window.save_project()
    temp_history = doc.project_history.temporary
    paint(doc, "orange")
    dialogs.ask = lambda *_args, **_kwargs: "discard"
    try:
        window._close_doc(window.doc_index)
    finally:
        dialogs.ask = old_ask
    assert not temp_history.exists() and pixel(original) == "#ff00ff"
    assert set(backups.glob("插画__*.ud")) == old_archives

    # Turning history off leaves existing archives available.
    prefs.project_history_enabled = False
    window.apply_preferences(prefs)
    doc = load_project(original)
    window._add_doc(doc)
    paint(doc, "green")
    assert window.save_project() and doc.project_history is None
    window._close_doc(window.doc_index)
    assert set(backups.glob("插画__*.ud")) == old_archives
    prefs.project_history_enabled = True
    window.apply_preferences(prefs)
    service.tick.stop()
    for color in ("black", "blue", "red", "green", "yellow", "magenta", "cyan", "white"):
        doc = load_project(original)
        window._add_doc(doc)
        paint(doc, color)
        assert window.save_project()
        window._close_doc(window.doc_index)
    only_archive, = backups.glob("插画__*.ud")
    assert pixel(only_archive) == "#00ffff"
    assert not list(scratch.glob(".udraw-*"))

    # Recovery copies made by the previous version remain openable.
    old_recovery = autosave.recovery_dir() / (uuid4().hex + ".pcdraw")
    old_recovery.parent.mkdir()
    write_project_snapshot(old_recovery, project_snapshot(unnamed, recovery=True))
    window._force_close = True
    window.close()
    QTest.qWait(20)
    welcome.return_to_start()
    assert welcome.recovery_button.isVisible()
    welcome.recovery_menu.actions()[0].trigger()
    assert welcome.editor.doc.path is None and welcome.editor.doc.modified
    assert welcome.editor.doc.layer.image.pixelColor(9, 10).name() == "#ffa500"
    welcome.editor._force_close = True
    welcome.editor.close()
    welcome.close()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    service._shutdown()

    # Interrupt the same stage/commit used by the autosave worker on either
    # side of the atomic replacement. The native file is always readable.
    script = """
import sys
from pathlib import Path
from PySide6.QtGui import QColor
from core import load_project, project_snapshot
from project_storage import stage_project

path, ready = map(Path, sys.argv[1:3])
doc = load_project(path)
doc.layer.image.setPixelColor(9, 10, QColor("magenta"))
staged = stage_project(path, project_snapshot(doc), doc.file_version, preserve_previous=True)
if sys.argv[3] == "committed":
    staged.commit()
ready.touch()
sys.stdin.read()
"""
    crash_target = scratch / "crash-test.ud"
    for phase, expected in (("staged", "#0000ff"), ("committed", "#ff00ff")):
        baseline = Document(32, 32, QColor("white"))
        paint(baseline, "blue")
        save_project(baseline, crash_target)
        marker = scratch / phase
        worker = subprocess.Popen([sys.executable, "-B", "-c", script, str(crash_target),
                                   str(marker), phase], stdin=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 10
            while not marker.exists() and worker.poll() is None and time.monotonic() < deadline:
                time.sleep(0.03)
            assert marker.is_file(), phase
        finally:
            if worker.poll() is None:
                worker.kill()
            worker.communicate(timeout=5)
        assert pixel(crash_target) == expected
        assert not (scratch / "crash-test.ud.backups").exists()

print("OK settings, autosave interruption, stale writes, one .ud backup, legacy recovery and undo limits")
