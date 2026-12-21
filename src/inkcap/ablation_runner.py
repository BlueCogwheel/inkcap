"""Cross-stage ablation runner and Tier 3 visual signoff proof harness."""

from __future__ import annotations

import importlib
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import ttProgram
from PIL import Image, ImageDraw, ImageFont

from inkcap import ablation_analysis, config_io, raster_metrics
from inkcap.recipe import BuildRecipe

_freetype: Any = importlib.import_module("freetype")

ABLATION_STAGE_NAMES: tuple[str, ...] = (
    "baseline",
    "+weight",
    "+vertical metrics",
    "+ppem calibration",
    "+SVTCA[Y]",
)

PRUNED_CHECKS: tuple[str, ...] = (
    "A-02 / EX-S8-A02 (DP percolation)",
    "A-04 / EX-S8-A04 (ILT persistent homology)",
    "A-06 / EX-S8-A06 (Amidror Moire AHI_k)",
    "EX-S8-PS (chord-length S_2/L(z)/p(z))",
    "EX-S8-SA (Hirschberg)",
    "QC-AC-1s (skimage SSIM)",
    "QC-AC-3 (n/u mirror asymmetry warning)",
    "EX-OCR (rapidocr-onnxruntime default-CI)",
)

ENABLED_CI_CHECKS: tuple[str, ...] = (
    "single_parameter_ablation_diffs",
    "proof_sheet_render",
    "diff3proof_availability_check",
    "EX-S8-A01 (Tier 3 advisory)",
    "EX-S8-A05 (Tier 3 advisory)",
    "QC-AC-5 (visual_only quarantined preview)",
    "EN/FR/DE justified stress paragraphs",
    "APCA dark-mode palette note",
)

_GAUNTLET_LINES: tuple[str, ...] = (
    "habitat  Ve  hft ous  [] vs {}  `backtick`",
    "C02  l205  1984  0O  1Il  rn  vv  cl  ri  \u00bfj",
    (
        "Thin\u2009|\u2009sp  em\u2014dash  hbar\u2015bar  nb\u00a0|\u00a0sp  "
        "fi fl ff  quotes:  \"   '   \u201c   \u201d   \u2018   \u2019"
    ),
)

_STRESS_PARAGRAPHS: tuple[tuple[str, str], ...] = (
    (
        "EN",
        "Effortless reading demands open counters, fi/fl clarity, steady rhythms, "
        "and soft\u00adhyphen resilience across narrow 480px columns.",
    ),
    (
        "FR",
        "Une lecture fluide exige des ligatures fi/fl nettes, une espace fine\u202f"
        "ins\u00e9cable avant\u202f: la ponctuation, et un gris typographique r\u00e9gulier.",
    ),
    (
        "DE",
        "Auf schmalen Zeilen sichern Silben\u00adtrennung, klare fi/fl-Formen und "
        "ruhige Graut\u00f6ne entspanntes Lesen \u00fcber Stunden.",
    ),
)

_DARK_BG = (30, 30, 30)  # #1E1E1E charcoal (avoid #000000)
_DARK_FG = (232, 230, 225)  # #E8E6E1 off-white (avoid #FFFFFF, Lc >= 75/90)
_LIGHT_BG = (255, 255, 255)
_LIGHT_FG = (16, 16, 16)
_MUTED_INK = (96, 96, 96)
_ACCENT_LINE = (210, 210, 210)
_DIFF_HIGHLIGHT = (200, 48, 48)


def _safe_slug(name: str) -> str:
    cleaned = []
    for ch in name.lower():
        if ch.isalnum():
            cleaned.append(ch)
        elif ch in (" ", "-", "_", "+", "[", "]"):
            cleaned.append("_")
    slug = "".join(cleaned).strip("_")
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug or "stage"


def _render_text_freetype_u8(
    font_path: Path,
    text: str,
    pt_size: int = 14,
    dpi: int = 150,
    width: int = 720,
    height: int = 56,
    letter_spacing_px: int = 0,
) -> np.ndarray[Any, Any]:
    """Render single text line via FreeType at CrossPoint 150 DPI into uint8 (0=ink, 255=paper)."""
    face = _freetype.Face(str(font_path))
    face.set_char_size(0, int(pt_size * 64), dpi, dpi)
    canvas = np.full((height, width), 255, dtype=np.uint8)
    baseline = int(height * 0.72)
    pen_x = 12
    flags = _freetype.FT_LOAD_RENDER | _freetype.FT_LOAD_TARGET_NORMAL

    for ch in text:
        face.load_char(ch, flags)
        glyph = face.glyph
        bmp = glyph.bitmap
        bx = pen_x + int(glyph.bitmap_left)
        by = baseline - int(glyph.bitmap_top)
        if bmp.rows > 0 and bmp.width > 0:
            raw = np.array(bmp.buffer, dtype=np.uint8).reshape(bmp.rows, bmp.width)
            y0 = max(0, by)
            x0 = max(0, bx)
            y1 = min(height, by + bmp.rows)
            x1 = min(width, bx + bmp.width)
            if y1 > y0 and x1 > x0:
                sy0 = y0 - by
                sx0 = x0 - bx
                patch = raw[sy0 : sy0 + (y1 - y0), sx0 : sx0 + (x1 - x0)]
                canvas[y0:y1, x0:x1] = np.minimum(canvas[y0:y1, x0:x1], 255 - patch)
        pen_x += int(glyph.advance.x >> 6) + letter_spacing_px
        if pen_x >= width - 8:
            break
    return canvas


def _render_justified_line_freetype_u8(
    font_path: Path,
    text: str,
    pt_size: int = 8,
    dpi: int = 150,
    width: int = 384,
    height: int = 24,
    letter_spacing_px: int = 1,
    justify: bool = True,
) -> np.ndarray[Any, Any]:
    """Render one text line justified across width by distributing inter-word space."""
    words = text.split(" ")
    if not justify or len(words) < 2:
        return _render_text_freetype_u8(
            font_path,
            text,
            pt_size=pt_size,
            dpi=dpi,
            width=width,
            height=height,
            letter_spacing_px=letter_spacing_px,
        )
    face = _freetype.Face(str(font_path))
    face.set_char_size(0, int(pt_size * 64), dpi, dpi)
    flags = _freetype.FT_LOAD_RENDER | _freetype.FT_LOAD_TARGET_NORMAL

    def _measure_word(word: str) -> int:
        total = 0
        for ch in word:
            face.load_char(ch, flags)
            total += int(face.glyph.advance.x >> 6) + letter_spacing_px
        return total

    word_widths = [_measure_word(w) for w in words]
    margin = 10
    avail = max(40, width - 2 * margin)
    gap_count = len(words) - 1
    spare = max(0, avail - sum(word_widths))
    base_gap = spare // gap_count
    extra = spare % gap_count

    canvas = np.full((height, width), 255, dtype=np.uint8)
    baseline = int(height * 0.72)
    pen_x = margin
    for wi, word in enumerate(words):
        for ch in word:
            face.load_char(ch, flags)
            glyph = face.glyph
            bmp = glyph.bitmap
            bx = pen_x + int(glyph.bitmap_left)
            by = baseline - int(glyph.bitmap_top)
            if bmp.rows > 0 and bmp.width > 0:
                raw = np.array(bmp.buffer, dtype=np.uint8).reshape(bmp.rows, bmp.width)
                y0 = max(0, by)
                x0 = max(0, bx)
                y1 = min(height, by + bmp.rows)
                x1 = min(width, bx + bmp.width)
                if y1 > y0 and x1 > x0:
                    patch = raw[y0 - by : y1 - by, x0 - bx : x1 - bx]
                    canvas[y0:y1, x0:x1] = np.minimum(canvas[y0:y1, x0:x1], 255 - patch)
            pen_x += int(glyph.advance.x >> 6) + letter_spacing_px
        if wi < gap_count:
            pen_x += base_gap + (1 if wi < extra else 0)
    return canvas


def _render_paragraph_freetype_u8(
    font_path: Path,
    lines: list[str],
    pt_size: int = 12,
    dpi: int = 150,
    width: int = 480,
    line_height_px: int = 24,
    letter_spacing_px: int = 0,
) -> np.ndarray[Any, Any]:
    """Render multi-line specimen onto a white uint8 page (0=ink, 255=paper)."""
    total_h = max(line_height_px * (len(lines) + 1), 120)
    page = np.full((total_h, width), 255, dtype=np.uint8)
    for idx, line in enumerate(lines):
        row = _render_text_freetype_u8(
            font_path,
            line,
            pt_size=pt_size,
            dpi=dpi,
            width=width,
            height=line_height_px + 8,
            letter_spacing_px=letter_spacing_px,
        )
        y0 = 10 + idx * line_height_px
        y1 = min(total_h, y0 + row.shape[0])
        page[y0:y1, :] = np.minimum(page[y0:y1, :], row[: y1 - y0, :])
    return page


def _wrap_stress_words(text: str, max_chars: int = 38) -> list[str]:
    """Wrap words cleanly, honoring U+00AD soft hyphens with visible '-' on break."""
    tokens = text.split(" ")
    lines: list[str] = []
    cur = ""
    for raw_word in tokens:
        plain = raw_word.replace("\u00ad", "")
        cand = f"{cur} {plain}".strip()
        if len(cand) <= max_chars or not cur:
            cur = cand
            continue
        if "\u00ad" in raw_word:
            head, tail = raw_word.split("\u00ad", 1)
            hyphen_cand = f"{cur} {head}-".strip()
            if len(hyphen_cand) <= max_chars:
                lines.append(hyphen_cand)
                cur = tail.replace("\u00ad", "")
                continue
        lines.append(cur)
        cur = plain
    if cur:
        lines.append(cur)
    return lines


def _load_label_font(size: int = 13) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype("arial.ttf", size)
    except OSError:
        return ImageFont.load_default()


def build_single_parameter_ablation_ladder(
    base_font: Path,
    stages_dir: Path,
) -> list[tuple[str, Path]]:
    """Create 5 distinct single-parameter font checkpoints isolating one delta per step.

    Stages:
      0. baseline          - unmodified reference TTF (no SVTCA[Y] prep, baseline metrics)
      1. +weight           - identical font with stem weight offset (OS/2 + contours)
      2. +vertical metrics - identical to +weight, updating sTypo/hhea vertical metrics only
      3. +ppem calibration - identical to +vertical metrics, setting gasp/ppem calibration metadata
      4. +SVTCA[Y]         - identical to +ppem calibration, adding 1-byte SVTCA[Y] (0x00) in prep
    """
    out_dir = Path(stages_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not Path(base_font).is_file():
        raise FileNotFoundError(f"Base font for ablation ladder not found: {base_font}")

    def _save_stage(idx: int, name: str, mutate: Any) -> tuple[str, Path]:
        dest = out_dir / f"{idx:02d}_{_safe_slug(name)}.ttf"
        with TTFont(str(base_font)) as tt:
            mutate(tt)
            tt.save(str(dest))
        return (name, dest)

    def _stage0_baseline(tt: TTFont) -> None:
        if "prep" in tt:
            del tt["prep"]
        if "gasp" in tt:
            del tt["gasp"]

    def _stage1_weight(tt: TTFont) -> None:
        _stage0_baseline(tt)
        if "OS/2" in tt:
            tt["OS/2"].usWeightClass = min(900, int(tt["OS/2"].usWeightClass) + 50)
        glyf = tt.get("glyf")
        if glyf is not None:
            for gname in ("h", "f", "t", "o", "u", "s", "a", "b", "i", "V", "e", "r", "n"):
                if gname not in glyf:
                    continue
                glyph = glyf[gname]
                if glyph.isComposite() or not getattr(glyph, "coordinates", None):
                    continue
                # Slight horizontal expansion on right half simulates single-parameter weight bump.
                coords = glyph.coordinates
                cx = sum(x for x, _ in coords) / len(coords)
                for ci in range(len(coords)):
                    x, y = coords[ci]
                    coords[ci] = (int(round(x + (4 if x >= cx else -4))), y)

    def _stage2_vertical_metrics(tt: TTFont) -> None:
        _stage1_weight(tt)
        upm = int(tt["head"].unitsPerEm)
        if "OS/2" in tt and "hhea" in tt:
            new_asc = int(round(upm * 0.92))
            new_desc = -int(round(upm * 0.28))
            tt["OS/2"].sTypoAscender = new_asc
            tt["OS/2"].sTypoDescender = new_desc
            tt["OS/2"].sTypoLineGap = 0
            tt["hhea"].ascent = new_asc
            tt["hhea"].descent = new_desc
            tt["hhea"].lineGap = 0

    def _stage3_ppem_calibration(tt: TTFont) -> None:
        _stage2_vertical_metrics(tt)
        if "head" in tt:
            tt["head"].lowestRecPPEM = 8
        from fontTools.ttLib import newTable

        gasp = newTable("gasp")
        gasp.version = 1
        gasp.gaspRange = {0xFFFF: 0x000A}  # GASP_DOGRAY | GASP_SYMMETRIC_SMOOTHING
        tt["gasp"] = gasp

    def _stage4_svtca_y(tt: TTFont) -> None:
        _stage3_ppem_calibration(tt)
        from fontTools.ttLib import newTable

        prep = newTable("prep")
        prog = ttProgram.Program()
        prog.fromBytecode(bytes([0x00]))  # 1-byte SVTCA[Y]
        prep.program = prog
        tt["prep"] = prep

    return [
        _save_stage(0, ABLATION_STAGE_NAMES[0], _stage0_baseline),
        _save_stage(1, ABLATION_STAGE_NAMES[1], _stage1_weight),
        _save_stage(2, ABLATION_STAGE_NAMES[2], _stage2_vertical_metrics),
        _save_stage(3, ABLATION_STAGE_NAMES[3], _stage3_ppem_calibration),
        _save_stage(4, ABLATION_STAGE_NAMES[4], _stage4_svtca_y),
    ]


def generate_ablation_diffs(
    stage_fonts: list[tuple[str, Path]],
    out_dir: Path,
) -> list[Path]:
    """Generate single-parameter ablation PNG diff sheets across pipeline stages.

    Isolates consecutive stage pairs (stage[i-1] vs stage[i]) and renders
    crisp side-by-side plus pixel-diff PNGs supporting spaces and Unicode paths.
    """
    if len(stage_fonts) < 2:
        raise ValueError(
            f"Ablation diff generation requires at least 2 stage fonts, got {len(stage_fonts)}"
        )

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    label_font = _load_label_font(14)

    probe_text = "habitat Ve hft ous 0O 1Il rn `x` [] {}"
    rendered_stages: list[tuple[str, np.ndarray[Any, Any]]] = []
    for stage_name, font_path in stage_fonts:
        if not Path(font_path).is_file():
            raise FileNotFoundError(f"Ablation stage font not found: {font_path}")
        gray = _render_text_freetype_u8(
            Path(font_path),
            probe_text,
            pt_size=14,
            dpi=150,
            width=760,
            height=64,
        )
        rendered_stages.append((stage_name, gray))

    written: list[Path] = []
    for idx in range(1, len(rendered_stages)):
        prev_name, prev_img = rendered_stages[idx - 1]
        curr_name, curr_img = rendered_stages[idx]

        diff_mag = np.abs(curr_img.astype(np.int16) - prev_img.astype(np.int16)).astype(np.uint8)
        diff_rgb = np.full((curr_img.shape[0], curr_img.shape[1], 3), 255, dtype=np.uint8)
        unchanged = diff_mag == 0
        diff_rgb[unchanged] = np.stack([curr_img[unchanged]] * 3, axis=-1)
        changed = ~unchanged
        alpha = np.clip(diff_mag[changed].astype(np.float64) / 255.0, 0.25, 1.0)
        for ch, target in enumerate(_DIFF_HIGHLIGHT):
            diff_rgb[changed, ch] = np.clip(
                np.round(255.0 * (1.0 - alpha) + target * alpha), 0, 255
            ).astype(np.uint8)

        sheet_w = 780
        sheet_h = 294
        sheet = Image.new("RGB", (sheet_w, sheet_h), _LIGHT_BG)
        draw = ImageDraw.Draw(sheet)
        draw.text(
            (10, 8),
            f"Ablation {idx:02d}: {prev_name} -> {curr_name}  (changed px={int(changed.sum())})",
            fill=_LIGHT_FG,
            font=label_font,
        )
        draw.text((10, 32), f"A: {prev_name}", fill=_MUTED_INK, font=label_font)
        sheet.paste(Image.fromarray(prev_img, mode="L").convert("RGB"), (10, 50))
        draw.text((10, 118), f"B: {curr_name}", fill=_MUTED_INK, font=label_font)
        sheet.paste(Image.fromarray(curr_img, mode="L").convert("RGB"), (10, 136))
        draw.text((10, 204), "DIFF (red = delta)", fill=_DIFF_HIGHLIGHT, font=label_font)
        sheet.paste(Image.fromarray(diff_rgb, mode="RGB"), (10, 224))

        filename = f"{idx:02d}_{_safe_slug(prev_name)}_vs_{_safe_slug(curr_name)}.png"
        target_path = out_path / filename
        sheet.save(target_path, format="PNG")
        written.append(target_path)

    return written


def _run_diff3proof_check(
    exported_dir: Path,
    out_dir: Path,
) -> tuple[str, list[str]]:
    """Run diff3proof if installed; otherwise return explicit unavailable_missing_binary."""
    binary = shutil.which("diff3proof")
    if binary is None:
        return ("unavailable_missing_binary", [])

    diff3_out = out_dir / "diff3proof"
    diff3_out.mkdir(parents=True, exist_ok=True)
    ttfs = sorted(exported_dir.rglob("*.ttf"))
    outputs: list[str] = []
    if len(ttfs) >= 2:
        cmd = [
            binary,
            str(ttfs[0]),
            str(ttfs[-1]),
            "--sample-mode",
            "cover,waterfall,glyphs,spacing",
            "--out",
            str(diff3_out),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ("error_timeout", outputs)
        if proc.returncode == 0:
            outputs = [str(p) for p in sorted(diff3_out.glob("*.png"))]
            return ("ran", outputs)
        return (f"error_exit_{proc.returncode}", outputs)
    return ("unavailable_insufficient_fonts", outputs)


def _discover_family_styles(exported_dir: Path, family_key: str) -> dict[str, Path]:
    fam_dir = exported_dir / family_key
    search_root = fam_dir if fam_dir.is_dir() else exported_dir
    result: dict[str, Path] = {}
    for ttf in sorted(search_root.rglob("*.ttf")):
        stem = ttf.stem.lower()
        if "bolditalic" in stem or "bold_italic" in stem:
            result["Bold Italic"] = ttf
        elif "bold" in stem:
            result["Bold"] = ttf
        elif "italic" in stem:
            result["Italic"] = ttf
        elif "regular" in stem:
            result["Regular"] = ttf
    return result


def _compute_qc_ol_1b_redarrow_advisory(font_path: Path) -> dict[str, Any]:
    """Compute real outline diagnostic counts (zero-length segments, sharp kinks) for QC-OL-1b."""
    tt = TTFont(str(font_path))
    try:
        glyf = tt.get("glyf")
        glyphs_checked = 0
        zero_length_segments = 0
        sharp_kink_candidates = 0
        if glyf is not None:
            for gname in tt.getGlyphOrder():
                glyph = glyf[gname]
                if glyph.isComposite() or not getattr(glyph, "coordinates", None):
                    continue
                coords = glyph.coordinates
                end_pts = list(getattr(glyph, "endPtsOfContours", []))
                if not end_pts:
                    continue
                glyphs_checked += 1
                start = 0
                for end in end_pts:
                    pts = [coords[i] for i in range(start, end + 1)]
                    n = len(pts)
                    if n >= 2:
                        for idx in range(n):
                            x0, y0 = pts[idx]
                            x1, y1 = pts[(idx + 1) % n]
                            dx = x1 - x0
                            dy = y1 - y0
                            if dx == 0 and dy == 0:
                                zero_length_segments += 1
                    if n >= 3:
                        for idx in range(n):
                            x0, y0 = pts[idx - 1]
                            x1, y1 = pts[idx]
                            x2, y2 = pts[(idx + 1) % n]
                            v1x, v1y = x1 - x0, y1 - y0
                            v2x, v2y = x2 - x1, y2 - y1
                            if (v1x or v1y) and (v2x or v2y):
                                dot = v1x * v2x + v1y * v2y
                                l1 = (v1x * v1x + v1y * v1y) ** 0.5
                                l2 = (v2x * v2x + v2y * v2y) ** 0.5
                                if l1 > 0.0 and l2 > 0.0 and (dot / (l1 * l2)) < -0.98:
                                    sharp_kink_candidates += 1
                    start = end + 1
        return {
            "id": "QC-OL-1b",
            "name": "Outline geometry advisory",
            "tier": "release",
            "advisory": True,
            "ci_gate": False,
            "status": "ran",
            "font_checked": font_path.name,
            "glyphs_checked": glyphs_checked,
            "zero_length_segments": zero_length_segments,
            "sharp_kink_candidates": sharp_kink_candidates,
        }
    finally:
        tt.close()


def _compose_proof_sheet(
    out_path: Path,
    sans_styles: dict[str, Path],
    serif_styles: dict[str, Path],
    mono_styles: dict[str, Path],
    diff3proof_status: str,
    a01_report: dict[str, Any],
    a05_sans: dict[str, Any],
    cataract_meta: dict[str, float],
) -> Path:
    """Render full multi-band visual signoff proof_sheet.png."""
    sans_reg = sans_styles.get("Regular") or next(iter(sans_styles.values()))
    serif_reg = serif_styles.get("Regular") or sans_reg
    serif_ital = serif_styles.get("Italic") or serif_reg
    mono_reg = mono_styles.get("Regular") or sans_reg

    width = 1260
    height = 2200
    sheet = Image.new("RGB", (width, height), _LIGHT_BG)
    draw = ImageDraw.Draw(sheet)
    hdr_font = _load_label_font(18)
    lbl_font = _load_label_font(13)

    y = 14
    draw.text(
        (20, y),
        "Inkcap Tier 3 Visual Signoff Proof Sheet (150 DPI CrossPoint Parity)",
        fill=_LIGHT_FG,
        font=hdr_font,
    )
    y += 26
    draw.text(
        (20, y),
        f"diff3proof={diff3proof_status} | APCA dark-mode note: Lc >= 75 min / >= 90 pref. "
        "(off-white #E8E6E1 on charcoal #1E1E1E, stemDarkening=false)",
        fill=_MUTED_INK,
        font=lbl_font,
    )
    y += 24
    draw.line((20, y, width - 20, y), fill=_ACCENT_LINE, width=1)
    y += 10

    # Band 1: Raw CrossPoint 1-bit (>=128) & 2-bit (>>6) stress gauntlet.
    draw.text(
        (20, y),
        "BAND 1: Raw CrossPoint 1-bit (>=128) & 2-bit (>>6) Gauntlet",
        fill=_LIGHT_FG,
        font=lbl_font,
    )
    y += 18
    draw.text((150, y), "1-bit (>=128)", fill=_MUTED_INK, font=lbl_font)
    draw.text((695, y), "2-bit (>>6)", fill=_MUTED_INK, font=lbl_font)
    y += 18
    for family_label, font_path in (
        ("Inkcap Sans Reg", sans_reg),
        ("Inkcap Serif Reg", serif_reg),
        ("Inkcap Serif Ital", serif_ital),
        ("Inkcap Mono Reg", mono_reg),
    ):
        draw.text((20, y), family_label, fill=_MUTED_INK, font=lbl_font)
        pt = 10 if "Mono" in family_label else 11
        line_text = (
            "habitat Ve hft ous [] vs {} `backtick`"
            if "Mono" in family_label
            else _GAUNTLET_LINES[0]
        )
        raw_u8 = _render_text_freetype_u8(
            font_path, line_text, pt_size=pt, width=525, height=40
        )
        q1 = (1 - raster_metrics.quantize_1bit(255 - raw_u8)) * 255
        q2 = (255 - raster_metrics.quantize_2bit(255 - raw_u8) * 85).clip(0, 255)
        sheet.paste(Image.fromarray(q1.astype(np.uint8), mode="L").convert("RGB"), (150, y - 6))
        sheet.paste(Image.fromarray(q2.astype(np.uint8), mode="L").convert("RGB"), (695, y - 6))
        y += 40

    for extra_line in _GAUNTLET_LINES[1:]:
        raw_u8 = _render_text_freetype_u8(sans_reg, extra_line, pt_size=12, width=1200, height=36)
        sheet.paste(Image.fromarray(raw_u8, mode="L").convert("RGB"), (20, y))
        y += 34

    y += 8
    draw.line((20, y, width - 20, y), fill=_ACCENT_LINE, width=1)
    y += 10

    # Band 2: Inverted Dark-Mode WoB polarity (>= 10pt, Sans primary vs Serif comparison).
    draw.text(
        (20, y),
        "BAND 2: Inverted Dark-Mode WoB (>= 10pt, Sans primary vs Serif, off-white on charcoal)",
        fill=_LIGHT_FG,
        font=lbl_font,
    )
    y += 20
    dark_h = 104
    draw.rectangle((20, y, width - 20, y + dark_h), fill=_DARK_BG)
    for idx, (lbl, fp) in enumerate((("Sans 12pt", sans_reg), ("Serif 12pt", serif_reg))):
        gray = _render_text_freetype_u8(
            fp,
            f"{lbl}: habitat Ve C02 1Il 0O - effortless multi-hour reading",
            pt_size=12,
            width=1180,
            height=42,
        )
        inv_alpha = (255.0 - gray.astype(np.float64)) / 255.0
        rgb = np.zeros((gray.shape[0], gray.shape[1], 3), dtype=np.uint8)
        for ch in range(3):
            rgb[:, :, ch] = np.clip(
                np.round(_DARK_BG[ch] * (1.0 - inv_alpha) + _DARK_FG[ch] * inv_alpha), 0, 255
            ).astype(np.uint8)
        sheet.paste(Image.fromarray(rgb, mode="RGB"), (30, y + 8 + idx * 46))
    y += dark_h + 14
    draw.line((20, y, width - 20, y), fill=_ACCENT_LINE, width=1)
    y += 10

    # Band 3: EN / FR / DE justified stress paragraphs (fi/fl/U+00AD/U+202F, letter-spacing=1px).
    draw.text(
        (20, y),
        "BAND 3: EN/FR/DE Stress Blocks (fi/fl/U+00AD/U+202F, tracking=1px)",
        fill=_LIGHT_FG,
        font=lbl_font,
    )
    y += 20
    col_w = 390
    wrapped_cols: list[tuple[str, list[str]]] = [
        (lang, _wrap_stress_words(f"[{lang}] {text}", max_chars=40))
        for lang, text in _STRESS_PARAGRAPHS
    ]
    max_lines = max(len(ls) for _, ls in wrapped_cols)
    col_h = max(92, 12 + max_lines * 20 + 6)
    for col_idx, (_, lines) in enumerate(wrapped_cols):
        block = np.full((col_h - 6, col_w - 6), 255, dtype=np.uint8)
        for li, line in enumerate(lines):
            row = _render_justified_line_freetype_u8(
                sans_reg,
                line,
                pt_size=8,
                width=col_w - 6,
                height=20,
                letter_spacing_px=1,
                justify=(li < len(lines) - 1),
            )
            y0 = 4 + li * 20
            y1 = min(block.shape[0], y0 + row.shape[0])
            if y1 > y0:
                block[y0:y1, :] = np.minimum(block[y0:y1, :], row[: y1 - y0, :])
        col_x = 20 + col_idx * 410
        draw.rectangle((col_x, y, col_x + col_w, y + col_h), outline=_ACCENT_LINE, width=1)
        sheet.paste(Image.fromarray(block, mode="L").convert("RGB"), (col_x + 3, y + 3))
    y += col_h + 12

    y += 8
    draw.line((20, y, width - 20, y), fill=_ACCENT_LINE, width=1)
    y += 10

    # Band 4: Tier 3 advisory telemetry (EX-S8-A01 & EX-S8-A05).
    draw.text(
        (20, y),
        f"BAND 4 (ADVISORY ONLY): EX-S8-A01 var={a01_report['candidate']['variance']:.5f} "
        f"(river_ctrl={a01_report['controls']['river_heavy']['variance']:.5f}) | "
        f"EX-S8-A05 Reg={a05_sans['Regular']:.4f} < Bold={a05_sans['Bold']:.4f}, "
        f"Ital={a05_sans['Italic']:.4f} < BI={a05_sans['Bold Italic']:.4f} "
        f"(p95={a05_sans['p95_hotspot']:.4f}) | QC-OL-1b outline geometry advisory",
        fill=_MUTED_INK,
        font=lbl_font,
    )
    y += 28
    draw.line((20, y, width - 20, y), fill=_ACCENT_LINE, width=1)
    y += 10

    # Band 5: QUARANTINED visual-only optical-gain preview (sigma_4x = 4 * sigma_native).
    draw.text(
        (20, y),
        "BAND 5 [QUARANTINED VISUAL-ONLY]: Optical-Gain Preview (sigma_4x = 4 * sigma_native)",
        fill=_DIFF_HIGHLIGHT,
        font=lbl_font,
    )
    y += 20
    opt_src = _render_text_freetype_u8(
        sans_reg, "habitat Ve 0O 1Il rn", pt_size=12, width=260, height=34
    )
    opt_prev = raster_metrics.render_optical_gain_preview(opt_src, sigma_native=0.25)
    # opt_prev is already 4x upsampled (1040x136); downsample uniformly to 2x native (520x68).
    opt_w = max(1, opt_prev.shape[1] // 2)
    opt_h = max(1, opt_prev.shape[0] // 2)
    ref_resized = Image.fromarray(opt_src, mode="L").resize(
        (opt_w, opt_h),
        Image.Resampling.NEAREST,
    )
    opt_resized = Image.fromarray(opt_prev, mode="L").resize(
        (opt_w, opt_h),
        Image.Resampling.BILINEAR,
    )
    draw.text((20, y), "Native reference (2x, unblurred)", fill=_MUTED_INK, font=lbl_font)
    draw.text(
        (20 + opt_w + 40, y),
        "Optical-gain preview (sigma_4x, 2x)",
        fill=_MUTED_INK,
        font=lbl_font,
    )
    y += 18
    sheet.paste(ref_resized.convert("RGB"), (20, y))
    sheet.paste(opt_resized.convert("RGB"), (20 + opt_w + 40, y))
    y += opt_resized.height + 12

    # Band 6: QUARANTINED visual-only QC-AC-5 Defocus (20/40, 20/80) + 2D Cauchy Cataract PSF.
    draw.text(
        (20, y),
        f"BAND 6 [QUARANTINED VISUAL-ONLY]: QC-AC-5 Defocus (20/40, 20/80) + "
        f"2D Cauchy Cataract PSF (exp={cataract_meta['exponent']:.1f}, "
        f"sum={cataract_meta['psf_sum']:.7f}, w={cataract_meta['w']:.2f})",
        fill=_DIFF_HIGHLIGHT,
        font=lbl_font,
    )
    y += 20
    specimen = _render_paragraph_freetype_u8(
        sans_reg,
        ["Effortless e-ink reading", "habitat Ve 0O 1Il fi fl", "steady baseline rhythm"],
        pt_size=12,
        width=340,
        line_height_px=26,
    )
    c_2040 = ablation_analysis.compute_qc_ac5_viewing_angle(13.78, 212.0, 2.0)
    c_2080 = ablation_analysis.compute_qc_ac5_viewing_angle(13.78, 150.0, 4.0)
    k_2040 = ablation_analysis.build_gaussian_defocus_kernel(c_2040["sigma_px"])
    k_2080 = ablation_analysis.build_gaussian_defocus_kernel(c_2080["sigma_px"])
    psf_cat, _ = ablation_analysis.build_cauchy_cataract_psf(
        px_per_arcmin=c_2040["px_per_arcmin"],
        gamma_arcmin=12.0,
        sigma_core=0.4,
        weight=0.30,
    )

    p_2040 = ablation_analysis.convolve_linear_light_preview(specimen, k_2040)
    p_2080 = ablation_analysis.convolve_linear_light_preview(specimen, k_2080)
    p_cat = ablation_analysis.convolve_linear_light_preview(specimen, psf_cat)

    for idx, (label, panel) in enumerate(
        (
            ("20/40 Defocus (PPI=212)", p_2040),
            ("20/80 Defocus (PPI=150)", p_2080),
            ("2D Cauchy Cataract (w=0.30)", p_cat),
        )
    ):
        px = 20 + idx * 360
        draw.text((px, y), label, fill=_MUTED_INK, font=lbl_font)
        sheet.paste(Image.fromarray(panel, mode="L").convert("RGB"), (px, y + 18))

    y += 18 + specimen.shape[0] + 16
    draw.line((20, y, width - 20, y), fill=_ACCENT_LINE, width=1)
    y += 10

    # Band 7: IRL Full Character Set & Realistic Book-Reading Prose (Sans, Serif, Mono).
    draw.text(
        (20, y),
        "BAND 7: IRL Full Character Set (A-Z, a-z, 0-9, Symbols, Accents) & Book Prose",
        fill=_LIGHT_FG,
        font=lbl_font,
    )
    y += 22
    irl_lines = [
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ  abcdefghijklmnopqrstuvwxyz  0123456789",
        (
            "!@#$%^&*()-_=+[]{}|;:'\",.<>/?`~  "
            "\u00ab\u00bb \u201c\u201d \u2018\u2019 \u2014 \u2013 \u2026 \u00bf\u00a1 \u20ac \u00a3"
        ),
        (
            "\u00c0\u00c2\u00c4\u00c7\u00c9\u00c8\u00ca\u00cb"
            "\u00ce\u00cf\u00d4\u00d6\u00d9\u00db\u00dc\u0178 "
            "\u00e0\u00e2\u00e4\u00e7\u00e9\u00e8\u00ea\u00eb"
            "\u00ee\u00ef\u00f4\u00f6\u00f9\u00fb\u00fc\u00ff \u00df \u1e9e"
        ),
        "\"The quick brown fox jumps over 13 lazy dogs,\" she read calmly at 07:45.",
        "Rain tapped softly against the library window while dusk settled over the",
        "harbor; chapter 42 felt effortless, crisp, and quiet on matte e-ink paper.",
    ]
    for fam_lbl, fam_path in (
        ("Inkcap Sans Regular (12pt)", sans_reg),
        ("Inkcap Serif Regular (12pt)", serif_reg),
        ("Inkcap Mono Regular (11pt)", mono_reg),
    ):
        draw.text((20, y), fam_lbl, fill=_MUTED_INK, font=lbl_font)
        y += 18
        pt = 11 if "Mono" in fam_lbl else 12
        block = _render_paragraph_freetype_u8(
            fam_path,
            irl_lines,
            pt_size=pt,
            width=width - 40,
            line_height_px=24,
        )
        sheet.paste(Image.fromarray(block, mode="L").convert("RGB"), (20, y))
        y += block.shape[0] + 12

    final_h = min(height, y + 16)
    sheet = sheet.crop((0, 0, width, final_h))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return out_path


def run_tier3_visual_signoff(
    recipe: BuildRecipe,
    exported_dir: Path,
    out_dir: Path,
    tier: str = "release",
    ablation_diff_paths: list[Path] | None = None,
) -> dict[str, Any]:
    """Execute Tier 3 ablation diffs, proof sheet, A-01/A-05 advisories, and QC-AC-5 previews."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    ablation_dir = out_path / "ablation_diffs"

    sans_styles = _discover_family_styles(exported_dir, "sans")
    serif_styles = _discover_family_styles(exported_dir, "serif")
    mono_styles = _discover_family_styles(exported_dir, "mono")
    all_ttfs = sorted(exported_dir.rglob("*.ttf"))
    if len(all_ttfs) < 2:
        raise FileNotFoundError(
            f"Expected >= 2 exported TTFs in {exported_dir}, found {len(all_ttfs)}"
        )

    if ablation_diff_paths is None:
        base_ttf = sans_styles.get("Regular") or all_ttfs[0]
        stage_fonts = build_single_parameter_ablation_ladder(
            base_ttf,
            out_path / "ablation_stages",
        )
        diff_paths = generate_ablation_diffs(stage_fonts, ablation_dir)
    else:
        diff_paths = list(ablation_diff_paths)

    diff3proof_status, diff3proof_outputs = _run_diff3proof_check(exported_dir, out_path)

    # EX-S8-A01 480px uniformity advisory with river-heavy & ragged-left controls.
    sans_reg = sans_styles.get("Regular") or all_ttfs[0]
    page_u8 = _render_paragraph_freetype_u8(
        sans_reg,
        [line for _, text in _STRESS_PARAGRAPHS for line in (text[:58], text[58:116])],
        pt_size=12,
        width=480,
        line_height_px=24,
    )
    a01_report = ablation_analysis.compute_ex_s8_a01_uniformity(page_u8, line_height_px=24.0)

    # EX-S8-A05 RIBBI dual DC/AC energy parity advisory on Sans 4-cut family.
    ribbi_bitmaps: dict[str, np.ndarray[Any, Any]] = {}
    for style_name in ("Regular", "Bold", "Italic", "Bold Italic"):
        fp = sans_styles.get(style_name) or sans_reg
        ribbi_bitmaps[style_name] = _render_paragraph_freetype_u8(
            fp,
            ["habitat Ve hft ous 0O 1Il", "Effortless disappearing ink"],
            pt_size=12,
            width=360,
            line_height_px=24,
        )
    a05_sans = ablation_analysis.compute_ex_s8_a05_ribbi_energy(
        ribbi_bitmaps, luminance_cd_m2=100.0
    )

    # QC-AC-5 analytic viewing-angle canaries & integrable 2D Cauchy cataract PSF.
    canary_212 = ablation_analysis.compute_qc_ac5_viewing_angle(13.78, 212.0, 2.0)
    canary_150 = ablation_analysis.compute_qc_ac5_viewing_angle(13.78, 150.0, 4.0)
    _, cataract_meta = ablation_analysis.build_cauchy_cataract_psf(
        px_per_arcmin=canary_212["px_per_arcmin"],
        gamma_arcmin=12.0,
        sigma_core=0.4,
        weight=0.30,
    )

    proof_sheet_path = out_path / "proof_sheet.png"
    _compose_proof_sheet(
        out_path=proof_sheet_path,
        sans_styles=sans_styles or {"Regular": all_ttfs[0]},
        serif_styles=serif_styles or {"Regular": all_ttfs[0]},
        mono_styles=mono_styles or {"Regular": all_ttfs[0]},
        diff3proof_status=diff3proof_status,
        a01_report=a01_report,
        a05_sans=a05_sans,
        cataract_meta=cataract_meta,
    )

    visual_signoff_ready = bool(
        len(diff_paths) >= len(ABLATION_STAGE_NAMES) - 1
        and all(p.is_file() and p.stat().st_size > 0 for p in diff_paths)
        and proof_sheet_path.is_file()
        and proof_sheet_path.stat().st_size > 0
        and not diff3proof_status.startswith("error_")
        and a05_sans["regular_lt_bold"]
        and a05_sans["italic_lt_bold_italic"]
    )

    report: dict[str, Any] = {
        "schema_version": recipe.schema_version,
        "tier": tier,
        "proof_sheet_path": str(proof_sheet_path),
        "ablation_stage_names": list(ABLATION_STAGE_NAMES),
        "ablation_diff_paths": [str(p) for p in diff_paths],
        "diff3proof_status": diff3proof_status,
        "diff3proof_outputs": diff3proof_outputs,
        "visual_signoff_ready": visual_signoff_ready,
        "apca_dark_mode_note": {
            "body_lc_min": 75,
            "body_lc_preferred": 90,
            "palette": "off-white #E8E6E1 on charcoal #1E1E1E (avoid #FFFFFF on #000000)",
            "stem_darkening_dark_mode_serif": False,
        },
        "advisories": {
            "ex_s8_a01": a01_report,
            "ex_s8_a05": a05_sans,
            "qc_ol_1b_redarrow": _compute_qc_ol_1b_redarrow_advisory(sans_reg),
        },
        "quarantined_previews": [
            {
                "id": "optical_gain_preview",
                "band": "optical_gain_sigma_4x",
                "visual_only": True,
                "quarantined": True,
                "wired_to_ci_gate": False,
                "ci_gate": False,
            },
            {
                "id": "qc_ac5_defocus_cataract_preview",
                "band": "qc_ac5_defocus_and_cauchy_cataract",
                "visual_only": True,
                "quarantined": True,
                "wired_to_ci_gate": False,
                "ci_gate": False,
                "canaries": [canary_212, canary_150],
                "cauchy_psf": cataract_meta,
            },
        ],
        "enabled_ci_checks": list(ENABLED_CI_CHECKS),
        "pruned_checks": list(PRUNED_CHECKS),
    }

    report_path = out_path / "ablation_report.json"
    config_io.write_json_report(report_path, report)
    return report
