"""Little-endian .cpfont v4 packer and decoder with bounds guards and style-matched fallbacks."""

from __future__ import annotations

import importlib
import math
import struct
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

from inkcap import ppem_calibrator


def _load_freetype() -> Any:
    return importlib.import_module("freetype")

REQUIRED_STYLES: tuple[str, ...] = ("Regular", "Bold", "Italic", "BoldItalic")
MAX_INTERVALS_PER_STYLE = 4096
MAX_KERN_ENTRIES = 4096
MAX_KERN_CLASSES = 255
MAX_LIGATURES = 255
MAX_BMP_CODEPOINT = 0xFFFF
MAX_LIGATURE_ADVANCE_DRIFT_FP4 = 8  # 0.5 px max drift (CrossPoint Trap 2)
COLLISION_CHECK_PAIRS: tuple[str, ...] = ("rn", "vv", "cl", "ri", "¿j")

# Standard Latin ligature sequence -> Unicode Presentation Form codepoint
STANDARD_LIGATURE_MAP: dict[tuple[int, ...], int] = {
    (ord("f"), ord("f")): 0xFB00,
    (ord("f"), ord("i")): 0xFB01,
    (ord("f"), ord("l")): 0xFB02,
    (ord("f"), ord("f"), ord("i")): 0xFB03,
    (ord("f"), ord("f"), ord("l")): 0xFB04,
    (0x017F, ord("t")): 0xFB05,
    (ord("s"), ord("t")): 0xFB06,
}

BS_P2_3_ALLOWLIST: tuple[int, ...] = (
    0x00A0,  # NBSP
    0x00AD,  # Soft hyphen (always invisible zero-ink)
    0x2009,  # Thin space
    0x202F,  # Narrow NBSP
    0x1E9E,  # Latin Capital Letter Sharp S
    0x2013,  # En dash
    0x2014,  # Em dash
    0x2015,  # Horizontal bar
    0x00AB,  # Left double angle quotation mark
    0x00BB,  # Right double angle quotation mark
    0x2018,  # Left single quotation mark
    0x2019,  # Right single quotation mark
    0x201C,  # Left double quotation mark
    0x201D,  # Right double quotation mark
    0x2026,  # Horizontal ellipsis
)
REQUIRED_FALLBACK_CPS: tuple[int, ...] = (0x0259, 0x0416)  # IPA schwa, Cyrillic Zhe

# Little-endian binary structs (SCH-CPFONT-V4)
HDR_STRUCT = struct.Struct("<8sHHB19x")
TOC_STRUCT = struct.Struct("<B3xIIBhhHHBBBII")
INTERVAL_STRUCT = struct.Struct("<III")
GLYPH_STRUCT = struct.Struct("<BBHhhH2xI")
KERN_ENTRY_STRUCT = struct.Struct("<HB")
LIG_STRUCT = struct.Struct("<II")
CPSH_HDR_STRUCT = struct.Struct("<4sHHIII")

HDR_SIZE = 32
TOC_SIZE = 32
MAGIC_BYTES = b"CPFONT\x00\x00"
CPFONT_VERSION = 4
CPFONT_FLAGS_2BIT = 1
CPSH_MAGIC = b"CPSH"
CPSH_VERSION = 2


def _normalize_style_map(mapping: dict[str, Path], label: str) -> dict[str, Path]:
    if not mapping:
        raise ValueError(f"{label} must be non-empty")
    normalized: dict[str, Path] = {}
    aliases = {
        "regular": "Regular",
        "bold": "Bold",
        "italic": "Italic",
        "bolditalic": "BoldItalic",
        "bold italic": "BoldItalic",
        "bold_italic": "BoldItalic",
    }
    for raw_key, raw_path in mapping.items():
        canon = aliases.get(raw_key.strip().lower(), raw_key.strip())
        normalized[canon] = Path(raw_path)

    missing = [s for s in REQUIRED_STYLES if s not in normalized]
    if missing:
        raise ValueError(
            f"{label} is missing required style-matched face(s): {missing}"
        )
    for style in REQUIRED_STYLES:
        if not normalized[style].is_file():
            raise FileNotFoundError(f"{label} file for {style} not found: {normalized[style]}")
    return {s: normalized[s] for s in REQUIRED_STYLES}


def _assert_int16(val: int, field: str) -> int:
    ival = int(val)
    if ival < -32768 or ival > 32767:
        raise ValueError(f"{field} out of int16 bounds: {ival}")
    return ival


def _assert_uint8(val: int, field: str) -> int:
    ival = int(val)
    if ival < 0 or ival > 255:
        raise ValueError(f"{field} out of uint8 bounds: {ival}")
    return ival


def _assert_uint16(val: int, field: str) -> int:
    ival = int(val)
    if ival < 0 or ival > 65535:
        raise ValueError(f"{field} out of uint16 bounds: {ival}")
    return ival


def _pack_2bit_msb(levels: list[list[int]]) -> bytes:
    """Pack a 2-bit level grid row-major MSB-first with zero padding."""
    if not levels or not levels[0]:
        return b""
    flat: list[int] = []
    for row in levels:
        for lv in row:
            flat.append(max(0, min(3, int(lv))))
    out = bytearray()
    for idx in range(0, len(flat), 4):
        chunk = flat[idx : idx + 4]
        byte = 0
        for slot, lv in enumerate(chunk):
            byte |= (lv & 0x3) << (6 - 2 * slot)
        out.append(byte)
    return bytes(out)


def _levels_from_bitmap(slot: Any) -> tuple[list[list[int]], int, int, int]:
    bm = slot.bitmap
    adv_16_16 = int(slot.linearHoriAdvance)
    if adv_16_16 <= 0:
        adv_16_16 = int(slot.advance.x) << 10
    adv_fp4 = (adv_16_16 + 2048) >> 12

    if bm.rows <= 0 or bm.width <= 0:
        return ([], 0, 0, adv_fp4)

    buf = bm.buffer
    pitch = abs(int(bm.pitch))
    levels: list[list[int]] = []
    for y in range(int(bm.rows)):
        row_start = y * pitch
        levels.append(
            [
                ppem_calibrator.quantize_alpha_to_2bit(int(buf[row_start + x]))
                for x in range(int(bm.width))
            ]
        )
    return (levels, int(slot.bitmap_left), int(slot.bitmap_top), adv_fp4)


def _render_char_levels(face: Any, ch: str) -> tuple[list[list[int]], int, int, int]:
    """Render a glyph via FreeType autohint and return (2bit_levels, left, top, adv_fp4)."""
    ft = _load_freetype()
    load_flags = int(ft.FT_LOAD_RENDER | ft.FT_LOAD_FORCE_AUTOHINT)
    face.load_char(ch, load_flags)
    return _levels_from_bitmap(face.glyph)


def _render_glyph_id_levels(face: Any, glyph_id: int) -> tuple[list[list[int]], int, int, int]:
    """Render a glyph by glyph index via FreeType autohint."""
    ft = _load_freetype()
    load_flags = int(ft.FT_LOAD_RENDER | ft.FT_LOAD_FORCE_AUTOHINT)
    face.load_glyph(int(glyph_id), load_flags)
    return _levels_from_bitmap(face.glyph)


def _score_ppem_for_regular(regular_ttf: Path, pt_sizes: list[int]) -> dict[int, int]:
    """Calibrate the monotonic whole-pixel ppem ladder on the Regular face."""
    ft = _load_freetype()
    face = ft.Face(str(regular_ttf))
    scores_by_pt: dict[int, dict[int, float]] = {}

    for pt in sorted(pt_sizes):
        nom = ppem_calibrator.nominal_ppem(pt)
        pt_scores: dict[int, float] = {}
        lo = max(6, nom - ppem_calibrator.SUGGEST_TOL_PPEM)
        hi = nom + ppem_calibrator.SUGGEST_TOL_PPEM
        for ppem in range(lo, hi + 1):
            face.set_pixel_sizes(0, ppem)
            covs: list[float] = []
            gray_fracs: list[float] = []
            stem_ws: list[float] = []
            for ch in ppem_calibrator.STEM_SAMPLE_CHARS:
                if face.get_char_index(ch) == 0:
                    continue
                levels, _l, _t, _a = _render_char_levels(face, ch)
                if not levels:
                    continue
                cov_med, gray_frac = ppem_calibrator.measure_stem_metrics(levels)
                if cov_med > 0.0:
                    covs.append(cov_med)
                    gray_fracs.append(gray_frac)
                    if ch in ppem_calibrator.UNEVEN_SAMPLE_CHARS:
                        stem_ws.append(cov_med)

            if not covs:
                pt_scores[ppem] = ppem_calibrator.compute_sharpness_score(0.0, 0.0, ppem, nom)
                continue

            covs.sort()
            med_cov = covs[len(covs) // 2]
            avg_gray = sum(gray_fracs) / float(len(gray_fracs))
            target = max(2, min(4, round(med_cov)))
            base = (abs(med_cov - target) + 1.5 * avg_gray) * 30.0

            if stem_ws:
                stem_ws_sorted = sorted(stem_ws)
                med_w = stem_ws_sorted[len(stem_ws_sorted) // 2]
                uneven = sum(abs(w - med_w) for w in stem_ws)
            else:
                uneven = 0.0
            pt_scores[ppem] = ppem_calibrator.compute_sharpness_score(base, uneven, ppem, nom)
        scores_by_pt[pt] = pt_scores

    return ppem_calibrator.suggest_monotonic_ppem_ladder(sorted(pt_sizes), scores_by_pt)


def _merge_intervals(codepoints: list[int]) -> list[tuple[int, int, int]]:
    """Merge sorted BMP codepoints into contiguous (startCP, endCP, firstGlyphIndex) ranges."""
    if not codepoints:
        return []
    intervals: list[tuple[int, int, int]] = []
    start = codepoints[0]
    end = codepoints[0]
    first_idx = 0
    for idx in range(1, len(codepoints)):
        cp = codepoints[idx]
        if cp == end + 1:
            end = cp
        else:
            intervals.append((start, end, first_idx))
            start = cp
            end = cp
            first_idx = idx
    intervals.append((start, end, first_idx))
    return intervals


def _collect_target_codepoints(
    primary_cmap: dict[int, str],
    fallback_cmap: dict[int, str],
) -> list[int]:
    """Build deterministic sorted BMP codepoint list obeying MAX_INTERVALS_PER_STYLE."""
    priority: set[int] = set()
    for cp in BS_P2_3_ALLOWLIST:
        priority.add(cp)
    for cp in REQUIRED_FALLBACK_CPS:
        if cp in primary_cmap or cp in fallback_cmap:
            priority.add(cp)
    for cp in range(0x20, 0x7F):
        if cp in primary_cmap or cp in fallback_cmap:
            priority.add(cp)

    primary_bmp = {cp for cp in primary_cmap if 0 < cp <= MAX_BMP_CODEPOINT}
    # Merge primary + priority + small IPA/Cyrillic fallback slice if present
    combined = set(primary_bmp) | priority
    for cp in fallback_cmap:
        if (0x0250 <= cp <= 0x02AF or 0x0400 <= cp <= 0x04FF) and 0 < cp <= MAX_BMP_CODEPOINT:
            combined.add(cp)

    ordered = sorted(combined)
    intervals = _merge_intervals(ordered)
    if len(intervals) <= MAX_INTERVALS_PER_STYLE:
        return ordered

    # Trim non-priority codepoints if an unusually sparse font exceeds 4096 intervals
    kept = sorted(primary_bmp | priority)
    kept_intervals = _merge_intervals(kept)
    if len(kept_intervals) > MAX_INTERVALS_PER_STYLE:
        kept = sorted(priority)
    return kept


find_min_separation_kern_fp4 = ppem_calibrator.find_min_separation_kern_fp4


def _collect_base_kern_pairs(
    ttfont: TTFont,
    included_cps: set[int],
    ppem: int,
) -> dict[tuple[int, int], int]:
    """Extract format-0 TTF kern pairs scaled to clamped signed int8 4.4 fp4."""
    pair_fp4: dict[tuple[int, int], int] = {}
    if "kern" not in ttfont:
        return pair_fp4
    scale = (float(ppem) / float(ttfont["head"].unitsPerEm)) * 16.0
    gname_to_cp: dict[str, int] = {}
    for cp, gname in sorted((ttfont.getBestCmap() or {}).items()):
        if cp in included_cps and cp <= MAX_BMP_CODEPOINT:
            gname_to_cp.setdefault(gname, cp)
    for subtable in ttfont["kern"].kernTables:
        if getattr(subtable, "format", None) != 0:
            continue
        for (lg, rg), du in subtable.kernTable.items():
            lcp, rcp = gname_to_cp.get(lg), gname_to_cp.get(rg)
            if lcp is None or rcp is None:
                continue
            kval = max(-128, min(127, int(round(float(du) * scale))))
            if kval != 0:
                pair_fp4[(lcp, rcp)] = kval
    return pair_fp4


def _extract_kern_tables(
    ttfont: TTFont,
    included_cps: set[int],
    ppem: int,
    extra_pair_fp4: dict[tuple[int, int], int] | None = None,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], int, int, bytes]:
    """Extract sorted 3B kern L/R tables and dense signed int8 4.4 fp4 kern matrix."""
    pair_fp4 = _collect_base_kern_pairs(ttfont, included_cps, ppem)
    if extra_pair_fp4:
        for pair_key, kval in extra_pair_fp4.items():
            clamped = max(-128, min(127, int(kval)))
            if clamped != 0:
                pair_fp4[pair_key] = clamped
            else:
                pair_fp4.pop(pair_key, None)

    if not pair_fp4:
        return ([], [], 0, 0, b"")

    left_cps = sorted({lcp for lcp, _ in pair_fp4})
    right_cps = sorted({rcp for _, rcp in pair_fp4})

    # Deduplicate identical left/right class vectors; fail loudly if > 255 classes (no silent drops)
    left_sig_to_cls: dict[tuple[int, ...], int] = {}
    kern_l: list[tuple[int, int]] = []
    cls_to_left_row: dict[int, tuple[int, ...]] = {}
    for lcp in left_cps:
        row = tuple(pair_fp4.get((lcp, rcp), 0) for rcp in right_cps)
        if row not in left_sig_to_cls:
            if len(left_sig_to_cls) >= MAX_KERN_CLASSES:
                raise ValueError(
                    f"Left kern class count exceeds .cpfont v4 uint8 limit ({MAX_KERN_CLASSES}) "
                    f"at ppem={ppem}"
                )
            cid = len(left_sig_to_cls) + 1
            left_sig_to_cls[row] = cid
            cls_to_left_row[cid] = row
        kern_l.append((lcp, left_sig_to_cls[row]))

    right_sig_to_cls: dict[tuple[int, ...], int] = {}
    kern_r: list[tuple[int, int]] = []
    cls_to_right_sample: dict[int, int] = {}
    for r_idx, rcp in enumerate(right_cps):
        col = tuple(cls_to_left_row[cid][r_idx] for cid in range(1, len(cls_to_left_row) + 1))
        if col not in right_sig_to_cls:
            if len(right_sig_to_cls) >= MAX_KERN_CLASSES:
                raise ValueError(
                    f"Right kern class count exceeds .cpfont v4 uint8 limit ({MAX_KERN_CLASSES}) "
                    f"at ppem={ppem}"
                )
            cid = len(right_sig_to_cls) + 1
            right_sig_to_cls[col] = cid
            cls_to_right_sample[cid] = r_idx
        kern_r.append((rcp, right_sig_to_cls[col]))

    if len(kern_l) > MAX_KERN_ENTRIES or len(kern_r) > MAX_KERN_ENTRIES:
        raise ValueError(
            f"Kern entry counts ({len(kern_l)}, {len(kern_r)}) exceed limit {MAX_KERN_ENTRIES}"
        )

    l_cls_count = len(cls_to_left_row)
    r_cls_count = len(cls_to_right_sample)
    matrix_vals: list[int] = []
    for l_cid in range(1, l_cls_count + 1):
        row = cls_to_left_row[l_cid]
        for r_cid in range(1, r_cls_count + 1):
            matrix_vals.append(row[cls_to_right_sample[r_cid]])

    matrix_bytes = struct.pack(f"<{len(matrix_vals)}b", *matrix_vals) if matrix_vals else b""
    kern_l.sort(key=lambda item: item[0])
    kern_r.sort(key=lambda item: item[0])
    return (kern_l, kern_r, l_cls_count, r_cls_count, matrix_bytes)


def _extract_ligatures(
    ttfont: TTFont,
    included_cps: set[int],
) -> tuple[list[tuple[int, int]], dict[int, str]]:
    """Parse real GSUB liga/rlig lookup subtables (Type 4 & 7) and chain standard pairs.

    Returns (sorted_pairs, unencoded_lig_glyphs) where sorted_pairs holds
    (cp1<<16 | cp2, ligCodepoint) capped at MAX_LIGATURES, and unencoded_lig_glyphs
    maps standard ligature codepoints (0xFB00..0xFB06) missing from cmap to glyph names.
    """
    if "GSUB" not in ttfont:
        return ([], {})
    gsub = ttfont["GSUB"].table
    if gsub.FeatureList is None or gsub.LookupList is None:
        return ([], {})

    lookup_indices: list[int] = []
    seen_lookups: set[int] = set()
    for rec in gsub.FeatureList.FeatureRecord:
        if rec.FeatureTag not in ("liga", "rlig") or rec.Feature is None:
            continue
        for li in rec.Feature.LookupListIndex:
            if li not in seen_lookups:
                seen_lookups.add(li)
                lookup_indices.append(int(li))
    if not lookup_indices:
        return ([], {})

    cmap = ttfont.getBestCmap() or {}
    gname_to_cp: dict[str, int] = {}
    for cp, gname in sorted(cmap.items()):
        if 0 < cp <= MAX_BMP_CODEPOINT and gname not in gname_to_cp:
            gname_to_cp[gname] = cp

    pairs: dict[int, int] = {}
    unencoded: dict[int, str] = {}
    resolved_seqs: list[tuple[tuple[int, ...], int]] = []
    lookups = gsub.LookupList.Lookup

    for li in lookup_indices:
        if not (0 <= li < len(lookups)):
            continue
        lookup = lookups[li]
        for subtable in lookup.SubTable:
            sub = subtable.ExtSubTable if lookup.LookupType == 7 else subtable
            if getattr(sub, "LookupType", lookup.LookupType) != 4 and not hasattr(sub, "ligatures"):
                continue
            lig_map = getattr(sub, "ligatures", None)
            if not lig_map:
                continue
            for first_glyph, lig_list in lig_map.items():
                first_cp = gname_to_cp.get(first_glyph)
                if first_cp is None or first_cp not in included_cps:
                    continue
                for lig in lig_list:
                    comp_cps: list[int] = []
                    valid = True
                    for comp_gname in lig.Component:
                        ccp = gname_to_cp.get(comp_gname)
                        if ccp is None or ccp not in included_cps:
                            valid = False
                            break
                        comp_cps.append(ccp)
                    if not valid or not comp_cps:
                        continue
                    seq = (first_cp, *comp_cps)
                    lig_gname = lig.LigGlyph
                    lig_cp = gname_to_cp.get(lig_gname)
                    if lig_cp is None:
                        lig_cp = STANDARD_LIGATURE_MAP.get(seq)
                        if lig_cp is None:
                            continue
                        if lig_cp not in included_cps:
                            unencoded.setdefault(lig_cp, lig_gname)
                    elif lig_cp not in included_cps:
                        continue
                    resolved_seqs.append((seq, lig_cp))

    # Second pass emits 2-glyph and 3-glyph chained pairs independent of subtable order.
    for seq, lig_cp in resolved_seqs:
        if len(seq) == 2:
            packed = ((seq[0] & 0xFFFF) << 16) | (seq[1] & 0xFFFF)
            pairs.setdefault(packed, lig_cp)
        elif len(seq) == 3:
            prefix_cp = STANDARD_LIGATURE_MAP.get(seq[:2])
            if prefix_cp is not None and (prefix_cp in included_cps or prefix_cp in unencoded):
                packed = ((prefix_cp & 0xFFFF) << 16) | (seq[2] & 0xFFFF)
                pairs.setdefault(packed, lig_cp)

    ordered = sorted(pairs.items(), key=lambda item: item[0])[:MAX_LIGATURES]
    return (ordered, unencoded)


def _build_style_blob(
    style_id: int,
    primary_ttf: Path,
    fallback_ttf: Path,
    ppem: int,
    shared_metrics: tuple[int, int, int],
    *,
    enable_ligatures: bool = True,
    enable_kern: bool = True,
) -> tuple[bytes, bytes, bytes]:
    """Build (32B Style TOC stub, style payload bytes, CPSH v2 section bytes)."""
    advance_y, ascender, descender = shared_metrics

    with TTFont(primary_ttf) as primary_font, TTFont(fallback_ttf) as fallback_font:
        primary_cmap = primary_font.getBestCmap() or {}
        fallback_cmap = fallback_font.getBestCmap() or {}
        codepoints = _collect_target_codepoints(primary_cmap, fallback_cmap)
        base_included = set(codepoints)

        ligatures: list[tuple[int, int]] = []
        unencoded_lig_glyphs: dict[int, str] = {}
        if enable_ligatures:
            ligatures, unencoded_lig_glyphs = _extract_ligatures(primary_font, base_included)
            if unencoded_lig_glyphs:
                candidate_cps = sorted(base_included | set(unencoded_lig_glyphs.keys()))
                if len(_merge_intervals(candidate_cps)) <= MAX_INTERVALS_PER_STYLE:
                    codepoints = candidate_cps
                else:
                    unencoded_lig_glyphs = {}
                    ligatures = [
                        (pair, lcp) for pair, lcp in ligatures if lcp in base_included
                    ]

        included_cps = set(codepoints)
        intervals = _merge_intervals(codepoints)
        if len(intervals) > MAX_INTERVALS_PER_STYLE:
            raise ValueError(
                f"intervalCount {len(intervals)} exceeds limit {MAX_INTERVALS_PER_STYLE}"
            )

        ft = _load_freetype()
        primary_face = ft.Face(str(primary_ttf))
        fallback_face = ft.Face(str(fallback_ttf))
        primary_face.set_pixel_sizes(0, ppem)
        fallback_face.set_pixel_sizes(0, ppem)

        glyph_records: list[tuple[int, int, int, int, int, int, int]] = []
        bitmap_blob = bytearray()
        cp_to_metrics: dict[int, tuple[int, int, int]] = {}
        collision_cps = {ord(ch) for pair in COLLISION_CHECK_PAIRS for ch in pair}
        collision_levels: dict[int, list[list[int]]] = {}
        primary_glyph_order = primary_font.getGlyphOrder()
        gname_to_gid = {gn: idx for idx, gn in enumerate(primary_glyph_order)}

        for cp in codepoints:
            # BS-P2-3 / Trap 5: U+00AD soft hyphen MUST be invisible zero-ink
            if cp == 0x00AD:
                glyph_records.append((0, 0, 0, 0, 0, 0, len(bitmap_blob)))
                continue

            if cp in unencoded_lig_glyphs:
                gid = gname_to_gid.get(unencoded_lig_glyphs[cp], 0)
                if gid > 0:
                    levels, left, top, adv_fp4 = _render_glyph_id_levels(primary_face, gid)
                else:
                    levels, left, top, adv_fp4 = ([], 0, 0, 0)
            elif cp in primary_cmap and primary_face.get_char_index(cp) != 0:
                levels, left, top, adv_fp4 = _render_char_levels(primary_face, chr(cp))
            elif cp in fallback_cmap and fallback_face.get_char_index(cp) != 0:
                levels, left, top, adv_fp4 = _render_char_levels(fallback_face, chr(cp))
            else:
                levels, left, top, adv_fp4 = ([], 0, 0, 0)

            if levels:
                c4_before = ppem_calibrator.count_connected_components(levels, connectivity=4)
                c8_before = ppem_calibrator.count_connected_components(levels, connectivity=8)
                crispened = ppem_calibrator.crispen_gaps_only(levels)
                c4_after = ppem_calibrator.count_connected_components(crispened, connectivity=4)
                c8_after = ppem_calibrator.count_connected_components(crispened, connectivity=8)
                if c4_after != c4_before or c8_after != c8_before:
                    raise ValueError(
                        f"crispen_gaps_only altered connected components for U+{cp:04X} "
                        f"at ppem={ppem}: 4-conn {c4_before}->{c4_after}, "
                        f"8-conn {c8_before}->{c8_after}"
                    )
                packed_bmp = _pack_2bit_msb(crispened)
                height = _assert_uint8(len(crispened), f"height U+{cp:04X}")
                width = _assert_uint8(len(crispened[0]), f"width U+{cp:04X}")
            else:
                packed_bmp = b""
                width = 0
                height = 0

            adv_u16 = _assert_uint16(max(0, adv_fp4), f"advanceX U+{cp:04X}")
            left_i16 = _assert_int16(left, f"left U+{cp:04X}")
            top_i16 = _assert_int16(top, f"top U+{cp:04X}")
            expected_len = (width * height + 3) // 4
            if len(packed_bmp) != expected_len:
                raise ValueError(
                    f"Bitmap length mismatch for U+{cp:04X}: {len(packed_bmp)} != {expected_len}"
                )
            data_len_u16 = _assert_uint16(len(packed_bmp), f"dataLength U+{cp:04X}")
            glyph_offset = len(bitmap_blob)
            bitmap_blob.extend(packed_bmp)
            glyph_records.append(
                (width, height, adv_u16, left_i16, top_i16, data_len_u16, glyph_offset)
            )
            cp_to_metrics[cp] = (adv_u16, left_i16, top_i16)
            if cp in collision_cps and levels:
                collision_levels[cp] = crispened

        # CrossPoint Trap 2: keep only ligatures within 0.5 px (8 fp4) of decomposed advance
        if ligatures:
            filtered_ligs: list[tuple[int, int]] = []
            for packed_pair, lig_cp in ligatures:
                cp1, cp2 = (packed_pair >> 16) & 0xFFFF, packed_pair & 0xFFFF
                m1 = cp_to_metrics.get(cp1)
                m2 = cp_to_metrics.get(cp2)
                ml = cp_to_metrics.get(lig_cp)
                if m1 is None or m2 is None or ml is None:
                    continue
                if abs(ml[0] - (m1[0] + m2[0])) <= MAX_LIGATURE_ADVANCE_DRIFT_FP4:
                    filtered_ligs.append((packed_pair, lig_cp))
            ligatures = filtered_ligs

        if enable_kern:
            base_pairs = _collect_base_kern_pairs(primary_font, included_cps, ppem)
            extra_kern: dict[tuple[int, int], int] = {}
            for pair in COLLISION_CHECK_PAIRS:
                ca, cb = ord(pair[0]), ord(pair[1])
                la_c, lb_c = collision_levels.get(ca), collision_levels.get(cb)
                ma_c, mb_c = cp_to_metrics.get(ca), cp_to_metrics.get(cb)
                if la_c and lb_c and ma_c and mb_c:
                    k0 = base_pairs.get((ca, cb), 0)
                    dk = find_min_separation_kern_fp4(
                        la_c, ma_c[1], ma_c[2], ma_c[0], lb_c, mb_c[1], mb_c[2], k0
                    )
                    if dk > 0:
                        extra_kern[(ca, cb)] = k0 + dk
            kern_l, kern_r, l_cls, r_cls, kern_matrix = _extract_kern_tables(
                primary_font, included_cps, ppem, extra_pair_fp4=extra_kern or None
            )
        else:
            kern_l, kern_r, l_cls, r_cls, kern_matrix = ([], [], 0, 0, b"")

    payload = bytearray()
    for start_cp, end_cp, first_idx in intervals:
        payload.extend(INTERVAL_STRUCT.pack(start_cp, end_cp, first_idx))
    for w, h, adv_x, left_v, top_v, dlen, doff in glyph_records:
        payload.extend(GLYPH_STRUCT.pack(w, h, adv_x, left_v, top_v, dlen, doff))
    for cp, cid in kern_l:
        payload.extend(KERN_ENTRY_STRUCT.pack(cp, cid))
    for cp, cid in kern_r:
        payload.extend(KERN_ENTRY_STRUCT.pack(cp, cid))
    payload.extend(kern_matrix)
    for packed_pair, lig_cp in ligatures:
        payload.extend(LIG_STRUCT.pack(packed_pair, lig_cp))
    payload.extend(bitmap_blob)

    # CPSH v2 20-byte header encoding exact calibrated ppem26_6
    cpsh_bytes = CPSH_HDR_STRUCT.pack(CPSH_MAGIC, CPSH_VERSION, 0, int(ppem) * 64, 0, 0)

    toc_stub = TOC_STRUCT.pack(
        style_id,
        len(intervals),
        len(glyph_records),
        _assert_uint8(advance_y, "advanceY"),
        _assert_int16(ascender, "ascender"),
        _assert_int16(descender, "descender"),
        _assert_uint16(len(kern_l), "kernLCount"),
        _assert_uint16(len(kern_r), "kernRCount"),
        _assert_uint8(l_cls, "kernLClsCount"),
        _assert_uint8(r_cls, "kernRClsCount"),
        _assert_uint8(len(ligatures), "ligCount"),
        0,
        0,
    )
    return (toc_stub, bytes(payload), cpsh_bytes)


def _derive_family_slug(regular_ttf: Path) -> str:
    stem = regular_ttf.stem
    for suffix in ("-Regular", "_Regular", "Regular"):
        if stem.endswith(suffix):
            return stem[: -len(suffix)] or "Inkcap"
    return stem or "Inkcap"


def pack_cpfont_v4(
    family_ttfs: dict[str, Path],
    fallback_ttfs: dict[str, Path],
    pt_sizes: list[int],
    out_dir: Path,
    *,
    enable_ligatures: bool = True,
    enable_kern: bool = True,
) -> list[Path]:
    """Calibrate whole-pixel ppem ladder on Regular and pack little-endian .cpfont v4 files."""
    fam = _normalize_style_map(family_ttfs, "family_ttfs")
    fb = _normalize_style_map(fallback_ttfs, "fallback_ttfs")
    if not pt_sizes:
        raise ValueError("pt_sizes must be non-empty")

    ordered_pts = sorted(int(pt) for pt in pt_sizes)
    ladder = _score_ppem_for_regular(fam["Regular"], ordered_pts)
    family_slug = _derive_family_slug(fam["Regular"])

    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    ft = _load_freetype()
    regular_face = ft.Face(str(fam["Regular"]))
    for pt in ordered_pts:
        ppem = ladder[pt]
        regular_face.set_pixel_sizes(0, ppem)
        asc_px = int(round(regular_face.size.ascender / 64.0))
        desc_px = int(round(regular_face.size.descender / 64.0))
        adv_y = max(1, min(255, int(math.ceil(regular_face.size.height / 64.0))))
        shared_metrics = (
            adv_y,
            _assert_int16(asc_px, "ascender"),
            _assert_int16(desc_px, "descender"),
        )

        style_blobs: list[tuple[bytes, bytes, bytes]] = []
        for style_id, style_name in enumerate(REQUIRED_STYLES):
            toc_stub, payload, cpsh_bytes = _build_style_blob(
                style_id=style_id,
                primary_ttf=fam[style_name],
                fallback_ttf=fb[style_name],
                ppem=ppem,
                shared_metrics=shared_metrics,
                enable_ligatures=enable_ligatures,
                enable_kern=enable_kern,
            )
            style_blobs.append((toc_stub, payload, cpsh_bytes))

        data_cursor = HDR_SIZE + len(REQUIRED_STYLES) * TOC_SIZE
        buf = bytearray(HDR_STRUCT.pack(MAGIC_BYTES, CPFONT_VERSION, CPFONT_FLAGS_2BIT, 4))
        toc_entries = bytearray()
        body = bytearray()
        for toc_stub, payload, cpsh_bytes in style_blobs:
            unpacked = list(TOC_STRUCT.unpack(toc_stub))
            unpacked[-2] = data_cursor
            unpacked[-1] = data_cursor + len(payload) if cpsh_bytes else 0
            toc_entries.extend(TOC_STRUCT.pack(*unpacked))
            body.extend(payload)
            body.extend(cpsh_bytes)
            data_cursor += len(payload) + len(cpsh_bytes)

        buf.extend(toc_entries)
        buf.extend(body)

        out_path = target_dir / f"{family_slug}-{pt}pt.cpfont"
        out_path.write_bytes(bytes(buf))
        written.append(out_path)

    return written


def decode_cpfont_v4(path: Path) -> dict[str, Any]:
    """Decode and structurally verify a little-endian .cpfont v4 file (P0-3 parity)."""
    data = Path(path).read_bytes()
    if len(data) < HDR_SIZE:
        raise ValueError(f"{path}: truncated .cpfont header ({len(data)} bytes)")
    magic, version, flags, style_count = HDR_STRUCT.unpack_from(data, 0)
    styles: list[dict[str, Any]] = []

    for idx in range(style_count):
        toc_off = HDR_SIZE + idx * TOC_SIZE
        if toc_off + TOC_SIZE > len(data):
            raise ValueError(f"{path}: truncated Style TOC at index {idx}")
        (
            style_id,
            interval_count,
            glyph_count,
            advance_y,
            ascender,
            descender,
            kern_l_count,
            kern_r_count,
            kern_l_cls,
            kern_r_cls,
            lig_count,
            data_offset,
            shaping_offset,
        ) = TOC_STRUCT.unpack_from(data, toc_off)

        cpsh_header: dict[str, Any] | None = None
        if shaping_offset != 0:
            if shaping_offset + CPSH_HDR_STRUCT.size > len(data):
                raise ValueError(f"{path}: truncated CPSH header at offset {shaping_offset}")
            cmagic, cver, cres, cppem26_6, clen, chash = CPSH_HDR_STRUCT.unpack_from(
                data, shaping_offset
            )
            cpsh_header = {
                "magic": cmagic,
                "version": cver,
                "reserved": cres,
                "ppem26_6": cppem26_6,
                "blobLength": clen,
                "blobHash": chash,
            }

        pos = data_offset
        intervals: list[tuple[int, int, int]] = []
        for _ in range(interval_count):
            intervals.append(INTERVAL_STRUCT.unpack_from(data, pos))
            pos += INTERVAL_STRUCT.size

        glyphs: list[dict[str, Any]] = []
        for _ in range(glyph_count):
            w, h, adv_x, left_v, top_v, dlen, goff = GLYPH_STRUCT.unpack_from(data, pos)
            pos += GLYPH_STRUCT.size
            glyphs.append(
                {
                    "width": w,
                    "height": h,
                    "advanceX": adv_x,
                    "left": left_v,
                    "top": top_v,
                    "dataLength": dlen,
                    "dataOffset": goff,
                }
            )

        kern_l: list[tuple[int, int]] = []
        for _ in range(kern_l_count):
            kern_l.append(KERN_ENTRY_STRUCT.unpack_from(data, pos))
            pos += KERN_ENTRY_STRUCT.size

        kern_r: list[tuple[int, int]] = []
        for _ in range(kern_r_count):
            kern_r.append(KERN_ENTRY_STRUCT.unpack_from(data, pos))
            pos += KERN_ENTRY_STRUCT.size

        matrix_size = kern_l_cls * kern_r_cls
        kern_matrix = (
            list(struct.unpack(f"<{matrix_size}b", data[pos : pos + matrix_size]))
            if matrix_size > 0
            else []
        )
        pos += matrix_size

        ligatures: list[tuple[int, int]] = []
        for _ in range(lig_count):
            ligatures.append(LIG_STRUCT.unpack_from(data, pos))
            pos += LIG_STRUCT.size

        bitmap_base = pos
        cp_to_glyph: dict[int, dict[str, Any]] = {}
        for start_cp, end_cp, first_idx in intervals:
            for offset in range(end_cp - start_cp + 1):
                g_idx = first_idx + offset
                if g_idx < len(glyphs):
                    cp_to_glyph[start_cp + offset] = glyphs[g_idx]

        styles.append(
            {
                "styleId": style_id,
                "intervalCount": interval_count,
                "glyphCount": glyph_count,
                "advanceY": advance_y,
                "ascender": ascender,
                "descender": descender,
                "kernLCount": kern_l_count,
                "kernRCount": kern_r_count,
                "kernLClsCount": kern_l_cls,
                "kernRClsCount": kern_r_cls,
                "ligCount": lig_count,
                "dataOffset": data_offset,
                "shapingOffset": shaping_offset,
                "cpshHeader": cpsh_header,
                "intervals": intervals,
                "glyphs": glyphs,
                "cpToGlyph": cp_to_glyph,
                "kernL": kern_l,
                "kernR": kern_r,
                "kernMatrix": kern_matrix,
                "ligatures": ligatures,
                "bitmapBase": bitmap_base,
            }
        )

    return {
        "magic": magic,
        "version": version,
        "flags": flags,
        "styleCount": style_count,
        "fileSize": len(data),
        "styles": styles,
        "raw": data,
    }


def decode_glyph_levels(decoded: dict[str, Any], style_idx: int, cp: int) -> list[list[int]]:
    """Decode one glyph's 2bpp MSB-first packed bitmap into a height x width level grid."""
    style = decoded["styles"][style_idx]
    glyph = style["cpToGlyph"].get(cp)
    if glyph is None or glyph["width"] == 0 or glyph["height"] == 0:
        return []
    width = int(glyph["width"])
    height = int(glyph["height"])
    start = int(style["bitmapBase"]) + int(glyph["dataOffset"])
    data = decoded["raw"][start : start + int(glyph["dataLength"])]
    flat: list[int] = []
    for byte in data:
        flat.extend(((byte >> 6) & 3, (byte >> 4) & 3, (byte >> 2) & 3, byte & 3))
    return [flat[y * width : (y + 1) * width] for y in range(height)]


def lookup_kern_fp4(style: dict[str, Any], left_cp: int, right_cp: int) -> int:
    """Look up signed 4.4 fp4 kerning value for (left_cp, right_cp) in a decoded style."""
    kern_l = dict(style["kernL"])
    kern_r = dict(style["kernR"])
    l_cls = kern_l.get(left_cp, 0)
    r_cls = kern_r.get(right_cp, 0)
    kmat = style["kernMatrix"]
    r_cnt = int(style["kernRClsCount"])
    if l_cls <= 0 or r_cls <= 0 or not kmat or r_cnt <= 0:
        return 0
    return int(kmat[(l_cls - 1) * r_cnt + (r_cls - 1)])
