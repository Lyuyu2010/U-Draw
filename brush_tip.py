# -*- coding: utf-8 -*-
"""Self-contained image tips for the brush library and brush pack files."""
import base64
import binascii
from functools import lru_cache

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter

from lazynp import np


CUSTOM_TIPS = {"custom_shape": "自定义形状", "custom_stamp": "原色印章"}
MAX_TIP_EDGE = 256
MAX_TIP_TEXT = 420_000


def import_tip(path, kind):
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid():
        raise ValueError("无法读取这张图片")
    if max(size.width(), size.height()) > MAX_TIP_EDGE:
        reader.setScaledSize(size.scaled(QSize(MAX_TIP_EDGE, MAX_TIP_EDGE), Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())
    if max(image.width(), image.height()) > MAX_TIP_EDGE:
        image = image.scaled(MAX_TIP_EDGE, MAX_TIP_EDGE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.frombuffer(rgba.bits(), dtype=np.uint8).reshape(rgba.height(), rgba.width(), 4)
    alpha = pixels[..., 3]
    if kind == "custom_shape":
        if np.all(alpha == 255):
            values = pixels[..., :3].astype(np.float32)
            alpha[:] = (255 - values @ np.array([.299, .587, .114], dtype=np.float32) + .5).astype(np.uint8)
        pixels[..., :3] = 255
    if not alpha.any():
        raise ValueError("图片没有可见的笔尖。自定义形状可用透明底 PNG，或白底深色图案。")
    rows = np.flatnonzero(alpha.any(axis=1))
    cols = np.flatnonzero(alpha.any(axis=0))
    # A large transparent margin otherwise consumes most of the brush diameter.
    left, right = int(cols[0]), int(cols[-1])
    top, bottom = int(rows[0]), int(rows[-1])
    rgba = rgba.copy(left, top, right - left + 1, bottom - top + 1)
    buffer = QBuffer()
    if not buffer.open(QIODevice.WriteOnly) or not rgba.save(buffer, "PNG"):
        raise ValueError("无法保存笔尖图片")
    return base64.b64encode(bytes(buffer.data())).decode("ascii")


@lru_cache(maxsize=24)
def read_tip(data):
    if not isinstance(data, str) or not 0 < len(data) <= MAX_TIP_TEXT:
        return QImage()
    try:
        binary = QByteArray(base64.b64decode(data, validate=True))
    except (ValueError, binascii.Error):
        return QImage()
    buffer = QBuffer()
    buffer.setData(binary)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer, b"png")
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > MAX_TIP_EDGE:
        return QImage()
    return reader.read().convertToFormat(QImage.Format_ARGB32_Premultiplied)


@lru_cache(maxsize=40)
def stamp_image(data, rgba=None):
    source = read_tip(data)
    if source.isNull():
        return source
    side = max(source.width(), source.height())
    stamp = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
    stamp.fill(Qt.transparent)
    painter = QPainter(stamp)
    painter.drawImage((side - source.width()) // 2, (side - source.height()) // 2, source)
    if rgba is not None:
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(stamp.rect(), QColor.fromRgba(rgba))
    painter.end()
    return stamp
