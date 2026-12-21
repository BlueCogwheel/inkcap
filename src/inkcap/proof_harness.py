"""Automated M4 -> M3 -> M1 Font Quality Control (QC) harness."""

from __future__ import annotations

import ctypes
import importlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import unicodedata
import warnings
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

from inkcap import config_io, cpfont_qc, qc_geometry_checks, raster_metrics
from inkcap.recipe import BuildRecipe

ALLOWED_STAGES: tuple[str, ...] = ("patched", "exported", "cpfont")
ALLOWED_TIERS: tuple[str, ...] = ("fast", "standard", "release")
PIPELINE_ORDER: list[str] = ["M4", "M3", "M1"]

DEFAULT_SHAPING_SAMPLES: list[str] = [
    "café",
    "cafe\u0301",
    "résumé",
    "re\u0301sume\u0301",
    "naïve",
    "nai\u0308ve",
    "ÀÁÂÃÄÅ",
    "A\u0300A\u0301A\u0302A\u0303A\u0304A\u0308",
    "habitat Ve fi fl ff ffi ffl",
]

PROOF_SAMPLE_TEXT = "Hamburgefonstiv habitat Ve ¿j fi fl café"
PROOF_PT_SIZES: tuple[int, ...] = (10, 12, 14)
PROOF_DPI = 150


def _load_mod(name: str) -> Any:
    return importlib.import_module(name)


def _get_glyph_bbox(ttfont: TTFont, glyph_name: str) -> tuple[int, int, int, int] | None:
    if "glyf" not in ttfont:
        return None
    glyf = ttfont["glyf"]
    if glyph_name not in glyf:
        return None
    glyph = glyf[glyph_name]
    if glyph.numberOfContours == 0:
        return None
    glyph.recalcBounds(glyf)
    return (int(glyph.xMin), int(glyph.yMin), int(glyph.xMax), int(glyph.yMax))


def _compute_fallback_mark_gap_ratio(ttfont: TTFont, upm: float) -> float:
    """Measure vertical clearance between base 'e' and combining acute if available."""
    cmap = ttfont.getBestCmap() or {}
    base_name = cmap.get(ord("e"))
    mark_name = cmap.get(0x0301) or cmap.get(0x00B4)
    if base_name and mark_name:
        base_box = _get_glyph_bbox(ttfont, base_name)
        mark_box = _get_glyph_bbox(ttfont, mark_name)
        if base_box is not None and mark_box is not None:
            gap = float(mark_box[1] - base_box[3])
            if gap > 0.0:
                return gap / upm
    eacute_name = cmap.get(ord("é"))
    if eacute_name and "glyf" in ttfont and eacute_name in ttfont["glyf"]:
        glyf = ttfont["glyf"]
        glyph = glyf[eacute_name]
        if glyph.numberOfContours >= 2:
            glyph.recalcBounds(glyf)
            coords, end_pts, _ = glyph.getCoordinates(glyf)
            start = 0
            ys_per_contour: list[tuple[int, int]] = []
            for end in end_pts:
                ys = [int(coords[i][1]) for i in range(start, end + 1)]
                if ys:
                    ys_per_contour.append((min(ys), max(ys)))
                start = end + 1
            ys_per_contour.sort(key=lambda pair: pair[0])
            for idx in range(len(ys_per_contour) - 1):
                gap = float(ys_per_contour[idx + 1][0] - ys_per_contour[idx][1])
                if gap > 0.0:
                    return gap / upm
    return 0.0


def run_harfbuzz_shaping_gate(font_path: Path, samples: list[str]) -> dict[str, Any]:
    """Run HarfBuzz NFC/NFD shaping, mark-gap, and .notdef gate on a font."""
    path = Path(font_path)
    if not path.is_file():
        raise FileNotFoundError(f"Font file not found: {path}")

    hb = _load_mod("uharfbuzz")
    hb_font = hb.Font(hb.Face(path.read_bytes()))
    notdef_count = 0
    combining_mark_max_advance = 0.0
    measured_gaps: list[float] = []

    with TTFont(path) as ttfont:
        upm = float(ttfont["head"].unitsPerEm)
        glyph_order = ttfont.getGlyphOrder()
        cmap = ttfont.getBestCmap() or {}
        combining_gnames: set[str] = {
            gname for cp, gname in cmap.items() if unicodedata.combining(chr(cp)) > 0
        }

        for sample in samples:
            norm_forms = (
                unicodedata.normalize("NFC", sample),
                unicodedata.normalize("NFD", sample),
            )
            for form in norm_forms:
                shaped = qc_geometry_checks.shape_string(hb_font, hb, form, glyph_order)
                prev_base_ymax: float | None = None
                for gname, x_adv, _x_off, y_off in shaped:
                    if gname == ".notdef":
                        notdef_count += 1
                    is_mark = gname in combining_gnames
                    bbox = _get_glyph_bbox(ttfont, gname)
                    if is_mark:
                        combining_mark_max_advance = max(
                            combining_mark_max_advance,
                            abs(float(x_adv)),
                        )
                        if prev_base_ymax is not None and bbox is not None:
                            gap = (float(bbox[1]) + float(y_off)) - prev_base_ymax
                            measured_gaps.append(gap / upm)
                    elif bbox is not None:
                        prev_base_ymax = float(bbox[3]) + float(y_off)

        mark_gap_upm_ratio = (
            float(min(measured_gaps))
            if measured_gaps
            else _compute_fallback_mark_gap_ratio(ttfont, upm)
        )

    passed = (
        notdef_count == 0
        and combining_mark_max_advance == 0.0
        and mark_gap_upm_ratio >= 0.01
    )
    return {
        "harfbuzz_passed": bool(passed),
        "mark_gap_upm_ratio": float(mark_gap_upm_ratio),
        "notdef_count": int(notdef_count),
        "combining_mark_max_advance": float(combining_mark_max_advance),
        "samples_checked": len(samples),
    }


def _configure_crosspoint_freetype(freetype_mod: Any) -> dict[str, Any]:
    """Bind FreeType no-stem-darkening=False and darkening-parameters via ctypes."""
    raw = _load_mod("freetype.raw")
    lib = raw._lib
    ft_library = freetype_mod.get_handle()
    ft_bool = ctypes.c_bool(False)
    dp_in = (ctypes.c_int * 8)(500, 400, 1000, 275, 1667, 275, 2333, 0)

    # Probe autofit driver first (some Windows FreeType DLLs omit autofit and return err=11).
    err_af_set = int(
        lib.FT_Property_Set(ft_library, b"autofit", b"no-stem-darkening", ctypes.byref(ft_bool))
    )
    af_readback = ctypes.c_bool(True)
    err_af_get = int(
        lib.FT_Property_Get(ft_library, b"autofit", b"no-stem-darkening", ctypes.byref(af_readback))
    )
    autofit_enabled = err_af_set == 0 and err_af_get == 0 and (not bool(af_readback.value))
    if autofit_enabled:
        autofit_status = "enabled"
    elif err_af_set == 11:
        autofit_status = "unavailable_missing_module"
        warnings.warn(
            "FreeType autofit module is missing (err=11); "
            "autofit no-stem-darkening=False could not be enabled for TrueType proofs.",
            RuntimeWarning,
            stacklevel=2,
        )
    else:
        autofit_status = "error"
        warnings.warn(
            f"FreeType autofit no-stem-darkening=False failed "
            f"(set_err={err_af_set}, get_err={err_af_get}, readback={af_readback.value}).",
            RuntimeWarning,
            stacklevel=2,
        )

    err_cff_set = int(
        lib.FT_Property_Set(ft_library, b"cff", b"no-stem-darkening", ctypes.byref(ft_bool))
    )
    if err_cff_set != 0:
        raise RuntimeError(f"FT_Property_Set cff no-stem-darkening failed (err={err_cff_set})")
    cff_readback = ctypes.c_bool(True)
    err_cff_get = int(
        lib.FT_Property_Get(ft_library, b"cff", b"no-stem-darkening", ctypes.byref(cff_readback))
    )
    err_dp_set = int(
        lib.FT_Property_Set(ft_library, b"cff", b"darkening-parameters", ctypes.byref(dp_in))
    )
    dp_out = (ctypes.c_int * 8)()
    err_dp_get = int(
        lib.FT_Property_Get(ft_library, b"cff", b"darkening-parameters", ctypes.byref(dp_out))
    )
    lib.FT_Property_Set(ft_library, b"type1", b"no-stem-darkening", ctypes.byref(ft_bool))
    lib.FT_Property_Set(ft_library, b"type1", b"darkening-parameters", ctypes.byref(dp_in))

    ver_major, ver_minor, ver_patch = freetype_mod.version()
    return {
        "freetype_version": f"{ver_major}.{ver_minor}.{ver_patch}",
        "autofit_no_stem_darkening": bool(af_readback.value) if err_af_get == 0 else None,
        "autofit_property_err": err_af_set,
        "autofit_stem_darkening_enabled": autofit_enabled,
        "autofit_stem_darkening_status": autofit_status,
        "cff_no_stem_darkening": bool(cff_readback.value) if err_cff_get == 0 else None,
        "darkening_parameters": list(dp_out) if err_dp_get == 0 else [],
        "darkening_set_err": err_dp_set,
    }


def _apply_var_design_coords(face: Any, font_path: Path) -> bool:
    """Apply FT_Set_Var_Design_Coordinates for variable TTFs with an fvar table."""
    with TTFont(font_path) as ttfont:
        if "fvar" not in ttfont:
            return False
        defaults = [float(axis.defaultValue) for axis in ttfont["fvar"].axes]
    if not defaults:
        return False
    raw = _load_mod("freetype.raw")
    coords = (ctypes.c_long * len(defaults))(*[int(round(v * 65536.0)) for v in defaults])
    err = int(raw._lib.FT_Set_Var_Design_Coordinates(face._FT_Face, len(defaults), coords))
    return err == 0


def _save_defect_crop(
    raw_u8: np.ndarray[Any, Any],
    out_dir: Path,
    stem_name: str,
    label: str,
) -> None:
    if raw_u8.size == 0:
        return
    crops_dir = out_dir / "defect_crops"
    crops_dir.mkdir(parents=True, exist_ok=True)
    img = Image.fromarray(raw_u8, mode="L")
    zoom = img.resize((max(1, img.width * 8), max(1, img.height * 8)), Image.Resampling.NEAREST)
    safe_label = "".join(ch if ch.isalnum() else f"u{ord(ch):x}" for ch in label)
    zoom.save(crops_dir / f"{stem_name}_{safe_label}.png")


def _check_vertical_clips(font_path: Path, out_dir: Path | None = None) -> int:
    """Count glyphs exceeding OS/2 winAscent/winDescent or hhea.ascent <= Agrave.yMax."""
    clip_count = 0
    clipped_glyphs: list[str] = []
    with TTFont(font_path) as ttfont:
        if "OS/2" not in ttfont or "hhea" not in ttfont or "glyf" not in ttfont:
            return 0
        os2 = ttfont["OS/2"]
        hhea = ttfont["hhea"]
        glyf = ttfont["glyf"]
        win_asc = int(os2.usWinAscent)
        win_desc = int(os2.usWinDescent)
        cmap = ttfont.getBestCmap() or {}

        agrave = cmap.get(ord("À"))
        if agrave:
            box = _get_glyph_bbox(ttfont, agrave)
            if box is not None and int(hhea.ascent) <= box[3]:
                clip_count += 1
                clipped_glyphs.append(agrave)

        for gname in ttfont.getGlyphOrder():
            if gname not in glyf:
                continue
            glyph = glyf[gname]
            if glyph.numberOfContours == 0:
                continue
            glyph.recalcBounds(glyf)
            if int(glyph.yMax) > win_asc or int(glyph.yMin) < -win_desc:
                clip_count += 1
                clipped_glyphs.append(gname)

    if out_dir is not None and clipped_glyphs:
        ft = _load_mod("freetype")
        face = ft.Face(str(font_path))
        face.set_char_size(0, 12 * 64, PROOF_DPI, PROOF_DPI)
        for gname in clipped_glyphs[:8]:
            gid = face.get_name_index(gname.encode("ascii", errors="ignore"))
            if gid > 0:
                face.load_glyph(gid, int(ft.FT_LOAD_RENDER | ft.FT_LOAD_FORCE_AUTOHINT))
                bm = face.glyph.bitmap
                if bm.rows > 0 and bm.width > 0:
                    arr = np.array(bm.buffer, dtype=np.uint8).reshape(bm.rows, bm.width)
                    _save_defect_crop(arr, out_dir, font_path.stem, f"clip_{gname}")
    return clip_count


def _export_pair_defect_crops(
    font_path: Path,
    flagged_pairs: list[str],
    out_dir: Path,
) -> None:
    """Export zoomed defect-crop PNGs for any M3-flagged collision pairs."""
    if not flagged_pairs:
        return
    ft = _load_mod("freetype")
    face = ft.Face(str(font_path))
    face.set_char_size(0, 18 * 64, PROOF_DPI, PROOF_DPI)
    for pair in flagged_pairs:
        strip = np.full((36, 96), 255, dtype=np.uint8)
        cursor_x = 8
        baseline_y = 26
        for ch in pair:
            face.load_char(ch, int(ft.FT_LOAD_RENDER | ft.FT_LOAD_FORCE_AUTOHINT))
            slot = face.glyph
            bm = slot.bitmap
            if bm.rows > 0 and bm.width > 0:
                arr = np.array(bm.buffer, dtype=np.uint8).reshape(bm.rows, bm.width)
                top = baseline_y - int(slot.bitmap_top)
                left = cursor_x + int(slot.bitmap_left)
                in_y = 0 <= top and top + bm.rows <= strip.shape[0]
                in_x = 0 <= left and left + bm.width <= strip.shape[1]
                if in_y and in_x:
                    strip[top : top + bm.rows, left : left + bm.width] = np.minimum(
                        strip[top : top + bm.rows, left : left + bm.width],
                        255 - arr,
                    )
            cursor_x += max(1, int(round(int(slot.advance.x) / 64.0)))
        _save_defect_crop(strip, out_dir, font_path.stem, f"pair_{pair}")


def _render_proof_sheet(raw_strip: np.ndarray[Any, Any], out_path: Path) -> None:
    """Render 3 visually separated bands: raw 1-bit, raw 2-bit, optical-gain preview."""
    bin_1 = raster_metrics.quantize_1bit(raw_strip) * 255
    lv_2 = raster_metrics.quantize_2bit(raw_strip)
    disp_2 = (lv_2 * 85).astype(np.uint8)
    opt_preview = raster_metrics.render_optical_gain_preview(raw_strip, sigma_native=0.25)

    b1_4x = np.repeat(np.repeat(bin_1, 4, axis=0), 4, axis=1)
    b2_4x = np.repeat(np.repeat(disp_2, 4, axis=0), 4, axis=1)
    sep_h = 24
    width = max(b1_4x.shape[1], b2_4x.shape[1], opt_preview.shape[1], 480)
    total_h = b1_4x.shape[0] + b2_4x.shape[0] + opt_preview.shape[0] + sep_h * 4
    canvas = Image.new("L", (width, total_h), color=255)
    draw = ImageDraw.Draw(canvas)

    y = 4
    draw.text((8, y), "RAW 1-BIT (>= 128) - QUANTITATIVE", fill=0)
    y += sep_h
    canvas.paste(Image.fromarray(b1_4x, mode="L"), (0, y))
    y += b1_4x.shape[0] + 4
    draw.text((8, y), "RAW 2-BIT (arr >> 6) - QUANTITATIVE", fill=0)
    y += sep_h
    canvas.paste(Image.fromarray(b2_4x, mode="L"), (0, y))
    y += b2_4x.shape[0] + 4
    draw.text((8, y), "OPTICAL-GAIN PREVIEW (VISUAL ONLY, EXCLUDED FROM METRICS)", fill=0)
    y += sep_h
    canvas.paste(Image.fromarray(opt_preview, mode="L"), (0, y))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)


EULER_PARITY_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
EULER_PT_SIZES: tuple[int, ...] = (12, 14, 16, 18)
EULER_2BIT_PT_SIZES: tuple[int, ...] = (10, 12, 14, 16, 18)


def _compute_outline_euler_number(ttfont: TTFont, glyph_name: str) -> int | None:
    """Compute exact 2D Euler characteristic of a glyph outline via pathops union."""
    import pathops
    from fontTools.pens.areaPen import AreaPen

    glyph_set = ttfont.getGlyphSet()
    if glyph_name not in glyph_set:
        return None
    sk_path = pathops.Path()
    glyph_set[glyph_name].draw(sk_path.getPen(glyphSet=glyph_set))
    simplified = pathops.simplify(sk_path, fix_winding=True)
    areas: list[float] = []
    for contour in simplified.contours:
        ap = AreaPen()
        contour.draw(ap)
        if abs(ap.value) > 1.0:
            areas.append(float(ap.value))
    if not areas:
        return 0
    outer_sign = 1.0 if max(areas, key=abs) > 0.0 else -1.0
    return int(sum(1 if (area * outer_sign) > 0.0 else -1 for area in areas))


def _check_euler_counter_parity(
    face: Any,
    ttfont: TTFont,
    load_flags: int,
    out_dir: Path,
    font_stem: str,
) -> tuple[int, list[str]]:
    """Verify euler(raster) == euler(outline) on a-z, A-Z, 0-9 (1-bit 12-18pt, 2-bit 10-18pt)."""
    cmap = ttfont.getBestCmap() or {}
    outline_cache: dict[str, int | None] = {}
    for ch in EULER_PARITY_CHARS:
        gname = cmap.get(ord(ch))
        if gname:
            outline_cache[ch] = _compute_outline_euler_number(ttfont, gname)

    mismatches: list[str] = []
    checks = (
        ("1bit", EULER_PT_SIZES),
        ("2bit", EULER_2BIT_PT_SIZES),
    )
    for mode, pt_sizes in checks:
        for pt in pt_sizes:
            face.set_char_size(0, int(round(pt * 64)), PROOF_DPI, PROOF_DPI)
            for ch, expected in outline_cache.items():
                if expected is None:
                    continue
                face.load_char(ch, load_flags)
                bm = face.glyph.bitmap
                if bm.rows <= 0 or bm.width <= 0:
                    actual = 0
                    arr = np.zeros((0, 0), dtype=np.uint8)
                else:
                    arr = np.array(bm.buffer, dtype=np.uint8).reshape(bm.rows, bm.width)
                    actual = raster_metrics.compute_raster_euler_number(arr, mode=mode)
                if actual != expected:
                    tag = (
                        f"{ch}@{pt}pt({actual}!={expected})"
                        if mode == "1bit"
                        else f"{ch}@{pt}pt_2bit({actual}!={expected})"
                    )
                    mismatches.append(tag)
                    if len(mismatches) <= 12 and arr.size > 0:
                        _save_defect_crop(arr, out_dir, font_stem, f"euler_{ch}_{pt}pt_{mode}")
    return len(mismatches), mismatches


def _run_m1_crosspoint_freetype_proof(
    font_path: Path,
    out_dir: Path,
    save_sheet: bool,
) -> dict[str, Any]:
    """M1: CrossPoint-exact FreeType 1-bit/2-bit raster metrics and visual proof sheet."""
    ft = _load_mod("freetype")
    ft_info = _configure_crosspoint_freetype(ft)
    face = ft.Face(str(font_path))
    var_coords_applied = _apply_var_design_coords(face, font_path)

    load_flags = int(ft.FT_LOAD_RENDER | ft.FT_LOAD_FORCE_AUTOHINT)
    render_mode = int(ft.FT_RENDER_MODE_NORMAL)

    flat_baselines: dict[str, list[int]] = {ch: [] for ch in raster_metrics.FLAT_BASELINE_COHORT}
    bowl_baselines: dict[str, list[int]] = {ch: [] for ch in raster_metrics.BOWL_BASELINE_COHORT}
    stem_mins: list[float] = []
    stem_meds: list[float] = []
    advances_fp4: list[int] = []
    dropout_count = 0
    gray_ratios: list[float] = []
    strip_12pt: np.ndarray[Any, Any] | None = None

    for pt in PROOF_PT_SIZES:
        face.set_char_size(0, int(round(pt * 64)), PROOF_DPI, PROOF_DPI)
        row_height = max(24, int(round(pt * PROOF_DPI / 72.0 * 1.6)))
        baseline_y = int(round(row_height * 0.72))
        strip = np.full((row_height, 640), 255, dtype=np.uint8)
        cursor_x = 8

        for ch in PROOF_SAMPLE_TEXT:
            face.load_char(ch, load_flags)
            slot = face.glyph
            bm = slot.bitmap
            arr = (
                np.array(bm.buffer, dtype=np.uint8).reshape(bm.rows, bm.width)
                if bm.rows > 0 and bm.width > 0
                else np.zeros((0, 0), dtype=np.uint8)
            )
            is_blank = ch.isspace()
            drop = raster_metrics.detect_1bit_dropout(arr, is_blank=is_blank)
            dropout_count += drop
            if drop > 0:
                _save_defect_crop(arr, out_dir, font_path.stem, ch)

            if not is_blank and arr.size > 0:
                levels = raster_metrics.quantize_2bit(arr)
                gray_ratios.append(raster_metrics.compute_gray_coverage_ratio(levels))
                s_min, s_med = raster_metrics.measure_stem_widths_px(arr.tolist())
                if s_min > 0.0:
                    stem_mins.append(s_min)
                    stem_meds.append(s_med)

                mask = raster_metrics.quantize_1bit(arr)
                ys = np.nonzero(mask)[0]
                if ys.size > 0:
                    ink_bottom_rel = int(slot.bitmap_top - (int(ys.max()) + 1))
                    if ch in flat_baselines:
                        flat_baselines[ch].append(ink_bottom_rel)
                    elif ch in bowl_baselines:
                        bowl_baselines[ch].append(ink_bottom_rel)

                if pt == 12:
                    top = baseline_y - int(slot.bitmap_top)
                    left = cursor_x + int(slot.bitmap_left)
                    in_y = 0 <= top and top + bm.rows <= strip.shape[0]
                    in_x = 0 <= left and left + bm.width <= strip.shape[1]
                    if in_y and in_x:
                        strip[top : top + bm.rows, left : left + bm.width] = np.minimum(
                            strip[top : top + bm.rows, left : left + bm.width],
                            255 - arr,
                        )
            adv_fp4 = raster_metrics.advance_26_6_to_fp4(int(slot.advance.x))
            if pt == 12:
                advances_fp4.append(adv_fp4)
            cursor_x += int(round(adv_fp4 / 16.0))

        if pt == 12:
            strip_12pt = strip[:, : min(strip.shape[1], max(64, cursor_x + 8))]

    if strip_12pt is not None:
        Image.fromarray(strip_12pt, mode="L").save(out_dir / f"{font_path.stem}_ocr_strip.png")
        if save_sheet:
            _render_proof_sheet(strip_12pt, out_dir / "proof_sheet.png")
            Image.fromarray(strip_12pt, mode="L").save(out_dir / "ocr_strip.png")

    jitter = raster_metrics.compute_cohort_baseline_jitter(flat_baselines, bowl_baselines)
    total_line_px = raster_metrics.accumulate_fp4_advances(advances_fp4)
    avg_adv_px = total_line_px / float(max(1, len(advances_fp4)))
    with TTFont(font_path) as ttfont:
        euler_mismatch_count, euler_mismatches = _check_euler_counter_parity(
            face, ttfont, load_flags, out_dir, font_path.stem
        )

    return {
        "freetype_version": ft_info["freetype_version"],
        "autofit_no_stem_darkening": ft_info["autofit_no_stem_darkening"],
        "autofit_property_err": ft_info["autofit_property_err"],
        "autofit_stem_darkening_enabled": ft_info["autofit_stem_darkening_enabled"],
        "autofit_stem_darkening_status": ft_info["autofit_stem_darkening_status"],
        "var_coords_applied": var_coords_applied,
        "load_flags": load_flags,
        "render_mode": render_mode,
        "min_stem_px": float(min(stem_mins)) if stem_mins else 0.0,
        "median_stem_px": float(np.median(stem_meds)) if stem_meds else 0.0,
        "dropout_count": int(dropout_count),
        "euler_mismatch_count": int(euler_mismatch_count),
        "euler_mismatches": euler_mismatches,
        "flat_baseline_jitter_px": jitter["flat_baseline_jitter_px"],
        "bowl_overshoot_jitter_px": jitter["bowl_overshoot_jitter_px"],
        "gray_coverage_ratio": float(np.mean(gray_ratios)) if gray_ratios else 0.0,
        "chars_per_line_480px": raster_metrics.compute_chars_per_line_480px(avg_adv_px),
        "vertical_clip_count": _check_vertical_clips(font_path, out_dir),
    }


def _run_ots_sanitize(font_path: Path) -> bool:
    """Run opentype-sanitizer (ots-sanitize) and return True iff exit status is 0."""
    ots = _load_mod("ots")
    with tempfile.TemporaryDirectory() as tmpdir:
        out_font = Path(tmpdir) / font_path.name
        result = ots.sanitize(str(font_path), str(out_font), check=False)
        return int(result.returncode) == 0


def _run_fontspector_check(font_path: Path, out_dir: Path) -> tuple[str, int]:
    """Run fontspector -p universal --json and return ('ran', critical_count)."""
    exe = shutil.which("fontspector-cli") or shutil.which("fontspector")
    if exe is None:
        repo_root = Path(__file__).resolve().parents[2]
        venv_exe = repo_root / ".venv" / "Scripts" / "fontspector.exe"
        if venv_exe.is_file():
            exe = str(venv_exe)
    if exe is None:
        return ("unavailable_missing_binary", -1)
    json_out = out_dir / f"{font_path.stem}_fontspector.json"
    if json_out.is_file():
        json_out.unlink()
    proc = subprocess.run(
        [exe, "-p", "universal", "--json", str(json_out), str(font_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )
    if json_out.is_file():
        data = json.loads(json_out.read_text(encoding="utf-8"))
        summary = data.get("summary", {})
        critical = sum(int(summary.get(k, 0)) for k in ("FAIL", "FATAL", "ERROR"))
        if proc.returncode != 0:
            return ("ran", max(1, critical))
        return ("ran", critical)
    return ("ran", 0 if proc.returncode == 0 else 1)


def _run_shaperglot_and_hyperglot(font_path: Path) -> dict[str, Any]:
    """Run allowlisted European Latin shaperglot + hyperglot orthographic checks."""
    sg = _load_mod("shaperglot")
    hc = _load_mod("hyperglot.checker")
    sg_checker = sg.Checker(str(font_path))
    sg_langs = sg.Languages()
    sg_fails = 0
    for code in ("en_Latn", "fr_Latn", "de_Latn", "es_Latn"):
        if code in sg_langs:
            sg_fails += len(list(sg_checker.check(sg_langs[code]).fails))
    hg_checker = hc.FontChecker(str(font_path))
    hg_supported = [c for c in ("eng", "fra", "deu", "spa") if hg_checker.supports_language(c)]
    return {
        "shaperglot_status": "ran",
        "shaperglot_fails": int(sg_fails),
        "hyperglot_supported_languages": hg_supported,
    }


def _check_diffenator3_status(font_path: Path, out_dir: Path) -> str:
    """Execute diff3proof/diffenator3 when installed, else report unavailable_missing_binary."""
    exe = shutil.which("diff3proof") or shutil.which("diffenator3")
    if exe is None:
        return "unavailable_missing_binary"
    proc = subprocess.run(
        [exe, str(font_path), "--output", str(out_dir / f"{font_path.stem}_diff3")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )
    return "ran" if proc.returncode == 0 else "error"


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _run_optional_ocr_check(
    enabled: bool,
    strip_path: Path | None,
    px_per_xheight: float = 12.0,
    baseline_strip_path: Path | None = None,
) -> tuple[str, float, float]:
    """Advisory Legge 2026 RapidOCR check (single-thread ORT, absolute NFC CER delta pp)."""
    log_unit = math.log10(max(1e-6, px_per_xheight) / 4.0)
    if not enabled:
        return ("disabled", 0.0, float(log_unit))
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    try:
        rapidocr_mod = _load_mod("rapidocr_onnxruntime")
    except ModuleNotFoundError:
        return ("unavailable_missing_dependency", 0.0, float(log_unit))
    if strip_path is None or not strip_path.is_file():
        return ("unavailable", 0.0, float(log_unit))
    engine = rapidocr_mod.RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
    ref_nfc = unicodedata.normalize("NFC", PROOF_SAMPLE_TEXT)

    def _score_cer_pp(img_path: Path) -> float:
        res, _ = engine(str(img_path), use_det=False, use_cls=False)
        recognized = "".join(item[1] for item in (res or [])) if res else ""
        hyp_nfc = unicodedata.normalize("NFC", recognized)
        return (float(_levenshtein(ref_nfc, hyp_nfc)) / float(max(1, len(ref_nfc)))) * 100.0

    cand_cer_pp = _score_cer_pp(strip_path)
    if baseline_strip_path is None or not baseline_strip_path.is_file():
        return ("ran_no_baseline", 0.0, float(log_unit))
    base_cer_pp = _score_cer_pp(baseline_strip_path)
    return ("ran", float(cand_cer_pp - base_cer_pp), float(log_unit))


def _collect_font_files(font_inputs: list[Path], stage: str = "exported") -> list[Path]:
    exts = (".cpfont",) if stage == "cpfont" else (".ttf", ".otf")
    files: list[Path] = []
    for item in font_inputs:
        p = Path(item)
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            direct: list[Path] = []
            for ext in exts:
                direct.extend(sorted(p.glob(f"*{ext}")))
            if direct:
                files.extend(direct)
            else:
                for ext in exts:
                    files.extend(sorted(p.rglob(f"*{ext}")))
    return files


def _compute_px_per_xheight(font_path: Path, pt_size: float = 12.0) -> float:
    """Compute rendered pixels per x-height at 150 DPI from OS/2.sxHeight."""
    with TTFont(font_path) as ttfont:
        upm = float(ttfont["head"].unitsPerEm)
        sx_height = (
            float(ttfont["OS/2"].sxHeight)
            if "OS/2" in ttfont and getattr(ttfont["OS/2"], "sxHeight", 0) > 0
            else 0.5 * upm
        )
    ppem = pt_size * float(PROOF_DPI) / 72.0
    return max(1e-6, (sx_height / upm) * ppem)


def run_qc_harness(
    font_inputs: list[Path],
    stage: str,
    out_dir: Path,
    recipe: BuildRecipe,
    enable_ocr: bool = False,
    baseline_strip_path: Path | None = None,
    require_autofit: bool | None = None,
    tier: str = "standard",
    source_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Execute M4 -> M3 -> M1 QC harness and write qc_report.json."""
    if stage not in ALLOWED_STAGES:
        raise ValueError(f"Invalid QC stage {stage!r}; expected one of {ALLOWED_STAGES}")
    if tier not in ALLOWED_TIERS:
        raise ValueError(f"Invalid QC tier {tier!r}; expected one of {ALLOWED_TIERS}")

    output_dir = Path(out_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    font_files = _collect_font_files(font_inputs, stage=stage)
    if not font_files:
        raise FileNotFoundError(f"No font files found in inputs: {font_inputs}")

    if stage == "cpfont":
        return cpfont_qc.run_cpfont_v4_qc(
            font_files,
            tier=tier,
            output_dir=output_dir,
            outline_euler_fn=_compute_outline_euler_number,
            source_dirs=source_dirs,
        )

    ocr_active = bool(enable_ocr or recipe.flags.get("enable_legge_ocr_check", False))
    autofit_required = (
        bool(recipe.flags.get("require_autofit_stem_darkening", False))
        if require_autofit is None
        else bool(require_autofit)
    )
    diff3_status = _check_diffenator3_status(font_files[0], output_dir)

    font_reports: list[dict[str, Any]] = []
    for idx, font_path in enumerate(font_files):
        # Strict pipeline ordering: M4 -> M3 -> M1.
        m4 = qc_geometry_checks.run_m4_cu2qu_and_subset_roundtrip(
            font_path,
            DEFAULT_SHAPING_SAMPLES,
        )
        m3 = qc_geometry_checks.run_m3_scoped_collidoscope(font_path)
        if m3["flagged_pairs"]:
            _export_pair_defect_crops(font_path, m3["flagged_pairs"], output_dir)
        m1 = _run_m1_crosspoint_freetype_proof(font_path, output_dir, save_sheet=(idx == 0))
        hb_gate = run_harfbuzz_shaping_gate(font_path, DEFAULT_SHAPING_SAMPLES)
        ortho = _run_shaperglot_and_hyperglot(font_path)
        ots_ok = _run_ots_sanitize(font_path)
        fs_status, fs_critical = _run_fontspector_check(font_path, output_dir)
        font_ocr_strip = output_dir / f"{font_path.stem}_ocr_strip.png"
        px_per_xheight = _compute_px_per_xheight(font_path, pt_size=12.0)
        ocr_status, ocr_cer_delta, ocr_log_unit = _run_optional_ocr_check(
            ocr_active,
            font_ocr_strip if font_ocr_strip.is_file() else None,
            px_per_xheight=px_per_xheight,
            baseline_strip_path=baseline_strip_path,
        )

        entry: dict[str, Any] = {
            "font_name": font_path.name,
            "font_path": str(font_path),
            "stage": stage,
            "pipeline_order": list(PIPELINE_ORDER),
            "freetype_version": m1["freetype_version"],
            "autofit_no_stem_darkening": m1.get("autofit_no_stem_darkening"),
            "autofit_property_err": int(m1.get("autofit_property_err", 0)),
            "autofit_stem_darkening_enabled": bool(m1.get("autofit_stem_darkening_enabled", True)),
            "autofit_stem_darkening_status": str(
                m1.get("autofit_stem_darkening_status", "unknown")
            ),
            "var_coords_applied": m1["var_coords_applied"],
            "load_flags": m1["load_flags"],
            "render_mode": m1["render_mode"],
            "min_stem_px": m1["min_stem_px"],
            "median_stem_px": m1["median_stem_px"],
            "dropout_count": m1["dropout_count"],
            "euler_mismatch_count": m1["euler_mismatch_count"],
            "euler_mismatches": m1["euler_mismatches"],
            "flat_baseline_jitter_px": m1["flat_baseline_jitter_px"],
            "bowl_overshoot_jitter_px": m1["bowl_overshoot_jitter_px"],
            "gray_coverage_ratio": m1["gray_coverage_ratio"],
            "chars_per_line_480px": m1["chars_per_line_480px"],
            "vertical_clip_count": m1["vertical_clip_count"],
            "harfbuzz_passed": hb_gate["harfbuzz_passed"],
            "mark_gap_upm_ratio": hb_gate["mark_gap_upm_ratio"],
            "subset_roundtrip_shaping_exact": m4["subset_roundtrip_shaping_exact"],
            "cu2qu_max_err_upm_ratio": m4["cu2qu_max_err_upm_ratio"],
            "collidoscope_non_adjacent_collisions": m3["collidoscope_non_adjacent_collisions"],
            "collidoscope_adjacent_area_ratio": m3["collidoscope_adjacent_area_ratio"],
            "collidoscope_per_contour_max_ratio": m3["collidoscope_per_contour_max_ratio"],
            "collidoscope_f_diacritic_area_ratio": m3["collidoscope_f_diacritic_area_ratio"],
            "collidoscope_flagged_pairs": m3["flagged_pairs"],
            "shaperglot_status": ortho["shaperglot_status"],
            "shaperglot_fails": ortho["shaperglot_fails"],
            "hyperglot_supported_languages": ortho["hyperglot_supported_languages"],
            "fontspector_status": fs_status,
            "fontspector_checked": fs_status == "ran",
            "fontspector_critical_failures": fs_critical,
            "ots_sanitize_passed": ots_ok,
            "diffenator3_status": diff3_status,
            "ocr_status": ocr_status,
            "ocr_cer_delta_abs_pp": float(ocr_cer_delta),
            "ocr_log_unit": float(ocr_log_unit),
        }
        font_reports.append(entry)

    final_ocr_status = font_reports[0]["ocr_status"] if font_reports else "disabled"
    final_autofit_status = (
        str(font_reports[0]["autofit_stem_darkening_status"]) if font_reports else "unknown"
    )
    all_passed = all(
        e["dropout_count"] == 0
        and e["euler_mismatch_count"] == 0
        and e["vertical_clip_count"] == 0
        and e["harfbuzz_passed"] is True
        and e["subset_roundtrip_shaping_exact"] is True
        and e["cu2qu_max_err_upm_ratio"] <= 0.001
        and e["collidoscope_non_adjacent_collisions"] == 0
        and e["collidoscope_adjacent_area_ratio"] <= 0.10
        and e["collidoscope_f_diacritic_area_ratio"] <= 0.10
        and not e["collidoscope_flagged_pairs"]
        and e["shaperglot_fails"] == 0
        and e["fontspector_status"] == "ran"
        and e["fontspector_critical_failures"] == 0
        and e["ots_sanitize_passed"] is True
        and math.isfinite(e["ocr_cer_delta_abs_pp"])
        and (not autofit_required or e["autofit_stem_darkening_enabled"] is True)
        for e in font_reports
    )

    payload: dict[str, Any] = {
        "stage": stage,
        "tier": tier,
        "pipeline_order": list(PIPELINE_ORDER),
        "diffenator3_status": diff3_status,
        "ocr_status": final_ocr_status,
        "autofit_stem_darkening_status": final_autofit_status,
        "autofit_stem_darkening_required": autofit_required,
        "all_passed": all_passed,
        "fonts": font_reports,
    }
    config_io.write_json_report(output_dir / "qc_report.json", payload)
    return payload
