"""Regression tests for X4 Pro P0/P1/P2 fixes and fail-closed release validator guards."""

from __future__ import annotations

import math
import struct
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0

from inkcap import cpfont_qc, release_validator, serif_patcher, variant_profiles


def _cpfont_header() -> bytes:
    return struct.pack("<8sHHB19x", b"CPFONT\x00\x00", 4, 1, 4)


def _write_static_ttf(
    path: Path,
    family: str,
    style: str,
    *,
    italic_angle: float = 0.0,
    caret_run: int = 0,
    caret_rise: int = 1,
    include_kern: bool = True,
    gsub_bytes: bytes | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A", "a"])
    fb.setupCharacterMap({0x0020: "space", 0x0041: "A", 0x0061: "a"})
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((450, 700))
    pen.lineTo((450, 0))
    pen.closePath()
    rect = pen.glyph()
    empty = TTGlyphPen(None).glyph()
    fb.setupGlyf({".notdef": rect, "space": empty, "A": rect, "a": rect})
    fb.setupHorizontalMetrics(
        {".notdef": (500, 50), "space": (250, 0), "A": (550, 50), "a": (500, 50)}
    )
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    weight_map = {
        "Regular": (400, 0x0040, 0),
        "Bold": (700, 0x0020, 1),
        "Italic": (400, 0x0001, 2),
        "Bold Italic": (700, 0x0021, 3),
    }
    weight, fs_sel, mac_style = weight_map[style]
    ps_name = f"{family.replace(' ', '')}-{style.replace(' ', '')}"
    fb.setupNameTable(
        {
            "familyName": family,
            "styleName": style,
            "fullName": f"{family} {style}",
            "psName": ps_name,
        }
    )
    fb.setupOS2(usWeightClass=weight, fsSelection=fs_sel | 0x0080)
    fb.setupPost()
    tt = fb.font
    tt["head"].macStyle = mac_style
    tt["post"].italicAngle = italic_angle
    tt["hhea"].caretSlopeRun = caret_run
    tt["hhea"].caretSlopeRise = caret_rise
    if include_kern:
        kern = newTable("kern")
        kern.version = 0
        sub = KernTable_format_0()
        sub.version = 0
        sub.coverage = 1
        sub.kernTable = {("A", "a"): -12}
        kern.kernTables = [sub]
        tt["kern"] = kern
    if gsub_bytes is not None:
        raw_tbl = newTable("GSUB")
        raw_tbl.data = gsub_bytes
        tt.reader = None
        tt.tables["GSUB"] = raw_tbl
        # Replace save-time serialization by storing raw bytes via custom table
    tt.save(path)
    return path


def test_cpfont_filename_regex_rejects_hyphenated_and_out_of_range(tmp_path: Path) -> None:
    cp_dir = tmp_path / "xteink_cpfont_v4"
    cp_dir.mkdir(parents=True)
    for bad in ("InkcapSerif-12pt.cpfont", "InkcapSerif_0.cpfont", "InkcapSerif_256.cpfont"):
        (cp_dir / bad).write_bytes(_cpfont_header() + b"\x00" * 32)
    errs = release_validator._validate_cpfont_folder(cp_dir)
    assert len(errs) == 3
    assert all("Invalid .cpfont filename" in e for e in errs)


def test_cpfont_filename_regex_accepts_canonical_names(tmp_path: Path) -> None:
    cp_dir = tmp_path / "xteink_cpfont_v4"
    cp_dir.mkdir(parents=True)
    for good in ("InkcapSerif_8.cpfont", "InkcapSans_12.cpfont", "InkcapMono_18.cpfont"):
        (cp_dir / good).write_bytes(_cpfont_header() + b"\x00" * 32)
    assert release_validator._validate_cpfont_folder(cp_dir) == []
    assert cpfont_qc._parse_cpfont_filename(Path("InkcapSerif_12.cpfont")) == ("InkcapSerif", 12)
    assert cpfont_qc._parse_cpfont_filename(Path("InkcapSerif-12pt.cpfont")) == (
        "InkcapSerif-12pt",
        0,
    )


def test_static_validator_rejects_shallow_italic_caret_mismatch_and_missing_kern(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "xteink_vector_ttf"
    _write_static_ttf(
        folder / "InkcapSerif-Italic.ttf",
        "Inkcap Serif",
        "Italic",
        italic_angle=-2.0,
        caret_run=35,
        caret_rise=1000,
        include_kern=False,
    )
    _write_static_ttf(
        folder / "InkcapSans-Italic.ttf",
        "Inkcap Sans",
        "Italic",
        italic_angle=-8.0,
        caret_run=50,
        caret_rise=1000,
        include_kern=True,
    )
    errs = release_validator._validate_static_folder(folder, "xteink_vector_ttf")
    assert any("missing required legacy 'kern' table" in e for e in errs)
    assert any("InkcapSerif-Italic.ttf" in e and "< 6.0 deg" in e for e in errs)
    assert any("InkcapSans-Italic.ttf" in e and "< 10.0 deg" in e for e in errs)
    assert any("caret slope" in e and "disagrees" in e for e in errs)


def test_static_validator_rejects_profile_suffix_family_name(tmp_path: Path) -> None:
    folder = tmp_path / "xteink_vector_ttf"
    _write_static_ttf(folder / "InkcapSerif-Regular.ttf", "InkcapSerif-TTF", "Regular")
    errs = release_validator._validate_static_folder(folder, "xteink_vector_ttf")
    assert any("forbidden profile/test suffix" in e for e in errs)


def test_optical_profile_ladder_and_serif_defaults() -> None:
    carta = variant_profiles.STATIC_OPTICAL_PROFILES["carta_1300_static"]
    xteink = variant_profiles.STATIC_OPTICAL_PROFILES["xteink_vector_ttf"]
    kaleido = variant_profiles.STATIC_OPTICAL_PROFILES["kaleido_3_heavy_static"]
    assert carta == (390, 660)
    assert xteink == (420, 700)
    assert kaleido == (460, 730)
    assert carta[0] < xteink[0] < kaleido[0]
    assert carta[1] < xteink[1] < kaleido[1]
    assert 8.0 <= serif_patcher._DEFAULT_THETA_EFF_DEG <= 8.5


def test_static_validator_accepts_properly_slanted_italic_with_kern(tmp_path: Path) -> None:
    folder = tmp_path / "xteink_vector_ttf"
    run_serif = round(1000 * math.tan(math.radians(8.2)))
    _write_static_ttf(
        folder / "InkcapSerif-Italic.ttf",
        "Inkcap Serif",
        "Italic",
        italic_angle=-8.2,
        caret_run=run_serif,
        caret_rise=1000,
        include_kern=True,
    )
    run_sans = round(1000 * math.tan(math.radians(12.0)))
    _write_static_ttf(
        folder / "InkcapSans-Italic.ttf",
        "Inkcap Sans",
        "Italic",
        italic_angle=-12.0,
        caret_run=run_sans,
        caret_rise=1000,
        include_kern=True,
    )
    assert release_validator._validate_static_folder(folder, "xteink_vector_ttf") == []


def test_serif_kern_deltas_include_k_comma(tmp_path: Path) -> None:
    path = _write_static_ttf(tmp_path / "probe.ttf", "Inkcap Serif", "Regular")
    with TTFont(path) as tt:
        deltas = serif_patcher._build_literata_kern_deltas(tt, is_italic=False)
        assert deltas.get(("k", "comma")) == -24


def _write_vf_ttf(
    path: Path,
    family: str,
    style: str,
    *,
    italic_angle: float = 0.0,
    caret_run: int = 0,
    caret_rise: int = 1,
    include_03cf: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    order = [".notdef", "space", "A", "a"]
    cmap = {0x0020: "space", 0x0041: "A", 0x0061: "a"}
    if include_03cf:
        order.append("uni03CF")
        cmap[0x03CF] = "uni03CF"
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((450, 700))
    pen.lineTo((450, 0))
    pen.closePath()
    rect = pen.glyph()
    empty = TTGlyphPen(None).glyph()
    glyf_map = {".notdef": rect, "space": empty, "A": rect, "a": rect}
    hmtx_map = {".notdef": (500, 50), "space": (250, 0), "A": (550, 50), "a": (500, 50)}
    if include_03cf:
        glyf_map["uni03CF"] = rect
        hmtx_map["uni03CF"] = (500, 50)
    fb.setupGlyf(glyf_map)
    fb.setupHorizontalMetrics(hmtx_map)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable(
        {
            "familyName": family,
            "styleName": style,
            "fullName": f"{family} {style}",
            "psName": f"{family.replace(' ', '')}-{style.replace(' ', '')}",
        }
    )
    fb.setupOS2()
    fb.setupPost()
    tt = fb.font
    tt["post"].italicAngle = italic_angle
    tt["hhea"].caretSlopeRun = caret_run
    tt["hhea"].caretSlopeRise = caret_rise
    from fontTools.ttLib.tables.DefaultTable import DefaultTable

    for tag in ("fvar", "STAT", "gvar"):
        tbl = DefaultTable(tag)
        tbl.data = b"\x00" * 16
        tt[tag] = tbl
    tt.save(path)
    return path


def test_variable_validator_rejects_shallow_serif_italic_and_missing_03cf(
    tmp_path: Path,
) -> None:
    vf_dir = tmp_path / "koreader_variable"
    _write_vf_ttf(
        vf_dir / "InkcapSerifVF-Italic[opsz,wght].ttf",
        "Inkcap Serif VF",
        "Italic",
        italic_angle=-2.0,
        caret_run=35,
        caret_rise=1000,
        include_03cf=False,
    )
    _write_vf_ttf(
        vf_dir / "InkcapSerifVF[opsz,wght].ttf",
        "Inkcap Serif VF",
        "Regular",
        italic_angle=0.0,
        caret_run=0,
        caret_rise=1,
        include_03cf=False,
    )
    errs = release_validator._validate_variable_folder(vf_dir)
    assert any("InkcapSerifVF-Italic" in e and "< 6.0 deg" in e for e in errs)
    assert sum("missing required U+03CF" in e for e in errs) == 2


def test_variable_validator_accepts_patched_serif_vfs(tmp_path: Path) -> None:
    vf_dir = tmp_path / "koreader_variable"
    run_serif = round(118 * math.tan(math.radians(8.2)))
    _write_vf_ttf(
        vf_dir / "InkcapSerifVF-Italic[opsz,wght].ttf",
        "Inkcap Serif VF",
        "Italic",
        italic_angle=-8.2,
        caret_run=run_serif,
        caret_rise=118,
        include_03cf=True,
    )
    _write_vf_ttf(
        vf_dir / "InkcapSerifVF[opsz,wght].ttf",
        "Inkcap Serif VF",
        "Regular",
        italic_angle=0.0,
        caret_run=0,
        caret_rise=1,
        include_03cf=True,
    )
    assert release_validator._validate_variable_folder(vf_dir) == []
