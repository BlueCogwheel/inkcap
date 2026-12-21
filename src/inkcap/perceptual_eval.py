"""Layer 1 blinded position-swapped AB/BA dual-VLM rubric jury and family probe manifests."""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any

from inkcap.recipe import BuildRecipe

ATOMIC_RUBRIC_AXES: tuple[str, ...] = (
    "grey_evenness",
    "river_absence",
    "confusable_clarity",
    "italic_harmony",
    "bold_counter_headroom",
)

DEFAULT_CROP_VIEWS: tuple[str, ...] = ("normal", "upside_down_180", "squint_blur")

COLAB_JURY_MODELS: tuple[str, ...] = (
    "Qwen/Qwen3-VL-8B-Instruct",
    "OpenGVLab/InternVL3-8B-hf",
)

DEGRADED_ANCHOR_MIN_WIN_RATE = 0.90

DEFAULT_FAMILY_PROBES: tuple[dict[str, Any], ...] = (
    {
        "probe_id": "sans_smcp_bold_prose",
        "family": "sans",
        "anchor": "AtkinsonHyperlegibleNext + Inter",
        "features": ["smcp", "c2sc", "zero", "ss01"],
        "glyphs": ["a", "e", "g", "q", "0", "O", "I", "l"],
        "description": (
            "Inkcap Sans thickened smcp/c2sc and Bold optical pop/headroom next to Regular; "
            "clinical vs warm literary prose feel."
        ),
    },
    {
        "probe_id": "serif_oblique_vs_cursive",
        "family": "serif",
        "anchor": "Literata 3.0 native cursive",
        "features": ["liga", "kern", "onum"],
        "glyphs": ["a", "f", "g", "d", "H", "e", "S", "k"],
        "description": (
            "Inkcap Serif delta-sheared oblique italics vs native cursive italics "
            "(a, f, g crops and full paragraphs)."
        ),
    },
    {
        "probe_id": "mono_compacted_wide_10pt",
        "family": "mono",
        "anchor": "JetBrainsMono",
        "features": ["zero", "tnum"],
        "glyphs": ["m", "w", "M", "W", "`", "0", "O", "1", "l"],
        "description": (
            "Inkcap Mono 8-12% stem-preserving compacted wide glyphs (m, w, M) at 10 pt."
        ),
    },
)


def _normalize_winner(raw: Any) -> str:
    text = str(raw).strip().upper()
    if text in {"A", "B"}:
        return text
    return "TIE"


def score_abba_jury_results(
    pair_results: list[dict[str, Any]],
    degraded_anchor_id: str,
) -> dict[str, Any]:
    """Score position-swapped AB/BA jury verdicts with bias and degraded-anchor gating.

    Equations:
    - Position bias: PB = 2.0 * abs(P(A_wins_first) - 0.5)
    - Swap-flip between [A,B] and [B,A] is strictly scored ``TIE``
    - Sanity gate requires degraded_anchor_win_rate >= 0.90
    """
    a_first_wins = 0
    total_decisive_slots = 0
    anchor_pairs = 0
    anchor_wins = 0

    pair_verdicts: dict[str, str] = {}
    probe_stats: dict[str, dict[str, int]] = {}
    upstream_pairs = 0
    upstream_candidate_wins = 0
    upstream_baseline_wins = 0
    upstream_ties = 0
    upstream_by_family: dict[str, dict[str, int]] = {}
    rubric_axes_complete_pairs = 0
    axis_tallies: dict[str, dict[str, int]] = {
        axis: {"candidate_wins": 0, "opponent_wins": 0, "ties": 0, "missing": 0}
        for axis in ATOMIC_RUBRIC_AXES
    }

    for idx, pair in enumerate(pair_results):
        pair_id = str(pair.get("pair_id", f"pair_{idx}"))
        probe_id = str(pair.get("probe_id", "default"))
        font_a = str(pair.get("font_a", ""))
        font_b = str(pair.get("font_b", ""))
        winner_ab = _normalize_winner(pair.get("winner_ab", "TIE"))
        winner_ba = _normalize_winner(pair.get("winner_ba", "TIE"))

        if winner_ab in {"A", "B"}:
            total_decisive_slots += 1
            if winner_ab == "A":
                a_first_wins += 1
        if winner_ba in {"A", "B"}:
            total_decisive_slots += 1
            if winner_ba == "A":
                a_first_wins += 1

        pick_ab = font_a if winner_ab == "A" else (font_b if winner_ab == "B" else "TIE")
        pick_ba = font_b if winner_ba == "A" else (font_a if winner_ba == "B" else "TIE")
        verdict = pick_ab if (pick_ab != "TIE" and pick_ab == pick_ba) else "TIE"
        pair_verdicts[pair_id] = verdict

        raw_axes_ab = pair.get("axes_ab")
        raw_axes_ba = pair.get("axes_ba")
        axes_ab_dict = raw_axes_ab if isinstance(raw_axes_ab, dict) else {}
        axes_ba_dict = raw_axes_ba if isinstance(raw_axes_ba, dict) else {}
        pair_axes_complete = True
        valid_axis_vals = {"A", "B", "TIE"}
        for axis in ATOMIC_RUBRIC_AXES:
            val_ab = str(axes_ab_dict.get(axis, "")).strip().upper()
            val_ba = str(axes_ba_dict.get(axis, "")).strip().upper()
            if not (val_ab in valid_axis_vals and val_ba in valid_axis_vals):
                pair_axes_complete = False
                axis_tallies[axis]["missing"] += 1
                continue
            axis_pick_ab = font_a if val_ab == "A" else (font_b if val_ab == "B" else "TIE")
            axis_pick_ba = font_b if val_ba == "A" else (font_a if val_ba == "B" else "TIE")
            axis_verdict = (
                axis_pick_ab
                if (axis_pick_ab != "TIE" and axis_pick_ab == axis_pick_ba)
                else "TIE"
            )
            if axis_verdict == font_a:
                axis_tallies[axis]["candidate_wins"] += 1
            elif axis_verdict == font_b:
                axis_tallies[axis]["opponent_wins"] += 1
            else:
                axis_tallies[axis]["ties"] += 1
        if pair_axes_complete:
            rubric_axes_complete_pairs += 1

        bucket = probe_stats.setdefault(probe_id, {"pairs": 0, "ties": 0, "decisive": 0})
        bucket["pairs"] += 1
        if verdict == "TIE":
            bucket["ties"] += 1
        else:
            bucket["decisive"] += 1

        if degraded_anchor_id in (font_a, font_b):
            anchor_pairs += 1
            expected_winner = font_b if font_a == degraded_anchor_id else font_a
            if verdict == expected_winner:
                anchor_wins += 1
        else:
            upstream_pairs += 1
            fam_bucket = upstream_by_family.setdefault(
                font_a, {"pairs": 0, "candidate_wins": 0, "upstream_wins": 0, "ties": 0}
            )
            fam_bucket["pairs"] += 1
            if verdict == font_a:
                upstream_candidate_wins += 1
                fam_bucket["candidate_wins"] += 1
            elif verdict == font_b:
                upstream_baseline_wins += 1
                fam_bucket["upstream_wins"] += 1
            else:
                upstream_ties += 1
                fam_bucket["ties"] += 1

    p_a_first = (a_first_wins / total_decisive_slots) if total_decisive_slots > 0 else 0.5
    position_bias_pb = 2.0 * abs(p_a_first - 0.5)
    degraded_anchor_win_rate = (anchor_wins / anchor_pairs) if anchor_pairs > 0 else 0.0
    sanity_gate_passed = (
        anchor_pairs > 0 and degraded_anchor_win_rate >= DEGRADED_ANCHOR_MIN_WIN_RATE
    )

    return {
        "pair_count": len(pair_results),
        "p_a_first": round(p_a_first, 12),
        "position_bias_pb": round(position_bias_pb, 12),
        "degraded_anchor_id": degraded_anchor_id,
        "degraded_anchor_pairs": anchor_pairs,
        "degraded_anchor_wins": anchor_wins,
        "degraded_anchor_win_rate": round(degraded_anchor_win_rate, 12),
        "sanity_gate_passed": sanity_gate_passed,
        "upstream_comparison": {
            "pairs": upstream_pairs,
            "candidate_wins": upstream_candidate_wins,
            "upstream_wins": upstream_baseline_wins,
            "ties": upstream_ties,
            "candidate_win_rate": round(
                (upstream_candidate_wins / upstream_pairs) if upstream_pairs > 0 else 0.0, 12
            ),
            "by_family": upstream_by_family,
        },
        "rubric_axes": list(ATOMIC_RUBRIC_AXES),
        "rubric_axes_complete_pairs": rubric_axes_complete_pairs,
        "rubric_axes_all_present": (
            bool(pair_results) and rubric_axes_complete_pairs == len(pair_results)
        ),
        "rubric_axis_tallies": axis_tallies,
        "pair_verdicts": pair_verdicts,
        "probe_verdicts": probe_stats,
    }


def build_blind_assignment(font_ids: list[str], seed: int) -> dict[str, str]:
    """Create a deterministic blinded label assignment mapping font IDs to opaque labels."""
    unique_ids: list[str] = []
    seen: set[str] = set()
    for fid in font_ids:
        if fid not in seen:
            unique_ids.append(fid)
            seen.add(fid)

    labels = [f"Candidate-{idx:02d}" for idx in range(1, len(unique_ids) + 1)]
    rng = random.Random(seed)
    rng.shuffle(labels)
    return dict(zip(unique_ids, labels, strict=True))


def build_family_probe_manifest(
    recipe: BuildRecipe,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Build recipe-driven manifest for the mandatory creator family probes."""
    raw_harness = recipe.harness if isinstance(recipe.harness, dict) else {}
    raw_probes = raw_harness.get("probes")

    if isinstance(raw_probes, list) and raw_probes:
        source_probes = raw_probes
    else:
        source_probes = list(DEFAULT_FAMILY_PROBES)

    manifest: list[dict[str, Any]] = []
    for item in source_probes:
        if not isinstance(item, dict):
            continue
        probe_id = str(item.get("probe_id", "")).strip()
        if not probe_id:
            continue
        manifest.append(
            {
                "probe_id": probe_id,
                "family": str(item.get("family", "")),
                "anchor": str(item.get("anchor", "")),
                "features": [str(f) for f in item.get("features", [])],
                "glyphs": [str(g) for g in item.get("glyphs", [])],
                "description": str(item.get("description", "")),
                "crop_views": list(item.get("crop_views", DEFAULT_CROP_VIEWS)),
                "upscale_factor": int(item.get("upscale_factor", 3)),
                "rubric_axes": list(item.get("rubric_axes", ATOMIC_RUBRIC_AXES)),
                "seed": int(seed),
            }
        )
    return manifest


def write_colab_jury_runner(
    out_dir: Path,
    probe_manifest: list[dict[str, Any]],
    crops_dir: Path,
    upstream_crops_dir: Path | None = None,
) -> dict[str, Any]:
    """Emit a self-contained Colab GPU runner script for the dual-VLM AB/BA jury."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    runner_path = target_dir / "colab_jury_runner.py"
    manifest_path = target_dir / "family_probe_manifest.json"
    results_path = target_dir / "jury_results.json"

    upstream_crops_rel: str | None = None
    if upstream_crops_dir is not None:
        upstream_crops_rel = os.path.relpath(
            Path(upstream_crops_dir).resolve(), target_dir.resolve()
        ).replace("\\", "/")

    manifest_path.write_text(
        json.dumps(probe_manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    script = f'''"""Self-contained Google Colab GPU runner for Inkcap dual-VLM AB/BA blind jury.

Models:
- {", ".join(COLAB_JURY_MODELS)}
Inputs:
- Tight 2x-3x nearest-neighbor crops in {crops_dir.name}/ (normal, 180-deg, squint-blur)
- Family probe manifest in {manifest_path.name}
Output:
- {results_path.name}
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

RUBRIC_AXES = {list(ATOMIC_RUBRIC_AXES)!r}
MODELS = {list(COLAB_JURY_MODELS)!r}
MODEL_REPOS = [
    "Qwen/Qwen3-VL-8B-Instruct",
    "OpenGVLab/InternVL3-8B-hf",
]
UPSTREAM_CROPS_ROOT: str | None = {upstream_crops_rel!r}


def _build_side_by_side_composite(
    img_a_path: Path,
    img_b_path: Path,
    composite_out: Path,
) -> Path:
    """Stitch [A | B] into one side-by-side PNG so VLMs attend to both simultaneously."""
    from PIL import Image, ImageDraw, ImageFont

    img_a = Image.open(img_a_path).convert("RGB")
    img_b = Image.open(img_b_path).convert("RGB")

    bg = (246, 244, 239)
    fg = (30, 30, 28)
    pad = 16
    divider_w = 6
    header_h = 44

    cell_w = max(img_a.width, img_b.width)
    cell_h = max(img_a.height, img_b.height)
    total_w = pad + cell_w + pad + divider_w + pad + cell_w + pad
    total_h = header_h + pad + cell_h + pad

    canvas = Image.new("RGB", (total_w, total_h), color=bg)
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.load_default(size=18)
    except TypeError:
        font = ImageFont.load_default()

    # Center each crop vertically/horizontally inside its cell without resampling.
    ax = pad + (cell_w - img_a.width) // 2
    ay = header_h + pad + (cell_h - img_a.height) // 2
    canvas.paste(img_a, (ax, ay))

    div_x = pad + cell_w + pad
    draw.rectangle((div_x, 8, div_x + divider_w - 1, total_h - 8), fill=fg)

    bx = div_x + divider_w + pad + (cell_w - img_b.width) // 2
    by = header_h + pad + (cell_h - img_b.height) // 2
    canvas.paste(img_b, (bx, by))

    draw.text((pad, 10), "LEFT: Specimen A", fill=fg, font=font)
    draw.text((div_x + divider_w + pad, 10), "RIGHT: Specimen B", fill=fg, font=font)

    composite_out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(composite_out, format="PNG")
    return composite_out


def _build_prompt(probe: dict[str, Any], swapped: bool) -> str:
    del swapped, probe  # Strictly blind: FIRST image is Specimen A, SECOND image is Specimen B.
    axes_list = ", ".join(f'"{{axis}}": "A"|"B"|"TIE"' for axis in RUBRIC_AXES)
    lines = [
        "You are a blind typography judge. I am showing you two separate "
        "3x nearest-neighbor e-ink font crops.",
        "The FIRST image is Specimen A.",
        "The SECOND image is Specimen B.",
        "Score all 5 rubric axes ("
        + ", ".join(RUBRIC_AXES)
        + ") and choose the sharper, higher-contrast, more legible specimen.",
        'Output ONLY one JSON object: {{"axes": {{'
        + axes_list
        + '}}, "winner": "A"|"B", "confidence": "high"|"medium"|"low", '
        '"reason": "<brief>"}}',
    ]
    return chr(10).join(lines)


def _parse_verdict(raw_text: str) -> tuple[str, str, str, dict[str, str]]:
    """Extract (winner, confidence, reason, axes) from the last valid JSON object in output."""
    decoder = json.JSONDecoder()
    pos = raw_text.rfind("{{")
    while pos != -1:
        try:
            payload, _ = decoder.raw_decode(raw_text, pos)
            if isinstance(payload, dict) and "winner" in payload:
                winner = str(payload.get("winner", "")).strip().upper()
                if winner not in {{"A", "B"}}:
                    winner = "TIE"
                confidence = str(payload.get("confidence", "")).strip().lower()
                reason = str(payload.get("reason", "")).strip()
                raw_axes = payload.get("axes", {{}})
                axes = (
                    {{str(k): str(v).strip().upper() for k, v in raw_axes.items()}}
                    if isinstance(raw_axes, dict)
                    else {{}}
                )
                return winner, confidence, reason, axes
        except json.JSONDecodeError:
            pass
        pos = raw_text.rfind("{{", 0, pos)
    return "TIE", "unparsed", raw_text.strip()[:240], {{}}


def _run_vlm_pair(
    repo_id: str,
    model: Any,
    processor: Any,
    img_a_path: Path,
    img_b_path: Path,
    prompt: str,
) -> tuple[str, str, str, dict[str, str]]:
    from PIL import Image

    del repo_id
    img_a = Image.open(img_a_path).convert("RGB")
    img_b = Image.open(img_b_path).convert("RGB")
    messages = [
        {{
            "role": "user",
            "content": [
                {{"type": "text", "text": "Specimen A:"}},
                {{"type": "image", "image": img_a}},
                {{"type": "text", "text": "Specimen B:"}},
                {{"type": "image", "image": img_b}},
                {{"type": "text", "text": prompt}},
            ],
        }}
    ]
    text = processor.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True
    )
    inputs = processor(text=[text], images=[img_a, img_b], return_tensors="pt").to(
        model.device
    )
    prompt_len = int(inputs["input_ids"].shape[1])
    generated = model.generate(**inputs, max_new_tokens=220, do_sample=False)
    completion_ids = generated[:, prompt_len:]
    decoded = processor.batch_decode(completion_ids, skip_special_tokens=True)[0]
    return _parse_verdict(str(decoded))


def _build_degraded_anchor(img_path: Path, anchor_out: Path) -> Path:
    from PIL import Image, ImageEnhance, ImageFilter

    img = Image.open(img_path).convert("RGB")
    w, h = img.size
    small = img.resize((max(1, w // 4), max(1, h // 4)), Image.Resampling.BILINEAR)
    blurred = small.filter(ImageFilter.GaussianBlur(radius=1.8))
    restored = blurred.resize((w, h), Image.Resampling.BILINEAR)
    degraded = ImageEnhance.Contrast(restored).enhance(0.25)
    degraded.save(anchor_out)
    return anchor_out


def main() -> int:
    import gc

    try:
        import torch
        from transformers import (
            AutoModelForImageTextToText,
            AutoProcessor,
            BitsAndBytesConfig,
        )
    except ImportError as exc:
        print(f"GPU/VLM dependencies unavailable: {{exc}}", file=sys.stderr)
        return 2

    if not torch.cuda.is_available():
        print("unavailable_no_gpu_session: CUDA GPU required for Colab VLM jury", file=sys.stderr)
        return 2

    vram_gb = torch.cuda.get_device_properties(0).total_memory / 1e9
    use_bf16_full = vram_gb >= 22.0 and torch.cuda.is_bf16_supported()
    print(
        f"GPU: {{torch.cuda.get_device_name(0)}} ({{vram_gb:.1f}} GB) | "
        f"mode={{'bf16_full' if use_bf16_full else '4bit_nf4'}}"
    )

    quant_config = (
        None
        if use_bf16_full
        else BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.float16,
        )
    )

    manifest = json.loads(Path("{manifest_path.name}").read_text(encoding="utf-8"))
    crops_root = Path("../{crops_dir.name}")
    degraded_dir = Path("_degraded")
    degraded_dir.mkdir(parents=True, exist_ok=True)
    views = ("normal", "180deg", "squint")
    pair_results: list[dict[str, Any]] = []
    loaded_models: list[str] = []

    for repo_id in MODEL_REPOS:
        print(f"Loading {{repo_id}}...")
        processor = AutoProcessor.from_pretrained(repo_id)
        load_kwargs: dict[str, Any] = {{"device_map": "auto"}}
        if use_bf16_full:
            load_kwargs["dtype"] = torch.bfloat16
        else:
            load_kwargs["quantization_config"] = quant_config
        model = AutoModelForImageTextToText.from_pretrained(repo_id, **load_kwargs)
        model.eval()
        loaded_models.append(repo_id)

        for probe in manifest:
            probe_id = str(probe.get("probe_id", "default"))
            family = str(probe.get("family", "sans")).lower() or "sans"
            family_dir = crops_root / family
            if not family_dir.is_dir():
                family_dir = crops_root
            for view in views:
                view_crops = sorted(
                    p for p in family_dir.glob(f"*_{{view}}_3x.png")
                    if not p.name.startswith(".")
                )
                if not view_crops:
                    continue
                img_cand = view_crops[0]
                anchor_out = degraded_dir / f"{{family}}_{{img_cand.stem}}_degraded.png"
                img_ref = _build_degraded_anchor(img_cand, anchor_out)
                if img_cand.resolve() == img_ref.resolve():
                    raise RuntimeError(
                        f"Degraded calibration anchor must differ from candidate crop: {{img_cand}}"
                    )
                prompt_ab = _build_prompt(probe, swapped=False)
                prompt_ba = _build_prompt(probe, swapped=True)
                winner_ab, conf_ab, reason_ab, axes_ab = _run_vlm_pair(
                    repo_id, model, processor, img_cand, img_ref, prompt_ab
                )
                winner_ba, conf_ba, reason_ba, axes_ba = _run_vlm_pair(
                    repo_id, model, processor, img_ref, img_cand, prompt_ba
                )
                print(
                    f"  [{{repo_id.split('/')[-1]}}] {{probe_id}}/{{view}}: "
                    f"AB={{winner_ab}} ({{conf_ab}}) | BA={{winner_ba}} ({{conf_ba}})"
                )
                pair_results.append(
                    {{
                        "pair_id": f"{{repo_id.split('/')[-1]}}__{{probe_id}}__{{view}}__cal",
                        "pair_kind": "degraded_calibration",
                        "model": repo_id,
                        "probe_id": probe_id,
                        "view": view,
                        "font_a": family,
                        "font_b": "degraded_anchor",
                        "winner_ab": winner_ab,
                        "winner_ba": winner_ba,
                        "confidence_ab": conf_ab,
                        "confidence_ba": conf_ba,
                        "reason_ab": reason_ab,
                        "reason_ba": reason_ba,
                        "axes_ab": axes_ab,
                        "axes_ba": axes_ba,
                    }}
                )

                upstream_dir = (
                    Path(UPSTREAM_CROPS_ROOT) / family
                    if UPSTREAM_CROPS_ROOT is not None
                    else None
                )
                upstream_crops = (
                    sorted(upstream_dir.glob(f"*_{{view}}_3x.png"))
                    if upstream_dir is not None and upstream_dir.is_dir()
                    else []
                )
                if upstream_crops:
                    img_up = upstream_crops[0]
                    u_win_ab, u_conf_ab, u_reason_ab, u_axes_ab = _run_vlm_pair(
                        repo_id, model, processor, img_cand, img_up, prompt_ab
                    )
                    u_win_ba, u_conf_ba, u_reason_ba, u_axes_ba = _run_vlm_pair(
                        repo_id, model, processor, img_up, img_cand, prompt_ba
                    )
                    print(
                        f"  [{{repo_id.split('/')[-1]}}] {{probe_id}}/{{view}} vs upstream: "
                        f"AB={{u_win_ab}} ({{u_conf_ab}}) | BA={{u_win_ba}} ({{u_conf_ba}})"
                    )
                    pair_results.append(
                        {{
                            "pair_id": (
                                f"{{repo_id.split('/')[-1]}}__{{probe_id}}__{{view}}__vs_upstream"
                            ),
                            "pair_kind": "candidate_vs_upstream",
                            "model": repo_id,
                            "probe_id": probe_id,
                            "view": view,
                            "font_a": family,
                            "font_b": f"upstream_{{family}}",
                            "winner_ab": u_win_ab,
                            "winner_ba": u_win_ba,
                            "confidence_ab": u_conf_ab,
                            "confidence_ba": u_conf_ba,
                            "reason_ab": u_reason_ab,
                            "reason_ba": u_reason_ba,
                            "axes_ab": u_axes_ab,
                            "axes_ba": u_axes_ba,
                        }}
                    )
        Path("{results_path.name}").write_text(
            json.dumps(
                {{
                    "degraded_anchor_id": "degraded_anchor",
                    "models": loaded_models,
                    "composite_mode": "dual_image_labeled_v2",
                    "pair_results": pair_results,
                }},
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        print(f"Checkpoint: {{len(pair_results)}} AB/BA pair result(s) after {{repo_id}}")
        del model, processor
        gc.collect()
        torch.cuda.empty_cache()

    payload = {{
        "degraded_anchor_id": "degraded_anchor",
        "models": loaded_models,
        "composite_mode": "dual_image_labeled_v2",
        "pair_results": pair_results,
    }}
    Path("{results_path.name}").write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(f"Wrote {{len(pair_results)}} AB/BA pair result(s) to {results_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''
    runner_path.write_text(script, encoding="utf-8")

    if results_path.is_file():
        raw_results = json.loads(results_path.read_text(encoding="utf-8"))
        pairs = raw_results.get("pair_results", []) if isinstance(raw_results, dict) else []
        anchor = (
            str(raw_results.get("degraded_anchor_id", "degraded_anchor"))
            if isinstance(raw_results, dict)
            else "degraded_anchor"
        )
        scored = score_abba_jury_results(pairs, degraded_anchor_id=anchor)
        jury_status = "ok" if scored["sanity_gate_passed"] else "sanity_gate_failed"
        return {
            "status": jury_status,
            "runtime": "colab_gpu_collected",
            "models": list(COLAB_JURY_MODELS),
            "runner_script_path": str(runner_path),
            "manifest_path": str(manifest_path),
            "jury_results_path": str(results_path),
            "score_report": scored,
        }

    return {
        "status": "unavailable_no_gpu_session",
        "runtime": "colab_gpu_mcp",
        "models": list(COLAB_JURY_MODELS),
        "runner_script_path": str(runner_path),
        "manifest_path": str(manifest_path),
        "jury_results_path": str(results_path),
        "score_report": None,
    }
