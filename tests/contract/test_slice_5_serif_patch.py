"""Contract tests for Slice 5: Non-Destructive Patch Overlay (Inkcap Serif).

Covers Scenario ID: AS-2 (Inkcap Serif gentle oblique italic slant, static-only
isolation from KOReader variable TTFs, shared typography parity codepoints,
and CLI patch-serif wiring).
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._f_v_a_r import Axis

import inkcap.cli
from inkcap.config_io import read_recipe_file
from inkcap.serif_oblique import compute_oblique_shear_spec, find_rational_caret_slope
from inkcap.serif_patcher import patch_serif_family

RECIPE_PATH = Path("recipes/default.yaml")
UPSTREAM_LITERATA_DIR = Path("cache/upstream/literata")

EXPECTED_INPUT_FILES = {
    "Regular": "Literata-Regular.ttf",
    "Bold": "Literata-Bold.ttf",
    "Italic": "Literata-Italic.ttf",
    "Bold Italic": "Literata-BoldItalic.ttf",
}

EXPECTED_OUTPUT_FILES = {
    "Regular": "InkcapSerif-Regular.ttf",
    "Bold": "InkcapSerif-Bold.ttf",
    "Italic": "InkcapSerif-Italic.ttf",
    "Bold Italic": "InkcapSerif-BoldItalic.ttf",
}

PARITY_CODEPOINTS = (0x2009, 0x2014, 0x2015, 0x00A0)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _literata_input_paths() -> dict[str, Path]:
    return {
        style: UPSTREAM_LITERATA_DIR / filename
        for style, filename in EXPECTED_INPUT_FILES.items()
    }


def test_compute_oblique_shear_spec_canary_from_slanted_base() -> None:
    """Scenario ID: AS-2. Delta shear from theta_base=2.0 deg to theta_eff=6.0 deg."""
    spec = compute_oblique_shear_spec(
        theta_base_deg=2.0,
        theta_eff_deg=6.0,
        x_height=500.0,
        stem_v=90.0,
    )

    expected_dx_comp = 0.5 * 90.0 * (1.0 / math.cos(math.radians(6.0)) - 1.0)
    assert spec.k_shear == pytest.approx(0.070183, abs=1e-5)
    assert spec.pivot_y == pytest.approx(250.0, abs=1e-5)
    assert spec.dx_comp == pytest.approx(expected_dx_comp, abs=1e-5)
    assert spec.post_italic_angle == pytest.approx(-6.0, abs=1e-5)
    assert spec.caret_slope_rise > 0
    assert spec.caret_slope_run > 0
    slope_deg = math.degrees(math.atan(spec.caret_slope_run / spec.caret_slope_rise))
    assert abs(slope_deg - 6.0) <= 0.05


def test_compute_oblique_shear_spec_canary_from_upright_base() -> None:
    """Scenario ID: AS-2. Delta shear from theta_base=0.0 deg to theta_eff=8.0 deg."""
    spec = compute_oblique_shear_spec(
        theta_base_deg=0.0,
        theta_eff_deg=8.0,
        x_height=500.0,
        stem_v=90.0,
    )

    expected_dx_comp = 0.5 * 90.0 * (1.0 / math.cos(math.radians(8.0)) - 1.0)
    assert spec.k_shear == pytest.approx(0.140541, abs=1e-5)
    assert spec.pivot_y == pytest.approx(250.0, abs=1e-5)
    assert spec.dx_comp == pytest.approx(expected_dx_comp, abs=1e-5)
    assert spec.post_italic_angle == pytest.approx(-8.0, abs=1e-5)
    assert spec.caret_slope_rise > 0
    assert spec.caret_slope_run > 0
    slope_deg = math.degrees(math.atan(spec.caret_slope_run / spec.caret_slope_rise))
    assert abs(slope_deg - 8.0) <= 0.05


@pytest.mark.parametrize("theta_bad", [4.9, 9.1, 0.0, -6.0, 12.0])
def test_compute_oblique_shear_spec_rejects_out_of_range_theta_eff(theta_bad: float) -> None:
    """Scenario ID: AS-2. theta_eff_deg outside [5.0, 9.0] must fail loudly."""
    with pytest.raises(ValueError, match="theta_eff") as exc_info:
        compute_oblique_shear_spec(
            theta_base_deg=0.0,
            theta_eff_deg=theta_bad,
            x_height=500.0,
            stem_v=90.0,
        )
    assert exc_info.type is ValueError
    assert "theta_eff" in str(exc_info.value)


def test_compute_oblique_shear_spec_prevents_double_shear() -> None:
    """Scenario ID: AS-2. Pre-slanted base subtracts tan(theta_base) from shear."""
    from_slanted = compute_oblique_shear_spec(
        theta_base_deg=2.0,
        theta_eff_deg=6.0,
        x_height=500.0,
        stem_v=90.0,
    )
    from_upright = compute_oblique_shear_spec(
        theta_base_deg=0.0,
        theta_eff_deg=6.0,
        x_height=500.0,
        stem_v=90.0,
    )

    assert from_slanted.k_shear < from_upright.k_shear
    assert (from_upright.k_shear - from_slanted.k_shear) == pytest.approx(
        math.tan(math.radians(2.0)),
        abs=1e-5,
    )


@pytest.mark.parametrize("theta_eff_deg", [5.0, 6.0, 7.0, 8.0, 9.0])
def test_find_rational_caret_slope_within_tolerance(theta_eff_deg: float) -> None:
    """Scenario ID: AS-2. Rational hhea caret slope stays within 0.05 deg."""
    run, rise = find_rational_caret_slope(theta_eff_deg, max_error_deg=0.05)

    assert isinstance(run, int)
    assert isinstance(rise, int)
    assert not isinstance(run, bool)
    assert not isinstance(rise, bool)
    assert run > 0
    assert rise > 0
    actual_deg = math.degrees(math.atan(run / rise))
    assert abs(actual_deg - theta_eff_deg) <= 0.05


def test_patch_serif_family_static_outputs_and_non_mutation(tmp_path: Path) -> None:
    """Scenario ID: AS-2. Wiring seam serif_oblique -> serif_patcher on real Literata."""
    recipe = read_recipe_file(RECIPE_PATH)
    input_paths = _literata_input_paths()
    hashes_before = {
        style: _sha256_file(path) for style, path in input_paths.items()
    }

    output_dir = tmp_path / "serif out (caf\u00e9)"
    report = patch_serif_family(
        input_paths=input_paths,
        output_dir=output_dir,
        recipe=recipe,
    )
    assert isinstance(report, dict)

    for style, out_name in EXPECTED_OUTPUT_FILES.items():
        out_path = output_dir / out_name
        assert out_path.is_file(), f"Missing patched Serif output for {style}: {out_path}"

        with TTFont(out_path) as font:
            assert "fvar" not in font, f"{out_name} must be static (no fvar table)"

            cmap = font.getBestCmap()
            assert cmap is not None
            for codepoint in PARITY_CODEPOINTS:
                assert codepoint in cmap, (
                    f"{out_name} missing parity codepoint U+{codepoint:04X}"
                )

            italic_angle = float(font["post"].italicAngle)
            if style in ("Regular", "Bold"):
                assert italic_angle == pytest.approx(0.0, abs=1e-5)
            else:
                assert -9.0 <= italic_angle <= -5.0
                rise = font["hhea"].caretSlopeRise
                run = font["hhea"].caretSlopeRun
                assert rise > 0
                slope_deg = math.degrees(math.atan(run / rise))
                assert abs(slope_deg - (-italic_angle)) <= 0.05

    hashes_after = {
        style: _sha256_file(path) for style, path in input_paths.items()
    }
    assert hashes_after == hashes_before


def test_patch_serif_family_refuses_variable_font_input(tmp_path: Path) -> None:
    """Scenario ID: AS-2. Variable TTF inputs (with fvar) must be rejected untouched."""
    recipe = read_recipe_file(RECIPE_PATH)
    vf_dir = tmp_path / "vf_inputs"
    vf_dir.mkdir(parents=True, exist_ok=True)

    input_paths = _literata_input_paths()
    vf_italic_path = vf_dir / "Literata-Italic-VF.ttf"
    with TTFont(input_paths["Italic"]) as font:
        fvar = newTable("fvar")
        axis = Axis()
        axis.axisTag = "wght"
        axis.minValue = 200.0
        axis.defaultValue = 400.0
        axis.maxValue = 900.0
        axis.axisNameID = 256
        fvar.axes = [axis]
        fvar.instances = []
        font["fvar"] = fvar
        font.save(vf_italic_path)

    vf_hash_before = _sha256_file(vf_italic_path)
    patched_inputs = dict(input_paths)
    patched_inputs["Italic"] = vf_italic_path

    with pytest.raises(ValueError, match="fvar|variable"):
        patch_serif_family(
            input_paths=patched_inputs,
            output_dir=tmp_path / "vf_out",
            recipe=recipe,
        )

    assert _sha256_file(vf_italic_path) == vf_hash_before


def test_cli_patch_serif_creates_outputs_and_report(tmp_path: Path) -> None:
    """Scenario ID: AS-2. Wiring seam cli_main -> serif_patcher via patch-serif."""
    cli_out = tmp_path / "cli_direct_serif"
    rc = inkcap.cli.main(
        [
            "patch-serif",
            "--recipe",
            str(RECIPE_PATH),
            "--out",
            str(cli_out),
        ]
    )
    assert rc == 0

    direct_out = tmp_path / "direct_serif"
    recipe = read_recipe_file(RECIPE_PATH)
    direct_summary = patch_serif_family(_literata_input_paths(), direct_out, recipe)
    assert isinstance(direct_summary, dict)

    out_dir = tmp_path / "cli_serif"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "patch-serif",
            "--recipe",
            str(RECIPE_PATH),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"

    for out_name in EXPECTED_OUTPUT_FILES.values():
        assert (cli_out / out_name).is_file(), f"CLI direct missing output {out_name}"
        assert (direct_out / out_name).is_file(), f"Direct missing output {out_name}"
        assert (out_dir / out_name).is_file(), f"CLI missing output {out_name}"

    report_path = out_dir / "serif_patch_report.json"
    assert report_path.is_file()
    report_data = json.loads(report_path.read_text(encoding="utf-8"))
    assert isinstance(report_data, dict)
    assert len(report_data) > 0
