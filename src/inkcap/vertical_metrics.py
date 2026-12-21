"""Google Fonts Rule 8/9/10 vertical metric calculations using round()."""

from __future__ import annotations

from dataclasses import dataclass

VERTICAL_METRIC_RATIO_TOL = 0.002


@dataclass(frozen=True)
class VerticalMetrics:
    """Synchronized OS/2 and hhea vertical metric record."""

    upm: int
    line_gap_pct: int
    ascent: int
    descent: int
    line_gap: int
    win_ascent: int
    win_descent: int
    use_typo_metrics: bool


def _require_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    return value


def compute_gf_vertical_metrics(
    upm: int,
    line_gap_pct: int,
    cap_height: int,
    y_max: int,
    y_min: int,
    agrave_ymax: int,
) -> VerticalMetrics:
    """Compute GF Rule 8/9/10 vertical metrics with round() and odd remainder on descender.

    Invariants enforced:
    - LineGap = 0
    - use_typo_metrics = True (OS/2.fsSelection |= 0x80)
    - ascent - descent == upm + round((line_gap_pct / 100.0) * upm)
    - win_ascent >= y_max and win_descent >= -y_min
    - ascent > agrave_ymax (raises ValueError on tall diacritic clipping)
    """
    upm_i = _require_int(upm, "upm")
    gap_pct_i = _require_int(line_gap_pct, "line_gap_pct")
    cap_i = _require_int(cap_height, "cap_height")
    y_max_i = _require_int(y_max, "y_max")
    y_min_i = _require_int(y_min, "y_min")
    agrave_i = _require_int(agrave_ymax, "agrave_ymax")

    if upm_i <= 0:
        raise ValueError(f"upm must be positive, got {upm_i}")
    if gap_pct_i < 0:
        raise ValueError(f"line_gap_pct must be >= 0, got {gap_pct_i}")
    if cap_i <= 0:
        raise ValueError(f"cap_height must be positive, got {cap_i}")

    line_gap_units = round((gap_pct_i / 100.0) * upm_i)
    h_total = upm_i + line_gap_units
    delta_h = h_total - cap_i
    if delta_h < 0:
        raise ValueError(
            f"cap_height ({cap_i}) exceeds target total vertical height ({h_total})"
        )

    # Place odd-unit remainder on descender so ascent + (-descent) == h_total exactly.
    above_cap = delta_h // 2
    below_base = delta_h - above_cap
    ascent = cap_i + above_cap
    descent = -below_base

    if ascent <= agrave_i:
        raise ValueError(
            f"Clipping detected: computed ascent ({ascent}) must be > Agrave.yMax ({agrave_i})"
        )

    win_ascent = max(ascent, y_max_i)
    win_descent = max(-descent, -y_min_i, 0)

    return VerticalMetrics(
        upm=upm_i,
        line_gap_pct=gap_pct_i,
        ascent=ascent,
        descent=descent,
        line_gap=0,
        win_ascent=win_ascent,
        win_descent=win_descent,
        use_typo_metrics=True,
    )
