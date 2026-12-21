"""Red->Green regression tests for Round 1 adversarial review findings (f01-f06)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables

from inkcap import ablation_runner, certification_runner, export_pipeline, fea_and_audit
from inkcap.config_io import read_recipe_file

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"


def _build_minimal_ttf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    glyph_order = [".notdef", "space", "A", "asterisk", "V"]
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap({32: "space", 65: "A", 42: "asterisk", 86: "V"})
    glyphs: dict[str, Any] = {}
    for gname in glyph_order:
        pen = TTGlyphPen(None)
        if gname not in {".notdef", "space"}:
            pen.moveTo((50, 0))
            pen.lineTo((50, 700))
            pen.lineTo((500, 700))
            pen.lineTo((500, 0))
            pen.closePath()
        glyphs[gname] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({g: (600, 50) for g in glyph_order})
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


def _make_pairpos_fmt1_lookup(first: str, second: str, x_advance: int) -> otTables.Lookup:
    val = otTables.ValueRecord()
    val.XAdvance = x_advance

    pvr = otTables.PairValueRecord()
    pvr.SecondGlyph = second
    pvr.Value1 = val
    pvr.Value2 = None

    pset = otTables.PairSet()
    pset.PairValueRecord = [pvr]
    pset.PairValueCount = 1

    cov = otTables.Coverage()
    cov.glyphs = [first]

    sub = otTables.PairPos()
    sub.Format = 1
    sub.Coverage = cov
    sub.ValueFormat1 = 0x0004
    sub.ValueFormat2 = 0
    sub.PairSet = [pset]
    sub.PairSetCount = 1

    lookup = otTables.Lookup()
    lookup.LookupType = 2
    lookup.LookupFlag = 0
    lookup.SubTable = [sub]
    lookup.SubTableCount = 1
    return lookup


def test_f01_extract_gpos_pairs_sums_additive_lookups(tmp_path: Path) -> None:
    """f01: Separate GPOS PairPos lookups must sum additively, not overwrite."""
    ttf_path = _build_minimal_ttf(tmp_path / "two_lookup.ttf")
    with TTFont(str(ttf_path)) as tt:
        gpos_table = newTable("GPOS")
        gpos = otTables.GPOS()
        gpos.Version = 0x00010000
        gpos.ScriptList = otTables.ScriptList()
        gpos.ScriptList.ScriptRecord = []
        gpos.FeatureList = otTables.FeatureList()
        gpos.FeatureList.FeatureRecord = []
        gpos.LookupList = otTables.LookupList()
        gpos.LookupList.Lookup = [
            _make_pairpos_fmt1_lookup("A", "asterisk", -100),
            _make_pairpos_fmt1_lookup("A", "asterisk", -70),
        ]
        gpos.LookupList.LookupCount = 2
        gpos_table.table = gpos
        tt["GPOS"] = gpos_table

        pairs = export_pipeline._extract_gpos_pairs(tt)
        assert pairs.get(("A", "asterisk")) == -170


def test_f02_cert_fontspector_fails_closed_when_key_missing(tmp_path: Path) -> None:
    """f02: Missing or null fontspector_critical_failures must yield FAIL, not PASS."""
    exp_dir = tmp_path / "exported"
    prf_dir = tmp_path / "proofs"
    evl_dir = tmp_path / "eval_kit"
    out_dir = tmp_path / "cert_out"
    exp_dir.mkdir()
    prf_dir.mkdir()
    evl_dir.mkdir()
    _build_minimal_ttf(exp_dir / "Sample-Regular.ttf")

    qc_report = {
        "fonts": [
            {
                "name": "Sample-Regular.ttf",
                "ots_sanitize_passed": True,
                # Intentionally omit fontspector_critical_failures
            }
        ]
    }
    (prf_dir / "qc_report.json").write_text(json.dumps(qc_report), encoding="utf-8")

    recipe = read_recipe_file(RECIPE_PATH)
    report = certification_runner.run_local_certification(
        exp_dir, prf_dir, evl_dir, out_dir, recipe
    )
    fs_check = next(c for c in report["checks"] if c["id"] == "fontspector_qa")
    assert fs_check["status"] == "FAIL"
    assert fs_check["color"] == "critical"

    qc_report["fonts"][0]["fontspector_critical_failures"] = None
    (prf_dir / "qc_report.json").write_text(json.dumps(qc_report), encoding="utf-8")
    report_null = certification_runner.run_local_certification(
        exp_dir, prf_dir, evl_dir, out_dir, recipe
    )
    fs_check_null = next(c for c in report_null["checks"] if c["id"] == "fontspector_qa")
    assert fs_check_null["status"] == "FAIL"
    assert fs_check_null["color"] == "critical"


def test_f03_audit_gpos_runs_without_gdef(tmp_path: Path) -> None:
    """f03: QC-OT-2 GPOS checks must run even when GDEF table is absent."""
    ttf_path = _build_minimal_ttf(tmp_path / "no_gdef.ttf")
    with TTFont(str(ttf_path)) as tt:
        assert "GDEF" not in tt
        gpos_table = newTable("GPOS")
        gpos = otTables.GPOS()
        gpos.Version = 0x00010000
        gpos.ScriptList = otTables.ScriptList()
        gpos.ScriptList.ScriptRecord = []
        gpos.FeatureList = otTables.FeatureList()
        gpos.FeatureList.FeatureRecord = []
        lookup = otTables.Lookup()
        lookup.LookupType = 4
        lookup.LookupFlag = 0x0010  # UseMarkFilteringSet
        lookup.MarkFilteringSet = 0
        lookup.SubTable = []
        lookup.SubTableCount = 0
        gpos.LookupList = otTables.LookupList()
        gpos.LookupList.Lookup = [lookup]
        gpos.LookupList.LookupCount = 1
        gpos_table.table = gpos
        tt["GPOS"] = gpos_table

        result = fea_and_audit.audit_gdef_and_outlines(tt)
        assert any("MarkFilteringSet" in err for err in result["hard_errors"])


def test_f04_ablation_save_stage_closes_ttfont_on_error(tmp_path: Path) -> None:
    """f04: _save_stage must use a context manager so TTFont closes on exception."""
    ttf_path = _build_minimal_ttf(tmp_path / "base.ttf")
    stages_dir = tmp_path / "stages"

    mock_tt = MagicMock()
    mock_tt.__enter__.return_value = mock_tt
    mock_tt.__exit__.return_value = False
    mock_tt.save.side_effect = RuntimeError("simulated save failure")

    with (
        patch.object(ablation_runner, "TTFont", return_value=mock_tt),
        pytest.raises(RuntimeError, match="simulated save failure"),
    ):
        ablation_runner.build_single_parameter_ablation_ladder(ttf_path, stages_dir)

    assert mock_tt.__enter__.call_count >= 1
    assert mock_tt.__exit__.call_count == mock_tt.__enter__.call_count


def test_f05_ablation_diff3proof_encoding_and_timeout(tmp_path: Path) -> None:
    """f05: diff3proof subprocess.run must specify utf-8 encoding, replace, and timeout."""
    exp_dir = tmp_path / "exported"
    out_dir = tmp_path / "out"
    exp_dir.mkdir()
    out_dir.mkdir()
    _build_minimal_ttf(exp_dir / "A-Regular.ttf")
    _build_minimal_ttf(exp_dir / "B-Regular.ttf")

    captured: dict[str, Any] = {}

    def _fake_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="", stderr="")

    with (
        patch.object(ablation_runner.shutil, "which", return_value="diff3proof"),
        patch.object(ablation_runner.subprocess, "run", side_effect=_fake_run),
    ):
        status, _ = ablation_runner._run_diff3proof_check(exp_dir, out_dir)

    assert status == "ran"
    assert captured.get("encoding") == "utf-8"
    assert captured.get("errors") == "replace"
    assert captured.get("timeout") == 120

    with (
        patch.object(ablation_runner.shutil, "which", return_value="diff3proof"),
        patch.object(
            ablation_runner.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd="diff3proof", timeout=120),
        ),
    ):
        status_to, outputs_to = ablation_runner._run_diff3proof_check(exp_dir, out_dir)

    assert status_to == "error_timeout"
    assert outputs_to == []


def test_f06_cert_subprocess_encoding(tmp_path: Path) -> None:
    """f06: hyperglot and shaperglot subprocess.run calls must specify utf-8 encoding."""
    exp_dir = tmp_path / "exported"
    exp_dir.mkdir()
    _build_minimal_ttf(exp_dir / "A-Regular.ttf")

    calls: list[dict[str, Any]] = []

    def _fake_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="English", stderr="")

    with (
        patch.object(certification_runner.shutil, "which", return_value="fake_bin"),
        patch.object(certification_runner.subprocess, "run", side_effect=_fake_run),
    ):
        detail = certification_runner._probe_external_hyperglot_detail(exp_dir)

    assert "hyperglot=exit:0" in detail
    assert "shaperglot=exit:0" in detail
    assert len(calls) == 2
    for kw in calls:
        assert kw.get("encoding") == "utf-8"
        assert kw.get("errors") == "replace"
