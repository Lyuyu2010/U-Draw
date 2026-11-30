# -*- coding: utf-8 -*-
"""原版精简笔刷库、旧预设迁移和编辑器流程回归。"""
import json
import os
import tempfile
import random
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QPainterPath
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import brushes
from brush_studio import BrushStudio
from core import Document, Stroke, _PreviewDoc, brush_test_surface, new_symmetry, preview_image
from main_window import MainWindow
from theme import apply_theme


def stroke_image(brush):
    layer = brush_test_surface(210, 96, brush.mode)
    stroke = Stroke(_PreviewDoc(), layer, brush, QColor("#111111"))
    stroke.begin(QPointF(28, 48), 1.0)
    for x in range(30, 181, 5):
        stroke.move(QPointF(x, 48), 1.0)
    assert stroke.end() is not None, brush.name
    return layer.image


def verify_catalog():
    assert len(brushes.DEFAULTS) == len({b.name for b in brushes.DEFAULTS}) == 60
    rendered = set()
    for b in brushes.DEFAULTS:
        image = preview_image(b, 136, 70, ss=1)
        assert image != brush_test_surface(136, 70, b.mode).image, b.name
        signature = bytes(image.constBits())
        assert signature not in rendered, b.name
        rendered.add(signature)
    twin = stroke_image(brushes.BUILTIN["双线车线笔"])
    assert twin.pixelColor(98, 42).alpha() > 160
    assert twin.pixelColor(98, 53).alpha() > 160
    assert twin.pixelColor(98, 48).alpha() == 0

    screen = brushes.BUILTIN["漫画网点笔"].copy()
    def coverage(b):
        image = stroke_image(b)
        return sum(image.pixelColor(x, y).alpha() for x in range(55, 145) for y in range(36, 60))
    screen.screen_coverage = 0.22
    light = coverage(screen)
    screen.screen_coverage = 0.72
    assert coverage(screen) > light * 2

    eraser = brushes.BUILTIN["纸纹提亮橡皮"]
    erased = stroke_image(eraser)
    levels = {erased.pixelColor(x, y).alpha() for x in range(70, 125) for y in range(41, 55)}
    assert 255 in levels and min(levels) < 200 and len(levels) > 8


def verify_migration(path):
    def previous(origin, **overrides):
        item = brushes.BUILTIN[origin].as_dict()
        item.update(group="我的", **overrides)
        key = next(k for k, v in brushes._PREVIOUS_MIGRATION_IDS.items() if v == origin)
        item["_library_id"] = key
        return item, "custom:" + key

    promoted, old_promoted = previous("HB 铅笔", size=35.4)
    removed, old_removed = previous("连续彩虹")
    path.write_text(json.dumps({
        "favorites": [old_removed, old_promoted],
        "recent": [old_promoted, old_removed],
        "current_key": old_promoted,
        "brushes": [promoted, removed, {"name": "原自建笔", "kind": "fern", "size": 20},
                    {"name": "连续彩虹", "kind": "round", "size": 11}],
    }, ensure_ascii=False), encoding="utf-8")
    presets, meta = brushes.load_library()
    assert len(presets) == len(brushes.DEFAULTS) + 2 and meta["browse"]["category"] == brushes.BUILTIN_GROUP
    pencil = next(b for b in presets if b.name == "HB 铅笔")
    key = brushes.brush_key(pencil)
    assert brushes.builtin_origin(pencil) == "HB 铅笔" and pencil.size == 35.4
    assert meta["current_key"] == key and meta["favorites"] == meta["recent"] == [key]
    assert not any(brushes.brush_key(b) == old_removed for b in presets)
    assert any(b.name == "连续彩虹" and b.kind == "round" for b in presets)
    assert brushes.save_library(presets, meta)
    reloaded, restored = brushes.load_library()
    assert [b.as_dict() for b in reloaded] == [b.as_dict() for b in presets]
    assert restored["current_key"] == key


def verify_symmetry():
    class FullRectangleStroke(Stroke):
        def _composite(self):
            region = self._pending_region
            self._pending_region = None
            try:
                return super()._composite()
            finally:
                self._pending_region = type(region)() if region is not None else None

    def draw(stroke_type, name, count):
        random.seed(817)
        doc = Document(520, 420, QColor("#ffffff"))
        layer = doc.add_layer("笔迹")
        if brushes.BUILTIN[name].mode == "erase":
            layer.image.fill(QColor("#8a4848"))
        doc.recompose()
        original = layer.image.copy()
        clip = QPainterPath()
        clip.addEllipse(36, 23, 470, 375)
        doc.selection = clip
        br = brushes.BUILTIN[name].copy()
        br.size = 64
        br.stabilize = 0
        sym = new_symmetry(doc.w, doc.h)
        sym.update(mode="radial", count=count)
        stroke = stroke_type(doc, layer, br, QColor("#282f7a"), sym=sym)
        compact = False
        for i in range(23):
            p = QPointF(373 + i * 3.0, 175 - (i % 7) * 3.0)
            rect = stroke.begin(p, .80) if i == 0 else stroke.move(p, .60 + (i % 5) * .10)
            damage = stroke.changed_region
            if damage:
                compact |= sum(r.width() * r.height() for r in damage) < rect.width() * rect.height()
            doc.recompose(damage or rect)
        edit = stroke.end()
        assert edit is not None
        if stroke.changed_region:
            doc.recompose(stroke.changed_region)
        incremental = doc.composite.copy()
        doc.recompose()
        if stroke_type is Stroke:
            assert compact and incremental == doc.composite, name
        result = layer.image.copy()
        doc.push(edit)
        assert doc.undo() and layer.image == original
        assert doc.redo() and layer.image == result
        return result

    for name, count in (("平口排刷", 7), ("刀锋刮痕", 7),
                        ("盐析水彩", 12), ("纸纹提亮橡皮", 24)):
        assert draw(Stroke, name, count) == draw(FullRectangleStroke, name, count), name


def verify_fold(app, window):
    split = window.canvas_split
    panel = window.preset_bar
    for height in (243, 318):
        total = sum(split.sizes())
        split.setSizes([total - height, height])
        app.processEvents()
        before = panel.height()
        panel.chev.click()
        app.processEvents()
        assert panel.height() == 25
        panel.chev.click()
        app.processEvents()
        assert panel.height() == before, (before, panel.height(), split.sizes())
    before = panel.height()
    panel.chev.click()
    window._save_window_state()
    rebuilt = MainWindow()
    rebuilt.show()
    app.processEvents()
    assert rebuilt.preset_bar._collapsed
    rebuilt.preset_bar.chev.click()
    app.processEvents()
    assert rebuilt.preset_bar.height() == before, (before, rebuilt.preset_bar.height())
    rebuilt._force_close = True
    rebuilt.close()
    panel.chev.click()


def verify_editor(app, path):
    path.unlink()
    window = MainWindow()
    window.show()
    app.processEvents()
    panel = window.brush_panel
    assert panel.bar.category_combo.currentData() == brushes.BUILTIN_GROUP
    assert len(panel.bar.filtered_presets()) == len(brushes.DEFAULTS)
    verify_fold(app, window)
    panel.select_index(0, remember=False)
    original = panel.presets[0].as_dict()
    observed = {}

    def edit():
        dlg = app.activeModalWidget()
        if not isinstance(dlg, BrushStudio):
            if dlg is not None:
                dlg.reject()
            return
        dlg.controls["size"].setValue(37.5)
        dlg.controls["opacity"].setValue(70)
        dlg.controls["grain_type"].setCurrentIndex(dlg.controls["grain_type"].findData("canvas"))
        dlg.controls["min_opacity"].setValue(33)
        dlg.name_edit.setText("我的布纹画笔")
        before = dlg.pad.layer.image.copy()
        QTest.mousePress(dlg.pad, Qt.LeftButton, pos=QPoint(24, 60))
        QTest.mouseMove(dlg.pad, QPoint(144, 72))
        QTest.mouseMove(dlg.pad, QPoint(290, 83))
        QTest.mouseRelease(dlg.pad, Qt.LeftButton, pos=QPoint(290, 83))
        observed["pad"] = before != dlg.pad.layer.image
        dlg.save_button.click()

    QTimer.singleShot(0, edit)
    panel.open_studio()
    assert observed["pad"]
    assert panel.presets[0].as_dict() == original
    saved = panel.presets[panel.current]
    assert saved.name == "我的布纹画笔" and saved.size == 37.5 and saved.grain_type == "canvas"
    assert saved.opacity == 0.70 and saved.min_opacity == 0.33
    panel.set_param("hardness", 0.82)
    assert window.brush.size == 37.5
    panel.flush_save()
    restored, _ = brushes.load_library()
    assert any(b.as_dict() == saved.as_dict() for b in restored)
    exported = path.with_suffix(".pcbrush")
    assert brushes.export_brush(saved, str(exported))
    assert brushes.import_brushes(str(exported))[0].as_dict() == saved.as_dict()
    window._force_close = True
    window.close()


if __name__ == "__main__":
    app = QApplication([])
    apply_theme(app)
    with tempfile.TemporaryDirectory(prefix="udraw-brush-test-") as temp:
        root = Path(temp)
        path = root / "brushes.json"
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(root))
        brushes.user_file = lambda: str(path)
        verify_catalog()
        verify_migration(path)
        verify_symmetry()
        verify_editor(app, path)
    print("预设升降迁移、折叠原高度恢复、径向渲染像素一致、试画另存和重启读取通过")
