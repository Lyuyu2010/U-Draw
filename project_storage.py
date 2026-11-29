# -*- coding: utf-8 -*-
"""Stage a project and commit it atomically, with optional dated history."""
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import tempfile
from weakref import finalize
import zipfile

from PySide6.QtCore import QBuffer, QIODevice

from project_format import NATIVE_PROJECT_SUFFIXES, PROJECT_EXT


def file_version(path):
    try:
        stat = Path(path).stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _verify_version(path, expected):
    if file_version(path) != expected:
        raise OSError("工程文件已被其他程序修改、移动或删除，请检查文件或另存为。")


def _remove_temporary(path):
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


_BACKUP_STAMP = r"__\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(?:-\d+)?"
_BACKUP_SUFFIXES = "|".join(re.escape(suffix) for suffix in NATIVE_PROJECT_SUFFIXES)


def _backup_pattern(label):
    return re.compile(rf"{re.escape(label)}{_BACKUP_STAMP}(?:{_BACKUP_SUFFIXES})")


def is_history_backup(path):
    path = Path(path)
    folder = path.parent.name
    if not folder.endswith(".backups"):
        return False
    project = folder.removesuffix(".backups")
    return _backup_pattern(Path(project).stem[:160]).fullmatch(path.name) is not None


class ProjectHistory:
    """One pre-edit disk version for an open document, archived only on close."""

    def __init__(self, path, temporary, previous_ns):
        self.path = path
        self.temporary = temporary
        self.previous_ns = previous_ns
        self._cleanup = finalize(self, _remove_temporary, temporary)

    def discard(self):
        self._cleanup()

    def publish(self):
        directory = self.path.with_name(f"{self.path.name}.backups")
        directory.mkdir(exist_ok=True)
        if directory.resolve() != self.path.parent.resolve() / directory.name:
            raise OSError("备份目录指向工程目录之外的位置。")
        label = self.path.stem[:160]
        saved_at = datetime.fromtimestamp(self.previous_ns // 1_000_000_000)
        prefix = f"{label}__{saved_at:%Y-%m-%d_%H-%M-%S}"
        name = directory / f"{prefix}{PROJECT_EXT}"
        os.replace(self.temporary, name)
        self._cleanup.detach()

        pattern = _backup_pattern(label)
        for path in directory.iterdir():
            if path != name and pattern.fullmatch(path.name) and path.is_file() and not path.is_symlink():
                path.unlink()


class StagedProject:
    def __init__(self, path, expected, preserve_previous):
        self.path = Path(os.path.abspath(path))
        self.expected = expected
        self.preserve_previous = preserve_previous
        self.temporary = None
        self.previous = None

    def _stage_previous(self):
        # Preserve a single pre-session version when enabled. A hard link avoids
        # copying its bytes on NTFS; other filesystems can use a one-time file copy.
        handle, name = tempfile.mkstemp(prefix=".udraw-session-", suffix=".tmp", dir=self.path.parent)
        os.close(handle)
        self.previous = ProjectHistory(self.path, Path(name), self.expected[-1])
        self.previous.temporary.unlink()
        try:
            os.link(self.path, self.previous.temporary)
        except OSError:
            shutil.copy2(self.path, self.previous.temporary)

    def prepare(self, snapshot):
        _verify_version(self.path, self.expected)
        fd, name = tempfile.mkstemp(prefix=".udraw-save-", suffix=".tmp", dir=self.path.parent)
        self.temporary = Path(name)
        manifest, images = snapshot
        with os.fdopen(fd, "w+b") as stream:
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", manifest)
                for filename, image in images:
                    buffer = QBuffer()
                    buffer.open(QIODevice.WriteOnly)
                    if not image.save(buffer, "PNG"):
                        raise OSError(f"无法编码图层 {filename}")
                    # The PNG stream has already been compressed.
                    archive.writestr(filename, bytes(buffer.data()), compress_type=zipfile.ZIP_STORED)
            stream.flush()
            os.fsync(stream.fileno())
        if self.preserve_previous and self.expected is not None:
            _verify_version(self.path, self.expected)
            self._stage_previous()

    def commit(self):
        _verify_version(self.path, self.expected)
        replacement = file_version(self.temporary)
        os.replace(self.temporary, self.path)
        self.temporary = None
        history, self.previous = self.previous, None
        return replacement, history

    def discard(self):
        _remove_temporary(self.temporary)
        if self.previous is not None:
            self.previous.discard()


def stage_project(path, snapshot, expected, preserve_previous=False):
    staged = StagedProject(path, expected, preserve_previous)
    try:
        staged.prepare(snapshot)
        return staged
    except BaseException:
        staged.discard()
        raise


def write_project_snapshot(path, snapshot, *, preserve_previous=False):
    staged = stage_project(path, snapshot, file_version(path), preserve_previous)
    try:
        return staged.commit()
    finally:
        staged.discard()
