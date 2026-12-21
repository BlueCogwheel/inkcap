"""Regression tests for Slice 7 cheat-check remediation (F1-F4)."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest
import yaml
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0

from inkcap import cli, cpfont_packer, ppem_calibrator

BS_P2_3 = cpfont_packer.BS_P2_3_ALLOWLIST


def _draw_rect(pen: TTGlyphPen, x0: int, y0: int, x1: int, y1: int) -> None:
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()


def _make_ttf(
    out_path: Path,
    *,
    codepoints: list[int],
    stem_width: int = 80,
    kern_pairs: dict[tuple[str, str], int] | None = None,
    fea_src: str | None = None,
    extra_glyphs: dict[str, tuple[int, int]] | None = None,
    italic: bool = False,
    bold: bool = False,
) -> Path:
    upm = 1000
    fb = FontBuilder(upm, isTTF=True)
    cmap: dict[int, str] = {}
    glyph_order = [".notdef"]
    glyf_map: dict[str, Any] = {}
    hmtx_map: dict[str, tuple[int, int]] = {}

    pen = TTGlyphPen(None)
    _draw_rect(pen, 50, 0, 450, 700)
    glyf_map[".notdef"] = pen.glyph()
    hmtx_map[".notdef"] = (500, 50)

    invisible = {0x0020, 0x00A0, 0x00AD, 0x2009, 0x202F}
    for cp in sorted(set(codepoints)):
        if cp == 0x0020:
            gn = "space"
        elif 0x41 <= cp <= 0x5A or 0x61 <= cp <= 0x7A:
            gn = chr(cp)
        else:
            gn = f"uni{cp:04X}"
        cmap[cp] = gn
        glyph_order.append(gn)
        gp = TTGlyphPen(None)
        if cp in invisible:
            glyf_map[gn] = gp.glyph()
            hmtx_map[gn] = (0 if cp == 0x00AD else 250, 0)
        else:
            _draw_rect(gp, 60, 0, 60 + stem_width, 700)
            _draw_rect(gp, 60 + stem_width + 120, 0, 60 + 2 * stem_width + 120, 700)
            glyf_map[gn] = gp.glyph()
            hmtx_map[gn] = (60 + 2 * stem_width + 180, 60)

    if extra_glyphs:
        for gn, (width, lsb) in extra_glyphs.items():
            glyph_order.append(gn)
            gp = TTGlyphPen(None)
            _draw_rect(gp, lsb, 0, lsb + stem_width, 720)
            _draw_rect(gp, lsb + stem_width + 90, 0, max(lsb + stem_width + 140, width - 40), 720)
            glyf_map[gn] = gp.glyph()
            hmtx_map[gn] = (width, lsb)

    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(glyf_map)
    fb.setupHorizontalMetrics(hmtx_map)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "RemTest", "styleName": "Regular"})
    fs_sel = 0x80 | (0x20 if bold else 0) | (0x01 if italic else 0)
    if not bold and not italic:
        fs_sel |= 0x40
    fb.setupOS2(
        sTypoAscender=800,
        sTypoDescender=-200,
        sTypoLineGap=0,
        usWinAscent=800,
        usWinDescent=200,
        sxHeight=520,
        sCapHeight=700,
        usWeightClass=700 if bold else 400,
        fsSelection=fs_sel,
    )
    fb.setupPost()
    fb.setupHead(unitsPerEm=upm, macStyle=(1 if bold else 0) | (2 if italic else 0))
    font = fb.font
    if kern_pairs:
        kt = newTable("kern")
        kt.version = 0
        st = KernTable_format_0(apple=False)
        st.version = 0
        st.coverage = 1
        st.kernTable = dict(kern_pairs)
        kt.kernTables = [st]
        font["kern"] = kt
    if fea_src:
        addOpenTypeFeaturesFromString(font, fea_src)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    font.save(str(out_path))
    font.close()
    return out_path


def _make_family_and_fallbacks(base: Path) -> tuple[dict[str, Path], dict[str, Path]]:
    cps = list(range(0x20, 0x7F)) + list(BS_P2_3)
    fea = (
        "feature liga {\n"
        "  sub f f i by f_f_i;\n"
        "  sub f f l by f_f_l;\n"
        "  sub f f by f_f;\n"
        "  sub f i by f_i;\n"
        "  sub f l by f_l;\n"
        "  sub s t by s_t;\n"
        "} liga;\n"
    )
    extras = {
        "f_f": (680, 40),
        "f_i": (640, 40),
        "f_l": (640, 40),
        "f_f_i": (920, 40),
        "f_f_l": (920, 40),
        "s_t": (660, 40),
    }
    specs = {
        "Regular": (80, False, False),
        "Bold": (130, True, False),
        "Italic": (75, False, True),
        "BoldItalic": (125, True, True),
    }
    fam: dict[str, Path] = {}
    fb: dict[str, Path] = {}
    for role, (sw, bd, it) in specs.items():
        fam[role] = _make_ttf(
            base / "primary" / f"RemTest-{role}.ttf",
            codepoints=cps,
            stem_width=sw,
            kern_pairs={("A", "V"): -60, ("T", "o"): -40},
            fea_src=fea,
            extra_glyphs=extras,
            bold=bd,
            italic=it,
        )
        fb[role] = _make_ttf(
            base / "fallback" / f"RemFallback-{role}.ttf",
            codepoints=list(cpfont_packer.REQUIRED_FALLBACK_CPS),
            stem_width=sw,
            bold=bd,
            italic=it,
        )
    return fam, fb


# ---------------------------------------------------------------------------
# F3: crispen_gaps_only invariant + assert (no silent revert)
# ---------------------------------------------------------------------------


def test_crispen_gaps_only_preserves_quote_bridge_components() -> None:
    # Exact pattern observed in InkcapSans-Regular.ttf @ 25ppem U+0022 ('"')
    grid = [[3, 3, 1, 3, 3] for _ in range(6)]
    c4_before = ppem_calibrator.count_connected_components(grid, 4)
    c8_before = ppem_calibrator.count_connected_components(grid, 8)
    assert c4_before == 1
    assert c8_before == 1

    out = ppem_calibrator.crispen_gaps_only(grid)
    assert ppem_calibrator.count_connected_components(out, 4) == 1
    assert ppem_calibrator.count_connected_components(out, 8) == 1
    assert out == grid


def test_crispen_gaps_only_preserves_double_bridge_cycle() -> None:
    # Two vertical stems bridged at two symmetric gray columns (no solid bridge).
    grid = [
        [0, 0, 0, 0, 0, 0, 0],
        [0, 3, 1, 3, 1, 3, 0],
        [0, 3, 1, 3, 1, 3, 0],
        [0, 3, 1, 3, 1, 3, 0],
        [0, 3, 1, 3, 1, 3, 0],
        [0, 3, 1, 3, 1, 3, 0],
        [0, 0, 0, 0, 0, 0, 0],
    ]
    snap = [r[:] for r in grid]
    c4_b = ppem_calibrator.count_connected_components(grid, 4)
    c8_b = ppem_calibrator.count_connected_components(grid, 8)
    out = ppem_calibrator.crispen_gaps_only(grid)
    assert grid == snap
    assert ppem_calibrator.count_connected_components(out, 4) == c4_b
    assert ppem_calibrator.count_connected_components(out, 8) == c8_b


def test_cpfont_packer_raises_instead_of_reverting_on_component_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fam, fb = _make_family_and_fallbacks(tmp_path / "src")

    def _corrupt_crispen(levels: list[list[int]]) -> list[list[int]]:
        # Force-split every non-empty glyph from 2 components into 3 components
        return [[3, 0, 3, 0, 3]]

    monkeypatch.setattr(ppem_calibrator, "crispen_gaps_only", _corrupt_crispen)
    with pytest.raises(ValueError, match="connected components"):
        cpfont_packer.pack_cpfont_v4(fam, fb, [12], tmp_path / "out")


# ---------------------------------------------------------------------------
# F4: kern > 255 classes fail loudly, real GSUB subtables, CPSH v2 header
# ---------------------------------------------------------------------------


def test_extract_kern_tables_raises_on_gt_255_classes(tmp_path: Path) -> None:
    cps = list(range(0x0041, 0x0041 + 260)) + [0x0150, 0x0151]
    kern_pairs: dict[tuple[str, str], int] = {}
    for i, cp in enumerate(range(0x0041, 0x0041 + 260)):
        lg = chr(cp) if (0x41 <= cp <= 0x5A or 0x61 <= cp <= 0x7A) else f"uni{cp:04X}"
        # Distinct 2-column rows staying strictly inside signed int8 [-128, 127] after scaling.
        kern_pairs[(lg, "uni0150")] = -((i % 100) + 1)
        kern_pairs[(lg, "uni0151")] = -((i // 100) + 1)
    ttf = _make_ttf(tmp_path / "many_kern.ttf", codepoints=cps, kern_pairs=kern_pairs)
    with TTFont(ttf) as tf:
        with pytest.raises(ValueError, match="255"):
            cpfont_packer._extract_kern_tables(tf, set(cps), ppem=62)


def test_extract_ligatures_parses_gsub_type4_and_type7_with_all_standard_pairs(
    tmp_path: Path,
) -> None:
    fam, _ = _make_family_and_fallbacks(tmp_path / "src")
    base_cps = set(range(0x20, 0x7F))
    with TTFont(fam["Regular"]) as tf:
        pairs, unencoded = cpfont_packer._extract_ligatures(tf, base_cps)
        pair_map = dict(pairs)
        assert pair_map[((ord("f") << 16) | ord("f"))] == 0xFB00
        assert pair_map[((ord("f") << 16) | ord("i"))] == 0xFB01
        assert pair_map[((ord("f") << 16) | ord("l"))] == 0xFB02
        assert pair_map[((0xFB00 << 16) | ord("i"))] == 0xFB03
        assert pair_map[((0xFB00 << 16) | ord("l"))] == 0xFB04
        assert pair_map[((ord("s") << 16) | ord("t"))] == 0xFB06
        assert set(unencoded.keys()) == {0xFB00, 0xFB01, 0xFB02, 0xFB03, 0xFB04, 0xFB06}

        # Wrap LookupType 4 inside LookupType 7 ExtensionSubst and verify identical extraction
        lk = tf["GSUB"].table.LookupList.Lookup[0]
        orig_sub = lk.SubTable[0]
        ext = otTables.ExtensionSubst()
        ext.Format = 1
        ext.ExtensionLookupType = 4
        ext.ExtSubTable = orig_sub
        lk.LookupType = 7
        lk.SubTable = [ext]
        pairs_ext, unencoded_ext = cpfont_packer._extract_ligatures(tf, base_cps)
        assert pairs_ext == pairs
        assert unencoded_ext == unencoded


def test_cpsh_v2_header_roundtrips_calibrated_ppem(tmp_path: Path) -> None:
    fam, fb = _make_family_and_fallbacks(tmp_path / "src")
    written = cpfont_packer.pack_cpfont_v4(fam, fb, [12], tmp_path / "out")
    dec = cpfont_packer.decode_cpfont_v4(written[0])
    for st in dec["styles"]:
        assert st["shapingOffset"] > 0
        cpsh = st["cpshHeader"]
        assert cpsh["magic"] == b"CPSH"
        assert cpsh["version"] == 2
        assert cpsh["ppem26_6"] > 0
        assert cpsh["ppem26_6"] % 64 == 0


# ---------------------------------------------------------------------------
# F1: P0-3 real TTF parity decode catches bitmap/advance/kern tampering
# ---------------------------------------------------------------------------


def test_p0_3_release_parity_passes_and_catches_tampering(tmp_path: Path) -> None:
    fam, fb = _make_family_and_fallbacks(tmp_path / "src")
    out_dir = tmp_path / "cpfont"
    written = cpfont_packer.pack_cpfont_v4(fam, fb, [12], out_dir)
    cp_path = written[0]

    # 1. Clean release parity passes with real receipts
    qc_ok = tmp_path / "qc_ok"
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
            str(out_dir),
            "--source-dir",
            str(tmp_path / "src"),
            "--out",
            str(qc_ok),
        ]
    )
    assert rc == 0
    rep = json.loads((qc_ok / "qc_report.json").read_text(encoding="utf-8"))
    assert rep["parity_checked"] is True
    assert rep["all_passed"] is True
    entry = rep["fonts"][0]
    assert entry["parity_glyphs_checked"] > 100
    assert entry["parity_kern_pairs_checked"] > 0
    assert entry["bs_p2_3_ok"] is True
    assert entry["cpsh_v2_ok"] is True
    assert entry["dark_mode_polarity_checked"] is True
    assert entry["pair_collision_checked"] is True
    assert entry["euler_counter_parity_checked"] is True

    # 2. Tamper 1 bitmap byte -> P0-3 MUST fail
    orig_bytes = cp_path.read_bytes()
    dec = cpfont_packer.decode_cpfont_v4(cp_path)
    st0 = dec["styles"][0]
    g_a = st0["cpToGlyph"][ord("A")]
    bmp_pos = st0["bitmapBase"] + g_a["dataOffset"]
    tampered_bmp = bytearray(orig_bytes)
    tampered_bmp[bmp_pos] ^= 0xFF
    bad_bmp_dir = tmp_path / "bad_bmp"
    bad_bmp_dir.mkdir()
    (bad_bmp_dir / cp_path.name).write_bytes(bytes(tampered_bmp))
    rc_bmp = cli.main(
        [
            "qc", "--stage", "cpfont", "--tier", "release",
            "--recipe", "recipes/default.yaml",
            "--in", str(bad_bmp_dir), "--source-dir", str(tmp_path / "src"),
            "--out", str(tmp_path / "qc_bad_bmp"),
        ]
    )
    assert rc_bmp == 1
    rep_bmp = json.loads((tmp_path / "qc_bad_bmp" / "qc_report.json").read_text(encoding="utf-8"))
    assert rep_bmp["all_passed"] is False
    assert rep_bmp["fonts"][0]["parity_bitmap_mismatches"] >= 1

    # 3. Tamper advanceX by +1 fp4 unit -> P0-3 MUST fail
    glyph_idx_a = next(
        idx for idx, g in enumerate(st0["glyphs"]) if g is g_a
    )
    g_off = st0["dataOffset"] + st0["intervalCount"] * 12 + glyph_idx_a * 16
    tampered_adv = bytearray(orig_bytes)
    w, h, adv_x, lv, tv, dlen, doff = struct.unpack_from("<BBHhhH2xI", tampered_adv, g_off)
    struct.pack_into("<BBHhhH2xI", tampered_adv, g_off, w, h, adv_x + 1, lv, tv, dlen, doff)
    bad_adv_dir = tmp_path / "bad_adv"
    bad_adv_dir.mkdir()
    (bad_adv_dir / cp_path.name).write_bytes(bytes(tampered_adv))
    rc_adv = cli.main(
        [
            "qc", "--stage", "cpfont", "--tier", "release",
            "--recipe", "recipes/default.yaml",
            "--in", str(bad_adv_dir), "--source-dir", str(tmp_path / "src"),
            "--out", str(tmp_path / "qc_bad_adv"),
        ]
    )
    assert rc_adv == 1
    rep_adv = json.loads((tmp_path / "qc_bad_adv" / "qc_report.json").read_text(encoding="utf-8"))
    assert rep_adv["fonts"][0]["parity_advance_mismatches"] >= 1

    # 4. Tamper kernMatrix -> P0-3 MUST fail
    kmat_off = (
        st0["dataOffset"]
        + st0["intervalCount"] * 12
        + st0["glyphCount"] * 16
        + st0["kernLCount"] * 3
        + st0["kernRCount"] * 3
    )
    tampered_kern = bytearray(orig_bytes)
    tampered_kern[kmat_off] = (tampered_kern[kmat_off] + 5) % 127
    bad_kern_dir = tmp_path / "bad_kern"
    bad_kern_dir.mkdir()
    (bad_kern_dir / cp_path.name).write_bytes(bytes(tampered_kern))
    rc_kern = cli.main(
        [
            "qc", "--stage", "cpfont", "--tier", "release",
            "--recipe", "recipes/default.yaml",
            "--in", str(bad_kern_dir), "--source-dir", str(tmp_path / "src"),
            "--out", str(tmp_path / "qc_bad_kern"),
        ]
    )
    assert rc_kern == 1
    rep_kern = json.loads((tmp_path / "qc_bad_kern" / "qc_report.json").read_text(encoding="utf-8"))
    assert rep_kern["fonts"][0]["parity_kern_mismatches"] >= 1


def test_p0_3_release_parity_fails_closed_without_source_ttfs(tmp_path: Path) -> None:
    fam, fb = _make_family_and_fallbacks(tmp_path / "src")
    isolated = tmp_path / "alone" / "cpfont"
    cpfont_packer.pack_cpfont_v4(fam, fb, [12], isolated)

    qc_out = tmp_path / "qc_alone"
    rc = cli.main(
        [
            "qc", "--stage", "cpfont", "--tier", "release",
            "--recipe", "recipes/default.yaml",
            "--in", str(isolated),
            "--out", str(qc_out),
        ]
    )
    assert rc == 1
    rep = json.loads((qc_out / "qc_report.json").read_text(encoding="utf-8"))
    assert rep["parity_checked"] is False
    assert rep["all_passed"] is False


# ---------------------------------------------------------------------------
# F2: cli pack-cpfont honors recipe and invokes qc --stage cpfont --tier standard
# ---------------------------------------------------------------------------


def test_pack_cpfont_honors_recipe_and_invokes_standard_qc(tmp_path: Path) -> None:
    _make_family_and_fallbacks(tmp_path / "src")
    recipe_data = yaml.safe_load(Path("recipes/default.yaml").read_text(encoding="utf-8"))
    recipe_data["families"]["sans"]["options"] = {"cpfont_pt_sizes": [10, 12]}
    recipe_data["flags"]["enable_ligatures"] = False
    recipe_path = tmp_path / "custom.yaml"
    recipe_path.write_text(yaml.safe_dump(recipe_data), encoding="utf-8")

    out_dir = tmp_path / "out_cpfont"
    qc_out = tmp_path / "out_qc"
    rc = cli.main(
        [
            "pack-cpfont",
            "--recipe", str(recipe_path),
            "--in", str(tmp_path / "src" / "primary"),
            "--out", str(out_dir),
            "--qc-out", str(qc_out),
        ]
    )
    assert rc == 0
    packed = sorted(out_dir.glob("*.cpfont"))
    assert [p.name for p in packed] == ["RemTest-10pt.cpfont", "RemTest-12pt.cpfont"]
    assert list(out_dir.glob("*.ttf")) == []
    for p in packed:
        dec = cpfont_packer.decode_cpfont_v4(p)
        assert all(st["ligCount"] == 0 for st in dec["styles"])

    qc_rep = json.loads((qc_out / "qc_report.json").read_text(encoding="utf-8"))
    assert qc_rep["stage"] == "cpfont"
    assert qc_rep["tier"] == "standard"
    assert qc_rep["all_passed"] is True
    assert len(qc_rep["fonts"]) == 2
