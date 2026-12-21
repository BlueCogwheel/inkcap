"""Core geometry and validation contracts for Inkcap Sans small caps and bowls."""

from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_SC_HEIGHT_RATIO: float = 1.07
DEFAULT_SC_WIDTH_SCALE: float = 1.075
DEFAULT_SC_STEM_RATIO: float = 0.93
DEFAULT_SC_SIDEBEARING_BOOST_PCT: float = 8.0
DEFAULT_SC_TRACKING_RATIO_UPM: float = 0.01

MIN_SC_HEIGHT_RATIO: float = 1.05
MAX_SC_HEIGHT_RATIO: float = 1.12
MIN_SC_WIDTH_SCALE: float = 1.05
MAX_SC_WIDTH_SCALE: float = 1.10
MIN_SC_STEM_RATIO: float = 0.90
MAX_SC_STEM_RATIO: float = 0.96
MIN_SC_SIDEBEARING_BOOST_PCT: float = 5.0
MAX_SC_SIDEBEARING_BOOST_PCT: float = 12.0

MIN_OVERSHOOT_PCT: float = 2.0
MAX_OVERSHOOT_PCT: float = 3.0
MIN_RELIEF_PCT: float = 59.0
MAX_RELIEF_PCT: float = 87.0


@dataclass(frozen=True)
class SmallCapSpec:
    """Optically thickened true smcp/c2sc transformation parameters."""

    height_ratio_to_xheight: float
    width_scale: float
    stem_ratio_to_uc: float
    sidebearing_boost_pct: float
    target_height: float
    uc_stem: float
    target_stem: float
    tracking_ratio_upm: float
    scale_x: float
    scale_y: float
    dx_comp: float
    dy_comp: float


def compute_small_cap_transform(
    x_height: float,
    cap_height: float,
    uc_stem: float,
    *,
    height_ratio_to_xheight: float = DEFAULT_SC_HEIGHT_RATIO,
    width_scale: float = DEFAULT_SC_WIDTH_SCALE,
    stem_ratio_to_uc: float = DEFAULT_SC_STEM_RATIO,
    sidebearing_boost_pct: float = DEFAULT_SC_SIDEBEARING_BOOST_PCT,
    tracking_ratio_upm: float = DEFAULT_SC_TRACKING_RATIO_UPM,
) -> SmallCapSpec:
    """Compute optically thickened small-cap transform parameters.

    Prevents raw unthickened scaled uppercase glyphs by computing anisotropic
    elliptical-pen stem restoration deltas targeting 90-96% of uppercase stem weight.
    """
    for label, value in (
        ("x_height", x_height),
        ("cap_height", cap_height),
        ("uc_stem", uc_stem),
        ("height_ratio_to_xheight", height_ratio_to_xheight),
        ("width_scale", width_scale),
        ("stem_ratio_to_uc", stem_ratio_to_uc),
        ("sidebearing_boost_pct", sidebearing_boost_pct),
        ("tracking_ratio_upm", tracking_ratio_upm),
    ):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite, got {value!r}")

    if x_height <= 0.0:
        raise ValueError(f"x_height must be > 0, got {x_height}")
    if cap_height <= x_height:
        raise ValueError(f"cap_height ({cap_height}) must be > x_height ({x_height})")
    if uc_stem <= 0.0:
        raise ValueError(f"uc_stem must be > 0, got {uc_stem}")

    if not (MIN_SC_HEIGHT_RATIO <= height_ratio_to_xheight <= MAX_SC_HEIGHT_RATIO):
        raise ValueError(
            f"height_ratio_to_xheight must be in "
            f"[{MIN_SC_HEIGHT_RATIO}, {MAX_SC_HEIGHT_RATIO}], got {height_ratio_to_xheight}"
        )
    if not (MIN_SC_WIDTH_SCALE <= width_scale <= MAX_SC_WIDTH_SCALE):
        raise ValueError(
            f"width_scale must be in [{MIN_SC_WIDTH_SCALE}, {MAX_SC_WIDTH_SCALE}], "
            f"got {width_scale}"
        )
    if not (MIN_SC_STEM_RATIO <= stem_ratio_to_uc <= MAX_SC_STEM_RATIO):
        raise ValueError(
            f"stem_ratio_to_uc must be in [{MIN_SC_STEM_RATIO}, {MAX_SC_STEM_RATIO}], "
            f"got {stem_ratio_to_uc}"
        )
    if not (MIN_SC_SIDEBEARING_BOOST_PCT <= sidebearing_boost_pct <= MAX_SC_SIDEBEARING_BOOST_PCT):
        raise ValueError(
            f"sidebearing_boost_pct must be in "
            f"[{MIN_SC_SIDEBEARING_BOOST_PCT}, {MAX_SC_SIDEBEARING_BOOST_PCT}], "
            f"got {sidebearing_boost_pct}"
        )
    if tracking_ratio_upm < 0.0:
        raise ValueError(f"tracking_ratio_upm must be >= 0, got {tracking_ratio_upm}")

    target_height = height_ratio_to_xheight * x_height
    scale_y = target_height / cap_height
    scale_x = scale_y * width_scale
    target_stem = stem_ratio_to_uc * uc_stem
    dx_comp = max(0.0, 0.5 * (target_stem - uc_stem * scale_x))
    dy_comp = max(0.0, 0.5 * (target_stem - uc_stem * scale_y))

    return SmallCapSpec(
        height_ratio_to_xheight=height_ratio_to_xheight,
        width_scale=width_scale,
        stem_ratio_to_uc=stem_ratio_to_uc,
        sidebearing_boost_pct=sidebearing_boost_pct,
        target_height=target_height,
        uc_stem=uc_stem,
        target_stem=target_stem,
        tracking_ratio_upm=tracking_ratio_upm,
        scale_x=scale_x,
        scale_y=scale_y,
        dx_comp=dx_comp,
        dy_comp=dy_comp,
    )


def validate_bowl_overshoot_and_relief(
    overshoot_pct: float,
    relief_pct: float,
    m_vertex_y: float,
) -> list[str]:
    """Validate rounded-bowl overshoot (2-3%), bowl-join relief (59-87%), and M vertex >= 0."""
    errors: list[str] = []

    if not math.isfinite(overshoot_pct):
        errors.append(f"overshoot_pct must be finite, got {overshoot_pct!r}")
    elif not (MIN_OVERSHOOT_PCT <= overshoot_pct <= MAX_OVERSHOOT_PCT):
        errors.append(
            f"Rounded-bowl overshoot {overshoot_pct:.2f}% is outside "
            f"[{MIN_OVERSHOOT_PCT:.1f}%, {MAX_OVERSHOOT_PCT:.1f}%]"
        )

    if not math.isfinite(relief_pct):
        errors.append(f"relief_pct must be finite, got {relief_pct!r}")
    elif not (MIN_RELIEF_PCT <= relief_pct <= MAX_RELIEF_PCT):
        errors.append(
            f"Bowl-join relief {relief_pct:.2f}% is outside "
            f"[{MIN_RELIEF_PCT:.1f}%, {MAX_RELIEF_PCT:.1f}%]"
        )

    if not math.isfinite(m_vertex_y):
        errors.append(f"m_vertex_y must be finite, got {m_vertex_y!r}")
    elif m_vertex_y < 0.0:
        errors.append(f"M center vertex y={m_vertex_y:.2f} drops below baseline (0.0)")

    return errors


def contour_signed_area(contour: list[tuple[float, float]]) -> float:
    """Compute shoelace signed area (>0 CCW, <0 CW in Y-up TrueType coordinates)."""
    n = len(contour)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x0, y0 = contour[i]
        x1, y1 = contour[(i + 1) % n]
        total += x0 * y1 - x1 * y0
    return 0.5 * total


def anisotropic_normal_displacement(
    nx: float,
    ny: float,
    dx_comp: float,
    dy_comp: float,
) -> float:
    """Compute elliptical-pen normal offset: sqrt((dx_comp * nx)^2 + (dy_comp * ny)^2)."""
    return math.hypot(dx_comp * nx, dy_comp * ny)
