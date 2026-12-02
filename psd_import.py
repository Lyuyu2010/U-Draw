# -*- coding: utf-8 -*-
"""Open Photoshop raster layer data as a new U Draw document."""
from pathlib import Path
import struct

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from layer_blend import PSD_BLEND_NAMES
from project_format import LEGACY_ANIMATION_NOTICE

PSD_LIMIT = 16384


def open_project_file(path):
    if Path(path).suffix.lower() == ".psd":
        return import_psd(path)
    from core import load_project
    doc = load_project(path)
    return doc, LEGACY_ANIMATION_NOTICE if getattr(doc, "legacy_animation_source", None) else ""


def _check_header(stream):
    header = stream.read(26)
    if len(header) != 26:
        raise ValueError("PSD 文件头不完整。")
    sig, version, channels, height, width, depth, _mode = struct.unpack(">4sH6xHIIHH", header)
    if sig != b"8BPS" or version != 1 or not 1 <= channels <= 56 or depth not in (1, 8, 16, 32):
        raise ValueError("文件不是有效的 Photoshop PSD。")
    if not (1 <= width <= PSD_LIMIT and 1 <= height <= PSD_LIMIT):
        raise ValueError(f"PSD 画布须在 {PSD_LIMIT} × {PSD_LIMIT} 像素以内。")
    stream.seek(0)
    return width, height


def _put_mask(target, psd_mask, doc, notes):
    from core import FORMAT_ARGB

    raster = psd_mask.topil(real=False)
    if raster is None:
        notes.add("无法读取像素图层蒙版")
        return
    if psd_mask.parameters is not None:
        notes.add("蒙版密度或羽化")
    if raster.width > PSD_LIMIT or raster.height > PSD_LIMIT:
        raise ValueError("像素图层蒙版超出尺寸上限。")
    data = psd_mask.data
    default = data.background_color
    mask = target.add_mask(default)
    mask.visible = not psd_mask.disabled
    gray = raster.convert("L")
    pixels = QImage(gray.tobytes(), gray.width, gray.height, gray.width, QImage.Format_Grayscale8)
    origin = QPoint(data.left, data.top)
    raster_rect = QRect(origin, pixels.size())
    bounds = mask.image.rect().united(raster_rect)
    if target.off is not None:
        bounds = bounds.united(QRect(target.off_pos, target.off.size()))
    if bounds.width() > PSD_LIMIT or bounds.height() > PSD_LIMIT:
        bounds = mask.image.rect()
        notes.add("画布外蒙版")
    whole = mask.image if bounds == mask.image.rect() else QImage(bounds.size(), FORMAT_ARGB)
    if whole.isNull():
        raise MemoryError("无法为 PSD 蒙版分配内存。")
    whole.fill(QColor(default, default, default))
    painter = QPainter(whole)
    painter.drawImage(origin - bounds.topLeft(), pixels)
    painter.end()
    if bounds != mask.image.rect():
        mask.set_ext(whole, bounds.topLeft(), doc.w, doc.h)


def _put_layer(doc, name, image, origin, group="", visible=True, opacity=1.0, blend="正常"):
    from core import FORMAT_ARGB, Layer

    target = QImage(doc.w, doc.h, FORMAT_ARGB)
    if target.isNull():
        raise MemoryError("无法为 PSD 图层分配内存。")
    target.fill(Qt.transparent)
    layer = Layer(name, doc.w, doc.h, image=target)
    layer.group = group
    layer.visible = visible
    layer.opacity = opacity
    layer.blend = blend
    if image is not None:
        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        data = rgba.tobytes()
        pixels = QImage(data, rgba.width, rgba.height, rgba.width * 4,
                        QImage.Format_RGBA8888)
        painter = QPainter(target)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.drawImage(origin, pixels)
        painter.end()
        if not target.rect().contains(pixels.rect().translated(origin)):
            layer.off = pixels.convertToFormat(FORMAT_ARGB)
            layer.off_pos = QPoint(origin)
        layer.has_content = True
    doc.layers.append(layer)
    return layer


def import_psd(path):
    from psd_tools import PSDImage
    from psd_tools.constants import BlendMode, Resource
    from core import Document, LayerGroup, MAX_LAYERS

    path = Path(path)
    with path.open("rb") as stream:
        width, height = _check_header(stream)
        psd = PSDImage.open(stream, max_alloc_bytes=1024 ** 3)

    leaves = [layer for layer in psd.descendants() if not layer.is_group()]
    if len(leaves) > MAX_LAYERS:
        raise ValueError(f"此 PSD 有 {len(leaves)} 个图层，U Draw 最多可打开 {MAX_LAYERS} 层。")
    resolution = psd.image_resources.get_data(Resource.RESOLUTION_INFO)
    ppi = round(resolution.horizontal / 65536) if resolution is not None else 300
    doc = Document(width, height, QColor(Qt.transparent), ppi=ppi)
    doc.layers.clear()
    notes = set()
    if psd.depth != 8:
        notes.add("色深转换为 8 位")
    if psd.color_mode.name != "RGB":
        notes.add("颜色模式转换为 RGB")

    def add_layer(layer, group="", visible=True, opacity=1.0):
        visible = visible and layer.visible
        opacity *= layer.opacity / 255
        blend = PSD_BLEND_NAMES.get(layer.blend_mode.value)
        if (blend is None and layer.blend_mode != BlendMode.PASS_THROUGH) or (
                layer.is_group() and blend not in (None, "正常")):
            notes.add("混合模式")
        if layer.clipping:
            notes.add("剪贴蒙版")
        if layer.has_vector_mask():
            notes.add("矢量蒙版")
        if layer.has_effects():
            notes.add("图层样式")
        if layer.is_group():
            if layer.has_mask():
                notes.add("图层组蒙版")
            # U Draw supports one group level. Preserve the outer group and
            # propagate nested visibility and opacity to its member layers.
            if group:
                notes.add("嵌套图层组")
            else:
                doc._gseq += 1
                group = f"g{doc._gseq}"
                container = LayerGroup(layer.name)
                container.visible, container.opacity = visible, opacity
                doc.groups[group] = container
                visible, opacity = True, 1.0
            for child in layer:
                add_layer(child, group, visible, opacity)
            return
        if layer.kind not in ("pixel", "type", "shape", "smartobject"):
            notes.add("调整或填充图层")
        if layer.kind in ("type", "shape", "smartobject"):
            notes.add("文字、形状或智能对象已栅格化")
        if layer.width > PSD_LIMIT or layer.height > PSD_LIMIT:
            raise ValueError(f"图层「{layer.name}」超出 {PSD_LIMIT} 像素上限。")
        target = _put_layer(doc, layer.name, layer.topil(), QPoint(layer.left, layer.top),
                            group, visible, opacity, blend or "正常")
        if layer.has_mask():
            _put_mask(target, layer.mask, doc, notes)

    for layer in psd:
        add_layer(layer)
    doc.prune_groups()
    if not any(layer.has_content for layer in doc.layers):
        preview = psd.topil()
        if preview is None:
            raise ValueError("PSD 里没有可读取的图层像素或合成图。")
        doc.layers.clear()
        doc.groups.clear()
        _put_layer(doc, "PSD 合成图", preview, QPoint())
        if leaves:
            notes.add("只读取到合成图")

    # Imported layers stay unlocked and can all be rearranged.
    doc.active = next((i for i in range(len(doc.layers) - 1, -1, -1)
                       if doc.layer_state(doc.layers[i])[0]), len(doc.layers) - 1)
    doc.title = path.stem
    doc.imported_from = str(path.resolve())
    doc.modified = True
    doc.recompose()
    notice = "部分 PSD 特性已转换或无法保留：" + "、".join(sorted(notes)) if notes else ""
    return doc, notice
