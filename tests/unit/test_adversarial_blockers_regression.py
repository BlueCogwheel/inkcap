"""Regression tests for adversarial review blockers (f01-f05, f07)."""

from __future__ import annotations

import io
import os
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from inkcap import (
    cli,
    config_io,
    proof_harness,
    sans_ot_helpers,
    serif_patcher,
    upstream_fetcher,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"


def _build_synthetic_h_font() -> TTFont:
    """Create a minimal TTF containing a CW outer contour 'H' with a mid_x straddling span."""
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "H"])
    fb.setupCharacterMap({ord("H"): "H"})

    pen = TTGlyphPen(None)
    # Single CW outer contour for H:
    # Left stem x=100..180, right stem x=520..600, crossbar y=320..380
    # Extra vertices at x=349 and x=351 straddle mid_x=350.0.
    pts = [
        (100, 0),
        (100, 700),
        (180, 700),
        (180, 380),
        (349, 380),
        (351, 380),
        (520, 380),
        (520, 700),
        (600, 700),
        (600, 0),
        (520, 0),
        (520, 320),
        (351, 320),
        (349, 320),
        (180, 320),
        (180, 0),
    ]
    pen.moveTo(pts[0])
    for pt in pts[1:]:
        pen.lineTo(pt)
    pen.closePath()

    empty_pen = TTGlyphPen(None)
    fb.setupGlyf({".notdef": empty_pen.glyph(), "H": pen.glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "H": (700, 100)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "TestH", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    return fb.font


def test_f02_serif_stem_comp_thickens_both_stems_without_tearing_crossbar() -> None:
    """f02: multi-stem H must thicken both stems by 2*dx_comp and keep 349..351 span intact."""
    font = _build_synthetic_h_font()
    glyf = font["glyf"]
    glyph_set = font.getGlyphSet()

    serif_patcher._shear_simple_glyph(
        "H",
        glyf,
        glyph_set,
        k_shear=0.0,
        pivot_y=250.0,
        dx_comp=5.0,
        max_err=1.0,
    )
    coords, _end_pts, _flags = glyf["H"].getCoordinates(glyf)
    pts = [(float(x), float(y)) for x, y in coords]

    top_xs = sorted(x for x, y in pts if abs(y - 700.0) < 1.0)
    assert len(top_xs) == 4
    left_stem_w = top_xs[1] - top_xs[0]
    right_stem_w = top_xs[3] - top_xs[2]
    assert abs(left_stem_w - 90.0) <= 0.5, f"left stem width expected 90, got {left_stem_w}"
    assert abs(right_stem_w - 90.0) <= 0.5, f"right stem width expected 90, got {right_stem_w}"

    mid_xs = sorted(x for x, y in pts if abs(y - 380.0) < 1.0 and 300.0 < x < 400.0)
    assert len(mid_xs) == 2
    span = mid_xs[1] - mid_xs[0]
    assert abs(span - 2.0) <= 0.5, f"mid-crossbar span expected 2.0, got {span}"


def test_f02_serif_stem_comp_handles_reversed_winding() -> None:
    """f02: reversed (CCW outer) contour must still thicken stems rather than thinning them."""
    font = _build_synthetic_h_font()
    glyf = font["glyf"]
    glyph = glyf["H"]
    coords, end_pts, flags = glyph.getCoordinates(glyf)
    rev_pen = TTGlyphPen(None)
    pts = [(int(x), int(y)) for x, y in reversed(coords)]
    rev_pen.moveTo(pts[0])
    for pt in pts[1:]:
        rev_pen.lineTo(pt)
    rev_pen.closePath()
    glyf["H"] = rev_pen.glyph()

    serif_patcher._shear_simple_glyph(
        "H",
        glyf,
        font.getGlyphSet(),
        k_shear=0.0,
        pivot_y=250.0,
        dx_comp=5.0,
        max_err=1.0,
    )
    out_coords, _ep, _fl = glyf["H"].getCoordinates(glyf)
    top_xs = sorted(float(x) for x, y in out_coords if abs(float(y) - 700.0) < 1.0)
    assert len(top_xs) == 4
    assert abs((top_xs[1] - top_xs[0]) - 90.0) <= 0.5
    assert abs((top_xs[3] - top_xs[2]) - 90.0) <= 0.5


def test_f03_pyproject_declares_numpy_and_pillow() -> None:
    """f03: pyproject.toml must declare eager runtime deps numpy and Pillow."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = [str(d).lower() for d in data["project"]["dependencies"]]
    assert any(d.startswith("numpy") for d in deps), f"numpy missing from {deps}"
    assert any(d.startswith("pillow") for d in deps), f"Pillow missing from {deps}"


def test_f01_autofit_cli_flags_and_default_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """f01: CLI exposes autofit flags and default recipe refuses silent false-green."""
    parser = cli._build_parser()
    args_req = parser.parse_args(
        [
            "qc",
            "--stage",
            "patched",
            "--recipe",
            str(RECIPE_PATH),
            "--in",
            str(tmp_path),
            "--out",
            str(tmp_path / "out"),
            "--require-autofit-stem-darkening",
        ]
    )
    assert args_req.require_autofit_stem_darkening is True
    assert args_req.allow_missing_autofit is False

    args_allow = parser.parse_args(
        [
            "qc",
            "--stage",
            "patched",
            "--recipe",
            str(RECIPE_PATH),
            "--in",
            str(tmp_path),
            "--out",
            str(tmp_path / "out"),
            "--allow-missing-autofit",
        ]
    )
    assert args_allow.allow_missing_autofit is True
    assert args_allow.require_autofit_stem_darkening is False

    recipe = config_io.read_recipe_file(RECIPE_PATH)
    assert recipe.flags.get("require_autofit_stem_darkening") is True


def test_f01_qc_payload_surfaces_autofit_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """f01: top-level qc_report.json surfaces autofit status and fails closed when required."""
    font_path = tmp_path / "dummy.ttf"
    _build_synthetic_h_font().save(font_path)
    recipe = config_io.read_recipe_file(RECIPE_PATH)

    monkeypatch.setattr(
        proof_harness.qc_geometry_checks,
        "run_m4_cu2qu_and_subset_roundtrip",
        lambda *_a, **_k: {
            "subset_roundtrip_shaping_exact": True,
            "cu2qu_max_err_upm_ratio": 0.0,
        },
    )
    monkeypatch.setattr(
        proof_harness.qc_geometry_checks,
        "run_m3_scoped_collidoscope",
        lambda *_a, **_k: {
            "collidoscope_non_adjacent_collisions": 0,
            "collidoscope_adjacent_area_ratio": 0.0,
            "collidoscope_per_contour_max_ratio": 0.0,
            "collidoscope_f_diacritic_area_ratio": 0.0,
            "flagged_pairs": [],
        },
    )
    monkeypatch.setattr(
        proof_harness,
        "_run_m1_crosspoint_freetype_proof",
        lambda *_a, **_k: {
            "freetype_version": "2.13.2",
            "autofit_no_stem_darkening": None,
            "autofit_property_err": 11,
            "autofit_stem_darkening_enabled": False,
            "autofit_stem_darkening_status": "unavailable_missing_module",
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
            "gray_coverage_ratio": 0.2,
            "chars_per_line_480px": 40.0,
            "vertical_clip_count": 0,
        },
    )
    monkeypatch.setattr(
        proof_harness,
        "run_harfbuzz_shaping_gate",
        lambda *_a, **_k: {"harfbuzz_passed": True, "mark_gap_upm_ratio": 0.05},
    )
    monkeypatch.setattr(
        proof_harness,
        "_run_shaperglot_and_hyperglot",
        lambda *_a, **_k: {
            "shaperglot_status": "ran",
            "shaperglot_fails": 0,
            "hyperglot_supported_languages": ["eng"],
        },
    )
    monkeypatch.setattr(proof_harness, "_run_ots_sanitize", lambda *_a, **_k: True)
    monkeypatch.setattr(proof_harness, "_run_fontspector_check", lambda *_a, **_k: ("ran", 0))
    monkeypatch.setattr(
        proof_harness, "_check_diffenator3_status", lambda *_a, **_k: "unavailable_missing_binary"
    )

    report_default = proof_harness.run_qc_harness(
        font_inputs=[font_path],
        stage="patched",
        out_dir=tmp_path / "out_default",
        recipe=recipe,
    )
    assert report_default["autofit_stem_darkening_status"] == "unavailable_missing_module"
    assert report_default["autofit_stem_darkening_required"] is True
    assert report_default["all_passed"] is False

    report_allowed = proof_harness.run_qc_harness(
        font_inputs=[font_path],
        stage="patched",
        out_dir=tmp_path / "out_allowed",
        recipe=recipe,
        require_autofit=False,
    )
    assert report_allowed["autofit_stem_darkening_required"] is False
    assert report_allowed["all_passed"] is True


def test_f04_ensure_gsub_feature_merges_existing_tag() -> None:
    """f04: calling ensure_gsub_feature twice for 'zero' must keep FeatureRecord count at 1."""
    font = _build_synthetic_h_font()
    sans_ot_helpers.ensure_gsub_feature(font, "zero", {"H": ".notdef"})
    sans_ot_helpers.ensure_gsub_feature(font, "zero", {".notdef": "H"})

    gsub = font["GSUB"].table
    zero_records = [r for r in gsub.FeatureList.FeatureRecord if r.FeatureTag == "zero"]
    assert len(zero_records) == 1, f"Expected 1 'zero' FeatureRecord, got {len(zero_records)}"
    assert len(zero_records[0].Feature.LookupListIndex) == 2

    for srec in gsub.ScriptList.ScriptRecord:
        dls = srec.Script.DefaultLangSys
        if dls is not None:
            assert len(dls.FeatureIndex) == len(set(dls.FeatureIndex))


def test_f05_download_file_is_atomic(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """f05: _download_file must write via a temp file and atomically os.replace into dest."""
    dest = tmp_path / "sub" / "font.ttf"
    replace_calls: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def _spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replace_calls.append((Path(src), Path(dst)))
        real_replace(src, dst)

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    monkeypatch.setattr(
        upstream_fetcher.urllib.request, "urlopen", lambda *_a, **_k: _FakeResp(b"TTF!")
    )
    monkeypatch.setattr(os, "replace", _spy_replace)

    upstream_fetcher._download_file("https://example.invalid/font.ttf", dest)
    assert dest.read_bytes() == b"TTF!"
    assert len(replace_calls) == 1
    src_tmp, dst_final = replace_calls[0]
    assert dst_final == dest
    assert src_tmp.parent == dest.parent
    assert src_tmp != dest


def test_f07_subprocess_runs_specify_utf8_replace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """f07: subprocess.run calls pass encoding='utf-8' and errors='replace'."""
    calls: list[dict[str, Any]] = []

    def _fake_run(*_args: Any, **kwargs: Any) -> MagicMock:
        calls.append(dict(kwargs))
        res = MagicMock()
        res.returncode = 0
        return res

    monkeypatch.setattr(proof_harness.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(proof_harness.subprocess, "run", _fake_run)

    font_path = tmp_path / "sample.ttf"
    font_path.write_bytes(b"")
    proof_harness._run_fontspector_check(font_path, tmp_path)
    proof_harness._check_diffenator3_status(font_path, tmp_path)

    assert len(calls) == 2
    for kw in calls:
        assert kw.get("encoding") == "utf-8"
        assert kw.get("errors") == "replace"
