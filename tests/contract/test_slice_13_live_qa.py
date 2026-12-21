"""Blind contract tests for Slice 13: Live OCR Margins, EPUBCheck/Ace & Multi-Profile Visual QA.

Derived strictly from:
- .intent/intent.json (AS-1, AS-3, AS-4)
- .blueprint/slices/slice_13.json (VS-13.1, VS-13.2, VS-13.3)
- .blueprint/blueprint.json (state_machine)
"""

from __future__ import annotations

import hashlib
import json
import math
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECIPE = REPO_ROOT / "recipes" / "default.yaml"
EXPORTED_DIR = REPO_ROOT / "build" / "exported"
RELEASE_ROOT = REPO_ROOT / "dist" / "inkcap-release"
EPUB_SAMPLE_01 = REPO_ROOT / "build" / "eval_kit" / "Sample-01.epub"
EPUB_SAMPLE_02 = REPO_ROOT / "build" / "eval_kit" / "Sample-02.epub"
EPUB_BADGE_JSON = REPO_ROOT / "build" / "certification" / "badges" / "epub_accessibility.json"
EXPECTED_MODEL_NAME = "en_PP-OCRv5_mobile_rec"
EXPECTED_DICT_LINES = 436
EXPECTED_NUM_CLASSES = 438
BANNED_BLIND_NAMES = ("Inkcap Sans", "Inkcap Serif", "Inkcap Mono")


def _write_fake_ocr_cache(
    cache_dir: Path,
    *,
    dict_lines: int = EXPECTED_DICT_LINES,
    model_bytes: bytes = b"fake-onnx-payload",
    corrupt_manifest_sha: bool = False,
) -> Path:
    model_dir = cache_dir / EXPECTED_MODEL_NAME
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / f"{EXPECTED_MODEL_NAME}.onnx"
    dict_path = model_dir / "en_dict_v5.txt"
    model_path.write_bytes(model_bytes)
    dict_content = "\n".join(f"ch_{idx}" for idx in range(dict_lines)) + "\n"
    dict_path.write_text(dict_content, encoding="utf-8")

    model_sha = hashlib.sha256(model_bytes).hexdigest()
    dict_sha = hashlib.sha256(dict_content.encode("utf-8")).hexdigest()
    if corrupt_manifest_sha:
        model_sha = "0" * 64

    manifest = {
        "model_name": EXPECTED_MODEL_NAME,
        "model_path": str(model_path),
        "model_sha256": model_sha,
        "dict_path": str(dict_path),
        "dict_sha256": dict_sha,
        "num_classes": dict_lines + 2,
        "verified": True,
    }
    (model_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return model_dir


def _assert_blind_epub_valid(epub_path: Path) -> None:
    assert epub_path.is_file()
    for banned in BANNED_BLIND_NAMES:
        assert banned.lower() not in epub_path.name.lower()
    with zipfile.ZipFile(epub_path, "r") as zf:
        infos = zf.infolist()
        assert len(infos) >= 2
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        mimetype_bytes = zf.read("mimetype")
        assert mimetype_bytes == b"application/epub+zip"
        for info in infos:
            if info.filename.endswith((".xhtml", ".html", ".opf", ".ncx")):
                text = zf.read(info.filename).decode("utf-8")
                for banned in BANNED_BLIND_NAMES:
                    assert banned not in text


# ---------------------------------------------------------------------------
# VS-13.1: OCR model provisioner & CTC logit margin contracts
# ---------------------------------------------------------------------------


def test_provision_verify_only_empty_cache_fails_cleanly(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1.

    verify_only=True on an empty cache dir (with spaces and Unicode) must raise
    FileNotFoundError when the cached model and dictionary files are missing.
    """
    from inkcap.ocr_model_provisioner import provision_ocr_model_and_dict

    empty_cache = tmp_path / "OCR Cache (2026) café"
    empty_cache.mkdir(parents=True)

    with pytest.raises(FileNotFoundError):
        provision_ocr_model_and_dict(empty_cache, verify_only=True)


def test_resolve_cached_ocr_assets_empty_and_missing(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1.

    resolve_cached_ocr_assets must return (None, None) for missing or empty dirs.
    """
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    missing_dir = tmp_path / "Missing Cache (2026) café"
    assert resolve_cached_ocr_assets(missing_dir) == (None, None)

    empty_dir = tmp_path / "Empty Cache (2026) café"
    empty_dir.mkdir(parents=True)
    assert resolve_cached_ocr_assets(empty_dir) == (None, None)


def test_resolve_cached_ocr_assets_rejects_sha256_mismatch(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1.

    Corrupted SHA-256 manifest must be rejected before running onnxruntime.
    """
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    cache_dir = tmp_path / "Corrupt SHA Cache"
    _write_fake_ocr_cache(cache_dir, corrupt_manifest_sha=True)
    assert resolve_cached_ocr_assets(cache_dir) == (None, None)


def test_resolve_cached_ocr_assets_rejects_dict_0(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1. Empty dictionary (0 lines) must be rejected."""
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    cache_dir = tmp_path / "Bad Dict 0"
    _write_fake_ocr_cache(cache_dir, dict_lines=0)
    assert resolve_cached_ocr_assets(cache_dir) == (None, None)


def test_resolve_cached_ocr_assets_rejects_dict_435(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1. Short dictionary (435 lines) must be rejected."""
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    cache_dir = tmp_path / "Bad Dict 435"
    _write_fake_ocr_cache(cache_dir, dict_lines=435)
    assert resolve_cached_ocr_assets(cache_dir) == (None, None)


def test_resolve_cached_ocr_assets_rejects_dict_437(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1. Oversized dictionary (437 lines) must be rejected."""
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    cache_dir = tmp_path / "Bad Dict 437"
    _write_fake_ocr_cache(cache_dir, dict_lines=437)
    assert resolve_cached_ocr_assets(cache_dir) == (None, None)


def test_ctc_logit_margin_analytic_canary() -> None:
    """Scenario ID: AS-3 / VS-13.1.

    Analytic canary: p1=0.9, p2=0.1 -> delta_z_t = ln(0.9) - ln(0.1) ~= 2.197225.
    Also guards log(max(p, 1e-30)) clamp finiteness when p2=0.0.
    """
    from inkcap.ocr_margin_probe import compute_ctc_logit_margins
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    assert resolve_cached_ocr_assets(REPO_ROOT / "cache" / "models")[0] is not None

    probs = np.zeros((1, EXPECTED_NUM_CLASSES), dtype=np.float64)
    probs[0, 1] = 0.9
    probs[0, 2] = 0.1
    result = compute_ctc_logit_margins(probs, eps=1e-30)
    assert result["min_logit_margin"] == pytest.approx(2.197225, abs=1e-5)

    extreme = np.zeros((1, EXPECTED_NUM_CLASSES), dtype=np.float64)
    extreme[0, 1] = 1.0
    extreme_result = compute_ctc_logit_margins(extreme, eps=1e-30)
    expected_extreme = math.log(1.0) - math.log(1e-30)
    assert math.isfinite(extreme_result["min_logit_margin"])
    assert extreme_result["min_logit_margin"] == pytest.approx(expected_extreme, rel=1e-5)


# ---------------------------------------------------------------------------
# VS-13.2: Live EPUBCheck, Ace by DAISY & blind EPUB anonymity contracts
# ---------------------------------------------------------------------------


def test_live_epub_accessibility_badge_and_blind_epubs() -> None:
    """Scenario ID: AS-3 / VS-13.2.

    Both blind EPUB samples must remain valid/anonymous and epub_accessibility.json
    must only report color == 'brightgreen' after live EPUBCheck + Ace pass.
    """
    _assert_blind_epub_valid(EPUB_SAMPLE_01)
    _assert_blind_epub_valid(EPUB_SAMPLE_02)

    assert EPUB_BADGE_JSON.is_file()
    badge = json.loads(EPUB_BADGE_JSON.read_text(encoding="utf-8"))
    assert badge["color"] == "brightgreen"


# ---------------------------------------------------------------------------
# VS-13.3: Multi-profile visual QA & monotonic weight progression contracts
# ---------------------------------------------------------------------------


def test_verify_optical_weight_progression_analytic_canary() -> None:
    """Scenario ID: AS-3 / AS-4 / VS-13.3.

    Analytic canary: {'carta_1300': 0.18, 'xteink': 0.21, 'kaleido_3': 0.24}
    -> monotonic_weight_passed=True, min_delta=0.03 (abs <= 1e-6).
    """
    from inkcap.profile_visual_qa import verify_optical_weight_progression

    result = verify_optical_weight_progression(
        {"carta_1300": 0.18, "xteink": 0.21, "kaleido_3": 0.24}
    )
    assert result["monotonic_weight_passed"] is True
    assert result["min_delta"] == pytest.approx(0.03, abs=1e-6)


def test_verify_optical_weight_progression_rejects_flat() -> None:
    """Scenario ID: AS-3 / AS-4 / VS-13.3. Flat coverage must fail monotonicity."""
    from inkcap.profile_visual_qa import verify_optical_weight_progression

    result = verify_optical_weight_progression(
        {"carta_1300": 0.20, "xteink": 0.20, "kaleido_3": 0.20}
    )
    assert result["monotonic_weight_passed"] is False
    assert result["min_delta"] == pytest.approx(0.0, abs=1e-6)


def test_verify_optical_weight_progression_rejects_inverted() -> None:
    """Scenario ID: AS-3 / AS-4 / VS-13.3. Inverted coverage must fail monotonicity."""
    from inkcap.profile_visual_qa import verify_optical_weight_progression

    result = verify_optical_weight_progression(
        {"carta_1300": 0.24, "xteink": 0.21, "kaleido_3": 0.18}
    )
    assert result["monotonic_weight_passed"] is False
    assert result["min_delta"] == pytest.approx(-0.03, abs=1e-6)


def test_verify_optical_weight_progression_rejects_missing_key() -> None:
    """Scenario ID: AS-3 / AS-4 / VS-13.3. Missing profile key must raise ValueError."""
    from inkcap.profile_visual_qa import verify_optical_weight_progression

    with pytest.raises(ValueError, match=r".+"):
        verify_optical_weight_progression({"carta_1300": 0.18, "xteink": 0.21})


def test_verify_optical_weight_progression_rejects_negative_coverage() -> None:
    """Scenario ID: AS-3 / AS-4 / VS-13.3. Coverage < 0.0 must raise ValueError."""
    from inkcap.profile_visual_qa import verify_optical_weight_progression

    with pytest.raises(ValueError, match=r".+"):
        verify_optical_weight_progression(
            {"carta_1300": -0.01, "xteink": 0.21, "kaleido_3": 0.24}
        )


def test_verify_optical_weight_progression_rejects_above_one_coverage() -> None:
    """Scenario ID: AS-3 / AS-4 / VS-13.3. Coverage > 1.0 must raise ValueError."""
    from inkcap.profile_visual_qa import verify_optical_weight_progression

    with pytest.raises(ValueError, match=r".+"):
        verify_optical_weight_progression(
            {"carta_1300": 0.18, "xteink": 0.21, "kaleido_3": 1.05}
        )


def test_render_multiprofile_proof_sheets_real_release(tmp_path: Path) -> None:
    """Scenario ID: AS-1 / AS-3 / AS-4 / VS-13.3.

    Renders 3x nearest-neighbor proof sheets against real dist/inkcap-release
    and validates monotonic static ink coverage plus 6 KOReader variable fonts.
    """
    from inkcap.profile_visual_qa import render_multiprofile_proof_sheets

    assert RELEASE_ROOT.is_dir()
    out_dir = tmp_path / "Multi Profile QA (2026) café"
    report = render_multiprofile_proof_sheets(RELEASE_ROOT, out_dir)

    sheet_path = Path(report["comparison_sheet_path"])
    assert sheet_path.is_file()
    with Image.open(sheet_path) as img:
        assert img.format == "PNG"
        assert img.mode == "RGB"
        assert img.width > 0
        assert img.height > 0

    coverage = report["static_profile_coverage"]
    assert 0.0 <= coverage["carta_1300"] <= 1.0
    assert 0.0 <= coverage["xteink"] <= 1.0
    assert 0.0 <= coverage["kaleido_3"] <= 1.0
    assert coverage["carta_1300"] < coverage["xteink"] < coverage["kaleido_3"]
    assert report["monotonic_weight_passed"] is True
    assert report["variable_font_count"] == 6
    assert report["variable_interpolation_passed"] is True


# ---------------------------------------------------------------------------
# Wiring seam integration tests (real entrypoints, zero mocks)
# ---------------------------------------------------------------------------


def test_seam_eval_kit_builder_runs_live_ocr_probe(tmp_path: Path) -> None:
    """Scenario ID: AS-3 / VS-13.1 (Seam 1: eval_kit_builder -> ocr_model_provisioner).

    build_perceptual_eval_kit must auto-discover the provisioned ONNX model and
    record status='ok', finite min_logit_margin, and Sans/Serif/Mono strips.
    """
    from inkcap.config_io import read_recipe_file
    from inkcap.eval_kit_builder import build_perceptual_eval_kit
    from inkcap.ocr_model_provisioner import resolve_cached_ocr_assets

    assert DEFAULT_RECIPE.is_file()
    assert EXPORTED_DIR.is_dir()
    model_path, dict_path = resolve_cached_ocr_assets(REPO_ROOT / "cache" / "models")
    assert model_path is not None
    assert dict_path is not None
    recipe = read_recipe_file(DEFAULT_RECIPE)
    out_dir = tmp_path / "eval_kit_live"

    build_perceptual_eval_kit(EXPORTED_DIR, out_dir, recipe, seed=42)

    report_path = out_dir / "eval_kit_report.json"
    assert report_path.is_file()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    ocr_probe = report["ocr_probe"]
    assert ocr_probe["status"] == "ok"
    assert isinstance(ocr_probe["min_logit_margin"], float)
    assert math.isfinite(ocr_probe["min_logit_margin"])

    strip_results = ocr_probe["strip_results"]
    assert len(strip_results) >= 3
    joined_labels = " ".join(str(item) for item in strip_results).lower()
    for family in ("sans", "serif", "mono"):
        assert family in joined_labels

    _assert_blind_epub_valid(out_dir / "Sample-01.epub")
    _assert_blind_epub_valid(out_dir / "Sample-02.epub")


def test_seam_cli_live_verify_subcommand(tmp_path: Path) -> None:
    """Scenario ID: AS-1 / AS-3 / AS-4 / VS-13.3 (Seam 2: cli.main -> profile_visual_qa).

    `python -m inkcap live-verify` must succeed with exit code 0 and emit
    profile_qa_report.json plus multiprofile_comparison_3x_nearest.png.
    """
    import subprocess
    import sys

    from inkcap import cli
    from inkcap.profile_visual_qa import render_multiprofile_proof_sheets

    out_dir = tmp_path / "live_qa_cli"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "live-verify",
            "--recipe",
            str(DEFAULT_RECIPE),
            "--release-root",
            str(RELEASE_ROOT),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0
    assert cli.main is not None

    report_path = out_dir / "profile_qa_report.json"
    assert report_path.is_file()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    hook_report = render_multiprofile_proof_sheets(RELEASE_ROOT, tmp_path / "live_qa_hook")
    assert report["variable_font_count"] == hook_report["variable_font_count"]
    assert report["monotonic_weight_passed"] is True
    assert report["variable_font_count"] == 6
    assert report["variable_interpolation_passed"] is True
    coverage = report["static_profile_coverage"]
    assert coverage["carta_1300"] < coverage["xteink"] < coverage["kaleido_3"]

    png_path = out_dir / "multiprofile_comparison_3x_nearest.png"
    assert png_path.is_file()
    with Image.open(png_path) as img:
        assert img.format == "PNG"
        assert img.mode == "RGB"
        assert img.width > 0
        assert img.height > 0


def test_seam_cli_live_verify_missing_recipe(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """State-machine transition: Empty -> Loading -> Error on invalid recipe input."""
    from inkcap import cli

    missing_recipe = tmp_path / "does_not_exist.yaml"
    out_dir = tmp_path / "live_qa_error"
    exit_code = cli.main(
        [
            "live-verify",
            "--recipe",
            str(missing_recipe),
            "--release-root",
            str(RELEASE_ROOT),
            "--out",
            str(out_dir),
        ]
    )
    captured = capsys.readouterr()
    assert "invalid choice" not in captured.err.lower()
    assert exit_code != 0
    assert not (out_dir / "profile_qa_report.json").exists()
