# -*- coding: utf-8 -*-
"""Settings shared by the start screen and the editor."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QHeaderView, QKeySequenceEdit,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from theme import C, bind_style, title_bar
from canvas_refresh import (DisplayRefresh, FIXED_REFRESH_RATES, effective_refresh_rate,
                            supported_refresh_rates)
from color_picker import PICKER_STYLES
from preferences import (COMMANDS, MAX_AUTOSAVE_MINUTES, MAX_UNDO_LIMIT,
                         NATIVE, PORTABLE,
                         TOOLS, TOOL_ORDER, ShortcutMap, portable_key)


class SettingsDialog(QDialog):
    def __init__(self, prefs, parent=None, page=0):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(620, 510)
        self.prefs = prefs
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(self._appearance(), "外观")
        tabs.addTab(self._tools(), "工具栏")
        tabs.addTab(self._shortcuts(), "快捷键")
        tabs.addTab(self._saving(), "保存")
        tabs.addTab(self._undo(), "撤销")
        tabs.addTab(self._performance(), "性能")
        tabs.setCurrentIndex(page)
        root.addWidget(tabs)
        self.error = QLabel()
        self.error.setWordWrap(True)
        bind_style(self.error, lambda: f"color: {C.DANGER};")
        self.error.hide()
        root.addWidget(self.error)
        buttons = QDialogButtonBox()
        save = buttons.addButton("确定", QDialogButtonBox.AcceptRole)
        save.setObjectName("primary")
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        for button in (save, cancel):
            button.setFixedSize(82, 28)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def showEvent(self, event):
        super().showEvent(event)
        title_bar(self)
        self._display_refresh.bind(self.windowHandle())

    def _appearance(self):
        page = QWidget()
        form = QFormLayout(page)
        self.theme = QComboBox()
        self.theme.addItem("深色", "dark")
        self.theme.addItem("浅色", "light")
        self.theme.setCurrentIndex(self.theme.findData(self.prefs.appearance))
        form.addRow("界面主题", self.theme)
        self.picker = QComboBox()
        for key, label in PICKER_STYLES.items():
            self.picker.addItem(label, key)
        self.picker.setCurrentIndex(self.picker.findData(self.prefs.color_picker))
        form.addRow("取色板样式", self.picker)
        return page

    def _performance(self):
        page = QWidget()
        form = QFormLayout(page)
        self.gpu = QComboBox()
        self.gpu.addItem("自动（支持时使用 GPU）", True)
        self.gpu.addItem("CPU", False)
        self.gpu.setCurrentIndex(self.gpu.findData(self.prefs.gpu_canvas))
        form.addRow("画布显示", self.gpu)
        note = QLabel("更改画布显示方式需重启 U Draw。")
        form.addRow(note)

        self.refresh = QComboBox()
        self.refresh.addItem("自动（推荐）", "auto")
        self.refresh.addItem("垂直同步", "vsync")
        for rate in FIXED_REFRESH_RATES:
            self.refresh.addItem(f"{rate} Hz", str(rate))
        self.refresh.setCurrentIndex(self.refresh.findData(self.prefs.canvas_refresh))
        form.addRow("画布刷新率", self.refresh)
        bind_style(self.refresh.view(), lambda: f"QAbstractItemView::item:disabled {{ color: {C.TEXT_FAINT}; }}")
        self.refresh_screen = QLabel()
        form.addRow("当前屏幕", self.refresh_screen)
        self.refresh_note = QLabel()
        self.refresh_note.setWordWrap(True)
        form.addRow(self.refresh_note)
        self._display_refresh = DisplayRefresh(self)
        self._display_refresh.changed.connect(self._update_refresh_choices)
        self.refresh.currentIndexChanged.connect(self._update_refresh_choices)
        self._update_refresh_choices()

        editor = self.parentWidget()
        canvas = getattr(editor, "canvas", None)
        if canvas is not None:
            backend, device = canvas.rendering_backend()
            form.addRow("当前渲染", QLabel(device or backend))
            from render_workers import available_workers
            form.addRow("大区域合成线程", QLabel(str(available_workers())))
        return page

    def _update_refresh_choices(self):
        hz = self._display_refresh.rate
        detected = self._display_refresh.detected_rate
        self.refresh_screen.setText(f"{hz:.2f}".rstrip("0").rstrip(".") + " Hz"
                                    if detected is not None else "未检测到，按 60 Hz 处理")
        possible = supported_refresh_rates(hz)
        for rate in FIXED_REFRESH_RATES:
            item = self.refresh.model().item(self.refresh.findData(str(rate)))
            item.setEnabled(rate in possible)
            item.setData(None if rate in possible else QBrush(QColor(C.TEXT_FAINT)), Qt.ForegroundRole)
            item.setToolTip("" if rate in possible else "高于当前屏幕的刷新率")
        mode = self.refresh.currentData()
        if mode == "auto":
            fixed = f"固定档推荐 {possible[-1]} Hz。" if possible else ""
            note = "自动跟随当前屏幕，切换屏幕后随即调整。" + fixed
        elif mode == "vsync":
            note = "使用 GPU 的帧交换同步。CPU 显示按当前屏幕刷新率限制重绘。"
        elif mode and int(mode) not in possible:
            rate = effective_refresh_rate(mode, hz)
            note = f"{mode} Hz 高于当前屏幕，暂用 {rate:g} Hz。切回支持的屏幕后自动恢复。"
        else:
            note = "固定档限制画布的重绘频率。修改后立即生效。"
        self.refresh_note.setText(note)

    def _saving(self):
        page = QWidget()
        form = QFormLayout(page)
        self.autosave = QCheckBox("自动保存工程")
        self.autosave.setChecked(self.prefs.autosave_enabled)
        form.addRow(self.autosave)
        self.autosave_minutes = QSpinBox()
        self.autosave_minutes.setRange(1, MAX_AUTOSAVE_MINUTES)
        self.autosave_minutes.setSuffix(" 分钟")
        self.autosave_minutes.setValue(self.prefs.autosave_minutes)
        self.autosave_minutes.setEnabled(self.prefs.autosave_enabled)
        self.autosave.toggled.connect(self.autosave_minutes.setEnabled)
        form.addRow("保存间隔", self.autosave_minutes)
        autosave_note = QLabel("首次手动保存后，软件会在后台定期保存已有修改的工程。")
        autosave_note.setWordWrap(True)
        form.addRow(autosave_note)

        self.project_history = QCheckBox("保留上一版工程")
        self.project_history.setChecked(self.prefs.project_history_enabled)
        form.addRow(self.project_history)
        backup_note = QLabel("正常关闭已保存的画布时，保留本次编辑前的一个版本。"
                             "备份按原保存时间命名，位于工程旁的 .backups 文件夹。")
        backup_note.setWordWrap(True)
        form.addRow(backup_note)
        return page

    def _undo(self):
        page = QWidget()
        form = QFormLayout(page)
        self.undo_limit = QSpinBox()
        self.undo_limit.setRange(1, MAX_UNDO_LIMIT)
        self.undo_limit.setSuffix(" 步")
        self.undo_limit.setValue(self.prefs.undo_limit)
        form.addRow("每张画布的撤销步数", self.undo_limit)
        memory = QLabel("步数越多，可能占用越多内存。降低上限会立即清理较旧的历史记录。")
        memory.setWordWrap(True)
        form.addRow(memory)
        return page

    def _tools(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("拖动左侧工具列表，调整它们在编辑器里的顺序。"))
        self.order_list = QListWidget()
        self.order_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.order_list.setDefaultDropAction(Qt.MoveAction)
        self._set_order(self.prefs.order)
        layout.addWidget(self.order_list)
        controls = QHBoxLayout()
        for title, amount in (("上移", -1), ("下移", 1)):
            button = QPushButton(title)
            button.clicked.connect(lambda _=False, step=amount: self._move_tool(step))
            controls.addWidget(button)
        reset = QPushButton("恢复默认顺序")
        reset.clicked.connect(lambda: self._set_order(TOOL_ORDER))
        controls.addStretch()
        controls.addWidget(reset)
        layout.addLayout(controls)
        return page

    def _set_order(self, order):
        self.order_list.clear()
        names = dict(TOOLS)
        for key in order:
            row = QListWidgetItem(names[key])
            row.setData(Qt.UserRole, key)
            row.setFlags(row.flags() & ~Qt.ItemIsDropEnabled)
            self.order_list.addItem(row)

    def _move_tool(self, step):
        row = self.order_list.currentRow()
        if row >= 0 and 0 <= row + step < self.order_list.count():
            item = self.order_list.takeItem(row)
            self.order_list.insertItem(row + step, item)
            self.order_list.setCurrentRow(row + step)

    def _shortcuts(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("点击输入框后按键。每项最多两个组合，留空可以停用。"))
        self.table = QTableWidget(len(COMMANDS), 3)
        self.table.setHorizontalHeaderLabels(["操作", "快捷键", "备用"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.editors = {}
        for i, name in enumerate(COMMANDS):
            self.table.setItem(i, 0, QTableWidgetItem(name))
            values = self.prefs.keys.values[name]
            edits = []
            for j in range(2):
                key = values[j] if j < len(values) else ""
                edit = QKeySequenceEdit(QKeySequence.fromString(key, PORTABLE))
                edit.setMaximumSequenceLength(1)
                edit.setClearButtonEnabled(True)
                field = edit.findChild(QLineEdit)
                if field is not None:
                    field.setPlaceholderText("按下快捷键")
                edit.setAccessibleName(f"{name} {'备用' if j else '快捷键'}")
                self.table.setCellWidget(i, j+1, edit)
                edits.append(edit)
            self.editors[name] = edits
        layout.addWidget(self.table)
        reset = QPushButton("恢复默认快捷键")
        reset.clicked.connect(self._reset_keys)
        layout.addWidget(reset, 0, Qt.AlignRight)
        return page

    def _reset_keys(self):
        for name, edits in self.editors.items():
            keys = COMMANDS[name]
            for j, edit in enumerate(edits):
                edit.setKeySequence(QKeySequence.fromString(keys[j] if j < len(keys) else "", PORTABLE))

    def accept(self):
        mapping, used = {}, {}
        for name, edits in self.editors.items():
            mapping[name] = []
            for edit in edits:
                seq = edit.keySequence()
                if seq.isEmpty():
                    continue
                key = portable_key(seq.toString(PORTABLE))
                if not key:
                    self._invalid("Esc、Enter 和 Tab 用于当前操作，不能分配为快捷键。")
                    return
                if key in used:
                    self._invalid(f"「{name}」和「{used[key]}」重复使用 {seq.toString(NATIVE)}。")
                    return
                used[key] = name
                mapping[name].append(key)
        self.prefs.appearance = self.theme.currentData()
        self.prefs.color_picker = self.picker.currentData()
        self.prefs.gpu_canvas = bool(self.gpu.currentData())
        self.prefs.canvas_refresh = self.refresh.currentData()
        self.prefs.autosave_enabled = self.autosave.isChecked()
        self.prefs.autosave_minutes = self.autosave_minutes.value()
        self.prefs.project_history_enabled = self.project_history.isChecked()
        self.prefs.undo_limit = self.undo_limit.value()
        self.prefs.order = [self.order_list.item(i).data(Qt.UserRole)
                            for i in range(self.order_list.count())]
        self.prefs.keys = ShortcutMap(mapping)
        super().accept()

    def _invalid(self, message):
        self.error.setText(message)
        self.error.show()
