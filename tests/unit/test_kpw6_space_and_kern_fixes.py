"""Regression tests for KPW6-P0-01/02 space widths and KPW6-P1-01 VF k, kerning."""

from __future__ import annotations

from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0
from fontTools.ttLib.tables.DefaultTable import DefaultTable
from fontTools.varLib import build as build_vf

from inkcap import release_validator, serif_patcher


def _rect_glyph() -> object:
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((450, 700))
    pen.lineTo((450, 0))
    pen.closePath()
    return pen.glyph()


def _build_serif_ttf(
    path: Path,
    *,
    style: str = "Regular",
    family: str = "Inkcap Serif",
    space_adv: int = 200,
    nbsp_adv: int = 200,
    u202f_adv: int | None = 200,
    upm: int = 1000,
    is_vf_stub: bool = False,
    italic_angle: float = 0.0,
    caret_run: int = 0,
    caret_rise: int = 1,
    include_gpos: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    order = [".notdef", "space", "nbspace", "k", "comma", "A", "a"]
    cmap = {
        0x0020: "space",
        0x00A0: "nbspace",
        0x006B: "k",
        0x002C: "comma",
        0x0041: "A",
        0x0061: "a",
    }
    if u202f_adv is not None:
        order.append("uni202F")
        cmap[0x202F] = "uni202F"
    if is_vf_stub:
        order.append("uni03CF")
        cmap[0x03CF] = "uni03CF"

    fb = FontBuilder(upm, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    rect = _rect_glyph()
    empty = TTGlyphPen(None).glyph()
    glyf_map = {
        ".notdef": rect,
        "space": empty,
        "nbspace": empty,
        "k": rect,
        "comma": rect,
        "A": rect,
        "a": rect,
    }
    hmtx_map = {
        ".notdef": (500, 50),
        "space": (space_adv, 0),
        "nbspace": (nbsp_adv, 0),
        "k": (500, 50),
        "comma": (250, 50),
        "A": (550, 50),
        "a": (500, 50),
    }
    if u202f_adv is not None:
        glyf_map["uni202F"] = empty
        hmtx_map["uni202F"] = (u202f_adv, 0)
    if is_vf_stub:
        glyf_map["uni03CF"] = rect
        hmtx_map["uni03CF"] = (500, 50)

    fb.setupGlyf(glyf_map)
    fb.setupHorizontalMetrics(hmtx_map)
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
    if not is_vf_stub:
        kern = newTable("kern")
        kern.version = 0
        sub = KernTable_format_0()
        sub.version = 0
        sub.coverage = 1
        sub.kernTable = {("A", "a"): -12}
        kern.kernTables = [sub]
        tt["kern"] = kern
    else:
        for tag in ("fvar", "STAT", "gvar"):
            tbl = DefaultTable(tag)
            tbl.data = b"\x00" * 16
            tt[tag] = tbl
    if include_gpos:
        gpos_tbl = newTable("GPOS")
        gpos_tbl.table = otTables.GPOS()
        gpos_tbl.table.Version = 0x00010000
        gpos_tbl.table.ScriptList = otTables.ScriptList()
        gpos_tbl.table.ScriptList.ScriptRecord = []
        gpos_tbl.table.FeatureList = otTables.FeatureList()
        gpos_tbl.table.FeatureList.FeatureRecord = []
        gpos_tbl.table.LookupList = otTables.LookupList()
        gpos_tbl.table.LookupList.Lookup = []
        tt["GPOS"] = gpos_tbl
    tt.save(path)
    return path


def test_normalize_serif_space_widths_upright_and_italic(tmp_path: Path) -> None:
    reg_path = _build_serif_ttf(tmp_path / "reg.ttf", style="Regular", space_adv=200, nbsp_adv=200)
    with TTFont(reg_path) as tt:
        updated = serif_patcher._normalize_serif_space_widths(tt, is_italic=False)
        assert updated == {"U+0020": 240, "U+00A0": 240}
        assert tt["hmtx"]["space"][0] == 240
        assert tt["hmtx"]["nbspace"][0] == 240

    ita_path = _build_serif_ttf(tmp_path / "ita.ttf", style="Italic", space_adv=190, nbsp_adv=190)
    with TTFont(ita_path) as tt:
        updated = serif_patcher._normalize_serif_space_widths(tt, is_italic=True)
        assert updated == {"U+0020": 255, "U+00A0": 255}
        assert tt["hmtx"]["space"][0] == 255
        assert tt["hmtx"]["nbspace"][0] == 255


def test_static_validator_rejects_narrow_and_inverted_serif_spaces(tmp_path: Path) -> None:
    bad_dir = tmp_path / "bad"
    _build_serif_ttf(
        bad_dir / "InkcapSerif-Regular.ttf",
        style="Regular",
        space_adv=200,
        u202f_adv=200,
    )
    _build_serif_ttf(
        bad_dir / "InkcapSerif-Italic.ttf",
        style="Italic",
        space_adv=190,
        u202f_adv=200,
        italic_angle=-8.2,
        caret_run=144,
        caret_rise=1000,
    )
    errs = release_validator._validate_static_folder(bad_dir, "xteink_vector_ttf")
    assert any("InkcapSerif-Regular.ttf" in e and "< minimum 23.0%" in e for e in errs)
    assert any("InkcapSerif-Regular.ttf" in e and "inverted space hierarchy" in e for e in errs)
    assert any("InkcapSerif-Italic.ttf" in e and "< minimum 24.5%" in e for e in errs)
    assert any("InkcapSerif-Italic.ttf" in e and "inverted space hierarchy" in e for e in errs)

    good_dir = tmp_path / "good"
    _build_serif_ttf(
        good_dir / "InkcapSerif-Regular.ttf",
        style="Regular",
        space_adv=240,
        nbsp_adv=240,
        u202f_adv=200,
    )
    _build_serif_ttf(
        good_dir / "InkcapSerif-Italic.ttf",
        style="Italic",
        space_adv=255,
        nbsp_adv=255,
        u202f_adv=200,
        italic_angle=-8.2,
        caret_run=144,
        caret_rise=1000,
    )
    assert release_validator._validate_static_folder(good_dir, "xteink_vector_ttf") == []


def test_k_comma_pair_pos_delta_applied_to_gpos_font(tmp_path: Path) -> None:
    path = _build_serif_ttf(
        tmp_path / "vf_gpos.ttf",
        style="Italic",
        family="Inkcap Serif VF",
        space_adv=255,
        include_gpos=True,
    )
    with TTFont(path) as tt:
        assert serif_patcher._lookup_existing_kern(tt, "k", "comma") == 0
        added = serif_patcher._append_pair_pos_delta_lookup(tt, {("k", "comma"): -24})
        assert added == 1
        assert serif_patcher._lookup_existing_kern(tt, "k", "comma") == -24


def test_variable_validator_checks_instantiated_opsz_wght_space_floor(tmp_path: Path) -> None:
    from fontTools.designspaceLib import AxisDescriptor, DesignSpaceDocument, SourceDescriptor

    masters_dir = tmp_path / "masters"
    vf_dir = tmp_path / "koreader_variable"
    vf_dir.mkdir(parents=True)

    # Default (opsz=12, wght=400) has 255u, but opsz=72 has 180u so opsz=16 dips slightly
    # or wght=700 collapses to 190u -> validator must catch instantiated collapse!
    specs = [
        ("m_opsz12_w400.ttf", 12, 400, 255),
        ("m_opsz12_w700.ttf", 12, 700, 190),
        ("m_opsz72_w400.ttf", 72, 400, 255),
        ("m_opsz72_w700.ttf", 72, 700, 190),
    ]
    ds = DesignSpaceDocument()
    opsz_ax = AxisDescriptor()
    opsz_ax.name = "Optical Size"
    opsz_ax.tag = "opsz"
    opsz_ax.minimum = 12
    opsz_ax.default = 12
    opsz_ax.maximum = 72
    ds.addAxis(opsz_ax)

    wght_ax = AxisDescriptor()
    wght_ax.name = "Weight"
    wght_ax.tag = "wght"
    wght_ax.minimum = 400
    wght_ax.default = 400
    wght_ax.maximum = 700
    ds.addAxis(wght_ax)

    for fname, opsz, wght, sp in specs:
        fpath = _build_serif_ttf(
            masters_dir / fname,
            style="Italic",
            family="Inkcap Serif VF",
            space_adv=sp,
            nbsp_adv=sp,
            u202f_adv=200,
            italic_angle=-8.2,
            caret_run=144,
            caret_rise=1000,
        )
        with TTFont(fpath) as t:
            t.getBestCmap()[0x03CF] = "A"
            for sub in t["cmap"].tables:
                if sub.format in (4, 12):
                    sub.cmap[0x03CF] = "A"
            t.save(fpath)
        src = SourceDescriptor()
        src.path = str(fpath)
        src.location = {"Optical Size": opsz, "Weight": wght}
        src.familyName = "Inkcap Serif VF"
        src.styleName = "Italic"
        ds.addSource(src)

    vf_font, _model, _master_ttfs = build_vf(ds)
    vf_path = vf_dir / "InkcapSerifVF-Italic[opsz,wght].ttf"
    vf_font.save(vf_path)

    errs = release_validator._validate_variable_folder(vf_dir)
    assert any("opsz=16,wght=700" in e and "< minimum 24.5%" in e for e in errs)
    assert any("opsz=16,wght=700" in e and "inverted space hierarchy" in e for e in errs)
