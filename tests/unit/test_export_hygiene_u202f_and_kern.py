"""Unit tests for Slice 6 U+202F synthesis and Format 0 kern cap projection."""

from __future__ import annotations

from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables

from inkcap import config_io, export_pipeline, fea_and_audit

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"


def _rect_glyph(width: int, y_min: int, y_max: int):
    pen = TTGlyphPen(None)
    pen.moveTo((50, y_min))
    pen.lineTo((max(90, width - 50), y_min))
    pen.lineTo((max(90, width - 50), y_max))
    pen.lineTo((50, y_max))
    pen.closePath()
    return pen.glyph()


def _build_font_without_u202f(out_path: Path, add_non_bmp: bool = False) -> Path:
    glyph_order = [".notdef", "space", "nbspace", "shy", "A", "Agrave", "a", "f", "i", "fi"]
    cmap: dict[int, str] = {
        0x0020: "space",
        0x00A0: "nbspace",
        0x00AD: "shy",
        0x0041: "A",
        0x00C0: "Agrave",
        0x0061: "a",
        0x0066: "f",
        0x0069: "i",
        0xFB01: "fi",
    }
    if add_non_bmp:
        glyph_order.append("u1F600")
        cmap[0x1F600] = "u1F600"

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)
    glyf = {
        ".notdef": _rect_glyph(500, 0, 700),
        "space": TTGlyphPen(None).glyph(),
        "nbspace": TTGlyphPen(None).glyph(),
        # Deliberately give soft hyphen visible contours to verify cleanup.
        "shy": _rect_glyph(200, 200, 260),
        "A": _rect_glyph(600, 0, 700),
        "Agrave": _rect_glyph(600, 0, 860),
        "a": _rect_glyph(500, 0, 520),
        "f": _rect_glyph(280, 0, 720),
        "i": _rect_glyph(260, 0, 720),
        "fi": _rect_glyph(520, 0, 720),
    }
    metrics = {
        ".notdef": (500, 50),
        "space": (310, 0),
        # Deliberately mismatch nbspace advance vs space advance.
        "nbspace": (420, 0),
        "shy": (0, 0),
        "A": (600, 50),
        "Agrave": (600, 50),
        "a": (500, 50),
        "f": (280, 50),
        "i": (260, 50),
        "fi": (520, 50),
    }
    if add_non_bmp:
        glyf["u1F600"] = _rect_glyph(500, 0, 500)
        metrics["u1F600"] = (500, 50)

    fb.setupGlyf(glyf)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=900, descent=-200, lineGap=0)
    fb.setupNameTable(
        {
            "familyName": "TestSans",
            "styleName": "Regular",
            "uniqueFontIdentifier": "TestSans Regular 1.000",
            "fullName": "TestSans Regular",
            "version": "Version 1.000",
            "psName": "TestSans-Regular",
        }
    )
    fb.setupOS2(
        sTypoAscender=900,
        sTypoDescender=-200,
        sTypoLineGap=0,
        usWinAscent=900,
        usWinDescent=200,
        sxHeight=520,
        sCapHeight=700,
        usWeightClass=400,
        fsSelection=0x80,
    )
    fb.setupPost(formatType=3.0)
    fb.setupHead(fontRevision=1.0, created=3816230400, modified=3816230400, macStyle=0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fb.font.recalcTimestamp = False
    fb.font.save(out_path)
    fb.font.close()
    return out_path


def test_export_synthesizes_u202f_and_normalizes_nbsp_and_shy(tmp_path: Path) -> None:
    recipe = config_io.read_recipe_file(DEFAULT_RECIPE_PATH)
    patched = tmp_path / "patched"
    exported = tmp_path / "exported"
    _build_font_without_u202f(patched / "TestSans-Regular.ttf", add_non_bmp=True)

    report = export_pipeline.run_export_dag(patched, exported, recipe, profile_id="xteink_vector")
    assert report["all_passed"] is True
    font_entry = report["fonts"][0]
    ratio = font_entry["u202f_advance_upm_ratio"]
    assert ratio is not None
    assert fea_and_audit.U202F_ADVANCE_MIN <= ratio <= fea_and_audit.U202F_ADVANCE_MAX
    assert ratio == 0.20

    with TTFont(exported / "TestSans-Regular.ttf") as font:
        cmap4 = font["cmap"].getcmap(3, 1)
        cmap12 = font["cmap"].getcmap(3, 10)
        assert cmap4 is not None
        assert 0x202F in cmap4.cmap
        assert cmap12 is not None
        assert 0x202F in cmap12.cmap
        gname = cmap4.cmap[0x202F]
        assert gname == "uni202F"
        assert font["glyf"][gname].numberOfContours == 0
        assert font["hmtx"].metrics[gname][0] == 200

        # U+00A0 matches U+0020 advance
        space_adv = font["hmtx"].metrics[cmap4.cmap[0x0020]][0]
        nbsp_adv = font["hmtx"].metrics[cmap4.cmap[0x00A0]][0]
        assert nbsp_adv == space_adv == 310

        # U+00AD has zero visible contours
        shy_name = cmap4.cmap[0x00AD]
        assert font["glyf"][shy_name].numberOfContours == 0


def test_sync_legacy_kern_format0_cap_uses_top_magnitude_projection(tmp_path: Path) -> None:
    recipe = config_io.read_recipe_file(DEFAULT_RECIPE_PATH)
    src = _build_font_without_u202f(tmp_path / "kern_cap.ttf")

    # Build a synthetic GPOS PairPos Format 2 table with > 10,920 non-zero pairs.
    # 110 left glyphs x 100 right glyphs = 11,000 non-zero pairs.
    left_count = 110
    right_count = 100
    with TTFont(src) as font:
        glyph_order = list(font.getGlyphOrder())
        left_names = [f"L{i:03d}" for i in range(left_count)]
        right_names = [f"R{j:03d}" for j in range(right_count)]
        for name in left_names + right_names:
            glyph_order.append(name)
            font["glyf"][name] = _rect_glyph(400, 0, 500)
            font["hmtx"].metrics[name] = (400, 50)
        font.setGlyphOrder(glyph_order)
        font["maxp"].numGlyphs = len(glyph_order)

        sub = otTables.PairPos()
        sub.Format = 2
        sub.ValueFormat1 = 4  # XAdvance
        sub.ValueFormat2 = 0
        cov = otTables.Coverage()
        cov.glyphs = left_names
        sub.Coverage = cov

        cd1 = otTables.ClassDef()
        cd1.classDefs = {name: idx + 1 for idx, name in enumerate(left_names)}
        sub.ClassDef1 = cd1
        cd2 = otTables.ClassDef()
        cd2.classDefs = {name: idx + 1 for idx, name in enumerate(right_names)}
        sub.ClassDef2 = cd2

        # Row 0 unused (class 0 not in coverage), rows 1..110 carry distinct magnitudes.
        c1_records = []
        expected_pairs: dict[tuple[str, str], int] = {}
        for i in range(left_count + 1):
            rec1 = otTables.Class1Record()
            c2_records = []
            for j in range(right_count + 1):
                rec2 = otTables.Class2Record()
                vr = otTables.ValueRecord()
                if i >= 1 and j >= 1:
                    val = -(i + (j % 5))
                    vr.XAdvance = val
                    expected_pairs[(left_names[i - 1], right_names[j - 1])] = val
                else:
                    vr.XAdvance = 0
                rec2.Value1 = vr
                c2_records.append(rec2)
            rec1.Class2Record = c2_records
            c1_records.append(rec1)
        sub.Class1Record = c1_records
        sub.Class1Count = left_count + 1
        sub.Class2Count = right_count + 1

        lookup = otTables.Lookup()
        lookup.LookupType = 2
        lookup.LookupFlag = 0
        lookup.SubTable = [sub]

        ll = otTables.LookupList()
        ll.Lookup = [lookup]
        gpos_tbl = newTable("GPOS")
        gpos_tbl.table = otTables.GPOS()
        gpos_tbl.table.Version = 0x00010000
        gpos_tbl.table.ScriptList = otTables.ScriptList()
        gpos_tbl.table.ScriptList.ScriptRecord = []
        gpos_tbl.table.FeatureList = otTables.FeatureList()
        gpos_tbl.table.FeatureList.FeatureRecord = []
        gpos_tbl.table.LookupList = ll
        font["GPOS"] = gpos_tbl

        count, raw_bytes, synced, zero_mask, truncated = export_pipeline._sync_legacy_kern(
            font, recipe
        )
        assert count == fea_and_audit.KERN_FORMAT0_MAX_PAIRS
        assert raw_bytes <= fea_and_audit.KERN_FORMAT0_MAX_BYTES
        assert synced is True
        assert zero_mask is False
        assert truncated is True

        kern_map = font["kern"].kernTables[0].kernTable
        expected_top = dict(
            sorted(expected_pairs.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[
                : fea_and_audit.KERN_FORMAT0_MAX_PAIRS
            ]
        )
        assert kern_map == expected_top
        assert all(val != 0 and expected_pairs[pair] == val for pair, val in kern_map.items())
