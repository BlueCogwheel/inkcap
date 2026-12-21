"""Shared pre-release polish helpers for Fontspector QA and outline hygiene."""

from __future__ import annotations

import math
import unicodedata
from typing import Any

from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import ttProgram
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

from inkcap import sans_ot_helpers as ot

_EXTREMA_EPS: float = 1e-12
_DEFAULT_QA_GLYPHS: tuple[str, ...] = ("A", "Aogonek", "Aring", "uni0202", "Aringacute")


def _unwrap_ext(raw_st: Any, lookup_type: int) -> tuple[int, Any]:
    if lookup_type == 7 and hasattr(raw_st, "ExtSubTable"):
        return int(raw_st.ExtensionLookupType), raw_st.ExtSubTable
    return lookup_type, raw_st


def collect_gsub_feature_inputs(
    font: TTFont, feature_tag: str
) -> tuple[set[str], dict[str, str]]:
    """Collect input glyph names and SingleSubst mappings for a GSUB feature tag."""
    inputs: set[str] = set()
    single_map: dict[str, str] = {}
    if "GSUB" not in font:
        return inputs, single_map
    gsub = font["GSUB"].table
    if gsub.FeatureList is None or gsub.LookupList is None:
        return inputs, single_map
    lookup_indices: set[int] = set()
    for rec in gsub.FeatureList.FeatureRecord:
        if rec.FeatureTag == feature_tag:
            lookup_indices.update(rec.Feature.LookupListIndex)
    for idx in sorted(lookup_indices):
        lookup = gsub.LookupList.Lookup[idx]
        for raw_st in lookup.SubTable:
            eff_lt, st = _unwrap_ext(raw_st, lookup.LookupType)
            if eff_lt == 1 and hasattr(st, "mapping"):
                for src, dst in st.mapping.items():
                    inputs.add(src)
                    single_map.setdefault(src, dst)
            elif eff_lt == 2 and hasattr(st, "mapping"):
                inputs.update(st.mapping.keys())
            elif eff_lt == 4 and hasattr(st, "ligatures"):
                inputs.update(st.ligatures.keys())
    return inputs, single_map


def _build_scaled_sc_glyph(
    font: TTFont,
    src_name: str,
    scale_x: float,
    scale_y: float,
) -> tuple[Any, int, int] | None:
    """Decompose src_name and build an integer-rounded scaled .sc glyph."""
    glyph_set = font.getGlyphSet()
    if src_name not in glyph_set:
        return None
    src_adv = int(font["hmtx"][src_name][0])
    rec = DecomposingRecordingPen(glyph_set)
    glyph_set[src_name].draw(rec)
    if not rec.value:
        return None

    tt_pen = TTGlyphPen(None)
    cu2qu = Cu2QuPen(tt_pen, max_err=1.0, reverse_direction=False)
    xform = TransformPen(cu2qu, (scale_x, 0.0, 0.0, scale_y, 0.0, 0.0))
    rec.replay(xform)
    out = tt_pen.glyph()
    if getattr(out, "numberOfContours", 0) <= 0:
        return None
    out.coordinates = GlyphCoordinates(
        [(int(round(x)), int(round(y))) for x, y in out.coordinates]
    )
    out.program = ttProgram.Program()
    out.recalcBounds(font["glyf"])

    old_glyph = font["glyf"][src_name]
    old_glyph.recalcBounds(font["glyf"])
    old_lsb = int(getattr(old_glyph, "xMin", 0))
    old_rsb = max(0, src_adv - int(getattr(old_glyph, "xMax", 0)))
    new_lsb = int(round(old_lsb * scale_x))
    new_rsb = max(0, int(round(old_rsb * scale_x)))
    shift_x = new_lsb - int(out.xMin)
    if shift_x != 0:
        out.coordinates = GlyphCoordinates([(x + shift_x, y) for x, y in out.coordinates])
        out.recalcBounds(font["glyf"])
    new_adv = max(int(out.xMax) + new_rsb, 1)
    return out, new_adv, int(out.xMin)


def complete_small_caps_coverage(
    font: TTFont,
    scale_x: float = 0.80,
    scale_y: float = 0.78,
) -> dict[str, int]:
    """Ensure every Unicode Lu/Ll letter in cmap participates in c2sc/smcp."""
    cmap = font.getBestCmap() or {}
    c2sc_inputs, c2sc_map = collect_gsub_feature_inputs(font, "c2sc")
    smcp_inputs, _ = collect_gsub_feature_inputs(font, "smcp")

    glyph_order = list(font.getGlyphOrder())
    glyph_order_set = set(glyph_order)
    glyf = font["glyf"]
    hmtx = font["hmtx"]

    def _register_sc_glyph(src_name: str, preferred_name: str) -> str | None:
        if preferred_name in glyph_order_set:
            return preferred_name
        built = _build_scaled_sc_glyph(font, src_name, scale_x=scale_x, scale_y=scale_y)
        if built is None:
            return None
        sc_glyph, sc_adv, sc_lsb = built
        glyph_order.append(preferred_name)
        glyph_order_set.add(preferred_name)
        font.setGlyphOrder(glyph_order)
        glyf[preferred_name] = sc_glyph
        hmtx[preferred_name] = (sc_adv, sc_lsb)
        if "vmtx" in font:
            if src_name in font["vmtx"].metrics:
                font["vmtx"][preferred_name] = font["vmtx"][src_name]
            else:
                font["vmtx"][preferred_name] = (int(font["head"].unitsPerEm), 0)
        return preferred_name

    c2sc_new: dict[str, str] = {}
    smcp_new: dict[str, str] = {}

    # Pass 1: uppercase letters (Lu) missing from c2sc.
    for cp in sorted(cmap):
        if unicodedata.category(chr(cp)) != "Lu":
            continue
        uc_name = cmap[cp]
        if uc_name in c2sc_inputs or uc_name in c2sc_new:
            continue
        sc_name = _register_sc_glyph(uc_name, f"{uc_name}.sc")
        if sc_name is not None:
            c2sc_new[uc_name] = sc_name
            c2sc_map[uc_name] = sc_name
            c2sc_inputs.add(uc_name)

    # Pass 2: lowercase letters (Ll) missing from smcp.
    for cp in sorted(cmap):
        if unicodedata.category(chr(cp)) != "Ll":
            continue
        lc_name = cmap[cp]
        if lc_name in smcp_inputs or lc_name in smcp_new:
            continue
        upper_str = chr(cp).upper()
        lc_sc_name: str | None = None
        if len(upper_str) == 1 and ord(upper_str) in cmap:
            uc_name = cmap[ord(upper_str)]
            if uc_name in c2sc_map:
                lc_sc_name = c2sc_map[uc_name]
            else:
                lc_sc_name = _register_sc_glyph(uc_name, f"{uc_name}.sc")
                if lc_sc_name is not None and uc_name not in c2sc_inputs:
                    c2sc_new[uc_name] = lc_sc_name
                    c2sc_map[uc_name] = lc_sc_name
                    c2sc_inputs.add(uc_name)
        if lc_sc_name is None:
            lc_sc_name = _register_sc_glyph(lc_name, f"{lc_name}.sc")
        if lc_sc_name is not None:
            smcp_new[lc_name] = lc_sc_name
            smcp_inputs.add(lc_name)

    if c2sc_new:
        ot.ensure_gsub_feature(font, "c2sc", c2sc_new)
    if smcp_new:
        ot.ensure_gsub_feature(font, "smcp", smcp_new)

    return {"c2sc_added": len(c2sc_new), "smcp_added": len(smcp_new)}


def _quad_extrema_ts(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
) -> list[float]:
    ts: list[float] = []
    for axis in (0, 1):
        denom = p0[axis] - 2.0 * p1[axis] + p2[axis]
        if abs(denom) > _EXTREMA_EPS:
            t = (p0[axis] - p1[axis]) / denom
            if 1e-4 < t < 1.0 - 1e-4:
                ts.append(t)
    return sorted(ts)


def _split_quad_at(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    t: float,
) -> tuple[
    tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
    tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
]:
    q0 = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
    q1 = (p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1]))
    r = (q0[0] + t * (q1[0] - q0[0]), q0[1] + t * (q1[1] - q0[1]))
    return (p0, q0, r), (r, q1, p2)


def _polish_single_contour(
    pts: list[tuple[int, int]],
    flgs: list[int],
) -> tuple[list[tuple[int, int]], list[int], bool]:
    """Eliminate implied .5 midpoints and interior quadratic extrema."""
    if not pts:
        return pts, flgs, False
    n = len(pts)
    changed = False

    # Step 1: make every implied on-curve midpoint explicit & integer-rounded.
    explicit_pts: list[tuple[int, int]] = []
    explicit_flgs: list[int] = []
    for i in range(n):
        p = pts[i]
        fl = flgs[i] & 1
        explicit_pts.append(p)
        explicit_flgs.append(fl)
        nxt_p = pts[(i + 1) % n]
        nxt_fl = flgs[(i + 1) % n] & 1
        if fl == 0 and nxt_fl == 0:
            if (p[0] + nxt_p[0]) % 2 != 0 or (p[1] + nxt_p[1]) % 2 != 0:
                mx = int(math.floor(0.5 * (p[0] + nxt_p[0]) + 0.5))
                my = int(math.floor(0.5 * (p[1] + nxt_p[1]) + 0.5))
                explicit_pts.append((mx, my))
                explicit_flgs.append(1)
                changed = True

    # Step 2: check quadratic segments (on -> off -> on) for interior extrema.
    on_indices = [i for i, fl in enumerate(explicit_flgs) if fl == 1]
    if not on_indices:
        return explicit_pts, explicit_flgs, changed

    # Rotate so we start on an on-curve point.
    start = on_indices[0]
    rot_pts = explicit_pts[start:] + explicit_pts[:start]
    rot_flgs = explicit_flgs[start:] + explicit_flgs[:start]
    m = len(rot_pts)

    final_pts: list[tuple[int, int]] = []
    final_flgs: list[int] = []
    i = 0
    while i < m:
        p0 = rot_pts[i]
        final_pts.append(p0)
        final_flgs.append(1)
        if (i + 1) < m and rot_flgs[i + 1] == 0 and (i + 2) <= m and rot_flgs[(i + 2) % m] == 1:
            p1 = rot_pts[i + 1]
            p2 = rot_pts[(i + 2) % m]
            fp0 = (float(p0[0]), float(p0[1]))
            fp1 = (float(p1[0]), float(p1[1]))
            fp2 = (float(p2[0]), float(p2[1]))
            ts = _quad_extrema_ts(fp0, fp1, fp2)
            if ts:
                changed = True
                cur = (fp0, fp1, fp2)
                consumed = 0.0
                for t in ts:
                    denom = 1.0 - consumed
                    if denom <= 1e-6:
                        break
                    lt = (t - consumed) / denom
                    if 1e-4 < lt < 1.0 - 1e-4:
                        left, cur = _split_quad_at(*cur, lt)
                        final_pts.append((int(round(left[1][0])), int(round(left[1][1]))))
                        final_flgs.append(0)
                        final_pts.append((int(round(left[2][0])), int(round(left[2][1]))))
                        final_flgs.append(1)
                        consumed = t
                final_pts.append((int(round(cur[1][0])), int(round(cur[1][1]))))
                final_flgs.append(0)
            else:
                final_pts.append(p1)
                final_flgs.append(0)
            i += 2
        else:
            if (i + 1) < m and rot_flgs[i + 1] == 0:
                final_pts.append(rot_pts[i + 1])
                final_flgs.append(0)
                i += 2
            else:
                i += 1

    return final_pts, final_flgs, changed


def polish_outline_qa_glyphs(
    font: TTFont,
    glyph_names: tuple[str, ...] = _DEFAULT_QA_GLYPHS,
) -> int:
    """Fix implied fractional coords and interior quadratic extrema on target glyphs."""
    if "glyf" not in font:
        return 0
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    polished = 0
    for gname in glyph_names:
        if gname not in glyf:
            continue
        glyph = glyf[gname]
        if glyph.isComposite() or getattr(glyph, "numberOfContours", 0) <= 0:
            continue
        contours = ot.contour_slices(glyph)
        flags_groups = ot.contour_flags(glyph)
        if not contours:
            continue
        new_coords: list[tuple[int, int]] = []
        new_flags: list[int] = []
        new_ends: list[int] = []
        any_changed = False
        for c_pts, c_flgs in zip(contours, flags_groups, strict=True):
            p_pts, p_flgs, changed = _polish_single_contour(c_pts, c_flgs)
            if changed:
                any_changed = True
            new_coords.extend(p_pts)
            new_flags.extend(p_flgs)
            new_ends.append(len(new_coords) - 1)
        if any_changed:
            glyph.coordinates = GlyphCoordinates(new_coords)
            glyph.flags = bytearray(new_flags)
            glyph.endPtsOfContours = new_ends
            glyph.numberOfContours = len(new_ends)
            glyph.program = ttProgram.Program()
            glyph.recalcBounds(glyf)
            if gname in hmtx.metrics:
                adv, _ = hmtx[gname]
                hmtx[gname] = (adv, int(glyph.xMin))
            polished += 1
    return polished
