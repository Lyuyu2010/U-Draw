# -*- coding: utf-8 -*-
"""Premultiplied pixel sampling and a continuous, piecewise-bilinear warp."""
import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPolygonF, QTransform

from lazynp import np


MESH_DIVISIONS = 3
MESH_SIDE = MESH_DIVISIONS + 1
MESH_COUNT = MESH_SIDE ** 2
ARGB = QImage.Format_ARGB32_Premultiplied


def image_pixels(image, write=False):
    memory = image.bits() if write else image.constBits()
    scanlines = np.frombuffer(memory, dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    return scanlines[:, :image.width() * 4].reshape(image.height(), image.width(), 4)


def sample_pixels(pixels, x, y, nearest=False):
    width, height = pixels.shape[1], pixels.shape[0]
    if nearest:
        ix = np.clip(np.floor(x).astype(np.int32), 0, width - 1)
        iy = np.clip(np.floor(y).astype(np.int32), 0, height - 1)
        return pixels[iy, ix]
    x = np.clip(x - .5, 0, width - 1)
    y = np.clip(y - .5, 0, height - 1)
    ix, iy = x.astype(np.int32), y.astype(np.int32)
    next_x, next_y = np.minimum(ix + 1, width - 1), np.minimum(iy + 1, height - 1)
    fx, fy = (x - np.floor(x))[..., None], (y - np.floor(y))[..., None]
    top = pixels[iy, ix] * (1 - fx) + pixels[iy, next_x] * fx
    bottom = pixels[next_y, ix] * (1 - fx) + pixels[next_y, next_x] * fx
    return np.rint(top * (1 - fy) + bottom * fy).astype(np.uint8)


def mesh_cells(points):
    for row in range(MESH_DIVISIONS):
        for col in range(MESH_DIVISIONS):
            first = row * MESH_SIDE + col
            yield row, col, (points[first], points[first + 1],
                             points[first + MESH_SIDE + 1], points[first + MESH_SIDE])


def mesh_bounds(points):
    xs, ys = zip(*((point.x(), point.y()) for point in points))
    return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def mesh_outline(points):
    n = MESH_SIDE
    return [points[i] for i in (*range(n), *range(2*n-1, n*n, n),
                                *range(n*n-2, n*n-n-1, -1), *range(n*n-2*n, 0, -n))]


def mesh_point(points, u, v):
    x, y = u * MESH_DIVISIONS, v * MESH_DIVISIONS
    col, row = min(MESH_DIVISIONS - 1, int(x)), min(MESH_DIVISIONS - 1, int(y))
    a = row * MESH_SIDE + col
    u, v = x - col, y - row
    return ((points[a] * (1-u) + points[a + 1] * u) * (1-v)
            + (points[a + MESH_SIDE] * (1-u) + points[a + MESH_SIDE + 1] * u) * v)


def valid_mesh(points):
    # Adjacent cells share edges. Reject folded cells so each has a single inverse.
    for _, _, cell in mesh_cells(points):
        for i in range(4):
            a, b, c = cell[i-2], cell[i-1], cell[i]
            ab, bc = b-a, c-b
            if ab.x() * bc.y() - ab.y() * bc.x() <= 1e-5:
                return False
    outline = mesh_outline(points)
    sides = list(zip(outline, outline[1:] + outline[:1]))

    def orientation(a, b, p):
        edge, offset = b-a, p-a
        return edge.x()*offset.y() - edge.y()*offset.x()

    for i, (a, b) in enumerate(sides):
        for j in range(i+2, len(sides) - (i == 0)):
            c, d = sides[j]
            if (max(a.x(), b.x()) < min(c.x(), d.x()) or max(c.x(), d.x()) < min(a.x(), b.x())
                    or max(a.y(), b.y()) < min(c.y(), d.y()) or max(c.y(), d.y()) < min(a.y(), b.y())):
                continue
            if orientation(a, b, c)*orientation(a, b, d) <= 0 and orientation(c, d, a)*orientation(c, d, b) <= 0:
                return False
    return True


def _inverse_cell(cell, x, y):
    a, b, c, d = cell
    dx, dy = x - a.x(), y - a.y()
    ex, ey = (b-a).x(), (b-a).y()
    fx, fy = (d-a).x(), (d-a).y()
    gx, gy = (c-b-d+a).x(), (c-b-d+a).y()
    det = ex*fy - ey*fx
    if abs(gx) + abs(gy) <= 1e-8:
        return (dx*fy - dy*fx) / det, (dy*ex - dx*ey) / det
    # Eliminate v from d = u*e + v*f + u*v*g. A convex cell has one
    # positive-Jacobian root, evaluated without subtracting nearly equal terms.
    a = ex*gy - ey*gx
    b = det - (dx*gy - dy*gx)
    c = dx*fy - dy*fx
    if abs(a) < 1e-8:
        u = c / np.maximum(b, 1e-8)
    else:
        root = np.sqrt(np.maximum(b*b + 4*a*c, 0))
        stable = 2*c / np.maximum(b + root, 1e-8)
        u = np.where(b >= 0, stable, (root - b) / (2*a))
    u = np.clip(u, 0, 1)
    fx, fy = fx + gx*u, fy + gy*u
    v = ((dx-ex*u)*fx + (dy-ey*u)*fy) / np.maximum(fx*fx + fy*fy, 1e-8)
    return u, np.clip(v, 0, 1)


def mesh_damage(before, after):
    dirty = QRectF()
    for (_, _, first), (_, _, second) in zip(mesh_cells(before), mesh_cells(after)):
        if first != second:
            dirty = dirty.united(mesh_bounds(first)).united(mesh_bounds(second))
    return dirty.toAlignedRect().adjusted(-2, -2, 2, 2) if not dirty.isEmpty() else QRect()


def warp_mesh_preview(source, points, clip, viewport_scale, *, pixel_art=False,
                      flip_h=False, flip_v=False):
    """Rasterize small destination patches with Qt while the pointer is held."""
    full = mesh_bounds(points).toAlignedRect()
    area = full.intersected(clip)
    if area.isEmpty():
        return QImage(), area
    step = max(1, math.ceil(1 / max(.05, viewport_scale)),
               math.ceil(max(full.width(), full.height()) / 820))
    left, top = area.left() // step, area.top() // step
    right, bottom = area.right() // step + 1, area.bottom() // step + 1
    result = QImage(right - left, bottom - top, ARGB)
    if result.isNull():
        raise MemoryError("无法分配网格变形预览")
    result.fill(Qt.transparent)
    painter = QPainter(result)
    try:
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, not pixel_art)
        # Four sub-patches per cell keep the quick preview close to the bilinear result.
        divisions = MESH_DIVISIONS * 2
        for row in range(divisions):
            for col in range(divisions):
                u, v = col / divisions, row / divisions
                end_u, end_v = (col + 1) / divisions, (row + 1) / divisions
                coords = [(u, v), (end_u, v), (end_u, end_v), (u, end_v)]
                quad = [mesh_point(points, x, y) for x, y in coords]
                if not mesh_bounds(quad).intersects(QRectF(area)):
                    continue
                target = QPolygonF([QPointF(p.x()/step-left, p.y()/step-top) for p in quad])
                origins = QPolygonF([QPointF((1-x if flip_h else x)*source.width(),
                                              (1-y if flip_v else y)*source.height()) for x,y in coords])
                transform = QTransform()
                if QTransform.quadToQuad(origins, target, transform):
                    painter.save()
                    shape = QPainterPath()
                    shape.addPolygon(target)
                    painter.setClipPath(shape)
                    painter.setTransform(transform)
                    src_rect = origins.boundingRect()
                    painter.drawImage(src_rect, source, src_rect)
                    painter.restore()
    finally:
        painter.end()
    return result, QRect(left*step, top*step, result.width()*step, result.height()*step)


def warp_mesh(source, points, clip, *, pixel_art=False, flip_h=False, flip_v=False, preview=False):
    bounds = mesh_bounds(points).toAlignedRect().intersected(clip)
    if bounds.isEmpty():
        return QImage(), bounds
    ratio = min(1., 1350 / max(bounds.width(), bounds.height())) if preview and not pixel_art else 1.
    width, height = max(1, math.ceil(bounds.width() * ratio)), max(1, math.ceil(bounds.height() * ratio))
    result = QImage(width, height, ARGB)
    if result.isNull():
        raise MemoryError("无法分配网格变形预览")
    result.fill(Qt.transparent)
    sx, sy = width / bounds.width(), height / bounds.height()
    local = [QPointF((p.x() - bounds.x()) * sx, (p.y() - bounds.y()) * sy) for p in points]
    source = source.convertToFormat(ARGB)
    src, dst = image_pixels(source), image_pixels(result, write=True)
    for row, col, cell in mesh_cells(local):
        area = mesh_bounds(cell).toAlignedRect().intersected(result.rect())
        if area.isEmpty():
            continue
        for yy in range(area.top(), area.bottom()+1, 192):
            for xx in range(area.left(), area.right()+1, 384):
                x1, y1 = min(xx+384, area.right()+1), min(yy+192, area.bottom()+1)
                x = np.arange(xx, x1, dtype=np.float32)[None, :] + .5
                y = np.arange(yy, y1, dtype=np.float32)[:, None] + .5
                inside = np.ones((y1-yy, x1-xx), dtype=bool)
                for i in range(4):
                    a, b = cell[i-1], cell[i]
                    inside &= (b.x()-a.x())*(y-a.y()) - (b.y()-a.y())*(x-a.x()) >= -1e-4
                if not inside.any():
                    continue
                ix, iy = np.broadcast_arrays(x, y)
                u, v = _inverse_cell(cell, ix[inside], iy[inside])
                u, v = (col+u)/MESH_DIVISIONS, (row+v)/MESH_DIVISIONS
                if flip_h:
                    u = 1 - u
                if flip_v:
                    v = 1 - v
                dst[yy:y1, xx:x1][inside] = sample_pixels(src, u*source.width(), v*source.height(), pixel_art)
    return result, bounds
