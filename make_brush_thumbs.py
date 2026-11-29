# -*- coding: utf-8 -*-
"""预生成内置笔刷缩略图和悬浮大图。"""
from pathlib import Path

from PySide6.QtWidgets import QApplication

import brushes
import core
import brush_thumbs


def generate(output):
    app = QApplication.instance() or QApplication([])
    for parent, path_for, width, height, scale in (
        ("brush_thumbs", brush_thumbs.thumb_path, brush_thumbs.THUMB_W,
         brush_thumbs.THUMB_H, brush_thumbs.THUMB_SS),
        ("brush_thumbs_popup", brush_thumbs.popup_path, brush_thumbs.POPUP_W,
         brush_thumbs.POPUP_H, brush_thumbs.POPUP_SS),
    ):
        directory = Path(output) / parent
        directory.mkdir(parents=True, exist_ok=True)
        for brush in brushes.DEFAULTS:
            path = directory / path_for(brush).name
            image = core.preview_image(brush, width, height, brush_thumbs.THUMB_COLOR, scale)
            if not image.save(str(path), "PNG"):
                raise OSError(f"无法写入画笔缩略图 {path}")
    return len(brushes.DEFAULTS)


if __name__ == "__main__":
    import sys
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    print("预生成缩略图和悬浮大图:", generate(output), "支画笔")
