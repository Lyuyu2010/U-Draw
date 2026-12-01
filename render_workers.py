# -*- coding: utf-8 -*-
"""CPU layer compositing on disjoint rows of a premultiplied QImage."""
from concurrent.futures import ThreadPoolExecutor, wait
import ctypes
from functools import lru_cache
import os
from pathlib import Path
import sys

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from shiboken6 import VoidPtr
from layer_mask import masked_patch
from layer_blend import draw_layer

MAX_WORKERS = max(1, min(8, (os.cpu_count() or 1) // 2))
PARALLEL_PIXELS = 1_048_576
_pool = None


def _paint_layers(target, rect, clip, layers, offset=0, modes=None, masks=None):
    if modes is not None and any(isinstance(mode, str) for mode in modes):
        painter = QPainter(target)
        if clip is not None:
            painter.setClipRegion(clip)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.fillRect(rect, Qt.transparent)
        painter.end()
        for i, (image, opacity) in enumerate(layers):
            draw_layer(target, image, opacity, modes[i], rect, clip, masks[i] if masks else None)
        return
    painter = QPainter(target)
    try:
        painter.translate(0, -offset)
        if clip is not None:
            painter.setClipRegion(clip)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        first_covers_rect = bool(layers and modes is None and layers[0][1] == 1.0
                                 and layers[0][0].rect().contains(rect))
        if not first_covers_rect:
            painter.fillRect(rect, Qt.transparent)
        for i, (image, opacity) in enumerate(layers):
            if modes is not None:
                painter.setCompositionMode(modes[i])
            elif i or not first_covers_rect:
                painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setOpacity(opacity)
            mask = masks[i] if masks else None
            if mask is None:
                painter.drawImage(rect, image, rect)
                continue
            for y in range(rect.y(), rect.bottom() + 1, 768):
                for x in range(rect.x(), rect.right() + 1, 768):
                    tile = rect.intersected(QRect(x, y, 768, 768))
                    if clip is None or clip.intersects(tile):
                        painter.drawImage(tile.topLeft(), masked_patch(image, mask, tile))
    finally:
        painter.end()


@lru_cache(maxsize=1)
def _native_blend():
    if sys.platform != "win32":
        return None
    root = Path(__file__).resolve().parent
    path = root / "udraw_render.dll" if getattr(sys, "frozen", False) else root / "_build" / "udraw_render.dll"
    try:
        function = ctypes.CDLL(str(path)).udraw_composite
    except (AttributeError, OSError):
        return None
    function.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint),
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    function.restype = None
    return function


def available_workers():
    return MAX_WORKERS if _native_blend() is not None else 1


def composite_layers(target, rect, clip, layers, modes=None, masks=None):
    """Finish all raster work before the view or any edit can read the result."""
    pixels = rect.width() * rect.height()
    jobs = min(MAX_WORKERS, pixels // PARALLEL_PIXELS, rect.height() // 32)
    blend = _native_blend() if jobs >= 2 and len(layers) >= 2 else None
    if masks or modes is not None or blend is None or (clip is not None and clip.rectCount() > 1):
        _paint_layers(target, rect, clip, layers, modes=modes, masks=masks)
        return
    width, size = target.width(), target.size()
    if (target.format() != QImage.Format_ARGB32_Premultiplied
            or target.bytesPerLine() != width * 4 or target.devicePixelRatio() != 1.0
            or any(image.format() != target.format() or image.size() != size
                   or image.bytesPerLine() != target.bytesPerLine()
                   or image.devicePixelRatio() != 1.0
                   for image, _ in layers)):
        _paint_layers(target, rect, clip, layers)
        return

    # ctypes.CDLL runs the pixel loop without holding the Python GIL. Each
    # worker owns disjoint rows and every source lives until the workers join.
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="udraw-render")
    memory = target.bits()
    dest = int(VoidPtr(memory))
    addresses = (ctypes.c_void_p * len(layers))(
        *(int(VoidPtr(image.constBits())) for image, _ in layers))
    opacity = (ctypes.c_uint * len(layers))(
        *(min(255, int(min(1.0, amount) * 256) * 255 // 256) for _, amount in layers))
    pending = []
    rows = (rect.height() + jobs - 1) // jobs
    for y in range(rect.top(), rect.bottom() + 1, rows):
        pending.append(_pool.submit(blend, dest, addresses, opacity, len(layers),
                                    width, rect.left(), y, rect.width(),
                                    min(rows, rect.bottom() - y + 1)))
    wait(pending)
    for task in pending:
        task.result()
