"""Monospace horizontal compaction planning and advance-width verification."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

MIN_NARROW_PCT: float = 8.0
MAX_NARROW_PCT: float = 12.0
STEM_PRESERVE_FLOOR: float = 0.96
WIDE_GLYPHS: frozenset[str] = frozenset({"M", "W", "m", "w"})


@dataclass(frozen=True)
class MonoCompactionPlan:
    """Per-glyph sidebearing tightening and anisotropic stem-preserving parameters."""

    base_advance: int
    target_advance: int
    narrow_pct: float
    stem_preserve_floor: float
    glyph_adjustments: dict[str, dict[str, Any]] = field(default_factory=dict)


def anisotropic_normal_displacement(
    nx: float,
    ny: float,
    dx: float,
    dy: float,
) -> float:
    """Compute anisotropic normal-displacement distance.

    Formula: d_normal(nx, ny) = sqrt((dx * nx)^2 + (dy * ny)^2)
    """
    return math.sqrt((dx * nx) ** 2 + (dy * ny) ** 2)


def _validate_narrow_pct(target_narrow_pct: float) -> float:
    if isinstance(target_narrow_pct, bool) or not isinstance(
        target_narrow_pct, (int, float)
    ):
        raise ValueError(
            f"target_narrow_pct must be a finite number in "
            f"[{MIN_NARROW_PCT}, {MAX_NARROW_PCT}], got {target_narrow_pct!r}"
        )
    pct = float(target_narrow_pct)
    if not math.isfinite(pct) or pct < MIN_NARROW_PCT or pct > MAX_NARROW_PCT:
        raise ValueError(
            f"target_narrow_pct must be within [{MIN_NARROW_PCT}, {MAX_NARROW_PCT}], "
            f"got {target_narrow_pct!r}"
        )
    return pct


def _extract_base_advance(glyph_metrics: dict[str, Any]) -> int:
    advances: set[int] = set()
    for glyph_name, metrics in glyph_metrics.items():
        if not isinstance(metrics, dict) or "advance" not in metrics:
            raise ValueError(
                f"glyph_metrics[{glyph_name!r}] must be a mapping containing 'advance'"
            )
        raw_adv = metrics["advance"]
        if isinstance(raw_adv, bool) or not isinstance(raw_adv, (int, float)):
            raise ValueError(
                f"glyph_metrics[{glyph_name!r}]['advance'] must be numeric, got {raw_adv!r}"
            )
        adv = int(round(float(raw_adv)))
        if adv <= 0:
            raise ValueError(
                f"glyph_metrics[{glyph_name!r}]['advance'] must be > 0, got {raw_adv!r}"
            )
        advances.add(adv)
    if len(advances) != 1:
        raise ValueError(
            f"glyph_metrics must share a single uniform base advance, got {sorted(advances)}"
        )
    return next(iter(advances))


def compute_mono_compaction_plan(
    glyph_metrics: dict[str, Any],
    target_narrow_pct: float,
) -> MonoCompactionPlan:
    """Compute an 8-12% monospace compaction plan without naive uniform X-scaling.

    Applies sidebearing tightening first, then bounded anisotropic stem-preserving
    compensation on glyphs whose sidebearings alone cannot absorb the target trim.
    """
    if not isinstance(glyph_metrics, dict) or not glyph_metrics:
        raise ValueError("glyph_metrics must be a non-empty mapping")

    narrow_pct = _validate_narrow_pct(target_narrow_pct)
    base_advance = _extract_base_advance(glyph_metrics)
    target_advance = round(base_advance * (1.0 - narrow_pct / 100.0))
    total_trim = base_advance - target_advance
    naive_scale = target_advance / float(base_advance)
    stem_floor = max(STEM_PRESERVE_FLOOR, min(1.0, naive_scale + 0.04))

    glyph_adjustments: dict[str, dict[str, Any]] = {}
    for glyph_name, metrics in glyph_metrics.items():
        lsb = float(metrics.get("lsb", 0.0))
        rsb = float(metrics.get("rsb", 0.0))
        stem_v = float(metrics.get("stem_v", 80.0))
        ink_width = float(metrics.get("ink_width", max(1.0, base_advance - lsb - rsb)))

        min_sb = 6.0 if glyph_name in WIDE_GLYPHS else 10.0
        avail_lsb = max(0.0, lsb - min_sb)
        avail_rsb = max(0.0, rsb - min_sb)
        avail_sb = avail_lsb + avail_rsb

        if avail_sb >= total_trim and avail_sb > 0.0:
            lsb_trim = round(total_trim * (avail_lsb / avail_sb))
            rsb_trim = total_trim - lsb_trim
            residual = 0.0
        elif avail_sb > 0.0:
            lsb_trim = round(avail_lsb)
            rsb_trim = round(avail_rsb)
            residual = max(0.0, float(total_trim - (lsb_trim + rsb_trim)))
        else:
            lsb_trim = 0
            rsb_trim = 0
            residual = float(total_trim)

        sidebearing_trim = lsb_trim + rsb_trim
        # Always guarantee positive sidebearing tightening when wide glyphs have margin.
        if sidebearing_trim == 0 and glyph_name in WIDE_GLYPHS and (lsb > 0 or rsb > 0):
            take_l = 1 if lsb > 0 else 0
            take_r = 1 if rsb > 0 else 0
            lsb_trim = take_l
            rsb_trim = take_r
            sidebearing_trim = take_l + take_r
            residual = max(0.0, float(total_trim - sidebearing_trim))

        if residual > 0.0 and ink_width > 0.0:
            raw_outline_scale = max(0.84, (ink_width - residual) / ink_width)
            # Anisotropic stem-preserving compensation restores thinned vertical stems,
            # bounded by internal counter-gap budget so M/W/m/w counters never collapse.
            desired_dx_comp = 0.5 * stem_v * (1.0 - raw_outline_scale)
            stem_count = 3.0 if glyph_name in WIDE_GLYPHS else 2.0
            est_counter_gap = max(
                0.0,
                (ink_width * raw_outline_scale) - (stem_count * stem_v * raw_outline_scale),
            )
            max_dx_comp = 0.25 * (est_counter_gap / max(1.0, stem_count - 1.0))
            dx_comp = (
                min(desired_dx_comp, max_dx_comp)
                if max_dx_comp > 0.0
                else desired_dx_comp * 0.5
            )
            dy_comp = 0.0
            d_normal_vert = anisotropic_normal_displacement(1.0, 0.0, dx_comp, dy_comp)
            d_normal_horiz = anisotropic_normal_displacement(0.0, 1.0, dx_comp, dy_comp)
            effective_stem = stem_v * raw_outline_scale + (2.0 * d_normal_vert)
            stem_scale_x = min(1.0, effective_stem / max(stem_v, 1.0))
            uses_aniso = True
        else:
            raw_outline_scale = 1.0
            dx_comp = 0.0
            dy_comp = 0.0
            d_normal_vert = 0.0
            d_normal_horiz = 0.0
            stem_scale_x = 1.0
            uses_aniso = False

        glyph_adjustments[glyph_name] = {
            "base_advance": base_advance,
            "target_advance": target_advance,
            "lsb_trim": lsb_trim,
            "rsb_trim": rsb_trim,
            "sidebearing_trim": sidebearing_trim,
            "outline_scale_x": round(raw_outline_scale, 6),
            "stem_scale_x": round(stem_scale_x, 6),
            "dx_comp": round(dx_comp, 4),
            "dy_comp": round(dy_comp, 4),
            "d_normal_vert": round(d_normal_vert, 4),
            "d_normal_horiz": round(d_normal_horiz, 4),
            "uses_anisotropic_compensation": uses_aniso,
        }

    return MonoCompactionPlan(
        base_advance=base_advance,
        target_advance=target_advance,
        narrow_pct=narrow_pct,
        stem_preserve_floor=stem_floor,
        glyph_adjustments=glyph_adjustments,
    )


def verify_mono_uniform_advance(
    advances: dict[str, int],
    combining_glyphs: set[str],
) -> bool:
    """Return True iff all non-combining glyphs share one advance > 0 and marks are 0."""
    if not advances:
        return False

    non_combining_advances: set[int] = set()
    for glyph_name, adv in advances.items():
        if glyph_name in combining_glyphs:
            if adv != 0:
                return False
        else:
            if adv <= 0:
                return False
            non_combining_advances.add(adv)

    return len(non_combining_advances) == 1
