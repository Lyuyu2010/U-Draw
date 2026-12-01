"""Raster mask coverage for the compositor and layered image formats."""

from PySide6.QtGui import QImage, QPainter

from lazynp import np


def mask_coverage(mask, rect):
    stride = mask.bytesPerLine()
    rows = np.frombuffer(mask.constBits(), dtype=np.uint8).reshape(mask.height(), stride)
    pixels = rows[rect.y():rect.y() + rect.height(),
                  rect.x() * 4:(rect.x() + rect.width()) * 4]
    # In a premultiplied neutral mask, transparency is uncovered (white).
    return 255 - (pixels[:, 3::4] - pixels[:, 0::4])


def masked_patch(image, mask, image_rect, mask_rect=None):
    patch = image.copy(image_rect)
    if mask is None or patch.isNull():
        return patch
    coverage = mask_coverage(mask, image_rect if mask_rect is None else mask_rect)
    if coverage.size == 0 or (coverage == 255).all():
        return patch
    width, height = patch.width(), patch.height()
    stride = (width + 3) & ~3
    rows = np.zeros((height, stride), dtype=np.uint8)
    rows[:, :width] = coverage
    alpha = QImage(rows.data, width, height, stride, QImage.Format_Alpha8)
    painter = QPainter(patch)
    painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    painter.drawImage(0, 0, alpha)
    painter.end()
    return patch
