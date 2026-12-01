# -*- coding: utf-8 -*-
"""PSD layer import, launcher, drag routing and safe first save."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from psd_tools import PSDImage
from psd_tools.api.layers import PixelLayer
from psd_tools.constants import BlendMode
from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFileDialog

import brushes
import dialogs
import preferences
from core import load_project
from main import app_icon
from main_window import MainWindow
from psd_export import export_psd
from psd_import import import_psd
from startup import StartWindow

app = QApplication([])
with TemporaryDirectory() as temporary:
    scratch = Path(temporary)
    preferences.settings = lambda: QSettings(str(scratch / "prefs.ini"), QSettings.IniFormat)
    MainWindow._qsettings = lambda self: preferences.settings()
    brushes.user_file = lambda: str(scratch / "brushes.json")
    project = scratch / "插画.PSD"
    psd = PSDImage.new("RGBA", (64, 48))
    PixelLayer.frompil(Image.new("RGBA", (64, 48), "white"), psd).name = "底色"
    group = psd.create_group(name="线稿")
    masked = PixelLayer.frompil(Image.new("RGBA", (12, 9), "#ff0000"), group, "描边",
                                top=4, left=3)
    masked.name = "描边"
    masked.opacity = 160
    mask = Image.new("L", (12, 9), 255)
    mask.paste(0, (0, 0, 5, 9))
    masked.create_mask(mask, top=4, left=3)
    hidden = PixelLayer.frompil(Image.new("RGBA", (7, 8), "blue"), psd, "草稿",
                                top=6, left=-2)
    hidden.name = "草稿"
    hidden.visible = False
    hidden.blend_mode = BlendMode.MULTIPLY
    group.name = "线稿"
    psd.save(project)
    original = project.read_bytes()

    doc, notice = import_psd(project)
    assert [layer.name for layer in doc.layers] == ["底色", "描边", "草稿"]
    assert doc.path is None and doc.modified and doc.w == 64 and doc.h == 48
    assert "混合模式" not in notice and doc.layers[2].blend == "正片叠底"
    assert doc.layers[1].opacity == 160 / 255
    assert doc.groups[doc.layers[1].group].name == "线稿"
    assert doc.layers[1].image.pixelColor(3, 4).alpha() == 255
    assert doc.layers[1].mask.image.pixelColor(3, 4) == QColor("black")
    assert doc.layers[1].image.pixelColor(12, 5) == QColor("red")
    assert not doc.layers[2].visible and doc.layers[2].off_pos.x() == -2
    assert doc.composite.pixelColor(4, 5) == QColor("white")

    exported = scratch / "udraw-export.psd"
    export_psd(doc, str(exported))
    roundtrip, _ = import_psd(exported)
    assert [layer.name for layer in roundtrip.layers] == ["底色", "描边", "草稿"]
    assert roundtrip.layers[2].blend == "正片叠底"
    assert roundtrip.layers[1].mask.image == doc.layers[1].mask.image
    assert roundtrip.composite == doc.composite

    flat = scratch / "flat.psd"
    PSDImage.new("RGB", (15, 11), color=(255, 0, 0)).save(flat)
    flattened, _ = import_psd(flat)
    assert len(flattened.layers) == 1 and flattened.layer.image.pixelColor(1, 1) == QColor("red")

    old_tell = dialogs.tell
    dialogs.tell = lambda *_args, **_kwargs: None
    welcome = StartWindow(app_icon())
    welcome.show()
    assert welcome.open_project_file(str(project))
    window = welcome.editor
    app.processEvents()
    assert window.preset_bar.DEFAULT_HEIGHT == 184
    assert 145 <= window.preset_bar.height() <= 205, window.preset_bar.height()
    assert window.open_project_file(str(project)) and len(window.docs) == 1

    class DropMime:
        def hasUrls(self):
            return True

        def urls(self):
            return [QUrl.fromLocalFile(str(flat))]

    paths = window.canvas._drop_files(DropMime())
    window._on_files_dropped(paths, window.canvas.view_center())
    assert len(window.docs) == 2 and window.doc.w == 15
    window._switch_doc(0)
    old_picker = QFileDialog.getSaveFileName
    QFileDialog.getSaveFileName = staticmethod(lambda *_: (str(scratch / "另存.ud"), ""))
    try:
        assert window.save_project()
    finally:
        QFileDialog.getSaveFileName = old_picker
        dialogs.tell = old_tell
    assert project.read_bytes() == original
    saved = load_project(scratch / "另存.ud")
    assert not any(layer.is_bg for layer in saved.layers)
    assert saved.layers[1].name == "描边"
    assert saved.layers[1].mask.image == doc.layers[1].mask.image
    window._force_close = True
    window.close()
    welcome.close()

print("OK PSD layers and group, mask, offsets, flat preview, open/drag/save and compact presets")
