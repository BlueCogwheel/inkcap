"""Core delta-shear oblique geometry and metadata synchronization for Inkcap Serif."""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

Point2D = tuple[float, float]


@dataclass(frozen=True)
class ObliqueShearSpec:
    """Delta-shear italic geometry and metadata synchronization parameters."""

    theta_base_deg: float
    theta_eff_deg: float
    k_shear: float
    pivot_y: float
    dx_comp: float
    caret_slope_run: int
    caret_slope_rise: int
    post_italic_angle: float


def find_rational_caret_slope(
    theta_eff_deg: float,
    max_error_deg: float = 0.05,
) -> tuple[int, int]:
    """Find a rational (caretSlopeRun, caretSlopeRise) pair approximating theta_eff_deg."""
    if theta_eff_deg <= 0.0 or theta_eff_deg >= 90.0:
        raise ValueError(f"theta_eff_deg must be in (0, 90), got {theta_eff_deg}")
    if max_error_deg <= 0.0:
        raise ValueError(f"max_error_deg must be > 0, got {max_error_deg}")

    target_tan = math.tan(math.radians(theta_eff_deg))
    for max_denom in (64, 128, 256, 512, 1000, 4096):
        frac = Fraction(target_tan).limit_denominator(max_denom)
        run = max(1, frac.numerator)
        rise = max(1, frac.denominator)
        err = abs(math.degrees(math.atan(run / rise)) - theta_eff_deg)
        if err <= max_error_deg:
            return (run, rise)

    rise = 10000
    run = max(1, round(target_tan * rise))
    return (run, rise)


def compute_oblique_shear_spec(
    theta_base_deg: float,
    theta_eff_deg: float,
    x_height: float,
    stem_v: float,
) -> ObliqueShearSpec:
    """Compute delta-shear oblique parameters for a static serif italic style."""
    if not (5.0 <= theta_eff_deg <= 9.0):
        raise ValueError(
            f"theta_eff_deg must be within [5.0, 9.0] degrees, got {theta_eff_deg}"
        )
    if x_height <= 0.0:
        raise ValueError(f"x_height must be > 0, got {x_height}")
    if stem_v < 0.0:
        raise ValueError(f"stem_v must be >= 0, got {stem_v}")

    theta_eff_rad = math.radians(theta_eff_deg)
    theta_base_rad = math.radians(theta_base_deg)
    k_shear = math.tan(theta_eff_rad) - math.tan(theta_base_rad)
    pivot_y = x_height / 2.0
    dx_comp = 0.5 * stem_v * (1.0 / math.cos(theta_eff_rad) - 1.0)
    caret_slope_run, caret_slope_rise = find_rational_caret_slope(
        theta_eff_deg,
        max_error_deg=0.05,
    )
    post_italic_angle = -float(theta_eff_deg)
    return ObliqueShearSpec(
        theta_base_deg=float(theta_base_deg),
        theta_eff_deg=float(theta_eff_deg),
        k_shear=k_shear,
        pivot_y=pivot_y,
        dx_comp=dx_comp,
        caret_slope_run=caret_slope_run,
        caret_slope_rise=caret_slope_rise,
        post_italic_angle=post_italic_angle,
    )


def shear_point(x: float, y: float, k_shear: float, pivot_y: float) -> Point2D:
    """Apply pivot shear x' = x + k * (y - pivot_y) in font design units."""
    return (x + k_shear * (y - pivot_y), y)


def shear_anchor_x(x: float, y: float, k_shear: float, pivot_y: float = 0.0) -> int:
    """Shear a GPOS anchor X coordinate around pivot_y: round(x + k * (y - pivot_y))."""
    return int(round(x + k_shear * (y - pivot_y)))


def _lerp_pt(a: Point2D, b: Point2D, t: float) -> Point2D:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def split_cubic_at_t(
    p0: Point2D,
    p1: Point2D,
    p2: Point2D,
    p3: Point2D,
    t: float,
) -> tuple[tuple[Point2D, Point2D, Point2D, Point2D], tuple[Point2D, Point2D, Point2D, Point2D]]:
    """Split a cubic Bezier segment at parameter t in (0, 1) via de Casteljau."""
    p01 = _lerp_pt(p0, p1, t)
    p12 = _lerp_pt(p1, p2, t)
    p23 = _lerp_pt(p2, p3, t)
    p012 = _lerp_pt(p01, p12, t)
    p123 = _lerp_pt(p12, p23, t)
    p0123 = _lerp_pt(p012, p123, t)
    return ((p0, p01, p012, p0123), (p0123, p123, p23, p3))


def cubic_extrema_ts(
    p0: Point2D,
    p1: Point2D,
    p2: Point2D,
    p3: Point2D,
    eps: float = 1e-4,
) -> list[float]:
    """Return sorted interior t values in (eps, 1-eps) where B'(t) hits H/V extrema."""
    roots: list[float] = []
    for axis in (0, 1):
        c0, c1, c2, c3 = p0[axis], p1[axis], p2[axis], p3[axis]
        a = -c0 + 3.0 * c1 - 3.0 * c2 + c3
        b = 2.0 * (c0 - 2.0 * c1 + c2)
        c = c1 - c0
        if abs(a) < 1e-9:
            if abs(b) > 1e-9:
                t = -c / b
                if eps < t < 1.0 - eps:
                    roots.append(t)
        else:
            disc = b * b - 4.0 * a * c
            if disc >= 0.0:
                sqrt_disc = math.sqrt(disc)
                for sign in (-1.0, 1.0):
                    t = (-b + sign * sqrt_disc) / (2.0 * a)
                    if eps < t < 1.0 - eps:
                        roots.append(t)
    roots.sort()
    deduped: list[float] = []
    for r in roots:
        if not deduped or abs(r - deduped[-1]) > 1e-3:
            deduped.append(r)
    return deduped


def balance_tunni_cubic(
    p0: Point2D,
    p1: Point2D,
    p2: Point2D,
    p3: Point2D,
    min_ratio: float = 0.05,
    max_ratio: float = 0.95,
) -> tuple[Point2D, Point2D, Point2D, Point2D]:
    """Balance cubic handle lengths to the mean tangent-intersection ratio (Tunni rule)."""
    d1x, d1y = p1[0] - p0[0], p1[1] - p0[1]
    d2x, d2y = p2[0] - p3[0], p2[1] - p3[1]
    denom = d1x * d2y - d1y * d2x
    if abs(denom) < 1e-6:
        return (p0, p1, p2, p3)
    rx, ry = p3[0] - p0[0], p3[1] - p0[1]
    s = (rx * d2y - ry * d2x) / denom
    u = (rx * d1y - ry * d1x) / denom
    if s <= 1.0 or u <= 1.0:
        return (p0, p1, p2, p3)
    r1 = 1.0 / s
    r2 = 1.0 / u
    if not (min_ratio <= r1 <= max_ratio and min_ratio <= r2 <= max_ratio):
        return (p0, p1, p2, p3)
    r_avg = 0.5 * (r1 + r2)
    ix = p0[0] + s * d1x
    iy = p0[1] + s * d1y
    new_p1 = _lerp_pt(p0, (ix, iy), r_avg)
    new_p2 = _lerp_pt(p3, (ix, iy), r_avg)
    return (p0, new_p1, new_p2, p3)
