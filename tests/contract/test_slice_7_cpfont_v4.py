"""Blind contract tests for Slice 7: Whole-Pixel .cpfont v4 Calibration & Packer.

Covers:
- Scenario IDs: AS-1, AS-2
- Verbatim specs: VS-7.1-CPFONT-V4-AND-CALIBRATION, VS-7.2-CROSSPOINT-COMPAT-AND-HYPH
- Seams:
  - ppem_calibrator -> cpfont_packer.pack_cpfont_v4
  - cpfont_packer -> cli_main (pack-cpfont)
  - P0-3: cli_main (qc --stage cpfont --tier release)
"""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import newTable
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0

from inkcap import cli, cpfont_packer, ppem_calibrator

PT_SIZES = [8, 10, 12, 14, 16, 18]
STYLES = ("Regular", "Bold", "Italic", "BoldItalic")

# BS-P2-3 punctuation/space allowlist + fallback IPA/Cyrillic codepoints
BS_P2_3_ALLOWLIST = (
    0x00A0,  # NBSP
    0x00AD,  # Soft hyphen (must be invisible zero-ink)
    0x2009,  # Thin space
    0x202F,  # NNBSP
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
FALLBACK_CODEPOINTS = (0x0259, 0x0416)  # IPA schwa, Cyrillic Zhe

# Little-endian .cpfont v4 binary layout structs (SCH-CPFONT-V4)
HDR_STRUCT = struct.Struct("<8sHHB19x")
TOC_STRUCT = struct.Struct("<B3xIIBhhHHBBBI4x")
INTERVAL_STRUCT = struct.Struct("<III")
GLYPH_STRUCT = struct.Struct("<BBHhhH2xI")
KERN_ENTRY_STRUCT = struct.Struct("<HB")
LIG_STRUCT = struct.Struct("<II")

HDR_SIZE = 32
TOC_SIZE = 32


def _nominal_ppem(pt: int) -> int:
    return round(pt * 150 / 72)


def _draw_rect(pen: TTGlyphPen, x0: int, y0: int, x1: int, y1: int) -> None:
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()


def _build_synthetic_ttf(
    out_path: Path,
    *,
    family_name: str,
    style_name: str,
    codepoints: list[int],
    stem_width: int = 80,
    include_ligatures: bool = False,
    kern_pairs: dict[tuple[str, str], int] | None = None,
    weight_class: int = 400,
    italic: bool = False,
    bold: bool = False,
) -> Path:
    """Build a minimal valid TTF using real fontTools FontBuilder (no mocks)."""
    upm = 1000
    fb = FontBuilder(upm, isTTF=True)

    cmap: dict[int, str] = {}
    glyph_order = [".notdef"]
    glyf_map: dict[str, Any] = {}
    hmtx_map: dict[str, tuple[int, int]] = {}

    # .notdef glyph
    pen = TTGlyphPen(None)
    _draw_rect(pen, 50, 0, 450, 700)
    glyf_map[".notdef"] = pen.glyph()
    hmtx_map[".notdef"] = (500, 50)

    # Space-like zero-ink codepoints
    invisible_cps = {0x0020, 0x00A0, 0x00AD, 0x2009, 0x202F}

    for cp in sorted(set(codepoints)):
        if cp == 0x0020:
            gname = "space"
        elif 0x41 <= cp <= 0x5A or 0x61 <= cp <= 0x7A:
            gname = chr(cp)
        else:
            gname = f"uni{cp:04X}"
        cmap[cp] = gname
        glyph_order.append(gname)

        gpen = TTGlyphPen(None)
        if cp in invisible_cps:
            glyf_map[gname] = gpen.glyph()
            if cp == 0x00AD:
                hmtx_map[gname] = (0, 0)
            elif cp in (0x2009, 0x202F):
                hmtx_map[gname] = (200, 0)
            else:
                hmtx_map[gname] = (300, 0)
        else:
            _draw_rect(gpen, 60, 0, 60 + stem_width, 700)
            _draw_rect(gpen, 60 + stem_width + 120, 0, 60 + 2 * stem_width + 120, 700)
            glyf_map[gname] = gpen.glyph()
            hmtx_map[gname] = (60 + 2 * stem_width + 180, 60)

    if include_ligatures:
        for gname, width in (("f_f", 680), ("f_i", 640), ("f_l", 640)):
            glyph_order.append(gname)
            lpen = TTGlyphPen(None)
            _draw_rect(lpen, 40, 0, 40 + stem_width, 750)
            _draw_rect(lpen, 40 + stem_width + 90, 0, width - 40, 750)
            glyf_map[gname] = lpen.glyph()
            hmtx_map[gname] = (width, 40)

    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(glyf_map)
    fb.setupHorizontalMetrics(hmtx_map)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family_name, "styleName": style_name})

    fs_selection = 0x80  # USE_TYPO_METRICS
    mac_style = 0x00
    if bold:
        fs_selection |= 0x20
        mac_style |= 0x01
    if italic:
        fs_selection |= 0x01
        mac_style |= 0x02
    if not bold and not italic:
        fs_selection |= 0x40

    fb.setupOS2(
        sTypoAscender=800,
        sTypoDescender=-200,
        sTypoLineGap=0,
        usWinAscent=800,
        usWinDescent=200,
        sxHeight=520,
        sCapHeight=700,
        usWeightClass=weight_class,
        fsSelection=fs_selection,
    )
    fb.setupPost()
    fb.setupHead(unitsPerEm=upm, macStyle=mac_style)

    font = fb.font
    if kern_pairs:
        kern_table = newTable("kern")
        kern_table.version = 0
        subtable = KernTable_format_0(apple=False)
        subtable.version = 0
        subtable.coverage = 1
        subtable.kernTable = dict(kern_pairs)
        kern_table.kernTables = [subtable]
        font["kern"] = kern_table

    if include_ligatures:
        fea_src = (
            "feature liga {\n"
            "  sub f f by f_f;\n"
            "  sub f i by f_i;\n"
            "  sub f l by f_l;\n"
            "} liga;\n"
        )
        addOpenTypeFeaturesFromString(font, fea_src)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    font.save(str(out_path))
    font.close()
    return out_path


def _create_family_and_fallbacks(
    base_dir: Path,
) -> tuple[dict[str, Path], dict[str, Path]]:
    """Create 4 real primary family TTFs and 4 style-matched fallback TTFs."""
    primary_cps = (
        list(range(0x20, 0x7F))
        + list(BS_P2_3_ALLOWLIST)
    )
    style_specs = {
        "Regular": (80, 400, False, False),
        "Bold": (130, 700, False, True),
        "Italic": (75, 400, True, False),
        "BoldItalic": (125, 700, True, True),
    }

    family_ttfs: dict[str, Path] = {}
    fallback_ttfs: dict[str, Path] = {}
    for style, (stem_w, wt, is_it, is_bd) in style_specs.items():
        family_ttfs[style] = _build_synthetic_ttf(
            base_dir / "primary" / f"InkcapSans-{style}.ttf",
            family_name="Inkcap Sans",
            style_name=style,
            codepoints=primary_cps,
            stem_width=stem_w,
            include_ligatures=True,
            kern_pairs={("A", "V"): -60, ("T", "o"): -40},
            weight_class=wt,
            italic=is_it,
            bold=is_bd,
        )
        fallback_ttfs[style] = _build_synthetic_ttf(
            base_dir / "fallback" / f"NotoFallback-{style}.ttf",
            family_name="Noto Fallback",
            style_name=style,
            codepoints=list(FALLBACK_CODEPOINTS),
            stem_width=stem_w,
            include_ligatures=False,
            kern_pairs=None,
            weight_class=wt,
            italic=is_it,
            bold=is_bd,
        )
    return family_ttfs, fallback_ttfs


def _parse_cpfont_v4(data: bytes) -> dict[str, Any]:
    """Independently parse a little-endian .cpfont v4 binary buffer."""
    magic, version, flags, style_count = HDR_STRUCT.unpack_from(data, 0)
    styles: list[dict[str, Any]] = []
    for idx in range(style_count):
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
        ) = TOC_STRUCT.unpack_from(data, HDR_SIZE + idx * TOC_SIZE)

        pos = data_offset
        intervals: list[tuple[int, int, int]] = []
        for _ in range(interval_count):
            intervals.append(INTERVAL_STRUCT.unpack_from(data, pos))
            pos += INTERVAL_STRUCT.size

        glyphs: list[dict[str, Any]] = []
        for _ in range(glyph_count):
            w, h, adv_x, left, top, data_len, g_off = GLYPH_STRUCT.unpack_from(data, pos)
            pos += GLYPH_STRUCT.size
            glyphs.append(
                {
                    "width": w,
                    "height": h,
                    "advanceX": adv_x,
                    "left": left,
                    "top": top,
                    "dataLength": data_len,
                    "dataOffset": g_off,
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
        matrix_bytes = data[pos : pos + matrix_size]
        kern_matrix = list(struct.unpack(f"<{matrix_size}b", matrix_bytes)) if matrix_size else []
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
        "styles": styles,
        "raw": data,
    }


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_monotonic_ladder(pts: list[int], ladder: dict[int, int]) -> None:
    nominals = [_nominal_ppem(pt) for pt in pts]
    for i in range(len(pts) - 1):
        delta = ladder[pts[i + 1]] - ladder[pts[i]]
        min_step = 0.75 * (nominals[i + 1] - nominals[i])
        assert delta >= min_step - 1e-9, (
            f"Monotonic violation between {pts[i]}pt and {pts[i + 1]}pt: "
            f"{delta} < {min_step}"
        )


# ---------------------------------------------------------------------------
# 1. ppem_calibrator contract tests
# ---------------------------------------------------------------------------


def test_suggest_monotonic_ppem_ladder_chooses_global_optimal() -> None:
    """Scenario ID: AS-1. Picks highest-scoring feasible monotonic ladder."""
    # Nominals at 150 DPI: [17, 21, 25, 29, 33, 38]
    # Min steps (0.75 * delta_nom): [3.0, 3.0, 3.0, 3.0, 3.75 -> ceil 4]
    scores = {
        8: {16: 1.0, 17: 9.0, 18: 2.0},
        10: {19: 1.0, 20: 5.0, 21: 4.0},
        12: {23: 10.0, 24: 6.0, 25: 5.0},
        14: {27: 8.0, 28: 7.0, 29: 2.0},
        16: {31: 9.0, 32: 4.0, 33: 3.0},
        18: {35: 10.0, 36: 8.0, 37: 7.0},
    }
    ladder = ppem_calibrator.suggest_monotonic_ppem_ladder(PT_SIZES, scores)
    assert list(ladder.keys()) == PT_SIZES
    _assert_monotonic_ladder(PT_SIZES, ladder)

    # Optimal feasible sum: 17(9) + 20(5) + 23(10) + 27(8) + 31(9) + 35(10) = 51.0
    total = sum(scores[pt][ladder[pt]] for pt in PT_SIZES)
    assert total == pytest.approx(51.0, abs=1e-6)
    assert ladder == {8: 17, 10: 20, 12: 23, 14: 27, 16: 31, 18: 35}


def test_suggest_monotonic_ppem_ladder_resolves_ties_monotonically() -> None:
    """Scenario ID: AS-1. Equal-score ties still satisfy monotonicity."""
    scores = {
        8: {16: 5.0, 17: 5.0},
        10: {19: 5.0, 20: 5.0, 21: 5.0},
    }
    ladder = ppem_calibrator.suggest_monotonic_ppem_ladder([8, 10], scores)
    assert set(ladder.keys()) == {8, 10}
    _assert_monotonic_ladder([8, 10], ladder)


def test_suggest_monotonic_ppem_ladder_rejects_empty_and_infeasible() -> None:
    """Scenario ID: AS-1. Empty or infeasible ladders raise ValueError."""
    with pytest.raises(ValueError, match=r".+"):
        ppem_calibrator.suggest_monotonic_ppem_ladder([], {})

    infeasible = {
        8: {20: 10.0},
        10: {21: 10.0},  # step=1 < 0.75 * (21-17) = 3.0
    }
    with pytest.raises(ValueError, match=r".+"):
        ppem_calibrator.suggest_monotonic_ppem_ladder([8, 10], infeasible)


def test_count_connected_components_4_vs_8_and_validation() -> None:
    """Scenario ID: AS-2. Exact 4- vs 8-connectivity distinction and domain check."""
    diagonal = [
        [3, 0],
        [0, 3],
    ]
    assert ppem_calibrator.count_connected_components(diagonal, connectivity=4) == 2
    assert ppem_calibrator.count_connected_components(diagonal, connectivity=8) == 1
    assert ppem_calibrator.count_connected_components([], connectivity=8) == 0
    assert ppem_calibrator.count_connected_components([[0, 0], [0, 0]], connectivity=4) == 0
    assert ppem_calibrator.count_connected_components([[3, 3], [3, 3]], connectivity=4) == 1

    with pytest.raises(ValueError, match=r".+"):
        ppem_calibrator.count_connected_components(diagonal, connectivity=6)


def test_crispen_gaps_only_opens_valid_gap_without_fringe_or_mutation() -> None:
    """Scenario ID: AS-2. Cleanroom crispen_gaps_only: MINRUN=2, MINSTEM=5, copy pass."""
    # Two valid vertical stems (x=1, x=3) of length 5 bordering 0 at top/bottom,
    # separated by a vertical gray gap (x=2, level=1) of length 2.
    # Plus an outer fringe pixel at x=0, y=3 (lblack XOR rblack -> must stay untouched).
    grid = [
        [0, 0, 0, 0, 0],
        [0, 3, 3, 3, 0],
        [0, 3, 1, 3, 0],
        [1, 3, 1, 3, 0],
        [0, 3, 0, 3, 0],
        [0, 3, 0, 3, 0],
        [0, 0, 0, 0, 0],
    ]
    original_snapshot = [row[:] for row in grid]
    c4_before = ppem_calibrator.count_connected_components(grid, connectivity=4)
    c8_before = ppem_calibrator.count_connected_components(grid, connectivity=8)

    out = ppem_calibrator.crispen_gaps_only(grid)

    # Non-mutating copy pass
    assert grid == original_snapshot
    # Gap reopened
    assert out[2][2] == 0
    assert out[3][2] == 0
    # Fringe crisping disabled (left fringe pixel unchanged)
    assert out[3][0] == 1
    # Connected component invariants preserved
    assert ppem_calibrator.count_connected_components(out, connectivity=4) == c4_before
    assert ppem_calibrator.count_connected_components(out, connectivity=8) == c8_before


def test_crispen_gaps_only_boundaries() -> None:
    """Scenario ID: AS-2. Empty, all-zero, and all-solid grids pass cleanly."""
    assert ppem_calibrator.crispen_gaps_only([]) == []
    zeros = [[0, 0, 0], [0, 0, 0]]
    assert ppem_calibrator.crispen_gaps_only(zeros) == zeros
    solids = [[3, 3, 3], [3, 3, 3]]
    assert ppem_calibrator.crispen_gaps_only(solids) == solids


# ---------------------------------------------------------------------------
# 2. cpfont_packer.pack_cpfont_v4 contract tests
# ---------------------------------------------------------------------------


def test_pack_cpfont_v4_header_toc_intervals_allowlist_and_fp4(tmp_path: Path) -> None:
    """Scenario ID: AS-1, AS-2. Validates v4 binary layout, allowlist, and fp4 metrics."""
    src_dir = tmp_path / "sources"
    out_dir = tmp_path / "Inkcap Pack (2026)" / "café_cpfont"
    family_ttfs, fallback_ttfs = _create_family_and_fallbacks(src_dir)

    written = cpfont_packer.pack_cpfont_v4(
        family_ttfs=family_ttfs,
        fallback_ttfs=fallback_ttfs,
        pt_sizes=PT_SIZES,
        out_dir=out_dir,
    )

    # Folder isolation: only .cpfont files, zero .ttf files
    all_entries = list(out_dir.iterdir())
    assert len(written) == len(PT_SIZES)
    assert all(p.suffix == ".cpfont" for p in written)
    assert list(out_dir.glob("*.ttf")) == []
    assert all(p.suffix == ".cpfont" for p in all_entries if p.is_file())

    for cpfont_path in written:
        parsed = _parse_cpfont_v4(cpfont_path.read_bytes())
        raw_len = len(parsed["raw"])
        assert (parsed["magic"], parsed["version"], parsed["flags"], parsed["styleCount"]) == (
            b"CPFONT\x00\x00",
            4,
            1,
            4,
        )

        style_ids = [s["styleId"] for s in parsed["styles"]]
        assert style_ids == [0, 1, 2, 3]

        for style in parsed["styles"]:
            assert 0 < style["intervalCount"] <= 4096
            assert style["glyphCount"] > 0
            assert 0 < style["dataOffset"] < raw_len
            assert style["ligCount"] <= 255

            # Intervals strictly sorted and non-overlapping
            intervals = style["intervals"]
            for i in range(len(intervals)):
                s_cp, e_cp, _ = intervals[i]
                assert s_cp <= e_cp
                if i > 0:
                    assert s_cp > intervals[i - 1][1]

            # BS-P2-3 allowlist + fallback IPA/Cyrillic coverage
            cp_map = style["cpToGlyph"]
            for req_cp in BS_P2_3_ALLOWLIST + FALLBACK_CODEPOINTS:
                assert req_cp in cp_map, f"Missing codepoint U+{req_cp:04X} in {cpfont_path.name}"

            # U+00AD soft hyphen must be invisible zero-ink (never a visible 10x3 dash)
            soft_hyphen = cp_map[0x00AD]
            sh_start = (
                soft_hyphen["dataOffset"]
                if soft_hyphen["dataOffset"] + soft_hyphen["dataLength"] <= raw_len
                else style["bitmapBase"] + soft_hyphen["dataOffset"]
            )
            sh_bytes = parsed["raw"][sh_start : sh_start + soft_hyphen["dataLength"]]
            assert all(b == 0 for b in sh_bytes), "U+00AD soft hyphen must have zero ink"

            # Glyph bounds and exact 2bpp MSB-first byte lengths
            for glyph in style["glyphs"]:
                assert 0 <= glyph["width"] <= 255
                assert 0 <= glyph["height"] <= 255
                assert 0 <= glyph["advanceX"] <= 65535
                expected_len = (glyph["width"] * glyph["height"] + 3) // 4
                assert glyph["dataLength"] == expected_len

            # Sorted kern L/R tables with cp <= 0xFFFF
            kern_l_cps = [cp for cp, _ in style["kernL"]]
            kern_r_cps = [cp for cp, _ in style["kernR"]]
            assert all(0 <= cp <= 0xFFFF for cp in kern_l_cps)
            assert all(0 <= cp <= 0xFFFF for cp in kern_r_cps)
            assert kern_l_cps == sorted(kern_l_cps)
            assert kern_r_cps == sorted(kern_r_cps)

            # Signed int8 kernMatrix entries in [-128, 127]
            assert all(-128 <= v <= 127 for v in style["kernMatrix"])

            # Sorted ligature table
            lig_pairs = [pair for pair, _ in style["ligatures"]]
            assert lig_pairs == sorted(lig_pairs)


def test_pack_cpfont_v4_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scenario ID: AS-1. Two packs under fixed SOURCE_DATE_EPOCH yield identical SHA-256."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1735689600")
    family_ttfs, fallback_ttfs = _create_family_and_fallbacks(tmp_path / "src")

    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"
    files_a = sorted(
        cpfont_packer.pack_cpfont_v4(family_ttfs, fallback_ttfs, PT_SIZES, out_a),
        key=lambda p: p.name,
    )
    files_b = sorted(
        cpfont_packer.pack_cpfont_v4(family_ttfs, fallback_ttfs, PT_SIZES, out_b),
        key=lambda p: p.name,
    )

    assert len(files_a) == len(PT_SIZES)
    assert [p.name for p in files_a] == [p.name for p in files_b]
    digests_a = [_sha256_file(p) for p in files_a]
    digests_b = [_sha256_file(p) for p in files_b]
    assert digests_a == digests_b


def test_pack_cpfont_v4_rejects_regular_only_fallback_and_empty_inputs(tmp_path: Path) -> None:
    """Scenario ID: AS-1, AS-2. Killed trap: rejects missing style-matched fallbacks and empties."""
    family_ttfs, fallback_ttfs = _create_family_and_fallbacks(tmp_path / "src")
    out_dir = tmp_path / "out"

    with pytest.raises(ValueError, match=r".+"):
        cpfont_packer.pack_cpfont_v4(
            family_ttfs=family_ttfs,
            fallback_ttfs={"Regular": fallback_ttfs["Regular"]},
            pt_sizes=PT_SIZES,
            out_dir=out_dir,
        )

    with pytest.raises(ValueError, match=r".+"):
        cpfont_packer.pack_cpfont_v4(
            family_ttfs={},
            fallback_ttfs=fallback_ttfs,
            pt_sizes=PT_SIZES,
            out_dir=out_dir,
        )

    with pytest.raises(ValueError, match=r".+"):
        cpfont_packer.pack_cpfont_v4(
            family_ttfs=family_ttfs,
            fallback_ttfs=fallback_ttfs,
            pt_sizes=[],
            out_dir=out_dir,
        )


# ---------------------------------------------------------------------------
# 3. Per-Seam Caller Integration Tests (NO mocks on seams)
# ---------------------------------------------------------------------------


def test_seam_ppem_calibrator_to_cpfont_packer_shared_ladder(tmp_path: Path) -> None:
    """Seam 1: ppem_calibrator -> cpfont_packer shares ladder across all 4 styles."""
    family_ttfs, fallback_ttfs = _create_family_and_fallbacks(tmp_path / "src")
    out_dir = tmp_path / "cpfont"

    written = cpfont_packer.pack_cpfont_v4(family_ttfs, fallback_ttfs, PT_SIZES, out_dir)
    assert len(written) == 6

    for cpfont_path in written:
        parsed = _parse_cpfont_v4(cpfont_path.read_bytes())
        styles = parsed["styles"]
        # All 4 styles must share identical vertical metrics from the Regular-calibrated ppem
        advance_ys = {s["advanceY"] for s in styles}
        ascenders = {s["ascender"] for s in styles}
        descenders = {s["descender"] for s in styles}
        assert len(advance_ys) == 1
        assert len(ascenders) == 1
        assert len(descenders) == 1
        for s in styles:
            for g in s["glyphs"]:
                assert g["dataLength"] == (g["width"] * g["height"] + 3) // 4


def test_seam_cli_pack_cpfont_missing_and_valid_dirs(tmp_path: Path) -> None:
    """Seam 2: cli_main pack-cpfont fails non-zero on missing dir, succeeds on valid dir."""
    missing_dir = tmp_path / "does_not_exist"
    out_missing = tmp_path / "out_missing"
    proc_missing = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "pack-cpfont",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(missing_dir),
            "--out",
            str(out_missing),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_missing.returncode != 0

    family_ttfs, _ = _create_family_and_fallbacks(tmp_path / "valid_src")
    valid_in = tmp_path / "valid_src" / "primary"
    valid_out = tmp_path / "valid_out"
    assert all(p.exists() for p in family_ttfs.values())

    proc_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "pack-cpfont",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(valid_in),
            "--out",
            str(valid_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0
    cpfont_files = sorted(valid_out.glob("*.cpfont"))
    assert len(cpfont_files) >= len(PT_SIZES)
    assert list(valid_out.glob("*.ttf")) == []
    for f in cpfont_files:
        assert HDR_STRUCT.unpack_from(f.read_bytes(), 0) == (b"CPFONT\x00\x00", 4, 1, 4)


# ---------------------------------------------------------------------------
# 4. P0-3 Post-Pack .cpfont v4 Parity CLI Test
# ---------------------------------------------------------------------------


def test_qc_cpfont_release_parity(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Scenario ID: AS-2 (P0-3). qc --stage cpfont --tier release decodes .cpfont v4."""
    family_ttfs, fallback_ttfs = _create_family_and_fallbacks(tmp_path / "src")
    cpfont_dir = tmp_path / "cpfont"
    qc_out = tmp_path / "qc_out"

    cpfont_packer.pack_cpfont_v4(family_ttfs, fallback_ttfs, PT_SIZES, cpfont_dir)

    rc = cli.main(
        [
            "qc",
            "--stage",
            "cpfont",
            "--tier",
            "release",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(cpfont_dir),
            "--out",
            str(qc_out),
        ]
    )
    captured = capsys.readouterr()
    combined_out = f"{captured.out}\n{captured.err}".lower()
    assert "no *.ttf" not in combined_out
    assert rc == 0

    json_reports = sorted(qc_out.glob("*.json"))
    assert len(json_reports) >= 1
    report = json.loads(json_reports[0].read_text(encoding="utf-8"))
    assert report.get("stage") == "cpfont"
    assert report.get("tier") == "release"
    assert report.get("all_passed") is True
