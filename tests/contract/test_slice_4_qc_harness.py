"""Blind contract tests for Slice 4: Automated Font Quality Control (QC) Harness.

Derived strictly from .intent/intent.json (AS-3), .blueprint/slices/slice_4.json,
and .blueprint/blueprint.json without reading any implementation files.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from inkcap.config_io import read_recipe_file
from inkcap.proof_harness import run_harfbuzz_shaping_gate, run_qc_harness
from inkcap.raster_metrics import (
    accumulate_fp4_advances,
    compute_cohort_baseline_jitter,
    measure_stem_widths_px,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
MONO_REGULAR = REPO_ROOT / "build" / "patched" / "mono" / "InkcapMono-Regular.ttf"
SANS_REGULAR = REPO_ROOT / "build" / "patched" / "sans" / "InkcapSans-Regular.ttf"
MONO_DIR = REPO_ROOT / "build" / "patched" / "mono"
SANS_DIR = REPO_ROOT / "build" / "patched" / "sans"

REQUIRED_PROOF_REPORT_FIELDS = (
    "stage",
    "freetype_version",
    "load_flags",
    "render_mode",
    "min_stem_px",
    "median_stem_px",
    "dropout_count",
    "flat_baseline_jitter_px",
    "bowl_overshoot_jitter_px",
    "gray_coverage_ratio",
    "chars_per_line_480px",
    "vertical_clip_count",
    "harfbuzz_passed",
    "subset_roundtrip_shaping_exact",
    "cu2qu_max_err_upm_ratio",
    "collidoscope_non_adjacent_collisions",
    "fontspector_critical_failures",
    "ots_sanitize_passed",
    "diffenator3_status",
    "ocr_cer_delta_abs_pp",
)

NFC_NFD_SAMPLES = [
    "café",
    "cafe\u0301",
    "résumé",
    "re\u0301sume\u0301",
    "naïve",
    "nai\u0308ve",
    "ÀÁÂÃÄÅ",
    "A\u0300A\u0301A\u0302A\u0303A\u0304A\u0308",
    "habitat Ve fi fl ff ffi ffl",
]


def _make_vertical_stems_bitmap(
    height: int,
    width: int,
    stems: list[tuple[int, int]],
    fg_value: int = 255,
) -> list[list[int]]:
    """Build a 2D uint8 bitmap with vertical strokes at (start_x, stroke_width)."""
    grid = [[0 for _ in range(width)] for _ in range(height)]
    for start_x, stroke_w in stems:
        for row in grid:
            for x in range(start_x, start_x + stroke_w):
                row[x] = fg_value
    return grid


# ---------------------------------------------------------------------------
# 1. inkcap.raster_metrics contracts
# ---------------------------------------------------------------------------


def test_cohort_baseline_jitter_zero_with_overshoot_offset() -> None:
    """Scenario ID: AS-3. Flat (h,f,t) and bowl (o,u,s) cohorts are not pooled."""
    flat = {"h": [0, 0, 0], "f": [0, 0, 0], "t": [0, 0, 0]}
    bowl = {"o": [-1, -1, -1], "u": [-1, -1, -1], "s": [-1, -1, -1]}

    result = compute_cohort_baseline_jitter(flat, bowl)

    assert math.isclose(result["flat_baseline_jitter_px"], 0.0, abs_tol=1e-9)
    assert math.isclose(result["bowl_overshoot_jitter_px"], 0.0, abs_tol=1e-9)


def test_cohort_baseline_jitter_detects_single_pixel_wobble_separately() -> None:
    """Scenario ID: AS-3. A 1px wobble in flat cohort must not pollute bowl cohort."""
    flat_wobble = {"h": [0, 0, 0], "f": [0, 1, 0], "t": [0, 0, 0]}
    bowl_stable = {"o": [-1, -1, -1], "u": [-1, -1, -1], "s": [-1, -1, -1]}

    res_flat = compute_cohort_baseline_jitter(flat_wobble, bowl_stable)

    assert res_flat["flat_baseline_jitter_px"] >= 1.0 - 1e-9
    assert math.isclose(res_flat["bowl_overshoot_jitter_px"], 0.0, abs_tol=1e-9)

    flat_stable = {"h": [0, 0], "f": [0, 0], "t": [0, 0]}
    bowl_wobble = {"o": [-1, -2], "u": [-1, -1], "s": [-1, -1]}

    res_bowl = compute_cohort_baseline_jitter(flat_stable, bowl_wobble)

    assert math.isclose(res_bowl["flat_baseline_jitter_px"], 0.0, abs_tol=1e-9)
    assert res_bowl["bowl_overshoot_jitter_px"] >= 1.0 - 1e-9


def test_cohort_baseline_jitter_single_observation_per_glyph() -> None:
    """Boundary: single baseline measurement per glyph has zero wobble within each cohort."""
    result = compute_cohort_baseline_jitter(
        {"h": [2], "f": [2], "t": [2]},
        {"o": [1], "u": [1], "s": [1]},
    )

    assert math.isclose(result["flat_baseline_jitter_px"], 0.0, abs_tol=1e-9)
    assert math.isclose(result["bowl_overshoot_jitter_px"], 0.0, abs_tol=1e-9)


def test_accumulate_fp4_advances_exact_units_and_empty() -> None:
    """Scenario ID: AS-3. Exact 12.4 fixed-point advance accumulation (1 unit = 1/16 px)."""
    assert math.isclose(accumulate_fp4_advances([160, 168, 152]), 30.0, abs_tol=1e-9)
    assert math.isclose(accumulate_fp4_advances([]), 0.0, abs_tol=1e-9)
    assert math.isclose(accumulate_fp4_advances([1]), 0.0625, abs_tol=1e-9)


def test_accumulate_fp4_advances_conservation_property() -> None:
    """Algebraic property: additivity over split advance sequences."""
    left = [128, 144, 151, 97]
    right = [200, 17, 160, 164]

    combined_px = accumulate_fp4_advances(left + right)
    split_sum_px = accumulate_fp4_advances(left) + accumulate_fp4_advances(right)

    assert math.isclose(combined_px, split_sum_px, abs_tol=1e-9)


def test_measure_stem_widths_px_known_vertical_strokes() -> None:
    """Scenario ID: AS-3. Measures min and median vertical stroke width in pixels."""
    bitmap = _make_vertical_stems_bitmap(height=10, width=16, stems=[(1, 2), (7, 4)])

    min_stem, median_stem = measure_stem_widths_px(bitmap)

    assert math.isclose(min_stem, 2.0, abs_tol=1e-6)
    assert math.isclose(median_stem, 3.0, abs_tol=1e-6)


def test_measure_stem_widths_px_uniform_and_empty_bitmaps() -> None:
    """Boundary: uniform single stroke width and all-zero bitmap."""
    uniform = _make_vertical_stems_bitmap(height=8, width=10, stems=[(3, 3)])
    min_u, median_u = measure_stem_widths_px(uniform)
    assert math.isclose(min_u, 3.0, abs_tol=1e-6)
    assert math.isclose(median_u, 3.0, abs_tol=1e-6)

    zeros = [[0 for _ in range(8)] for _ in range(8)]
    min_z, median_z = measure_stem_widths_px(zeros)
    assert math.isclose(min_z, 0.0, abs_tol=1e-9)
    assert math.isclose(median_z, 0.0, abs_tol=1e-9)


def test_measure_stem_widths_px_respects_uint8_128_threshold() -> None:
    """Strict 1-bit uint8 quantization (arr >= 128); sub-128 pixels must not register as ink."""
    sub_threshold = _make_vertical_stems_bitmap(
        height=8,
        width=10,
        stems=[(2, 3)],
        fg_value=127,
    )
    min_s, median_s = measure_stem_widths_px(sub_threshold)
    assert math.isclose(min_s, 0.0, abs_tol=1e-9)
    assert math.isclose(median_s, 0.0, abs_tol=1e-9)


# ---------------------------------------------------------------------------
# 2. inkcap.proof_harness.run_harfbuzz_shaping_gate contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("font_path", [MONO_REGULAR, SANS_REGULAR])
def test_harfbuzz_shaping_gate_nfc_nfd_latin_diacritics(font_path: Path) -> None:
    """Scenario ID: AS-3. NFC/NFD Latin diacritics shape with no .notdef and zero mark advance."""
    assert font_path.is_file()

    result = run_harfbuzz_shaping_gate(font_path, NFC_NFD_SAMPLES)

    assert isinstance(result["harfbuzz_passed"], bool)
    assert isinstance(result["mark_gap_upm_ratio"], (int, float))
    assert math.isfinite(result["mark_gap_upm_ratio"])
    assert isinstance(result["notdef_count"], int)
    assert result["notdef_count"] == 0
    assert isinstance(result["combining_mark_max_advance"], (int, float))
    assert math.isclose(result["combining_mark_max_advance"], 0.0, abs_tol=1e-9)
    assert result["harfbuzz_passed"] is True
    assert result["mark_gap_upm_ratio"] >= 0.01


def test_harfbuzz_shaping_gate_missing_font_raises(tmp_path: Path) -> None:
    """Negative guard: missing font path fails loudly instead of silently passing."""
    missing = tmp_path / "does_not_exist.ttf"
    with pytest.raises(FileNotFoundError):
        run_harfbuzz_shaping_gate(missing, NFC_NFD_SAMPLES)


# ---------------------------------------------------------------------------
# 3. inkcap.proof_harness.run_qc_harness contracts
# ---------------------------------------------------------------------------


def test_run_qc_harness_patched_mono_unicode_path_and_contract_fields(tmp_path: Path) -> None:
    """Scenario ID: AS-3. Full M4->M3->M1 QC harness on real patched Mono TTF."""
    assert MONO_REGULAR.is_file()
    recipe = read_recipe_file(RECIPE_PATH)
    out_dir = tmp_path / "qc out (café)"

    report = run_qc_harness(
        font_inputs=[MONO_REGULAR],
        stage="patched",
        out_dir=out_dir,
        recipe=recipe,
        enable_ocr=False,
    )

    assert report["stage"] == "patched"
    assert report["pipeline_order"] == ["M4", "M3", "M1"]
    assert report["diffenator3_status"] in {"ran", "unavailable_missing_binary"}
    assert isinstance(report["fonts"], list)
    assert len(report["fonts"]) >= 1

    # Persisted JSON and visual proof artifact checks
    report_path = out_dir / "qc_report.json"
    assert report_path.is_file()
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert persisted["stage"] == "patched"
    assert len(persisted["fonts"]) >= 1

    proof_png = out_dir / "proof_sheet.png"
    assert proof_png.is_file()
    assert proof_png.stat().st_size > 0

    for entry in report["fonts"]:
        for field_name in REQUIRED_PROOF_REPORT_FIELDS:
            assert field_name in entry
        assert entry["stage"] == "patched"
        assert isinstance(entry["dropout_count"], int)
        assert entry["dropout_count"] >= 0
        assert isinstance(entry["vertical_clip_count"], int)
        assert entry["vertical_clip_count"] >= 0
        assert isinstance(entry["fontspector_critical_failures"], int)
        assert entry["fontspector_critical_failures"] >= 0
        assert isinstance(entry["collidoscope_non_adjacent_collisions"], int)
        assert entry["collidoscope_non_adjacent_collisions"] >= 0
        assert isinstance(entry["ots_sanitize_passed"], bool)
        assert isinstance(entry["subset_roundtrip_shaping_exact"], bool)
        assert isinstance(entry["harfbuzz_passed"], bool)
        assert entry["diffenator3_status"] in {"ran", "unavailable_missing_binary"}
        assert math.isfinite(entry["cu2qu_max_err_upm_ratio"])
        assert entry["cu2qu_max_err_upm_ratio"] <= 0.001
        assert math.isfinite(entry["ocr_cer_delta_abs_pp"])

    # With enable_ocr=False, OCR remains skipped/advisory.
    assert report["ocr_status"] in {"skipped", "disabled", "advisory_skipped"}


def test_run_qc_harness_enable_ocr_flag_semantic_status(tmp_path: Path) -> None:
    """Feature flag enable_legge_ocr_check: enable_ocr=True emits explicit status & finite CER."""
    assert MONO_REGULAR.is_file()
    recipe = read_recipe_file(RECIPE_PATH)
    recipe_ocr_on = replace(recipe, flags={**recipe.flags, "enable_legge_ocr_check": True})
    out_disabled = tmp_path / "ocr_off"
    out_enabled = tmp_path / "ocr_on"

    report_off = run_qc_harness(
        font_inputs=[MONO_REGULAR],
        stage="patched",
        out_dir=out_disabled,
        recipe=recipe,
        enable_ocr=False,
    )
    report_on = run_qc_harness(
        font_inputs=[MONO_REGULAR],
        stage="patched",
        out_dir=out_enabled,
        recipe=recipe_ocr_on,
        enable_ocr=True,
    )

    assert report_on["ocr_status"] in {"ran", "unavailable_missing_dependency", "unavailable"}
    assert report_on["ocr_status"] != report_off["ocr_status"]
    for entry in report_on["fonts"]:
        cer_delta = entry["ocr_cer_delta_abs_pp"]
        assert isinstance(cer_delta, (int, float))
        assert math.isfinite(cer_delta)


def test_run_qc_harness_rejects_invalid_stage(tmp_path: Path) -> None:
    """State machine guard: invalid stage transitions Loading -> Error."""
    recipe = read_recipe_file(RECIPE_PATH)
    with pytest.raises(ValueError, match="stage"):
        run_qc_harness(
            font_inputs=[MONO_REGULAR],
            stage="invalid_stage",
            out_dir=tmp_path / "bad_stage",
            recipe=recipe,
            enable_ocr=False,
        )


# ---------------------------------------------------------------------------
# 4. End-to-end CLI seam: cli_main -> proof_harness
# ---------------------------------------------------------------------------


def test_cli_qc_patched_mono_and_sans_writes_valid_report(tmp_path: Path) -> None:
    """Wiring seam: python -m inkcap qc --stage patched audits real Mono & Sans directories."""
    assert MONO_DIR.is_dir()
    assert SANS_DIR.is_dir()
    out_dir = tmp_path / "cli_qc_patched"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "qc",
            "--stage",
            "patched",
            "--recipe",
            str(RECIPE_PATH),
            "--in",
            str(MONO_DIR),
            "--in",
            str(SANS_DIR),
            "--out",
            str(out_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )

    # Patched fonts may report QC failures before export (proof_expect_nonzero: true).
    assert proc.returncode in (0, 1), f"Unexpected exit {proc.returncode}: {proc.stderr}"

    report_path = out_dir / "qc_report.json"
    assert report_path.is_file(), f"qc_report.json missing. stderr={proc.stderr}"

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["stage"] == "patched"
    assert report["pipeline_order"] == ["M4", "M3", "M1"]
    assert report["diffenator3_status"] in {"ran", "unavailable_missing_binary"}
    assert isinstance(report["fonts"], list)
    assert len(report["fonts"]) >= 8
