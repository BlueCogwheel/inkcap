"""Recipe-driven 4-tier unified grading harness orchestrator."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from inkcap import (
    certification_runner,
    eval_kit_builder,
    foundry_geometry_qa,
    foundry_kerning_grader,
)
from inkcap.config_io import write_json_report
from inkcap.recipe import BuildRecipe

ALLOWED_TIERS: tuple[str, ...] = ("fast", "standard", "release", "studio")


def render_refinement_scorecard_md(scorecard: dict[str, Any]) -> str:
    """Render a RefinementScorecard dictionary as Markdown."""
    tier = scorecard.get("tier", "unknown")
    gate_status = scorecard.get("gate_status", "WARN")
    wall_seconds = float(scorecard.get("wall_seconds", 0.0))
    actions = list(scorecard.get("actions_ranked", []))
    skipped = list(scorecard.get("skipped_probes", []))

    lines = [
        "# Inkcap Refinement Action Scorecard",
        "",
        f"- Tier: `{tier}`",
        f"- Gate status: `{gate_status}`",
        f"- Wall time: `{wall_seconds:.3f}s`",
        "",
        "## Ranked Actions",
    ]
    if not actions:
        lines.append("- None")
    else:
        for item in actions:
            prio = item.get("priority", "P2")
            tool = item.get("tool", "harness")
            msg = item.get("message", "")
            lines.append(f"- [{prio}] {tool}: {msg}")

    lines.extend(["", "## Skipped Probes"])
    if not skipped:
        lines.append("- None")
    else:
        for probe in skipped:
            lines.append(f"- `{probe.get('probe', 'unknown')}`: {probe.get('reason', '')}")
    lines.append("")
    return "\n".join(lines)


def _discover_exported_fonts(exported_dir: Path) -> list[Path]:
    if not exported_dir.is_dir():
        return []
    return sorted(exported_dir.rglob("*.ttf"))


def _rank_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {"P0": 0, "P1": 1, "P2": 2}
    return sorted(actions, key=lambda item: order.get(str(item.get("priority", "P2")), 3))


def _extract_foundry_cfgs(recipe: BuildRecipe) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_harness = getattr(recipe, "harness", None)
    foundry = raw_harness.get("foundry", {}) if isinstance(raw_harness, dict) else {}
    kern_cfg = dict(foundry.get("kern_on", {})) if isinstance(foundry, dict) else {}
    geom_cfg = dict(foundry.get("geometry", {})) if isinstance(foundry, dict) else {}
    fea_path = geom_cfg.get("fea_path")
    if isinstance(fea_path, (str, Path)) and Path(fea_path).is_file():
        geom_cfg["fea_text"] = Path(fea_path).read_text(encoding="utf-8")
    return kern_cfg, geom_cfg


def run_grade_tier(
    recipe: BuildRecipe,
    tier: str,
    out_dir: Path,
    exported_dir: Path | None = None,
    proofs_dir: Path | None = None,
    eval_kit_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute one unified grading tier and emit refinement scorecard artifacts."""
    if tier not in ALLOWED_TIERS:
        allowed = ", ".join(ALLOWED_TIERS)
        raise ValueError(f"Unsupported tier {tier!r}; expected one of: {allowed}")

    t0 = time.perf_counter()
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    exp_dir = Path(exported_dir) if exported_dir is not None else Path("build/exported")
    prf_dir = Path(proofs_dir) if proofs_dir is not None else Path("build/proofs")
    evl_dir = Path(eval_kit_dir) if eval_kit_dir is not None else Path("build/eval_kit")
    kern_cfg, geom_cfg = _extract_foundry_cfgs(recipe)

    ttfs = _discover_exported_fonts(exp_dir)
    skipped_probes: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    kern_reports: list[dict[str, Any]] = []
    geom_reports: list[dict[str, Any]] = []
    cert_summary: dict[str, Any] | None = None

    if not ttfs:
        skipped_probes.append(
            {"probe": "foundry_qa", "reason": f"No TTF files found in {exp_dir}"}
        )
        actions.append(
            {
                "priority": "P1",
                "tool": "harness_orchestrator",
                "message": f"Export fonts into {exp_dir} before running full tier '{tier}' checks",
            }
        )
    else:
        limit = 3 if tier == "fast" else len(ttfs)
        for ttf in ttfs[:limit]:
            kern_rep = foundry_kerning_grader.evaluate_kern_consistency(ttf, kern_cfg)
            geom_rep = foundry_geometry_qa.run_foundry_geometry_qa(ttf, geom_cfg)
            kern_reports.append(kern_rep)
            geom_reports.append(geom_rep)

            for clash in kern_rep["clash_violations"][:5]:
                actions.append(
                    {
                        "priority": "P0",
                        "tool": "KerningGrader",
                        "message": f"{ttf.name}: clash on {clash['pair']} (kern={clash['kern']})",
                    }
                )
            for contra in kern_rep["contradictions"][:5]:
                actions.append(
                    {
                        "priority": "P2",
                        "tool": "KerningGrader",
                        "message": (
                            f"{ttf.name}: {contra['kind']} "
                            f"({contra['pair_a']} vs {contra['pair_b']})"
                        ),
                    }
                )
            for err in geom_rep["redarrow_errors"][:5]:
                actions.append(
                    {
                        "priority": "P1",
                        "tool": "OutlineQA",
                        "message": (
                            f"{ttf.name} {err.get('glyph', '?')}: {err.get('rule', 'error')}"
                        ),
                    }
                )

    if tier in {"release", "studio"}:
        cert_dir = (
            Path("build/certification")
            if target_dir.parts[-3:] == ("build", "grade", tier)
            else target_dir / "certification"
        )
        if ttfs:
            cpfont_report = prf_dir.parent / "qc" / "cpfont" / "qc_report.json"
            cert_summary = certification_runner.run_local_certification(
                exported_dir=exp_dir,
                proofs_dir=prf_dir,
                eval_kit_dir=evl_dir,
                out_dir=cert_dir,
                recipe=recipe,
                cpfont_report_path=cpfont_report if cpfont_report.is_file() else None,
            )
            if not cert_summary.get("self_attestation_valid", True):
                actions.append(
                    {
                        "priority": "P0",
                        "tool": "certification_runner",
                        "message": "Forbidden certification claim detected in CERTIFICATION.md",
                    }
                )
            elif not cert_summary.get("all_local_passed", False):
                actions.append(
                    {
                        "priority": "P1",
                        "tool": "certification_runner",
                        "message": "One or more local certification checks are pending or failed",
                    }
                )
        else:
            skipped_probes.append(
                {"probe": "certification_runner", "reason": "No exported TTFs available"}
            )

    studio_summary: dict[str, Any] | None = None
    if tier == "studio":
        if ttfs:
            studio_summary = eval_kit_builder.build_perceptual_eval_kit(
                exported_dir=exp_dir,
                out_dir=evl_dir,
                recipe=recipe,
                proofs_dir=prf_dir,
            )
            ocr_status = studio_summary["ocr_report"]["status"]
            jury_status = studio_summary["jury_bundle"]["status"]
            if ocr_status != "ok":
                skipped_probes.append(
                    {"probe": "ocr_margin_probe", "reason": ocr_status}
                )
            if jury_status != "ok":
                skipped_probes.append(
                    {"probe": "colab_vlm_jury", "reason": jury_status}
                )
        else:
            skipped_probes.append(
                {"probe": "tier4_local_ai", "reason": f"No exported TTFs found in {exp_dir}"}
            )

    ranked_actions = _rank_actions(actions)
    has_p0 = any(a.get("priority") == "P0" for a in ranked_actions)
    if tier == "studio":
        gate_status = "ADVISORY"
    elif has_p0:
        gate_status = "FAIL"
    elif not ttfs or ranked_actions:
        gate_status = "WARN"
    else:
        gate_status = "PASS"

    wall_seconds = max(0.0, time.perf_counter() - t0)
    scorecard: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "tier": tier,
        "gate_status": gate_status,
        "wall_seconds": round(wall_seconds, 6),
        "font_count": len(ttfs),
        "skipped_probes": skipped_probes,
        "actions_ranked": ranked_actions,
        "kern_summary": {
            "fonts_checked": len(kern_reports),
            "clash_count": sum(len(r["clash_violations"]) for r in kern_reports),
            "contradiction_count": sum(len(r["contradictions"]) for r in kern_reports),
        },
        "geometry_summary": {
            "fonts_checked": len(geom_reports),
            "redarrow_error_count": sum(len(r["redarrow_errors"]) for r in geom_reports),
            "redarrow_warning_count": sum(len(r["redarrow_warnings"]) for r in geom_reports),
        },
        "certification": cert_summary,
        "studio": studio_summary,
    }

    json_path = write_json_report(target_dir / "refinement_scorecard.json", scorecard)
    md_path = target_dir / "REFINEMENT_SCORECARD.md"
    md_path.write_text(render_refinement_scorecard_md(scorecard), encoding="utf-8")
    scorecard["scorecard_json_path"] = str(json_path)
    scorecard["scorecard_md_path"] = str(md_path)
    return scorecard


def register_cli_subcommands(subparsers: Any) -> None:
    """Register unified `grade` and `studio` CLI subcommands."""
    grade_cmd = subparsers.add_parser(
        "grade",
        help="Run unified 4-tier foundry grading and certification harness",
    )
    grade_cmd.add_argument(
        "--recipe", type=Path, required=True, help="Path to the YAML recipe file"
    )
    grade_cmd.add_argument(
        "--tier",
        choices=ALLOWED_TIERS,
        default="release",
        help="Grading execution tier (default: release)",
    )
    grade_cmd.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory for refinement scorecard (default: build/grade/<tier>)",
    )
    studio_cmd = subparsers.add_parser(
        "studio",
        help="Run advisory Tier 4 perceptual studio kit builder or grading pass",
    )
    studio_cmd.add_argument(
        "--recipe", type=Path, required=True, help="Path to the YAML recipe file"
    )
    studio_cmd.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        default=None,
        help="Input directory containing exported fonts (runs Tier 4 eval kit builder when set)",
    )
    studio_cmd.add_argument(
        "--proofs",
        dest="proofs_dir",
        type=Path,
        default=None,
        help="Optional directory containing raster proof PNGs for specimen_vector.html",
    )
    studio_cmd.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic blind assignment seed (default: 42)",
    )
    studio_cmd.add_argument(
        "--ocr-model",
        dest="ocr_model",
        type=Path,
        default=None,
        help="Optional local en_PP-OCRv5_mobile_rec ONNX model path",
    )
    studio_cmd.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory for eval kit or refinement scorecard",
    )
