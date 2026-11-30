# -*- coding: utf-8 -*-
"""U Draw - 主题令牌（取自原版 PhotoCraft "Pro (Dark)" 调色板）"""

import re
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette, QFont
from PySide6.QtWidgets import QLabel


class C:
    """原版 theme.rs -> Tokens::for_kind(Pro) 的 RGB 值"""

    CHROME = "#323232"        # 50,50,50   窗口框架 / 工具栏
    CANVAS = "#282828"        # 40,40,40   画布外围
    DOCK = "#1E1E1E"          # 30,30,30   面板底
    CARD = "#323232"          # 50,50,50   卡片 / 面板
    CARD_BORDER = "#1E1E1E"   # 30,30,30
    FIELD = "#242424"         # 36,36,36   输入框
    FIELD_BORDER = "#4A4A4A"  # 74,74,74
    HOVER = "#424242"         # 66,66,66
    PRESSED = "#4E4E4E"       # 78,78,78
    TEXT = "#DEDEDE"          # 222
    TEXT_DIM = "#B2B2B2"      # 178
    TEXT_FAINT = "#808080"    # 128
    ICON = "#C8C8C8"          # 200
    ACCENT = "#378EF0"        # 55,142,240
    ACCENT_SOFT = "#4E4E4E"
    SEPARATOR = "#1E1E1E"
    TAB_STRIP = "#262626"     # 38,38,38
    ROW_SELECTED = "#525252"  # 82,82,82
    DANGER = "#EC5B62"
    SHADOW = "#141414"

    RADIUS = 4
    RADIUS_SM = 3


def qcolor(name_or_hex, alpha=255):
    if isinstance(name_or_hex, QColor):
        c = QColor(name_or_hex)
    else:
        c = QColor(name_or_hex)
    if alpha != 255:
        c.setAlpha(alpha)
    return c


def hex_str(c: QColor) -> str:
    return "#%02X%02X%02X" % (c.red(), c.green(), c.blue())


def stylesheet():
    return f"""
* {{
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
    font-size: 12px;
    outline: none;
}}
QWidget {{
    color: {C.TEXT};
}}
QMainWindow, QDialog {{ background: {C.DOCK}; }}
QLabel {{ background: transparent; }}

QMenuBar {{
    background: {C.CHROME};
    color: {C.TEXT};
    padding: 1px 4px;
    border-bottom: 1px solid {C.SEPARATOR};
}}
QMenuBar::item {{ background: transparent; padding: 3px 9px; border-radius: 3px; }}
QMenuBar::item:selected {{ background: {C.HOVER}; }}
QMenuBar::item:pressed {{ background: {C.PRESSED}; }}

QMenu {{
    background: {C.CARD};
    border: 1px solid #101010;
    padding: 4px;
    color: {C.TEXT};
}}
QMenu::item {{ padding: 5px 26px 5px 22px; border-radius: 3px; }}
QMenu::item:selected {{ background: {C.ACCENT}; color: #FFFFFF; }}
QMenu::item:disabled {{ color: {C.TEXT_FAINT}; }}
QMenu::separator {{ height: 1px; background: #3C3C3C; margin: 4px 8px; }}
QMenu::indicator {{ width: 12px; height: 12px; margin-left: 5px; }}

QToolTip {{
    background: {C.SHADOW};
    color: {C.TEXT};
    border: 1px solid #3C3C3C;
    padding: 4px 6px;
}}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {C.FIELD};
    border: 1px solid {C.FIELD_BORDER};
    border-radius: {C.RADIUS_SM}px;
    color: {C.TEXT};
    padding: 2px 5px;
    selection-background-color: {C.ACCENT};
    selection-color: #FFFFFF;
    min-height: 18px;
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {C.ACCENT};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    width: 12px; background: transparent; border: none;
}}
QComboBox::drop-down {{ border: none; width: 16px; }}
QComboBox QAbstractItemView {{
    background: {C.CARD};
    border: 1px solid #101010;
    color: {C.TEXT};
    selection-background-color: {C.ACCENT};
    outline: none;
}}

QPushButton {{
    background: {C.FIELD};
    border: 1px solid {C.FIELD_BORDER};
    border-radius: {C.RADIUS_SM}px;
    color: {C.TEXT};
    padding: 4px 10px;
    min-height: 16px;
}}
QPushButton:hover {{ background: {C.HOVER}; }}
QPushButton:pressed {{ background: {C.PRESSED}; }}
QPushButton:disabled {{ color: {C.TEXT_FAINT}; border-color: #3A3A3A; }}
QPushButton#primary {{
    background: {C.ACCENT}; color: #FFFFFF; border: 1px solid #2B7BD8;
}}
QPushButton#primary:hover {{ background: #4A9DF5; }}

QCheckBox {{ background: transparent; spacing: 6px; color: {C.TEXT_DIM}; }}
QCheckBox::indicator {{
    width: 13px; height: 13px;
    border: 1px solid {C.FIELD_BORDER};
    background: {C.FIELD};
    border-radius: 2px;
}}
QCheckBox::indicator:checked {{
    background: {C.ACCENT};
    border-color: {C.ACCENT};
}}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{
    background: #555555; border-radius: 5px; min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{ background: #6E6E6E; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{
    background: #555555; border-radius: 5px; min-width: 24px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QScrollArea {{ border: none; background: transparent; }}

QStatusBar {{
    background: {C.CHROME};
    border-top: 1px solid {C.SEPARATOR};
    color: {C.TEXT_DIM};
}}
QStatusBar::item {{ border: none; }}

QSplitter::handle {{ background: {C.SEPARATOR}; }}

QLabel#panelTitle {{
    color: {C.TEXT_DIM};
    font-size: 11px;
    letter-spacing: 0.6px;
}}
QLabel#hint {{ color: {C.TEXT_FAINT}; font-size: 11px; }}
"""


_DARK = {name: value for name, value in vars(C).items() if isinstance(value, str) and value.startswith("#")}
_LIGHT = {
    "CHROME": "#f0f2f5", "CANVAS": "#e4e8ee", "DOCK": "#fcfcfd",
    "CARD": "#f3f5f8", "CARD_BORDER": "#d6dce4", "FIELD": "#ffffff",
    "FIELD_BORDER": "#bcc5d1", "HOVER": "#e1e8f2", "PRESSED": "#cfdded",
    "TEXT": "#252e39", "TEXT_DIM": "#465364", "TEXT_FAINT": "#596677",
    "ICON": "#3a4a5f", "ACCENT": "#2168bd", "ACCENT_SOFT": "#dae8f9",
    "SEPARATOR": "#d5dce5", "TAB_STRIP": "#e8edf3", "ROW_SELECTED": "#d8e7f9",
    "DANGER": "#bb3c4b", "SHADOW": "#cad2de",
}
_mode = "dark"
_NEUTRAL = {
    "101010": "aab5c3", "151515": "c3cbd6", "1a1a1a": "cfd7e2",
    "1d1d1d": "ecf0f5", "1e1e1e": "dbe2eb", "202020": "e0e6ed",
    "222222": "e8edf3", "242424": "e8edf3", "252525": "e5eaf1",
    "262626": "e7ebf1", "282828": "e4e8ee", "2a2a2a": "e7edf3",
    "2b2b2b": "f0f3f7", "303030": "e9edf3", "323232": "eef1f6",
    "333333": "e9edf3", "363636": "e1e6ee", "3a3a3a": "c9d2dd",
    "3c3c3c": "d1dae6", "404040": "c5cfdb", "424242": "d8e2ef",
    "444444": "c8d2df", "4a4a4a": "bdc8d5", "4e4e4e": "bbcbe0",
    "505050": "aab9cc", "555555": "a3afbf", "5a5a5a": "9ba9bb",
    "606060": "96a4b7", "666666": "8494ab", "6b6b6b": "7d91ac",
    "6e6e6e": "8293aa",
}
_NEUTRAL_COLOR = re.compile(r"#([a-fA-F0-9]{6})(?![a-fA-F0-9])")


def mode():
    return _mode


def chroma(css):
    if _mode == "dark":
        return css
    return _NEUTRAL_COLOR.sub(lambda match: "#" + _NEUTRAL.get(match[1].lower(), match[1]), css)


def bind_style(widget, factory, recolor=True):
    """Keep this widget's style tied to the active palette, including custom UI rules."""
    widget._theme_style = factory, recolor
    css = factory()
    if "{" not in css:
        has_background = re.search(r"(?:^|;)\s*background(?:-color)?\s*:", css) is not None
        if isinstance(widget, QLabel) and not has_background:
            css = css.rstrip().rstrip(";") + "; background: transparent;"
        elif has_background:
            # Declaration-only widget styles also match every descendant in Qt.
            # Scope them to the owner so labels inherit the surface underneath.
            scope = widget.property("udrawStyleScope")
            if scope is None:
                scope = f"w{id(widget):x}"
                widget.setProperty("udrawStyleScope", scope)
            css = f'*[udrawStyleScope="{scope}"] {{ {css} }}'
    widget.setStyleSheet(chroma(css) if recolor else css)


def bind_surface(widget, color, border=""):
    """Paint the whole container before its transparent controls."""
    widget.setAttribute(Qt.WA_StyledBackground)
    bind_style(widget, lambda: f"background: {getattr(C, color)}; {border}")


def title_bar(window):
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = int(window.winId())
        value = ctypes.c_int(int(_mode == "dark"))
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
    except (AttributeError, OSError):
        pass


def apply_theme(app, name=None):
    global _mode
    if name is not None:
        _mode = name if name in ("dark", "light") else "dark"
    for key, value in (_DARK if _mode == "dark" else _LIGHT).items():
        setattr(C, key, value)
    if not getattr(app, "_udraw_theme_ready", False):
        app.setStyle("Fusion")
        f = QFont("Microsoft YaHei UI", 9)
        f.setStyleStrategy(QFont.PreferAntialias)
        app.setFont(f)
        app._udraw_theme_ready = True
    pal = QPalette()
    for role, value in (
            (QPalette.Window, C.DOCK), (QPalette.WindowText, C.TEXT),
            (QPalette.Base, C.FIELD), (QPalette.AlternateBase, C.CARD),
            (QPalette.Text, C.TEXT), (QPalette.Button, C.CARD),
            (QPalette.ButtonText, C.TEXT), (QPalette.Highlight, C.ACCENT),
            (QPalette.HighlightedText, "#FFFFFF"),
            (QPalette.ToolTipBase, "#101010" if _mode == "dark" else "#f4f7fc"),
            (QPalette.ToolTipText, C.TEXT), (QPalette.Link, C.ACCENT)):
        pal.setColor(role, QColor(value))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(C.TEXT_FAINT))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(C.TEXT_FAINT))
    app.setPalette(pal)
    app.setStyleSheet(chroma(stylesheet()))
    for widget in app.allWidgets():
        rule = getattr(widget, "_theme_style", None)
        if rule is not None:
            bind_style(widget, *rule)
        widget.update()
    for window in app.topLevelWidgets():
        if window.isVisible() and window.windowType() in (Qt.Window, Qt.Dialog):
            title_bar(window)
