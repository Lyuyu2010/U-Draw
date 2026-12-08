"""User calibration for physical pen samples. Coordinates are normalized."""
from dataclasses import dataclass
from math import isfinite


LINEAR = ((1 / 3, 1 / 3), (2 / 3, 2 / 3))
CURVES = {
    "轻柔": ((.24, .46), (.62, .84)),
    "线性": LINEAR,
    "偏硬": ((.38, .16), (.76, .54)),
}


@dataclass(frozen=True)
class TabletProfile:
    points: tuple = LINEAR
    size_range: tuple | None = None  # Percentages of the nominal brush diameter

    @classmethod
    def from_data(cls, raw):
        if not isinstance(raw, dict):
            return cls()
        try:
            (x1, y1), (x2, y2) = raw.get("points", LINEAR)
            if not (.02 <= x1 and x1 + .019999 <= x2 <= .98 and 0 <= y1 <= y2 <= 1):
                raise ValueError
            points = ((float(x1), float(y1)), (float(x2), float(y2)))
        except (TypeError, ValueError, OverflowError):
            points = LINEAR
        try:
            low, high = raw["size_range"]
            size_range = (int(low), int(high)) if 0 <= low <= high <= 100 and high >= 1 else None
        except (KeyError, ValueError, TypeError, OverflowError):
            size_range = None
        return cls(points, size_range)

    def as_dict(self):
        return {"points": self.points, "size_range": self.size_range}

    def contact_pressure(self, raw):
        # The stroke sampler reserves literal zero for lift-off. A flat curve
        # at the bottom still draws at the configured light-contact diameter.
        return max(1e-9, self.map(raw)) if raw > 0 else 0.

    def map(self, raw):
        if not isfinite(raw) or raw <= 0:
            return 0.
        if raw >= 1:
            return 1.
        if self.points == LINEAR:
            return raw
        # Monotone cubic Hermite interpolation passes through both handles.
        # Harmonic slopes keep flat intervals flat and avoid pressure reversals.
        (x1, y1), (x2, y2) = self.points
        a, b, c = y1 / x1, (y2 - y1) / (x2 - x1), (1 - y2) / (1 - x2)
        m1 = 2 * a * b / (a + b) if a + b else 0
        m2 = 2 * b * c / (b + c) if b + c else 0
        if raw < x1:
            x, width, y, end, left, right = 0., x1, 0., y1, a, m1
        elif raw < x2:
            x, width, y, end, left, right = x1, x2 - x1, y1, y2, m1, m2
        else:
            x, width, y, end, left, right = x2, 1 - x2, y2, 1., m2, c
        t = (raw - x) / width
        return y + (end - y) * t*t*(3 - 2*t) + width*t*(1-t)*((1-t)*left - t*right)
