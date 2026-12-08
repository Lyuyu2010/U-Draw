# -*- coding: utf-8 -*-
"""Appearance, tool ordering and rebindable keyboard commands."""
import json
import os

from PySide6.QtCore import QSettings, Qt
from canvas_refresh import REFRESH_MODES
from tablet_profile import TabletProfile
from color_picker import PICKER_STYLES
from PySide6.QtGui import QKeySequence

APP_NAME = "U Draw"
APP_VERSION = "3.6.2"
DEFAULT_UNDO_LIMIT = 60
MAX_UNDO_LIMIT = 500
DEFAULT_AUTOSAVE_MINUTES = 5
MAX_AUTOSAVE_MINUTES = 120
TOOLS = (
    ("move", "移动图层"), ("brush", "画笔"), ("eraser", "橡皮"),
    ("smudge", "修整（涂抹／锐化／液化）"), ("bucket", "填充"), ("eyedropper", "吸管"),
    ("select", "选区"), ("shape", "形状"), ("text", "文字"), ("hand", "抓手"),
)
TOOL_ORDER = tuple(key for key, _ in TOOLS)
COMMANDS = {
    "新建画布": ("Ctrl+N",), "打开项目": ("Ctrl+O",),
    "打开图片": ("Ctrl+Shift+O",), "保存": ("Ctrl+S",),
    "另存为": ("Ctrl+Shift+S",), "导出图片": ("Ctrl+Alt+S",),
    "关闭文档": ("Ctrl+W",), "退出": ("Ctrl+Q",),
    "撤销": ("Ctrl+Z",), "重做": ("Ctrl+Y", "Ctrl+Shift+Z"),
    "剪切": ("Ctrl+X",), "复制": ("Ctrl+C",), "粘贴": ("Ctrl+V",),
    "移到新层": ("Ctrl+Shift+J",), "自由变换": ("Ctrl+T",),
    "全选": ("Ctrl+Alt+A",), "全选图层": ("Ctrl+A",), "取消选择": ("Ctrl+D",),
    "反选": ("Ctrl+Shift+I",), "清除内容": ("Shift+Backspace", "Shift+Del"),
    "用前景色填充": ("Ctrl+Backspace",), "删除": ("Del", "Backspace"),
    "新建图层": ("Ctrl+Shift+N",), "复制图层": ("Ctrl+J",),
    "合并图层": ("Ctrl+E",), "上移图层": ("Ctrl+]",), "下移图层": ("Ctrl+[",),
    "新建组": ("Ctrl+G",), "解散组": ("Ctrl+Shift+G",),
    "适应窗口": ("Ctrl+0",), "实际像素": ("Ctrl+1",),
    "放大": ("Ctrl+=",), "缩小": ("Ctrl+-",),
    "画布逆时针旋转": ("Alt+Left",), "画布顺时针旋转": ("Alt+Right",),
    "重置画布旋转": ("Alt+0",), "洋葱皮": ("Ctrl+Shift+K",),
    "参考图窗口": ("Ctrl+Shift+R",),
    "移动图层": ("V",), "画笔": ("B",), "橡皮": ("E",), "涂抹": ("S",),
    "锐化": ("Shift+S",), "液化": ("Shift+L",),
    "填充": ("G",), "吸管": ("I",), "矩形选框": ("M",),
    "椭圆选框": ("Shift+M",), "套索": ("L",), "矩形工具": ("U",),
    "选区画笔": ("Shift+B",),
    "切换形状": ("Shift+U",), "文字": ("T",), "抓手": ("H",),
    "临时抓手": ("Space",), "缩小笔径": ("[",), "放大笔径": ("]",),
    "交换前景和背景色": ("X",), "压感控制大小": ("Shift+P",),
    "压感控制浓淡": ("Shift+O",),
}
PORTABLE = QKeySequence.PortableText
NATIVE = QKeySequence.NativeText
RESERVED = {Qt.Key_Escape.value, Qt.Key_Enter.value, Qt.Key_Return.value,
            Qt.Key_Tab.value, Qt.Key_Backtab.value}


def settings():
    return QSettings("PhotoCraftDraw", "PhotoCraftDraw")


def _read_json(store, key, default):
    try:
        return json.loads(store.value(key, "", type=str))
    except (TypeError, ValueError):
        return default


_RECENT_PROJECTS = "files/recent_projects"
_RECENT_PROJECT_LIMIT = 4


def recent_projects(store):
    paths = store.value(_RECENT_PROJECTS, [], type=list)
    available = [path for path in paths if isinstance(path, str) and os.path.isfile(path)]
    return available[:_RECENT_PROJECT_LIMIT]


def remember_project(path, store):
    path = os.path.abspath(path)
    key = os.path.normcase(path)
    paths = [existing for existing in recent_projects(store) if os.path.normcase(existing) != key]
    store.setValue(_RECENT_PROJECTS, ([path] + paths)[:_RECENT_PROJECT_LIMIT])


def tool_order(values):
    order = []
    for key in values if isinstance(values, (tuple, list)) else ():
        if key in TOOL_ORDER and key not in order:
            order.append(key)
    return order + [key for key in TOOL_ORDER if key not in order]


def portable_key(value):
    seq = QKeySequence.fromString(value, PORTABLE)
    if seq.count() != 1 or not seq[0].key().value or seq[0].key().value in RESERVED:
        return ""
    if seq[0].key() in (Qt.Key_unknown, Qt.Key_Shift, Qt.Key_Control, Qt.Key_Meta, Qt.Key_Alt):
        return ""
    return seq.toString(PORTABLE)


def event_key(event):
    combo = event.keyCombination()
    mods = combo.keyboardModifiers() & ~Qt.KeypadModifier
    return combo.key().value | mods.value


class ShortcutMap:
    def __init__(self, overrides=None):
        overrides = overrides if isinstance(overrides, dict) else {}
        self.values = {}
        self.by_key = {}
        for command, defaults in COMMANDS.items():
            raw = overrides.get(command, defaults)
            raw = raw if isinstance(raw, (list, tuple)) else defaults
            keys = tuple(dict.fromkeys(portable_key(key) for key in raw if isinstance(key, str)))
            self.values[command] = tuple(key for key in keys if key)
            for value in self.values[command]:
                self.by_key[QKeySequence.fromString(value, PORTABLE)[0].toCombined()] = command

    def command(self, event):
        return self.by_key.get(event_key(event))

    def label(self, command):
        return " / ".join(QKeySequence.fromString(k, PORTABLE).toString(NATIVE)
                          for k in self.values.get(command, ()))

    def hint(self, message, command):
        label = self.label(command)
        return f"{message}（{label}）" if label else message


def _read_number(store, key, default, maximum, minimum=1):
    try:
        return max(minimum, min(maximum, store.value(key, default, type=int)))
    except (TypeError, ValueError, OverflowError):
        return default


class Preferences:
    def __init__(self, store=None):
        self.store = settings() if store is None else store
        self.tablet = TabletProfile.from_data(_read_json(self.store, "tablet/profile", {}))
        self.gpu_canvas = self.store.value("ui/gpu_canvas", True, type=bool)
        self.canvas_refresh = self.store.value("ui/canvas_refresh", "auto", type=str)
        if self.canvas_refresh not in REFRESH_MODES:
            self.canvas_refresh = "auto"
        self.autosave_enabled = self.store.value("files/project_autosave", False, type=bool)
        self.autosave_minutes = _read_number(self.store, "files/autosave_minutes",
                                             DEFAULT_AUTOSAVE_MINUTES, MAX_AUTOSAVE_MINUTES)
        legacy_backups = _read_number(self.store, "files/project_backups", 0, 1, minimum=0)
        self.project_history_enabled = self.store.value(
            "files/project_history_enabled", bool(legacy_backups), type=bool)
        self.undo_limit = _read_number(self.store, "edit/undo_limit", DEFAULT_UNDO_LIMIT, MAX_UNDO_LIMIT)
        self.appearance = self.store.value("ui/theme", "dark", type=str)
        self.color_picker = self.store.value("ui/color_picker", "square", type=str)
        if self.color_picker not in PICKER_STYLES:
            self.color_picker = "square"
        if self.appearance not in ("dark", "light"):
            self.appearance = "dark"
        self.order = tool_order(_read_json(self.store, "ui/tool_order", []))
        self.keys = ShortcutMap(_read_json(self.store, "ui/shortcuts", {}))

    def save(self):
        self.store.setValue("tablet/profile", json.dumps(self.tablet.as_dict()))
        self.store.setValue("ui/theme", self.appearance)
        self.store.setValue("ui/color_picker", self.color_picker)
        self.store.setValue("ui/gpu_canvas", self.gpu_canvas)
        self.store.setValue("ui/canvas_refresh", self.canvas_refresh)
        self.store.setValue("files/project_autosave", self.autosave_enabled)
        self.store.setValue("files/project_history_enabled", self.project_history_enabled)
        self.store.setValue("files/autosave_minutes", self.autosave_minutes)
        self.store.setValue("edit/undo_limit", self.undo_limit)
        self.store.setValue("ui/tool_order", json.dumps(self.order))
        overrides = {name: keys for name, keys in self.keys.values.items() if keys != COMMANDS[name]}
        self.store.setValue("ui/shortcuts", json.dumps(overrides, ensure_ascii=False))
        self.store.sync()
