# -*- coding: utf-8 -*-
"""原版画笔的参数编辑、实时示例和独立试画区。"""
import math
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSlider, QTabWidget,
    QVBoxLayout, QWidget,
)

from brushes import PREFERRED_KINDS, USER_GROUP, brush_description
from brush_tip import CUSTOM_TIPS, import_tip, read_tip, stamp_image
import dialogs
from core import (
    Brush, KIND_NAMES, SPRAY_KINDS, STAMP_KINDS, Stroke, _PreviewDoc,
    brush_test_surface, preview_image,
)
from special_tips import MASK_KINDS
from theme import C, bind_style
from tablet_profile import TabletProfile


class NoWheelSpin(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()


class NoWheelRange(QSlider):
    def wheelEvent(self, event):
        event.ignore()


class ParameterNumber(QWidget):
    changed = Signal(float)

    def __init__(self, field, low, high, suffix, percent):
        super().__init__()
        self.low, self.high = low, high
        self.logarithmic = field in ("size", "spacing", "pattern_scale", "color_cycle")
        self.percent = percent
        self.bar = NoWheelRange(Qt.Horizontal)
        self.bar.setRange(0, 1000)
        self.bar.setSingleStep(7)
        self.spin = NoWheelSpin()
        self.spin.setDecimals(0 if field == "scatter_count" else 1)
        self.spin.setRange(low, high)
        self.spin.setSuffix(suffix)
        self.spin.setKeyboardTracking(False)
        self.spin.setFixedWidth(94)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.bar, 1)
        layout.addWidget(self.spin)
        self.bar.valueChanged.connect(self.from_bar)
        self.spin.valueChanged.connect(self.from_spin)

    def from_bar(self, index):
        t = index / self.bar.maximum()
        value = (self.low * (self.high / self.low) ** t if self.logarithmic
                 else self.low + (self.high - self.low) * t)
        self.spin.setValue(value)

    def from_spin(self, value):
        t = (math.log(value / self.low) / math.log(self.high / self.low) if self.logarithmic
             else (value - self.low) / (self.high - self.low))
        with QSignalBlocker(self.bar):
            self.bar.setValue(round(t * self.bar.maximum()))
        self.changed.emit(value)

    def setValue(self, value):
        self.spin.setValue(value)
        self.from_spin(self.spin.value())


class NoWheelCombo(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


class BrushTestPad(QWidget):
    pressureRead = Signal(float, float)

    def __init__(self, parent, brush, color, tablet_profile, mouse_pressure=None, size=(320, 152)):
        super().__init__(parent)
        self.brush = brush
        self.color = color
        self.tablet_profile = tablet_profile
        self.mouse_pressure = mouse_pressure
        self.pen_down = False
        self.setFixedSize(*size)
        self.setCursor(Qt.CrossCursor)
        self.clear()

    def clear(self):
        self.stroke = None
        self.doc = _PreviewDoc()
        self.doc._stroke_session = None
        self.layer = brush_test_surface(self.width(), self.height(), self.brush().mode)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#f2f1ed"))
        painter.drawImage(0, 0, self.layer.image)
        painter.setPen(QColor(C.FIELD_BORDER))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()

    def _start(self, pos, pressure, *, tablet=False):
        self.stroke = Stroke(self.doc, self.layer, self.brush(), self.color(), tablet=tablet,
                             tablet_size_range=self.tablet_profile().size_range)
        self.update(self.stroke.begin(pos, pressure))

    def _move(self, pos, pressure):
        if self.stroke is not None:
            self.update(self.stroke.move(pos, pressure))

    def _finish(self, *, tablet_endpoint=None):
        if self.stroke is not None:
            edit = self.stroke.end(tablet_endpoint=tablet_endpoint)
            self.stroke = None
            if edit is not None:
                self.update(edit.rect)

    def mousePressEvent(self, event):
        if not self.pen_down and self.mouse_pressure and event.button() == Qt.LeftButton:
            self._start(event.position(), self.mouse_pressure())
            event.accept()

    def mouseMoveEvent(self, event):
        if not self.pen_down and self.mouse_pressure:
            self._move(event.position(), self.mouse_pressure())

    def mouseReleaseEvent(self, event):
        if not self.pen_down and self.mouse_pressure and event.button() == Qt.LeftButton:
            self._finish()
            event.accept()

    def tabletEvent(self, event):
        raw = event.pressure()
        mapped = self.tablet_profile().contact_pressure(raw)
        self.pressureRead.emit(raw, mapped)
        if event.type() == QEvent.Type.TabletPress:
            self.pen_down = True
            self._start(event.position(), mapped, tablet=True)
        elif event.type() == QEvent.Type.TabletMove and self.pen_down:
            self._move(event.position(), mapped)
        elif event.type() == QEvent.Type.TabletRelease:
            self._finish(tablet_endpoint=(event.position(), mapped))
            self.pen_down = False
        event.accept()


class BrushStudio(QDialog):
    APPLY, SAVE_NEW = 2, 3
    TABS = (
        ("笔尖与笔触", ("mode", "kind", "size", "roundness", "angle", "hardness", "opacity", "flow", "spacing", "build_up")),
        ("压感与笔锋", ("pressure_size", "min_size", "pressure_opacity", "min_opacity", "press_curve",
                     "stabilize", "taper", "angle_follow")),
        ("纹理", ("grain_type", "grain", "grain_scale", "pattern_scale", "screen_coverage", "wet")),
        ("散布与颜色", ("scatter_axis", "scatter", "spread", "density", "scatter_count", "size_jitter",
                      "roundness_jitter", "angle_jitter", "flow_jitter", "hue_jitter",
                      "sat_jitter", "val_jitter", "color_cycle")),
    )

    def __init__(self, source, color, param_groups, tips, create=False, parent=None, *, categories=()):
        super().__init__(parent)
        self.base = source.copy()
        self.draft = source.copy()
        self._tip_sources = {}
        self._tip_names = {}
        self._tip_spacing = {}
        if source.kind in CUSTOM_TIPS and source.tip_png:
            self._tip_sources[source.kind] = source.tip_png
            self._tip_spacing[source.kind] = source.spacing
        self.create = create
        self.color = QColor(color)
        self.controls = {}
        self.tips = tips
        self.setWindowTitle("新建画笔" if create else "编辑画笔")
        self.setMinimumSize(765, 550)
        self.resize(845, 588)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(11)
        heading = QLabel("新建画笔" if create else source.name)
        bind_style(heading, lambda: (f"color: {C.TEXT}; font-size: 17px; font-weight: 600;"))
        root.addWidget(heading)
        description = brush_description(source)
        if description:
            hint = QLabel(description)
            hint.setWordWrap(True)
            bind_style(hint, lambda: (f"color: {C.TEXT_DIM};"))
            root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(15)
        root.addLayout(body, 1)
        tabs = QTabWidget()
        body.addWidget(tabs, 1)
        specs = {entry[0]: entry[1:] for _, entries in param_groups for entry in entries}
        specs.update({
            "size": ("大小", 1, 600, " px", False),
            "opacity": ("不透明度", 0, 100, " %", True),
            "flow": ("流量", 0, 100, " %", True),
            "density": ("密度", 0, 100, " %", True),
            "spread": ("散布范围", 0, 600, " px", False),
            "stabilize": ("抖动修正", 0, 100, " %", True),
            "min_opacity": ("最小墨量", 0, 100, " %", True),
            "scatter_count": ("每个落点的笔尖数", 1, 12, "", False),
            "grain_scale": ("颗粒尺寸", 1, 32, " px", False),
            "screen_coverage": ("网点大小", 0, 100, " %", True),
        })
        choices = {
            "mode": ("绘制方式", Brush.MODES),
            "kind": ("笔尖形状", {k: label for k, label in KIND_NAMES.items()
                                    if k in PREFERRED_KINDS or k in CUSTOM_TIPS or k == source.kind}),
            "grain_type": ("纹理类型", Brush.GRAIN_TYPES),
            "scatter_axis": ("散布方向", Brush.SCATTER_AXES),
        }
        switches = {
            "pressure_size": "压感控制粗细", "pressure_opacity": "压感控制浓淡",
            "build_up": "每次落笔可继续叠色",
        }
        for title, fields in self.TABS:
            page = QWidget()
            form = QFormLayout(page)
            form.setContentsMargins(13, 12, 12, 12)
            form.setVerticalSpacing(5)
            for field in fields:
                if field in choices:
                    label, values = choices[field]
                    control = NoWheelCombo()
                    for key, value in values.items():
                        control.addItem(value, key)
                    control.currentIndexChanged.connect(
                        lambda _, f=field, w=control: self.set_param(f, w.currentData()))
                elif field in switches:
                    label = ""
                    control = QCheckBox(switches[field])
                    control.toggled.connect(lambda on, f=field: self.set_param(f, on))
                else:
                    label, lo, hi, suffix, percent = specs[field]
                    control = ParameterNumber(field, lo, hi, suffix, percent)
                    control.changed.connect(lambda v, f=field, p=percent: self.set_param(
                        f, int(v) if f == "scatter_count" else v / 100 if p else v))
                tooltip = tips.get(field, {
                    "grain_type": "选择固定在画布上的纹理。用颗粒量调节纹理强弱。",
                    "min_opacity": "压感控制浓淡时，轻压保留的最低墨量。",
                    "screen_coverage": "改变单个网点大小。图案尺度控制网点间距，笔尖大小控制涂绘范围。",
                    "scatter_axis": "控制笔点偏移的方向，喷点沿用径向分布。",
                }.get(field, ""))
                control.setToolTip(tooltip)
                form.addRow(label, control)
                self.controls[field] = control
                if field == "kind":
                    self.tip_status = QLabel()
                    self.tip_status.setTextFormat(Qt.PlainText)
                    self.tip_status.setWordWrap(True)
                    bind_style(self.tip_status, lambda: f"color: {C.TEXT_DIM};")
                    self.tip_preview = QLabel()
                    self.tip_preview.setFixedSize(40, 40)
                    self.tip_preview.setAlignment(Qt.AlignCenter)
                    bind_style(self.tip_preview, lambda: (
                        f"background: {C.ROW_SELECTED}; border: 1px solid {C.FIELD_BORDER};"
                        "border-radius: 4px;"))
                    tip_buttons = QHBoxLayout()
                    for tip_kind, name in CUSTOM_TIPS.items():
                        button = QPushButton("导入" + name + "…")
                        button.setToolTip("用图片透明度或灰度决定形状，随前景色上色"
                                          if tip_kind == "custom_shape" else
                                          "保留图片原色和背景，透明图案建议导入 PNG")
                        button.clicked.connect(lambda _=False, k=tip_kind: self.import_image_tip(k))
                        tip_buttons.addWidget(button)
                    form.addRow(tip_buttons)
                    tip_feedback = QWidget()
                    feedback = QHBoxLayout(tip_feedback)
                    feedback.setContentsMargins(0, 0, 0, 0)
                    feedback.addWidget(self.tip_preview)
                    feedback.addWidget(self.tip_status, 1)
                    form.addRow(tip_feedback)
            scroll = QScrollArea()
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            tabs.addTab(scroll, title)

        preview = QVBoxLayout()
        preview.setAlignment(Qt.AlignTop)
        body.addLayout(preview)
        sample_title = QHBoxLayout()
        sample_title.addWidget(QLabel("笔触示例"))
        sample_title.addStretch()
        self.color_button = QPushButton("试画颜色")
        self.color_button.clicked.connect(self.choose_color)
        sample_title.addWidget(self.color_button)
        preview.addLayout(sample_title)
        self.sample = QLabel()
        self.sample.setFixedSize(320, 86)
        bind_style(self.sample, lambda: ("background: #f2f1ed;"))
        preview.addWidget(self.sample)
        drawing_title = QHBoxLayout()
        drawing_title.addWidget(QLabel("试画区"))
        drawing_title.addStretch()
        clear = QPushButton("清空")
        drawing_title.addWidget(clear)
        preview.addLayout(drawing_title)
        prefs = getattr(parent.window(), "preferences", None) if parent is not None else None
        profile = getattr(prefs, "tablet", TabletProfile())
        self.pad = BrushTestPad(self, lambda: self.draft, lambda: self.color, lambda: profile,
                                lambda: self.mouse_pressure.value() / 100)
        clear.clicked.connect(self.pad.clear)
        preview.addWidget(self.pad)
        pressure = QHBoxLayout()
        pressure.addWidget(QLabel("鼠标模拟压感"))
        pressure.addStretch()
        self.mouse_pressure = NoWheelSpin()
        self.mouse_pressure.setDecimals(0)
        self.mouse_pressure.setRange(1, 100)
        self.mouse_pressure.setSuffix(" %")
        self.mouse_pressure.setValue(100)
        pressure.addWidget(self.mouse_pressure)
        preview.addLayout(pressure)

        names = QHBoxLayout()
        names.addWidget(QLabel("名称"))
        self.name_edit = QLineEdit(source.name if create else source.name + " 自定义")
        self.name_edit.setMaxLength(48)
        names.addWidget(self.name_edit, 2)
        names.addWidget(QLabel("分类"))
        self.group_combo = NoWheelCombo()
        self.group_combo.setEditable(True)
        self.group_combo.setInsertPolicy(QComboBox.NoInsert)
        self.group_combo.addItems(list(dict.fromkeys((USER_GROUP, *categories))))
        self.group_combo.setCurrentText(source.group or USER_GROUP)
        self.group_combo.setAccessibleName("保存到画笔分类")
        self.group_combo.setToolTip("选择现有分类，或输入新的分类名称")
        self.group_edit = self.group_combo.lineEdit()
        self.group_edit.setMaxLength(30)
        names.addWidget(self.group_combo, 1)
        root.addLayout(names)
        actions = QHBoxLayout()
        reset = QPushButton("恢复参数")
        reset.clicked.connect(self.reset)
        actions.addWidget(reset)
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        if not create:
            apply = QPushButton("应用到当前画笔")
            self.apply_button = apply
            apply.setToolTip("更新当前预设的参数，和在右侧面板调节的效果相同")
            apply.clicked.connect(lambda: self.done(self.APPLY))
            actions.addWidget(apply)
        self.save_button = QPushButton("保存画笔" if create else "另存为新画笔")
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(lambda: self.done(self.SAVE_NEW))
        self.name_edit.textChanged.connect(lambda _: self.update_availability())
        actions.addWidget(self.save_button)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        root.addLayout(actions)

        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(70)
        self.preview_timer.timeout.connect(self.render_sample)
        self.sync_controls()
        self.render_sample()

    def sync_controls(self):
        for field, widget in self.controls.items():
            value = getattr(self.draft, field)
            previous = widget.blockSignals(True)
            if isinstance(widget, QComboBox):
                widget.setCurrentIndex(widget.findData(value))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(value)
            else:
                widget.setValue(value * 100 if widget.percent else value)
            widget.blockSignals(previous)
        self.update_availability()

    def update_availability(self):
        b = self.draft
        fixed_pattern = b.grain_type == "screen"
        spray = b.kind in SPRAY_KINDS
        for field, enabled in {
            "min_size": b.pressure_size,
            "min_opacity": b.pressure_opacity,
            "press_curve": b.pressure_size or b.pressure_opacity,
            "wet": b.mode == "paint",
            "screen_coverage": fixed_pattern,
            "pattern_scale": fixed_pattern or b.kind in MASK_KINDS,
            "grain_scale": not fixed_pattern,
            "density": spray or b.kind in STAMP_KINDS,
            "scatter_axis": not spray,
            "scatter": not spray and b.spread == 0,
            "color_cycle": b.kind == "rainbow",
            "hue_jitter": b.mode == "paint" and b.kind != "rainbow",
            "sat_jitter": b.mode == "paint" and b.kind != "rainbow",
            "val_jitter": b.mode == "paint" and b.kind != "rainbow",
        }.items():
            self.controls[field].setEnabled(enabled)
        self.mouse_pressure.setEnabled(b.pressure_size or b.pressure_opacity)
        self.color_button.setEnabled(b.mode == "paint")
        custom = b.kind in CUSTOM_TIPS
        source = read_tip(b.tip_png) if custom else None
        loaded = source is None or not source.isNull()
        self.tip_preview.setVisible(custom and loaded)
        self.tip_status.setVisible(custom)
        if custom and loaded:
            name = self._tip_names.get(b.kind, CUSTOM_TIPS[b.kind])
            hint = ("随前景色上色" if b.kind == "custom_shape" else "保留原色和背景")
            stamp = stamp_image(b.tip_png, self.color.rgba() if b.kind == "custom_shape" else None)
            thumbnail = stamp.scaled(QSize(34, 34), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.tip_preview.setPixmap(QPixmap.fromImage(thumbnail))
            self.tip_status.setText(f"{name} · {source.width()} × {source.height()} px\n{hint}")
        elif custom:
            self.tip_status.setText(f"请导入{CUSTOM_TIPS[b.kind]}使用的图片。")
        self.save_button.setEnabled(loaded and bool(self.name_edit.text().strip()))
        if hasattr(self, "apply_button"):
            self.apply_button.setEnabled(loaded)

    def import_image_tip(self, kind):
        path, _ = QFileDialog.getOpenFileName(self, "导入笔尖图片", "",
                                             "图片 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff)")
        if not path:
            return
        try:
            tip = import_tip(path, kind)
            if read_tip(tip).isNull():
                raise ValueError("无法载入处理后的笔尖图片")
        except (ValueError, OSError) as exc:
            dialogs.tell(self, "无法导入笔尖", str(exc), kind="warning")
            return
        self._tip_sources[kind] = tip
        self._tip_names[kind] = Path(path).name
        self.draft.tip_png = tip
        self.draft.kind = kind
        self.draft.spacing = .9 if kind == "custom_stamp" else .08
        self._tip_spacing[kind] = self.draft.spacing
        if kind == "custom_stamp":
            self.draft.mode = "paint"
        self.pad.clear()
        self.sync_controls()
        self.render_sample()

    def set_param(self, field, value):
        if value is None:
            return
        setattr(self.draft, field, value)
        if field == "kind":
            self.draft.tip_png = self._tip_sources.get(value, "")
            if value in self._tip_spacing:
                self.draft.spacing = self._tip_spacing[value]
            if value == "custom_stamp":
                self.draft.mode = "paint"
                self.pad.clear()
            self.sync_controls()
        if field == "spacing" and self.draft.kind in CUSTOM_TIPS:
            self._tip_spacing[self.draft.kind] = value
        if field == "mode":
            self.pad.clear()
        if field == "grain_type" and self.draft.grain == 0:
            self.draft.grain = 1.0 if value == "screen" else 0.6
            self.sync_controls()
        self.update_availability()
        self.preview_timer.start()

    def reset(self):
        mode_changed = self.base.mode != self.draft.mode
        self.draft.apply_from(self.base)
        if self.base.kind in CUSTOM_TIPS:
            self._tip_sources[self.base.kind] = self.base.tip_png
            self._tip_spacing[self.base.kind] = self.base.spacing
            self._tip_names.pop(self.base.kind, None)
        self.sync_controls()
        if mode_changed:
            self.pad.clear()
        self.render_sample()

    def choose_color(self):
        color = QColorDialog.getColor(self.color, self, "试画颜色")
        if color.isValid():
            self.color = color
            self.update_availability()
            self.render_sample()

    def render_sample(self):
        self.preview_timer.stop()
        img = preview_image(self.draft, self.sample.width(), self.sample.height(), self.color, ss=1)
        self.sample.setPixmap(QPixmap.fromImage(img))
