"""Tablet response editor and a live test surface in editor preferences."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QPushButton,
                               QSpinBox, QVBoxLayout, QWidget)

from brush_studio import BrushTestPad
from core import Brush
from settings_dialog import SettingsCombo
from tablet_profile import CURVES, TabletProfile
from theme import C


class PressureGraph(QWidget):
    changed = Signal(tuple)

    def __init__(self, points):
        super().__init__()
        self.points = points
        self.selected = 0
        self.dragging = False
        self.setMinimumSize(162, 140)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("压力灵敏度曲线")
        self.setToolTip("拖动蓝点调整曲线。左右键调输入，上下键调输出，空格切换控制点。")

    def plot(self):
        return QRectF(self.rect()).adjusted(12, 10, -12, -12)

    def at(self, x, y):
        box = self.plot()
        return QPointF(box.left() + x * box.width(), box.bottom() - y * box.height())

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(C.FIELD))
        p.setPen(QPen(QColor(C.ACCENT if self.hasFocus() else C.FIELD_BORDER), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 6, 6)
        p.setPen(QPen(QColor(C.FIELD_BORDER), 1))
        for i in range(5):
            t = i / 4
            p.drawLine(self.at(t, 0), self.at(t, 1))
            p.drawLine(self.at(0, t), self.at(1, t))
        p.setPen(QPen(QColor(C.TEXT_FAINT), 1, Qt.DotLine))
        p.drawLine(self.at(0, 0), self.at(1, 1))
        curve = TabletProfile(self.points)
        path = QPainterPath(self.at(0, 0))
        for i in range(1, 121):
            x = i / 120
            path.lineTo(self.at(x, curve.map(x)))
        p.setPen(QPen(QColor(C.ACCENT), 2.4))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        for i, point in enumerate(self.points):
            p.setPen(QPen(QColor(C.TEXT if self.hasFocus() and i == self.selected else C.FIELD), 2))
            p.setBrush(QColor(C.ACCENT))
            p.drawEllipse(self.at(*point), 5.5, 5.5)
        p.end()

    def move_handle(self, x, y):
        (x1, y1), (x2, y2) = self.points
        if self.selected == 0:
            self.points = ((max(.02, min(x2 - .02, x)), max(0., min(y2, y))), (x2, y2))
        else:
            self.points = ((x1, y1), (max(x1 + .02, min(.98, x)), max(y1, min(1., y))))
        self.changed.emit(self.points)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            nearest = min(range(2), key=lambda i: (self.at(*self.points[i]) - event.position()).manhattanLength())
            if (self.at(*self.points[nearest]) - event.position()).manhattanLength() <= 20:
                self.selected = nearest
                self.dragging = True
                self.update()

    def mouseMoveEvent(self, event):
        if self.dragging:
            box = self.plot()
            pos = event.position()
            self.move_handle((pos.x() - box.left()) / box.width(), (box.bottom() - pos.y()) / box.height())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.dragging = False

    def keyPressEvent(self, event):
        steps = {Qt.Key_Left: (-.01, 0), Qt.Key_Right: (.01, 0),
                 Qt.Key_Down: (0, -.01), Qt.Key_Up: (0, .01)}
        if event.key() in steps:
            x, y = self.points[self.selected]
            dx, dy = steps[event.key()]
            self.move_handle(x + dx, y + dy)
        elif event.key() == Qt.Key_Space:
            self.selected = 1 - self.selected
            self.update()
        else:
            super().keyPressEvent(event)


class TabletSettings(QWidget):
    def __init__(self, profile, parent):
        super().__init__(parent)
        self.profile = profile
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(QLabel("压力灵敏度"))
        row.addStretch()
        self.presets = SettingsCombo()
        self.presets.setAccessibleName("压力曲线预设")
        self.presets.addItems([*CURVES, "自定义"])
        self.presets.model().item(self.presets.count() - 1).setEnabled(False)
        row.addWidget(self.presets)
        layout.addLayout(row)
        plots = QHBoxLayout()
        left, right = QVBoxLayout(), QVBoxLayout()
        self.graph = PressureGraph(profile.points)
        left.addWidget(self.graph, 1)
        left.addWidget(QLabel("横轴 输入压力　纵轴 输出压力"))
        plots.addLayout(left, 1)
        # A neutral test brush makes the graph's effect directly measurable.
        test_brush = Brush(size=32, hardness=1., min_size=.05, press_curve=.45,
                           pressure_size=True, pressure_opacity=False, flow=1., stabilize=0.)
        self.pad = BrushTestPad(self, lambda: test_brush, lambda: QColor("#30343a"),
                                lambda: self.profile, size=(162, 140))
        self.pad.setAccessibleName("用数位笔试画，测试笔径 32 像素")
        right.addWidget(self.pad)
        self.reading = QLabel("用笔试画 · 32 px")
        right.addWidget(self.reading)
        plots.addLayout(right)
        layout.addLayout(plots)
        actions = QHBoxLayout()
        note = QLabel("拖动蓝点可调整轻压和重压的响应。")
        note.setWordWrap(True)
        actions.addWidget(note, 1)
        clear = QPushButton("清空试画")
        clear.clicked.connect(self.pad.clear)
        actions.addWidget(clear)
        layout.addLayout(actions)
        self.range_toggle = QCheckBox("自定义轻压和重压的笔径")
        self.range_toggle.setChecked(profile.size_range is not None)
        layout.addWidget(self.range_toggle)
        sizes = QHBoxLayout()
        self.light, self.heavy = QSpinBox(), QSpinBox()
        for label, box, lower, value in zip(("轻压", "重压"), (self.light, self.heavy),
                                            (0, 1), profile.size_range or (5, 100)):
            box.setAccessibleName(label + "笔径占比")
            box.setRange(lower, 100)
            box.setSuffix("%")
            box.setValue(value)
            sizes.addWidget(QLabel(label))
            sizes.addWidget(box)
        sizes.addStretch()
        layout.addLayout(sizes)
        self.range_note = QLabel()
        self.range_note.setWordWrap(True)
        self.range_note.setObjectName("settingsNote")
        layout.addWidget(self.range_note)
        layout.addStretch()
        self.graph.changed.connect(self._curve_changed)
        self.presets.textActivated.connect(self._set_preset)
        self.range_toggle.toggled.connect(self._range_changed)
        self.light.valueChanged.connect(self._range_changed)
        self.heavy.valueChanged.connect(self._range_changed)
        self.pad.pressureRead.connect(lambda raw, out: self.reading.setText(f"输入 {raw:.0%}　输出 {out:.0%}"))
        self._curve_changed(profile.points)
        self._range_changed()

    def _set_preset(self, name):
        self.graph.points = CURVES[name]
        self.graph.update()
        self._curve_changed(self.graph.points)

    def _curve_changed(self, points):
        self.profile = TabletProfile(points, self.profile.size_range)
        name = next((name for name, curve in CURVES.items() if points == curve), "自定义")
        self.presets.setCurrentText(name)

    def _range_changed(self):
        enabled = self.range_toggle.isChecked()
        self.light.setEnabled(enabled)
        self.heavy.setEnabled(enabled)
        if self.light.value() > self.heavy.value():
            if self.sender() is self.heavy:
                self.light.setValue(self.heavy.value())
            else:
                self.heavy.setValue(self.light.value())
        bounds = (self.light.value(), self.heavy.value()) if enabled else None
        self.profile = TabletProfile(self.graph.points, bounds)
        self.range_note.setText("按当前笔径的百分比计算，适用于已开启「压感大小」的笔刷。"
                                if enabled else "当前使用各画笔预设的笔径范围。")
