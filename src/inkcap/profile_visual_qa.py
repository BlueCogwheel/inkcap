"""Multi-profile 3x nearest-neighbor visual QA and optical-weight progression check."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from inkcap.config_io import write_json_report

STATIC_PROFILE_DIRS: tuple[tuple[str, str, str], ...] = (
    ("carta_1300", "carta_1300_static", "Carta 1300 (425 / 645)"),
    ("xteink", "xteink_vector_ttf", "Xteink (460 / 660)"),
    ("kaleido_3", "kaleido_3_heavy_static", "Kaleido 3 Heavy (480 / 690)"),
)
REQUIRED_STATIC_KEYS: tuple[str, ...] = ("carta_1300", "xteink", "kaleido_3")
EINK_DPI = 150
SAMPLE_LINE = "The quick reader: Hamburgefontsiv o e a g 0 O I l 1 rn m"
VARIABLE_SAMPLE = "a e o g p H R 0 1 2 3"


def verify_optical_weight_progression(coverage_by_profile: dict[str, float]) -> dict[str, Any]:
    """Verify strict monotonic optical weight progression across static profiles."""
    missing = [key for key in REQUIRED_STATIC_KEYS if key not in coverage_by_profile]
    if missing:
        raise ValueError(f"Missing required static profile keys: {', '.join(missing)}")

    values: dict[str, float] = {}
    for key in REQUIRED_STATIC_KEYS:
        val = float(coverage_by_profile[key])
        if not math.isfinite(val) or val < 0.0 or val > 1.0:
            raise ValueError(f"Coverage for {key!r} must be in [0.0, 1.0], got {val!r}")
        values[key] = val

    d_carta_xteink = values["xteink"] - values["carta_1300"]
    d_xteink_kaleido = values["kaleido_3"] - values["xteink"]
    min_delta = min(d_carta_xteink, d_xteink_kaleido)
    passed = bool(d_carta_xteink > 0.0 and d_xteink_kaleido > 0.0)
    return {
        "monotonic_weight_passed": passed,
        "min_delta": float(min_delta),
        "deltas": {
            "carta_to_xteink": float(d_carta_xteink),
            "xteink_to_kaleido": float(d_xteink_kaleido),
        },
        "coverage_by_profile": values,
    }


def _find_regular_ttf(folder: Path, preferred_family: str = "sans") -> Path:
    ttfs = sorted(folder.rglob("*.ttf"))
    if not ttfs:
        raise FileNotFoundError(f"No TTF files found in {folder}")
    for ttf in ttfs:
        stem = ttf.stem.lower()
        if preferred_family in stem and "regular" in stem:
            return ttf
    for ttf in ttfs:
        if "regular" in ttf.stem.lower():
            return ttf
    return ttfs[0]


def _render_text_strip(
    font_path: Path,
    text: str,
    pt_size: int = 12,
    width: int = 620,
    height: int = 38,
    variation_axes: list[float] | None = None,
) -> Image.Image:
    px_size = max(12, round(pt_size * EINK_DPI / 72))
    pil_font = ImageFont.truetype(str(font_path), size=px_size)
    if variation_axes is not None:
        pil_font.set_variation_by_axes(variation_axes)
    img = Image.new("RGB", (width, height), color=(248, 246, 241))
    draw = ImageDraw.Draw(img)
    draw.text((8, 6), text, fill=(20, 20, 18), font=pil_font)
    return img


def _ink_coverage_ratio(strip: Image.Image) -> float:
    gray = np.asarray(strip.convert("L"), dtype=np.float64)
    darkness = (255.0 - gray) / 255.0
    return float(np.mean(darkness))


def _check_variable_font(vf_path: Path) -> dict[str, Any]:
    with TTFont(vf_path) as tt:
        if "fvar" not in tt:
            return {
                "file": vf_path.name,
                "is_variable": False,
                "axes": [],
                "interpolation_passed": False,
            }
        axes = [
            {
                "tag": axis.axisTag,
                "min": float(axis.minValue),
                "default": float(axis.defaultValue),
                "max": float(axis.maxValue),
            }
            for axis in tt["fvar"].axes
        ]

    # Sample realistic reading stops (Regular 400 vs Bold 700, clamped to axis bounds).
    light_axes = [axis["default"] for axis in axes]
    heavy_axes = [axis["default"] for axis in axes]
    tested_axis_stops: dict[str, dict[str, float]] = {}
    for idx, axis in enumerate(axes):
        tag = axis["tag"]
        lo, hi = axis["min"], axis["max"]
        if tag == "wght":
            light_val = min(max(400.0, lo), hi)
            heavy_val = min(max(700.0, lo), hi)
            light_axes[idx] = light_val
            heavy_axes[idx] = heavy_val
            tested_axis_stops[tag] = {"low": light_val, "high": heavy_val}
        elif tag in ("opsz", "GRAD", "wdth"):
            tested_axis_stops[tag] = {"min": lo, "default": axis["default"], "max": hi}

    extra_axis_checks: dict[str, dict[str, float]] = {}
    for idx, axis in enumerate(axes):
        tag = axis["tag"]
        if tag not in ("opsz", "GRAD", "wdth") or axis["min"] >= axis["max"]:
            continue
        low_vec = [a["default"] for a in axes]
        high_vec = [a["default"] for a in axes]
        low_vec[idx] = axis["min"]
        high_vec[idx] = axis["max"]
        low_cov = _ink_coverage_ratio(
            _render_text_strip(
                vf_path, VARIABLE_SAMPLE, pt_size=11, width=360, height=44, variation_axes=low_vec
            )
        )
        high_cov = _ink_coverage_ratio(
            _render_text_strip(
                vf_path, VARIABLE_SAMPLE, pt_size=11, width=360, height=44, variation_axes=high_vec
            )
        )
        extra_axis_checks[tag] = {
            "min_coverage": round(low_cov, 6),
            "max_coverage": round(high_cov, 6),
        }

    light_strip = _render_text_strip(
        vf_path, VARIABLE_SAMPLE, pt_size=11, width=360, height=44, variation_axes=light_axes
    )
    heavy_strip = _render_text_strip(
        vf_path, VARIABLE_SAMPLE, pt_size=11, width=360, height=44, variation_axes=heavy_axes
    )
    light_cov = _ink_coverage_ratio(light_strip)
    heavy_cov = _ink_coverage_ratio(heavy_strip)
    has_wght = any(a["tag"] == "wght" for a in axes)
    passed = (heavy_cov > light_cov) if has_wght else (light_cov > 0.0)
    return {
        "file": vf_path.name,
        "is_variable": True,
        "axes": axes,
        "tested_axis_stops": tested_axis_stops,
        "extra_axis_checks": extra_axis_checks,
        "light_coverage": round(light_cov, 6),
        "heavy_coverage": round(heavy_cov, 6),
        "interpolation_passed": bool(passed),
        "light_strip": light_strip,
        "heavy_strip": heavy_strip,
    }


def _resolve_ugly_gate_verdict(sheet_path: Path) -> str:
    """Resolve real /is-it-ugly verdict bound to sheet_path's SHA-256, else PENDING."""
    import hashlib
    import json

    if not sheet_path.is_file():
        return "PENDING"
    sheet_sha = hashlib.sha256(sheet_path.read_bytes()).hexdigest()
    ugly_root = Path(".ugly")
    if not ugly_root.is_dir():
        return "PENDING"
    for verdict_file in sorted(ugly_root.glob("*/verdict.json"), reverse=True):
        try:
            data = json.loads(verdict_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            data.get("slice_id") == 13
            and data.get("asset_id") == "multiprofile_comparison_3x_nearest"
            and sheet_sha in data.get("target_sha256s", [])
        ):
            raw = str(data.get("overall_verdict", "")).upper()
            if raw in ("READY_TO_SHIP", "PASS", "KEEP"):
                return "PASS"
            if raw:
                return raw
    return "PENDING"


def _load_label_font(size: int = 11) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_multiprofile_proof_sheets(release_root: Path, out_dir: Path) -> dict[str, Any]:
    """Render 3x nearest-neighbor proof sheets across static profiles and variable fonts."""
    root = Path(release_root)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    static_rows: list[tuple[str, str, Image.Image, float]] = []
    coverage_by_profile: dict[str, float] = {}
    profile_fonts: dict[str, str] = {}

    for key, folder_name, label in STATIC_PROFILE_DIRS:
        folder = root / folder_name
        ttf_path = _find_regular_ttf(folder, preferred_family="sans")
        strip = _render_text_strip(ttf_path, SAMPLE_LINE, pt_size=12, width=740, height=38)
        cov = _ink_coverage_ratio(strip)
        coverage_by_profile[key] = cov
        profile_fonts[key] = str(ttf_path)
        static_rows.append((key, label, strip, cov))

    progression = verify_optical_weight_progression(coverage_by_profile)

    vf_dir = root / "koreader_variable"
    vf_paths = sorted(vf_dir.rglob("*.ttf")) if vf_dir.is_dir() else []
    vf_results: list[dict[str, Any]] = []
    for vf_path in vf_paths:
        vf_results.append(_check_variable_font(vf_path))

    vf_count = len(vf_results)
    vf_passed = vf_count > 0 and all(item["interpolation_passed"] for item in vf_results)

    # Compose 1x baseline proof sheet, then upscale 3x nearest-neighbor.
    canvas_w = 760
    row_h = 66
    header_h = 36
    vf_row_h = 70
    total_h = header_h + len(static_rows) * row_h + 40 + vf_count * vf_row_h + 28
    base = Image.new("RGB", (canvas_w, total_h), color=(248, 246, 241))
    draw = ImageDraw.Draw(base)
    label_font = _load_label_font(12)
    title_font = _load_label_font(14)

    draw.text(
        (10, 9),
        "Inkcap Multi-Profile Optical Weight Comparison (150 DPI, 3x nearest)",
        fill=(18, 18, 16),
        font=title_font,
    )
    draw.line([(10, header_h - 4), (canvas_w - 10, header_h - 4)], fill=(180, 176, 168), width=1)

    y = header_h + 6
    for _key, label, strip, cov in static_rows:
        draw.text(
            (10, y),
            f"{label}  |  ink coverage: {cov:.4f}",
            fill=(45, 42, 38),
            font=label_font,
        )
        base.paste(strip, (10, y + 18))
        y += row_h

    draw.line([(10, y + 4), (canvas_w - 10, y + 4)], fill=(180, 176, 168), width=1)
    draw.text(
        (10, y + 12),
        f"KOReader Variable Fonts ({vf_count}) | Regular (400) vs Bold (700) Axis Stops",
        fill=(18, 18, 16),
        font=label_font,
    )
    y += 38

    for item in vf_results:
        cov_txt = (
            f"{item.get('light_coverage', 0.0):.4f} -> {item.get('heavy_coverage', 0.0):.4f}"
        )
        draw.text((10, y), f"{item['file']}  |  {cov_txt}", fill=(45, 42, 38), font=label_font)
        if "light_strip" in item and "heavy_strip" in item:
            base.paste(item["light_strip"], (10, y + 18))
            base.paste(item["heavy_strip"], (388, y + 18))
        y += vf_row_h

    upscaled = base.resize((base.width * 3, base.height * 3), Image.Resampling.NEAREST)
    sheet_path = target_dir / "multiprofile_comparison_3x_nearest.png"
    upscaled.save(sheet_path, format="PNG")

    serializable_vfs = [
        {k: v for k, v in item.items() if k not in ("light_strip", "heavy_strip")}
        for item in vf_results
    ]
    report: dict[str, Any] = {
        "comparison_sheet_path": str(sheet_path),
        "static_profile_coverage": {k: round(v, 6) for k, v in coverage_by_profile.items()},
        "static_profile_fonts": profile_fonts,
        "monotonic_weight_passed": progression["monotonic_weight_passed"],
        "min_delta": round(progression["min_delta"], 6),
        "variable_font_count": vf_count,
        "variable_interpolation_passed": vf_passed,
        "variable_fonts": serializable_vfs,
        "upscale_factor": 3,
        "baseline_dpi": EINK_DPI,
        "ugly_gate_verdict": _resolve_ugly_gate_verdict(sheet_path),
    }
    write_json_report(target_dir / "profile_qa_report.json", report)
    return report
