"""Cleanroom bug-fixed 12-rule outline QA, bilateral ray-cast stems, and export guardrails."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

from inkcap.fea_and_audit import lint_fea_rules

REDARROW_MAX_NODES = 150
EXTREMA_EPS = 1e-12
INFLECTION_C2_EPS = 1e-5
INFLECTION_DISC_EPS = 1e-6
FRAC_EPS = 0.001
SEMI_HV_RHO = math.atan2(1.0, 31.0)  # Fixed for BOTH horizontal & vertical
SPIKE_MIN_RAD = 0.49
STEMPLOW_INTERVALS = 18
STEMPLOW_K_LIVE = 10
STEMPLOW_K_ANCHORED = 12
STEMPLOW_RAY_LEN = 10000.0
STEMPLOW_SELF_HIT_REJECT = 2.5
RMX_EPS_ZERO = 2.0**-16
RMX_EPS_SLOPE = 2.0**-24
GLYPHS4_QUAD_ERR_BUDGET = 0.5
Point2D = tuple[float, float]


def _wrap_angle_diff(angle_a: float, angle_b: float) -> float:
    return abs((angle_a - angle_b + math.pi) % (2.0 * math.pi) - math.pi)


def _solve_quadratic_roots(a: float, b: float, c: float, eps: float) -> list[float]:
    if abs(a) <= eps:
        if abs(b) <= eps:
            return []
        return [-c / b]
    disc = b * b - 4.0 * a * c
    if disc < -eps:
        return []
    sqrt_d = math.sqrt(max(0.0, disc))
    return [(-b - sqrt_d) / (2.0 * a), (-b + sqrt_d) / (2.0 * a)]


def _eval_segment(seg: dict[str, Any], t: float) -> Point2D:
    stype = seg.get("type", "line")
    p0: Point2D = seg["p0"]
    if stype == "line":
        p1: Point2D = seg["p1"]
        return (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
    if stype == "quad":
        p1 = seg["p1"]
        p2: Point2D = seg["p2"]
        mt = 1.0 - t
        return (
            mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0],
            mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1],
        )
    p1 = seg["p1"]
    p2 = seg["p2"]
    p3: Point2D = seg["p3"]
    mt = 1.0 - t
    return (
        mt**3 * p0[0] + 3.0 * mt**2 * t * p1[0] + 3.0 * mt * t**2 * p2[0] + t**3 * p3[0],
        mt**3 * p0[1] + 3.0 * mt**2 * t * p1[1] + 3.0 * mt * t**2 * p2[1] + t**3 * p3[1],
    )


def _eval_tangent(seg: dict[str, Any], t: float) -> Point2D:
    stype = seg.get("type", "line")
    p0: Point2D = seg["p0"]
    if stype == "line":
        p1: Point2D = seg["p1"]
        return (p1[0] - p0[0], p1[1] - p0[1])
    t_safe = 0.001 if t == 0.0 else t
    if stype == "quad":
        p1 = seg["p1"]
        p2: Point2D = seg["p2"]
        return (
            2.0 * (1.0 - t_safe) * (p1[0] - p0[0]) + 2.0 * t_safe * (p2[0] - p1[0]),
            2.0 * (1.0 - t_safe) * (p1[1] - p0[1]) + 2.0 * t_safe * (p2[1] - p1[1]),
        )
    p1 = seg["p1"]
    p2 = seg["p2"]
    p3: Point2D = seg["p3"]
    mt = 1.0 - t_safe
    return (
        3.0 * mt * mt * (p1[0] - p0[0])
        + 6.0 * mt * t_safe * (p2[0] - p1[0])
        + 3.0 * t_safe * t_safe * (p3[0] - p2[0]),
        3.0 * mt * mt * (p1[1] - p0[1])
        + 6.0 * mt * t_safe * (p2[1] - p1[1])
        + 3.0 * t_safe * t_safe * (p3[1] - p2[1]),
    )


def _seg_endpoint(seg: dict[str, Any]) -> Point2D:
    stype = seg.get("type", "line")
    raw = seg["p3"] if stype == "cubic" else seg["p2"] if stype == "quad" else seg["p1"]
    return (float(raw[0]), float(raw[1]))


def _check_segment_extrema_and_inflections(
    seg: dict[str, Any],
    c_idx: int,
    s_idx: int,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    stype = seg.get("type", "line")
    p0: Point2D = seg["p0"]
    if stype == "cubic":
        p1: Point2D = seg["p1"]
        p2: Point2D = seg["p2"]
        p3: Point2D = seg["p3"]
        for axis in (0, 1):
            a = -p0[axis] + 3.0 * p1[axis] - 3.0 * p2[axis] + p3[axis]
            b = 2.0 * (p0[axis] - 2.0 * p1[axis] + p2[axis])
            c = p1[axis] - p0[axis]
            for t in _solve_quadratic_roots(a, b, c, EXTREMA_EPS):
                if 1e-4 < t < 1.0 - 1e-4:
                    _, vy = _eval_tangent(seg, t)
                    rec = {"rule": "Extrema", "contour": c_idx, "segment": s_idx, "t": t}
                    if abs(vy) < 0.1:
                        errors.append({**rec, "hinting": True})
                    else:
                        warnings.append(rec)
        ax, ay = p1[0] - p0[0], p1[1] - p0[1]
        bx, by = p2[0] - 2.0 * p1[0] + p0[0], p2[1] - 2.0 * p1[1] + p0[1]
        cx = p3[0] - 3.0 * p2[0] + 3.0 * p1[0] - p0[0]
        cy = p3[1] - 3.0 * p2[1] + 3.0 * p1[1] - p0[1]
        c0 = ax * by - ay * bx
        c1 = ax * cy - ay * cx
        c2 = bx * cy - by * cx
        if abs(c2) > INFLECTION_C2_EPS:
            for t in _solve_quadratic_roots(c2, c1, c0, INFLECTION_DISC_EPS):
                if 0.001 < t < 0.999:
                    rec = {"rule": "Inflections", "contour": c_idx, "segment": s_idx, "t": t}
                    if t <= 0.3 or t >= 0.7:
                        errors.append(rec)
                    else:
                        warnings.append(rec)
    elif stype == "quad":
        p1 = seg["p1"]
        p2 = seg["p2"]
        for axis in (0, 1):
            denom = p0[axis] - 2.0 * p1[axis] + p2[axis]
            if abs(denom) > EXTREMA_EPS:
                t = (p0[axis] - p1[axis]) / denom
                if 1e-4 < t < 1.0 - 1e-4:
                    errors.append({"rule": "Extrema", "contour": c_idx, "segment": s_idx, "t": t})


def check_redarrow_rules(
    glyph_contours: list[dict[str, Any]],
    upm: int,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """Run bug-fixed 12-rule outline QA on typed contours."""
    max_nodes = int(cfg.get("max_nodes", REDARROW_MAX_NODES))
    grid = float(cfg.get("grid", 1.0))
    scale = float(upm) / 1000.0
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    skipped = 0

    for mat in cfg.get("transforms", []) or []:
        for entry in mat:
            if abs(round(float(entry)) - float(entry)) > FRAC_EPS:
                warnings.append({"rule": "FractionalTransform", "value": float(entry)})

    for c_idx, contour in enumerate(glyph_contours):
        segments = list(contour.get("segments", []))
        if len(segments) > max_nodes:
            skipped += 1
            continue
        for s_idx, seg in enumerate(segments):
            stype = seg.get("type", "line")
            p0: Point2D = seg["p0"]
            pe = _seg_endpoint(seg)
            dx = pe[0] - p0[0]
            dy = pe[1] - p0[1]
            dist = math.hypot(dx, dy)

            _check_segment_extrema_and_inflections(seg, c_idx, s_idx, errors, warnings)

            # FractionalCoords
            check_pts = [p0, pe]
            if stype == "cubic":
                check_pts.extend([seg["p1"], seg["p2"]])
            elif stype == "quad":
                check_pts.append(seg["p1"])
            for pt in check_pts:
                if abs(pt[0] - round(pt[0] / grid) * grid) >= FRAC_EPS or (
                    abs(pt[1] - round(pt[1] / grid) * grid) >= FRAC_EPS
                ):
                    errors.append({"rule": "FractionalCoords", "contour": c_idx, "segment": s_idx})
                    break

            # EmptySegments
            if p0[0] == pe[0] and p0[1] == pe[1]:
                errors.append({"rule": "EmptySegments", "contour": c_idx, "segment": s_idx})
                continue

            # ShortSegments (non-UPM-scaled)
            if abs(dx) <= 1.0 and abs(dy) <= 1.0:
                warnings.append({"rule": "ShortSegments", "contour": c_idx, "segment": s_idx})

            # SemiHV (FIXED: rho = atan2(1, 31) for BOTH horizontal & vertical)
            if stype == "line" and dist > 30.0 * scale:
                adx, ady = abs(dx), abs(dy)
                if adx <= 2.0 * scale and 0.0 < math.atan2(adx, max(ady, 1e-12)) <= SEMI_HV_RHO:
                    warnings.append(
                        {"rule": "SemiHV", "axis": "vertical", "contour": c_idx, "segment": s_idx}
                    )
                elif ady <= 2.0 * scale and 0.0 < math.atan2(ady, max(adx, 1e-12)) <= SEMI_HV_RHO:
                    warnings.append(
                        {"rule": "SemiHV", "axis": "horizontal", "contour": c_idx, "segment": s_idx}
                    )

            # ZeroHandles & BboxHandles (FIXED: includes bb_right)
            if stype == "cubic":
                p1, p2 = seg["p1"], seg["p2"]
                if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) <= 0.0 or (
                    math.hypot(p2[0] - pe[0], p2[1] - pe[1]) <= 0.0
                ):
                    errors.append({"rule": "ZeroHandles", "contour": c_idx, "segment": s_idx})
                bb_left, bb_right = min(p0[0], pe[0]), max(p0[0], pe[0])
                bb_bottom, bb_top = min(p0[1], pe[1]), max(p0[1], pe[1])
                for h in (p1, p2):
                    if h[0] < bb_left or h[0] > bb_right or h[1] < bb_bottom or h[1] > bb_top:
                        warnings.append(
                            {"rule": "BboxHandles", "contour": c_idx, "segment": s_idx}
                        )
                        break

            # Pairwise checks with next segment: Collinear, Smooth, Spikes (FIXED 2*pi wrap)
            if len(segments) >= 2:
                nxt = segments[(s_idx + 1) % len(segments)]
                t_in = _eval_tangent(seg, 1.0)
                t_out = _eval_tangent(nxt, 0.0)
                if math.hypot(*t_in) > 1e-9 and math.hypot(*t_out) > 1e-9:
                    # Incoming reversed vector points back along incoming segment
                    ang_in = math.atan2(-t_in[1], -t_in[0])
                    ang_out = math.atan2(t_out[1], t_out[0])
                    if _wrap_angle_diff(ang_in, ang_out) < SPIKE_MIN_RAD:
                        warnings.append({"rule": "Spikes", "contour": c_idx, "segment": s_idx})

                    if stype == "line" and nxt.get("type", "line") == "line":
                        ne = _seg_endpoint(nxt)
                        seg_len = math.hypot(pe[0] - p0[0], pe[1] - p0[1])
                        if seg_len > 1e-9:
                            cross = abs(
                                (ne[0] - p0[0]) * (pe[1] - p0[1])
                                - (ne[1] - p0[1]) * (pe[0] - p0[0])
                            )
                            badness = cross / seg_len
                            if badness < 2.0 * scale and _wrap_angle_diff(
                                math.atan2(t_in[1], t_in[0]), math.atan2(t_out[1], t_out[0])
                            ) < 0.05:
                                warnings.append(
                                    {"rule": "Collinear", "contour": c_idx, "segment": s_idx}
                                )

                    if seg.get("smooth") is True:
                        l_in = math.hypot(*t_in)
                        l_out = math.hypot(*t_out)
                        d_short = min(l_in, l_out)
                        if d_short > 8.0 * scale:
                            phi = (
                                math.atan2(t_in[1], t_in[0])
                                if l_in >= l_out
                                else math.atan2(t_out[1], t_out[0])
                            )
                            ref = (pe[0] + d_short * math.cos(phi), pe[1] + d_short * math.sin(phi))
                            snapped = (round(ref[0] / grid) * grid, round(ref[1] / grid) * grid)
                            if math.hypot(snapped[0] - ref[0], snapped[1] - ref[1]) > 0.49 * grid:
                                errors.append(
                                    {"rule": "Smooth", "contour": c_idx, "segment": s_idx}
                                )

    return {"errors": errors, "warnings": warnings, "skipped_contours": skipped}


def _nearest_point_on_segments(
    segments: list[dict[str, Any]],
    point: Point2D,
    anchored: bool,
) -> tuple[dict[str, Any], float] | None:
    best_dist = float("inf")
    best: tuple[dict[str, Any], float] | None = None
    splits = STEMPLOW_K_ANCHORED if anchored else STEMPLOW_K_LIVE
    for seg in segments:
        best_t = 0.0
        seg_best = float("inf")
        for i in range(STEMPLOW_INTERVALS + 1):
            t = i / STEMPLOW_INTERVALS
            px, py = _eval_segment(seg, t)
            d = math.hypot(px - point[0], py - point[1])
            if d < seg_best:
                seg_best = d
                best_t = t
        lo = max(0.0, best_t - 1.0 / STEMPLOW_INTERVALS)
        hi = min(1.0, best_t + 1.0 / STEMPLOW_INTERVALS)
        for _ in range(splits):
            mid = 0.5 * (lo + hi)
            p_lo = _eval_segment(seg, 0.5 * (lo + mid))
            p_hi = _eval_segment(seg, 0.5 * (mid + hi))
            d_lo = math.hypot(p_lo[0] - point[0], p_lo[1] - point[1])
            d_hi = math.hypot(p_hi[0] - point[0], p_hi[1] - point[1])
            if d_lo <= d_hi:
                hi = mid
                if d_lo < seg_best:
                    seg_best = d_lo
                    best_t = 0.5 * (lo + mid)
            else:
                lo = mid
                if d_hi < seg_best:
                    seg_best = d_hi
                    best_t = 0.5 * (mid + hi)
        if seg_best < best_dist:
            best_dist = seg_best
            best = (seg, best_t)
    return best


def _ray_segment_hits(
    origin: Point2D,
    ray_dir: Point2D,
    seg: dict[str, Any],
) -> list[float]:
    stype = seg.get("type", "line")
    steps = 1 if stype == "line" else 16
    pts = [_eval_segment(seg, i / steps) for i in range(steps + 1)]
    hits: list[float] = []
    rx, ry = ray_dir
    for i in range(steps):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        sx, sy = bx - ax, by - ay
        denom = rx * sy - ry * sx
        if abs(denom) < 1e-12:
            continue
        ox, oy = ax - origin[0], ay - origin[1]
        t_ray = (ox * sy - oy * sx) / denom
        u_seg = (ox * ry - oy * rx) / denom
        if t_ray >= 0.0 and -1e-9 <= u_seg <= 1.0 + 1e-9:
            hits.append(t_ray * math.hypot(rx, ry))
    return hits


def measure_stem_plow_thickness(
    contours: list[dict[str, Any]],
    point: Point2D,
    italic_angle: float = 0.0,
    anchored: bool = False,
) -> float | None:
    """Measure local stem thickness via bilateral perpendicular ray-casting."""
    all_segments: list[dict[str, Any]] = []
    for contour in contours:
        all_segments.extend(contour.get("segments", []))
    if not all_segments:
        return None

    nearest = _nearest_point_on_segments(all_segments, point, anchored=anchored)
    if nearest is None:
        return None
    seg, t_hit = nearest
    t_safe = 0.001 if t_hit == 0.0 else t_hit
    origin = _eval_segment(seg, t_safe)
    tx, ty = _eval_tangent(seg, t_safe)
    t_len = math.hypot(tx, ty)
    if t_len <= 1e-12:
        return None
    theta = math.atan2(ty, tx)
    normals = [
        (-STEMPLOW_RAY_LEN * math.sin(theta), STEMPLOW_RAY_LEN * math.cos(theta)),
        (STEMPLOW_RAY_LEN * math.sin(theta), -STEMPLOW_RAY_LEN * math.cos(theta)),
    ]

    cast_segments = list(all_segments)
    if italic_angle != 0.0:
        x_off = 5000.0 * math.tan(math.radians(italic_angle))
        cast_segments.append(
            {"type": "line", "p0": (origin[0] + x_off, -5000.0), "p1": (origin[0] - x_off, 5000.0)}
        )

    best_dists: list[float] = []
    for n_vec in normals:
        dir_norm = (n_vec[0] / STEMPLOW_RAY_LEN, n_vec[1] / STEMPLOW_RAY_LEN)
        hits: list[float] = []
        for s in cast_segments:
            hits.extend(_ray_segment_hits(origin, dir_norm, s))
        hits.sort()
        chosen: float | None = None
        if len(hits) >= 2 and hits[0] < STEMPLOW_SELF_HIT_REJECT:
            for h in hits[1:]:
                if h >= STEMPLOW_SELF_HIT_REJECT:
                    chosen = h
                    break
        elif hits and hits[0] >= STEMPLOW_SELF_HIT_REJECT:
            chosen = hits[0]
        if chosen is not None and chosen > 0.0:
            best_dists.append(chosen)

    return min(best_dists) if best_dists else None


def rmx_power_law_weight_remap(
    w_master: float,
    delta_w: float,
    scale: float,
    power: float,
    w_ref: float = 100.0,
) -> dict[str, float]:
    """Compute power-law weight remap and width clamp bound."""
    coord_q = (w_master + delta_w) * (scale ** (-power))
    if w_ref <= RMX_EPS_ZERO:
        clamp_bound = 1000.0
    else:
        ratio = (w_ref + delta_w) / w_ref
        if abs(ratio) <= RMX_EPS_SLOPE:
            clamp_bound = 1000.0
        else:
            clamp_bound = max(ratio**3, ratio ** (-3))
    return {"coord_q": coord_q, "width_clamp_bound": clamp_bound}


def _extract_glyf_contours(font: TTFont, glyph_name: str) -> list[dict[str, Any]]:
    if "glyf" not in font or glyph_name not in font["glyf"]:
        return []
    glyph = font["glyf"][glyph_name]
    if glyph.numberOfContours <= 0:
        return []
    coords, end_pts, flags = glyph.getCoordinates(font["glyf"])
    contours: list[dict[str, Any]] = []
    start = 0
    for end in end_pts:
        pts = [(float(coords[i][0]), float(coords[i][1])) for i in range(start, end + 1)]
        on_curve = [bool(flags[i] & 1) for i in range(start, end + 1)]
        start = end + 1
        if len(pts) < 2:
            continue
        segs: list[dict[str, Any]] = []
        if all(on_curve):
            for i in range(len(pts)):
                segs.append({"type": "line", "p0": pts[i], "p1": pts[(i + 1) % len(pts)]})
        else:
            for i in range(len(pts)):
                p0 = pts[i]
                p1 = pts[(i + 1) % len(pts)]
                if on_curve[i] and on_curve[(i + 1) % len(pts)]:
                    segs.append({"type": "line", "p0": p0, "p1": p1})
                elif on_curve[i]:
                    p2 = pts[(i + 2) % len(pts)]
                    end_pt = (
                        p2
                        if on_curve[(i + 2) % len(pts)]
                        else ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
                    )
                    segs.append({"type": "quad", "p0": p0, "p1": p1, "p2": end_pt})
        if segs:
            contours.append({"segments": segs})
    return contours


def _measure_quad_curve_error_upm1000(
    contours: list[dict[str, Any]],
    upm: int,
) -> tuple[float, str]:
    """Measure cubic-to-quadratic conversion error scaled to 1000 UPM.

    Returns (max_error_upm1000, measurement_mode) so callers distinguish true
    cubic-to-quad deviation from native quadratic or rectilinear outlines.
    """
    if upm <= 0:
        return 0.0, "invalid_upm"
    scale = 1000.0 / float(upm)
    max_err = 0.0
    saw_cubic = False
    saw_quad = False
    for contour in contours:
        for seg in contour.get("segments", []):
            stype = seg.get("type", "line")
            if stype == "cubic":
                saw_cubic = True
                p0, p1, p2, p3 = seg["p0"], seg["p1"], seg["p2"], seg["p3"]
                qx = 0.75 * (p1[0] + p2[0]) - 0.25 * (p0[0] + p3[0])
                qy = 0.75 * (p1[1] + p2[1]) - 0.25 * (p0[1] + p3[1])
                q_seg = {"type": "quad", "p0": p0, "p1": (qx, qy), "p2": p3}
                for step in (0.25, 0.5, 0.75):
                    cp = _eval_segment(seg, step)
                    qp = _eval_segment(q_seg, step)
                    err = math.hypot(cp[0] - qp[0], cp[1] - qp[1]) * scale
                    if err > max_err:
                        max_err = err
            elif stype == "quad":
                saw_quad = True
    if saw_cubic:
        return max_err, "cubic_to_quad_deviation"
    if saw_quad:
        return 0.0, "native_glyf_quadratic"
    return 0.0, "rectilinear_no_curves"


def run_foundry_geometry_qa(font_path: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    """Run full foundry geometry QA suite on a font binary."""
    target = Path(font_path)
    redarrow_errors: list[dict[str, Any]] = []
    redarrow_warnings: list[dict[str, Any]] = []
    stemplow_stems: dict[str, float] = {}
    fea_lint_issues: list[str] = []
    measured_quad_err = 0.0
    quad_curve_mode = "rectilinear_no_curves"

    if cfg.get("fea_text"):
        fea_lint_issues.extend(lint_fea_rules(str(cfg["fea_text"])))

    has_kern_table = False
    has_ext_gpos = False
    with TTFont(str(target)) as font:
        upm = int(font["head"].unitsPerEm)
        italic_angle = float(font["post"].italicAngle) if "post" in font else 0.0
        has_kern_table = "kern" in font
        if "GPOS" in font:
            lookup_list = getattr(font["GPOS"].table, "LookupList", None)
            has_ext_gpos = any(
                getattr(lkp, "LookupType", 0) == 9
                for lkp in (getattr(lookup_list, "Lookup", []) or [])
            )
        sample_glyphs = [g for g in font.getGlyphOrder() if g not in {".notdef", "space"}][:40]
        glyf_table = font["glyf"] if "glyf" in font else None
        for gname in sample_glyphs:
            if glyf_table is not None and gname in glyf_table:
                glyph = glyf_table[gname]
                if glyph.isComposite():
                    transforms = [
                        tuple(comp.transform[0]) + tuple(comp.transform[1])
                        for comp in getattr(glyph, "components", [])
                        if hasattr(comp, "transform") and comp.transform is not None
                    ]
                    if transforms:
                        comp_res = check_redarrow_rules([], upm, {**cfg, "transforms": transforms})
                        for warn in comp_res["warnings"]:
                            redarrow_warnings.append({"glyph": gname, **warn})
                    continue
            contours = _extract_glyf_contours(font, gname)
            if not contours:
                continue
            glyph_qerr, glyph_mode = _measure_quad_curve_error_upm1000(contours, upm)
            if glyph_mode == "cubic_to_quad_deviation":
                quad_curve_mode = glyph_mode
            elif (
                glyph_mode == "native_glyf_quadratic"
                and quad_curve_mode != "cubic_to_quad_deviation"
            ):
                quad_curve_mode = glyph_mode
            if glyph_qerr > measured_quad_err:
                measured_quad_err = glyph_qerr
            res = check_redarrow_rules(contours, upm, cfg)
            for err in res["errors"]:
                redarrow_errors.append({"glyph": gname, **err})
            for warn in res["warnings"]:
                redarrow_warnings.append({"glyph": gname, **warn})
            if gname in {"H", "I", "l", "n", "o"} and gname not in stemplow_stems:
                first_seg = contours[0]["segments"][0]
                probe = _eval_segment(first_seg, 0.5)
                measured = measure_stem_plow_thickness(
                    contours, probe, italic_angle=italic_angle, anchored=True
                )
                if measured is not None:
                    stemplow_stems[gname] = float(measured)

    rmx_guardrails = rmx_power_law_weight_remap(
        w_master=float(cfg.get("w_master", 400.0)),
        delta_w=float(cfg.get("delta_w", 0.0)),
        scale=float(cfg.get("scale", 1.0)),
        power=float(cfg.get("power", 0.5)),
        w_ref=float(cfg.get("w_ref", 100.0)),
    )
    return {
        "font_path": str(target),
        "redarrow_errors": redarrow_errors,
        "redarrow_warnings": redarrow_warnings,
        "stemplow_stems": stemplow_stems,
        "quad_curve_max_err_upm1000": measured_quad_err,
        "quad_curve_measurement_mode": quad_curve_mode,
        "fea_lint_issues": fea_lint_issues,
        "rmx_guardrails": rmx_guardrails,
        "glyphs4_defaults": {
            "quad_curve_error_budget": GLYPHS4_QUAD_ERR_BUDGET,
            "blueScale": 0.04,
            "TTFMinimumDistance": 0.25,
            "TTFOvershootSuppressionBelowPPM": 40,
            "use_extension_kerning": has_ext_gpos,
            "export_kern_table": has_kern_table,
        },
    }
