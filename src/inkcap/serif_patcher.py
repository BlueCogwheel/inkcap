"""Non-destructive static patch overlay adapter for Inkcap Serif."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otTables, ttProgram

from inkcap import config_io, polish_helpers, sans_ot_helpers, serif_oblique
from inkcap.recipe import BuildRecipe

_STYLE_SLUGS: dict[str, str] = {
    "Regular": "Regular",
    "Bold": "Bold",
    "Italic": "Italic",
    "Bold Italic": "BoldItalic",
    "regular": "Regular",
    "bold": "Bold",
    "italic": "Italic",
    "bold_italic": "BoldItalic",
}

_PARITY_CODEPOINTS: tuple[int, ...] = (0x2009, 0x2014, 0x2015, 0x00A0)
_GREEK_TONOS_CODEPOINTS: tuple[int, ...] = (
    0x03AC,
    0x03AD,
    0x03AE,
    0x03AF,
    0x03CC,
    0x03CD,
    0x03CE,
)
_DEFAULT_THETA_EFF_DEG: float = 8.2
_SERIF_UPRIGHT_SPACE_UPM_RATIO: float = 0.240  # 240u @ 1000 UPM
_SERIF_ITALIC_SPACE_UPM_RATIO: float = 0.255  # 255u @ 1000 UPM


def _cu2qu_max_err(upm: int) -> float:
    return 1.0 if upm <= 1000 else 2.0


def _unwrap_ext_subtable(raw_st: Any, lookup_type: int) -> tuple[int, Any]:
    if lookup_type == 9 and hasattr(raw_st, "ExtSubTable"):
        return int(raw_st.ExtensionLookupType), raw_st.ExtSubTable
    return lookup_type, raw_st


def _estimate_vertical_stem(font: TTFont, style: str) -> float:
    cmap = font.getBestCmap() or {}
    glyf = font["glyf"]
    for ch in ("l", "I", "H"):
        gname = cmap.get(ord(ch))
        if gname and gname in glyf:
            glyph = glyf[gname]
            if not glyph.isComposite() and glyph.numberOfContours > 0:
                glyph.recalcBounds(glyf)
                width = float(glyph.xMax - glyph.xMin)
                if 30.0 <= width <= 220.0:
                    return width
    return 132.0 if "Bold" in style else 88.0


def _update_name_table(font: TTFont, style: str) -> None:
    name_tbl = font["name"]
    slug = _STYLE_SLUGS.get(style, style.replace(" ", ""))
    full_name = "Inkcap Serif" if style == "Regular" else f"Inkcap Serif {style}"
    ps_name = f"InkcapSerif-{slug}"
    records: dict[int, str] = {
        1: "Inkcap Serif",
        2: style,
        4: full_name,
        6: ps_name,
        16: "Inkcap Serif",
        17: style,
    }
    for name_id, value in records.items():
        name_tbl.setName(value, name_id, 3, 1, 0x409)


def _shear_cubic_with_extrema_and_tunni(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    k_shear: float,
    pivot_y: float,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    sp0 = serif_oblique.shear_point(p0[0], p0[1], k_shear, pivot_y)
    sp1 = serif_oblique.shear_point(p1[0], p1[1], k_shear, pivot_y)
    sp2 = serif_oblique.shear_point(p2[0], p2[1], k_shear, pivot_y)
    sp3 = serif_oblique.shear_point(p3[0], p3[1], k_shear, pivot_y)

    ts = serif_oblique.cubic_extrema_ts(sp0, sp1, sp2, sp3)
    segments: list[
        tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
    ] = []
    cur = (sp0, sp1, sp2, sp3)
    consumed = 0.0
    for t in ts:
        denom = 1.0 - consumed
        if denom <= 1e-6:
            break
        local_t = (t - consumed) / denom
        if 1e-4 < local_t < 1.0 - 1e-4:
            left, cur = serif_oblique.split_cubic_at_t(*cur, local_t)
            segments.append(left)
            consumed = t
    segments.append(cur)

    result: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    for seg in segments:
        _, bp1, bp2, bp3 = serif_oblique.balance_tunni_cubic(*seg)
        result.append((bp1, bp2, bp3))
    return result


def _elevate_quad_to_cubic(
    p0: tuple[float, float],
    q1: tuple[float, float],
    p2: tuple[float, float],
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Exact degree elevation of a quadratic Bezier segment (p0, q1, p2) to cubic."""
    c1 = (p0[0] + (2.0 / 3.0) * (q1[0] - p0[0]), p0[1] + (2.0 / 3.0) * (q1[1] - p0[1]))
    c2 = (p2[0] + (2.0 / 3.0) * (q1[0] - p2[0]), p2[1] + (2.0 / 3.0) * (q1[1] - p2[1]))
    return c1, c2, p2


def _expand_qcurve_segments(
    cur_pt: tuple[float, float],
    args: tuple[Any, ...],
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Expand a fontTools qCurveTo call (with implied on-curve midpoints) to (p0, q1, p2)."""
    pts = [(float(p[0]), float(p[1])) for p in args if p is not None]
    if not pts:
        return []
    if len(pts) == 1:
        return [(cur_pt, cur_pt, pts[0])]
    segments: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    start = cur_pt
    for idx in range(len(pts) - 1):
        off = pts[idx]
        if idx == len(pts) - 2:
            end = pts[idx + 1]
        else:
            nxt = pts[idx + 1]
            end = (0.5 * (off[0] + nxt[0]), 0.5 * (off[1] + nxt[1]))
        segments.append((start, off, end))
        start = end
    return segments


_Point2D = tuple[float, float]
_Segment = tuple[str, _Point2D, tuple[_Point2D, ...]]
_Contour = tuple[_Point2D, list[_Segment]]


def _signed_area_polyline(pts: list[_Point2D]) -> float:
    """Shoelace signed area (negative = CW in Y-up TrueType coords)."""
    n = len(pts)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        area += x0 * y1 - x1 * y0
    return 0.5 * area


def _unit_normal_x(tx: float, ty: float, orient: float) -> float:
    """Horizontal component of the outward-from-ink unit normal for tangent (tx, ty)."""
    length = math.hypot(tx, ty)
    if length < 1e-9:
        return 0.0
    return orient * (-ty / length)


def _segment_end_normals(seg: _Segment, orient: float) -> tuple[float, float]:
    """Return (nx_start, nx_end) horizontal outward normals for a line or cubic segment."""
    kind, p0, args = seg
    if kind == "line":
        p1 = args[0]
        nx = _unit_normal_x(p1[0] - p0[0], p1[1] - p0[1], orient)
        return (nx, nx)
    c1, c2, p3 = args
    # Start tangent: p0 -> c1, falling back to c2 then p3 if handle is degenerate.
    stx, sty = c1[0] - p0[0], c1[1] - p0[1]
    if math.hypot(stx, sty) < 1e-9:
        stx, sty = c2[0] - p0[0], c2[1] - p0[1]
    if math.hypot(stx, sty) < 1e-9:
        stx, sty = p3[0] - p0[0], p3[1] - p0[1]
    # End tangent: c2 -> p3, falling back to c1 then p0 if handle is degenerate.
    etx, ety = p3[0] - c2[0], p3[1] - c2[1]
    if math.hypot(etx, ety) < 1e-9:
        etx, ety = p3[0] - c1[0], p3[1] - c1[1]
    if math.hypot(etx, ety) < 1e-9:
        etx, ety = p3[0] - p0[0], p3[1] - p0[1]
    return (_unit_normal_x(stx, sty, orient), _unit_normal_x(etx, ety, orient))


def _vertex_dx(nx_in: float, nx_out: float, dx_comp: float) -> float:
    """Resolve vertex horizontal stem compensation from incoming/outgoing edge normals."""
    if nx_in * nx_out < -1e-6:
        # Opposite X normals (acute cusp/serif apex): cancel via mean to avoid tearing.
        return 0.5 * (nx_in + nx_out) * dx_comp
    if abs(nx_in) >= abs(nx_out):
        return nx_in * dx_comp
    return nx_out * dx_comp


def _offset_contours_horizontal_normal(
    contours: list[_Contour],
    dx_comp: float,
) -> list[_Contour]:
    """Winding-aware horizontal contour normal offset preserving crossbars and tangent joins."""
    if dx_comp <= 0.0 or not contours:
        return contours

    total_area = sum(
        _signed_area_polyline([start_pt, *(seg[2][-1] for seg in segs)])
        for start_pt, segs in contours
        if segs
    )
    # Standard TrueType glyphs have CW outer (negative area) / CCW inner contours.
    # If overall area is positive (reversed winding), flip normal orientation.
    orient = 1.0 if total_area <= 0.0 else -1.0

    offset_contours: list[_Contour] = []
    for start_pt, segs in contours:
        if not segs:
            offset_contours.append((start_pt, segs))
            continue
        seg_normals = [_segment_end_normals(seg, orient) for seg in segs]
        m = len(segs)
        # Vertex i is the start point of segs[i] (and end point of segs[i - 1]).
        v_dx = [
            _vertex_dx(seg_normals[(i - 1) % m][1], seg_normals[i][0], dx_comp)
            for i in range(m)
        ]
        new_segs: list[_Segment] = []
        for i, (kind, p0, args) in enumerate(segs):
            d_start = v_dx[i]
            d_end = v_dx[(i + 1) % m]
            np0 = (p0[0] + d_start, p0[1])
            if kind == "line":
                p1 = args[0]
                new_segs.append(("line", np0, ((p1[0] + d_end, p1[1]),)))
            else:
                c1, c2, p3 = args
                new_segs.append(
                    (
                        "cubic",
                        np0,
                        (
                            (c1[0] + d_start, c1[1]),
                            (c2[0] + d_end, c2[1]),
                            (p3[0] + d_end, p3[1]),
                        ),
                    )
                )
        offset_contours.append((new_segs[0][1], new_segs))
    return offset_contours


def _shear_simple_glyph(
    glyph_name: str,
    glyf: Any,
    glyph_set: Any,
    k_shear: float,
    pivot_y: float,
    dx_comp: float,
    max_err: float,
) -> tuple[int, int]:
    rec = RecordingPen()
    glyph_set[glyph_name].draw(rec)
    if not rec.value:
        return 0, 0

    def _shear_pt(x: float, y: float) -> _Point2D:
        return serif_oblique.shear_point(x, y, k_shear, pivot_y)

    # First pass: build sheared contours (applying exact elevation + extrema split + Tunni).
    contours: list[_Contour] = []
    cur_start: _Point2D | None = None
    cur_segs: list[_Segment] = []
    cur_pt: _Point2D = (0.0, 0.0)
    cur_sheared: _Point2D = (0.0, 0.0)
    raw_start: _Point2D = (0.0, 0.0)
    curves_processed = 0
    extrema_splits = 0

    def _flush_contour() -> None:
        nonlocal cur_start, cur_segs
        if cur_start is not None:
            contours.append((cur_start, cur_segs))
        cur_start = None
        cur_segs = []

    for op, args in rec.value:
        if op == "moveTo":
            _flush_contour()
            p = args[0]
            raw_start = (float(p[0]), float(p[1]))
            cur_pt = raw_start
            cur_sheared = _shear_pt(raw_start[0], raw_start[1])
            cur_start = cur_sheared
        elif op == "lineTo":
            p = args[0]
            raw_end = (float(p[0]), float(p[1]))
            sheared_end = _shear_pt(raw_end[0], raw_end[1])
            cur_segs.append(("line", cur_sheared, (sheared_end,)))
            cur_pt = raw_end
            cur_sheared = sheared_end
        elif op == "qCurveTo":
            if any(p is None for p in args):
                non_null = [p for p in args if p is not None]
                for p in non_null:
                    raw_end = (float(p[0]), float(p[1]))
                    sheared_end = _shear_pt(raw_end[0], raw_end[1])
                    cur_segs.append(("line", cur_sheared, (sheared_end,)))
                    cur_pt = raw_end
                    cur_sheared = sheared_end
            else:
                for p0, q1, p2 in _expand_qcurve_segments(cur_pt, args):
                    c1, c2, c3 = _elevate_quad_to_cubic(p0, q1, p2)
                    out_segs = _shear_cubic_with_extrema_and_tunni(
                        p0, c1, c2, c3, k_shear, pivot_y
                    )
                    curves_processed += 1
                    extrema_splits += max(0, len(out_segs) - 1)
                    for bp1, bp2, bp3 in out_segs:
                        cur_segs.append(("cubic", cur_sheared, (bp1, bp2, bp3)))
                        cur_sheared = bp3
                    cur_pt = p2
        elif op == "curveTo":
            if len(args) == 3:
                p1, p2, p3 = (
                    (float(args[0][0]), float(args[0][1])),
                    (float(args[1][0]), float(args[1][1])),
                    (float(args[2][0]), float(args[2][1])),
                )
                out_segs = _shear_cubic_with_extrema_and_tunni(
                    cur_pt, p1, p2, p3, k_shear, pivot_y
                )
                curves_processed += 1
                extrema_splits += max(0, len(out_segs) - 1)
                for bp1, bp2, bp3 in out_segs:
                    cur_segs.append(("cubic", cur_sheared, (bp1, bp2, bp3)))
                    cur_sheared = bp3
                cur_pt = p3
            else:
                for p in args:
                    raw_end = (float(p[0]), float(p[1]))
                    sheared_end = _shear_pt(raw_end[0], raw_end[1])
                    cur_segs.append(("line", cur_sheared, (sheared_end,)))
                    cur_pt = raw_end
                    cur_sheared = sheared_end
        elif op == "closePath":
            _flush_contour()
            cur_pt = raw_start
            cur_sheared = _shear_pt(raw_start[0], raw_start[1])
        elif op == "endPath":
            _flush_contour()

    _flush_contour()

    # Second pass: winding-aware horizontal contour normal offset for stem compensation.
    if dx_comp > 0.0:
        contours = _offset_contours_horizontal_normal(contours, dx_comp)

    # Third pass: replay into TTGlyphPen via Cu2QuPen.
    tt_pen = TTGlyphPen(None)
    cu2qu = Cu2QuPen(tt_pen, max_err=max_err, reverse_direction=False)
    for start_pt, segs in contours:
        if not segs:
            continue
        cu2qu.moveTo(start_pt)
        for kind, _p0, seg_args in segs:
            if kind == "line":
                cu2qu.lineTo(seg_args[0])
            else:
                cu2qu.curveTo(seg_args[0], seg_args[1], seg_args[2])
        cu2qu.closePath()

    new_glyph = tt_pen.glyph()
    new_glyph.program = ttProgram.Program()
    glyf[glyph_name] = new_glyph
    return curves_processed, extrema_splits


def _fix_greek_italic_tonos(font: TTFont, min_gap_units: int = 35) -> int:
    """Ensure Greek tonos composite marks keep clean vertical clearance above sheared bases."""
    glyf = font["glyf"]
    cmap = font.getBestCmap() or {}
    adjusted = 0
    for cp in _GREEK_TONOS_CODEPOINTS:
        gname = cmap.get(cp)
        if not gname or gname not in glyf:
            continue
        glyph = glyf[gname]
        if not glyph.isComposite() or not getattr(glyph, "components", None):
            continue
        if len(glyph.components) < 2:
            continue
        base_comp, mark_comp = glyph.components[0], glyph.components[1]
        base_glyph = glyf[base_comp.glyphName]
        mark_glyph = glyf[mark_comp.glyphName]
        base_glyph.recalcBounds(glyf)
        mark_glyph.recalcBounds(glyf)
        base_top = int(getattr(base_glyph, "yMax", 0)) + int(getattr(base_comp, "y", 0))
        mark_bot = int(getattr(mark_glyph, "yMin", 0)) + int(getattr(mark_comp, "y", 0))
        if mark_bot < base_top + min_gap_units:
            lift = (base_top + min_gap_units) - mark_bot
            mark_comp.y = int(getattr(mark_comp, "y", 0)) + lift
            glyph.program = ttProgram.Program()
            glyph.recalcBounds(glyf)
            adjusted += 1
    return adjusted


def _shear_glyphs_and_composites(
    font: TTFont,
    spec: serif_oblique.ObliqueShearSpec,
) -> tuple[int, int, int, int]:
    glyf = font["glyf"]
    glyph_set = font.getGlyphSet()
    upm = int(font["head"].unitsPerEm)
    max_err = _cu2qu_max_err(upm)
    k = spec.k_shear
    pivot_y = spec.pivot_y
    dx_comp = spec.dx_comp

    simple_names: list[str] = []
    composite_names: list[str] = []
    for gname in font.getGlyphOrder():
        glyph = glyf[gname]
        if glyph.isComposite():
            composite_names.append(gname)
        elif glyph.numberOfContours > 0:
            simple_names.append(gname)

    total_curves = 0
    total_extrema = 0
    for gname in simple_names:
        c_cnt, e_cnt = _shear_simple_glyph(
            gname, glyf, glyph_set, k, pivot_y, dx_comp, max_err
        )
        total_curves += c_cnt
        total_extrema += e_cnt
        glyf[gname].recalcBounds(glyf)

    for gname in composite_names:
        glyph = glyf[gname]
        if hasattr(glyph, "components"):
            for comp in glyph.components:
                cx = float(getattr(comp, "x", 0))
                cy = float(getattr(comp, "y", 0))
                comp.x = int(round(cx + k * cy))
        glyph.program = ttProgram.Program()
        glyph.recalcBounds(glyf)

    return len(simple_names), len(composite_names), total_curves, total_extrema


def _shear_anchor_obj(anchor: Any, k_shear: float, pivot_y: float) -> bool:
    if anchor is None or not hasattr(anchor, "XCoordinate"):
        return False
    anchor.XCoordinate = serif_oblique.shear_anchor_x(
        float(anchor.XCoordinate),
        float(anchor.YCoordinate),
        k_shear,
        pivot_y,
    )
    return True


def _shear_gpos_anchors(font: TTFont, k_shear: float, pivot_y: float) -> int:
    if "GPOS" not in font:
        return 0
    gpos = font["GPOS"].table
    if not gpos.LookupList:
        return 0
    sheared = 0
    for lookup in gpos.LookupList.Lookup:
        for raw_st in lookup.SubTable:
            eff_lt, st = _unwrap_ext_subtable(raw_st, lookup.LookupType)
            if eff_lt == 4:
                for rec in st.MarkArray.MarkRecord:
                    sheared += int(_shear_anchor_obj(rec.MarkAnchor, k_shear, pivot_y))
                for brec in st.BaseArray.BaseRecord:
                    for anc in brec.BaseAnchor:
                        sheared += int(_shear_anchor_obj(anc, k_shear, pivot_y))
            elif eff_lt == 5:
                for rec in st.MarkArray.MarkRecord:
                    sheared += int(_shear_anchor_obj(rec.MarkAnchor, k_shear, pivot_y))
                for la in st.LigatureArray.LigatureAttach:
                    for crec in la.ComponentRecord:
                        for anc in crec.LigatureAnchor:
                            sheared += int(_shear_anchor_obj(anc, k_shear, pivot_y))
            elif eff_lt == 6:
                for rec in st.Mark1Array.MarkRecord:
                    sheared += int(_shear_anchor_obj(rec.MarkAnchor, k_shear, pivot_y))
                for m2rec in st.Mark2Array.Mark2Record:
                    for anc in m2rec.Mark2Anchor:
                        sheared += int(_shear_anchor_obj(anc, k_shear, pivot_y))
    return sheared


def _lookup_existing_kern(font: TTFont, g1: str, g2: str) -> int:
    if "GPOS" not in font:
        return 0
    gpos = font["GPOS"].table
    if not gpos.LookupList:
        return 0
    total = 0
    for lookup in gpos.LookupList.Lookup:
        for raw_st in lookup.SubTable:
            eff_lt, st = _unwrap_ext_subtable(raw_st, lookup.LookupType)
            if eff_lt != 2:
                continue
            if st.Format == 1 and g1 in st.Coverage.glyphs:
                idx = st.Coverage.glyphs.index(g1)
                for pvr in st.PairSet[idx].PairValueRecord:
                    if pvr.SecondGlyph == g2 and pvr.Value1 and pvr.Value1.XAdvance:
                        total += int(pvr.Value1.XAdvance)
            elif st.Format == 2 and g1 in st.Coverage.glyphs:
                c1 = st.ClassDef1.classDefs.get(g1, 0)
                c2 = st.ClassDef2.classDefs.get(g2, 0)
                vr = st.Class1Record[c1].Class2Record[c2].Value1
                if vr and vr.XAdvance:
                    total += int(vr.XAdvance)
    return total


def _append_pair_pos_delta_lookup(font: TTFont, deltas: dict[tuple[str, str], int]) -> int:
    if not deltas or "GPOS" not in font:
        return 0
    gorder = set(font.getGlyphOrder())
    grouped: dict[str, list[tuple[str, int]]] = {}
    for (g1, g2), dx in sorted(deltas.items()):
        if dx != 0 and g1 in gorder and g2 in gorder:
            grouped.setdefault(g1, []).append((g2, int(dx)))
    if not grouped:
        return 0

    gpos = font["GPOS"].table
    glyph_order_idx = {g: i for i, g in enumerate(font.getGlyphOrder())}
    first_glyphs = sorted(grouped.keys(), key=lambda g: glyph_order_idx[g])

    cov = otTables.Coverage()
    cov.glyphs = first_glyphs
    pair_sets: list[otTables.PairSet] = []
    pair_count = 0
    for g1 in first_glyphs:
        ps = otTables.PairSet()
        pvrs: list[otTables.PairValueRecord] = []
        for g2, dx in sorted(grouped[g1], key=lambda item: glyph_order_idx[item[0]]):
            pvr = otTables.PairValueRecord()
            pvr.SecondGlyph = g2
            vr1 = otTables.ValueRecord()
            vr1.XAdvance = dx
            pvr.Value1 = vr1
            pvr.Value2 = None
            pvrs.append(pvr)
            pair_count += 1
        ps.PairValueRecord = pvrs
        ps.PairValueCount = len(pvrs)
        pair_sets.append(ps)

    st = otTables.PairPos()
    st.Format = 1
    st.Coverage = cov
    st.ValueFormat1 = 0x0004  # XAdvance
    st.ValueFormat2 = 0x0000
    st.PairSet = pair_sets
    st.PairSetCount = len(pair_sets)

    lookup = otTables.Lookup()
    lookup.LookupType = 2
    lookup.LookupFlag = 0
    lookup.SubTable = [st]
    lookup.SubTableCount = 1

    new_idx = len(gpos.LookupList.Lookup)
    gpos.LookupList.Lookup.append(lookup)
    gpos.LookupList.LookupCount = len(gpos.LookupList.Lookup)

    attached = False
    for fr in gpos.FeatureList.FeatureRecord:
        if fr.FeatureTag == "kern":
            fr.Feature.LookupListIndex.append(new_idx)
            fr.Feature.LookupCount = len(fr.Feature.LookupListIndex)
            attached = True
    if not attached:
        feat = otTables.Feature()
        feat.FeatureParams = None
        feat.LookupListIndex = [new_idx]
        feat.LookupCount = 1
        frec = otTables.FeatureRecord()
        frec.FeatureTag = "kern"
        frec.Feature = feat
        feat_index = len(gpos.FeatureList.FeatureRecord)
        gpos.FeatureList.FeatureRecord.append(frec)
        gpos.FeatureList.FeatureCount = len(gpos.FeatureList.FeatureRecord)
        if gpos.ScriptList is not None:
            for script_rec in gpos.ScriptList.ScriptRecord:
                script = script_rec.Script
                if script.DefaultLangSys is not None:
                    script.DefaultLangSys.FeatureIndex.append(feat_index)
                    script.DefaultLangSys.FeatureCount = len(script.DefaultLangSys.FeatureIndex)
                for lang_rec in script.LangSysRecord:
                    lang_rec.LangSys.FeatureIndex.append(feat_index)
                    lang_rec.LangSys.FeatureCount = len(lang_rec.LangSys.FeatureIndex)
        sans_ot_helpers.sort_feature_list(gpos)
    return pair_count


def _fix_zero_width_bases(font: TTFont) -> list[str]:
    """Ensure spacing base character U+02BB (turned comma / okina) has positive width."""
    cmap = font.getBestCmap() or {}
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    fixed: list[str] = []
    if 0x02BB not in cmap:
        return fixed
    gname = cmap[0x02BB]
    adv, _lsb = hmtx[gname]
    if adv > 0:
        return fixed
    glyph = glyf[gname]
    glyph.recalcBounds(glyf)
    ref_adv = 240
    ref_lsb = 65
    if 0x02BC in cmap:
        r_adv, r_lsb = hmtx[cmap[0x02BC]]
        if r_adv > 0:
            ref_adv = int(r_adv)
            ref_lsb = max(40, int(r_lsb))
    ink_w = max(0, int(getattr(glyph, "xMax", 0)) - int(getattr(glyph, "xMin", 0)))
    shift_x = ref_lsb - int(getattr(glyph, "xMin", 0))
    if shift_x != 0 and not glyph.isComposite() and getattr(glyph, "numberOfContours", 0) > 0:
        from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

        glyph.coordinates = GlyphCoordinates([(x + shift_x, y) for x, y in glyph.coordinates])
        glyph.program = ttProgram.Program()
        glyph.recalcBounds(glyf)
    new_adv = max(ref_adv, ink_w + 2 * ref_lsb)
    hmtx[gname] = (new_adv, int(getattr(glyph, "xMin", ref_lsb)))
    fixed.append("U+02BB")
    return fixed


def _ensure_kai_case_counterpart(font: TTFont) -> bool:
    """Add U+03CF (Greek Capital Kai Symbol) as uppercase counterpart of U+03D7."""
    cmap = font.getBestCmap() or {}
    if 0x03D7 not in cmap or 0x03CF in cmap:
        return False
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    src_name = cmap[0x03D7]
    dst_name = "uni03CF"
    glyph_order = list(font.getGlyphOrder())
    if dst_name not in glyph_order:
        glyph_order.append(dst_name)
        font.setGlyphOrder(glyph_order)

    x_height = float(getattr(font["OS/2"], "sxHeight", 460) or 460)
    cap_height = float(getattr(font["OS/2"], "sCapHeight", 700) or 700)
    scale = cap_height / max(1.0, x_height)

    from fontTools.pens.recordingPen import DecomposingRecordingPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

    glyph_set = font.getGlyphSet()
    rec = DecomposingRecordingPen(glyph_set)
    glyph_set[src_name].draw(rec)
    tt_pen = TTGlyphPen(None)
    cu2qu = Cu2QuPen(
        tt_pen,
        max_err=_cu2qu_max_err(int(font["head"].unitsPerEm)),
        reverse_direction=False,
    )
    rec.replay(TransformPen(cu2qu, (scale * 0.92, 0.0, 0.0, scale, 0.0, 0.0)))
    out = tt_pen.glyph()
    out.coordinates = GlyphCoordinates(
        [(int(round(x)), int(round(y))) for x, y in out.coordinates]
    )
    out.program = ttProgram.Program()
    out.recalcBounds(glyf)
    src_adv, _ = hmtx[src_name]
    new_adv = max(int(round(src_adv * scale * 0.92)), int(out.xMax) + 40)
    glyf[dst_name] = out
    hmtx[dst_name] = (new_adv, int(out.xMin))
    if "vmtx" in font:
        if src_name in font["vmtx"].metrics:
            font["vmtx"][dst_name] = font["vmtx"][src_name]
        else:
            font["vmtx"][dst_name] = (int(font["head"].unitsPerEm), 0)
    sans_ot_helpers.add_unicode_mapping(font, 0x03CF, dst_name)
    return True


def _normalize_serif_space_widths(font: TTFont, is_italic: bool) -> dict[str, int]:
    """Set U+0020 and U+00A0 advance widths to 24.0% (upright) or 25.5% (italic) of UPM."""
    if "cmap" not in font or "hmtx" not in font or "head" not in font:
        return {}
    cmap = font.getBestCmap() or {}
    hmtx = font["hmtx"]
    upm = int(font["head"].unitsPerEm)
    ratio = _SERIF_ITALIC_SPACE_UPM_RATIO if is_italic else _SERIF_UPRIGHT_SPACE_UPM_RATIO
    target_adv = int(round(ratio * upm))
    updated: dict[str, int] = {}
    for cp in (0x0020, 0x00A0):
        gname = cmap.get(cp)
        if gname and gname in hmtx.metrics:
            _old_adv, lsb = hmtx.metrics[gname]
            hmtx.metrics[gname] = (target_adv, int(lsb))
            updated[f"U+{cp:04X}"] = target_adv
    return updated


def _build_literata_kern_deltas(font: TTFont, is_italic: bool) -> dict[tuple[str, str], int]:
    """Compute targeted delta adjustments for Literata #53, H e, S k, italic d ., and AV/A*."""
    targets: dict[tuple[str, str], int] = {
        ("H", "e"): 0 if not is_italic else 4,
        ("S", "k"): -8,
        ("k", "comma"): -24,
    }
    if is_italic:
        targets[("d", "period")] = -20
        targets[("d", "comma")] = -20
        targets[("A", "V")] = -208
        gorder = set(font.getGlyphOrder())
        if "period" in gorder:
            for gname in sorted(gorder):
                if gname.endswith(".sc"):
                    targets[(gname, "period")] = 8
    else:
        targets[("A", "asterisk")] = -170
    deltas: dict[tuple[str, str], int] = {}
    for pair, desired in targets.items():
        current = _lookup_existing_kern(font, pair[0], pair[1])
        delta = desired - current
        if delta != 0:
            deltas[pair] = delta
    return deltas


def _patch_single_style(
    src_path: Path,
    dst_path: Path,
    style: str,
    theta_eff_deg: float,
) -> dict[str, Any]:
    with TTFont(src_path) as font:
        if "fvar" in font:
            raise ValueError(
                f"Refusing to mutate variable font input (contains fvar table): {src_path}"
            )

        is_italic = "Italic" in style
        _update_name_table(font, style)

        shear_info: dict[str, Any] | None = None
        simple_sheared = 0
        composites_sheared = 0
        anchors_sheared = 0

        if is_italic:
            theta_base = max(0.0, -float(font["post"].italicAngle))
            x_height = float(font["OS/2"].sxHeight)
            stem_v = _estimate_vertical_stem(font, style)
            spec = serif_oblique.compute_oblique_shear_spec(
                theta_base_deg=theta_base,
                theta_eff_deg=theta_eff_deg,
                x_height=x_height,
                stem_v=stem_v,
            )
            (
                simple_sheared,
                composites_sheared,
                curves_tunni_processed,
                extrema_splits,
            ) = _shear_glyphs_and_composites(font, spec)
            greek_tonos_adjusted = _fix_greek_italic_tonos(font)
            anchors_sheared = _shear_gpos_anchors(font, spec.k_shear, spec.pivot_y)
            font["post"].italicAngle = spec.post_italic_angle
            font["hhea"].caretSlopeRun = spec.caret_slope_run
            font["hhea"].caretSlopeRise = spec.caret_slope_rise
            slope_err = abs(
                math.degrees(math.atan(spec.caret_slope_run / spec.caret_slope_rise))
                - spec.theta_eff_deg
            )
            shear_info = {
                "theta_base_deg": spec.theta_base_deg,
                "theta_eff_deg": spec.theta_eff_deg,
                "k_shear": round(spec.k_shear, 6),
                "pivot_y": spec.pivot_y,
                "dx_comp": round(spec.dx_comp, 4),
                "dx_comp_applied": True,
                "caret_slope_run": spec.caret_slope_run,
                "caret_slope_rise": spec.caret_slope_rise,
                "hhea_slope_error_deg": round(slope_err, 6),
                "post_italic_angle": spec.post_italic_angle,
                "simple_glyphs_sheared": simple_sheared,
                "composites_sheared": composites_sheared,
                "curves_tunni_processed": curves_tunni_processed,
                "extrema_splits": extrema_splits,
                "greek_tonos_adjusted": greek_tonos_adjusted,
                "anchors_sheared": anchors_sheared,
            }
        else:
            font["post"].italicAngle = 0.0
            font["hhea"].caretSlopeRun = 0
            font["hhea"].caretSlopeRise = 1

        zero_width_fixed = _fix_zero_width_bases(font)
        space_widths = _normalize_serif_space_widths(font, is_italic=is_italic)
        kai_added = _ensure_kai_case_counterpart(font)
        sc_extra = polish_helpers.complete_small_caps_coverage(
            font, scale_x=0.82, scale_y=0.78
        )
        kern_deltas = _build_literata_kern_deltas(font, is_italic=is_italic)
        kern_pairs_added = _append_pair_pos_delta_lookup(font, kern_deltas)

        cmap = font.getBestCmap() or {}
        parity_present = all(cp in cmap for cp in _PARITY_CODEPOINTS)
        greek_tonos_present = sum(1 for cp in _GREEK_TONOS_CODEPOINTS if cp in cmap)

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        font.save(dst_path)

        return {
            "output_path": str(dst_path),
            "is_italic": is_italic,
            "shear": shear_info,
            "kern_pairs_adjusted": kern_pairs_added,
            "zero_width_fixed": zero_width_fixed,
            "space_widths": space_widths,
            "kai_capital_added": kai_added,
            "sc_extra": sc_extra,
            "greek_tonos_present": greek_tonos_present,
            "parity_present": parity_present,
            "post_italic_angle": float(font["post"].italicAngle),
            "caret_slope_run": int(font["hhea"].caretSlopeRun),
            "caret_slope_rise": int(font["hhea"].caretSlopeRise),
        }


def patch_serif_family(
    input_paths: dict[str, Path],
    output_dir: Path,
    recipe: BuildRecipe,
) -> dict[str, Any]:
    """Apply static-only delta-shear and bug-fix patch overlays for Inkcap Serif."""
    if not input_paths:
        raise ValueError("input_paths must be a non-empty mapping of style -> TTF path")

    serif_spec = recipe.families.get("serif")
    options = serif_spec.options if serif_spec is not None else {}
    theta_eff_deg = float(options.get("theta_eff_deg", _DEFAULT_THETA_EFF_DEG))
    if not (5.0 <= theta_eff_deg <= 9.0):
        raise ValueError(
            f"theta_eff_deg must be within [5.0, 9.0] degrees, got {theta_eff_deg}"
        )

    # Fail closed before writing anything if any input is a variable font.
    for _style, src_path in sorted(input_paths.items()):
        source = Path(src_path)
        if not source.is_file():
            raise FileNotFoundError(f"Serif upstream input not found: {source}")
        with TTFont(source) as probe:
            if "fvar" in probe:
                raise ValueError(
                    f"Refusing to mutate variable font input (contains fvar table): {source}"
                )

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    styles_summary: dict[str, dict[str, Any]] = {}
    for style, src_path in sorted(input_paths.items()):
        source = Path(src_path)
        slug = _STYLE_SLUGS.get(style, style.replace(" ", ""))
        styles_summary[style] = _patch_single_style(
            source,
            out_dir / f"InkcapSerif-{slug}.ttf",
            style=style,
            theta_eff_deg=theta_eff_deg,
        )

    summary: dict[str, Any] = {
        "family": "Inkcap Serif",
        "theta_eff_deg": theta_eff_deg,
        "style_count": len(styles_summary),
        "styles": styles_summary,
    }
    config_io.write_json_report(out_dir / "serif_patch_report.json", summary)
    return summary
