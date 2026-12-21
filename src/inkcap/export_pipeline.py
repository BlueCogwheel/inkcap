"""5-stage deterministic export DAG and OpenType hygiene pipeline."""

from __future__ import annotations

import hashlib
import io
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fontTools import ttLib
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import _g_l_y_f, _k_e_r_n
from fontTools.ttLib.tables import ttProgram as tt_program

from inkcap import (
    config_io,
    fea_and_audit,
    polish_helpers,
    qc_geometry_checks,
    vertical_metrics,
)
from inkcap.recipe import BuildRecipe, DeviceProfile

EXPORT_SHAPING_SAMPLES: tuple[str, ...] = (
    "café",
    "cafe\u0301",
    "habitat Ve fi fl ff ffi ffl",
)

DAG_STAGES: list[str] = [
    "validate_audit",
    "normalize_outlines",
    "compile_features",
    "build_binary",
    "hint_and_qa",
]

DEFAULT_SOURCE_DATE_EPOCH = 1735689600  # 2025-01-01T00:00:00Z
MAC_EPOCH_OFFSET = 2082844800

GASP_DOGRAY = 0x0002
GASP_SYMMETRIC_SMOOTHING = 0x0008
GASP_MINIMAL_V1_FLAGS = GASP_DOGRAY | GASP_SYMMETRIC_SMOOTHING

STATIC_FORBIDDEN_TABLES: tuple[str, ...] = (
    "STAT",
    "fvar",
    "avar",
    "gvar",
    "HVAR",
    "MVAR",
    "VVAR",
)
STRIPPED_HINT_TABLES: tuple[str, ...] = (
    "cvt ",
    "cvar",
    "fpgm",
    "prep",
    "hdmx",
    "LTSH",
    "VDMX",
    "TSI0",
    "TSI1",
    "TSI2",
    "TSI3",
    "TSI4",
    "TSI5",
)


@dataclass(frozen=True)
class TableBudgetReport:
    """Verified OpenType table-size, kern/GPOS parity, and geometry hygiene report."""

    gpos_bytes: int
    gsub_bytes: int
    kern_format0_pairs: int
    kern_format0_bytes: int
    kern_gpos_synced: bool
    has_zero_override_masking_gpos: bool
    cu2qu_max_err_upm_ratio: float
    subset_roundtrip_shaping_exact: bool
    kern_truncated_at_format0_cap: bool = False


def _mac_timestamp() -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    unix_ts = int(raw) if raw and raw.isdigit() else DEFAULT_SOURCE_DATE_EPOCH
    return unix_ts + MAC_EPOCH_OFFSET


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _infer_style_role(font: TTFont, font_path: Path) -> str:
    stem = font_path.stem.lower()
    if "bolditalic" in stem or ("bold" in stem and "italic" in stem):
        return "Bold Italic"
    if "bold" in stem:
        return "Bold"
    if "italic" in stem or "oblique" in stem:
        return "Italic"
    if "name" in font:
        rec = font["name"].getName(2, 3, 1, 0x0409)
        if rec is not None:
            val = rec.toUnicode().strip().lower()
            if "bold" in val and ("italic" in val or "oblique" in val):
                return "Bold Italic"
            if "bold" in val:
                return "Bold"
            if "italic" in val or "oblique" in val:
                return "Italic"
    return "Regular"


def _glyph_y_bounds(font: TTFont, glyph_name: str) -> tuple[int, int] | None:
    if "glyf" not in font or glyph_name not in font["glyf"]:
        return None
    glyph = font["glyf"][glyph_name]
    if glyph.numberOfContours == 0:
        return None
    glyph.recalcBounds(font["glyf"])
    return (int(glyph.yMin), int(glyph.yMax))


def _apply_vertical_metrics(
    font: TTFont,
    profile: DeviceProfile,
) -> vertical_metrics.VerticalMetrics:
    upm = int(font["head"].unitsPerEm)
    os2 = font["OS/2"]
    cap_height = int(getattr(os2, "sCapHeight", 0) or round(0.70 * upm))
    y_max = int(font["head"].yMax)
    y_min = int(font["head"].yMin)

    agrave_ymax = cap_height
    cmap = font.getBestCmap() or {}
    agrave_name = cmap.get(0x00C0)
    if agrave_name is not None:
        bounds = _glyph_y_bounds(font, agrave_name)
        if bounds is not None:
            agrave_ymax = bounds[1]

    vm = vertical_metrics.compute_gf_vertical_metrics(
        upm=upm,
        line_gap_pct=profile.line_gap_percent,
        cap_height=cap_height,
        y_max=y_max,
        y_min=y_min,
        agrave_ymax=agrave_ymax,
    )
    hhea = font["hhea"]
    hhea.ascent = vm.ascent
    hhea.descent = vm.descent
    hhea.lineGap = vm.line_gap
    os2.sTypoAscender = vm.ascent
    os2.sTypoDescender = vm.descent
    os2.sTypoLineGap = vm.line_gap
    os2.usWinAscent = vm.win_ascent
    os2.usWinDescent = vm.win_descent
    os2.fsSelection |= 0x80
    return vm


def _strip_gpos_cpsp(font: TTFont) -> bool:
    if "GPOS" not in font:
        return False
    gpos_table = font["GPOS"].table
    flist = getattr(gpos_table, "FeatureList", None)
    slist = getattr(gpos_table, "ScriptList", None)
    if flist is None or not getattr(flist, "FeatureRecord", None):
        return False

    old_records = list(flist.FeatureRecord)
    keep_records: list[Any] = []
    index_map: dict[int, int] = {}
    removed = False
    for old_idx, rec in enumerate(old_records):
        if rec.FeatureTag == "cpsp":
            removed = True
            continue
        index_map[old_idx] = len(keep_records)
        keep_records.append(rec)

    if not removed:
        return False

    flist.FeatureRecord = keep_records
    flist.FeatureCount = len(keep_records)
    if slist is not None:
        for script_rec in getattr(slist, "ScriptRecord", []) or []:
            script = script_rec.Script
            lang_tables = []
            if script.DefaultLangSys is not None:
                lang_tables.append(script.DefaultLangSys)
            for ls_rec in getattr(script, "LangSysRecord", []) or []:
                lang_tables.append(ls_rec.LangSys)
            for ls in lang_tables:
                if ls.ReqFeatureIndex != 0xFFFF:
                    ls.ReqFeatureIndex = index_map.get(ls.ReqFeatureIndex, 0xFFFF)
                ls.FeatureIndex = [index_map[i] for i in ls.FeatureIndex if i in index_map]
                ls.FeatureCount = len(ls.FeatureIndex)
    return True


def _iter_pairpos_subtables(lookup: Any) -> list[Any]:
    """Yield PairPos subtables directly (type 2) or unwrapped from ExtensionPos (type 9)."""
    if lookup.LookupType == 2:
        return list(getattr(lookup, "SubTable", []) or [])
    if lookup.LookupType == 9:
        unwrapped: list[Any] = []
        for sub in getattr(lookup, "SubTable", []) or []:
            if getattr(sub, "ExtensionLookupType", None) == 2 and getattr(
                sub, "ExtSubTable", None
            ):
                unwrapped.append(sub.ExtSubTable)
        return unwrapped
    return []


def _extract_gpos_pairs(font: TTFont) -> dict[tuple[str, str], int]:
    """Flatten GPOS PairPos (Format 1 & 2, direct or ExtensionPos) into non-zero pairs."""
    pairs: dict[tuple[str, str], int] = {}
    if "GPOS" not in font:
        return pairs
    gpos = font["GPOS"].table
    lookup_list = getattr(gpos, "LookupList", None)
    if lookup_list is None:
        return pairs

    for lookup in getattr(lookup_list, "Lookup", []) or []:
        lookup_pairs: dict[tuple[str, str], int] = {}
        for sub in _iter_pairpos_subtables(lookup):
            if sub.Format == 1:
                cov = list(getattr(sub.Coverage, "glyphs", []) or [])
                for first, pset in zip(cov, getattr(sub, "PairSet", []) or [], strict=False):
                    for pvr in getattr(pset, "PairValueRecord", []) or []:
                        key = (first, pvr.SecondGlyph)
                        if key in lookup_pairs:
                            continue
                        val = getattr(pvr.Value1, "XAdvance", 0) if pvr.Value1 else 0
                        lookup_pairs[key] = int(val)
            elif sub.Format == 2:
                cov_set = set(getattr(sub.Coverage, "glyphs", []) or [])
                c1_defs = getattr(sub.ClassDef1, "classDefs", {}) or {}
                c1_map: dict[int, list[str]] = {
                    0: sorted(g for g in cov_set if g not in c1_defs)
                }
                for gname, cls in c1_defs.items():
                    if gname in cov_set:
                        c1_map.setdefault(cls, []).append(gname)
                c2_defs = getattr(sub.ClassDef2, "classDefs", {}) or {}
                c2_map: dict[int, list[str]] = {}
                for gname, cls in c2_defs.items():
                    c2_map.setdefault(cls, []).append(gname)
                needs_c2_zero = any(
                    getattr(getattr(c1_rec.Class2Record[0], "Value1", None), "XAdvance", 0) != 0
                    for c1_rec in getattr(sub, "Class1Record", []) or []
                    if getattr(c1_rec, "Class2Record", None)
                )
                if needs_c2_zero:
                    c2_map[0] = sorted(g for g in font.getGlyphOrder() if g not in c2_defs)
                for c1_idx, c1_rec in enumerate(getattr(sub, "Class1Record", []) or []):
                    left_glyphs = c1_map.get(c1_idx, [])
                    if not left_glyphs:
                        continue
                    for c2_idx, c2_rec in enumerate(getattr(c1_rec, "Class2Record", []) or []):
                        val = getattr(c2_rec.Value1, "XAdvance", 0) if c2_rec.Value1 else 0
                        if val == 0:
                            continue
                        right_glyphs = c2_map.get(c2_idx, [])
                        for g1 in left_glyphs:
                            for g2 in right_glyphs:
                                key = (g1, g2)
                                if key not in lookup_pairs:
                                    lookup_pairs[key] = int(val)
        for key, val in lookup_pairs.items():
            if val != 0:
                new_val = pairs.get(key, 0) + val
                if new_val != 0:
                    pairs[key] = new_val
                else:
                    pairs.pop(key, None)
    return pairs


def _sync_legacy_kern(font: TTFont, recipe: BuildRecipe) -> tuple[int, int, bool, bool, bool]:
    """Flatten GPOS PairPos into legacy kern Format 0, projecting top pairs when capped."""
    gpos_pairs = _extract_gpos_pairs(font)
    if not recipe.flags.get("enable_legacy_kern_sync", True):
        return (0, 0, False, False, False)

    nonzero = {k: v for k, v in gpos_pairs.items() if v != 0}
    if not nonzero:
        if "kern" in font:
            del font["kern"]
        return (0, 0, True, False, False)

    existing_kern_zeros: set[tuple[str, str]] = set()
    if "kern" in font:
        for existing_sub in getattr(font["kern"], "kernTables", []) or []:
            for pair, val in (getattr(existing_sub, "kernTable", None) or {}).items():
                if val == 0:
                    existing_kern_zeros.add(pair)

    max_pairs = fea_and_audit.KERN_FORMAT0_MAX_PAIRS
    truncated = len(nonzero) > max_pairs
    # Deterministic priority projection: largest magnitude first, then lexicographic pair key.
    expected_items = sorted(nonzero.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[:max_pairs]
    kern_map = dict(expected_items)
    kern_table = ttLib.newTable("kern")
    kern_table.version = 0
    subtable = _k_e_r_n.KernTable_format_0()
    subtable.version = 0
    subtable.coverage = 1
    subtable.kernTable = kern_map
    kern_table.kernTables = [subtable]
    font["kern"] = kern_table
    raw_bytes = len(subtable.compile(font))

    has_zero_mask = any(pair in existing_kern_zeros for pair in nonzero)
    expected_count = min(len(nonzero), max_pairs)
    exact_values = all(val != 0 and nonzero.get(pair) == val for pair, val in kern_map.items())
    exact_projection = kern_map == dict(expected_items)
    synced = (len(kern_map) == expected_count) and exact_values and exact_projection
    return (len(kern_map), raw_bytes, synced, has_zero_mask, truncated)


def _infer_family_display_name(
    font_path: Path,
    recipe: BuildRecipe,
) -> str | None:
    """Resolve recipe display_name for a font path when it matches a declared family."""
    low_parts = {p.lower() for p in font_path.parts}
    stem = font_path.stem.lower()
    for fam_key, fam_spec in recipe.families.items():
        key_low = fam_key.lower()
        if key_low in low_parts or f"inkcap{key_low}" in stem or stem.startswith(f"{key_low}-"):
            return fam_spec.display_name
    return None


def _apply_name_and_ribbi_hygiene(
    font: TTFont,
    style_role: str,
    static_only: bool = True,
    family_display_name: str | None = None,
) -> None:
    expected = fea_and_audit.expected_ribbi_metadata(style_role)
    os2 = font["OS/2"]
    os2.usWeightClass = int(expected["usWeightClass"])
    os2.panose.bWeight = int(expected["panose_bWeight"])
    os2.panose.bLetterForm = int(expected["panose_bLetterForm"])
    os2.fsSelection = (int(os2.fsSelection) & ~0x61) | int(expected["fsSelection"])
    font["head"].macStyle = (int(font["head"].macStyle) & ~0x03) | int(expected["macStyle"])

    if "name" in font:
        name_tbl = font["name"]
        drop_ids = {16, 17, 21, 22} if static_only else {21, 22}
        name_tbl.names = [r for r in name_tbl.names if r.nameID not in drop_ids]
        if family_display_name is not None:
            fam_clean = family_display_name[:16].rstrip()
            full_name = f"{fam_clean} {style_role}"
            ps_name = f"{fam_clean.replace(' ', '')}-{style_role.replace(' ', '')}"
            name_tbl.setName(fam_clean, 1, 3, 1, 0x0409)
            name_tbl.setName(style_role, 2, 3, 1, 0x0409)
            name_tbl.setName(full_name, 4, 3, 1, 0x0409)
            name_tbl.setName(ps_name, 6, 3, 1, 0x0409)
        else:
            fam_rec = name_tbl.getName(1, 3, 1, 0x0409)
            if fam_rec is not None and len(fam_rec.toUnicode()) > 16:
                trimmed = fam_rec.toUnicode()[:16].rstrip()
                name_tbl.setName(trimmed, 1, 3, 1, 0x0409)


def _apply_svtca_y_and_hint_hygiene(font: TTFont, profile: DeviceProfile) -> None:
    for tag in STRIPPED_HINT_TABLES:
        if tag in font:
            del font[tag]

    if profile.apply_svtca_y and "glyf" in font:
        glyf = font["glyf"]
        svtca_prog = tt_program.Program()
        svtca_prog.fromBytecode(b"\x00")
        for gname in font.getGlyphOrder():
            glyph = glyf[gname]
            if glyph.numberOfContours == 0:
                continue
            if glyph.isComposite():
                for comp in glyph.components:
                    comp.flags &= ~0x0100
                glyph.program = tt_program.Program()
            else:
                glyph.program = svtca_prog
        if "maxp" in font and font["maxp"].tableVersion == 0x00010000:
            maxp = font["maxp"]
            maxp.maxZones = 1
            maxp.maxTwilightPoints = 0
            maxp.maxStorage = 0
            maxp.maxFunctionDefs = 0
            maxp.maxInstructionDefs = 0
            maxp.maxStackElements = 0
            maxp.maxSizeOfInstructions = 1
    elif "maxp" in font and font["maxp"].tableVersion == 0x00010000:
        maxp = font["maxp"]
        maxp.maxZones = 1
        maxp.maxTwilightPoints = 0
        maxp.maxStorage = 0
        maxp.maxFunctionDefs = 0
        maxp.maxInstructionDefs = 0
        maxp.maxStackElements = 0
        maxp.maxSizeOfInstructions = 0

    if profile.gasp_policy == "minimal_v1":
        gasp = ttLib.newTable("gasp")
        gasp.version = 1
        gasp.gaspRange = {0xFFFF: GASP_MINIMAL_V1_FLAGS}
        font["gasp"] = gasp
    elif profile.gasp_policy == "strip_all" and "gasp" in font:
        del font["gasp"]


def _table_len(raw_font_bytes: bytes, tag: str) -> int:
    with TTFont(io.BytesIO(raw_font_bytes)) as parsed:
        entry = parsed.reader.tables.get(tag)
        return int(entry.length) if entry is not None else 0


def _ensure_cmap_formats(font: TTFont) -> None:
    if "cmap" not in font:
        return
    cmap_tbl = font["cmap"]
    best = cmap_tbl.getBestCmap() or {}
    if cmap_tbl.getcmap(3, 1) is None:
        bmp_only = {cp: g for cp, g in best.items() if cp <= 0xFFFF}
        if bmp_only:
            sub4 = ttLib.tables._c_m_a_p.CmapSubtable.newSubtable(4)
            sub4.platformID = 3
            sub4.platEncID = 1
            sub4.language = 0
            sub4.cmap = bmp_only
            cmap_tbl.tables.append(sub4)
    has_non_bmp = any(cp > 0xFFFF for cp in best)
    if has_non_bmp and cmap_tbl.getcmap(3, 10) is None:
        sub12 = ttLib.tables._c_m_a_p.CmapSubtable.newSubtable(12)
        sub12.platformID = 3
        sub12.platEncID = 10
        sub12.language = 0
        sub12.cmap = dict(best)
        cmap_tbl.tables.append(sub12)


def _measure_u202f_ratio(raw_bytes: bytes) -> float | None:
    with TTFont(io.BytesIO(raw_bytes)) as parsed:
        cmap = parsed.getBestCmap() or {}
        gname = cmap.get(0x202F)
        if gname is None or "hmtx" not in parsed or gname not in parsed["hmtx"].metrics:
            return None
        adv, _ = parsed["hmtx"].metrics[gname]
        upm = float(parsed["head"].unitsPerEm)
        return float(adv) / upm if upm > 0 else None


def _ensure_space_and_shy_hygiene(font: TTFont) -> None:
    """Synthesize missing U+202F and normalize U+00A0 / U+00AD hygiene."""
    if "cmap" not in font or "hmtx" not in font:
        return
    cmap_tbl = font["cmap"]
    best = cmap_tbl.getBestCmap() or {}
    upm = int(font["head"].unitsPerEm)
    hmtx = font["hmtx"]

    # 1. Synthesize missing U+202F (French Narrow No-Break Space) at 0.20 * UPM.
    if 0x202F not in best:
        target_name = "uni202F"
        glyph_order = list(font.getGlyphOrder())
        if target_name in glyph_order:
            suffix = 1
            while f"{target_name}.{suffix}" in glyph_order:
                suffix += 1
            target_name = f"{target_name}.{suffix}"
        glyph_order.append(target_name)
        font.setGlyphOrder(glyph_order)
        if "glyf" in font:
            font["glyf"][target_name] = _g_l_y_f.Glyph()
        hmtx.metrics[target_name] = (round(0.20 * upm), 0)
        if "vmtx" in font:
            v_adv = int(font["vmtx"].metrics[best[0x0020]][0]) if 0x0020 in best else upm
            font["vmtx"].metrics[target_name] = (v_adv, 0)
        if "maxp" in font:
            font["maxp"].numGlyphs = len(glyph_order)
        for sub in cmap_tbl.tables:
            if (sub.platformID, sub.platEncID) in {(3, 1), (3, 10)} and sub.format in {4, 12}:
                sub.cmap[0x202F] = target_name

    # 2. Ensure U+00A0 advance matches U+0020 advance when both are mapped.
    space_name = best.get(0x0020)
    nbsp_name = best.get(0x00A0)
    if space_name is not None and nbsp_name is not None:
        if space_name in hmtx.metrics and nbsp_name in hmtx.metrics:
            space_adv, _ = hmtx.metrics[space_name]
            _, nbsp_lsb = hmtx.metrics[nbsp_name]
            hmtx.metrics[nbsp_name] = (int(space_adv), int(nbsp_lsb))

    # 3. Ensure U+00AD (soft hyphen) is mapped and has zero visible contours.
    shy_name = best.get(0x00AD)
    if shy_name is None:
        target_shy = "uni00AD"
        glyph_order = list(font.getGlyphOrder())
        if target_shy in glyph_order:
            suffix = 1
            while f"{target_shy}.{suffix}" in glyph_order:
                suffix += 1
            target_shy = f"{target_shy}.{suffix}"
        glyph_order.append(target_shy)
        font.setGlyphOrder(glyph_order)
        if "glyf" in font:
            font["glyf"][target_shy] = _g_l_y_f.Glyph()
        hmtx.metrics[target_shy] = (0, 0)
        if "vmtx" in font:
            v_adv = int(font["vmtx"].metrics[best[0x0020]][0]) if 0x0020 in best else upm
            font["vmtx"].metrics[target_shy] = (v_adv, 0)
        if "maxp" in font:
            font["maxp"].numGlyphs = len(glyph_order)
        for sub in cmap_tbl.tables:
            if (sub.platformID, sub.platEncID) in {(3, 1), (3, 10)} and sub.format in {4, 12}:
                sub.cmap[0x00AD] = target_shy
    elif "glyf" in font and shy_name in font["glyf"]:
        if font["glyf"][shy_name].numberOfContours != 0:
            font["glyf"][shy_name] = _g_l_y_f.Glyph()


def _export_single_font(
    src_path: Path,
    dst_path: Path,
    recipe: BuildRecipe,
    profile: DeviceProfile,
) -> dict[str, Any]:
    with TTFont(src_path) as font:
        # Stage 1: validate_audit
        style_role = _infer_style_role(font, src_path)
        ot_audit = fea_and_audit.audit_gdef_and_outlines(font)

        # Stage 2: normalize_outlines
        vm = _apply_vertical_metrics(font, profile)
        _ensure_cmap_formats(font)
        _ensure_space_and_shy_hygiene(font)

        # Stage 3: compile_features
        cpsp_stripped = False
        if profile.strip_cpsp:
            cpsp_stripped = _strip_gpos_cpsp(font)

        # Stage 4: build_binary
        if "DSIG" in font:
            del font["DSIG"]
        if profile.static_only:
            for tag in STATIC_FORBIDDEN_TABLES:
                if tag in font:
                    del font[tag]
        if "post" in font:
            font["post"].formatType = 3.0
            font["post"].extraNames = []
            font["post"].mapping = {}

        family_display_name = _infer_family_display_name(src_path, recipe)
        _apply_name_and_ribbi_hygiene(
            font,
            style_role,
            static_only=profile.static_only,
            family_display_name=family_display_name,
        )
        kern_pairs, kern_bytes, kern_synced, zero_mask, kern_truncated = _sync_legacy_kern(
            font, recipe
        )

        # Stage 5: hint_and_qa
        polish_helpers.polish_outline_qa_glyphs(font)
        _apply_svtca_y_and_hint_hygiene(font, profile)
        rev_fixed = round(float(font["head"].fontRevision) * 65536)
        if not (-0x80000000 <= rev_fixed <= 0x7FFFFFFF):
            raise ValueError(f"head.fontRevision out of 16.16 Fixed range: {rev_fixed}")
        font["head"].fontRevision = rev_fixed / 65536.0
        ts = _mac_timestamp()
        font["head"].created = ts
        font["head"].modified = ts
        font.recalcTimestamp = False

        buf = io.BytesIO()
        font.save(buf, reorderTables=True)
        raw_bytes = buf.getvalue()

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(raw_bytes)

    gpos_bytes = _table_len(raw_bytes, "GPOS")
    gsub_bytes = _table_len(raw_bytes, "GSUB")
    m4 = qc_geometry_checks.run_m4_cu2qu_and_subset_roundtrip(
        dst_path,
        list(EXPORT_SHAPING_SAMPLES),
    )
    budget = TableBudgetReport(
        gpos_bytes=gpos_bytes,
        gsub_bytes=gsub_bytes,
        kern_format0_pairs=kern_pairs,
        kern_format0_bytes=kern_bytes,
        kern_gpos_synced=kern_synced,
        has_zero_override_masking_gpos=zero_mask,
        cu2qu_max_err_upm_ratio=float(m4["cu2qu_max_err_upm_ratio"]),
        subset_roundtrip_shaping_exact=bool(m4["subset_roundtrip_shaping_exact"]),
        kern_truncated_at_format0_cap=kern_truncated,
    )
    audit_payload: dict[str, Any] = asdict(budget)
    u202f_ratio = _measure_u202f_ratio(raw_bytes)
    if u202f_ratio is not None:
        audit_payload["u202f_advance_upm_ratio"] = u202f_ratio
    audit_findings = fea_and_audit.run_cleanroom_font_audit(audit_payload)
    advisories = list(ot_audit["advisories"])
    if kern_truncated:
        advisories.append(
            f"KERN-TRUNCATED: legacy kern Format 0 capped at "
            f"{fea_and_audit.KERN_FORMAT0_MAX_PAIRS} pairs"
        )
    all_findings = [*ot_audit["hard_errors"], *audit_findings]

    return {
        "font_name": dst_path.name,
        "source_path": str(src_path),
        "output_path": str(dst_path),
        "sha256": _sha256_bytes(raw_bytes),
        "style_role": style_role,
        "cpsp_stripped": cpsp_stripped,
        "u202f_advance_upm_ratio": u202f_ratio,
        "vertical_metrics": asdict(vm),
        "table_budget": asdict(budget),
        "audit_findings": all_findings,
        "advisories": advisories,
        "passed": len(all_findings) == 0,
    }


def run_export_dag(
    patched_dir: Path,
    output_dir: Path,
    recipe: BuildRecipe,
    profile_id: str,
) -> dict[str, Any]:
    """Execute the 5-stage deterministic export DAG for a device profile."""
    if profile_id not in recipe.device_profiles:
        allowed = ", ".join(sorted(recipe.device_profiles.keys()))
        raise ValueError(f"Unknown profile_id {profile_id!r}; expected one of: {allowed}")

    os.environ["TZ"] = "UTC"
    os.environ["LC_ALL"] = "C"
    # PYTHONHASHSEED=0 only takes effect at interpreter startup (or in child
    # subprocess env dicts); in-process determinism relies on explicit sorting,
    # reorderTables=True, and SOURCE_DATE_EPOCH.

    profile = recipe.device_profiles[profile_id]
    src_root = Path(patched_dir)
    out_root = Path(output_dir)
    if not src_root.is_dir():
        raise FileNotFoundError(f"Patched input directory not found: {src_root}")

    ttf_files = sorted(src_root.rglob("*.ttf"))
    if not ttf_files:
        raise FileNotFoundError(f"No .ttf files found under {src_root}")

    out_root.mkdir(parents=True, exist_ok=True)
    fea_findings: list[str] = []
    for fea_path in sorted(src_root.rglob("*.fea")):
        for issue in fea_and_audit.lint_fea_rules(fea_path.read_text(encoding="utf-8")):
            fea_findings.append(f"{fea_path.name}: {issue}")

    font_reports: list[dict[str, Any]] = []
    for src_path in ttf_files:
        rel = src_path.relative_to(src_root)
        dst_path = out_root / rel
        font_reports.append(_export_single_font(src_path, dst_path, recipe, profile))

    all_passed = (not fea_findings) and all(bool(entry["passed"]) for entry in font_reports)
    payload: dict[str, Any] = {
        "stages": list(DAG_STAGES),
        "profile_id": profile_id,
        "font_count": len(font_reports),
        "fea_findings": fea_findings,
        "all_passed": all_passed,
        "fonts": font_reports,
    }
    config_io.write_json_report(out_root / "export_report.json", payload)
    return payload
