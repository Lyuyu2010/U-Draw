"""Exercise both image-tip buttons and round-trip the selected brush."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from brush_studio import BrushStudio
from brush_tip import read_tip
from core import Brush
from panels import BrushPanel


app = QApplication([])

with TemporaryDirectory() as path:
    folder = Path(path)
    png = folder / "stamp.png"
    jpg = folder / "shape.jpg"
    image = QImage(160, 160, QImage.Format_RGBA8888)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.fillRect(72, 67, 22, 20, QColor("blue"))
    painter.end()
    assert image.save(str(png))
    image.fill(Qt.white)
    painter = QPainter(image)
    painter.fillRect(40, 40, 80, 80, QColor("black"))
    painter.end()
    assert image.save(str(jpg), "JPEG", 100)

    studio = BrushStudio(Brush(mode="erase", name="Test"), QColor("red"), BrushPanel.GROUPS,
                         {}, create=True)
    studio.show()
    load = QFileDialog.getOpenFileName
    try:
        QFileDialog.getOpenFileName = lambda *_: (str(jpg), "")
        studio.import_image_tip("custom_shape")
        shape = studio.draft.tip_png
        assert studio.controls["kind"].currentData() == "custom_shape"
        assert "shape.jpg" in studio.tip_status.text() and studio.save_button.isEnabled()
        combo = studio.controls["kind"]
        combo.setCurrentIndex(combo.findData("custom_stamp"))
        assert studio.draft.tip_png == "" and not studio.save_button.isEnabled()

        QFileDialog.getOpenFileName = lambda *_: (str(png), "")
        studio.import_image_tip("custom_stamp")
        stamp = studio.draft.tip_png
        tip = read_tip(stamp)
        assert (tip.width(), tip.height()) == (22, 20)
        assert studio.draft.mode == "paint" and "stamp.png" in studio.tip_status.text()
        assert tip.pixelColor(5, 5) == QColor("blue")
        assert studio.save_button.isEnabled() and studio.tip_preview.isVisible()
        for kind, data, spacing in (("custom_shape", shape, .08), ("custom_stamp", stamp, .9)):
            combo.setCurrentIndex(combo.findData(kind))
            assert studio.draft.tip_png == data and studio.draft.spacing == spacing
            assert studio.save_button.isEnabled()
        QTest.mouseClick(studio.pad, Qt.LeftButton, pos=QPoint(100, 70))
        assert studio.pad.layer.image.pixelColor(100, 70) == QColor("blue")
        restored = Brush.from_dict(studio.draft.as_dict())
        assert restored.kind == "custom_stamp" and read_tip(restored.tip_png) == tip
    finally:
        QFileDialog.getOpenFileName = load
        studio.close()

print("PNG color stamp, JPG shape, separate image tips, live drawing and brush round trip OK")
