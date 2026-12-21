"""Regression tests for P0-1 (Euler gate + 2-bit), P0-2 (autofit err=11), and mono PANOSE."""

from __future__ import annotations

import json
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from inkcap import config_io, proof_harness, raster_metrics

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
MONO_DIR = REPO_ROOT / "build" / "patched" / "mono"


def _build_minimal_ttf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A", "a"])
    fb.setupCharacterMap({0x20: "space", 0x41: "A", 0x61: "a"})

    def rect_glyph(x0: int, y0: int, x1: int, y1: int) -> Any:
        pen = TTGlyphPen(None)
        pen.moveTo((x0, y0))
        pen.lineTo((x0, y1))
        pen.lineTo((x1, y1))
        pen.lineTo((x1, y0))
        pen.closePath()
        return pen.glyph()

    fb.setupGlyf(
        {
            ".notdef": TTGlyphPen(None).glyph(),
            "space": TTGlyphPen(None).glyph(),
            "A": rect_glyph(50, 0, 550, 700),
            "a": rect_glyph(50, 0, 550, 500),
        }
    )
    fb.setupHorizontalMetrics(
        {
            ".notdef": (600, 0),
            "space": (600, 0),
            "A": (600, 50),
            "a": (600, 50),
        }
    )
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "TestMono", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.font.save(path)
    return path


def _base_fakes() -> dict[str, Any]:
    return {
        "m4": {"subset_roundtrip_shaping_exact": True, "cu2qu_max_err_upm_ratio": 0.0},
        "m3": {
            "collidoscope_non_adjacent_collisions": 0,
            "collidoscope_adjacent_area_ratio": 0.0,
            "collidoscope_per_contour_max_ratio": 0.0,
            "collidoscope_f_diacritic_area_ratio": 0.0,
            "flagged_pairs": [],
        },
        "m1": {
            "freetype_version": "2.13.2",
            "autofit_no_stem_darkening": None,
            "autofit_property_err": 0,
            "autofit_stem_darkening_enabled": True,
            "autofit_stem_darkening_status": "enabled",
            "var_coords_applied": False,
            "load_flags": 0,
            "render_mode": 0,
            "min_stem_px": 1.0,
            "median_stem_px": 1.5,
            "dropout_count": 0,
            "euler_mismatch_count": 0,
            "euler_mismatches": [],
            "flat_baseline_jitter_px": 0.0,
            "bowl_overshoot_jitter_px": 0.0,
            "gray_coverage_ratio": 0.0,
            "chars_per_line_480px": 40.0,
            "vertical_clip_count": 0,
        },
        "hb": {"harfbuzz_passed": True, "mark_gap_upm_ratio": 0.05},
        "ortho": {
            "shaperglot_status": "ran",
            "shaperglot_fails": 0,
            "hyperglot_supported_languages": ["eng"],
        },
    }


def _run_mocked_harness(tmp_path: Path, fakes: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    font_path = _build_minimal_ttf(tmp_path / "sample.ttf")
    recipe = config_io.read_recipe_file(RECIPE_PATH)
    with (
        patch.object(
            proof_harness.qc_geometry_checks,
            "run_m4_cu2qu_and_subset_roundtrip",
            return_value=fakes["m4"],
        ),
        patch.object(
            proof_harness.qc_geometry_checks,
            "run_m3_scoped_collidoscope",
            return_value=fakes["m3"],
        ),
        patch.object(proof_harness, "_export_pair_defect_crops"),
        patch.object(proof_harness, "_run_m1_crosspoint_freetype_proof", return_value=fakes["m1"]),
        patch.object(proof_harness, "run_harfbuzz_shaping_gate", return_value=fakes["hb"]),
        patch.object(proof_harness, "_run_shaperglot_and_hyperglot", return_value=fakes["ortho"]),
        patch.object(proof_harness, "_run_ots_sanitize", return_value=True),
        patch.object(proof_harness, "_run_fontspector_check", return_value=("ran", 0)),
        patch.object(proof_harness, "_check_diffenator3_status", return_value="ran"),
    ):
        return proof_harness.run_qc_harness(
            font_inputs=[font_path],
            stage="patched",
            out_dir=tmp_path / "qc_out",
            recipe=recipe,
            **kwargs,
        )


def test_p0_1_euler_mismatch_fails_all_passed(tmp_path: Path) -> None:
    """P0-1: Non-zero euler_mismatch_count must cause all_passed to be False."""
    fakes = _base_fakes()
    fakes["m1"]["euler_mismatch_count"] = 2
    fakes["m1"]["euler_mismatches"] = ["e@12pt(1!=0)", "o@10pt_2bit(1!=0)"]

    report = _run_mocked_harness(tmp_path, fakes)

    assert report["all_passed"] is False


def test_p0_1_euler_2bit_mode_supported() -> None:
    """P0-1: compute_raster_euler_number supports 2-bit quantized ink (arr >> 6 > 0)."""
    # Ring with intensity 80 (level 1 in 2-bit, below 128 in 1-bit):
    # 1-bit sees blank (Euler = 0), 2-bit sees a ring with 1 hole (Euler = 0);
    # use a solid square at intensity 80 where 1-bit = 0 and 2-bit = 1.
    dim_square = np.zeros((7, 7), dtype=np.uint8)
    dim_square[1:6, 1:6] = 80
    assert raster_metrics.compute_raster_euler_number(dim_square, mode="1bit") == 0
    assert raster_metrics.compute_raster_euler_number(dim_square, mode="2bit") == 1
    assert hasattr(proof_harness, "EULER_2BIT_PT_SIZES")
    assert proof_harness.EULER_2BIT_PT_SIZES == (10, 12, 14, 16, 18)


def test_p0_2_autofit_err_warns_and_surfaces_status(tmp_path: Path) -> None:
    """P0-2: autofit err=11 must emit a warning and be surfaced in qc_report.json."""
    import freetype

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ft_info = proof_harness._configure_crosspoint_freetype(freetype)

    assert "autofit_stem_darkening_status" in ft_info
    assert "autofit_stem_darkening_enabled" in ft_info
    if ft_info["autofit_property_err"] != 0:
        assert ft_info["autofit_stem_darkening_enabled"] is False
        assert any("autofit" in str(w.message).lower() for w in caught)

    fakes = _base_fakes()
    fakes["m1"]["autofit_property_err"] = 11
    fakes["m1"]["autofit_stem_darkening_enabled"] = False
    fakes["m1"]["autofit_stem_darkening_status"] = "unavailable_missing_module"
    report = _run_mocked_harness(tmp_path, fakes)
    entry = report["fonts"][0]
    assert entry["autofit_property_err"] == 11
    assert entry["autofit_stem_darkening_enabled"] is False
    assert entry["autofit_stem_darkening_status"] == "unavailable_missing_module"

    strict_report = _run_mocked_harness(tmp_path / "strict", fakes, require_autofit=True)
    assert strict_report["all_passed"] is False


@pytest.mark.parametrize(
    "font_name",
    [
        "InkcapMono-Regular.ttf",
        "InkcapMono-Bold.ttf",
        "InkcapMono-Italic.ttf",
        "InkcapMono-BoldItalic.ttf",
    ],
)
def test_p0_3_mono_metadata_and_fontspector_monospace(font_name: str, tmp_path: Path) -> None:
    """P0-3: InkcapMono fonts have valid monospace PANOSE, xAvgCharWidth, and pass fontspector."""
    font_path = MONO_DIR / font_name
    if not font_path.is_file():
        pytest.skip(f"Missing built font: {font_path}")

    with TTFont(font_path) as font:
        pan = font["OS/2"].panose
        adv_max = int(font["hhea"].advanceWidthMax)
        assert font["post"].isFixedPitch != 0
        assert pan.bFamilyType == 2
        assert pan.bProportion == 9
        assert int(font["OS/2"].xAvgCharWidth) == adv_max

    if font_name == "InkcapMono-Bold.ttf":
        import shutil

        fs_bin = shutil.which("fontspector") or str(Path(sys.executable).parent / "fontspector.exe")
        if Path(fs_bin).is_file():
            out_json = tmp_path / "fs.json"
            res = subprocess.run(
                [
                    fs_bin,
                    "-p",
                    "universal",
                    "--checkid",
                    "opentype/monospace",
                    "--json",
                    str(out_json),
                    str(font_path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert res.returncode == 0, res.stderr or res.stdout
            data = json.loads(out_json.read_text(encoding="utf-8"))
            found = False
            for secs in data.get("results", {}).values():
                for checks in secs.values():
                    for chk in checks:
                        if chk.get("check_id") == "opentype/monospace":
                            found = True
                            assert chk.get("worst_status") != "FAIL"
            assert found
