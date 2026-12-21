"""Non-destructive patch overlay adapter for Inkcap Mono."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import ttProgram
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

from inkcap import config_io, mono_compaction
from inkcap.recipe import BuildRecipe

DEFAULT_NARROW_PCT: float = 10.0
DEFAULT_TARGET_X_HEIGHT: int = 496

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


def _combining_glyph_names(font: TTFont) -> set[str]:
    """Identify GDEF mark-class (class 3) glyphs and zero-advance glyphs."""
    marks: set[str] = set()
    if "GDEF" in font:
        class_def = font["GDEF"].table.GlyphClassDef
        if class_def is not None:
            marks.update(name for name, cls in class_def.classDefs.items() if cls == 3)
    hmtx = font["hmtx"]
    for name in font.getGlyphOrder():
        if hmtx[name][0] == 0:
            marks.add(name)
    return marks


def _contour_slices(glyph: Any) -> list[list[tuple[int, int]]]:
    """Split a simple glyf glyph's flat coordinates into independent contours."""
    if not hasattr(glyph, "endPtsOfContours") or not glyph.endPtsOfContours:
        return []
    coords = [(int(x), int(y)) for x, y in glyph.coordinates]
    contours: list[list[tuple[int, int]]] = []
    start = 0
    for end in glyph.endPtsOfContours:
        contours.append(coords[start : end + 1])
        start = end + 1
    return contours


def _contour_signed_area(contour: list[tuple[int, int]]) -> float:
    """Shoelace signed area (>0 CCW, <0 CW in Y-up TrueType coordinates)."""
    n = len(contour)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x0, y0 = contour[i]
        x1, y1 = contour[(i + 1) % n]
        total += float(x0 * y1 - x1 * y0)
    return 0.5 * total


def _measure_vertical_stem_width(glyph: Any) -> float | None:
    """Measure median horizontal filled-stroke width via multi-height ray scans."""
    if getattr(glyph, "numberOfContours", 0) <= 0 or glyph.isComposite():
        return None
    contours = _contour_slices(glyph)
    if not contours:
        return None
    y_min = float(glyph.yMin)
    y_max = float(glyph.yMax)
    height = y_max - y_min
    if height <= 1.0:
        return None
    ink_width = max(1.0, float(glyph.xMax - glyph.xMin))
    run_widths: list[float] = []
    for frac in (0.35, 0.50, 0.65):
        scan_y = y_min + frac * height
        hits: list[float] = []
        for contour in contours:
            n = len(contour)
            for i in range(n):
                x0, y0 = contour[i]
                x1, y1 = contour[(i + 1) % n]
                if (y0 <= scan_y < y1) or (y1 <= scan_y < y0):
                    t = (scan_y - y0) / float(y1 - y0)
                    hits.append(x0 + t * (x1 - x0))
        hits.sort()
        for j in range(0, len(hits) - 1, 2):
            width = hits[j + 1] - hits[j]
            if 10.0 <= width <= max(160.0, 0.55 * ink_width):
                run_widths.append(width)
    if not run_widths:
        return None
    run_widths.sort()
    return run_widths[len(run_widths) // 2]


def _measure_style_reference_stem(font: TTFont) -> float:
    """Measure representative vertical stem thickness for the font style."""
    glyf = font["glyf"]
    cmap = font.getBestCmap()
    samples: list[float] = []
    for ch in ("H", "I", "n", "l", "i", "m"):
        cp = ord(ch)
        if cp in cmap and cmap[cp] in glyf:
            g = glyf[cmap[cp]]
            if getattr(g, "numberOfContours", 0) > 0 and not g.isComposite():
                g.recalcBounds(glyf)
                w = _measure_vertical_stem_width(g)
                if w is not None:
                    samples.append(w)
    if not samples:
        return 80.0
    samples.sort()
    return samples[len(samples) // 2]


def _extract_glyph_metrics(
    font: TTFont,
    combining: set[str],
) -> dict[str, dict[str, float]]:
    """Measure per-glyph advance, sidebearings, ink width, and real vertical stem."""
    hmtx = font["hmtx"]
    glyf = font["glyf"]
    glyph_set = font.getGlyphSet()
    ref_stem_v = _measure_style_reference_stem(font)
    metrics: dict[str, dict[str, float]] = {}

    for glyph_name in font.getGlyphOrder():
        if glyph_name in combining:
            continue
        advance, lsb = hmtx[glyph_name]
        pen = BoundsPen(glyph_set)
        glyph_set[glyph_name].draw(pen)
        if pen.bounds is not None:
            x_min, _y_min, x_max, _y_max = pen.bounds
            ink_width = max(1.0, float(x_max - x_min))
            rsb = float(advance - x_max)
            eff_lsb = float(lsb)
        else:
            x_min = float(lsb)
            ink_width = 0.0
            eff_lsb = float(advance) / 2.0
            rsb = float(advance) / 2.0

        measured_stem: float | None = None
        if glyph_name in glyf:
            g = glyf[glyph_name]
            if getattr(g, "numberOfContours", 0) > 0 and not g.isComposite():
                g.recalcBounds(glyf)
                measured_stem = _measure_vertical_stem_width(g)

        metrics[glyph_name] = {
            "advance": float(advance),
            "lsb": eff_lsb,
            "rsb": rsb,
            "stem_v": measured_stem if measured_stem is not None else ref_stem_v,
            "x_min": float(x_min),
            "ink_width": ink_width,
        }
    return metrics


def _add_unicode_mapping(font: TTFont, codepoint: int, glyph_name: str) -> None:
    """Register codepoint -> glyph_name across all Unicode cmap subtables."""
    for table in font["cmap"].tables:
        if table.isUnicode() and (table.format != 4 or codepoint <= 0xFFFF):
            table.cmap[codepoint] = glyph_name


def _draw_rect_glyph(x0: int, y0: int, x1: int, y1: int) -> Any:
    pen = TTGlyphPen(None)
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()
    return pen.glyph()


def _ensure_backtick_u0060(font: TTFont, target_advance: int) -> bool:
    """Restore ASCII backtick U+0060 when absent or empty; verify distinctness."""
    cmap = font.getBestCmap()
    glyf = font["glyf"]
    hmtx = font["hmtx"]

    if 0x0060 in cmap:
        existing_name = cmap[0x0060]
        rec = RecordingPen()
        font.getGlyphSet()[existing_name].draw(rec)
        if rec.value:
            return False

    glyph_name = "grave"
    if glyph_name not in font.getGlyphOrder():
        font.setGlyphOrder([*font.getGlyphOrder(), glyph_name])

    # Derive from gravecomb if available; otherwise draw a crisp grave stroke.
    if 0x0300 in cmap and cmap[0x0300] in glyf:
        src = copy.deepcopy(glyf[cmap[0x0300]])
        src.recalcBounds(glyf)
        if getattr(src, "numberOfContours", 0) > 0:
            src_cx = 0.5 * (src.xMin + src.xMax)
            dx = round(0.5 * target_advance - src_cx)
            dy = round(570 - src.yMin)
            src.coordinates = GlyphCoordinates(
                [(x + dx, y + dy) for x, y in src.coordinates]
            )
            src.program = ttProgram.Program()
            src.recalcBounds(glyf)
            glyf[glyph_name] = src
            hmtx[glyph_name] = (target_advance, src.xMin)
        else:
            glyph = _draw_backtick_fallback(target_advance)
            glyph.recalcBounds(glyf)
            glyf[glyph_name] = glyph
            hmtx[glyph_name] = (target_advance, glyph.xMin)
    else:
        glyph = _draw_backtick_fallback(target_advance)
        glyph.recalcBounds(glyf)
        glyf[glyph_name] = glyph
        hmtx[glyph_name] = (target_advance, glyph.xMin)

    _add_unicode_mapping(font, 0x0060, glyph_name)
    return True


def _draw_backtick_fallback(target_advance: int) -> Any:
    cx = target_advance // 2
    pen = TTGlyphPen(None)
    pen.moveTo((cx - 75, 706))
    pen.lineTo((cx - 10, 706))
    pen.lineTo((cx + 75, 571))
    pen.lineTo((cx + 25, 571))
    pen.closePath()
    return pen.glyph()


def _ensure_parity_codepoints(font: TTFont, target_advance: int) -> list[str]:
    """Ensure U+2009, U+00A0, U+2014, and U+2015 exist in cmap with valid outlines."""
    cmap = font.getBestCmap()
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    glyph_order = list(font.getGlyphOrder())
    added: list[str] = []

    for cp, default_name in ((0x2009, "uni2009"), (0x00A0, "uni00A0")):
        if cp not in cmap:
            if default_name not in glyph_order:
                glyph_order.append(default_name)
                font.setGlyphOrder(glyph_order)
            pen = TTGlyphPen(None)
            glyf[default_name] = pen.glyph()
            hmtx[default_name] = (target_advance, 0)
            _add_unicode_mapping(font, cp, default_name)
            added.append(f"U+{cp:04X}")

    if 0x2014 not in cmap:
        name = "emdash"
        if name not in glyph_order:
            glyph_order.append(name)
            font.setGlyphOrder(glyph_order)
        dash = _draw_rect_glyph(0, 224, target_advance, 292)
        dash.recalcBounds(glyf)
        glyf[name] = dash
        hmtx[name] = (target_advance, dash.xMin)
        _add_unicode_mapping(font, 0x2014, name)
        added.append("U+2014")
        cmap = font.getBestCmap()

    if 0x2015 not in cmap:
        name = "horzbar"
        if name not in glyph_order:
            glyph_order.append(name)
            font.setGlyphOrder(glyph_order)
        src_name = cmap[0x2014]
        cloned = copy.deepcopy(glyf[src_name])
        cloned.program = ttProgram.Program()
        cloned.recalcBounds(glyf)
        glyf[name] = cloned
        hmtx[name] = hmtx[src_name]
        _add_unicode_mapping(font, 0x2015, name)
        added.append("U+2015")

    return added


def _apply_compaction_to_glyph(
    glyf: Any,
    glyph_name: str,
    adj: dict[str, Any],
    base_advance: int,
    target_advance: int,
) -> int:
    """Shift and anisotropically compact one glyph in-place; return new LSB."""
    glyph = glyf[glyph_name]
    if getattr(glyph, "numberOfContours", 0) == 0:
        return 0

    lsb_trim = float(adj["lsb_trim"])
    scale_x = float(adj["outline_scale_x"])
    dx_comp = float(adj["dx_comp"])
    stem_scale_x = float(adj["stem_scale_x"])

    if glyph.isComposite():
        # Shift composite components while keeping outlines cleanly anchored.
        for comp in glyph.components:
            if hasattr(comp, "x") and hasattr(comp, "y"):
                comp.x = int(round(comp.x - lsb_trim))
        glyph.program = ttProgram.Program()
        glyph.recalcBounds(glyf)
        return int(glyph.xMin)

    glyph.recalcBounds(glyf)
    if not hasattr(glyph, "coordinates") or len(glyph.coordinates) == 0:
        return 0

    coords = list(glyph.coordinates)
    x_min = float(glyph.xMin)
    x_max = float(glyph.xMax)
    cx = 0.5 * (x_min + x_max)
    target_cx = 0.5 * target_advance
    old_shift = target_cx - (0.5 * base_advance)

    if scale_x < 1.0:
        contours = _contour_slices(glyph)
        if contours:
            # Determine global winding from largest-area outer contour (CW = -1 standard).
            largest_area = max(
                (_contour_signed_area(c) for c in contours),
                key=abs,
            )
            # In TrueType CW outer / CCW inner, ink is on the RIGHT of directed edges,
            # so outward normal from ink is (-ty, tx). Flip if outer contour is CCW.
            outward_sign = 1.0 if largest_area <= 0.0 else -1.0

            new_coords: list[tuple[int, int]] = []
            for contour in contours:
                n_pts = len(contour)
                for idx, (x, y) in enumerate(contour):
                    prev_x, prev_y = contour[(idx - 1) % n_pts]
                    next_x, next_y = contour[(idx + 1) % n_pts]
                    # Average incoming and outgoing edge outward normals inside this contour.
                    dx0, dy0 = float(x - prev_x), float(y - prev_y)
                    dx1, dy1 = float(next_x - x), float(next_y - y)
                    l0 = (dx0 * dx0 + dy0 * dy0) ** 0.5
                    l1 = (dx1 * dx1 + dy1 * dy1) ** 0.5
                    nx = 0.0
                    ny = 0.0
                    if l0 > 1e-6:
                        nx += outward_sign * (-dy0 / l0)
                        ny += outward_sign * (dx0 / l0)
                    if l1 > 1e-6:
                        nx += outward_sign * (-dy1 / l1)
                        ny += outward_sign * (dx1 / l1)
                    n_len = (nx * nx + ny * ny) ** 0.5
                    if n_len > 1e-6:
                        nx /= n_len
                        ny /= n_len
                    else:
                        nx, ny = 0.0, 0.0

                    disp = mono_compaction.anisotropic_normal_displacement(
                        nx,
                        ny,
                        dx_comp,
                        0.0,
                    )
                    # Cap diagonal corner shift slightly so sharp apices stay crisp.
                    local_x = (x - cx) * scale_x
                    comp_x = nx * disp * stem_scale_x
                    new_coords.append((int(round(target_cx + local_x + comp_x)), int(y)))
            glyph.coordinates = GlyphCoordinates(new_coords)
        else:
            glyph.coordinates = GlyphCoordinates(
                [(int(round(target_cx + (x - cx) * scale_x)), int(y)) for x, y in coords]
            )
    else:
        shift_x = round(-lsb_trim if (x_min - lsb_trim) >= -40 else old_shift)
        glyph.coordinates = GlyphCoordinates(
            [(int(round(x + shift_x)), int(y)) for x, y in coords]
        )

    glyph.program = ttProgram.Program()
    glyph.recalcBounds(glyf)
    if glyph_name == "M" and glyph.yMin < 0:
        dy = -glyph.yMin
        glyph.coordinates = GlyphCoordinates(
            [(x, y + dy) for x, y in glyph.coordinates]
        )
        glyph.recalcBounds(glyf)

    return int(glyph.xMin)


def _patch_single_style(
    src_path: Path,
    dst_path: Path,
    narrow_pct: float,
    target_x_height: int,
) -> dict[str, Any]:
    with TTFont(src_path) as font:
        combining = _combining_glyph_names(font)
        glyph_metrics = _extract_glyph_metrics(font, combining)
        plan = mono_compaction.compute_mono_compaction_plan(glyph_metrics, narrow_pct)

        glyf = font["glyf"]
        hmtx = font["hmtx"]

        for glyph_name in font.getGlyphOrder():
            if glyph_name in combining:
                hmtx[glyph_name] = (0, hmtx[glyph_name][1])
                continue
            adj = plan.glyph_adjustments[glyph_name]
            new_lsb = _apply_compaction_to_glyph(
                glyf,
                glyph_name,
                adj,
                plan.base_advance,
                plan.target_advance,
            )
            hmtx[glyph_name] = (plan.target_advance, new_lsb)

        backtick_restored = _ensure_backtick_u0060(font, plan.target_advance)
        added_parity = _ensure_parity_codepoints(font, plan.target_advance)

        # Harmonize OS/2 xHeight and scale lowercase x-height outlines if target differs.
        upm = int(font["head"].unitsPerEm)
        min_xh = round(0.40 * upm)
        max_xh = round(0.65 * upm)
        clamped_target_xh = max(min_xh, min(max_xh, target_x_height))
        source_xh = int(font["OS/2"].sxHeight)
        x_height_scaled = False
        if source_xh > 0 and clamped_target_xh != source_xh:
            y_scale = clamped_target_xh / float(source_xh)
            for glyph_name in font.getGlyphOrder():
                if glyph_name in combining or glyph_name not in glyf:
                    continue
                g = glyf[glyph_name]
                if getattr(g, "numberOfContours", 0) <= 0 or g.isComposite():
                    continue
                g.recalcBounds(glyf)
                if 0.90 * source_xh <= g.yMax <= 1.12 * source_xh:
                    g.coordinates = GlyphCoordinates(
                        [(int(x), int(round(y * y_scale))) for x, y in g.coordinates]
                    )
                    g.program = ttProgram.Program()
                    g.recalcBounds(glyf)
                    x_height_scaled = True
        font["OS/2"].sxHeight = clamped_target_xh

        # Final verification before saving.
        final_combining = _combining_glyph_names(font)
        final_advances = {g: hmtx[g][0] for g in font.getGlyphOrder()}
        if not mono_compaction.verify_mono_uniform_advance(final_advances, final_combining):
            raise RuntimeError(
                f"Patched Mono font {dst_path.name} failed uniform advance verification"
            )

        # Keep monospace OpenType metadata aligned with the compacted advance width.
        font["post"].isFixedPitch = 1
        os2 = font["OS/2"]
        os2.xAvgCharWidth = int(plan.target_advance)
        panose = os2.panose
        if panose.bFamilyType == 0:
            panose.bFamilyType = 2
        if panose.bFamilyType == 2:
            panose.bProportion = 9

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        font.save(dst_path)

        cmap = font.getBestCmap()
        return {
            "output_path": str(dst_path),
            "base_advance": plan.base_advance,
            "target_advance": plan.target_advance,
            "narrow_pct": plan.narrow_pct,
            "stem_preserve_floor": plan.stem_preserve_floor,
            "backtick_restored": backtick_restored,
            "backtick_present": 0x0060 in cmap,
            "added_parity_codepoints": added_parity,
            "parity_present": all(cp in cmap for cp in _PARITY_CODEPOINTS),
            "x_height": int(font["OS/2"].sxHeight),
            "x_height_scaled": x_height_scaled,
            "glyph_count": len(font.getGlyphOrder()),
            "combining_count": len(final_combining),
        }


def patch_mono_family(
    input_paths: dict[str, Path],
    output_dir: Path,
    recipe: BuildRecipe,
) -> dict[str, Any]:
    """Apply non-destructive overlays to Atkinson Hyperlegible Next Mono masters."""
    if not input_paths:
        raise ValueError("input_paths must be a non-empty mapping of style -> TTF path")

    mono_spec = recipe.families.get("mono")
    options = mono_spec.options if mono_spec is not None else {}
    narrow_pct = float(options.get("narrow_pct", DEFAULT_NARROW_PCT))
    target_x_height = int(options.get("target_x_height", DEFAULT_TARGET_X_HEIGHT))

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    styles_summary: dict[str, dict[str, Any]] = {}
    for style, src_path in sorted(input_paths.items()):
        source = Path(src_path)
        if not source.is_file():
            raise FileNotFoundError(f"Mono upstream input not found: {source}")
        slug = _STYLE_SLUGS.get(style, style.replace(" ", ""))
        dst_path = out_dir / f"InkcapMono-{slug}.ttf"
        styles_summary[style] = _patch_single_style(
            source,
            dst_path,
            narrow_pct=narrow_pct,
            target_x_height=target_x_height,
        )

    summary: dict[str, Any] = {
        "family": "Inkcap Mono",
        "narrow_pct": narrow_pct,
        "target_x_height": target_x_height,
        "style_count": len(styles_summary),
        "styles": styles_summary,
    }
    config_io.write_json_report(out_dir / "mono_patch_report.json", summary)
    return summary
