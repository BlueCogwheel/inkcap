"""Regression tests for accessibility patcher fixes and Euler counter parity."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.ttLib import TTFont

from inkcap import raster_metrics, serif_oblique
from inkcap.config_io import read_recipe_file
from inkcap.proof_harness import run_qc_harness
from inkcap.sans_patcher import patch_sans_family
from inkcap.serif_patcher import patch_serif_family

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
UPSTREAM_SANS_DIR = REPO_ROOT / "cache" / "upstream" / "atkinson-hyperlegible-next"
UPSTREAM_SANS_FILES = {
    "Regular": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-Regular.ttf",
    "Bold": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-Bold.ttf",
    "Italic": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-Italic.ttf",
    "Bold Italic": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-BoldItalic.ttf",
}
UPSTREAM_LITERATA_DIR = REPO_ROOT / "cache" / "upstream" / "literata"
UPSTREAM_LITERATA_FILES = {
    "Regular": UPSTREAM_LITERATA_DIR / "Literata-Regular.ttf",
    "Bold": UPSTREAM_LITERATA_DIR / "Literata-Bold.ttf",
    "Italic": UPSTREAM_LITERATA_DIR / "Literata-Italic.ttf",
    "Bold Italic": UPSTREAM_LITERATA_DIR / "Literata-BoldItalic.ttf",
}


def _gsub_feature_mapping(font: TTFont, tag: str) -> dict[str, str]:
    gsub = font["GSUB"].table
    if gsub.FeatureList is None or gsub.LookupList is None:
        return {}
    lookup_indices: set[int] = set()
    for rec in gsub.FeatureList.FeatureRecord:
        if rec.FeatureTag == tag:
            lookup_indices.update(rec.Feature.LookupListIndex)
    out: dict[str, str] = {}
    for idx in sorted(lookup_indices):
        lookup = gsub.LookupList.Lookup[idx]
        for raw_sub in lookup.SubTable:
            sub = getattr(raw_sub, "ExtSubTable", raw_sub)
            mapping = getattr(sub, "mapping", None)
            if isinstance(mapping, dict):
                for k, v in mapping.items():
                    out[str(k)] = str(v)
    return out


def _first_gpos_anchor(font: TTFont) -> tuple[int, int]:
    gpos = font["GPOS"].table
    for lookup in gpos.LookupList.Lookup:
        for raw_st in lookup.SubTable:
            st = getattr(raw_st, "ExtSubTable", raw_st)
            lt = getattr(st, "LookupType", lookup.LookupType)
            if lt == 4 and st.MarkArray.MarkRecord:
                anc = st.MarkArray.MarkRecord[0].MarkAnchor
                return int(anc.XCoordinate), int(anc.YCoordinate)
    raise AssertionError("No MarkBasePos anchor found in font GPOS table")


def test_sans_default_zero_is_oval_and_gsub_zero_maps_to_slash(tmp_path: Path) -> None:
    """Fix 1: Default Sans U+0030 is clean oval; GSUB zero maps to zero.slash."""
    recipe = read_recipe_file(RECIPE_PATH)
    out_dir = tmp_path / "sans"
    patch_sans_family(UPSTREAM_SANS_FILES, out_dir, recipe)

    with TTFont(out_dir / "InkcapSans-Regular.ttf") as font:
        cmap = font.getBestCmap()
        glyf = font["glyf"]
        zero_name = cmap[0x0030]
        o_name = cmap[0x004F]
        z_glyph = glyf[zero_name]
        o_glyph = glyf[o_name]
        z_glyph.recalcBounds(glyf)
        o_glyph.recalcBounds(glyf)

        # Clean oval zero has 2 contours (outer + inner oval), no slash, bytecode stripped.
        assert z_glyph.numberOfContours == 2
        assert len(z_glyph.program.getBytecode()) == 0

        # Narrow oval zero aspect ratio guard: aspect(0) <= aspect(O) - 0.08.
        z_aspect = (z_glyph.xMax - z_glyph.xMin) / (z_glyph.yMax - z_glyph.yMin)
        o_aspect = (o_glyph.xMax - o_glyph.xMin) / (o_glyph.yMax - o_glyph.yMin)
        assert z_aspect <= o_aspect - 0.08

        # OpenType GSUB `zero` feature exposes the original 3-contour slashed zero.
        zero_map = _gsub_feature_mapping(font, "zero")
        assert zero_name in zero_map
        slash_name = zero_map[zero_name]
        assert slash_name == "zero.slash"
        assert slash_name in glyf
        assert glyf[slash_name].numberOfContours == 3


def test_sans_word_space_tightened_to_prose_range(tmp_path: Path) -> None:
    """Fix 2: Sans U+0020 and U+00A0 word space tightened into [0.24, 0.38] * UPM."""
    recipe = read_recipe_file(RECIPE_PATH)
    out_dir = tmp_path / "sans"
    patch_sans_family(UPSTREAM_SANS_FILES, out_dir, recipe)

    for style_file in sorted(out_dir.glob("*.ttf")):
        with TTFont(style_file) as font:
            upm = float(font["head"].unitsPerEm)
            cmap = font.getBestCmap()
            sp_adv = float(font["hmtx"][cmap[0x0020]][0]) / upm
            nbsp_adv = float(font["hmtx"][cmap[0x00A0]][0]) / upm
            assert 0.24 <= sp_adv <= 0.38, f"{style_file.name}: U+0020 ratio={sp_adv:.3f}"
            assert 0.24 <= nbsp_adv <= 0.38, f"{style_file.name}: U+00A0 ratio={nbsp_adv:.3f}"
            assert math.isclose(sp_adv, nbsp_adv, abs_tol=1e-6)


def test_serif_shear_anchor_x_uses_pivot_y_parity() -> None:
    """Fix 3a: shear_anchor_x matches shear_point around pivot_y = x_height / 2.0."""
    k_shear = 0.140541
    pivot_y = 250.0
    for x, y in ((100.0, 0.0), (200.0, 250.0), (150.0, 500.0), (300.0, 720.0)):
        expected_x, _ = serif_oblique.shear_point(x, y, k_shear, pivot_y)
        actual_x = serif_oblique.shear_anchor_x(x, y, k_shear, pivot_y)
        assert actual_x == int(round(expected_x))


def test_serif_patcher_shears_gpos_anchors_around_xheight_half(tmp_path: Path) -> None:
    """Fix 3b: Serif italic GPOS anchors shear around pivot_y = x_height / 2.0."""
    src_italic = UPSTREAM_LITERATA_FILES["Italic"]
    with TTFont(src_italic) as src_font:
        src_x, src_y = _first_gpos_anchor(src_font)
        theta_base = max(0.0, -float(src_font["post"].italicAngle))
        x_height = float(src_font["OS/2"].sxHeight)

    recipe = read_recipe_file(RECIPE_PATH)
    out_dir = tmp_path / "serif"
    patch_serif_family(UPSTREAM_LITERATA_FILES, out_dir, recipe)

    with TTFont(out_dir / "InkcapSerif-Italic.ttf") as patched_font:
        patched_x, patched_y = _first_gpos_anchor(patched_font)
        theta_eff = -float(patched_font["post"].italicAngle)
        spec = serif_oblique.compute_oblique_shear_spec(
            theta_base_deg=theta_base,
            theta_eff_deg=theta_eff,
            x_height=x_height,
            stem_v=90.0,
        )
        expected_x = serif_oblique.shear_anchor_x(
            float(src_x), float(src_y), spec.k_shear, spec.pivot_y
        )
        wrong_origin_x = int(round(float(src_x) + spec.k_shear * float(src_y)))
        assert patched_y == src_y
        assert patched_x == expected_x
        assert patched_x != wrong_origin_x


def test_raster_euler_number_detects_counter_plugging() -> None:
    """Fix 4a: Two-sided Euler parity catches plugged counters (o, 8) and keeps i=2."""
    # Hollow ring ('o'): 1 component, 1 hole -> Euler = 0.
    ring = np.zeros((7, 7), dtype=np.uint8)
    ring[1:6, 1:6] = 255
    ring[2:5, 2:5] = 0
    assert raster_metrics.compute_raster_euler_number(ring) == 0

    # Plugged ring: 1 component, 0 holes -> Euler = 1.
    plugged = ring.copy()
    plugged[2:5, 2:5] = 255
    assert raster_metrics.compute_raster_euler_number(plugged) == 1

    # Figure-8: 1 component, 2 holes -> Euler = -1.
    fig8 = np.zeros((9, 5), dtype=np.uint8)
    fig8[1:8, 1:4] = 255
    fig8[2:4, 2] = 0
    fig8[5:7, 2] = 0
    assert raster_metrics.compute_raster_euler_number(fig8) == -1

    # Two-component 'i': 2 components, 0 holes -> Euler = 2.
    glyph_i = np.zeros((7, 3), dtype=np.uint8)
    glyph_i[1, 1] = 255
    glyph_i[3:6, 1] = 255
    assert raster_metrics.compute_raster_euler_number(glyph_i) == 2


def test_qc_harness_reports_euler_counter_parity_field(tmp_path: Path) -> None:
    """Fix 4b: proof_harness reports euler_mismatch_count per audited font."""
    mono_reg = REPO_ROOT / "build" / "patched" / "mono" / "InkcapMono-Regular.ttf"
    recipe = read_recipe_file(RECIPE_PATH)
    report: dict[str, Any] = run_qc_harness(
        font_inputs=[mono_reg],
        stage="patched",
        out_dir=tmp_path / "qc_euler",
        recipe=recipe,
        enable_ocr=False,
    )
    entry = report["fonts"][0]
    assert "euler_mismatch_count" in entry
    assert isinstance(entry["euler_mismatch_count"], int)
    assert entry["euler_mismatch_count"] >= 0
