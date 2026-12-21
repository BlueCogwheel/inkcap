"""Cleanroom envelope-limited optical kerning grader and contradiction detector."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

SLOPE_BIAS = 0.125
SLOPE_GAIN = 0.5
MAX_STEP = 56.0
QUAD_ATTEN_DENOM = 8192.0
HEAD_SLICE_COUNT = 20
MISSING_PROFILE_SENTINEL = float(2**30)
BREADTH_MARGIN = 0.3125
CLASH_CAP_RATIO = 0.5
AUTOKERN_U_RATIO = 0.875
AUTOKERN_B_RATIO = 0.1875
UNCERTAINTY_SPREAD_COEFF = 0.046875
UNCERTAINTY_DELTA_COEFF = 0.1875
BOOTSTRAP_MIN_ZERO_PAIRS = 10
TRACKING_MIN = -5.0
TRACKING_MAX = 5.0
_PROFILE_SLICES = 25
_DEFAULT_PAIR_SEEDS = (
    ("A", "V"),
    ("A", "W"),
    ("A", "Y"),
    ("A", "T"),
    ("V", "A"),
    ("W", "A"),
    ("Y", "A"),
    ("T", "o"),
    ("T", "a"),
    ("T", "e"),
    ("H", "e"),
    ("F", "e"),
    ("P", "o"),
    ("L", "T"),
    ("L", "V"),
)


def _is_missing_sentinel(value: float, sentinel: float) -> bool:
    return not math.isfinite(value) or value >= sentinel * 0.5


def quadratic_attenuation(gap: float, denom: float = QUAD_ATTEN_DENOM) -> float:
    """Apply quadratic wide-gap attenuation q(g) = g + g^2 / 8192."""
    return gap + (gap * gap) / denom


def compute_autokern_bound(m: float, u_raw: float, advance_width: float) -> float:
    """Compute clash-capped autokerning bound with L = 0.5 * advance_width."""
    clash_cap = CLASH_CAP_RATIO * max(0.0, advance_width)
    u = min(u_raw, clash_cap)
    t = AUTOKERN_U_RATIO * u
    if t <= m:
        return m
    b = m + AUTOKERN_B_RATIO * (t - m)
    if b > 0.0:
        return math.sqrt(b * t)
    return b


def compute_uncertainty_asymmetry(
    a: float,
    b: float,
    spread: float,
    u_base: float = 0.0,
) -> float:
    """Compute pair uncertainty asymmetry U with zero/opposite-sign guards."""
    if b != 0.0 and (a / b) > 0.0:
        ratio = min(a / b, b / a)
    else:
        ratio = 0.0
    delta = abs(a - b) * (1.0 - ratio)
    return u_base + UNCERTAINTY_SPREAD_COEFF * spread + UNCERTAINTY_DELTA_COEFF * delta


def _update_envelope(
    current: float | None,
    sample: float,
    slope_bias: float,
    slope_gain: float,
    max_step: float,
    sentinel: float,
) -> float | None:
    if _is_missing_sentinel(sample, sentinel):
        return current
    if current is None:
        return sample
    raw_delta = sample - current
    clamped = min(raw_delta, slope_bias + slope_gain * raw_delta, max_step)
    return current + clamped


def compare_gap_profiles(
    g_a: list[float],
    g_b: list[float],
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare two discretized optical whitespace gap profiles.

    First 20 slices accumulate raw g_A[i] - g_B[i].
    Slices >= 20 evaluate e_A - q(g_B[i]) and q(g_A[i]) - e_B.
    Missing-profile sentinels (2**30) are skipped when updating envelopes.
    """
    options = cfg or {}
    slope_bias = float(options.get("slope_bias", SLOPE_BIAS))
    slope_gain = float(options.get("slope_gain", SLOPE_GAIN))
    max_step = float(options.get("max_step", MAX_STEP))
    quad_denom = float(options.get("quad_denom", QUAD_ATTEN_DENOM))
    head_slices = int(options.get("head_slices", HEAD_SLICE_COUNT))
    sentinel = float(options.get("missing_sentinel", MISSING_PROFILE_SENTINEL))

    count = min(len(g_a), len(g_b))
    e_a: float | None = None
    e_b: float | None = None
    head_diffs: list[float] = []
    tail_a_minus_qb: list[float] = []
    tail_qa_minus_b: list[float] = []
    env_a_trace: list[float] = []
    env_b_trace: list[float] = []

    for idx in range(count):
        va = float(g_a[idx])
        vb = float(g_b[idx])
        e_a = _update_envelope(e_a, va, slope_bias, slope_gain, max_step, sentinel)
        e_b = _update_envelope(e_b, vb, slope_bias, slope_gain, max_step, sentinel)
        if e_a is not None:
            env_a_trace.append(e_a)
        if e_b is not None:
            env_b_trace.append(e_b)

        if _is_missing_sentinel(va, sentinel) or _is_missing_sentinel(vb, sentinel):
            continue

        if idx < head_slices:
            head_diffs.append(va - vb)
        elif e_a is not None and e_b is not None:
            qa = quadratic_attenuation(va, quad_denom)
            qb = quadratic_attenuation(vb, quad_denom)
            tail_a_minus_qb.append(e_a - qb)
            tail_qa_minus_b.append(qa - e_b)

    all_diffs = head_diffs + tail_a_minus_qb + tail_qa_minus_b
    max_abs = max((abs(d) for d in all_diffs), default=0.0)
    mean_abs = (sum(abs(d) for d in all_diffs) / len(all_diffs)) if all_diffs else 0.0
    signed_mean = (sum(all_diffs) / len(all_diffs)) if all_diffs else 0.0

    return {
        "head_diffs": head_diffs,
        "tail_a_minus_qb": tail_a_minus_qb,
        "tail_qa_minus_b": tail_qa_minus_b,
        "envelope_a_final": env_a_trace[-1] if env_a_trace else 0.0,
        "envelope_b_final": env_b_trace[-1] if env_b_trace else 0.0,
        "max_abs_diff": max_abs,
        "mean_abs_diff": mean_abs,
        "signed_mean_diff": signed_mean,
    }


def _extract_kern_pairs(font: TTFont) -> dict[tuple[str, str], int]:
    pairs: dict[tuple[str, str], int] = {}
    if "kern" in font:
        for table in font["kern"].kernTables:
            if getattr(table, "format", None) == 0 and hasattr(table, "kernTable"):
                for (left, right), val in table.kernTable.items():
                    pairs[(str(left), str(right))] = int(val)
    return pairs


def _build_glyph_edge_profile(
    font: TTFont,
    glyph_name: str,
    y_levels: list[float],
    side: str,
    sentinel: float,
) -> list[float]:
    if "glyf" not in font or glyph_name not in font["glyf"]:
        return [sentinel] * len(y_levels)
    glyph = font["glyf"][glyph_name]
    if glyph.numberOfContours <= 0:
        return [sentinel] * len(y_levels)
    coords, _, _ = glyph.getCoordinates(font["glyf"])
    if not coords:
        return [sentinel] * len(y_levels)
    adv = float(font["hmtx"][glyph_name][0])
    profile: list[float] = []
    band = max(25.0, (y_levels[-1] - y_levels[0]) / max(1, len(y_levels)))
    for y in y_levels:
        xs = [float(pt[0]) for pt in coords if abs(float(pt[1]) - y) <= band]
        if not xs:
            profile.append(sentinel)
        elif side == "right":
            profile.append(max(0.0, adv - max(xs)))
        else:
            profile.append(max(0.0, min(xs)))
    return profile


def _combine_pair_profile(
    left_prof: list[float],
    right_prof: list[float],
    kern_val: float,
    sentinel: float,
) -> list[float]:
    combined: list[float] = []
    for lp, rp in zip(left_prof, right_prof, strict=False):
        if _is_missing_sentinel(lp, sentinel) or _is_missing_sentinel(rp, sentinel):
            combined.append(sentinel)
        else:
            combined.append(lp + rp + kern_val)
    return combined


def _select_candidate_pairs(
    font: TTFont,
    explicit_pairs: dict[tuple[str, str], int],
    max_pairs: int = 128,
) -> list[tuple[tuple[str, str], int]]:
    selected = list(explicit_pairs.items())[:max_pairs]
    if len(selected) >= BOOTSTRAP_MIN_ZERO_PAIRS:
        return selected
    glyph_set = set(font.getGlyphOrder())
    seen = {pair for pair, _ in selected}
    for left, right in _DEFAULT_PAIR_SEEDS:
        if left in glyph_set and right in glyph_set and (left, right) not in seen:
            selected.append(((left, right), 0))
            seen.add((left, right))
    if len(selected) < BOOTSTRAP_MIN_ZERO_PAIRS:
        usable = [g for g in font.getGlyphOrder() if g not in {".notdef", "space"}][:10]
        for i in range(len(usable)):
            for j in range(len(usable)):
                pair = (usable[i], usable[j])
                if pair not in seen:
                    selected.append((pair, 0))
                    seen.add(pair)
                if len(selected) >= BOOTSTRAP_MIN_ZERO_PAIRS:
                    break
            if len(selected) >= BOOTSTRAP_MIN_ZERO_PAIRS:
                break
    return selected


def evaluate_kern_consistency(font_path: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    """Evaluate kerning consistency, clash violations, and contradiction triad."""
    target = Path(font_path)
    kern_cfg = dict(cfg.get("kern_on", cfg)) if isinstance(cfg, dict) else {}
    sentinel = float(kern_cfg.get("missing_sentinel", MISSING_PROFILE_SENTINEL))
    max_pairs = int(kern_cfg.get("max_pairs", 128))
    tight_thresh = float(kern_cfg.get("too_tight_threshold", -40.0))
    loose_thresh = float(kern_cfg.get("too_loose_threshold", 40.0))
    sim_thresh = float(kern_cfg.get("similar_threshold", 1.5))

    with TTFont(str(target)) as font:
        hmtx = font["hmtx"]
        upm = int(font["head"].unitsPerEm)
        ascent = float(font["hhea"].ascent) if "hhea" in font else float(upm) * 0.8
        y_levels = [ascent * i / max(1, _PROFILE_SLICES - 1) for i in range(_PROFILE_SLICES)]

        explicit_pairs = _extract_kern_pairs(font)
        candidates = _select_candidate_pairs(font, explicit_pairs, max_pairs=max_pairs)

        clash_violations: list[dict[str, Any]] = []
        contradictions: list[dict[str, Any]] = []
        profiles: list[tuple[tuple[str, str], list[float], float]] = []
        bootstrap_zero_pairs = 0
        worst_u = 0.0

        for (left, right), kern_val in candidates:
            if kern_val == 0:
                bootstrap_zero_pairs += 1
            adv_left = float(hmtx[left][0]) if left in hmtx.metrics else float(upm) * 0.5
            clash_cap = CLASH_CAP_RATIO * adv_left
            if kern_val < -clash_cap:
                clash_violations.append(
                    {
                        "pair": [left, right],
                        "kern": kern_val,
                        "clash_cap": -clash_cap,
                    }
                )
            left_prof = _build_glyph_edge_profile(font, left, y_levels, "right", sentinel)
            right_prof = _build_glyph_edge_profile(font, right, y_levels, "left", sentinel)
            gap_prof = _combine_pair_profile(left_prof, right_prof, float(kern_val), sentinel)
            left_finite = [v for v in left_prof if not _is_missing_sentinel(v, sentinel)]
            right_finite = [v for v in right_prof if not _is_missing_sentinel(v, sentinel)]
            finite_vals = [v for v in gap_prof if not _is_missing_sentinel(v, sentinel)]
            left_mean = (sum(left_finite) / len(left_finite)) if left_finite else 0.0
            right_mean = (sum(right_finite) / len(right_finite)) if right_finite else 0.0
            spread = (max(finite_vals) - min(finite_vals)) if finite_vals else 0.0
            u_val = compute_uncertainty_asymmetry(left_mean, right_mean, spread, u_base=0.0)
            if u_val > worst_u:
                worst_u = u_val
            profiles.append(((left, right), gap_prof, float(kern_val)))

        # Compare adjacent pairs for contradiction triad: too tight / too loose / very similar
        compare_limit = min(len(profiles), 24)
        for idx in range(compare_limit - 1):
            pair_a, prof_a, kern_a = profiles[idx]
            pair_b, prof_b, kern_b = profiles[idx + 1]
            diff = compare_gap_profiles(prof_a, prof_b, kern_cfg)
            signed_mean = float(diff["signed_mean_diff"])
            max_abs = float(diff["max_abs_diff"])
            if signed_mean < tight_thresh and kern_a < kern_b:
                contradictions.append(
                    {
                        "kind": "too tight",
                        "pair_a": list(pair_a),
                        "pair_b": list(pair_b),
                        "signed_mean_diff": signed_mean,
                    }
                )
            elif signed_mean > loose_thresh and kern_a > kern_b:
                contradictions.append(
                    {
                        "kind": "too loose",
                        "pair_a": list(pair_a),
                        "pair_b": list(pair_b),
                        "signed_mean_diff": signed_mean,
                    }
                )
            elif max_abs < sim_thresh and abs(kern_a - kern_b) >= 20.0:
                contradictions.append(
                    {
                        "kind": "very similar",
                        "pair_a": list(pair_a),
                        "pair_b": list(pair_b),
                        "max_abs_diff": max_abs,
                    }
                )

    return {
        "font_path": str(target),
        "pair_count": len(candidates),
        "clash_violations": clash_violations,
        "contradictions": contradictions,
        "worst_uncertainty_u": float(worst_u),
        "bootstrap_zero_pairs": bootstrap_zero_pairs,
        "tracking_bounds": [TRACKING_MIN, TRACKING_MAX],
        "breadth_margin": BREADTH_MARGIN,
    }
