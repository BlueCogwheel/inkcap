"""Unit tests for honest jury sanity_gate_failed status reporting."""

from __future__ import annotations

import json
from pathlib import Path

from inkcap.perceptual_eval import write_colab_jury_runner


def test_write_colab_jury_runner_surfaces_sanity_gate_failed(tmp_path: Path) -> None:
    jury_dir = tmp_path / "jury"
    jury_dir.mkdir(parents=True)
    crops_dir = tmp_path / "crops"
    crops_dir.mkdir(parents=True)

    # 8/10 anchor pass rate = 0.80 < 0.90 -> sanity_gate_passed must be False.
    pairs = [
        {
            "pair_id": f"cal_{i}",
            "probe_id": "sans_smcp_bold_prose",
            "font_a": "sans",
            "font_b": "degraded_anchor",
            "winner_ab": "A" if i < 8 else "A",
            "winner_ba": "B" if i < 8 else "A",
        }
        for i in range(10)
    ]
    (jury_dir / "jury_results.json").write_text(
        json.dumps({"degraded_anchor_id": "degraded_anchor", "pair_results": pairs}),
        encoding="utf-8",
    )

    bundle = write_colab_jury_runner(jury_dir, probe_manifest=[], crops_dir=crops_dir)
    assert bundle["score_report"]["sanity_gate_passed"] is False
    assert bundle["status"] == "sanity_gate_failed"


def test_write_colab_jury_runner_returns_ok_when_sanity_gate_passes(tmp_path: Path) -> None:
    jury_dir = tmp_path / "jury"
    jury_dir.mkdir(parents=True)
    crops_dir = tmp_path / "crops"
    crops_dir.mkdir(parents=True)

    pairs = [
        {
            "pair_id": f"cal_{i}",
            "probe_id": "sans_smcp_bold_prose",
            "font_a": "sans",
            "font_b": "degraded_anchor",
            "winner_ab": "A",
            "winner_ba": "B",
        }
        for i in range(10)
    ]
    (jury_dir / "jury_results.json").write_text(
        json.dumps({"degraded_anchor_id": "degraded_anchor", "pair_results": pairs}),
        encoding="utf-8",
    )

    bundle = write_colab_jury_runner(jury_dir, probe_manifest=[], crops_dir=crops_dir)
    assert bundle["score_report"]["sanity_gate_passed"] is True
    assert bundle["status"] == "ok"
