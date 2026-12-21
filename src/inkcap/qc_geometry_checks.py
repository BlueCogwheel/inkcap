"""M4 (cu2qu/subset round-trip) and M3 (scoped collision) helpers for proof_harness."""

from __future__ import annotations

import importlib
import io
import math
import unicodedata
from pathlib import Path
from typing import Any

from fontTools.pens.recordingPen import RecordingPen
from fontTools.subset import Options as SubsetOptions
from fontTools.subset import Subsetter
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otBase

SCOPED_COLLISION_PAIRS: tuple[str, ...] = (
    "¿j",
    "fi",
    "fl",
    "Ve",
    "AV",
    "To",
    "fà",
    "fé",
    "fî",
    "fô",
    "fù",
)

VARIABLE_TABLES: tuple[str, ...] = ("fvar", "gvar", "HVAR", "avar", "STAT")


def _load_mod(name: str) -> Any:
    return importlib.import_module(name)


def shape_string(
    hb_font: Any,
    hb_mod: Any,
    text: str,
    glyph_order: list[str],
) -> list[tuple[str, int, int, int]]:
    """Shape a Unicode string with HarfBuzz and return (glyph_name, x_adv, x_off, y_off)."""
    buf = hb_mod.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb_mod.shape(hb_font, buf)
    out: list[tuple[str, int, int, int]] = []
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions, strict=True):
        gid = int(info.codepoint)
        gname = glyph_order[gid] if 0 <= gid < len(glyph_order) else f"gid{gid}"
        out.append((gname, int(pos.x_advance), int(pos.x_offset), int(pos.y_offset)))
    return out


def _cubic_point(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    u = 1.0 - t
    x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
    y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
    return (x, y)


def _quad_point(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    u = 1.0 - t
    x = u**2 * p0[0] + 2 * u * t * p1[0] + t**2 * p2[0]
    y = u**2 * p0[1] + 2 * u * t * p1[1] + t**2 * p2[1]
    return (x, y)


def _measure_cubic_cu2qu_max_err(ttfont: TTFont, upm: float) -> float:
    """Measure true max deviation / UPM using fontTools.cu2qu.curve_to_quadratic."""
    cu2qu_mod = _load_mod("fontTools.cu2qu.cu2qu")
    glyph_set = ttfont.getGlyphSet()
    max_err_fu = 0.0
    tol = 0.001 * upm
    for gname in ttfont.getGlyphOrder():
        if gname not in glyph_set:
            continue
        pen = RecordingPen()
        glyph_set[gname].draw(pen)
        cur: tuple[float, float] = (0.0, 0.0)
        for op, args in pen.value:
            if op in {"moveTo", "lineTo"} and args:
                cur = (float(args[-1][0]), float(args[-1][1]))
            elif op == "curveTo" and len(args) == 3:
                pts = [
                    cur,
                    (float(args[0][0]), float(args[0][1])),
                    (float(args[1][0]), float(args[1][1])),
                    (float(args[2][0]), float(args[2][1])),
                ]
                quad_splines = cu2qu_mod.curve_to_quadratic(pts, tol)
                quad_samples: list[tuple[float, float]] = []
                if quad_splines:
                    q0 = pts[0]
                    for idx in range(1, len(quad_splines) - 1):
                        q_ctrl = quad_splines[idx]
                        q_end = (
                            quad_splines[idx + 1]
                            if idx + 1 == len(quad_splines) - 1
                            else (
                                0.5 * (q_ctrl[0] + quad_splines[idx + 1][0]),
                                0.5 * (q_ctrl[1] + quad_splines[idx + 1][1]),
                            )
                        )
                        for s in (0.0, 0.25, 0.5, 0.75, 1.0):
                            quad_samples.append(_quad_point(q0, q_ctrl, q_end, s))
                        q0 = q_end
                if quad_samples:
                    for s in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
                        cp = _cubic_point(pts[0], pts[1], pts[2], pts[3], s)
                        dist = min(math.hypot(cp[0] - qp[0], cp[1] - qp[1]) for qp in quad_samples)
                        max_err_fu = max(max_err_fu, dist)
                cur = pts[3]
    return max_err_fu / upm if upm > 0.0 else 0.0


def _glyph_outline_signature(ttfont: TTFont, glyph_name: str) -> tuple[Any, ...]:
    """Return exact rounded RecordingPen commands for a glyph (used for post v3 identity)."""
    glyph_set = ttfont.getGlyphSet()
    if glyph_name not in glyph_set:
        return ()
    pen = RecordingPen()
    glyph_set[glyph_name].draw(pen)
    return tuple(
        (
            op,
            tuple(
                (round(float(pt[0])), round(float(pt[1])))
                if isinstance(pt, tuple) and len(pt) == 2
                else pt
                for pt in args
            ),
        )
        for op, args in pen.value
    )


def _shaped_runs_equivalent(
    orig_font: TTFont,
    sub_font: TTFont,
    orig_shaped: list[tuple[str, int, int, int]],
    sub_shaped: list[tuple[str, int, int, int]],
    is_post_v3: bool,
) -> bool:
    """Compare shaped runs; for post v3 (no name table), verify outline + metric identity."""
    if orig_shaped == sub_shaped:
        return True
    if not is_post_v3 or len(orig_shaped) != len(sub_shaped):
        return False
    for (g1, x1, dx1, dy1), (g2, x2, dx2, dy2) in zip(orig_shaped, sub_shaped, strict=True):
        if (x1, dx1, dy1) != (x2, dx2, dy2):
            return False
        if g1 != g2 and _glyph_outline_signature(orig_font, g1) != _glyph_outline_signature(
            sub_font, g2
        ):
            return False
    return True


def run_m4_cu2qu_and_subset_roundtrip(
    font_path: Path,
    samples: list[str],
) -> dict[str, Any]:
    """M4: Verify cu2qu error envelope and HarfBuzz-repacked subset round-trip parity."""
    hb = _load_mod("uharfbuzz")
    has_hb_repack = hasattr(hb, "repack")
    if not has_hb_repack:
        raise RuntimeError("uharfbuzz.repack is required for M4 subset verification")

    orig_bytes = font_path.read_bytes()
    hb_orig_font = hb.Font(hb.Face(orig_bytes))

    with TTFont(font_path) as orig_font:
        orig_font.cfg[otBase.USE_HARFBUZZ_REPACKER] = True
        upm = float(orig_font["head"].unitsPerEm)
        glyph_order = orig_font.getGlyphOrder()
        is_cubic = "CFF " in orig_font or "CFF2" in orig_font
        cu2qu_err_ratio = _measure_cubic_cu2qu_max_err(orig_font, upm) if is_cubic else 0.0

        test_text = "".join(samples)
        norm_text = (
            unicodedata.normalize("NFC", test_text) + unicodedata.normalize("NFD", test_text)
        )
        options = SubsetOptions()
        options.glyph_names = True
        options.layout_features = ["*"]
        options.passthrough_tables = True
        options.drop_tables = []
        preserved_tables = [t for t in VARIABLE_TABLES if t in orig_font]

        subset_buf = io.BytesIO()
        with TTFont(font_path) as subset_target:
            subset_target.cfg[otBase.USE_HARFBUZZ_REPACKER] = True
            subsetter = Subsetter(options=options)
            subsetter.populate(text=norm_text)
            subsetter.subset(subset_target)
            subset_target.save(subset_buf)

        subset_bytes = subset_buf.getvalue()
        hb_sub_font = hb.Font(hb.Face(subset_bytes))
        with TTFont(io.BytesIO(subset_bytes)) as sub_font:
            sub_glyph_order = sub_font.getGlyphOrder()
            missing_var_tables = [t for t in preserved_tables if t not in sub_font]
            is_post_v3 = "post" in orig_font and float(orig_font["post"].formatType) == 3.0

            exact = len(missing_var_tables) == 0
            mismatches = 0
            for sample in samples:
                orig_shaped = shape_string(hb_orig_font, hb, sample, glyph_order)
                sub_shaped = shape_string(hb_sub_font, hb, sample, sub_glyph_order)
                if not _shaped_runs_equivalent(
                    orig_font, sub_font, orig_shaped, sub_shaped, is_post_v3
                ):
                    exact = False
                    mismatches += 1

    return {
        "cu2qu_max_err_upm_ratio": float(cu2qu_err_ratio),
        "cu2qu_within_tolerance": cu2qu_err_ratio <= 0.001,
        "subset_roundtrip_shaping_exact": bool(exact),
        "subset_mismatches": int(mismatches),
        "harfbuzz_repacker_available": bool(has_hb_repack),
        "upm": float(upm),
    }


def _flatten_glyph_contours(
    ttfont: TTFont,
    glyph_name: str,
    x_shift: float,
    y_shift: float,
) -> list[Any]:
    """Extract flattened shapely contour polygons (curves sampled, self-overlaps repaired)."""
    shapely_geom = _load_mod("shapely.geometry")
    glyph_set = ttfont.getGlyphSet()
    if glyph_name not in glyph_set:
        return []
    pen = RecordingPen()
    glyph_set[glyph_name].draw(pen)

    polys: list[Any] = []
    current: list[tuple[float, float]] = []
    cur_pt: tuple[float, float] = (0.0, 0.0)
    for op, args in pen.value:
        if op == "moveTo":
            if len(current) >= 3:
                poly = shapely_geom.Polygon(current)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if not poly.is_empty:
                    polys.append(poly)
            pt = args[0]
            cur_pt = (float(pt[0]) + x_shift, float(pt[1]) + y_shift)
            current = [cur_pt]
        elif op == "lineTo":
            pt = args[0]
            cur_pt = (float(pt[0]) + x_shift, float(pt[1]) + y_shift)
            current.append(cur_pt)
        elif op == "qCurveTo" and len(args) >= 2:
            pts = [(float(p[0]) + x_shift, float(p[1]) + y_shift) for p in args if p is not None]
            if len(pts) >= 2:
                for idx in range(len(pts) - 1):
                    ctrl = pts[idx]
                    end = (
                        pts[idx + 1]
                        if idx == len(pts) - 2
                        else (
                            0.5 * (ctrl[0] + pts[idx + 1][0]),
                            0.5 * (ctrl[1] + pts[idx + 1][1]),
                        )
                    )
                    for t in (0.25, 0.5, 0.75, 1.0):
                        current.append(_quad_point(cur_pt, ctrl, end, t))
                    cur_pt = end
        elif op == "curveTo" and len(args) == 3:
            c1 = (float(args[0][0]) + x_shift, float(args[0][1]) + y_shift)
            c2 = (float(args[1][0]) + x_shift, float(args[1][1]) + y_shift)
            end = (float(args[2][0]) + x_shift, float(args[2][1]) + y_shift)
            for t in (0.25, 0.5, 0.75, 1.0):
                current.append(_cubic_point(cur_pt, c1, c2, end, t))
            cur_pt = end
        elif op in {"closePath", "endPath"}:
            if len(current) >= 3:
                poly = shapely_geom.Polygon(current)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if not poly.is_empty:
                    polys.append(poly)
            current = []

    return polys


def run_m3_scoped_collidoscope(font_path: Path) -> dict[str, Any]:
    """M3: Scoped overlap scan with curve flattening, contour max, and f+diacritic split."""
    hb = _load_mod("uharfbuzz")
    shapely_ops = _load_mod("shapely.ops")
    hb_font = hb.Font(hb.Face(font_path.read_bytes()))
    non_adjacent_collisions = 0
    adjacent_max_area_ratio = 0.0
    per_contour_max_ratio = 0.0
    f_diacritic_max_ratio = 0.0
    flagged_pairs: list[str] = []

    with TTFont(font_path) as ttfont:
        upm = float(ttfont["head"].unitsPerEm)
        glyph_order = ttfont.getGlyphOrder()
        epsilon_area = max(1e-2, 1e-6 * upm * upm)
        if "fvar" in ttfont:
            var_defaults = {
                str(axis.axisTag): float(axis.defaultValue)
                for axis in ttfont["fvar"].axes
            }
            hb_font.set_variations(var_defaults)

        for pair_text in SCOPED_COLLISION_PAIRS:
            is_f_diacritic = pair_text.startswith("f") and any(ord(c) > 127 for c in pair_text)
            shaped = shape_string(hb_font, hb, pair_text, glyph_order)
            geoms: list[tuple[str, Any, list[Any]]] = []
            cursor_x = 0.0
            for gname, x_adv, x_off, y_off in shaped:
                contours = _flatten_glyph_contours(
                    ttfont,
                    gname,
                    cursor_x + float(x_off),
                    float(y_off),
                )
                merged = shapely_ops.unary_union(contours) if contours else None
                if merged is not None and not merged.is_valid:
                    merged = merged.buffer(0)
                if merged is not None and merged.is_empty:
                    merged = None
                geoms.append((gname, merged, contours))
                cursor_x += float(x_adv)

            for i in range(len(geoms)):
                g_i = geoms[i][1]
                if g_i is None:
                    continue
                for j in range(i + 1, len(geoms)):
                    g_j = geoms[j][1]
                    if g_j is None:
                        continue
                    overlap_area = float(g_i.intersection(g_j).area)
                    if overlap_area <= epsilon_area:
                        continue
                    min_area = max(epsilon_area, min(float(g_i.area), float(g_j.area)))
                    ratio = overlap_area / min_area
                    for ci in geoms[i][2]:
                        for cj in geoms[j][2]:
                            c_area = float(ci.intersection(cj).area)
                            if c_area > epsilon_area:
                                c_min = max(epsilon_area, min(float(ci.area), float(cj.area)))
                                per_contour_max_ratio = max(per_contour_max_ratio, c_area / c_min)
                    if is_f_diacritic:
                        f_diacritic_max_ratio = max(f_diacritic_max_ratio, ratio)
                        if ratio > 0.10:
                            flagged_pairs.append(pair_text)
                    elif j - i == 1:
                        adjacent_max_area_ratio = max(adjacent_max_area_ratio, ratio)
                        if ratio > 0.10:
                            flagged_pairs.append(pair_text)
                    else:
                        non_adjacent_collisions += 1
                        flagged_pairs.append(pair_text)

    return {
        "collidoscope_non_adjacent_collisions": int(non_adjacent_collisions),
        "collidoscope_adjacent_area_ratio": float(adjacent_max_area_ratio),
        "collidoscope_per_contour_max_ratio": float(per_contour_max_ratio),
        "collidoscope_f_diacritic_area_ratio": float(f_diacritic_max_ratio),
        "flagged_pairs": sorted(set(flagged_pairs)),
    }
