"""Regression tests for verified HIGH findings F-001..F-005."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from inkcap import proof_harness, sans_ot_helpers, serif_patcher, upstream_fetcher
from inkcap.config_io import read_recipe_file

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
LITERATA_REGULAR = REPO_ROOT / "cache" / "upstream" / "literata" / "Literata-Regular.ttf"


def _build_minimal_ttf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A", "a", "B", "H", "e", "S", "k"])
    fb.setupCharacterMap(
        {
            32: "space",
            65: "A",
            97: "a",
            66: "B",
            72: "H",
            101: "e",
            83: "S",
            107: "k",
        }
    )
    glyphs: dict[str, Any] = {}
    for gname in fb.font.getGlyphOrder():
        pen = TTGlyphPen(None)
        if gname not in {".notdef", "space"}:
            pen.moveTo((50, 0))
            pen.lineTo((50, 700))
            pen.lineTo((500, 700))
            pen.lineTo((500, 0))
            pen.closePath()
        glyphs[gname] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({g: (600, 50) for g in fb.font.getGlyphOrder()})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable(
        {
            "familyName": "TestFont",
            "styleName": "Regular",
            "fullName": "TestFont Regular",
            "psName": "TestFont-Regular",
        }
    )
    fb.setupOS2()
    fb.setupPost()
    with fb.font:
        fb.font.save(path)
    return path


def test_f001_qc_harness_fails_on_f_diacritic_collision(tmp_path: Path) -> None:
    """F-001: all_passed must be False when f+diacritic area ratio or flagged_pairs fail."""
    font_path = _build_minimal_ttf(tmp_path / "sample.ttf")
    recipe = read_recipe_file(RECIPE_PATH)
    out_dir = tmp_path / "qc_out"

    fake_m4 = {
        "subset_roundtrip_shaping_exact": True,
        "cu2qu_max_err_upm_ratio": 0.0,
    }
    fake_m3 = {
        "collidoscope_non_adjacent_collisions": 0,
        "collidoscope_adjacent_area_ratio": 0.01,
        "collidoscope_per_contour_max_ratio": 0.01,
        "collidoscope_f_diacritic_area_ratio": 0.42,
        "flagged_pairs": ["fà", "fé", "fî"],
    }
    fake_m1 = {
        "freetype_version": "2.13.3",
        "var_coords_applied": False,
        "load_flags": "FT_LOAD_DEFAULT",
        "render_mode": "FT_RENDER_MODE_MONO",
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
    }
    fake_hb = {"harfbuzz_passed": True, "mark_gap_upm_ratio": 0.05}
    fake_ortho = {
        "shaperglot_status": "ran",
        "shaperglot_fails": 0,
        "hyperglot_supported_languages": ["eng"],
    }

    with (
        patch.object(
            proof_harness.qc_geometry_checks,
            "run_m4_cu2qu_and_subset_roundtrip",
            return_value=fake_m4,
        ),
        patch.object(
            proof_harness.qc_geometry_checks,
            "run_m3_scoped_collidoscope",
            return_value=fake_m3,
        ),
        patch.object(proof_harness, "_export_pair_defect_crops"),
        patch.object(proof_harness, "_run_m1_crosspoint_freetype_proof", return_value=fake_m1),
        patch.object(proof_harness, "run_harfbuzz_shaping_gate", return_value=fake_hb),
        patch.object(proof_harness, "_run_shaperglot_and_hyperglot", return_value=fake_ortho),
        patch.object(proof_harness, "_run_ots_sanitize", return_value=True),
        patch.object(proof_harness, "_run_fontspector_check", return_value=("ran", 0)),
        patch.object(proof_harness, "_check_diffenator3_status", return_value="ran"),
    ):
        report = proof_harness.run_qc_harness(
            font_inputs=[font_path],
            stage="patched",
            out_dir=out_dir,
            recipe=recipe,
        )

    assert report["all_passed"] is False


def test_f002_gsub_and_gpos_feature_records_stay_sorted(tmp_path: Path) -> None:
    """F-002: ensure_gsub_feature and add_gpos_kern_pair keep FeatureList tags sorted."""
    font_path = _build_minimal_ttf(tmp_path / "ot_sort.ttf")
    with TTFont(font_path) as font:
        sans_ot_helpers.ensure_gsub_feature(font, "tnum", {"A": "B"})
        sans_ot_helpers.ensure_gsub_feature(font, "smcp", {"a": "A"})
        sans_ot_helpers.ensure_gsub_feature(font, "c2sc", {"A": "a"})
        sans_ot_helpers.ensure_gsub_feature(font, "zero", {"B": "A"})
        sans_ot_helpers.ensure_gsub_feature(font, "ss01", {"a": "B"})

        gsub = font["GSUB"].table
        gsub_tags = [r.FeatureTag for r in gsub.FeatureList.FeatureRecord]
        assert gsub_tags == sorted(gsub_tags)

        dflt_indices = gsub.ScriptList.ScriptRecord[0].Script.DefaultLangSys.FeatureIndex
        assert dflt_indices == sorted(dflt_indices)
        mapped_tags = [gsub.FeatureList.FeatureRecord[i].FeatureTag for i in dflt_indices]
        assert set(mapped_tags) == {"tnum", "smcp", "c2sc", "zero", "ss01"}

        sans_ot_helpers.add_gpos_kern_pair(font, "A", "B", -10)
        gpos = font["GPOS"].table
        gpos_tags = [r.FeatureTag for r in gpos.FeatureList.FeatureRecord]
        assert gpos_tags == sorted(gpos_tags)


def test_f003_serif_patcher_registers_new_kern_in_scriptlist() -> None:
    """F-003: _append_pair_pos_delta_lookup registers new kern feature in ScriptList and sorts."""
    assert LITERATA_REGULAR.is_file()
    with TTFont(LITERATA_REGULAR) as font:
        gpos = font["GPOS"].table
        old_recs = gpos.FeatureList.FeatureRecord
        kept_recs = [r for r in old_recs if r.FeatureTag != "kern"]
        old_kern_indices = {i for i, r in enumerate(old_recs) if r.FeatureTag == "kern"}
        old_to_new: dict[int, int] = {}
        new_idx = 0
        for i, r in enumerate(old_recs):
            if r.FeatureTag != "kern":
                old_to_new[i] = new_idx
                new_idx += 1
        gpos.FeatureList.FeatureRecord = kept_recs
        gpos.FeatureList.FeatureCount = len(kept_recs)
        for sr in gpos.ScriptList.ScriptRecord:
            dls = sr.Script.DefaultLangSys
            if dls is not None:
                dls.FeatureIndex = [
                    old_to_new[i] for i in dls.FeatureIndex if i not in old_kern_indices
                ]
                dls.FeatureCount = len(dls.FeatureIndex)
            for lr in sr.Script.LangSysRecord:
                ls = lr.LangSys
                ls.FeatureIndex = [
                    old_to_new[i] for i in ls.FeatureIndex if i not in old_kern_indices
                ]
                ls.FeatureCount = len(ls.FeatureIndex)

        added = serif_patcher._append_pair_pos_delta_lookup(font, {("H", "e"): 10, ("S", "k"): -8})
        assert added == 2

        tags = [r.FeatureTag for r in gpos.FeatureList.FeatureRecord]
        assert tags == sorted(tags)
        kern_indices = {
            i for i, r in enumerate(gpos.FeatureList.FeatureRecord) if r.FeatureTag == "kern"
        }
        assert kern_indices

        for sr in gpos.ScriptList.ScriptRecord:
            dls = sr.Script.DefaultLangSys
            if dls is not None:
                assert kern_indices.intersection(dls.FeatureIndex)
                assert dls.FeatureIndex == sorted(dls.FeatureIndex)
            for lr in sr.Script.LangSysRecord:
                assert kern_indices.intersection(lr.LangSys.FeatureIndex)
                assert lr.LangSys.FeatureIndex == sorted(lr.LangSys.FeatureIndex)


def test_f004_fontspector_rejects_stale_json_on_nonzero_exit(tmp_path: Path) -> None:
    """F-004: _run_fontspector_check must not reuse stale json_out when returncode != 0."""
    font_path = _build_minimal_ttf(tmp_path / "stale_check.ttf")
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    stale_json = out_dir / f"{font_path.stem}_fontspector.json"
    stale_json.write_text(json.dumps({"summary": {"PASS": 10, "FAIL": 0}}), encoding="utf-8")

    fake_proc = subprocess.CompletedProcess(
        args=["fontspector"],
        returncode=2,
        stdout="",
        stderr="boom",
    )
    with (
        patch.object(proof_harness.shutil, "which", return_value="fontspector"),
        patch.object(proof_harness.subprocess, "run", return_value=fake_proc),
    ):
        status, critical = proof_harness._run_fontspector_check(font_path, out_dir)

    assert status == "ran"
    assert critical > 0


@pytest.mark.parametrize(
    "bad_rel_path",
    [
        "../../recipes/default.yaml",
        "..\\..\\recipes\\default.yaml",
        "/etc/passwd",
        "C:\\Windows\\System32\\cmd.exe",
        "",
    ],
)
def test_f005_verify_pinned_sources_rejects_path_escape(
    tmp_path: Path,
    bad_rel_path: str,
) -> None:
    """F-005: verify_pinned_sources rejects traversal, absolute, drive, and empty paths."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_id": "evil-pin",
                        "repo_url": "https://example.invalid/repo.git",
                        "commit_sha": "a" * 40,
                        "rel_path": bad_rel_path,
                        "sha256": "0" * 64,
                        "style_role": "regular",
                        "license_spdx": "OFL-1.1",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r".+"):
        upstream_fetcher.verify_pinned_sources(manifest_path, cache_dir)


def test_f005_fetch_and_pin_sources_rejects_upstream_source_escape(tmp_path: Path) -> None:
    """F-005: fetch_and_pin_sources rejects upstream_source values escaping cache_dir."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    recipe = read_recipe_file(RECIPE_PATH)
    first_family_id = next(iter(recipe.families))
    escaped_families = dict(recipe.families)
    orig = escaped_families[first_family_id]
    escaped_families[first_family_id] = type(orig)(
        **{**orig.__dict__, "upstream_source": "../../outside"}
    )
    bad_recipe = type(recipe)(**{**recipe.__dict__, "families": escaped_families})

    with pytest.raises(ValueError, match=r".+"):
        upstream_fetcher.fetch_and_pin_sources(bad_recipe, cache_dir)
