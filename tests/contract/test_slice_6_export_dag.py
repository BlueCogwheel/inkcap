"""Blind contract tests for Slice 6: 5-Stage Deterministic Export DAG & Hygiene."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from inkcap.config_io import read_recipe_file
from inkcap.export_pipeline import run_export_dag
from inkcap.fea_and_audit import (
    expected_ribbi_metadata,
    lint_fea_rules,
    run_cleanroom_font_audit,
)
from inkcap.vertical_metrics import compute_gf_vertical_metrics

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"

EXPECTED_DAG_STAGES = [
    "validate_audit",
    "normalize_outlines",
    "compile_features",
    "build_binary",
    "hint_and_qa",
]

FIXED_EPOCH = 3816230400  # Deterministic Mac-epoch timestamp (2025-01-01T00:00:00Z)
GASP_GRIDFIT = 0x0001
GASP_DOGRAY = 0x0002
GASP_SYMMETRIC_SMOOTHING = 0x0008
STATIC_FORBIDDEN_TABLES = {"STAT", "fvar", "avar", "gvar", "HVAR", "MVAR", "VVAR"}
STRIPPED_HINT_TABLES = {"cvt ", "fpgm", "prep", "hdmx", "LTSH", "VDMX"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rect_glyph(width: int, y_min: int, y_max: int, lsb: int = 50, rsb: int = 50):
    pen = TTGlyphPen(None)
    right = max(lsb + 40, width - rsb)
    pen.moveTo((lsb, y_min))
    pen.lineTo((right, y_min))
    pen.lineTo((right, y_max))
    pen.lineTo((lsb, y_max))
    pen.closePath()
    return pen.glyph()


def _build_synthetic_ttf(
    out_path: Path,
    family_name: str = "Inkcap Sans",
    style_name: str = "Regular",
    weight_class: int = 400,
    is_italic: bool = False,
) -> Path:
    """Create a minimal deterministic TrueType font covering Slice 6 glyphs."""
    glyph_order = [
        ".notdef",
        "space",
        "A",
        "a",
        "Agrave",
        "f",
        "i",
        "l",
        "fi",
        "fl",
        "n",
        "o",
        "e",
        "c",
        "zero",
        "nbspace",
        "nnarrowspace",
        "uni00AD",
        "uni1E9E",
    ]
    cmap = {
        0x0020: "space",
        0x0041: "A",
        0x0061: "a",
        0x00C0: "Agrave",
        0x0066: "f",
        0x0069: "i",
        0x006C: "l",
        0xFB01: "fi",
        0xFB02: "fl",
        0x006E: "n",
        0x006F: "o",
        0x0065: "e",
        0x0063: "c",
        0x0030: "zero",
        0x00A0: "nbspace",
        0x202F: "nnarrowspace",
        0x00AD: "uni00AD",
        0x1E9E: "uni1E9E",
    }

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)

    glyf: dict = {}
    metrics: dict[str, tuple[int, int]] = {}
    for gname in glyph_order:
        if gname == "space":
            glyf[gname] = TTGlyphPen(None).glyph()
            metrics[gname] = (300, 0)
        elif gname == "nbspace":
            glyf[gname] = TTGlyphPen(None).glyph()
            metrics[gname] = (300, 0)
        elif gname == "nnarrowspace":
            glyf[gname] = TTGlyphPen(None).glyph()
            metrics[gname] = (200, 0)
        elif gname == "uni00AD":
            glyf[gname] = TTGlyphPen(None).glyph()
            metrics[gname] = (0, 0)
        elif gname == "Agrave":
            glyf[gname] = _rect_glyph(600, 0, 860)
            metrics[gname] = (600, 50)
        elif gname in {"A", "uni1E9E"}:
            glyf[gname] = _rect_glyph(600, 0, 700)
            metrics[gname] = (600, 50)
        elif gname in {"fi", "fl"}:
            glyf[gname] = _rect_glyph(520, 0, 720)
            metrics[gname] = (520, 50)
        elif gname in {"f", "i", "l"}:
            glyf[gname] = _rect_glyph(280, 0, 720)
            metrics[gname] = (280, 50)
        else:
            glyf[gname] = _rect_glyph(500, 0, 520)
            metrics[gname] = (500, 50)

    fb.setupGlyf(glyf)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=900, descent=-200, lineGap=0)
    fb.setupNameTable(
        {
            "familyName": family_name,
            "styleName": style_name,
            "uniqueFontIdentifier": f"{family_name} {style_name} 1.000",
            "fullName": f"{family_name} {style_name}",
            "version": "Version 1.000",
            "psName": f"{family_name.replace(' ', '')}-{style_name.replace(' ', '')}",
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
        usWeightClass=weight_class,
        fsSelection=(0x80 | (0x01 if is_italic else 0x00)),
    )
    fb.setupPost(formatType=3.0)
    fb.setupHead(
        fontRevision=1.0,
        created=FIXED_EPOCH,
        modified=FIXED_EPOCH,
        macStyle=0x02 if is_italic else 0x00,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fb.font.recalcTimestamp = False
    fb.font.save(out_path)
    fb.font.close()
    return out_path


# ---------------------------------------------------------------------------
# 1. Vertical Metrics Contracts (GF Rule 8/9/10 & Canaries)
# ---------------------------------------------------------------------------


def test_vertical_metrics_canary_upm_1000_20pct() -> None:
    """Scenario ID: AS-1 / Canary 1: UPM=1000, line_gap_pct=20, cap_height=700."""
    vm = compute_gf_vertical_metrics(
        upm=1000,
        line_gap_pct=20,
        cap_height=700,
        y_max=880,
        y_min=-220,
        agrave_ymax=860,
    )
    assert vm.ascent == 950
    assert vm.descent == -250
    assert vm.line_gap == 0
    assert vm.use_typo_metrics is True
    assert vm.win_ascent >= 880
    assert vm.win_descent >= 220
    assert vm.ascent > 860
    ratio = (vm.ascent - vm.descent) / vm.upm
    assert abs(ratio - 1.20) <= 0.002


def test_vertical_metrics_canary_upm_2048_35pct_odd_remainder() -> None:
    """Scenario ID: AS-1 / Canary 2: UPM=2048, line_gap_pct=35 rounds to H_total=2765."""
    vm = compute_gf_vertical_metrics(
        upm=2048,
        line_gap_pct=35,
        cap_height=1434,
        y_max=1900,
        y_min=-500,
        agrave_ymax=1800,
    )
    h_total = vm.ascent - vm.descent
    expected_total = 2048 + round(0.35 * 2048)
    assert expected_total == 2765
    assert h_total == 2765
    assert vm.line_gap == 0
    assert vm.use_typo_metrics is True
    # Odd remainder placed on descender: extra space below cap_height exceeds above by 1
    above_cap = vm.ascent - 1434
    below_base = -vm.descent
    assert below_base - above_cap == 1
    assert vm.win_ascent >= 1900
    assert vm.win_descent >= 500
    assert vm.ascent > 1800
    ratio = h_total / vm.upm
    assert abs(ratio - 1.35) <= 0.002


@pytest.mark.parametrize(
    "case",
    [
        (1000, 20, 700, 960, -200, 950),  # clipping: ascent == agrave_ymax
        (1000, 20, 700, 1000, -200, 980),  # clipping: ascent < agrave_ymax
        (0, 20, 700, 800, -200, 780),  # invalid UPM
        (-1000, 20, 700, 800, -200, 780),  # negative UPM
        (1000, -5, 700, 800, -200, 780),  # negative line gap percent
    ],
)
def test_vertical_metrics_rejects_clipping_and_invalid_inputs(case: tuple[int, ...]) -> None:
    """Negative guard: reject clipped tall diacritics and out-of-domain inputs."""
    upm, line_gap_pct, cap_height, y_max, y_min, agrave_ymax = case
    with pytest.raises(ValueError, match=r"(?i)(upm|line_gap|clip|agrave|ascent)"):
        compute_gf_vertical_metrics(
            upm=upm,
            line_gap_pct=line_gap_pct,
            cap_height=cap_height,
            y_max=y_max,
            y_min=y_min,
            agrave_ymax=agrave_ymax,
        )


# ---------------------------------------------------------------------------
# 2. AFDKO .fea Linter Contracts
# ---------------------------------------------------------------------------


def test_lint_fea_rules_accepts_clean_snippet() -> None:
    clean_fea = """
    languagesystem DFLT dflt;
    languagesystem latn dflt;
    languagesystem latn TRK;

    @kern_l_A = [A Agrave];
    @kern_l_V = [V];
    @kern_r_o = [o e c];

    feature liga {
      sub f i by fi;
      sub f l by fl;
    } liga;

    feature calt {
      lookup context_alt {
        ignore sub a' b;
        sub a' c by a.alt;
      } context_alt;
    } calt;

    feature kern {
      pos @kern_l_A @kern_r_o -40;
      pos @kern_l_V @kern_r_o -60;
    } kern;
    """
    assert lint_fea_rules(clean_fea) == []


@pytest.mark.parametrize(
    ("label", "bad_fea"),
    [
        (
            "implicit_dflt_drop",
            "languagesystem latn dflt;\nfeature liga { sub f i by fi; } liga;\n",
        ),
        (
            "calt_before_liga",
            "languagesystem DFLT dflt;\n"
            "feature calt { sub a' c by a.alt; } calt;\n"
            "feature liga { sub f i by fi; } liga;\n",
        ),
        (
            "unisolated_ignore_sub",
            "languagesystem DFLT dflt;\n"
            "feature calt {\n"
            "  ignore sub a' b;\n"
            "  sub a' c by a.alt;\n"
            "} calt;\n",
        ),
        (
            "overlapping_kern_left_classes",
            "languagesystem DFLT dflt;\n"
            "@kern_l_one = [A Agrave];\n"
            "@kern_l_two = [A V];\n"
            "@kern_r_all = [o e];\n"
            "feature kern {\n"
            "  pos @kern_l_one @kern_r_all -30;\n"
            "  pos @kern_l_two @kern_r_all -50;\n"
            "} kern;\n",
        ),
        (
            "unconditional_calt_ss_to_SS",
            "languagesystem DFLT dflt;\n"
            "feature calt {\n"
            "  sub s s by S S;\n"
            "} calt;\n",
        ),
    ],
)
def test_lint_fea_rules_flags_known_pitfalls(label: str, bad_fea: str) -> None:
    findings = lint_fea_rules(bad_fea)
    assert len(findings) >= 1, f"Expected .fea linter finding for {label}"


# ---------------------------------------------------------------------------
# 3. Cleanroom FontAudit Contracts
# ---------------------------------------------------------------------------


def _passing_font_summary() -> dict:
    return {
        "gpos_bytes": 65536,
        "gsub_bytes": 16384,
        "kern_format0_pairs": 4000,
        "kern_format0_bytes": 24006,
        "has_zero_override_masking_gpos": False,
        "cu2qu_max_err_upm_ratio": 0.0005,
        "bold_sw_h": 0.22,
        "bold_hairline_s_h": 0.14,
        "n_counter_xh_ratio": 0.52,
        "detached_diacritic_gap_upm_ratio": 0.06,
        "u202f_advance_upm_ratio": 0.20,
    }


def test_cleanroom_font_audit_passes_clean_summary() -> None:
    assert run_cleanroom_font_audit(_passing_font_summary()) == []


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("gpos_bytes", 262145),
        ("gsub_bytes", 49153),
        ("kern_format0_pairs", 10921),
        ("kern_format0_bytes", 65536),
        ("has_zero_override_masking_gpos", True),
        ("cu2qu_max_err_upm_ratio", 0.0011),
        ("bold_sw_h", 0.286),
        ("bold_hairline_s_h", 0.099),
        ("n_counter_xh_ratio", 0.44),
        ("detached_diacritic_gap_upm_ratio", 0.039),
        ("u202f_advance_upm_ratio", 0.166),
        ("u202f_advance_upm_ratio", 0.251),
    ],
)
def test_cleanroom_font_audit_flags_violations(field: str, bad_value: object) -> None:
    summary = _passing_font_summary()
    summary[field] = bad_value
    findings = run_cleanroom_font_audit(summary)
    assert len(findings) >= 1, f"Expected audit finding for {field}={bad_value!r}"


# ---------------------------------------------------------------------------
# 4. Strict 4-Cut RIBBI Metadata Matrix Contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec",
    [
        ("Regular", 400, 5, 2, 0x80 | 0x40, 0),
        ("Bold", 700, 8, 2, 0x80 | 0x20, 1),
        ("Italic", 400, 5, 3, 0x80 | 0x01, 2),
        ("Bold Italic", 700, 8, 3, 0x80 | 0x20 | 0x01, 3),
    ],
)
def test_expected_ribbi_metadata_matrix(spec: tuple[object, ...]) -> None:
    role, weight, panose_w, panose_lf, fs_bits, mac_style = spec
    meta = expected_ribbi_metadata(str(role))
    assert meta["usWeightClass"] == weight
    assert meta["panose_bWeight"] == panose_w
    assert meta["panose_bLetterForm"] == panose_lf
    assert meta["fsSelection"] & int(str(fs_bits)) == fs_bits
    assert meta["macStyle"] == mac_style
    assert meta["subfamily_name"] == role


def test_expected_ribbi_metadata_rejects_unknown_role() -> None:
    with pytest.raises(ValueError, match=r"(?i)(style|role|ribbi|unknown)"):
        expected_ribbi_metadata("SemiBold Condensed")


# ---------------------------------------------------------------------------
# 5. Export DAG, Determinism, Hygiene & CLI Integration Contracts
# ---------------------------------------------------------------------------


def _table_byte_length(font: TTFont, tag: str) -> int:
    entry = font.reader.tables.get(tag)
    return int(entry.length) if entry is not None else 0


def test_export_dag_determinism_hygiene_and_seams(tmp_path: Path) -> None:
    """Scenario ID: AS-1, AS-2 — 5-stage DAG order, determinism, SFNT hygiene, and seams."""
    recipe = read_recipe_file(DEFAULT_RECIPE_PATH)
    # Include spaces and Unicode in path to verify Windows path hygiene
    patched_dir = tmp_path / "patched café (2026)"
    _build_synthetic_ttf(
        patched_dir / "sans" / "InkcapSans-Regular.ttf",
        family_name="Inkcap Sans",
        style_name="Regular",
        weight_class=400,
        is_italic=False,
    )

    out1 = tmp_path / "out_run_1"
    out2 = tmp_path / "out_run_2"
    report1 = run_export_dag(patched_dir, out1, recipe, profile_id="xteink_vector")
    report2 = run_export_dag(patched_dir, out2, recipe, profile_id="xteink_vector")

    assert report1["stages"] == EXPECTED_DAG_STAGES
    assert report2["stages"] == EXPECTED_DAG_STAGES

    ttfs1 = sorted(out1.rglob("*.ttf"))
    ttfs2 = sorted(out2.rglob("*.ttf"))
    assert len(ttfs1) >= 1
    assert [p.relative_to(out1) for p in ttfs1] == [p.relative_to(out2) for p in ttfs2]

    for p1, p2 in zip(ttfs1, ttfs2, strict=True):
        assert _sha256(p1) == _sha256(p2), f"Non-deterministic output: {p1.name}"

    expected_meta = expected_ribbi_metadata("Regular")
    expected_vm = compute_gf_vertical_metrics(
        upm=1000,
        line_gap_pct=recipe.device_profiles["xteink_vector"].line_gap_percent,
        cap_height=700,
        y_max=860,
        y_min=0,
        agrave_ymax=860,
    )

    with TTFont(ttfs1[0]) as font:
        tags = set(font.keys())
        assert "DSIG" not in tags
        assert font["post"].formatType == 3.0
        assert tags.isdisjoint(STATIC_FORBIDDEN_TABLES)
        assert tags.isdisjoint(STRIPPED_HINT_TABLES)

        # Microsoft BMP cmap format 4 (3, 1)
        bmp_sub = font["cmap"].getcmap(3, 1)
        assert bmp_sub is not None
        assert bmp_sub.format == 4

        # Minimal gasp v1
        gasp = font["gasp"]
        assert gasp.version == 1
        assert 0xFFFF in gasp.gaspRange
        gasp_flags = gasp.gaspRange[0xFFFF]
        assert (gasp_flags & (GASP_DOGRAY | GASP_SYMMETRIC_SMOOTHING)) == (
            GASP_DOGRAY | GASP_SYMMETRIC_SMOOTHING
        )
        assert (gasp_flags & GASP_GRIDFIT) == 0

        # maxp reset
        maxp = font["maxp"]
        assert maxp.maxZones == 1
        assert maxp.maxTwilightPoints == 0
        assert maxp.maxStorage == 0
        assert maxp.maxFunctionDefs == 0
        assert maxp.maxInstructionDefs == 0
        assert maxp.maxStackElements == 0
        assert maxp.maxSizeOfInstructions <= 1

        # OS/2 & RIBBI seam parity
        os2 = font["OS/2"]
        hhea = font["hhea"]
        assert os2.panose.bWeight in {5, 8}
        assert os2.panose.bWeight == expected_meta["panose_bWeight"]
        assert (os2.fsSelection & 0x80) != 0
        assert hhea.lineGap == 0
        assert os2.sTypoAscender == hhea.ascent
        assert os2.sTypoDescender == hhea.descent
        # vertical_metrics seam check: GF Rule 8/9/10 metrics applied
        assert hhea.ascent == expected_vm.ascent
        assert hhea.descent == expected_vm.descent

        # Table budgets
        assert _table_byte_length(font, "GPOS") <= 262144
        assert _table_byte_length(font, "GSUB") <= 49152

        # Name table hygiene
        name_table = font["name"]
        name_ids = {rec.nameID for rec in name_table.names}
        assert 21 not in name_ids
        assert 22 not in name_ids
        family_rec = name_table.getName(1, 3, 1, 0x0409)
        assert family_rec is not None
        assert len(family_rec.toUnicode()) <= 16


def test_cli_export_subcommand_end_to_end(tmp_path: Path) -> None:
    """Per-seam caller integration: real `python -m inkcap export` CLI invocation."""
    patched_dir = tmp_path / "cli_patched"
    exported_dir = tmp_path / "cli_exported"
    _build_synthetic_ttf(
        patched_dir / "sans" / "InkcapSans-Regular.ttf",
        family_name="Inkcap Sans",
        style_name="Regular",
        weight_class=400,
        is_italic=False,
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "export",
            "--recipe",
            str(DEFAULT_RECIPE_PATH),
            "--in",
            str(patched_dir),
            "--out",
            str(exported_dir),
            "--profile",
            "xteink_vector",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"CLI export failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert len(list(exported_dir.rglob("*.ttf"))) >= 1
    assert len(list(exported_dir.rglob("*.json"))) >= 1
