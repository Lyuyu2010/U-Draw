# -*- coding: utf-8 -*-
"""Settings shared by the start screen and the editor."""
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QKeySequence, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QFrame, QHBoxLayout, QHeaderView, QKeySequenceEdit,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSpinBox,
                               QStackedWidget, QStyle, QStyleOptionComboBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from theme import C, bind_style, bind_surface, mode, title_bar
from canvas_refresh import (DisplayRefresh, FIXED_REFRESH_RATES, effective_refresh_rate,
                            supported_refresh_rates)
from color_picker import PICKER_STYLES
from preferences import (COMMANDS, MAX_AUTOSAVE_MINUTES, MAX_UNDO_LIMIT,
                         NATIVE, PORTABLE,
                         TOOLS, TOOL_ORDER, ShortcutMap, portable_key)


class SettingsCombo(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, self)
        center = QPointF(arrow.center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(C.TEXT_DIM), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(QPolygonF([center + QPointF(-4, -2), center + QPointF(0, 2),
                                        center + QPointF(4, -2)]))
        painter.end()


def _settings_style():
    dark = mode() == "dark"
    surface, line = ("#222222", "#353535") if dark else ("#ffffff", "#e1e6ed")
    selected = "#26394f" if dark else "#e4effd"
    return f"""
        QDialog#preferencesDialog {{ background: {C.DOCK}; }}
        QLabel#settingsSection {{ color: {C.TEXT}; font-size: 20px; font-weight: 600; }}
        QLabel#settingsNote {{ color: {C.TEXT_DIM}; font-size: 12px; }}
        QFrame#settingsDivider {{ background: {line}; border: none; }}
        QListWidget#settingsNavigation {{ background: transparent; border: none; outline: none; }}
        QListWidget#settingsNavigation::item {{
            color: {C.TEXT_DIM}; border-radius: 6px; padding: 0 12px; font-size: 13px;
        }}
        QListWidget#settingsNavigation::item:hover {{ background: {C.CARD}; }}
        QListWidget#settingsNavigation::item:selected {{ background: {selected}; color: {C.TEXT}; }}
        QListWidget#settingsNavigation::item:focus {{ outline: none; }}
        QComboBox, QSpinBox, QKeySequenceEdit QLineEdit {{
            background: {surface}; border: 1px solid {line}; border-radius: 6px;
            color: {C.TEXT}; padding: 4px 9px; min-height: 20px;
        }}
        QComboBox:hover, QSpinBox:hover, QKeySequenceEdit QLineEdit:hover {{ border-color: {C.FIELD_BORDER}; }}
        QComboBox:focus, QSpinBox:focus, QKeySequenceEdit QLineEdit:focus {{ border-color: {C.ACCENT}; }}
        QComboBox::drop-down {{ width: 28px; border: none; }}
        QComboBox::down-arrow {{ image: none; width: 0; height: 0; }}
        QComboBox QAbstractItemView {{
            background: {surface}; border: 1px solid {line}; padding: 4px;
            selection-background-color: {selected}; selection-color: {C.TEXT};
        }}
        QTableWidget#shortcutTable, QListWidget#settingsToolOrder {{
            background: {surface}; border: 1px solid {line}; border-radius: 6px;
            selection-background-color: {selected}; selection-color: {C.TEXT};
            gridline-color: {line}; outline: none; padding: 3px;
        }}
        QListWidget#settingsToolOrder::item {{ padding: 5px 8px; border-radius: 4px; }}
        QListWidget#settingsToolOrder::item:hover {{ background: {C.CARD}; }}
        QListWidget#settingsToolOrder::item:selected {{ background: {selected}; }}
        QHeaderView {{ background: {surface}; }}
        QHeaderView::section {{
            background: {surface}; color: {C.TEXT_DIM};
            border: none; border-bottom: 1px solid {line}; padding: 6px 8px;
        }}
        QPushButton {{ background: {surface}; border: 1px solid {line}; border-radius: 6px; }}
        QPushButton:hover {{ background: {C.HOVER}; }}
        QPushButton#primary {{ background: {C.ACCENT}; border-color: {C.ACCENT}; color: white; }}
        QPushButton#primary:hover {{ background: #267ddb; }}
    """


class SettingsDialog(QDialog):
    def __init__(self, prefs, parent=None, page=0):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setObjectName("preferencesDialog")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(660, 455)
        self.setMinimumSize(590, 410)
        bind_style(self, _settings_style, recolor=False)
        self.prefs = prefs
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QHBoxLayout()
        body.setSpacing(0)
        root.addLayout(body, 1)

        sidebar = QWidget()
        sidebar.setFixedWidth(146)
        bind_surface(sidebar, "TAB_STRIP")
        rail = QVBoxLayout(sidebar)
        rail.setContentsMargins(12, 20, 12, 12)
        self.navigation = QListWidget()
        self.navigation.setAccessibleName("设置分类")
        self.navigation.setObjectName("settingsNavigation")
        self.navigation.setFrameShape(QFrame.NoFrame)
        self.navigation.setSpacing(3)
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rail.addWidget(self.navigation)
        body.addWidget(sidebar)

        content = QVBoxLayout()
        content.setContentsMargins(26, 20, 26, 14)
        content.setSpacing(12)
        body.addLayout(content, 1)
        self.heading = QLabel()
        self.heading.setObjectName("settingsSection")
        content.addWidget(self.heading)
        self.pages = QStackedWidget()
        for label, make_page in (("外观", self._appearance), ("工具栏", self._tools),
                                 ("快捷键", self._shortcuts), ("保存", self._saving),
                                 ("撤销", self._undo), ("性能", self._performance),
                                 ("数位板", self._tablet)):
            item = QListWidgetItem(label)
            item.setSizeHint(QSize(0, 34))
            self.navigation.addItem(item)
            self.pages.addWidget(make_page())
        self.navigation.currentRowChanged.connect(self._select_page)
        self.navigation.setCurrentRow(max(0, min(page, self.pages.count() - 1)))
        content.addWidget(self.pages, 1)
        self.error = QLabel()
        self.error.setWordWrap(True)
        bind_style(self.error, lambda: f"color: {C.DANGER};")
        self.error.hide()
        content.addWidget(self.error)

        divider = QFrame()
        divider.setObjectName("settingsDivider")
        divider.setFixedHeight(1)
        root.addWidget(divider)
        footer = QHBoxLayout()
        footer.setContentsMargins(16, 10, 16, 10)
        footer.addStretch()
        buttons = QDialogButtonBox()
        save = buttons.addButton("确定", QDialogButtonBox.AcceptRole)
        save.setObjectName("primary")
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        for button in (save, cancel):
            button.setFixedSize(80, 32)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        root.addLayout(footer)

    def _select_page(self, index):
        if index >= 0:
            self.heading.setText(self.navigation.item(index).text())
            self.pages.setCurrentIndex(index)
            if self.pages.currentWidget() is self.tablet_host and self.tablet_controls is None:
                from tablet_settings import TabletSettings
                self.tablet_controls = TabletSettings(self.prefs.tablet, self.tablet_host)
                self.tablet_host.layout().addWidget(self.tablet_controls)

    def _tablet(self):
        self.tablet_controls = None
        self.tablet_host = QWidget()
        layout = QVBoxLayout(self.tablet_host)
        layout.setContentsMargins(0, 0, 0, 0)
        return self.tablet_host

    @staticmethod
    def _form(page):
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(11)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form.setFormAlignment(Qt.AlignTop | Qt.AlignLeft)
        form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        return form

    @staticmethod
    def _note(text=""):
        label = QLabel(text)
        label.setObjectName("settingsNote")
        label.setWordWrap(True)
        return label

    def showEvent(self, event):
        super().showEvent(event)
        title_bar(self)
        self._display_refresh.bind(self.windowHandle())

    def _appearance(self):
        page = QWidget()
        form = self._form(page)
        self.theme = SettingsCombo()
        self.theme.setFixedWidth(230)
        self.theme.addItem("深色", "dark")
        self.theme.addItem("浅色", "light")
        self.theme.setCurrentIndex(self.theme.findData(self.prefs.appearance))
        form.addRow("界面主题", self.theme)
        self.picker = SettingsCombo()
        self.picker.setFixedWidth(230)
        for key, label in PICKER_STYLES.items():
            self.picker.addItem(label, key)
        self.picker.setCurrentIndex(self.picker.findData(self.prefs.color_picker))
        form.addRow("取色板样式", self.picker)
        return page

    def _performance(self):
        page = QWidget()
        form = self._form(page)
        self.gpu = SettingsCombo()
        self.gpu.setFixedWidth(230)
        self.gpu.addItem("自动（支持时使用 GPU）", True)
        self.gpu.addItem("CPU", False)
        self.gpu.setCurrentIndex(self.gpu.findData(self.prefs.gpu_canvas))
        form.addRow("画布显示", self.gpu)
        note = self._note("更改画布显示方式需重启 U Draw。")
        form.addRow(note)

        self.refresh = SettingsCombo()
        self.refresh.setFixedWidth(230)
        self.refresh.addItem("自动（推荐）", "auto")
        self.refresh.addItem("垂直同步", "vsync")
        for rate in FIXED_REFRESH_RATES:
            self.refresh.addItem(f"{rate} Hz", str(rate))
        self.refresh.setCurrentIndex(self.refresh.findData(self.prefs.canvas_refresh))
        form.addRow("画布刷新率", self.refresh)
        bind_style(self.refresh.view(), lambda: f"QAbstractItemView::item:disabled {{ color: {C.TEXT_FAINT}; }}")
        self.refresh_screen = QLabel()
        form.addRow("当前屏幕", self.refresh_screen)
        self.refresh_note = self._note()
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
        form = self._form(page)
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
        autosave_note = self._note("首次手动保存后，软件会在后台定期保存已有修改的工程。")
        form.addRow(autosave_note)

        self.project_history = QCheckBox("保留上一版工程")
        self.project_history.setChecked(self.prefs.project_history_enabled)
        form.addRow(self.project_history)
        backup_note = self._note("正常关闭已保存的画布时，保留本次编辑前的一个版本。"
                                 "备份按原保存时间命名，位于工程旁的 .backups 文件夹。")
        form.addRow(backup_note)
        return page

    def _undo(self):
        page = QWidget()
        form = self._form(page)
        self.undo_limit = QSpinBox()
        self.undo_limit.setRange(1, MAX_UNDO_LIMIT)
        self.undo_limit.setSuffix(" 步")
        self.undo_limit.setValue(self.prefs.undo_limit)
        form.addRow("每张画布的撤销步数", self.undo_limit)
        memory = self._note("步数越多，可能占用越多内存。降低上限会立即清理较旧的历史记录。")
        form.addRow(memory)
        return page

    def _tools(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._note("拖动列表里的工具可调整它们在编辑器中的顺序。"))
        self.order_list = QListWidget()
        self.order_list.setObjectName("settingsToolOrder")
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
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._note("点击输入框后按键。每项最多两个组合，留空可以停用。"))
        self.table = QTableWidget(len(COMMANDS), 3)
        self.table.setObjectName("shortcutTable")
        self.table.setHorizontalHeaderLabels(["操作", "快捷键", "备用"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(37)
        self.table.setShowGrid(False)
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
        if self.tablet_controls is not None:
            self.prefs.tablet = self.tablet_controls.profile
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
        self.navigation.setCurrentRow(2)
        self.error.setText(message)
        self.error.show()
