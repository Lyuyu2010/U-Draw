"""Dock widgets for the drawing workspace."""
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDockWidget, QHBoxLayout, QLabel, QMenu, QSizePolicy, QWidget

from theme import C, bind_style


def install_stamp(directory):
    """An Inno Setup install starts a new workspace session for this user."""
    try:
        return (Path(directory) / "workspace-install.stamp").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


class WorkspaceDock(QDockWidget):
    layoutEdited = Signal()

    def __init__(self, key, label, widget, editor, *, short_label=None, section=None):
        super().__init__(label, editor)
        self.setObjectName("workspace_" + key)
        self.setWidget(widget)
        self.setAllowedAreas(Qt.AllDockWidgetAreas)
        if section is None:
            title = QWidget(self)
            title.setFixedHeight(22)
            row = QHBoxLayout(title)
            row.setContentsMargins(7, 0, 3, 0)
            caption = QLabel(short_label or label)
            caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            row.addWidget(caption)
        else:
            title = section.head_layout.parentWidget()
            section._outer.removeWidget(title)
            section.external_header = True
            caption = section.title_label
        title.setObjectName("workspaceDockTitle")
        title.setToolTip("拖动标题停靠或浮动 · 双击切换 · 右键查看操作")
        title.setContextMenuPolicy(Qt.CustomContextMenu)
        title.customContextMenuRequested.connect(self._title_menu)
        caption.setAttribute(Qt.WA_TransparentForMouseEvents)
        bind_style(title, lambda: (
            f"QWidget#workspaceDockTitle {{ background: {C.TAB_STRIP}; border-bottom: 1px solid {C.SEPARATOR}; }}"
            f"QWidget#workspaceDockTitle:hover {{ background: {C.HOVER}; }}"
            f"QLabel {{ color: {C.TEXT_DIM}; font-size: 11px; }}"), recolor=False)
        self.setTitleBarWidget(title)
        title.show()
        self.topLevelChanged.connect(self._floating_changed)
        self.dockLocationChanged.connect(self.layoutEdited)
        self.visibilityChanged.connect(self.layoutEdited)
        self.toggleViewAction().triggered.connect(self._reveal)

    def _reveal(self, checked):
        if checked:
            self.ensure_on_screen()
            self.raise_()

    def _title_menu(self, pos):
        menu = QMenu(self)
        menu.addAction("重新停靠" if self.isFloating() else "浮动窗口",
                       lambda: self.setFloating(not self.isFloating()))
        menu.addAction("隐藏面板", self.hide)
        menu.exec(self.titleBarWidget().mapToGlobal(pos))

    def _floating_changed(self, floating):
        if floating:
            self.ensure_on_screen()
        self.layoutEdited.emit()

    def ensure_on_screen(self):
        if not self.isFloating():
            return
        frame = self.frameGeometry()
        grip = QRect(frame.topLeft(), frame.size()).adjusted(0, 0, 0, -max(0, frame.height() - 25))
        if any(grip.intersected(screen.availableGeometry()).width() >= 35
               for screen in QGuiApplication.screens()):
            return
        available = self.parentWidget().screen().availableGeometry()
        self.move(available.topLeft() + QPoint(28, 40))

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Move, QEvent.Resize):
            self.layoutEdited.emit()
        return result
