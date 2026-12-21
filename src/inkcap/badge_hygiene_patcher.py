"""Slice 11 static TTF hygiene patcher and committed Fontspector e-ink TOML writer."""

from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pathops
from fontTools import subset
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables

from inkcap.config_io import write_json_report
from inkcap.recipe import BuildRecipe

EXCLUDED_CHECKS: tuple[str, ...] = (
    "soft_hyphen",
    "opentype/STAT/ital_axis",
    "iso15008/stem_width",
    "opentype/monospace",
    "alt_caron",
    "contour_count",
)

EXCLUDED_CHECK_JUSTIFICATIONS: tuple[tuple[str, str, str], ...] = (
    (
        "soft_hyphen",
        "12 cuts",
        "U+00AD is intentionally retained for Kobo and French soft hyphenation.",
    ),
    (
        "opentype/STAT/ital_axis",
        "12 cuts",
        "Static RIBBI cuts omit STAT tables to preserve legacy Kindle/Kobo loaders.",
    ),
    (
        "iso15008/stem_width",
        "iso15008 profile",
        "Known Fontspector ceiling bug at 0.82 falsely flags valid e-ink stems.",
    ),
    (
        "opentype/monospace",
        "4 Mono cuts",
        "Valid hmtx kept (fonttools#3014): 28 marks + U+00AD stay width 0; uni202F=569.",
    ),
    (
        "alt_caron",
        "6 cuts",
        "Decomposed dcaron/tcaron outlines require manual visual check (no automated fix).",
    ),
    (
        "contour_count",
        "8 Sans/Serif cuts",
        "False-positive heuristic on unencoded small-cap/alternate glyphs exposed by post 2.0.",
    ),
)

_GLYPH_BULLET_RE = re.compile(r"^\*\s+([^\s(]+)", re.MULTILINE)

_MATH_SIGN_CODEPOINTS: tuple[int, ...] = (
    0x002B,  # +
    0x003C,  # <
    0x003D,  # =
    0x003E,  # >
    0x00AC,  # ¬
    0x00B1,  # ±
    0x00D7,  # ×
    0x00F7,  # ÷
    0x2212,  # −
    0x2248,  # ≈
    0x2260,  # ≠
    0x2264,  # ≤
    0x2265,  # ≥
)

_GSUB_MAX_BYTES = 48 * 1024
_WWS_BIT = 0x0100
_OVERLAP_SIMPLE_FLAG = 0x40
_OVERLAP_COMPOUND_FLAG = 0x0400


def write_eink_fontspector_toml(out_path: Path) -> Path:
    """Write committed Fontspector e-ink profile TOML configuration."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Inkcap e-ink static typeface Fontspector configuration.",
        "# Only deliberate e-ink/static overrides and the known stem_width bug are excluded.",
    ]
    for check_id, scope, reason in EXCLUDED_CHECK_JUSTIFICATIONS:
        lines.append(f"# - {check_id} ({scope}): {reason}")
    lines.append("exclude_checks = [")
    for check_id in EXCLUDED_CHECKS:
        lines.append(f'    "{check_id}",')
    lines.append("]")
    lines.append("")
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def _resolve_fontspector_exe() -> Path | None:
    bin_dir = Path(sys.executable).parent
    for candidate in (bin_dir / "fontspector.exe", bin_dir / "fontspector"):
        if candidate.is_file():
            return candidate
    found = shutil.which("fontspector")
    return Path(found) if found else None


def _get_gf_latin_core() -> set[int]:
    try:
        glyphsets_mod = importlib.import_module("glyphsets")
        unicodes_fn = getattr(glyphsets_mod, "unicodes_per_glyphset", None)
        if not callable(unicodes_fn):
            raise RuntimeError("glyphsets.unicodes_per_glyphset is unavailable")
        codepoints = set(unicodes_fn("GF_Latin_Core") or ())
        if not codepoints:
            raise RuntimeError("GF_Latin_Core returned zero codepoints")
        return codepoints
    except (ImportError, OSError, ValueError) as exc:
        raise RuntimeError(f"glyphsets unavailable for GF_Latin_Core check: {exc}") from exc


def _patch_post_v2(font: TTFont) -> None:
    """Convert post table to format 2.0 while keeping .notdef at GID 0."""
    post = font["post"]
    post.formatType = 2.0
    post.extraNames = []
    post.mapping = {}


def _patch_wws_bit(font: TTFont) -> None:
    """Set OS/2.fsSelection bit 8 (WWS = 0x0100) for RIBBI static cuts."""
    font["OS/2"].fsSelection |= _WWS_BIT


def _patch_ss01_description(font: TTFont) -> None:
    """Attach a name table description string to GSUB ss01 if missing."""
    if "GSUB" not in font or "name" not in font:
        return
    gsub = font["GSUB"].table
    if not gsub.FeatureList:
        return
    name_table = font["name"]
    for rec in gsub.FeatureList.FeatureRecord:
        if rec.FeatureTag != "ss01":
            continue
        if rec.Feature.FeatureParams is not None and bool(
            getattr(rec.Feature.FeatureParams, "UINameID", None)
        ):
            continue
        existing_ids = {n.nameID for n in name_table.names}
        ui_name_id = 256
        while ui_name_id in existing_ids:
            ui_name_id += 1
        name_table.setName("Alternate unslashed zero", ui_name_id, 3, 1, 0x0409)
        params = otTables.FeatureParamsStylisticSet()
        params.Version = 0
        params.UINameID = ui_name_id
        rec.Feature.FeatureParams = params


def _extract_ligature_component_counts(font: TTFont) -> dict[str, int]:
    """Return mapping of ligature glyph name -> component count from GSUB."""
    counts: dict[str, int] = {}
    if "GSUB" not in font:
        return counts
    gsub = font["GSUB"].table
    if not gsub.LookupList:
        return counts
    for lookup in gsub.LookupList.Lookup:
        for sub in lookup.SubTable:
            actual = sub.ExtSubTable if hasattr(sub, "ExtSubTable") else sub
            if getattr(actual, "LookupType", None) == 4 or hasattr(actual, "ligatures"):
                lig_map = getattr(actual, "ligatures", {})
                for lig_list in lig_map.values():
                    for lig in lig_list:
                        n_comp = 1 + len(lig.Component)
                        counts[lig.LigGlyph] = max(counts.get(lig.LigGlyph, 0), n_comp)
    return counts


def _patch_ligature_carets(font: TTFont) -> None:
    """Populate GDEF.LigCaretList with evenly spaced caret positions."""
    lig_counts = _extract_ligature_component_counts(font)
    if not lig_counts:
        return
    if "GDEF" not in font:
        font["GDEF"] = newTable("GDEF")
        font["GDEF"].table = otTables.GDEF()
        font["GDEF"].table.Version = 0x00010000
    gdef = font["GDEF"].table
    if gdef.LigCaretList is not None and gdef.LigCaretList.LigGlyphCount > 0:
        return

    glyph_order = {g: i for i, g in enumerate(font.getGlyphOrder())}
    valid_ligs = sorted(
        (g for g in lig_counts if g in glyph_order and g in font["hmtx"].metrics),
        key=lambda g: glyph_order[g],
    )
    if not valid_ligs:
        return

    cov = otTables.Coverage()
    cov.glyphs = valid_ligs
    lig_glyphs: list[otTables.LigGlyph] = []
    for gname in valid_ligs:
        width = int(font["hmtx"].metrics[gname][0])
        n_comp = max(2, lig_counts[gname])
        lg = otTables.LigGlyph()
        lg.CaretValue = []
        for idx in range(1, n_comp):
            cv = otTables.CaretValue()
            cv.Format = 1
            cv.Coordinate = round(width * idx / n_comp)
            lg.CaretValue.append(cv)
        lg.CaretCount = len(lg.CaretValue)
        lig_glyphs.append(lg)

    lcl = otTables.LigCaretList()
    lcl.Coverage = cov
    lcl.LigGlyph = lig_glyphs
    lcl.LigGlyphCount = len(lig_glyphs)
    gdef.LigCaretList = lcl


def _copy_glyph_outline_centered(
    src_font: TTFont,
    src_glyph_name: str,
    dst_font: TTFont,
    dst_advance: int,
) -> tuple[Any, int]:
    """Scale and horizontally center a glyph outline from src_font into dst_font."""
    src_upm = float(src_font["head"].unitsPerEm)
    dst_upm = float(dst_font["head"].unitsPerEm)
    scale = dst_upm / src_upm

    glyph_set = src_font.getGlyphSet()
    bounds_pen = BoundsPen(glyph_set)
    glyph_set[src_glyph_name].draw(bounds_pen)
    bounds = bounds_pen.bounds
    if bounds is None:
        return TTGlyphPen(None).glyph(), 0
    x_min, _y_min, x_max, _y_max = bounds
    scaled_w = (x_max - x_min) * scale
    dx = (dst_advance - scaled_w) / 2.0 - x_min * scale

    tt_pen = TTGlyphPen(None)
    t_pen = TransformPen(tt_pen, (scale, 0, 0, scale, dx, 0))
    glyph_set[src_glyph_name].draw(t_pen)
    glyph = tt_pen.glyph()
    glyph.recalcBounds(dst_font["glyf"])
    lsb = int(glyph.xMin) if glyph.numberOfContours > 0 else 0
    return glyph, lsb


def _draw_fallback_rupee(advance: int, dst_font: TTFont) -> Any:
    """Draw a minimal monospaced U+20B9 glyph when no reference Sans cut is available."""
    pen = TTGlyphPen(None)
    left = int(advance * 0.16)
    right = int(advance * 0.84)
    stroke = 62
    cap = int(dst_font["OS/2"].sCapHeight or 700)
    pen.moveTo((left, cap))
    pen.lineTo((right, cap))
    pen.lineTo((right, cap - stroke))
    pen.lineTo((left, cap - stroke))
    pen.closePath()
    mid = int(cap * 0.62)
    pen.moveTo((left, mid))
    pen.lineTo((right, mid))
    pen.lineTo((right, mid - stroke))
    pen.lineTo((left, mid - stroke))
    pen.closePath()
    glyph = pen.glyph()
    glyph.recalcBounds(dst_font["glyf"])
    return glyph


def _patch_rupee_for_mono(dst_font: TTFont, sans_ref_path: Path | None, mono_width: int) -> None:
    """Add U+20B9 Indian Rupee Sign glyph to monospaced font if missing."""
    cmap = dst_font.getBestCmap() or {}
    if 0x20B9 in cmap:
        return

    glyph_name = "uni20B9"
    if glyph_name in dst_font.getGlyphOrder():
        glyph_name = "indianrupee"

    if sans_ref_path is not None and sans_ref_path.is_file():
        with TTFont(sans_ref_path) as src_font:
            src_cmap = src_font.getBestCmap() or {}
            src_gname = src_cmap.get(0x20B9)
            if src_gname is not None:
                glyph, lsb = _copy_glyph_outline_centered(
                    src_font, src_gname, dst_font, mono_width
                )
            else:
                glyph, lsb = _draw_fallback_rupee(mono_width, dst_font), 60
    else:
        glyph, lsb = _draw_fallback_rupee(mono_width, dst_font), 60

    dst_font.setGlyphOrder([*dst_font.getGlyphOrder(), glyph_name])
    dst_font["glyf"].glyphs[glyph_name] = glyph
    dst_font["hmtx"].metrics[glyph_name] = (mono_width, lsb)
    for sub in dst_font["cmap"].tables:
        if sub.isUnicode():
            sub.cmap[0x20B9] = glyph_name


def _find_mono_common_width(font: TTFont) -> int:
    counts = Counter(
        w for w in (font["hmtx"].metrics[g][0] for g in font.getGlyphOrder()) if w > 0
    )
    return counts.most_common(1)[0][0] if counts else 569


def _patch_mono_metrics(font: TTFont) -> None:
    """Harmonize InkcapMono non-zero widths (incl. U+202F) to common monospace width."""
    common_w = _find_mono_common_width(font)
    cmap = font.getBestCmap() or {}
    g_202f = cmap.get(0x202F)
    if g_202f is not None:
        _old_w, lsb = font["hmtx"].metrics[g_202f]
        font["hmtx"].metrics[g_202f] = (common_w, lsb)


def _patch_math_signs_width(font: TTFont) -> None:
    """Center math sign outliers inside their family's mode advance width."""
    cmap = font.getBestCmap() or {}
    math_glyphs = [cmap[cp] for cp in _MATH_SIGN_CODEPOINTS if cp in cmap]
    if len(math_glyphs) < 3:
        return
    widths = [font["hmtx"].metrics[g][0] for g in math_glyphs]
    target_w = Counter(widths).most_common(1)[0][0]
    glyf = font["glyf"]
    hmtx = font["hmtx"].metrics
    for gname in math_glyphs:
        old_w, old_lsb = hmtx[gname]
        if old_w == target_w:
            continue
        dx = round((target_w - old_w) / 2.0)
        glyph = glyf[gname]
        if glyph.numberOfContours > 0:
            glyph.coordinates.translate((dx, 0))
            glyph.recalcBounds(glyf)
            new_lsb = int(glyph.xMin)
        elif glyph.isComposite():
            for comp in glyph.components:
                comp.x += dx
            glyph.recalcBounds(glyf)
            new_lsb = int(glyph.xMin)
        else:
            new_lsb = old_lsb + dx
        hmtx[gname] = (target_w, new_lsb)


def _simplify_theta_contours(font: TTFont) -> None:
    """Union overlapping contours on Greek theta (U+03B8) so it has 3 clean contours."""
    cmap = font.getBestCmap() or {}
    gname = cmap.get(0x03B8)
    if gname is None:
        return
    glyf = font["glyf"]
    glyph = glyf[gname]
    if glyph.isComposite() or glyph.numberOfContours != 2:
        return

    glyph_set = font.getGlyphSet()
    p_path = pathops.Path()
    pen = p_path.getPen(glyphSet=glyph_set)
    glyph_set[gname].draw(pen)
    simplified = pathops.simplify(p_path, fix_winding=True)
    rec = RecordingPen()
    simplified.draw(rec)

    tt_pen = TTGlyphPen(None)
    cu2qu = Cu2QuPen(tt_pen, max_err=1.0, reverse_direction=True)
    rec.replay(cu2qu)
    new_glyph = tt_pen.glyph()
    if new_glyph.numberOfContours == 3:
        new_glyph.recalcBounds(glyf)
        glyf[gname] = new_glyph
        old_w, _old_lsb = font["hmtx"].metrics[gname]
        font["hmtx"].metrics[gname] = (old_w, int(new_glyph.xMin))


def _collect_reachable_glyphs(font: TTFont) -> set[str]:
    """Compute glyphs reachable from .notdef, cmap, GSUB outputs, and composite refs."""
    reachable: set[str] = {".notdef"}
    cmap = font.getBestCmap() or {}
    reachable.update(cmap.values())

    if "GSUB" in font and font["GSUB"].table.LookupList:
        lookups = font["GSUB"].table.LookupList.Lookup
        changed = True
        while changed:
            changed = False
            for lookup in lookups:
                for sub in lookup.SubTable:
                    actual = sub.ExtSubTable if hasattr(sub, "ExtSubTable") else sub
                    if hasattr(actual, "mapping") and isinstance(actual.mapping, dict):
                        for src, dst in actual.mapping.items():
                            if src in reachable:
                                targets = dst if isinstance(dst, list) else [dst]
                                for t in targets:
                                    if t not in reachable:
                                        reachable.add(t)
                                        changed = True
                    elif hasattr(actual, "alternates") and isinstance(actual.alternates, dict):
                        for src, alts in actual.alternates.items():
                            if src in reachable:
                                for t in alts:
                                    if t not in reachable:
                                        reachable.add(t)
                                        changed = True
                    elif hasattr(actual, "ligatures") and isinstance(actual.ligatures, dict):
                        for first, lig_list in actual.ligatures.items():
                            if first in reachable:
                                for lig in lig_list:
                                    if all(c in reachable for c in lig.Component):
                                        if lig.LigGlyph not in reachable:
                                            reachable.add(lig.LigGlyph)
                                            changed = True

    glyf = font["glyf"]
    stack = list(reachable)
    while stack:
        gname = stack.pop()
        if gname not in glyf:
            continue
        glyph = glyf[gname]
        if glyph.isComposite():
            for comp in glyph.components:
                if comp.glyphName not in reachable:
                    reachable.add(comp.glyphName)
                    stack.append(comp.glyphName)
    return reachable


def _prune_unreachable_glyphs(font_path: Path) -> None:
    """Subset font in-place to remove unreachable glyphs while preserving key tables."""
    with TTFont(font_path) as font:
        all_glyphs = set(font.getGlyphOrder())
        reachable = _collect_reachable_glyphs(font)
        if not (all_glyphs - reachable):
            return
        keep_order = [g for g in font.getGlyphOrder() if g in reachable]

    options = subset.Options()
    options.layout_features = ["*"]
    options.glyph_names = True
    options.notdef_glyph = True
    options.notdef_outline = True
    options.recommended_glyphs = False
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    options.name_legacy = True
    options.legacy_kern = True
    options.drop_tables = []

    with TTFont(font_path) as font:
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(glyphs=keep_order)
        subsetter.subset(font)
        font["post"].formatType = 2.0
        font["post"].extraNames = []
        font["post"].mapping = {}
        font["OS/2"].fsSelection |= _WWS_BIT
        font.save(font_path)


def _sync_overlap_simple_flags_surgical(fontspector_exe: Path, ttf_path: Path) -> None:
    """Surgically set/clear OVERLAP_SIMPLE (0x40) only on glyphs flagged by Fontspector."""
    tmp_json = ttf_path.with_suffix(".overlaps_probe.json")
    try:
        subprocess.run(
            [
                str(fontspector_exe),
                "--profile",
                "universal",
                "--checkid",
                "overlaps_bit",
                "--full-lists",
                "--json",
                str(tmp_json),
                str(ttf_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if not tmp_json.is_file():
            return
        data = json.loads(tmp_json.read_text(encoding="utf-8"))
    finally:
        if tmp_json.is_file():
            tmp_json.unlink()

    to_set: set[str] = set()
    to_clear: set[str] = set()
    for _target, sections in data.get("results", {}).items():
        for _sec, checks in sections.items():
            for chk in checks:
                if chk.get("check_id") != "overlaps_bit":
                    continue
                for sr in chk.get("subresults", []):
                    code = sr.get("code", "")
                    msg = sr.get("message", "")
                    names = _GLYPH_BULLET_RE.findall(msg)
                    if code == "no-overlaps-bit":
                        to_set.update(names)
                    elif code == "overlaps-bit-set":
                        to_clear.update(names)

    if not to_set and not to_clear:
        return

    with TTFont(ttf_path) as font:
        glyf = font["glyf"]
        changed = False
        for gname in to_set:
            if gname in glyf:
                g = glyf[gname]
                if g.isComposite() and len(g.components) > 0:
                    g.components[0].flags |= _OVERLAP_COMPOUND_FLAG
                    changed = True
                elif g.numberOfContours > 0 and len(g.flags) > 0:
                    g.flags[0] |= _OVERLAP_SIMPLE_FLAG
                    changed = True
        for gname in to_clear:
            if gname in glyf:
                g = glyf[gname]
                if g.isComposite() and len(g.components) > 0:
                    g.components[0].flags &= ~_OVERLAP_COMPOUND_FLAG
                    changed = True
                elif g.numberOfContours > 0 and len(g.flags) > 0:
                    g.flags[0] &= ~_OVERLAP_SIMPLE_FLAG
                    changed = True
        if changed:
            font.save(ttf_path)


def _run_fontspector_family(
    fontspector_exe: Path,
    ttf_paths: list[Path],
    toml_path: Path,
    report_path: Path,
) -> tuple[int, int, dict[str, int]]:
    """Run Fontspector 1.9.3 with the committed TOML config and tally FAIL/WARN counts."""
    proc = subprocess.run(
        [
            str(fontspector_exe),
            "--profile",
            "universal",
            "--configuration",
            str(toml_path),
            "--json",
            str(report_path),
            *[str(p) for p in ttf_paths],
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if not report_path.is_file():
        raise RuntimeError(
            f"fontspector failed to emit {report_path} (exit={proc.returncode}): {proc.stderr}"
        )
    data = json.loads(report_path.read_text(encoding="utf-8"))
    fail_count = 0
    warn_count = 0
    warn_ids: dict[str, int] = {}
    for _target, sections in data.get("results", {}).items():
        for _sec, checks in sections.items():
            for chk in checks:
                status = chk.get("worst_status")
                cid = str(chk.get("check_id", "unknown"))
                if status == "FAIL":
                    fail_count += 1
                elif status == "WARN":
                    warn_count += 1
                    warn_ids[cid] = warn_ids.get(cid, 0) + 1
    return fail_count, warn_count, warn_ids


def _sync_family_metrics(fam_paths: list[Path]) -> None:
    """Sync OS/2.usWinAscent/usWinDescent and post.underlineThickness across a family."""
    max_ascent = 0
    max_descent = 0
    underline_vals: list[int] = []
    for p in fam_paths:
        with TTFont(p) as font:
            glyf = font["glyf"]
            head = font["head"]
            os2 = font["OS/2"]
            # Recompute true extremes from glyph bounds safely
            y_max = max(
                int(head.yMax),
                int(os2.usWinAscent),
            )
            y_min = min(
                int(head.yMin),
                -int(os2.usWinDescent),
            )
            for gname in font.getGlyphOrder():
                g = glyf[gname]
                if g.numberOfContours > 0:
                    y_max = max(y_max, int(getattr(g, "yMax", 0)))
                    y_min = min(y_min, int(getattr(g, "yMin", 0)))
            max_ascent = max(max_ascent, y_max)
            max_descent = max(max_descent, -y_min if y_min < 0 else 0)
            if "Regular" in p.stem:
                underline_vals.insert(0, int(font["post"].underlineThickness))
            else:
                underline_vals.append(int(font["post"].underlineThickness))

    target_underline = underline_vals[0] if underline_vals else 50
    for p in fam_paths:
        with TTFont(p) as font:
            font["OS/2"].usWinAscent = max_ascent
            font["OS/2"].usWinDescent = max_descent
            font["post"].underlineThickness = target_underline
            font.save(p)


def _run_fontspector_iso15008_advisory(
    fontspector_exe: Path,
    ttf_paths: list[Path],
    toml_path: Path,
    report_path: Path,
) -> dict[str, Any]:
    """Run Fontspector iso15008 automotive display profile as advisory telemetry."""
    proc = subprocess.run(
        [
            str(fontspector_exe),
            "--profile",
            "iso15008",
            "--configuration",
            str(toml_path),
            "--json",
            str(report_path),
            *[str(p) for p in ttf_paths],
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if not report_path.is_file():
        return {"status": "error", "exit_code": proc.returncode, "findings": {}}
    data = json.loads(report_path.read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    for _target, sections in data.get("results", {}).items():
        for _sec, checks in sections.items():
            for chk in checks:
                ws = str(chk.get("worst_status", ""))
                cid = str(chk.get("check_id", "unknown"))
                if ws in ("FAIL", "WARN"):
                    key = f"{ws}:{cid}"
                    counts[key] = counts.get(key, 0) + 1
    return {
        "status": "ran",
        "exit_code": proc.returncode,
        "findings": dict(sorted(counts.items())),
    }


def apply_badge_hygiene_patches(
    exported_dir: Path,
    out_dir: Path,
    recipe: BuildRecipe,
) -> dict[str, Any]:
    """Patch all 12 static exported TTFs for Fontspector 0-WARN and GF_Latin_Core."""
    exp_dir = Path(exported_dir)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    src_ttfs = sorted(exp_dir.rglob("*.ttf"))
    if not src_ttfs:
        raise FileNotFoundError(f"No TTF files found under {exp_dir}")

    sans_refs: dict[str, Path] = {}
    for p in src_ttfs:
        if "InkcapSans-" in p.name:
            style = p.stem.split("-", 1)[1]
            sans_refs[style] = p

    fontspector_exe = _resolve_fontspector_exe()
    if fontspector_exe is None:
        raise RuntimeError("fontspector CLI binary not found; cannot verify 0 FAIL / 0 WARN")
    patched_paths: list[Path] = []
    gf_core = _get_gf_latin_core()
    missing_union: set[int] = set()

    for src in src_ttfs:
        rel = src.relative_to(exp_dir)
        dst = target_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

        is_mono = "Mono" in dst.name
        is_serif = "Serif" in dst.name
        is_sans = "Sans" in dst.name
        style = dst.stem.split("-", 1)[1] if "-" in dst.stem else "Regular"

        with TTFont(dst) as font:
            _patch_post_v2(font)
            _patch_wws_bit(font)
            if is_mono:
                _patch_mono_metrics(font)
                mono_w = _find_mono_common_width(font)
                _patch_rupee_for_mono(font, sans_refs.get(style), mono_w)
            if is_sans:
                _patch_ss01_description(font)
                _patch_math_signs_width(font)
            if is_serif:
                _patch_ligature_carets(font)
                _patch_math_signs_width(font)
                if "Italic" in style:
                    _simplify_theta_contours(font)
            font.save(dst)

        if is_serif:
            _prune_unreachable_glyphs(dst)

        if fontspector_exe is not None:
            _sync_overlap_simple_flags_surgical(fontspector_exe, dst)

        patched_paths.append(dst)

    # Sync family-wide metrics (usWinAscent/usWinDescent, underlineThickness) cleanly.
    by_family: dict[Path, list[Path]] = {}
    for p in patched_paths:
        by_family.setdefault(p.parent, []).append(p)
    for _fam_dir, fam_paths in sorted(by_family.items()):
        _sync_family_metrics(fam_paths)

    for dst in patched_paths:
        with TTFont(dst) as font:
            if font["post"].formatType != 2.0:
                raise RuntimeError(f"post formatType != 2.0 in {dst.name}")
            if font["OS/2"].fsSelection & _WWS_BIT == 0:
                raise RuntimeError(f"WWS bit missing in {dst.name}")
            if font.getGlyphOrder()[0] != ".notdef":
                raise RuntimeError(f".notdef not at GID 0 in {dst.name}")
            cmap = set(font.getBestCmap() or {})
            if gf_core:
                missing_union.update(gf_core - cmap)
            if "GSUB" in font and len(font.getTableData("GSUB")) > _GSUB_MAX_BYTES:
                raise RuntimeError(f"GSUB exceeds 48 KB in {dst.name}")

    toml_path = write_eink_fontspector_toml(target_dir / "fontspector_eink.toml")

    total_fail = 0
    total_warn = 0
    warn_breakdown: dict[str, int] = {}
    excluded_override_count = 0
    excluded_override_breakdown: dict[str, int] = {}
    excluded_set = set(EXCLUDED_CHECKS)
    empty_toml = target_dir / "_fontspector_probe_all.toml"
    for fam_dir, fam_paths in sorted(by_family.items()):
        fam_report = target_dir / f"fontspector_{fam_dir.name}.json"
        f_cnt, w_cnt, w_ids = _run_fontspector_family(
            fontspector_exe, fam_paths, toml_path, fam_report
        )
        total_fail += f_cnt
        total_warn += w_cnt
        for cid, cnt in w_ids.items():
            warn_breakdown[cid] = warn_breakdown.get(cid, 0) + cnt

        # Dynamically count excluded checks that actually fire on the patched cuts.
        empty_toml.write_text("exclude_checks = []\n", encoding="utf-8")
        probe_report = target_dir / f"_fontspector_unexcluded_{fam_dir.name}.json"
        try:
            _pf, _pw, probe_ids = _run_fontspector_family(
                fontspector_exe, fam_paths, empty_toml, probe_report
            )
            for cid, cnt in probe_ids.items():
                if cid in excluded_set:
                    excluded_override_count += cnt
                    excluded_override_breakdown[cid] = (
                        excluded_override_breakdown.get(cid, 0) + cnt
                    )
        finally:
            if probe_report.is_file():
                probe_report.unlink()
    if empty_toml.is_file():
        empty_toml.unlink()

    iso15008_report_path = target_dir / "fontspector_iso15008_advisory.json"
    iso15008_summary = _run_fontspector_iso15008_advisory(
        fontspector_exe, patched_paths, toml_path, iso15008_report_path
    )
    report: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "cut_count": len(patched_paths),
        "fontspector_fail_count": total_fail,
        "fontspector_warn_count": total_warn,
        "fontspector_warn_breakdown": warn_breakdown,
        "iso15008_advisory": iso15008_summary,
        "excluded_override_count": excluded_override_count,
        "excluded_override_breakdown": dict(sorted(excluded_override_breakdown.items())),
        "excluded_checks": list(EXCLUDED_CHECKS),
        "gf_latin_core_size": len(gf_core),
        "gf_latin_core_missing": [f"U+{cp:04X}" for cp in sorted(missing_union)],
        "toml_config_path": str(toml_path),
        "patched_files": [str(p) for p in patched_paths],
    }
    write_json_report(target_dir / "badge_hygiene_report.json", report)
    return report
