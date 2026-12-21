"""Blind contract tests for Slice 9: Unified Foundry Grading & Certification Engine."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from inkcap.certification_runner import (
    run_local_certification,
    validate_certification_wording,
)
from inkcap.config_io import read_recipe_file
from inkcap.foundry_geometry_qa import (
    check_redarrow_rules,
    measure_stem_plow_thickness,
    run_foundry_geometry_qa,
)
from inkcap.foundry_kerning_grader import (
    compare_gap_profiles,
    compute_uncertainty_asymmetry,
    evaluate_kern_consistency,
)
from inkcap.harness_orchestrator import (
    render_refinement_scorecard_md,
    run_grade_tier,
)
from inkcap.recipe import BuildRecipe

MISSING_PROFILE_SENTINEL = float(2**30)
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"


def _load_default_recipe() -> BuildRecipe:
    return read_recipe_file(DEFAULT_RECIPE_PATH)


def _extract_floats(obj: Any) -> list[float]:
    values: list[float] = []
    if isinstance(obj, bool):
        return values
    if isinstance(obj, (int, float)):
        values.append(float(obj))
    elif isinstance(obj, dict):
        for val in obj.values():
            values.extend(_extract_floats(val))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            values.extend(_extract_floats(item))
    return values


def _build_minimal_ttf(out_path: Path, family_name: str = "ContractTest") -> Path:
    """Create a real minimal TTF with >= 10 rectilinear glyphs and no kerning."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    glyph_order = [
        ".notdef",
        "space",
        "A",
        "B",
        "C",
        "D",
        "E",
        "F",
        "G",
        "H",
        "I",
        "J",
        "V",
        "a",
        "e",
        "o",
    ]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    cmap = {
        32: "space",
        65: "A",
        66: "B",
        67: "C",
        68: "D",
        69: "E",
        70: "F",
        71: "G",
        72: "H",
        73: "I",
        74: "J",
        86: "V",
        97: "a",
        101: "e",
        111: "o",
    }
    fb.setupCharacterMap(cmap)

    glyf: dict[str, Any] = {}
    metrics: dict[str, tuple[int, int]] = {}
    for gname in glyph_order:
        pen = TTGlyphPen(None)
        if gname == "space":
            metrics[gname] = (260, 0)
        else:
            # Clean rectilinear vertical stem: x=100..180, y=0..700 (80u stem width)
            pen.moveTo((100, 0))
            pen.lineTo((180, 0))
            pen.lineTo((180, 700))
            pen.lineTo((100, 700))
            pen.closePath()
            metrics[gname] = (280, 100)
        glyf[gname] = pen.glyph()

    fb.setupGlyf(glyf)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable(
        {
            "familyName": family_name,
            "styleName": "Regular",
        }
    )
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, sTypoLineGap=0)
    fb.setupPost()
    fb.save(str(out_path))
    return out_path


def _rect_stem_contour(
    x0: float = 100.0,
    x1: float = 180.0,
    y0: float = 0.0,
    y1: float = 700.0,
) -> dict[str, Any]:
    return {
        "segments": [
            {"type": "line", "p0": (x0, y0), "p1": (x1, y0)},
            {"type": "line", "p0": (x1, y0), "p1": (x1, y1)},
            {"type": "line", "p0": (x1, y1), "p1": (x0, y1)},
            {"type": "line", "p0": (x0, y1), "p1": (x0, y0)},
        ]
    }


def _has_flagged_rule(result: dict[str, Any], needle: str) -> bool:
    needle_low = needle.lower()
    entries = list(result.get("errors", [])) + list(result.get("warnings", []))
    return any(needle_low in json.dumps(item).lower() for item in entries)


# ---------------------------------------------------------------------------
# 1. foundry_kerning_grader
# ---------------------------------------------------------------------------


def test_uncertainty_asymmetry_analytic_canary_and_guards() -> None:
    """Scenario ID: AS-3 — Kern On uncertainty asymmetry U analytic checks."""
    # Analytic canary from slice_9.json: a=40, b=40, spread=0, u_base=1 -> U=1.0
    u_sym = compute_uncertainty_asymmetry(40.0, 40.0, 0.0, u_base=1.0)
    assert u_sym == pytest.approx(1.0, abs=1e-6)

    # Hand-calculated asymmetric fixture:
    # r = min(10/40, 40/10) = 0.25
    # delta = |10 - 40| * (1 - 0.25) = 22.5
    # U = 0.5 + 0.046875 * 16.0 + 0.1875 * 22.5 = 0.5 + 0.75 + 4.21875 = 5.46875
    u_asym = compute_uncertainty_asymmetry(10.0, 40.0, 16.0, u_base=0.5)
    assert u_asym == pytest.approx(5.46875, abs=1e-6)

    # Zero-denominator guard: b == 0 -> r = 0.0, delta = 10.0, U = 1.875
    u_zero = compute_uncertainty_asymmetry(10.0, 0.0, 0.0, u_base=0.0)
    assert u_zero == pytest.approx(1.875, abs=1e-6)

    # Opposite-sign guard: a/b < 0 -> r = 0.0, delta = 50.0, U = 9.375
    u_opp = compute_uncertainty_asymmetry(-10.0, 40.0, 0.0, u_base=0.0)
    assert u_opp == pytest.approx(9.375, abs=1e-6)


def test_compare_gap_profiles_quadratic_canary_and_sentinel_guard() -> None:
    """Scenario ID: AS-3 — Envelope-limited gap kernel, q(64)=64.5, sentinel skip."""
    # Analytic canary: q(64.0) = 64.0 + 64^2 / 8192 = 64.5 (diff magnitude 0.5 at tail)
    q_res = compare_gap_profiles([64.0] * 25, [64.0] * 25)
    assert isinstance(q_res, dict)
    assert len(q_res) > 0
    q_vals = _extract_floats(q_res)
    assert q_vals
    assert all(math.isfinite(v) for v in q_vals)
    assert any(
        abs(v) == pytest.approx(0.5, abs=1e-4) or v == pytest.approx(64.5, abs=1e-4)
        for v in q_vals
    )

    # Zero profile produces zero/near-zero magnitude values
    zero_res = compare_gap_profiles([0.0] * 25, [0.0] * 25)
    zero_vals = _extract_floats(zero_res)
    assert zero_vals
    assert all(v == pytest.approx(0.0, abs=1e-6) for v in zero_vals)

    # Missing-profile sentinel 2**30 must be skipped when updating envelope
    g_a = [20.0] * 25
    g_b_sentinel = [20.0] * 20 + [MISSING_PROFILE_SENTINEL] * 5
    sent_res = compare_gap_profiles(g_a, g_b_sentinel)
    sent_vals = _extract_floats(sent_res)
    assert sent_vals
    assert all(math.isfinite(v) and abs(v) < 1e6 for v in sent_vals)

    # Envelope slope limiter: delta_clamped = min(g-e, 0.125 + 0.5*(g-e), 56.0)
    # Huge step from 10->200 and 10->500 both clamp to +56.0 on the jump slice
    jump_a = [10.0] * 20 + [10.0, 200.0, 200.0, 200.0, 200.0]
    jump_b = [10.0] * 20 + [10.0, 500.0, 500.0, 500.0, 500.0]
    jump_res = compare_gap_profiles(jump_a, jump_b)
    jump_vals = _extract_floats(jump_res)
    assert jump_vals
    assert all(math.isfinite(v) and abs(v) < 500.0 for v in jump_vals)

    # Head-20 sensitivity: difference in first 20 slices must affect output
    head_diff = compare_gap_profiles([30.0] * 20, [10.0] * 20)
    head_vals = _extract_floats(head_diff)
    assert any(abs(v) > 1.0 for v in head_vals)


def test_evaluate_kern_consistency_real_ttf_windows_unicode_path(tmp_path: Path) -> None:
    """Scenario ID: AS-3 — Real unkerned TTF in Unicode/spaces path."""
    font_path = _build_minimal_ttf(tmp_path / "Font Test (2026)" / "café.ttf")
    report = evaluate_kern_consistency(font_path, {})

    expected_keys = {
        "pair_count",
        "clash_violations",
        "contradictions",
        "worst_uncertainty_u",
        "bootstrap_zero_pairs",
    }
    assert expected_keys.issubset(report.keys())
    assert report["pair_count"] >= 10
    assert report["clash_violations"] == []
    assert report["contradictions"] == []
    assert math.isfinite(report["worst_uncertainty_u"])
    assert report["worst_uncertainty_u"] >= 0.0
    assert report["bootstrap_zero_pairs"] >= 10


# ---------------------------------------------------------------------------
# 2. foundry_geometry_qa
# ---------------------------------------------------------------------------


def test_redarrow_rules_killed_traps_and_max_nodes_guard() -> None:
    """Scenario ID: AS-3 — Verify all 3 killed RedArrow bugs are fixed."""
    # (a) Vertical SemiHV uses atan2(1, 31) (~1.848 deg), NOT atan2(31, 1) (~88.15 deg)
    near_vert_contour = [
        {"segments": [{"type": "line", "p0": (0.0, 0.0), "p1": (1.5, 100.0)}]}
    ]
    res_near = check_redarrow_rules(near_vert_contour, 1000, {})
    assert _has_flagged_rule(res_near, "semi")

    # ~3.03 deg vertical tilt is outside atan2(1, 31) and must NOT be flagged SemiHV
    tilted_contour = [
        {"segments": [{"type": "line", "p0": (0.0, 0.0), "p1": (5.3, 100.0)}]}
    ]
    res_tilted = check_redarrow_rules(tilted_contour, 1000, {})
    assert not _has_flagged_rule(res_tilted, "semi")

    # (b) BboxHandles MUST include bb_right (handle strictly right of max(x0, x1))
    bb_right_contour = [
        {
            "segments": [
                {
                    "type": "cubic",
                    "p0": (0.0, 0.0),
                    "p1": (120.0, 30.0),
                    "p2": (120.0, 70.0),
                    "p3": (100.0, 100.0),
                }
            ]
        }
    ]
    res_bb = check_redarrow_rules(bb_right_contour, 1000, {})
    assert _has_flagged_rule(res_bb, "bbox") or _has_flagged_rule(res_bb, "handle")

    # (c) Spikes angle delta wraps modulo 2*pi across +-pi
    # At (0,0), vectors (-100, 4) [+3.102 rad] and (-100, -4) [-3.102 rad]
    # wrapped delta is ~0.080 rad < 0.49 rad (unwrapped is ~6.203 rad)
    spike_contour = [
        {
            "segments": [
                {"type": "line", "p0": (-100.0, 4.0), "p1": (0.0, 0.0)},
                {"type": "line", "p0": (0.0, 0.0), "p1": (-100.0, -4.0)},
                {"type": "line", "p0": (-100.0, -4.0), "p1": (-100.0, 4.0)},
            ]
        }
    ]
    res_spike = check_redarrow_rules(spike_contour, 1000, {})
    assert _has_flagged_rule(res_spike, "spike")

    # (d) Contours exceeding max_nodes=150 are skipped without crashing
    n_pts = 200
    circle_pts = [
        (
            100.0 * math.cos(2.0 * math.pi * i / n_pts),
            100.0 * math.sin(2.0 * math.pi * i / n_pts),
        )
        for i in range(n_pts)
    ]
    huge_contour = [
        {
            "segments": [
                {
                    "type": "line",
                    "p0": circle_pts[i],
                    "p1": circle_pts[(i + 1) % n_pts],
                }
                for i in range(n_pts)
            ]
        }
    ]
    res_huge = check_redarrow_rules(huge_contour, 1000, {})
    assert isinstance(res_huge.get("errors"), list)
    assert isinstance(res_huge.get("warnings"), list)


def test_measure_stem_plow_thickness_rect_anchored_and_italic() -> None:
    """Scenario ID: AS-3 — StemPlow bilateral ray-caster on 80u stem."""
    contours = [_rect_stem_contour(100.0, 180.0, 0.0, 700.0)]

    live_w = measure_stem_plow_thickness(
        contours, (100.0, 350.0), italic_angle=0.0, anchored=False
    )
    assert live_w is not None
    assert live_w == pytest.approx(80.0, abs=0.5)

    anchored_w = measure_stem_plow_thickness(
        contours, (100.0, 350.0), italic_angle=0.0, anchored=True
    )
    assert anchored_w is not None
    assert anchored_w == pytest.approx(80.0, abs=0.5)

    italic_w = measure_stem_plow_thickness(
        contours, (100.0, 350.0), italic_angle=12.0, anchored=False
    )
    assert italic_w is None or (math.isfinite(italic_w) and italic_w > 0.0)


def test_run_foundry_geometry_qa_real_ttf(tmp_path: Path) -> None:
    """Scenario ID: AS-3 — Geometry QA report schema and 0.5u quad-error bound."""
    font_path = _build_minimal_ttf(tmp_path / "geom.ttf")
    report = run_foundry_geometry_qa(font_path, {})

    expected_keys = {
        "redarrow_errors",
        "redarrow_warnings",
        "stemplow_stems",
        "quad_curve_max_err_upm1000",
        "fea_lint_issues",
    }
    assert expected_keys.issubset(report.keys())
    assert isinstance(report["redarrow_errors"], list)
    assert isinstance(report["redarrow_warnings"], list)
    assert isinstance(report["stemplow_stems"], dict)
    assert isinstance(report["fea_lint_issues"], list)
    assert math.isfinite(report["quad_curve_max_err_upm1000"])
    assert report["quad_curve_max_err_upm1000"] <= 0.5


# ---------------------------------------------------------------------------
# 3. certification_runner
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "forbidden_claim",
    [
        "DIN 1450 Certified",
        "ISO 15008 Certified",
        "WCAG Certified",
        "WCAG 3 Compliant",
        "APCA Certified",
        "APCA™ Certified",
        "Google Fonts Official",
        "Google Certified",
        "Clinically Proven",
        "Braille Institute Endorsed",
    ],
)
def test_validate_certification_wording_blocks_forbidden_claims(forbidden_claim: str) -> None:
    """Scenario ID: AS-3 — Legal self-attestation firewall blocks false claims."""
    bad_md = f"# Certification\n\nThis typeface is {forbidden_claim}.\n"
    violations = validate_certification_wording(bad_md)
    assert any(forbidden_claim.lower() in str(v).lower() for v in violations)


def test_validate_certification_wording_accepts_clean_self_attestation() -> None:
    """Scenario ID: AS-3 — Clean self-attestation produces zero violations."""
    clean_md = (
        "# Certification Self-Attestation\n\n"
        "Automated local checks completed with measured readability metrics. "
        "No third-party endorsement is claimed.\n"
    )
    assert validate_certification_wording(clean_md) == []


def test_run_local_certification_artifacts_and_badges(tmp_path: Path) -> None:
    """Scenario ID: AS-3 — Local 9-check certification scorecard & Shields.io JSON."""
    exported_dir = tmp_path / "exported"
    proofs_dir = tmp_path / "proofs"
    eval_kit_dir = tmp_path / "eval_kit"
    out_dir = tmp_path / "cert out (2026)" / "café"

    _build_minimal_ttf(exported_dir / "InkcapSans-Regular.ttf", family_name="Inkcap Sans")
    proofs_dir.mkdir(parents=True, exist_ok=True)
    (proofs_dir / "proof_summary.json").write_text(
        json.dumps({"status": "ok"}), encoding="utf-8"
    )
    eval_kit_dir.mkdir(parents=True, exist_ok=True)
    (eval_kit_dir / "eval_summary.json").write_text(
        json.dumps({"status": "ok"}), encoding="utf-8"
    )

    recipe = _load_default_recipe()
    scorecard = run_local_certification(
        exported_dir=exported_dir,
        proofs_dir=proofs_dir,
        eval_kit_dir=eval_kit_dir,
        out_dir=out_dir,
        recipe=recipe,
        cpfont_report_path=None,
    )

    expected_keys = {
        "report_path",
        "markdown_path",
        "badges_dir",
        "glyphset_tier",
        "badge_count",
        "ci_slsa_status",
        "self_attestation_valid",
        "all_local_passed",
    }
    assert expected_keys.issubset(scorecard.keys())
    assert scorecard["badge_count"] <= 9
    assert scorecard["ci_slsa_status"] == "pending_ci_release"
    assert scorecard["self_attestation_valid"] is True

    report_path = Path(scorecard["report_path"])
    markdown_path = Path(scorecard["markdown_path"])
    badges_dir = Path(scorecard["badges_dir"])
    assert report_path.is_file()
    assert markdown_path.is_file()
    assert badges_dir.is_dir()

    report_data = json.loads(report_path.read_text(encoding="utf-8"))
    assert isinstance(report_data, dict)

    md_text = markdown_path.read_text(encoding="utf-8")
    assert validate_certification_wording(md_text) == []

    badge_files = list(badges_dir.glob("*.json"))
    assert len(badge_files) <= 9
    for bf in badge_files:
        raw_text = bf.read_text(encoding="utf-8")
        assert "raw.githubusercontent.com" not in raw_text
        badge = json.loads(raw_text)
        assert badge["schemaVersion"] == 1
        assert badge["color"] in {"brightgreen", "yellow", "critical"}


# ---------------------------------------------------------------------------
# 4. harness_orchestrator & CLI wiring seam
# ---------------------------------------------------------------------------


def test_render_refinement_scorecard_md_contains_core_fields() -> None:
    """Scenario ID: AS-3 — Refinement scorecard Markdown renders tier/status/actions."""
    scorecard = {
        "tier": "fast",
        "gate_status": "WARN",
        "wall_seconds": 1.25,
        "skipped_probes": [],
        "actions_ranked": [
            {
                "priority": "P0",
                "tool": "RedArrow",
                "message": "Fix spike on glyph A",
            }
        ],
    }
    md = render_refinement_scorecard_md(scorecard)
    assert isinstance(md, str)
    assert len(md.strip()) > 0
    assert "fast" in md.lower()
    assert "warn" in md.lower()
    assert "redarrow" in md.lower() or "fix spike on glyph a" in md.lower()


def test_run_grade_tier_fast_and_invalid_tier(tmp_path: Path) -> None:
    """Scenario ID: AS-3 — Unified 4-tier orchestrator emits JSON + Markdown."""
    recipe = _load_default_recipe()
    out_dir = tmp_path / "grade_fast"
    result = run_grade_tier(recipe, "fast", out_dir)

    assert result["tier"] == "fast"
    assert result["gate_status"] in {"PASS", "WARN", "FAIL", "ADVISORY"}
    assert math.isfinite(result["wall_seconds"])
    assert result["wall_seconds"] >= 0.0
    assert isinstance(result["skipped_probes"], list)
    assert isinstance(result["actions_ranked"], list)

    json_path = out_dir / "refinement_scorecard.json"
    md_path = out_dir / "REFINEMENT_SCORECARD.md"
    assert json_path.is_file()
    assert md_path.is_file()
    assert isinstance(json.loads(json_path.read_text(encoding="utf-8")), dict)
    assert len(md_path.read_text(encoding="utf-8").strip()) > 0

    with pytest.raises(ValueError, match="tier"):
        run_grade_tier(recipe, "bogus", tmp_path / "grade_bogus")


def test_cli_grade_subcommand_wiring(tmp_path: Path) -> None:
    """Scenario ID: AS-3 — CLI seam `python -m inkcap grade --tier fast`."""
    recipe_copy = tmp_path / "default.yaml"
    shutil.copy2(DEFAULT_RECIPE_PATH, recipe_copy)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "grade",
            "--recipe",
            str(recipe_copy),
            "--tier",
            "fast",
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode in (0, 1), proc.stderr or proc.stdout
    scorecard_path = tmp_path / "build" / "grade" / "fast" / "refinement_scorecard.json"
    assert scorecard_path.is_file(), f"Missing {scorecard_path}; stdout={proc.stdout}"
    data = json.loads(scorecard_path.read_text(encoding="utf-8"))
    assert data["tier"] == "fast"
    assert data["gate_status"] in {"PASS", "WARN", "FAIL", "ADVISORY"}
