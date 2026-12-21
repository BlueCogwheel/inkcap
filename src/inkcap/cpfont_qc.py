"""P0-3 .cpfont v4 decoder, raster topology checks, and source-TTF parity audit."""

from __future__ import annotations

import re
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.ttLib import TTFont

from inkcap import config_io, cpfont_packer, ppem_calibrator, raster_metrics

DIACRITIC_CHECK_CHARS: tuple[str, ...] = ("i", "j", "é", "è", "ä", "ö", "ü", "ñ")
COLLISION_CHECK_PAIRS: tuple[str, ...] = cpfont_packer.COLLISION_CHECK_PAIRS
EULER_PARITY_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
CLOSED_COUNTER_CHARS = "abdegopqABDOPQR0689"


_CPFONT_STEM_RE = re.compile(r"^([A-Za-z0-9._-]+)_([1-9][0-9]{0,2})$")


def _parse_cpfont_filename(path: Path) -> tuple[str, int]:
    """Extract (family_slug, pt_size) from canonical '<slug>_<size>.cpfont'."""
    stem = path.stem
    match = _CPFONT_STEM_RE.match(stem)
    if match is not None:
        size = int(match.group(2))
        if 1 <= size <= 255:
            return (match.group(1), size)
    return (stem, 0)


def _match_style_role(ttf_path: Path) -> str | None:
    stem = ttf_path.stem.lower()
    if "bolditalic" in stem or "bold_italic" in stem or "bold-italic" in stem:
        return "BoldItalic"
    if "bold" in stem:
        return "Bold"
    if "italic" in stem:
        return "Italic"
    if "regular" in stem:
        return "Regular"
    return None


def _scan_ttf_candidates(roots: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in ("*.ttf", "*/*.ttf", "*/*/*.ttf"):
            for p in sorted(root.glob(pattern)):
                rp = p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    found.append(rp)
    return found


def _find_source_and_fallback_ttfs(
    cpfont_path: Path,
    family_slug: str,
    source_dirs: list[Path] | None,
) -> tuple[dict[str, Path] | None, dict[str, Path] | None, str]:
    """Locate 4-style source TTFs and optional style-matched fallback TTFs."""
    search_roots: list[Path] = []
    if source_dirs:
        search_roots.extend(Path(d) for d in source_dirs)
    else:
        parent2 = cpfont_path.resolve().parent.parent
        search_roots.append(parent2)

    candidates = _scan_ttf_candidates(search_roots)
    slug_low = family_slug.lower()
    primary: dict[str, Path] = {}
    for ttf in candidates:
        stem_low = ttf.stem.lower()
        if not stem_low.startswith(slug_low):
            continue
        role = _match_style_role(ttf)
        if role is not None and role not in primary:
            primary[role] = ttf

    if len(primary) < 4:
        return (None, None, "")

    source_dir_label = str(primary["Regular"].parent)

    # Prefer sibling fallback directory if present alongside primary TTFs, else cache/upstream.
    fallback: dict[str, Path] = {}
    sibling_fb: dict[str, Path] = {}
    for ttf in candidates:
        if ttf.parent == primary["Regular"].parent:
            continue
        if "fallback" not in ttf.parent.name.lower() and "fallback" not in ttf.stem.lower():
            continue
        role = _match_style_role(ttf)
        if role is not None and role not in sibling_fb:
            sibling_fb[role] = ttf
    if len(sibling_fb) == 4:
        fallback = sibling_fb
    else:
        cache_root = Path("cache/upstream")
        if "serif" in slug_low:
            fb_dir = cache_root / "noto-serif-fallback"
            prefix = "NotoSerif"
        else:
            fb_dir = cache_root / "noto-sans-fallback"
            prefix = "NotoSans"
        for style in cpfont_packer.REQUIRED_STYLES:
            cand = fb_dir / f"{prefix}-{style}.ttf"
            if cand.is_file():
                fallback[style] = cand.resolve()

    return (primary, fallback if len(fallback) == 4 else None, source_dir_label)


def _verify_cpsh_v2(style: dict[str, Any], raw: bytes, require_present: bool) -> bool:
    shaping_offset = int(style.get("shapingOffset", 0))
    if shaping_offset == 0:
        return not require_present
    hdr_size = cpfont_packer.CPSH_HDR_STRUCT.size
    if shaping_offset + hdr_size > len(raw):
        return False
    cpsh = style.get("cpshHeader")
    if not isinstance(cpsh, dict):
        return False
    if (
        cpsh["magic"] != cpfont_packer.CPSH_MAGIC
        or int(cpsh["version"]) != cpfont_packer.CPSH_VERSION
    ):
        return False
    if int(cpsh["ppem26_6"]) <= 0:
        return False
    blob_len = int(cpsh["blobLength"])
    blob_start = shaping_offset + hdr_size
    if blob_start + blob_len > len(raw):
        return False
    if blob_len > 0:
        actual_hash = zlib.crc32(raw[blob_start : blob_start + blob_len]) & 0xFFFFFFFF
        if actual_hash != int(cpsh["blobHash"]):
            return False
    return True


def _composite_pair_components(
    decoded: dict[str, Any],
    style_idx: int,
    left_cp: int,
    right_cp: int,
    *,
    core_only: bool,
) -> tuple[bool, int, int]:
    """Composite two decoded glyphs using packed 12.4 fp4 advanceX + 4.4 fp4 kern."""
    style = decoded["styles"][style_idx]
    ga = style["cpToGlyph"].get(left_cp)
    gb = style["cpToGlyph"].get(right_cp)
    if ga is None or gb is None:
        return (False, 0, 0)
    lva = cpfont_packer.decode_glyph_levels(decoded, style_idx, left_cp)
    lvb = cpfont_packer.decode_glyph_levels(decoded, style_idx, right_cp)
    if not lva or not lvb:
        return (False, 0, 0)
    if core_only:
        lva = [[3 if v >= 2 else 0 for v in row] for row in lva]
        lvb = [[3 if v >= 2 else 0 for v in row] for row in lvb]
    ca = ppem_calibrator.count_connected_components(lva, connectivity=8)
    cb = ppem_calibrator.count_connected_components(lvb, connectivity=8)
    kern_fp4 = cpfont_packer.lookup_kern_fp4(style, left_cp, right_cp)
    dx = (int(ga["advanceX"]) + kern_fp4 + 8) >> 4
    min_x = min(int(ga["left"]), dx + int(gb["left"]))
    max_x = max(int(ga["left"]) + int(ga["width"]), dx + int(gb["left"]) + int(gb["width"]))
    max_y = max(int(ga["top"]), int(gb["top"]))
    min_y = min(int(ga["top"]) - int(ga["height"]), int(gb["top"]) - int(gb["height"]))
    width = max(1, max_x - min_x)
    height = max(1, max_y - min_y)
    grid = [[0] * width for _ in range(height)]
    for y, row in enumerate(lva):
        for x, v in enumerate(row):
            if v > 0:
                gy = max_y - (int(ga["top"]) - y)
                gx = (int(ga["left"]) + x) - min_x
                grid[gy][gx] = max(grid[gy][gx], v)
    for y, row in enumerate(lvb):
        for x, v in enumerate(row):
            if v > 0:
                gy = max_y - (int(gb["top"]) - y)
                gx = (dx + int(gb["left"]) + x) - min_x
                grid[gy][gx] = max(grid[gy][gx], v)
    cab = ppem_calibrator.count_connected_components(grid, connectivity=8)
    return (True, ca + cb, cab)


def _evaluate_decoded_raster_checks(
    decoded: dict[str, Any],
    pt_size: int,
) -> dict[str, Any]:
    """Run dropout, dark-mode WoB, detached diacritic, collision, and lig-drift checks."""
    style = decoded["styles"][0]
    cp_to_glyph = style["cpToGlyph"]

    # 1. True ink-loss dropout on printable ASCII (non-blank glyph loses all ink at lv >= 2)
    dropout_count = 0
    for cp in range(0x21, 0x7F):
        if cp not in cp_to_glyph:
            continue
        lv = cpfont_packer.decode_glyph_levels(decoded, 0, cp)
        if not lv:
            continue
        has_any_ink = any(v > 0 for row in lv for v in row)
        has_core_ink = any(v >= 2 for row in lv for v in row)
        if has_any_ink and not has_core_ink:
            dropout_count += 1

    # 2. Dark-mode WoB polarity parity (>= 10pt inverted WoB counter survival)
    dark_mode_checked = pt_size >= 10
    dark_mode_collapsed_count = 0
    if dark_mode_checked:
        for ch in "abdegopqABDGOPQR04689":
            cp = ord(ch)
            lv = cpfont_packer.decode_glyph_levels(decoded, 0, cp)
            if not lv:
                continue
            arr_u8 = (np.asarray(lv, dtype=np.uint8) * 85).astype(np.uint8)
            euler_2bit = raster_metrics.compute_raster_euler_number(arr_u8, mode="2bit")
            euler_1bit = raster_metrics.compute_raster_euler_number(arr_u8, mode="1bit")
            # Under WoB polarity inversion, core ink (lv >= 2) must not collapse a counter
            # relative to full 2-bit ink (euler increasing means a hole plugged).
            if euler_1bit > euler_2bit:
                dark_mode_collapsed_count += 1

    # 3. Detached diacritic & dot gap (>= 2 8-connected components)
    diacritic_checked = 0
    diacritic_failures: list[str] = []
    for ch in DIACRITIC_CHECK_CHARS:
        cp = ord(ch)
        if cp not in cp_to_glyph:
            continue
        lv = cpfont_packer.decode_glyph_levels(decoded, 0, cp)
        if not lv:
            continue
        diacritic_checked += 1
        if ppem_calibrator.count_connected_components(lv, connectivity=8) < 2:
            diacritic_failures.append(ch)

    # 4. Pair collision raster components (rn, vv, cl, ri, ¿j) via packed fp4 metrics
    core_collisions: list[str] = []
    fringe_collisions: list[str] = []
    pairs_checked = 0
    for pair in COLLISION_CHECK_PAIRS:
        a, b = ord(pair[0]), ord(pair[1])
        ok_core, exp_core, got_core = _composite_pair_components(
            decoded, 0, a, b, core_only=True
        )
        ok_full, exp_full, got_full = _composite_pair_components(
            decoded, 0, a, b, core_only=False
        )
        if not (ok_core or ok_full):
            continue
        pairs_checked += 1
        if ok_core and got_core != exp_core:
            core_collisions.append(pair)
        if ok_full and got_full != exp_full:
            fringe_collisions.append(pair)

    # 5. CrossPoint Trap 2: ligature advance drift vs decomposed component sum (fp4)
    lig_max_drift_fp4 = 0
    for packed_pair, lig_cp in style["ligatures"]:
        cp1 = (packed_pair >> 16) & 0xFFFF
        cp2 = packed_pair & 0xFFFF
        g1 = cp_to_glyph.get(cp1)
        g2 = cp_to_glyph.get(cp2)
        glig = cp_to_glyph.get(lig_cp)
        if g1 is not None and g2 is not None and glig is not None:
            drift = abs(int(glig["advanceX"]) - (int(g1["advanceX"]) + int(g2["advanceX"])))
            lig_max_drift_fp4 = max(lig_max_drift_fp4, drift)

    return {
        "dropout_count": dropout_count,
        "dark_mode_polarity_checked": dark_mode_checked,
        "dark_mode_collapsed_count": dark_mode_collapsed_count,
        "detached_diacritic_checked": diacritic_checked,
        "detached_diacritic_failures": diacritic_failures,
        "detached_diacritic_ok": len(diacritic_failures) == 0,
        "pair_collision_checked": pairs_checked > 0,
        "pair_collision_core_pairs": core_collisions,
        "pair_collision_fringe_pairs": fringe_collisions,
        "pair_collision_ok": len(core_collisions) == 0,
        "ligature_max_advance_drift_fp4": lig_max_drift_fp4,
        "ligature_advance_drift_ok": (
            lig_max_drift_fp4 <= cpfont_packer.MAX_LIGATURE_ADVANCE_DRIFT_FP4
        ),
    }


def _verify_source_ttf_parity(
    decoded: dict[str, Any],
    cpfont_path: Path,
    family_slug: str,
    pt_size: int,
    source_dirs: list[Path] | None,
    outline_euler_fn: Callable[[TTFont, str], int | None],
) -> dict[str, Any]:
    """P0-3: Compare packed 2bpp bitmaps, 12.4 fp4 advances, and int8 kerns vs source TTFs."""
    primary_map, fallback_map, source_dir_label = _find_source_and_fallback_ttfs(
        cpfont_path, family_slug, source_dirs
    )
    if primary_map is None:
        return {
            "parity_checked": False,
            "parity_ok": False,
            "parity_error": f"Source TTF family not found for {cpfont_path.name}",
            "parity_source_dir": "",
            "parity_ppem": 0,
            "parity_glyphs_checked": 0,
            "parity_bitmap_mismatches": 0,
            "parity_advance_mismatches": 0,
            "parity_kern_pairs_checked": 0,
            "parity_kern_mismatches": 0,
            "euler_counter_parity_checked": False,
            "euler_mismatch_count_1bit": 0,
            "euler_mismatch_count_2bit": 0,
            "euler_mismatches_1bit": [],
            "euler_mismatches_2bit": [],
        }

    cpsh = decoded["styles"][0].get("cpshHeader")
    if not isinstance(cpsh, dict) or int(cpsh.get("ppem26_6", 0)) <= 0:
        return {
            "parity_checked": False,
            "parity_ok": False,
            "parity_error": f"Missing CPSH v2 ppem26_6 header in {cpfont_path.name}",
            "parity_source_dir": source_dir_label,
            "parity_ppem": 0,
            "parity_glyphs_checked": 0,
            "parity_bitmap_mismatches": 0,
            "parity_advance_mismatches": 0,
            "parity_kern_pairs_checked": 0,
            "parity_kern_mismatches": 0,
            "euler_counter_parity_checked": False,
            "euler_mismatch_count_1bit": 0,
            "euler_mismatch_count_2bit": 0,
            "euler_mismatches_1bit": [],
            "euler_mismatches_2bit": [],
        }

    ppem = int(round(int(cpsh["ppem26_6"]) / 64.0))
    raw = decoded["raw"]
    ft = cpfont_packer._load_freetype()

    glyphs_checked = 0
    bitmap_mismatches = 0
    advance_mismatches = 0
    kern_pairs_checked = 0
    kern_mismatches = 0
    euler_1bit_mm: list[str] = []
    euler_2bit_mm: list[str] = []
    euler_closed_1bit_mm: list[str] = []
    euler_closed_2bit_mm: list[str] = []
    euler_checked = pt_size >= 10

    for style_idx, style_name in enumerate(cpfont_packer.REQUIRED_STYLES):
        style = decoded["styles"][style_idx]
        primary_ttf = primary_map[style_name]
        fallback_ttf = fallback_map[style_name] if fallback_map is not None else None
        cp_to_glyph = style["cpToGlyph"]
        included_cps = set(cp_to_glyph.keys())

        with TTFont(primary_ttf) as primary_font:
            primary_cmap = primary_font.getBestCmap() or {}
            primary_glyph_order = primary_font.getGlyphOrder()
            gname_to_gid = {gn: idx for idx, gn in enumerate(primary_glyph_order)}
            primary_face = ft.Face(str(primary_ttf))
            primary_face.set_pixel_sizes(0, ppem)
            fallback_cmap: dict[int, str] = {}
            fallback_face: Any = None
            if fallback_ttf is not None:
                with TTFont(fallback_ttf) as fb_font:
                    fallback_cmap = fb_font.getBestCmap() or {}
                fallback_face = ft.Face(str(fallback_ttf))
                fallback_face.set_pixel_sizes(0, ppem)
            base_included = (
                set(cpfont_packer._collect_target_codepoints(primary_cmap, fallback_cmap))
                if fallback_ttf is not None
                else included_cps
            )
            _lig_pairs, unencoded_lig_glyphs = cpfont_packer._extract_ligatures(
                primary_font, base_included
            )

            # Check ASCII + BS-P2-3 + fallback + packed ligature targets
            check_cps: set[int] = set(range(0x20, 0x7F))
            check_cps.update(cpfont_packer.BS_P2_3_ALLOWLIST)
            check_cps.update(cpfont_packer.REQUIRED_FALLBACK_CPS)
            for _pair, lcp in style["ligatures"]:
                check_cps.add(lcp)

            for cp in sorted(c for c in check_cps if c in cp_to_glyph):
                g = cp_to_glyph[cp]
                if cp == 0x00AD:
                    glyphs_checked += 1
                    if int(g["advanceX"]) != 0 or int(g["dataLength"]) != 0:
                        advance_mismatches += 1
                        bitmap_mismatches += 1
                    continue

                if cp in unencoded_lig_glyphs:
                    gid = gname_to_gid.get(unencoded_lig_glyphs[cp], 0)
                    levels, left, top, adv_fp4 = (
                        cpfont_packer._render_glyph_id_levels(primary_face, gid)
                        if gid > 0
                        else ([], 0, 0, 0)
                    )
                elif cp in primary_cmap and primary_face.get_char_index(cp) != 0:
                    levels, left, top, adv_fp4 = cpfont_packer._render_char_levels(
                        primary_face, chr(cp)
                    )
                elif (
                    fallback_face is not None
                    and cp in fallback_cmap
                    and fallback_face.get_char_index(cp) != 0
                ):
                    levels, left, top, adv_fp4 = cpfont_packer._render_char_levels(
                        fallback_face, chr(cp)
                    )
                else:
                    continue

                expected_levels = ppem_calibrator.crispen_gaps_only(levels) if levels else []
                expected_bmp = cpfont_packer._pack_2bit_msb(expected_levels)
                b_start = int(style["bitmapBase"]) + int(g["dataOffset"])
                actual_bmp = raw[b_start : b_start + int(g["dataLength"])]

                glyphs_checked += 1
                if int(g["advanceX"]) != max(0, adv_fp4):
                    advance_mismatches += 1
                if (
                    actual_bmp != expected_bmp
                    or int(g["width"]) != (len(expected_levels[0]) if expected_levels else 0)
                    or int(g["height"]) != len(expected_levels)
                    or int(g["left"]) != left
                    or int(g["top"]) != top
                ):
                    bitmap_mismatches += 1

            # Verify every format-0 kern pair against decoded int8 kernMatrix lookup
            if "kern" in primary_font:
                upm = float(primary_font["head"].unitsPerEm)
                scale = (float(ppem) / upm) * 16.0
                gname_to_cp: dict[str, int] = {}
                for cp, gname in sorted(primary_cmap.items()):
                    if cp in included_cps and cp <= cpfont_packer.MAX_BMP_CODEPOINT:
                        gname_to_cp.setdefault(gname, cp)
                expected_pairs: dict[tuple[int, int], int] = {}
                for subtable in primary_font["kern"].kernTables:
                    if getattr(subtable, "format", None) != 0:
                        continue
                    for (lg, rg), du in subtable.kernTable.items():
                        lcp = gname_to_cp.get(lg)
                        rcp = gname_to_cp.get(rg)
                        if lcp is None or rcp is None:
                            continue
                        kval = max(-128, min(127, int(round(float(du) * scale))))
                        if kval != 0:
                            expected_pairs[(lcp, rcp)] = kval
                for pair in COLLISION_CHECK_PAIRS:
                    ca, cb = ord(pair[0]), ord(pair[1])
                    ga, gb = cp_to_glyph.get(ca), cp_to_glyph.get(cb)
                    if ga is None or gb is None:
                        continue
                    la_c = cpfont_packer.decode_glyph_levels(decoded, style_idx, ca)
                    lb_c = cpfont_packer.decode_glyph_levels(decoded, style_idx, cb)
                    if not la_c or not lb_c:
                        continue
                    k0 = expected_pairs.get((ca, cb), 0)
                    dk = cpfont_packer.find_min_separation_kern_fp4(
                        la_c,
                        int(ga["left"]),
                        int(ga["top"]),
                        int(ga["advanceX"]),
                        lb_c,
                        int(gb["left"]),
                        int(gb["top"]),
                        k0,
                    )
                    if dk > 0:
                        expected_pairs[(ca, cb)] = k0 + dk
                for (lcp, rcp), exp_k in expected_pairs.items():
                    kern_pairs_checked += 1
                    actual_k = cpfont_packer.lookup_kern_fp4(style, lcp, rcp)
                    if actual_k != exp_k:
                        kern_mismatches += 1

            # Euler counter parity on Regular style (1-bit & 2-bit) for pt >= 10
            if style_idx == 0 and euler_checked:
                for ch in EULER_PARITY_CHARS:
                    gname = primary_cmap.get(ord(ch))
                    if not gname:
                        continue
                    expected_euler = outline_euler_fn(primary_font, gname)
                    if expected_euler is None:
                        continue
                    lv = cpfont_packer.decode_glyph_levels(decoded, 0, ord(ch))
                    if not lv:
                        continue
                    arr_u8 = (np.asarray(lv, dtype=np.uint8) * 85).astype(np.uint8)
                    e1 = raster_metrics.compute_raster_euler_number(arr_u8, mode="1bit")
                    e2 = raster_metrics.compute_raster_euler_number(arr_u8, mode="2bit")
                    if e1 != expected_euler:
                        euler_1bit_mm.append(f"{ch}({e1}!={expected_euler})")
                        if ch in CLOSED_COUNTER_CHARS:
                            euler_closed_1bit_mm.append(f"{ch}({e1}!={expected_euler})")
                    if e2 != expected_euler:
                        euler_2bit_mm.append(f"{ch}({e2}!={expected_euler})")
                        if ch in CLOSED_COUNTER_CHARS:
                            euler_closed_2bit_mm.append(f"{ch}({e2}!={expected_euler})")

    parity_did_run = glyphs_checked > 0
    parity_ok = (
        parity_did_run
        and bitmap_mismatches == 0
        and advance_mismatches == 0
        and kern_mismatches == 0
        and len(euler_closed_1bit_mm) == 0
        and len(euler_closed_2bit_mm) == 0
    )
    return {
        "parity_checked": parity_did_run,
        "parity_ok": parity_ok,
        "parity_error": "" if parity_ok else "Source TTF parity mismatch detected",
        "parity_source_dir": source_dir_label,
        "parity_ppem": ppem,
        "parity_glyphs_checked": glyphs_checked,
        "parity_bitmap_mismatches": bitmap_mismatches,
        "parity_advance_mismatches": advance_mismatches,
        "parity_kern_pairs_checked": kern_pairs_checked,
        "parity_kern_mismatches": kern_mismatches,
        "euler_counter_parity_checked": euler_checked,
        "euler_mismatch_count_1bit": len(euler_1bit_mm),
        "euler_mismatch_count_2bit": len(euler_2bit_mm),
        "euler_mismatches_1bit": euler_1bit_mm,
        "euler_mismatches_2bit": euler_2bit_mm,
        "euler_closed_mismatch_count_1bit": len(euler_closed_1bit_mm),
        "euler_closed_mismatch_count_2bit": len(euler_closed_2bit_mm),
        "euler_closed_mismatches_1bit": euler_closed_1bit_mm,
        "euler_closed_mismatches_2bit": euler_closed_2bit_mm,
    }


def run_cpfont_v4_qc(
    cpfont_files: list[Path],
    tier: str,
    output_dir: Path,
    *,
    outline_euler_fn: Callable[[TTFont, str], int | None],
    source_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """P0-3: Decode packed .cpfont v4 files and verify binary, raster, and TTF parity."""
    font_reports: list[dict[str, Any]] = []
    for path in cpfont_files:
        decoded = cpfont_packer.decode_cpfont_v4(path)
        raw = decoded["raw"]
        raw_len = len(raw)
        family_slug, pt_size = _parse_cpfont_filename(path)
        header_valid = (
            decoded["magic"] == cpfont_packer.MAGIC_BYTES
            and decoded["version"] == 4
            and decoded["flags"] == 1
            and decoded["styleCount"] == 4
        )
        styles = decoded["styles"]
        style_ids_ok = [s["styleId"] for s in styles] == [0, 1, 2, 3]
        shared_metrics_ok = (
            (
                len({s["advanceY"] for s in styles}) == 1
                and len({s["ascender"] for s in styles}) == 1
                and len({s["descender"] for s in styles}) == 1
            )
            if styles
            else False
        )

        max_intervals = 0
        intervals_ok = True
        glyph_bounds_ok = True
        bitmap_bytes_ok = True
        kern_ok = True
        lig_ok = True
        soft_hyphen_zero_ink = True
        bs_p2_3_ok = True
        cpsh_v2_ok = True
        all_kern_vals: list[int] = []
        total_glyphs = 0

        for style in styles:
            icount = int(style["intervalCount"])
            max_intervals = max(max_intervals, icount)
            if not (0 < icount <= cpfont_packer.MAX_INTERVALS_PER_STYLE):
                intervals_ok = False
            intervals = style["intervals"]
            for i, (s_cp, e_cp, _first_idx) in enumerate(intervals):
                if s_cp > e_cp or (i > 0 and s_cp <= intervals[i - 1][1]):
                    intervals_ok = False

            for glyph in style["glyphs"]:
                total_glyphs += 1
                w, h, adv_x, dlen = (
                    int(glyph["width"]),
                    int(glyph["height"]),
                    int(glyph["advanceX"]),
                    int(glyph["dataLength"]),
                )
                if not (0 <= w <= 255 and 0 <= h <= 255 and 0 <= adv_x <= 65535):
                    glyph_bounds_ok = False
                if dlen != (w * h + 3) // 4:
                    bitmap_bytes_ok = False
                b_start = int(style["bitmapBase"]) + int(glyph["dataOffset"])
                if b_start + dlen > raw_len:
                    bitmap_bytes_ok = False

            cp_map = style["cpToGlyph"]
            for req_cp in cpfont_packer.BS_P2_3_ALLOWLIST:
                if req_cp not in cp_map:
                    bs_p2_3_ok = False

            sh = cp_map.get(0x00AD)
            if sh is not None and sh["dataLength"] > 0:
                sh_start = int(style["bitmapBase"]) + int(sh["dataOffset"])
                sh_bytes = raw[sh_start : sh_start + int(sh["dataLength"])]
                if any(b != 0 for b in sh_bytes):
                    soft_hyphen_zero_ink = False

            kl_cps = [cp for cp, _ in style["kernL"]]
            kr_cps = [cp for cp, _ in style["kernR"]]
            if (
                len(kl_cps) > cpfont_packer.MAX_KERN_ENTRIES
                or len(kr_cps) > cpfont_packer.MAX_KERN_ENTRIES
                or kl_cps != sorted(kl_cps)
                or kr_cps != sorted(kr_cps)
                or any(cp < 0 or cp > 0xFFFF for cp in kl_cps + kr_cps)
            ):
                kern_ok = False
            kmat = style["kernMatrix"]
            if kmat:
                all_kern_vals.extend(kmat)
                if any(v < -128 or v > 127 for v in kmat):
                    kern_ok = False

            lig_pairs = [p for p, _ in style["ligatures"]]
            if (
                int(style["ligCount"]) > cpfont_packer.MAX_LIGATURES
                or lig_pairs != sorted(lig_pairs)
            ):
                lig_ok = False

            if not _verify_cpsh_v2(style, raw, require_present=(tier == "release")):
                cpsh_v2_ok = False

        kern_min = min(all_kern_vals) if all_kern_vals else 0
        kern_max = max(all_kern_vals) if all_kern_vals else 0
        raster = _evaluate_decoded_raster_checks(decoded, pt_size)

        if tier == "release":
            parity = _verify_source_ttf_parity(
                decoded, path, family_slug, pt_size, source_dirs, outline_euler_fn
            )
            parity_gate_ok = parity["parity_checked"] is True and parity["parity_ok"] is True
        else:
            parity = {
                "parity_checked": False,
                "parity_ok": True,
                "parity_error": "",
                "parity_source_dir": "",
                "parity_ppem": (
                    int(round(int(styles[0]["cpshHeader"]["ppem26_6"]) / 64.0))
                    if styles and isinstance(styles[0].get("cpshHeader"), dict)
                    else 0
                ),
                "parity_glyphs_checked": 0,
                "parity_bitmap_mismatches": 0,
                "parity_advance_mismatches": 0,
                "parity_kern_pairs_checked": 0,
                "parity_kern_mismatches": 0,
                "euler_counter_parity_checked": False,
                "euler_mismatch_count_1bit": 0,
                "euler_mismatch_count_2bit": 0,
                "euler_mismatches_1bit": [],
                "euler_mismatches_2bit": [],
                "euler_closed_mismatch_count_1bit": 0,
                "euler_closed_mismatch_count_2bit": 0,
                "euler_closed_mismatches_1bit": [],
                "euler_closed_mismatches_2bit": [],
            }
            parity_gate_ok = True

        entry_passed = all(
            (
                header_valid,
                style_ids_ok,
                shared_metrics_ok,
                intervals_ok,
                glyph_bounds_ok,
                bitmap_bytes_ok,
                kern_ok,
                lig_ok,
                soft_hyphen_zero_ink,
                bs_p2_3_ok,
                cpsh_v2_ok,
                raster["dropout_count"] == 0,
                raster["dark_mode_collapsed_count"] == 0,
                raster["detached_diacritic_ok"],
                raster["pair_collision_ok"],
                raster["ligature_advance_drift_ok"],
                parity_gate_ok,
            )
        )
        font_reports.append(
            {
                "font_name": path.name,
                "font_path": str(path),
                "stage": "cpfont",
                "tier": tier,
                "file_size_bytes": raw_len,
                "header_valid": header_valid,
                "style_count": int(decoded["styleCount"]),
                "style_ids_ok": style_ids_ok,
                "shared_metrics_ok": shared_metrics_ok,
                "max_intervals_per_style": max_intervals,
                "intervals_ok": intervals_ok,
                "total_glyphs": total_glyphs,
                "glyph_bounds_ok": glyph_bounds_ok,
                "bitmap_bytes_ok": bitmap_bytes_ok,
                "kern_ok": kern_ok,
                "kern_matrix_min": kern_min,
                "kern_matrix_max": kern_max,
                "lig_ok": lig_ok,
                "soft_hyphen_zero_ink": soft_hyphen_zero_ink,
                "bs_p2_3_ok": bs_p2_3_ok,
                "cpsh_v2_ok": cpsh_v2_ok,
                **raster,
                **parity,
                "passed": entry_passed,
            }
        )

    all_passed = bool(font_reports) and all(e["passed"] is True for e in font_reports)
    any_parity_ran = bool(font_reports) and all(e["parity_checked"] is True for e in font_reports)
    payload: dict[str, Any] = {
        "stage": "cpfont",
        "tier": tier,
        "pipeline_order": ["CPFONT_V4_DECODE", "RASTER_TOPOLOGY"]
        + (["P0_3_TTF_PARITY"] if tier == "release" else []),
        "autofit_stem_darkening_status": "not_applicable_cpfont",
        "parity_checked": any_parity_ran,
        "all_passed": all_passed,
        "fonts": font_reports,
    }
    config_io.write_json_report(output_dir / "qc_report.json", payload)
    return payload
