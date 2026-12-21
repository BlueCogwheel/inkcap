"""Regression tests for Slice 12 Option A: real VF gvar & distinct static optical profiles."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.otlLib.builder import buildStatTable
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import newTable
from fontTools.ttLib.tables._f_v_a_r import Axis

from inkcap.release_validator import (
    STATIC_FOLDERS,
    validate_release_isolation,
)


def _make_cpfont_header() -> bytes:
    return struct.pack("<8sHHB19x", b"CPFONT\x00\x00", 4, 1, 4)


def _write_ttf(
    path: Path,
    family_name: str,
    subfamily_name: str,
    *,
    weight_class: int = 400,
    fs_selection: int = 0x0040,
    mac_style: int = 0,
    rect_width: int = 400,
    include_fvar: bool = False,
    include_stat: bool = False,
    include_gvar: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A", "a"])
    fb.setupCharacterMap({0x0020: "space", 0x0041: "A", 0x0061: "a"})

    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((50 + rect_width, 700))
    pen.lineTo((50 + rect_width, 0))
    pen.closePath()
    rect = pen.glyph()
    empty = TTGlyphPen(None).glyph()

    fb.setupGlyf({".notdef": rect, "space": empty, "A": rect, "a": rect})
    fb.setupHorizontalMetrics(
        {".notdef": (500, 50), "space": (250, 0), "A": (550, 50), "a": (500, 50)}
    )
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    ps_name = f"{family_name.replace(' ', '')}-{subfamily_name.replace(' ', '')}"
    fb.setupNameTable(
        {
            "familyName": family_name,
            "styleName": subfamily_name,
            "fullName": f"{family_name} {subfamily_name}",
            "psName": ps_name,
        }
    )
    fb.setupOS2(usWeightClass=weight_class, fsSelection=fs_selection | 0x0080)
    fb.setupPost()
    tt = fb.font
    tt["head"].macStyle = mac_style
    if "italic" in subfamily_name.lower():
        angle = 8.2 if "serif" in family_name.lower() else 12.0
        tt["post"].italicAngle = -angle
        tt["hhea"].caretSlopeRise = 1000
        tt["hhea"].caretSlopeRun = round(
            1000 * __import__("math").tan(__import__("math").radians(angle))
        )
    else:
        tt["post"].italicAngle = 0.0
        tt["hhea"].caretSlopeRise = 1
        tt["hhea"].caretSlopeRun = 0
    if not include_fvar:
        kern = newTable("kern")
        kern.version = 0
        subtable = __import__(
            "fontTools.ttLib.tables._k_e_r_n", fromlist=["KernTable_format_0"]
        ).KernTable_format_0()
        subtable.version = 0
        subtable.coverage = 1
        subtable.kernTable = {("A", "a"): -10}
        kern.kernTables = [subtable]
        tt["kern"] = kern

    if include_fvar:
        tt["name"].setName("Weight", 256, 3, 1, 0x409)
        fvar = newTable("fvar")
        axis = Axis()
        axis.axisTag = "wght"
        axis.minValue = 400.0
        axis.defaultValue = 400.0
        axis.maxValue = 700.0
        axis.axisNameID = 256
        fvar.axes = [axis]
        tt["fvar"] = fvar

    if include_stat:
        buildStatTable(
            tt,
            [
                {
                    "tag": "wght",
                    "name": "Weight",
                    "values": [
                        {"value": 400, "name": "Regular", "flags": 0x2},
                        {"value": 700, "name": "Bold"},
                    ],
                }
            ],
        )

    if include_gvar:
        gvar = newTable("gvar")
        gvar.version = 1
        gvar.reserved = 0
        gvar.variations = {}
        tt["gvar"] = gvar

    tt.save(path)
    return path


def _build_option_a_valid_tree(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    profile_widths = {
        "xteink_vector_ttf": 400,
        "carta_1300_static": 360,
        "kaleido_3_heavy_static": 440,
    }
    cuts = (
        ("Regular", 400, 0x0040, 0),
        ("Bold", 700, 0x0020, 1),
        ("Italic", 400, 0x0001, 2),
        ("Bold Italic", 700, 0x0021, 3),
    )
    for folder in STATIC_FOLDERS:
        for style, weight, fs_sel, mac_style in cuts:
            tag = style.replace(" ", "")
            _write_ttf(
                root / folder / f"InkcapSans-{tag}.ttf",
                "Inkcap Sans",
                style,
                weight_class=weight,
                fs_selection=fs_sel,
                mac_style=mac_style,
                rect_width=profile_widths[folder],
            )
    cp_dir = root / "xteink_cpfont_v4"
    cp_dir.mkdir(parents=True, exist_ok=True)
    (cp_dir / "InkcapSans_12.cpfont").write_bytes(_make_cpfont_header() + b"\x00" * 32)
    _write_ttf(
        root / "koreader_variable" / "InkcapSansVF[wght].ttf",
        "Inkcap Sans VF",
        "Regular",
        include_fvar=True,
        include_stat=True,
        include_gvar=True,
    )
    (root / "OFL.txt").write_text("SIL OPEN FONT LICENSE Version 1.1\n", encoding="utf-8")
    (root / "CERTIFICATION.md").write_text(
        "# Inkcap Self-Attestation\n"
        "Self-attestation report.\n\n"
        "| Check | Issuing Organism |\n"
        "| --- | --- |\n"
        "| SLSA Provenance | OpenSSF / Linux Foundation |\n",
        encoding="utf-8",
    )
    (root / "specimen_vector.html").write_text("<html></html>\n", encoding="utf-8")
    (root / "HARDWARE_EVAL_CHECKLIST.md").write_text("# Checklist\n", encoding="utf-8")
    (root / "certification_report.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    return root


def test_option_a_accepts_real_gvar_and_distinct_profiles(tmp_path: Path) -> None:
    root = _build_option_a_valid_tree(tmp_path / "release")
    assert validate_release_isolation(root) == []


def test_option_a_rejects_variable_font_without_gvar(tmp_path: Path) -> None:
    root = _build_option_a_valid_tree(tmp_path / "release")
    _write_ttf(
        root / "koreader_variable" / "InkcapSansVF[wght].ttf",
        "Inkcap Sans VF",
        "Regular",
        include_fvar=True,
        include_stat=True,
        include_gvar=False,
    )
    errors = validate_release_isolation(root)
    assert any("gvar" in e.lower() for e in errors)


def test_option_a_rejects_duplicate_static_profiles(tmp_path: Path) -> None:
    root = _build_option_a_valid_tree(tmp_path / "release")
    # Overwrite carta_1300_static with exact bytes from xteink_vector_ttf
    for src in (root / "xteink_vector_ttf").glob("*.ttf"):
        (root / "carta_1300_static" / src.name).write_bytes(src.read_bytes())
    errors = validate_release_isolation(root)
    assert any("duplicate static optical profile" in e.lower() for e in errors)
    assert any("carta_1300_static" in e and "xteink_vector_ttf" in e for e in errors)


@pytest.mark.parametrize(
    "missing_pair",
    [
        ("carta_1300_static", "kaleido_3_heavy_static"),
        ("xteink_vector_ttf", "kaleido_3_heavy_static"),
    ],
)
def test_option_a_rejects_any_duplicate_static_pair(
    tmp_path: Path, missing_pair: tuple[str, str]
) -> None:
    root = _build_option_a_valid_tree(tmp_path / "release")
    src_name, dst_name = missing_pair
    for src in (root / src_name).glob("*.ttf"):
        (root / dst_name / src.name).write_bytes(src.read_bytes())
    errors = validate_release_isolation(root)
    assert any("duplicate static optical profile" in e.lower() for e in errors)
