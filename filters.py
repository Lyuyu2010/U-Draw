# -*- coding: utf-8 -*-
"""U Draw - 滤镜（高斯模糊 / 像素化 / 黑白 / 线稿）

约定：每个滤镜都是「输入 QImage，输出一张新的 QImage」，**不碰文档、不记撤销**。
预览、选区裁剪、贴回、撤销都由主窗口负责 —— 这样滤镜本身可以单独测，
也不会出现「滤镜里偷偷改了图层」这种难查的问题。

每个滤镜带一组参数定义（PARAMS），主窗口据此生成滑杆：
    (参数名, 显示名, 最小值, 最大值, 默认值)

颜色通道说明：QImage.Format_ARGB32 在小端机器内存里是 B,G,R,A，
所以 `_to_arr` 取出来要换一次顺序，`_from_arr` 再换回去。
"""

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QImage, QPainter
from PIL import Image, ImageFilter

from lazynp import np
from layer_mask import masked_patch
from layer_blend import draw_layer


# ---------------------------------------------------------------- 转换
def _to_arr(img: QImage):
    """QImage → (h, w, 4) float32，通道顺序 RGBA，值域 0~255。"""
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=img.sizeInBytes())
    a = buf.reshape(h, img.bytesPerLine())[:, : w * 4].reshape(h, w, 4)
    # 小端 ARGB32：内存顺序 B,G,R,A
    return a[:, :, [2, 1, 0, 3]].astype(np.float32)


def _from_arr(arr):
    """(h, w, 4) float32 → QImage（越界值截断到 0~255）。"""
    h, w = arr.shape[:2]
    a = np.clip(np.rint(arr), 0.0, 255.0).astype(np.uint8)
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[:, :, 0] = a[:, :, 2]
    out[:, :, 1] = a[:, :, 1]
    out[:, :, 2] = a[:, :, 0]
    out[:, :, 3] = a[:, :, 3]
    img = QImage(out.data, w, h, w * 4, QImage.Format_ARGB32)
    return img.copy()          # 必须 copy：out 是临时内存，出函数就没了


# ---------------------------------------------------------------- 卷积 / 模糊
def _box(arr, r: int):
    """半径 r 的方框模糊（先横后竖），边界用边缘像素延拓。

    用累积和做滑动窗口：O(像素数)，和半径无关 —— 半径 40 也不会变慢。
    """
    if r < 1:
        return arr
    k = 2 * r + 1
    h, w, c = arr.shape

    pad = np.pad(arr, ((0, 0), (r, r), (0, 0)), mode="edge")
    csum = np.cumsum(pad, axis=1)
    zero = np.zeros((h, 1, c), dtype=csum.dtype)
    csum = np.concatenate([zero, csum], axis=1)
    tmp = (csum[:, k:, :] - csum[:, :-k, :]) / k

    pad = np.pad(tmp, ((r, r), (0, 0), (0, 0)), mode="edge")
    csum = np.cumsum(pad, axis=0)
    zero = np.zeros((1, w, c), dtype=csum.dtype)
    csum = np.concatenate([zero, csum], axis=0)
    return (csum[k:, :, :] - csum[:-k, :, :]) / k


def _luma(arr):
    return arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114


def _to_gray(arr, v):
    """把亮度图 v 写进 RGB，alpha 保持原样。"""
    out = arr.copy()
    for ch in range(3):
        out[:, :, ch] = v
    return out


# ---------------------------------------------------------------- 滤镜
def gaussian_blur(img: QImage, radius: float = 4) -> QImage:
    """Blur premultiplied channels together to keep transparent edges saturated."""
    src = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    w, h = src.width(), src.height()
    # Treat the BGRA bytes as four independent channels. Gaussian blur treats
    # them identically, so the conversion needs no channel swap.
    raster = Image.frombytes("RGBA", (w, h), src.constBits().tobytes(),
                             "raw", "RGBA", src.bytesPerLine())
    out = raster.filter(ImageFilter.GaussianBlur(max(.12, radius / 1.75))).tobytes()
    return QImage(out, w, h, w * 4, QImage.Format_ARGB32_Premultiplied).copy()


def pixelate(img: QImage, size: int = 10) -> QImage:
    """像素化：按 size×size 取块平均，再放大回去。"""
    arr = _to_arr(img)
    h, w = arr.shape[:2]
    s = max(2, int(size))
    hh, ww = (h // s) * s, (w // s) * s
    if hh < s or ww < s:
        return img.copy()
    small = arr[:hh, :ww].reshape(hh // s, s, ww // s, s, 4).mean(axis=(1, 3))
    out = arr.copy()
    out[:hh, :ww] = np.repeat(np.repeat(small, s, axis=0), s, axis=1)
    return _from_arr(out)


def black_white(img: QImage, contrast: int = 100) -> QImage:
    """黑白：按亮度去色，再绕 128 中灰拉对比度（contrast 传百分数）。"""
    arr = _to_arr(img)
    c = max(10, int(contrast)) / 100.0
    v = (_luma(arr) - 128.0) * c + 128.0
    return _from_arr(_to_gray(arr, v))


def _line_blur(values, weights):
    """用可分离的二项式核近似高斯，边缘延拓。"""
    radius = len(weights) // 2
    width = values.shape[1]
    padded = np.pad(values, ((0, 0), (radius, radius)), mode="edge")
    row = sum(w * padded[:, i:i + width] for i, w in enumerate(weights)) / sum(weights)
    height = values.shape[0]
    padded = np.pad(row, ((radius, radius), (0, 0)), mode="edge")
    return sum(w * padded[i:i + height] for i, w in enumerate(weights)) / sum(weights)


def _line_response(bgra):
    alpha = bgra[..., 3].astype(np.float32)
    luma = (bgra[..., 0] * np.float32(.114) + bgra[..., 1] * np.float32(.587)
            + bgra[..., 2] * np.float32(.299))
    # RGB 已预乘 alpha，在白纸上计算亮度，同时单独检测透明度的边。
    white_luma = luma + (255.0 - alpha)
    narrow = _line_blur(white_luma, (1, 2, 1))
    broad = _line_blur(white_luma, (1, 6, 15, 20, 15, 6, 1))
    dark = np.maximum((broad - narrow) * 1.2, (narrow - white_luma) * .64)

    # 亮度接近但颜色不同的区域，靠色差补上轮廓。亮暗边只在线条暗侧取主要响应。
    color_edge = np.zeros(alpha.shape, dtype=np.float32)
    for ch in (0, 2):
        chroma = bgra[..., ch] - luma
        soft = _line_blur(chroma, (1, 2, 1))
        np.maximum(color_edge, np.abs(chroma - soft), out=color_edge)
    silhouette = alpha - _line_blur(alpha, (1, 4, 6, 4, 1))
    return np.maximum(np.maximum(dark, color_edge * .62), silhouette * .65)


def has_transparency(img: QImage) -> bool:
    if not img.hasAlphaChannel():
        return False
    src = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    data = np.frombuffer(src.constBits(), dtype=np.uint8).reshape(src.height(), src.bytesPerLine())
    alpha = data[:, 3:src.width() * 4:4]
    return int(alpha.min()) != 255


def line_art(img: QImage, strength: int = 60, *, paper=None) -> QImage:
    """提取暗线和轮廓。实底用白纸，透明图层输出可叠加的黑线。"""
    source = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    w, h = source.width(), source.height()
    data = np.frombuffer(source.constBits(), dtype=np.uint8).reshape(h, source.bytesPerLine())
    bgra = data[:, :w * 4].reshape(h, w, 4)
    if paper is None:
        paper = bool(np.all(bgra[..., 3] == 255))
    output = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    if output.isNull():
        raise MemoryError("无法分配线稿图像")
    pixels = np.frombuffer(output.bits(), dtype=np.uint8).reshape(h, output.bytesPerLine())
    pixels = pixels[:, :w * 4].reshape(h, w, 4)
    strength = max(1, min(100, int(strength))) / 100.0
    threshold = 13.0 - 12.0 * strength
    gain = 2.8 + 15.0 * strength
    # 分块时留出与卷积半径匹配的邻域，大图的临时数组大小随块大小变化。
    block, pad = 512, 3
    for y in range(0, h, block):
        bottom, top = min(h, y + block), max(0, y - pad)
        for x in range(0, w, block):
            right, left = min(w, x + block), max(0, x - pad)
            vicinity = bgra[top:min(h, bottom + pad), left:min(w, right + pad)]
            response = _line_response(vicinity)[y - top:bottom - top, x - left:right - left]
            ink = np.clip((response - threshold) * gain + 0.5, 0, 255).astype(np.uint8)
            dest = pixels[y:bottom, x:right]
            if paper:
                dest[..., :3] = (255 - ink)[..., None]
                dest[..., 3] = 255
            else:
                dest[..., :3] = 0
                dest[..., 3] = np.minimum(ink, bgra[y:bottom, x:right, 3])
    return output


# ---------------------------------------------------------------- 注册表
def _color_adjustment(img, operation, pad=0):
    """Work in bounded tiles, preserving the original coverage at transparent edges."""
    source = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    w, h = source.width(), source.height()
    pixels = np.frombuffer(source.constBits(), dtype=np.uint8).reshape(h, w, 4)
    output = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    if output.isNull():
        raise MemoryError("无法分配滤镜结果")
    dest = np.frombuffer(output.bits(), dtype=np.uint8).reshape(h, w, 4)
    for y in range(0, h, 512):
        top, bottom = max(0, y - pad), min(h, y + 512)
        for x in range(0, w, 512):
            left, right = max(0, x - pad), min(w, x + 512)
            tile = pixels[top:min(h, bottom + pad), left:min(w, right + pad)].astype(np.float32)
            alpha = tile[..., 3:4]
            straight = tile[..., :3] * (255 / np.maximum(1, alpha))
            adjusted = operation(straight, tile)
            rect = np.s_[y - top:bottom - top, x - left:right - left]
            dest[y:bottom, x:right, :3] = np.rint(np.clip(adjusted[rect], 0, 255)
                                                  * alpha[rect] / 255).astype(np.uint8)
            dest[y:bottom, x:right, 3] = pixels[y:bottom, x:right, 3]
    return output


def sharpen(img, strength=60, radius=2):
    strength = max(0, min(300, int(strength))) / 100
    radius = max(1, min(12, int(radius)))

    def unsharp(color, premultiplied):
        blurred = _box(premultiplied, radius)
        neighbor = blurred[..., :3] * (255 / np.maximum(blurred[..., 3:4], .01))
        return color + (color - neighbor) * strength

    return _color_adjustment(img, unsharp, pad=radius)


def brightness_contrast(img, brightness=0, contrast=0):
    return _color_adjustment(img, lambda color, _: (
        (color - 127.5) * (1 + contrast / 100) + 127.5 + brightness * 2.55))


def saturation(img, amount=20):
    def adjust(color, _):
        luma = (color[..., 0] * .114 + color[..., 1] * .587 + color[..., 2] * .299)[..., None]
        return luma + (color - luma) * (1 + amount / 100)
    return _color_adjustment(img, adjust)


def sepia(img, strength=60):
    def adjust(color, _):
        b, g, r = (color[..., i] for i in range(3))
        tinted = np.stack((.272*r + .534*g + .131*b, .349*r + .686*g + .168*b,
                           .393*r + .769*g + .189*b), axis=2)
        return color + (tinted - color) * (strength / 100)
    return _color_adjustment(img, adjust)


# (key, 显示名, 函数, 参数定义)
FILTERS = (
    ("blur", "高斯模糊", gaussian_blur,
     (("radius", "半径", 1, 30, 4),)),
    ("pixelate", "像素化", pixelate,
     (("size", "块大小", 2, 40, 10),)),
    ("bw", "黑白", black_white,
     (("contrast", "对比度", 30, 300, 100),)),
    ("line_art", "线稿", line_art,
     (("strength", "强度", 1, 100, 60),)),
    ("sharpen", "锐化", sharpen,
     (("strength", "强度", 0, 300, 60), ("radius", "半径", 1, 12, 2))),
    ("brightness_contrast", "亮度／对比度", brightness_contrast,
     (("brightness", "亮度", -100, 100, 0), ("contrast", "对比度", -100, 100, 0))),
    ("saturation", "饱和度", saturation, (("amount", "饱和度", -100, 100, 20),)),
    ("sepia", "棕褐色", sepia, (("strength", "强度", 0, 100, 60),)),
)

_BY_KEY = {k: f for k, _n, f, _p in FILTERS}
_LABEL = {k: n for k, n, _f, _p in FILTERS}
_PARAMS = {k: p for k, _n, _f, p in FILTERS}


def label_for(key: str) -> str:
    return _LABEL.get(key, key)


def resolve(key_or_label: str):
    """key 或显示名都认，认不出来返回 None。

    有这个是因为调用方很容易把「黑白」这种显示名当 key 传进来 ——
    之前那样会静默返回原图，看着就是「点了没反应」。
    """
    if key_or_label in _BY_KEY:
        return key_or_label
    for k in _BY_KEY:
        n = _LABEL[k]
        if n == key_or_label:
            return k
    return None


def params_for(key: str):
    """这个滤镜的参数定义；未知 key 返回空元组。"""
    return _PARAMS.get(key, ())


def default_params(key: str) -> dict:
    return {p[0]: p[4] for p in params_for(key)}


def apply_filter(key: str, img: QImage, **params) -> QImage:
    """按 key 跑一个滤镜。未知 key 原样返回，不抛异常（菜单项手滑也不该崩）。"""
    fn = _BY_KEY.get(key)
    if fn is None or img is None or img.isNull():
        return img
    kw = default_params(key)
    for k, v in params.items():
        if k in kw or (key == "line_art" and k == "paper"):
            kw[k] = v
    return fn(img, **kw)


FILTER_PREVIEW_PIXELS = 4_000_000
FILTER_TILE = 768
_FORMAT = QImage.Format_ARGB32_Premultiplied


def apply_large_filter(key, source, rect, selection, params):
    """Apply at full resolution without full-resolution convolution scratch buffers."""
    out = source.copy()
    if out.isNull():
        raise MemoryError("无法分配滤镜图层")
    painter = QPainter(out)
    painter.setCompositionMode(QPainter.CompositionMode_Source)
    if selection is not None:
        painter.setClipPath(selection)
    area = rect.adjusted(-64, -64, 64, 64).intersected(source.rect())
    try:
        for y in range(rect.top(), rect.bottom() + 1, FILTER_TILE):
            for x in range(rect.left(), rect.right() + 1, FILTER_TILE):
                block = QRect(x, y, FILTER_TILE, FILTER_TILE).intersected(rect)
                context = block.adjusted(-64, -64, 64, 64).intersected(area)
                if key == "pixelate":
                    size = params["size"]
                    context.setLeft(area.x() + (block.x() - area.x()) // size * size)
                    context.setTop(area.y() + (block.y() - area.y()) // size * size)
                result = apply_filter(key, source.copy(context), **params)
                if result.isNull():
                    raise MemoryError("无法分配滤镜区块")
                painter.drawImage(block, result, block.translated(-context.topLeft()))
    finally:
        painter.end()
    return out


def filter_view_preview(key, params, snapshot, previous_sources):
    """Composite a bounded preview patch from read-only image snapshots."""
    view, work, layers = snapshot
    count = len(layers)
    limit = max(512, round(1152 / max(1, count) ** .35))
    scale = min(1., limit / max(work.width(), work.height()))
    size = QSize(max(1, round(work.width() * scale)), max(1, round(work.height() * scale)))
    output = QImage(size, _FORMAT)
    if output.isNull():
        raise MemoryError("无法分配滤镜预览")
    output.fill(Qt.transparent)
    cache = []

    def sample_patch(image):
        if scale == 1:
            return image.copy(work)
        if work == image.rect():
            return image.scaled(size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        patch = QImage(size, _FORMAT)
        if patch.isNull():
            raise MemoryError("无法分配滤镜取样")
        sample = QPainter(patch)
        sample.setCompositionMode(QPainter.CompositionMode_Source)
        sample.setRenderHint(QPainter.SmoothPixmapTransform)
        sample.drawImage(QRectF(patch.rect()), image, QRectF(work))
        sample.end()
        return patch

    for index, (image, opacity, mode, apply, mask) in enumerate(layers):
        if previous_sources:
            src, mask_sample = previous_sources[index]
        else:
            src = sample_patch(image)
            mask_sample = sample_patch(mask) if mask is not None else None
        cache.append((src, mask_sample))
        layer = src
        if apply:
            settings = params.copy()
            if key == "blur":
                settings["radius"] *= scale
            elif key == "pixelate":
                settings["size"] = max(2, round(settings["size"] * scale))
            elif key == "line_art":
                settings["paper"] = not has_transparency(src)
            layer = apply_filter(key, src, **settings)
            if layer.isNull():
                raise MemoryError("无法生成滤镜预览")
        if mask_sample is not None:
            layer = masked_patch(layer, mask_sample, layer.rect())
        draw_layer(output, layer, opacity, mode)
    return output, work, view, cache
