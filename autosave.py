# -*- coding: utf-8 -*-
"""Background saves for named projects and recovery for pre-3.0 copies."""
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
from weakref import ReferenceType, ref
import zipfile

from PySide6.QtCore import QObject, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication

from project_format import LEGACY_PROJECT_EXT


def recovery_dir():
    return Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)) / "Recovery"


def _path(key):
    return recovery_dir() / f"{key}{LEGACY_PROJECT_EXT}"


def _read_title(path):
    with zipfile.ZipFile(path) as archive:
        with archive.open("manifest.json") as stream:
            meta = json.loads(stream.read(2 * 1024 * 1024))
    return meta["recovery"]["title"]


def recovery_files():
    results = []
    for path in recovery_dir().glob(f"*{LEGACY_PROJECT_EXT}"):
        if not re.fullmatch(r"[0-9a-f]{32}", path.stem):
            continue
        try:
            title = _read_title(path)
            timestamp = path.stat().st_mtime
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
            continue
        if isinstance(title, str):
            results.append((path, title, timestamp))
    results.sort(key=lambda item: item[2], reverse=True)
    return [(path, title, datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M"))
            for path, title, stamp in results]


def load_recovery(path, title):
    from core import load_project
    doc = load_project(str(path))
    # The recovered canvas only includes the active frame of legacy animations.
    # Keep the original recovery archive available after saving or discarding this copy.
    doc.recovery_id = None if getattr(doc, "legacy_animation_source", None) else path.stem
    doc.path = None
    doc.file_version = None
    doc.title = f"恢复 · {title}" if not title.startswith("恢复 · ") else title
    doc.modified = True
    return doc


@dataclass
class SaveJob:
    future: Future
    doc_ref: ReferenceType
    path: str
    epoch: int
    history_enabled: bool
    signature: tuple


def _signature(snapshot):
    manifest, images = snapshot
    return manifest, tuple(image.cacheKey() for _, image in images)


def _discard_job(future):
    if not future.cancelled() and future.exception() is None:
        future.result().discard()


class Autosave(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._queue)
        self.poll = QTimer(self)
        self.poll.setInterval(250)
        self.poll.timeout.connect(self._advance)
        self._waiting = deque()
        self._job = None
        self._pool = None
        self._enabled = False
        self._history_enabled = False
        app.aboutToQuit.connect(self._shutdown)

    def _shutdown(self):
        self.configure(False, 1, False)
        self.poll.stop()
        if self._job is not None:
            self._job.future.add_done_callback(_discard_job)
            self._job = None
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def configure(self, enabled, minutes, history_enabled):
        self._enabled = enabled
        self._history_enabled = history_enabled
        if not enabled:
            self.tick.stop()
            self._waiting.clear()
            return
        interval = minutes * 60000
        if not self.tick.isActive() or self.tick.interval() != interval:
            self.tick.start(interval)

    def _documents(self, *, ready_only=True):
        for window in QApplication.topLevelWidgets():
            if window.isVisible() and hasattr(window, "autosave_documents"):
                docs = window.autosave_documents() if ready_only else window.docs
                for doc in docs:
                    yield doc, window

    def _queue(self):
        if (self._enabled and QApplication.activeModalWidget() is None
                and self._job is None and not self._waiting):
            seen = set()
            for doc, _ in self._documents():
                if doc.modified and doc.path and doc.file_version is not None and doc not in seen:
                    self._waiting.append(ref(doc))
                    seen.add(doc)
            self._advance()

    def clear(self, doc, hint=None):
        # A manual save, Save As, or discard invalidates any queued old write.
        doc.autosave_epoch += 1
        key = getattr(doc, "recovery_id", None)
        doc.recovery_id = None
        if key:
            try:
                _path(key).unlink(missing_ok=True)
            except OSError:
                if hint is not None:
                    hint.setText("无法移除旧的恢复副本，可在开始页查看。")

    def _finish(self, job):
        from core import project_snapshot

        doc = job.doc_ref()
        staged = None
        window = dict(self._documents(ready_only=False)).get(doc)
        current = (self._enabled and window is not None and doc.path == job.path
                   and doc.autosave_epoch == job.epoch and job.history_enabled == self._history_enabled)
        try:
            staged = job.future.result()
            if not current:
                return
            # Determine if the user kept working after the snapshot. Pending edits
            # keep their dirty state even when the earlier revision reaches disk.
            unchanged = doc in window.autosave_documents() and (
                _signature(project_snapshot(doc)) == job.signature)
            doc.file_version, history = staged.commit()
            if history is not None:
                doc.project_history = history
            if unchanged:
                doc.modified = False
                if window.doc is doc:
                    window._refresh_title()
                else:
                    window._refresh_tabs()
            window.hint.setText(f"已自动保存「{doc.title}」")
        except Exception as error:
            if current:
                window.hint.setText(f"自动保存失败：{error}")
        finally:
            if staged is not None:
                staged.discard()

    def _advance(self):
        from core import project_snapshot
        from project_storage import stage_project

        if self._enabled and QApplication.activeModalWidget() is not None:
            return
        if self._job is not None:
            if not self._job.future.done():
                return
            job, self._job = self._job, None
            self._finish(job)

        available = dict(self._documents()) if self._waiting else {}
        while self._waiting:
            doc_ref = self._waiting.popleft()
            doc = doc_ref()
            if doc not in available or not doc.modified or not doc.path or doc.file_version is None:
                continue
            try:
                snapshot = project_snapshot(doc)
                signature = _signature(snapshot)
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="udraw-save")
                preserve = self._history_enabled and doc.project_history is None
                future = self._pool.submit(stage_project, doc.path, snapshot, doc.file_version,
                                           preserve)
            except Exception as error:
                available[doc].hint.setText(f"自动保存失败：{error}")
                continue
            self._job = SaveJob(future, doc_ref, doc.path, doc.autosave_epoch,
                                self._history_enabled, signature)
            self.poll.start()
            return
        self.poll.stop()


def autosave_service():
    app = QApplication.instance()
    service = getattr(app, "_udraw_autosave", None)
    if service is None:
        service = app._udraw_autosave = Autosave(app)
    return service
