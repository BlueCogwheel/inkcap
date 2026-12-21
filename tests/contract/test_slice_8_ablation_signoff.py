"""Blind contract tests for Slice 8: Cross-Stage Ablation Runner & Full Visual Signoff."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from inkcap.ablation_runner import generate_ablation_diffs

ABLATION_STAGE_NAMES = (
    "baseline",
    "+weight",
    "+vertical metrics",
    "+ppem calibration",
    "+SVTCA[Y]",
)
EXPORTED_DIR = Path("build/exported")
RECIPE_PATH = Path("recipes/default.yaml")
PRUNED_BLOAT_TOKENS = (
    "a-02",
    "a-04",
    "a-06",
    "porespy",
    "hirschberg",
    "ssim",
    "qc-ac-3",
    "rapidocr",
)

_CLI_RUN_CACHE: dict[str, tuple[subprocess.CompletedProcess[str], Path]] = {}


def _discover_exported_ttfs(limit: int = 5) -> list[Path]:
    """Return real exported TTF paths from build/exported, failing if missing."""
    if not EXPORTED_DIR.exists():
        pytest.fail(f"Expected exported fonts directory to exist: {EXPORTED_DIR}")
    ttfs = sorted(EXPORTED_DIR.rglob("*.ttf"))
    if len(ttfs) < 2:
        pytest.fail(f"Expected at least 2 exported .ttf files in {EXPORTED_DIR}, found {len(ttfs)}")
    return ttfs[:limit]


def _build_stage_fonts() -> list[tuple[str, Path]]:
    """Pair the 5 required ablation stage labels with real exported font files."""
    ttfs = _discover_exported_ttfs(limit=len(ABLATION_STAGE_NAMES))
    return [
        (stage_name, ttfs[idx % len(ttfs)])
        for idx, stage_name in enumerate(ABLATION_STAGE_NAMES)
    ]


def _run_verify_proof_release(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run Tier 3 verify-proof CLI once per test module and cache the outcome."""
    cache_key = "release"
    if cache_key not in _CLI_RUN_CACHE:
        out_dir = tmp_path_factory.mktemp("slice8_proofs") / "proofs"
        cmd = [
            sys.executable,
            "-m",
            "inkcap",
            "verify-proof",
            "--tier",
            "release",
            "--recipe",
            str(RECIPE_PATH),
            "--in",
            str(EXPORTED_DIR),
            "--out",
            str(out_dir),
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        _CLI_RUN_CACHE[cache_key] = (result, out_dir)
    return _CLI_RUN_CACHE[cache_key]


def _load_release_report(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, Any], Path]:
    """Assert CLI exited 0 and load the emitted Slice 8 JSON report."""
    result, out_dir = _run_verify_proof_release(tmp_path_factory)
    assert result.returncode == 0, (
        f"verify-proof --tier release failed with exit code {result.returncode}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    preferred = out_dir / "ablation_report.json"
    if preferred.is_file():
        report_path = preferred
    else:
        candidates = sorted(out_dir.glob("*.json"))
        assert candidates, f"No JSON report emitted under {out_dir}"
        report_path = candidates[0]
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), f"Expected JSON object in {report_path}"
    return payload, out_dir


def _iter_dicts(node: Any) -> list[dict[str, Any]]:
    """Collect all nested dict nodes from a parsed JSON document."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_iter_dicts(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_iter_dicts(item))
    return found


def _find_numeric_field(node: dict[str, Any], *keys: str) -> float | None:
    """Return a finite float for the first matching key present on node."""
    for key in keys:
        value = node.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def test_generate_ablation_diffs_creates_stage_pngs_and_unicode_path(tmp_path: Path) -> None:
    """Scenario ID: AS-3. Single-parameter ablation diffs emit valid PNGs on Unicode paths."""
    stage_fonts = _build_stage_fonts()
    out_dir = tmp_path / "Proof Output (2026)" / "café"

    diff_paths = generate_ablation_diffs(stage_fonts, out_dir)

    assert isinstance(diff_paths, list)
    assert len(diff_paths) >= len(stage_fonts) - 1
    for path in diff_paths:
        assert isinstance(path, Path)
        assert path.is_file(), f"Ablation diff PNG missing: {path}"
        assert path.suffix.lower() == ".png"
        assert path.stat().st_size > 0
        with Image.open(path) as img:
            assert img.mode in {"L", "RGB", "RGBA"}
            assert img.width > 0
            assert img.height > 0


def test_generate_ablation_diffs_rejects_fewer_than_two_stages(tmp_path: Path) -> None:
    """Boundary/negative contract: fewer than two ablation stages must raise ValueError."""
    single_ttf = _discover_exported_ttfs(limit=1)[0]

    with pytest.raises(ValueError, match="stage"):
        generate_ablation_diffs([], tmp_path / "empty_out")

    with pytest.raises(ValueError, match="stage"):
        generate_ablation_diffs([("baseline", single_ttf)], tmp_path / "single_out")


def test_generate_ablation_diffs_idempotent_outputs(tmp_path: Path) -> None:
    """Algebraic property: repeating ablation generation produces identical output layout."""
    stage_fonts = _build_stage_fonts()
    out_dir = tmp_path / "idempotent_ablation"

    first = generate_ablation_diffs(stage_fonts, out_dir)
    second = generate_ablation_diffs(stage_fonts, out_dir)

    assert [p.name for p in first] == [p.name for p in second]
    assert len(first) >= len(stage_fonts) - 1
    for p1, p2 in zip(first, second, strict=True):
        with Image.open(p1) as img1, Image.open(p2) as img2:
            assert img1.size == img2.size


def test_verify_proof_release_cli_emits_valid_proof_sheet(tmp_path: Path) -> None:
    """Scenario ID: AS-3. Release CLI produces a non-blank proof_sheet.png artifact."""
    out_dir = tmp_path / "proofs"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "verify-proof",
            "--tier",
            "release",
            "--recipe",
            str(RECIPE_PATH),
            "--in",
            str(EXPORTED_DIR),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, (
        f"verify-proof --tier release failed with exit code {result.returncode}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    proof_sheet = out_dir / "proof_sheet.png"
    assert proof_sheet.is_file(), f"Missing proof sheet: {proof_sheet}"
    assert proof_sheet.stat().st_size > 0
    with Image.open(proof_sheet) as img:
        assert img.mode in {"RGB", "RGBA"}
        assert img.width >= 400
        assert img.height >= 300
        pixels = np.asarray(img, dtype=np.float64)
        assert float(pixels.var()) > 0.0, "proof_sheet.png must not be a blank flat image"


@pytest.fixture(scope="module")
def release_report(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, Any], Path]:
    """Assert CLI exited 0 and load the emitted Slice 8 JSON report."""
    return _load_release_report(tmp_path_factory)


def test_slice8_bundle_contract_and_diff3proof(release_report: tuple[dict[str, Any], Path]) -> None:
    """Scenario ID: AS-3. Report satisfies AblationProofBundle and explicit diff3proof status."""
    report, out_dir = release_report

    proof_sheet_path = report.get("proof_sheet_path")
    assert isinstance(proof_sheet_path, str)
    assert proof_sheet_path.strip()
    resolved_sheet = Path(proof_sheet_path)
    if not resolved_sheet.is_absolute() and not resolved_sheet.exists():
        resolved_sheet = out_dir / proof_sheet_path
    assert resolved_sheet.is_file(), f"proof_sheet_path does not exist: {proof_sheet_path}"

    stage_names = report.get("ablation_stage_names")
    assert isinstance(stage_names, list)
    assert len(stage_names) >= 5
    joined_stages = " | ".join(str(name).lower() for name in stage_names)
    for token in ("baseline", "weight", "vertical", "ppem", "svtca"):
        assert token in joined_stages, f"Missing expected stage '{token}' in {stage_names}"

    assert report.get("visual_signoff_ready") is True

    diff3proof_status = report.get("diff3proof_status")
    assert isinstance(diff3proof_status, str)
    assert diff3proof_status.strip()
    if shutil.which("diff3proof") is None:
        assert diff3proof_status == "unavailable_missing_binary"


def test_slice8_advisories_and_quarantine(release_report: tuple[dict[str, Any], Path]) -> None:
    """Scenario ID: AS-3. Advisories, visual-only quarantine, and pruned bloat stay enforced."""
    report, _ = release_report
    serialized_lower = json.dumps(report).lower()
    dicts = _iter_dicts(report)

    assert "ex-s8-a01" in serialized_lower, "Missing EX-S8-A01 480px uniformity advisory metadata"
    assert "ex-s8-a05" in serialized_lower, "Missing EX-S8-A05 RIBBI energy parity metadata"

    ordering_found = False
    for entry in dicts:
        reg_lt_bold = entry.get("regular_lt_bold")
        ital_lt_bi = entry.get("italic_lt_bold_italic")
        if isinstance(reg_lt_bold, bool) and isinstance(ital_lt_bi, bool):
            assert reg_lt_bold is True
            assert ital_lt_bi is True
            ordering_found = True
            break
        ordering = entry.get("ordering")
        if isinstance(ordering, dict):
            if "regular_lt_bold" in ordering and "italic_lt_bold_italic" in ordering:
                assert ordering["regular_lt_bold"] is True
                assert ordering["italic_lt_bold_italic"] is True
                ordering_found = True
                break
        if all(k in entry for k in ("Regular", "Bold", "Italic", "Bold Italic")):
            vals = (entry["Regular"], entry["Bold"], entry["Italic"], entry["Bold Italic"])
            if all(isinstance(v, (int, float)) for v in vals):
                assert float(vals[0]) < float(vals[1])
                assert float(vals[2]) < float(vals[3])
                ordering_found = True
                break
    assert ordering_found, "EX-S8-A05 RIBBI ordering (Regular<Bold, Italic<Bold Italic) absent"

    assert "visual_only" in serialized_lower or "quarantined" in serialized_lower, (
        "Optical-gain and QC-AC-5 preview buffers must be explicitly marked quarantined/visual_only"
    )
    for entry in dicts:
        label = json.dumps({k: entry[k] for k in entry if k in ("id", "name", "metric", "band")})
        label_lower = label.lower()
        if "optical" in label_lower or "qc-ac-5" in label_lower or "cataract" in label_lower:
            if "wired_to_ci_gate" in entry:
                assert entry["wired_to_ci_gate"] is False
            if "ci_gate" in entry:
                assert entry["ci_gate"] is False

    enabled_ci = report.get("enabled_ci_checks")
    assert isinstance(enabled_ci, list), "Report must list enabled_ci_checks"
    enabled_text = " ".join(str(item).lower() for item in enabled_ci)
    for token in PRUNED_BLOAT_TOKENS:
        assert token not in enabled_text, f"Pruned bloat check '{token}' enabled in default CI"

    pruned_section = report.get("pruned_checks")
    assert isinstance(pruned_section, list), "Report must list pruned_checks"
    pruned_text = " ".join(str(item).lower() for item in pruned_section)
    assert "a-02" in pruned_text
    assert "a-04" in pruned_text
    assert "a-06" in pruned_text


def test_slice8_qc_ac5_canaries_and_psf(release_report: tuple[dict[str, Any], Path]) -> None:
    """Scenario ID: AS-3. QC-AC-5 float64 analytic canaries and 2D Cauchy PSF invariants hold."""
    report, _ = release_report
    dicts = _iter_dicts(report)

    expected_canaries = (
        (13.78, 212.0, 2.0, 0.849789, 1.16081),
        (13.78, 150.0, 4.0, 0.601266, 1.64266),
    )
    matched_canaries = 0
    for d_in, ppi, mar, exp_ppa, exp_sigma in expected_canaries:
        found = False
        for entry in dicts:
            e_d = _find_numeric_field(entry, "d_in", "D_in")
            e_ppi = _find_numeric_field(entry, "ppi", "PPI")
            e_mar = _find_numeric_field(entry, "mar", "MAR")
            e_ppa = _find_numeric_field(entry, "px_per_arcmin")
            e_sigma = _find_numeric_field(entry, "sigma_px")
            if None in (e_d, e_ppi, e_mar, e_ppa, e_sigma):
                continue
            assert e_d is not None
            assert e_ppi is not None
            assert e_mar is not None
            assert e_ppa is not None
            assert e_sigma is not None
            if (
                math.isclose(e_d, d_in, abs_tol=1e-2)
                and math.isclose(e_ppi, ppi, abs_tol=1e-2)
                and math.isclose(e_mar, mar, abs_tol=1e-2)
            ):
                assert abs(e_ppa - exp_ppa) <= 1e-4
                assert abs(e_sigma - exp_sigma) <= 1e-4
                found = True
                break
        assert found, f"Missing QC-AC-5 canary for D_in={d_in}, PPI={ppi}, MAR={mar}"
        matched_canaries += 1
    assert matched_canaries == 2

    psf_checked = False
    for entry in dicts:
        psf_sum = _find_numeric_field(entry, "psf_sum", "cauchy_psf_sum")
        exponent = _find_numeric_field(entry, "exponent", "cauchy_exponent")
        sigma_core = _find_numeric_field(entry, "sigma_core", "sigma_core_px")
        weight = _find_numeric_field(entry, "w", "weight", "scatter_weight")
        if None in (psf_sum, exponent, sigma_core, weight):
            continue
        assert psf_sum is not None
        assert exponent is not None
        assert sigma_core is not None
        assert weight is not None
        assert abs(psf_sum - 1.0) <= 1e-6
        assert math.isclose(exponent, -1.5, abs_tol=1e-9)
        assert sigma_core <= 0.5
        assert 0.20 <= weight <= 0.40
        psf_checked = True
        break
    assert psf_checked, "Missing QC-AC-5 integrable 2D Cauchy PSF normalization/parameter metadata"
