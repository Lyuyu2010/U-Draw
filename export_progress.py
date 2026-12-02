"""Run an export off the UI thread and show its latest completed work."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QProgressDialog

import dialogs


_EXPORT_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="udraw-export")


def run_export(parent, title, total, operation, *, cancellable=True):
    cancel = Event()
    latest = (0, total, title)

    def report(done, count, stage):
        nonlocal latest
        latest = done, count, stage

    progress = QProgressDialog(title, "取消", 0, total, parent)
    progress.setWindowTitle(title)
    progress.setWindowModality(Qt.WindowModal)
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    if cancellable:
        progress.canceled.connect(cancel.set)
    else:
        progress.setCancelButton(None)
        progress.setWindowFlag(Qt.WindowCloseButtonHint, False)
    progress.setValue(0)
    future = _EXPORT_POOL.submit(operation, cancel, report)
    shown = None

    def poll():
        nonlocal shown
        if shown != latest:
            done, count, stage = latest
            shown = latest
            progress.setRange(0, count)
            progress.setLabelText(f"{stage} · {done} / {count}" if count else stage)
            progress.setValue(done)
        if future.done():
            progress.accept()

    timer = QTimer(progress, interval=40)
    timer.timeout.connect(poll)
    timer.start()
    if not future.done() and progress.exec() != QDialog.Accepted:
        if cancellable:
            cancel.set()
            timer.stop()
            progress.deleteLater()
            return None
        # A still image writer may finish a single atomic write after Escape.
        while not future.done():
            progress.exec()
    timer.stop()
    progress.deleteLater()
    try:
        return future.result()
    except Exception as exc:
        dialogs.tell(parent, "导出失败", str(exc), kind="warning")
        return None
