# -*- coding: utf-8 -*-
"""Lightweight welcome window. The editor and its document load on demand."""
import os
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

import dialogs
import theme
from icons import icon as draw_icon
from preferences import APP_NAME, APP_VERSION, Preferences, recent_projects, remember_project
from project_format import LEGACY_ANIMATION_NOTICE, PROJECT_FILTER, PROJECT_SUFFIXES
from settings_dialog import SettingsDialog
_IMAGE_FILTER = "图片 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.gif)"


class WelcomeIllustration(QWidget):
    def __init__(self):
        super().__init__()
        self.art = QPixmap(str(Path(__file__).resolve().parent / "assets" / "udraw-welcome.jpg"))
        self.setMinimumWidth(230)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        frame = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(frame, 15, 15)
        painter.setClipPath(clip)
        if self.art.isNull():
            painter.fillRect(frame, QColor(theme.C.CARD))
            return
        # Crop the source rectangle around the center so the artwork fills the panel.
        scale = max(frame.width() / self.art.width(), frame.height() / self.art.height())
        width, height = frame.width() / scale, frame.height() / scale
        source = QRectF((self.art.width() - width) / 2, (self.art.height() - height) / 2,
                        width, height)
        painter.drawPixmap(frame, self.art, source)


def _action_style():
    c = theme.C
    return f"""
        QPushButton {{
            background: {c.FIELD}; color: {c.TEXT}; border: 1px solid {c.FIELD_BORDER};
            border-radius: 8px; padding: 0 13px; min-height: 38px;
            text-align: left; font-size: 13px;
        }}
        QPushButton:hover {{ background: {c.HOVER}; }}
        QPushButton:pressed {{ background: {c.PRESSED}; }}
        QPushButton:focus {{ border-color: {c.ACCENT}; }}
        QPushButton#welcomeNew {{
            background: #2456cb; border-color: #2456cb; color: white;
            min-height: 46px; font-size: 14px; font-weight: bold;
        }}
        QPushButton#welcomeNew:hover {{ background: #2a5fd8; }}
        QPushButton#welcomeNew:pressed {{ background: #1b44aa; }}
        QPushButton#welcomeNew:focus {{ border-color: #8ab4ff; }}
    """


class RecentProjectButton(QPushButton):
    def __init__(self, filename):
        super().__init__()
        self.title = Path(filename).name
        self.setAccessibleName(self.title)
        self.setToolTip(filename)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(14, 14))
        theme.bind_style(self, self._style, recolor=False)

    def _style(self):
        c = theme.C
        self.setIcon(draw_icon("layers", c.TEXT_DIM, 14))
        return f"""
            QPushButton {{ border: 1px solid transparent; border-radius: 6px;
                color: {c.TEXT}; background: transparent; padding: 0 8px;
                min-height: 32px; text-align: left; }}
            QPushButton:hover {{ background: {c.HOVER}; }}
            QPushButton:pressed {{ background: {c.PRESSED}; }}
            QPushButton:focus {{ border-color: {c.ACCENT}; }}
        """

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.title, Qt.ElideMiddle, self.width() - 41))


class StartWindow(QWidget):
    def __init__(self, icon):
        super().__init__()
        self.editor = None
        self.preferences = Preferences()
        self.setWindowTitle(f"{APP_NAME}  v{APP_VERSION}")
        self.setWindowIcon(icon)
        self.setAcceptDrops(True)
        self.setObjectName("welcomeWindow")
        self.setMinimumSize(700, 500)
        self.resize(950, 575)
        theme.bind_style(self, lambda: f"QWidget#welcomeWindow {{ background: {theme.C.DOCK}; }}",
                         recolor=False)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        header = QWidget()
        header.setObjectName("welcomeHeader")
        theme.bind_style(header, lambda: f"""
            QWidget#welcomeHeader {{ background: {theme.C.CANVAS};
                border-bottom: 1px solid {theme.C.FIELD_BORDER}; }}
        """, recolor=False)
        bar = QHBoxLayout(header)
        bar.setContentsMargins(24, 4, 24, 4)
        self.edit_menu = QMenu("编辑", header)
        self.edit_menu.addAction("设置…", self.show_settings)
        edit_button = QToolButton()
        edit_button.setText("编辑")
        edit_button.setMenu(self.edit_menu)
        edit_button.setPopupMode(QToolButton.InstantPopup)
        edit_button.setCursor(Qt.PointingHandCursor)
        edit_button.setMinimumSize(58, 30)
        theme.bind_style(edit_button, lambda: f"""
            QToolButton {{ border: 1px solid transparent; border-radius: 6px;
                color: {theme.C.TEXT}; padding-right: 11px; }}
            QToolButton::menu-indicator {{ subcontrol-origin: padding;
                subcontrol-position: right center; right: 5px; }}
            QToolButton:hover, QToolButton:pressed {{ background: {theme.C.HOVER}; }}
            QToolButton:focus {{ border-color: {theme.C.ACCENT}; }}
        """, recolor=False)
        bar.addWidget(edit_button)
        bar.addStretch()
        version = QLabel(f"v{APP_VERSION}")
        theme.bind_style(version, lambda: f"color: {theme.C.TEXT_DIM}; font-size: 11px;",
                         recolor=False)
        bar.addWidget(version)
        root.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(34, 24, 24, 24)
        body.setSpacing(30)
        content = QVBoxLayout()
        content.setSpacing(0)
        content.addStretch(2)
        identity = QHBoxLayout()
        identity.setSpacing(13)
        logo = QLabel()
        logo.setPixmap(icon.pixmap(QSize(46, 46), self.devicePixelRatioF()))
        identity.addWidget(logo)
        title = QLabel(APP_NAME)
        theme.bind_style(title, lambda: f"color: {theme.C.TEXT}; font-family: 'Segoe UI'; "
                                         "font-size: 43px; font-weight: 700;", recolor=False)
        identity.addWidget(title)
        identity.addStretch()
        content.addLayout(identity)
        content.addSpacing(20)

        self.buttons = {}
        actions = QHBoxLayout()
        actions.setSpacing(8)
        for name, glyph, method in (
                ("新建画布", "plus", self.new_document),
                ("打开项目", "layers", self.pick_project),
                ("打开图片", "image", self.pick_image)):
            primary = name == "新建画布"
            button = QPushButton(name)
            button.setCursor(Qt.PointingHandCursor)
            button.setIconSize(QSize(18, 18))
            if primary:
                button.setObjectName("welcomeNew")
            theme.bind_style(button, lambda button=button, glyph=glyph, primary=primary:
                             self._style_action(button, glyph, primary), recolor=False)
            button.clicked.connect(method)
            self.buttons[name] = button
            if primary:
                content.addWidget(button)
                content.addSpacing(8)
            else:
                actions.addWidget(button, 1)
        content.addLayout(actions)
        content.addSpacing(24)

        recent_title = QLabel("最近项目")
        theme.bind_style(recent_title, lambda: f"color: {theme.C.TEXT}; "
                                              "font-size: 14px; font-weight: bold;", recolor=False)
        recent_header = QHBoxLayout()
        recent_header.addWidget(recent_title)
        recent_header.addStretch()
        self.recovery_button = QToolButton()
        self.recovery_button.setText("恢复画布")
        self.recovery_menu = QMenu(self.recovery_button)
        self.recovery_button.setMenu(self.recovery_menu)
        self.recovery_button.setPopupMode(QToolButton.InstantPopup)
        recent_header.addWidget(self.recovery_button)
        content.addLayout(recent_header)
        content.addSpacing(9)
        recent_card = QWidget()
        recent_card.setObjectName("welcomeRecent")
        theme.bind_style(recent_card, lambda: f"""
            QWidget#welcomeRecent {{ background: {theme.C.CANVAS};
                border: 1px solid {theme.C.FIELD_BORDER}; border-radius: 8px; }}
        """, recolor=False)
        self.recent_rows = QVBoxLayout(recent_card)
        self.recent_rows.setContentsMargins(5, 5, 5, 5)
        self.recent_rows.setSpacing(0)
        content.addWidget(recent_card)
        content.addStretch(3)

        body.addLayout(content, 5)
        self.illustration = WelcomeIllustration()
        body.addWidget(self.illustration, 6)
        root.addLayout(body, 1)
        self._refresh_recents()
        self._refresh_hints()
        self.buttons["新建画布"].setFocus(Qt.OtherFocusReason)

    @staticmethod
    def _style_action(button, glyph, primary):
        color = "#ffffff" if primary else theme.C.TEXT_DIM
        button.setIcon(draw_icon(glyph, color, 18))
        return _action_style()

    def _refresh_recents(self):
        from autosave import recovery_files

        recovered = recovery_files()
        self.recovery_menu.clear()
        self.recovery_button.setVisible(bool(recovered))
        for path, title, stamp in recovered:
            label = title.replace("&", "&&")
            self.recovery_menu.addAction(
                f"{label}（{stamp}）", lambda checked=False, p=path, t=title: self._recover(p, t))
        while self.recent_rows.count():
            item = self.recent_rows.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        paths = recent_projects(self.preferences.store)
        for filename in paths:
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            button = RecentProjectButton(filename)
            button.clicked.connect(lambda checked=False, filename=filename: self._open_recent(filename))
            layout.addWidget(button, 1)
            locate = QToolButton(row)
            locate.setFixedSize(32, 32)
            locate.setIconSize(QSize(17, 17))
            locate.setAccessibleName(f"在文件夹中显示 {Path(filename).name}")
            locate.setToolTip(f"在文件夹中显示\n{filename}")
            locate.setCursor(Qt.PointingHandCursor)
            theme.bind_style(locate, lambda locate=locate: self._style_locate(locate),
                             recolor=False)
            locate.clicked.connect(lambda checked=False, filename=filename: self._locate_recent(filename))
            layout.addWidget(locate)
            self.recent_rows.addWidget(row)
        if paths:
            self.recent_rows.addStretch()
        else:
            empty = QLabel("打开或保存的项目会显示在这里")
            empty.setMinimumHeight(80)
            empty.setAlignment(Qt.AlignCenter)
            theme.bind_style(empty, lambda: f"color: {theme.C.TEXT_DIM}; font-size: 12px;",
                             recolor=False)
            self.recent_rows.addWidget(empty, 1)

    def _recover(self, path, title):
        from autosave import load_recovery

        try:
            doc = load_recovery(path, title)
        except Exception as error:
            dialogs.tell(self, "恢复失败", f"无法读取自动保存的副本：\n{error}", kind="warning")
            self._refresh_recents()
            return
        editor = self.show_editor(doc)
        if getattr(doc, "legacy_animation_source", None):
            editor.hint.setText(LEGACY_ANIMATION_NOTICE)
            dialogs.tell(editor, "恢复说明", LEGACY_ANIMATION_NOTICE)

    def _open_recent(self, filename):
        if not self.open_project_file(filename):
            self._refresh_recents()

    @staticmethod
    def _style_locate(button):
        c = theme.C
        button.setIcon(draw_icon("folder", c.TEXT_DIM, 17))
        return f"""QToolButton {{ background: transparent; border: 1px solid transparent;
            border-radius: 6px; }}
            QToolButton:hover {{ background: {c.HOVER}; }}
            QToolButton:focus {{ border-color: {c.ACCENT}; }}
        """

    def _locate_recent(self, filename):
        path = Path(filename)
        try:
            if sys.platform == "win32" and path.is_file():
                explorer = QProcess()
                explorer.setProgram(str(Path(os.environ["WINDIR"]) / "explorer.exe"))
                explorer.setNativeArguments(f'/select,"{path}"')
                if explorer.startDetached():
                    return
            if path.parent.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
                return
        except (OSError, KeyError):
            pass
        dialogs.tell(self, "无法定位项目", f"无法打开此项目的文件夹。\n{path}", kind="warning")

    def _refresh_hints(self):
        for name, button in self.buttons.items():
            button.setToolTip(self.preferences.keys.hint(name, name))

    def show_settings(self):
        prefs = Preferences()
        dialog = SettingsDialog(prefs, self)
        if dialog.exec() == QDialog.Accepted:
            prefs.save()
            self.preferences = prefs
            if theme.mode() != prefs.appearance:
                theme.apply_theme(QApplication.instance(), prefs.appearance)
            self._refresh_hints()
        dialog.deleteLater()

    def new_document(self):
        from main_window import MainWindow, NewDocDialog
        dialog = NewDocDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        w, h, bg, title, pixel_art = dialog.values()
        try:
            doc = MainWindow.make_blank_doc(w, h, bg, pixel_art=pixel_art)
        except MemoryError:
            dialogs.tell(self, "无法创建画布", f"当前可用内存不足以创建 {w} × {h} 的画布。")
            return
        doc.title = title
        self.show_editor(doc)

    def pick_project(self):
        filename, _ = QFileDialog.getOpenFileName(self, "打开项目", "", PROJECT_FILTER)
        if filename:
            self.open_project_file(filename)

    def open_project_file(self, filename):
        if self.editor is not None:
            return self.editor.open_project_file(filename)
        from psd_import import open_project_file
        try:
            doc, notice = open_project_file(filename)
        except Exception as error:
            dialogs.tell(self, "打开失败", f"无法读取项目：\n{error}", kind="warning")
            return False
        remember_project(filename, self.preferences.store)
        editor = self.show_editor(doc)
        if notice:
            editor.hint.setText(notice)
            dialogs.tell(editor, "导入说明", notice)
        return True

    def pick_image(self):
        filename, _ = QFileDialog.getOpenFileName(self, "打开图片", "", _IMAGE_FILTER)
        if not filename:
            return
        from core import open_image_as_document
        doc = open_image_as_document(filename)
        if doc is None:
            dialogs.tell(self, "打开失败", "无法读取这张图片。", kind="warning")
            return
        self.show_editor(doc)

    def show_editor(self, doc):
        from main_window import MainWindow
        editor = MainWindow(initial_doc=doc, return_to_start=self.return_to_start,
                            editor_handoff=self._track_editor)
        editor.setWindowIcon(self.windowIcon())
        self._track_editor(editor)
        editor.show()
        theme.title_bar(editor)
        self.hide()
        return editor

    def _track_editor(self, editor):
        self.editor = editor
        editor.setAttribute(Qt.WA_DeleteOnClose, True)
        editor.destroyed.connect(lambda _=None, window=editor: self._editor_destroyed(window))

    def _editor_destroyed(self, window):
        if self.editor is window:
            self.editor = None

    def return_to_start(self):
        self.editor = None
        self.preferences = Preferences()
        self._refresh_hints()
        self._refresh_recents()
        self.show()
        theme.title_bar(self)
        self.activateWindow()

    def open_demo(self):
        from main_window import DEFAULT_H, DEFAULT_W, MainWindow
        return self.show_editor(MainWindow.make_blank_doc(DEFAULT_W, DEFAULT_H, QColor("white")))

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in PROJECT_SUFFIXES
               for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path and Path(path).suffix.lower() in PROJECT_SUFFIXES:
                self.open_project_file(path)
        event.acceptProposedAction()

    def keyPressEvent(self, event):
        name = self.preferences.keys.command(event)
        if name in self.buttons:
            self.buttons[name].click()
            event.accept()
        elif name == "退出":
            self.close()
            event.accept()
        else:
            super().keyPressEvent(event)
