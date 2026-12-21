"""Non-destructive patch overlay adapter for Inkcap Sans."""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

import pathops
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import ttProgram
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

from inkcap import config_io, polish_helpers, sans_geometry
from inkcap import sans_ot_helpers as ot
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
_TARGET_QDOWN_J_CLEARANCE_PCT: float = 2.0
_MIN_QDOWN_J_CLEARANCE_PCT: float = 1.0
_Q_SPUR_SOFTEN_AMOUNT: float = 0.55
_CU2QU_MAX_ERR_1000_UPM: float = 1.0


def _enforce_truetype_winding(glyph: Any, glyf: Any) -> None:
    """Enforce TrueType CW-outer / CCW-inner winding in Y-up coordinates."""
    contours = ot.contour_slices(glyph)
    flags_groups = ot.contour_flags(glyph)
    if not contours:
        return
    areas = [
        sans_geometry.contour_signed_area([(float(x), float(y)) for x, y in c])
        for c in contours
    ]
    outer_idx = max(range(len(areas)), key=lambda i: abs(areas[i]))
    new_coords: list[tuple[int, int]] = []
    new_flags: list[int] = []
    new_ends: list[int] = []
    for idx, (contour, cflags) in enumerate(zip(contours, flags_groups, strict=True)):
        pts = list(contour)
        flgs = list(cflags)
        area = areas[idx]
        # TrueType convention: outer contours CW (< 0), inner counters CCW (> 0).
        if (idx == outer_idx and area > 0.0) or (idx != outer_idx and area < 0.0):
            pts.reverse()
            flgs.reverse()
        new_coords.extend(pts)
        new_flags.extend(flgs)
        new_ends.append(len(new_coords) - 1)
    glyph.coordinates = GlyphCoordinates(new_coords)
    glyph.flags = bytearray(new_flags)
    glyph.endPtsOfContours = new_ends
    glyph.numberOfContours = len(new_ends)
    glyph.recalcBounds(glyf)


def _simplify_and_preserve_winding(glyph: Any, glyf: Any) -> str:
    """Simplify outline via skia-pathops + Cu2QuPen preserving TrueType winding."""
    sk_path = pathops.Path()
    pen = sk_path.getPen()
    glyph.draw(pen, glyf)
    simplified = pathops.simplify(sk_path, fix_winding=True)
    tt_pen = TTGlyphPen(None)
    simplified.draw(Cu2QuPen(tt_pen, max_err=_CU2QU_MAX_ERR_1000_UPM, reverse_direction=False))
    out = tt_pen.glyph()
    if getattr(out, "numberOfContours", 0) <= 0:
        raise RuntimeError("skia-pathops simplify produced an empty outline for small-cap glyph")
    out.recalcBounds(glyf)
    glyph.coordinates = out.coordinates
    glyph.flags = out.flags
    glyph.endPtsOfContours = out.endPtsOfContours
    glyph.numberOfContours = out.numberOfContours
    glyph.program = ttProgram.Program()
    _enforce_truetype_winding(glyph, glyf)
    return "skia-pathops"


def _build_small_cap_glyph(
    src_glyph: Any,
    src_advance: int,
    spec: sans_geometry.SmallCapSpec,
    upm: int,
    glyf: Any,
    glyph_name: str,
) -> tuple[Any, int, int, str]:
    """Scale and anisotropically thicken an uppercase glyph into a true .sc glyph."""
    glyph = copy.deepcopy(src_glyph)
    if getattr(glyph, "numberOfContours", 0) <= 0 or glyph.isComposite():
        return glyph, src_advance, 0, "skipped_empty_or_composite"

    glyph.recalcBounds(glyf)
    contours = ot.contour_slices(glyph)
    if not contours:
        return glyph, src_advance, 0, "skipped_no_contours"

    areas = [
        sans_geometry.contour_signed_area([(float(x), float(y)) for x, y in c])
        for c in contours
    ]
    outward_sign = 1.0 if max(areas, key=abs) <= 0.0 else -1.0

    new_coords: list[tuple[int, int]] = []
    for contour in contours:
        n_pts = len(contour)
        for idx, (x, y) in enumerate(contour):
            prev_x, prev_y = contour[(idx - 1) % n_pts]
            next_x, next_y = contour[(idx + 1) % n_pts]
            dx0, dy0 = float(x - prev_x), float(y - prev_y)
            dx1, dy1 = float(next_x - x), float(next_y - y)
            l0, l1 = math.hypot(dx0, dy0), math.hypot(dx1, dy1)
            nx = (outward_sign * (-dy0 / l0) if l0 > 1e-6 else 0.0) + (
                outward_sign * (-dy1 / l1) if l1 > 1e-6 else 0.0
            )
            ny = (outward_sign * (dx0 / l0) if l0 > 1e-6 else 0.0) + (
                outward_sign * (dx1 / l1) if l1 > 1e-6 else 0.0
            )
            n_len = math.hypot(nx, ny)
            if n_len > 1e-6:
                nx, ny = nx / n_len, ny / n_len
            disp = sans_geometry.anisotropic_normal_displacement(
                nx, ny, spec.dx_comp, spec.dy_comp
            )
            new_coords.append(
                (
                    int(round(float(x) * spec.scale_x + nx * disp)),
                    int(round(float(y) * spec.scale_y + ny * disp)),
                )
            )

    glyph.coordinates = GlyphCoordinates(new_coords)
    simplifier_used = _simplify_and_preserve_winding(glyph, glyf)

    if glyph_name == "m.sc" and glyph.yMin < 0:
        dy = -int(glyph.yMin)
        glyph.coordinates = GlyphCoordinates([(x, y + dy) for x, y in glyph.coordinates])
        glyph.recalcBounds(glyf)

    sb_factor = 1.0 + spec.sidebearing_boost_pct / 100.0
    tracking_side = spec.tracking_ratio_upm * float(upm)
    new_lsb = max(0, int(round(float(src_glyph.xMin) * sb_factor + tracking_side)))
    new_rsb = max(
        0, int(round(float(src_advance - src_glyph.xMax) * sb_factor + tracking_side))
    )
    shift_x = new_lsb - int(glyph.xMin)
    if shift_x != 0:
        glyph.coordinates = GlyphCoordinates([(x + shift_x, y) for x, y in glyph.coordinates])
        glyph.recalcBounds(glyf)

    return glyph, int(glyph.xMax) + new_rsb, int(glyph.xMin), simplifier_used


def _fix_questiondown_j_collision(font: TTFont) -> float:
    """Ensure ¿ + j horizontal clearance is >= 1.0% UPM; return resulting clearance %."""
    cmap = font.getBestCmap()
    if 0x00BF not in cmap or 0x006A not in cmap:
        raise ValueError(
            "Cannot verify ¿ + j clearance: missing U+00BF (questiondown) or U+006A (j) in cmap"
        )
    qdown_name, j_name = cmap[0x00BF], cmap[0x006A]
    glyph_set = font.getGlyphSet()

    def _x_bounds(name: str) -> tuple[float, float]:
        pen = BoundsPen(glyph_set)
        glyph_set[name].draw(pen)
        if pen.bounds is None:
            return 0.0, 0.0
        return float(pen.bounds[0]), float(pen.bounds[2])

    _, qdown_xmax = _x_bounds(qdown_name)
    j_xmin, _ = _x_bounds(j_name)
    qdown_adv = float(font["hmtx"][qdown_name][0])
    upm = float(font["head"].unitsPerEm)
    existing_kern = ot.pair_x_advance_adjust(font, qdown_name, j_name)
    current_clearance = (qdown_adv - qdown_xmax) + existing_kern + j_xmin
    target_clearance = (_TARGET_QDOWN_J_CLEARANCE_PCT / 100.0) * upm
    if current_clearance < target_clearance:
        delta = int(math.ceil(target_clearance - current_clearance))
        ot.add_gpos_kern_pair(font, qdown_name, j_name, delta)
        current_clearance += float(delta)
    clearance_pct = (current_clearance / upm) * 100.0
    if clearance_pct < _MIN_QDOWN_J_CLEARANCE_PCT:
        raise RuntimeError(
            f"¿ + j clearance failed minimum 1.0% UPM guard: {clearance_pct:.3f}%"
        )
    return clearance_pct


def _soften_lowercase_q(font: TTFont) -> bool:
    """Soften protruding right spur on lowercase q while keeping 7 o'clock stress & bowl."""
    cmap = font.getBestCmap()
    if 0x0071 not in cmap:
        return False
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    q_name = cmap[0x0071]
    glyph = glyf[q_name]
    if getattr(glyph, "numberOfContours", 0) <= 0 or glyph.isComposite():
        return False
    glyph.recalcBounds(glyf)
    adv, _lsb = hmtx[q_name]
    if glyph.xMax <= adv:
        return False

    overhang = float(glyph.xMax - adv)
    x_threshold = float(adv) - 25.0
    y_descender_cut = float(glyph.yMin) + 0.45 * float(glyph.yMax - glyph.yMin)
    denom = max(1.0, float(glyph.xMax) - x_threshold)
    new_coords: list[tuple[int, int]] = []
    modified = False
    for x, y in glyph.coordinates:
        if x > x_threshold and y < y_descender_cut:
            pull = overhang * _Q_SPUR_SOFTEN_AMOUNT * ((float(x) - x_threshold) / denom)
            new_coords.append((int(round(float(x) - pull)), int(y)))
            modified = True
        else:
            new_coords.append((int(x), int(y)))
    if modified:
        glyph.coordinates = GlyphCoordinates(new_coords)
        glyph.program = ttProgram.Program()
        glyph.recalcBounds(glyf)
        hmtx[q_name] = (adv, int(glyph.xMin))
    return modified


def _build_noslash_zero(font: TTFont) -> str | None:
    """Install clean oval zero as default U+0030 and expose slashed zero via GSUB zero/ss01."""
    cmap = font.getBestCmap()
    if 0x0030 not in cmap:
        return None
    glyf, hmtx = font["glyf"], font["hmtx"]
    zero_name = cmap[0x0030]
    src = glyf[zero_name]
    if getattr(src, "numberOfContours", 0) < 2 or src.isComposite():
        return None

    contours = ot.contour_slices(src)
    flags_groups = ot.contour_flags(src)
    areas = [
        sans_geometry.contour_signed_area([(float(x), float(y)) for x, y in c])
        for c in contours
    ]
    outer_idx = max(range(len(areas)), key=lambda i: abs(areas[i]))
    inner_pts = [pt for i, c in enumerate(contours) if i != outer_idx for pt in c]
    if not inner_pts:
        return None

    ix_min, ix_max = min(p[0] for p in inner_pts), max(p[0] for p in inner_pts)
    iy_min, iy_max = min(p[1] for p in inner_pts), max(p[1] for p in inner_pts)
    cx, cy = 0.5 * (ix_min + ix_max), 0.5 * (iy_min + iy_max)
    rx, ry = 0.5 * (ix_max - ix_min), 0.5 * (iy_max - iy_min)

    n_seg = 8
    step = (2.0 * math.pi) / n_seg
    cos_half = math.cos(0.5 * step)
    oval_pts: list[tuple[int, int]] = []
    oval_flags: list[int] = []
    for k in range(n_seg):
        theta = k * step
        theta_mid = theta + 0.5 * step
        oval_pts.append(
            (int(round(cx + rx * math.cos(theta))), int(round(cy + ry * math.sin(theta))))
        )
        oval_flags.append(1)
        oval_pts.append(
            (
                int(round(cx + (rx / cos_half) * math.cos(theta_mid))),
                int(round(cy + (ry / cos_half) * math.sin(theta_mid))),
            )
        )
        oval_flags.append(0)
    oval_area = sans_geometry.contour_signed_area([(float(x), float(y)) for x, y in oval_pts])
    outer_sign = -1.0 if areas[outer_idx] <= 0.0 else 1.0
    if oval_area * outer_sign > 0.0:
        oval_pts.reverse()
        oval_flags.reverse()

    slash_name = "zero.slash"
    slash_glyph = copy.deepcopy(src)
    slash_glyph.program = ttProgram.Program()
    slash_glyph.recalcBounds(glyf)
    if slash_name not in font.getGlyphOrder():
        font.setGlyphOrder([*font.getGlyphOrder(), slash_name])
    glyf[slash_name] = slash_glyph
    hmtx[slash_name] = hmtx[zero_name]

    oval_glyph = copy.deepcopy(src)
    outer_pts, outer_flgs = contours[outer_idx], flags_groups[outer_idx]
    oval_glyph.coordinates = GlyphCoordinates([*outer_pts, *oval_pts])
    oval_glyph.flags = bytearray([*outer_flgs, *oval_flags])
    oval_glyph.endPtsOfContours = [len(outer_pts) - 1, len(outer_pts) + len(oval_pts) - 1]
    oval_glyph.numberOfContours = 2
    oval_glyph.program = ttProgram.Program()
    oval_glyph.recalcBounds(glyf)
    glyf[zero_name] = oval_glyph

    ot.ensure_gsub_feature(font, "zero", {zero_name: slash_name})
    ot.ensure_gsub_feature(font, "ss01", {zero_name: slash_name})
    return slash_name


def _ensure_parity_codepoints(font: TTFont) -> tuple[list[str], int, bool]:
    """Enforce U+0020/U+00A0 word space (~0.320 * UPM), U+2009/U+2014/U+2015, and pnum."""
    cmap, glyf, hmtx = font.getBestCmap(), font["glyf"], font["hmtx"]
    upm = int(font["head"].unitsPerEm)
    glyph_order = list(font.getGlyphOrder())
    added: list[str] = []

    if 0x0020 not in cmap:
        raise ValueError("Missing U+0020 (space) glyph in upstream Sans font")
    target_word_space = int(round(0.320 * upm))
    space_name = cmap[0x0020]
    hmtx[space_name] = (target_word_space, hmtx[space_name][1])

    for cp, default_name, width in (
        (0x00A0, "uni00A0", target_word_space),
        (0x2009, "uni2009", max(1, target_word_space // 2)),
    ):
        if cp not in cmap:
            if default_name not in glyph_order:
                glyph_order.append(default_name)
                font.setGlyphOrder(glyph_order)
            glyf[default_name] = TTGlyphPen(None).glyph()
            hmtx[default_name] = (width, 0)
            ot.add_unicode_mapping(font, cp, default_name)
            added.append(f"U+{cp:04X}")
        elif cp == 0x00A0:
            hmtx[cmap[cp]] = (width, hmtx[cmap[cp]][1])

    if 0x2015 not in cmap and 0x2014 in cmap:
        name = "horzbar"
        if name not in glyph_order:
            glyph_order.append(name)
            font.setGlyphOrder(glyph_order)
        cloned = copy.deepcopy(glyf[cmap[0x2014]])
        cloned.program = ttProgram.Program()
        cloned.recalcBounds(glyf)
        glyf[name] = cloned
        hmtx[name] = hmtx[cmap[0x2014]]
        ot.add_unicode_mapping(font, 0x2015, name)
        added.append("U+2015")

    pnum_present = False
    if "GSUB" in font and font["GSUB"].table.FeatureList is not None:
        pnum_present = any(
            rec.FeatureTag == "pnum" for rec in font["GSUB"].table.FeatureList.FeatureRecord
        )
    if not pnum_present:
        raise RuntimeError("Missing required 'pnum' proportional numeral feature in GSUB")
    return added, target_word_space, pnum_present


def _apply_l_baseline_overshoot(font: TTFont, overshoot: int = -9) -> int | None:
    """Drop the curved foot of lowercase 'l' (U+006C) slightly below baseline."""
    cmap = font.getBestCmap()
    if 0x006C not in cmap:
        return None
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    l_name = cmap[0x006C]
    glyph = glyf[l_name]
    if getattr(glyph, "numberOfContours", 0) <= 0 or glyph.isComposite():
        return None
    glyph.recalcBounds(glyf)
    if glyph.yMin <= overshoot:
        return int(glyph.yMin)
    # Identify the inner horizontal foot top height from bottom-most points on the right side.
    coords = [(int(x), int(y)) for x, y in glyph.coordinates]
    low_ys = sorted({y for _x, y in coords if 0 < y <= 140})
    # Foot top is the flat horizontal bar (appears at least twice at the same y).
    y_counts: dict[int, int] = {}
    for _x, y in coords:
        if 0 < y <= 140:
            y_counts[y] = y_counts.get(y, 0) + 1
    foot_top = max(
        (y for y, cnt in y_counts.items() if cnt >= 2),
        default=(low_ys[-1] if low_ys else 74),
    )
    new_coords: list[tuple[int, int]] = []
    for x, y in coords:
        if y <= foot_top:
            new_coords.append((x, y + overshoot))
        else:
            new_coords.append((x, y))
    glyph.coordinates = GlyphCoordinates(new_coords)
    glyph.program = ttProgram.Program()
    glyph.recalcBounds(glyf)
    adv, _lsb = hmtx[l_name]
    hmtx[l_name] = (adv, int(glyph.xMin))
    return int(glyph.yMin)


def _patch_single_style(
    src_path: Path,
    dst_path: Path,
    height_ratio: float,
) -> dict[str, Any]:
    with TTFont(src_path) as font:
        upm = int(font["head"].unitsPerEm)
        x_height = float(font["OS/2"].sxHeight)
        cap_height = float(font["OS/2"].sCapHeight)
        uc_stem = ot.measure_uc_stem(font)
        sc_spec = sans_geometry.compute_small_cap_transform(
            x_height=x_height,
            cap_height=cap_height,
            uc_stem=uc_stem,
            height_ratio_to_xheight=height_ratio,
        )

        cmap, glyf, hmtx = font.getBestCmap(), font["glyf"], font["hmtx"]
        glyph_order = list(font.getGlyphOrder())
        smcp_map: dict[str, str] = {}
        c2sc_map: dict[str, str] = {}
        simplifiers: set[str] = set()
        for offset in range(26):
            uc_cp, lc_cp = ord("A") + offset, ord("a") + offset
            if uc_cp not in cmap or lc_cp not in cmap:
                continue
            uc_name, lc_name = cmap[uc_cp], cmap[lc_cp]
            sc_name = f"{lc_name}.sc"
            sc_glyph, sc_adv, sc_lsb, used = _build_small_cap_glyph(
                glyf[uc_name], int(hmtx[uc_name][0]), sc_spec, upm, glyf, sc_name
            )
            if sc_name not in glyph_order:
                glyph_order.append(sc_name)
                font.setGlyphOrder(glyph_order)
            glyf[sc_name] = sc_glyph
            hmtx[sc_name] = (sc_adv, sc_lsb)
            smcp_map[lc_name] = sc_name
            c2sc_map[uc_name] = sc_name
            simplifiers.add(used)

        ot.ensure_gsub_feature(font, "smcp", smcp_map)
        ot.ensure_gsub_feature(font, "c2sc", c2sc_map)
        sc_extra = polish_helpers.complete_small_caps_coverage(
            font, scale_x=sc_spec.scale_x, scale_y=sc_spec.scale_y
        )
        l_ymin = _apply_l_baseline_overshoot(font, overshoot=-9)
        zero_alt = _build_noslash_zero(font)
        q_softened = _soften_lowercase_q(font)
        q_descender_pct = 0.0
        if 0x0071 in cmap and cmap[0x0071] in glyf and cap_height > 0.0:
            q_g = glyf[cmap[0x0071]]
            q_g.recalcBounds(glyf)
            q_descender_pct = abs(min(0.0, float(q_g.yMin))) / cap_height * 100.0
        qdown_j_clearance_pct = _fix_questiondown_j_collision(font)
        added_parity, word_space_adv, pnum_present = _ensure_parity_codepoints(font)

        m_vertex_y = ot.measure_m_center_vertex_y(font)
        if ord("o") not in cmap or cmap[ord("o")] not in glyf or x_height <= 0:
            raise ValueError("Missing lowercase 'o' glyph or invalid x_height for overshoot check")
        o_g = glyf[cmap[ord("o")]]
        o_g.recalcBounds(glyf)
        o_overshoot_pct = abs(float(o_g.yMin)) / x_height * 100.0
        bowl_relief_pct = ot.measure_bowl_join_relief_pct(font)
        bowl_warnings = sans_geometry.validate_bowl_overshoot_and_relief(
            overshoot_pct=o_overshoot_pct,
            relief_pct=bowl_relief_pct,
            m_vertex_y=m_vertex_y,
        )

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        font.save(dst_path)

        final_cmap = font.getBestCmap()
        return {
            "output_path": str(dst_path),
            "sc_glyph_count": len(smcp_map) + sc_extra["smcp_added"],
            "l_ymin": l_ymin,
            "smcp_height_ratio": sc_spec.height_ratio_to_xheight,
            "smcp_width_scale": sc_spec.width_scale,
            "smcp_stem_ratio": sc_spec.stem_ratio_to_uc,
            "simplifiers": sorted(simplifiers),
            "zero_alt_glyph": zero_alt,
            "q_softened": q_softened,
            "q_descender_pct": round(q_descender_pct, 3),
            "qdown_j_clearance_pct": round(qdown_j_clearance_pct, 3),
            "word_space_adv": word_space_adv,
            "pnum_present": pnum_present,
            "added_parity_codepoints": added_parity,
            "parity_present": all(cp in final_cmap for cp in _PARITY_CODEPOINTS),
            "gsub_bytes": len(font.getTableData("GSUB")) if "GSUB" in font else 0,
            "o_overshoot_pct": round(o_overshoot_pct, 3),
            "bowl_relief_pct": round(bowl_relief_pct, 3),
            "m_vertex_y": m_vertex_y,
            "bowl_warnings": bowl_warnings,
        }


def patch_sans_family(
    input_paths: dict[str, Path],
    output_dir: Path,
    recipe: BuildRecipe,
) -> dict[str, Any]:
    """Apply non-destructive overlays to Atkinson Hyperlegible Next masters."""
    if not input_paths:
        raise ValueError("input_paths must be a non-empty mapping of style -> TTF path")
    sans_spec = recipe.families.get("sans")
    options = sans_spec.options if sans_spec is not None else {}
    height_ratio = float(
        options.get("smcp_height_ratio", sans_geometry.DEFAULT_SC_HEIGHT_RATIO)
    )
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    styles_summary: dict[str, dict[str, Any]] = {}
    for style, src_path in sorted(input_paths.items()):
        source = Path(src_path)
        if not source.is_file():
            raise FileNotFoundError(f"Sans upstream input not found: {source}")
        slug = _STYLE_SLUGS.get(style, style.replace(" ", ""))
        styles_summary[style] = _patch_single_style(
            source, out_dir / f"InkcapSans-{slug}.ttf", height_ratio=height_ratio
        )
    summary: dict[str, Any] = {
        "family": "Inkcap Sans",
        "smcp_height_ratio": height_ratio,
        "pathops_available": True,
        "style_count": len(styles_summary),
        "styles": styles_summary,
    }
    config_io.write_json_report(out_dir / "sans_patch_report.json", summary)
    return summary
