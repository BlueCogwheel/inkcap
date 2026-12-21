"""Contract tests for Slice 10: Perceptual & Local-AI Refinement Studio.

Covers:
- VS-10.1: en_PP-OCRv5_mobile_rec CTC strip preprocessing, logit margins, and graceful fallback
- VS-10.2: AB/BA dual-VLM jury scoring, blind assignment, and 3 recipe-driven family probes
- VS-10.3: Self-contained file://-safe specimen_vector.html, Layer 2 blind EPUB pair,
  Layer 3 checklist
- CLI root-shell seam: `python -m inkcap studio`
"""

from __future__ import annotations

import copy
import json
import math
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PIL import Image

from inkcap.config_io import read_recipe_file
from inkcap.eval_kit_builder import (
    build_perceptual_eval_kit,
    render_layer3_hardware_checklist,
)
from inkcap.ocr_margin_probe import (
    compute_ctc_logit_margins,
    preprocess_ctc_strip,
    run_ctc_margin_probe,
)
from inkcap.perceptual_eval import (
    build_blind_assignment,
    build_family_probe_manifest,
    score_abba_jury_results,
)
from inkcap.specimen_builder import build_specimen_html

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"

MANDATORY_PROBE_IDS = (
    "sans_smcp_bold_prose",
    "serif_oblique_vs_cursive",
    "mono_compacted_wide_10pt",
)

REQUIRED_OT_TAGS = (
    "zero",
    "ss01",
    "smcp",
    "c2sc",
    "liga",
    "dlig",
    "tnum",
    "onum",
    "frac",
    "kern",
)

REQUIRED_POLARITY_HEX = ("#F6F4EF", "#EFE7D6", "#1E1E1C")

LEAKED_FAMILY_TOKENS = (
    "inkcap",
    "sans",
    "serif",
    "mono",
    "atkinson",
    "literata",
    "jetbrains",
)


def _draw_rect_glyph(x0: int, y0: int, x1: int, y1: int):
    pen = TTGlyphPen(None)
    pen.moveTo((x0, y0))
    pen.lineTo((x1, y0))
    pen.lineTo((x1, y1))
    pen.lineTo((x0, y1))
    pen.closePath()
    return pen.glyph()


def _write_minimal_ttf(
    out_path: Path,
    family_name: str,
    style_name: str,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    glyph_order = [
        ".notdef",
        "space",
        "A",
        "M",
        "I",
        "O",
        "a",
        "b",
        "c",
        "d",
        "f",
        "g",
        "i",
        "l",
        "m",
        "n",
        "p",
        "q",
        "r",
        "w",
        "zero",
        "one",
    ]
    cmap = {
        0x20: "space",
        ord("A"): "A",
        ord("M"): "M",
        ord("I"): "I",
        ord("O"): "O",
        ord("a"): "a",
        ord("b"): "b",
        ord("c"): "c",
        ord("d"): "d",
        ord("f"): "f",
        ord("g"): "g",
        ord("i"): "i",
        ord("l"): "l",
        ord("m"): "m",
        ord("n"): "n",
        ord("p"): "p",
        ord("q"): "q",
        ord("r"): "r",
        ord("w"): "w",
        ord("0"): "zero",
        ord("1"): "one",
    }
    empty_glyph = TTGlyphPen(None).glyph()
    rect_glyph = _draw_rect_glyph(60, 0, 440, 700)
    glyphs = {
        name: (empty_glyph if name == "space" else rect_glyph)
        for name in glyph_order
    }
    metrics = {name: (500, 0 if name == "space" else 60) for name in glyph_order}

    is_bold = "Bold" in style_name
    is_italic = "Italic" in style_name
    weight_class = 700 if is_bold else 400
    italic_angle = -10.0 if is_italic else 0.0
    fs_selection = 0
    if is_italic:
        fs_selection |= 1 << 0
    if is_bold:
        fs_selection |= 1 << 5
    if not is_bold and not is_italic:
        fs_selection |= 1 << 6

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family_name, "styleName": style_name})
    fb.setupOS2(usWeightClass=weight_class, fsSelection=fs_selection)
    fb.setupPost(italicAngle=italic_angle)
    fb.font.save(str(out_path))
    fb.font.close()


def _build_12_exported_ttfs(base_dir: Path) -> Path:
    exported_dir = base_dir / "exported"
    families = [
        ("sans", "Inkcap Sans", "InkcapSans"),
        ("serif", "Inkcap Serif", "InkcapSerif"),
        ("mono", "Inkcap Mono", "InkcapMono"),
    ]
    styles = [
        ("Regular", "Regular"),
        ("Bold", "Bold"),
        ("Italic", "Italic"),
        ("Bold Italic", "BoldItalic"),
    ]
    for folder, display_name, file_stem in families:
        for style_label, file_style in styles:
            _write_minimal_ttf(
                exported_dir / folder / f"{file_stem}-{file_style}.ttf",
                display_name,
                style_label,
            )
    return exported_dir


def _build_proof_png(proofs_dir: Path) -> Path:
    proofs_dir.mkdir(parents=True, exist_ok=True)
    png_path = proofs_dir / "proof_strip_4x.png"
    img = Image.new("RGB", (96, 32), color=(246, 244, 239))
    img.putpixel((10, 10), (30, 30, 28))
    img.save(png_path, format="PNG")
    return png_path


# ---------------------------------------------------------------------------
# VS-10.1: en_PP-OCRv5_mobile_rec CTC margin probe
# ---------------------------------------------------------------------------


def test_preprocess_ctc_strip_normalizes_and_midgray_pads():
    """Scenario ID: AS-3 — BGR uint8 strip -> float32 NCHW with mid-gray 0.0 right pad."""
    white_strip = np.full((48, 80, 3), 255, dtype=np.uint8)
    tensor = np.asarray(preprocess_ctc_strip(white_strip, target_width=320))

    assert tensor.dtype == np.float32
    assert tensor.shape == (1, 3, 48, 320)
    assert np.allclose(tensor[:, :, :, :80], 1.0, atol=1e-5)
    assert np.allclose(tensor[:, :, :, 80:], 0.0, atol=1e-6)


def test_preprocess_ctc_strip_resizes_height_and_maps_black_to_minus_one():
    """Scenario ID: AS-3 — Height resized to H=48, black 0 -> -1.0, right pad strictly 0.0."""
    black_strip = np.zeros((24, 40, 3), dtype=np.uint8)
    tensor = np.asarray(preprocess_ctc_strip(black_strip, target_width=320))

    assert tensor.dtype == np.float32
    assert tensor.shape == (1, 3, 48, 320)
    assert np.allclose(tensor[:, :, :, :80], -1.0, atol=1e-5)
    assert np.allclose(tensor[:, :, :, 80:], 0.0, atol=1e-6)


def test_compute_ctc_logit_margins_numeric_canary_and_greedy_collapse():
    """Scenario ID: AS-3 — Analytic canary ln(0.8/0.2)=1.386294, CTC collapse, eps clamp."""
    # Classes: 0=blank, 1='I', 2='l', 3='1'
    # Frame sequence: [blank, I, I, blank, l, l, 0.0-edge]
    probs = np.array(
        [
            [0.90, 0.05, 0.03, 0.02],  # blank
            [0.00, 0.80, 0.20, 0.00],  # I: ln(0.8/0.2) = 1.386294, non-blank runner-up=0.20
            [0.05, 0.75, 0.15, 0.05],  # repeated I (collapsed)
            [0.95, 0.02, 0.02, 0.01],  # blank separator
            [0.10, 0.00, 0.80, 0.10],  # l: zero probability class must clamp at eps=1e-30
            [0.00, 0.00, 1.00, 0.00],  # repeated l with exact 0.0 entries (finite guard)
        ],
        dtype=np.float64,
    )
    result = compute_ctc_logit_margins(probs, eps=1e-30)

    expected_canary = math.log(0.8 / 0.2)
    assert result["decoded_indices"] == [1, 2]
    assert result["frame_margins"][0]["delta_z_t"] == pytest.approx(
        expected_canary, abs=1e-5
    )
    assert result["frame_margins"][0]["delta_z_char_t"] == pytest.approx(
        expected_canary, abs=1e-5
    )
    assert math.isfinite(result["min_logit_margin"])
    assert math.isfinite(result["frame_margins"][1]["delta_z_t"])
    assert math.isfinite(result["frame_margins"][1]["delta_z_char_t"])


def test_compute_ctc_logit_margins_distinguishes_non_blank_runner_up():
    """Scenario ID: AS-3 — When blank is runner-up, delta_z_char_t uses top non-blank runner-up."""
    # Frame where top-1=1 (0.60), top-2=blank (0.30), top non-blank runner-up=2 (0.10)
    probs = np.array([[0.30, 0.60, 0.10, 0.00]], dtype=np.float64)
    result = compute_ctc_logit_margins(probs, eps=1e-30)

    assert result["decoded_indices"] == [1]
    assert result["frame_margins"][0]["delta_z_t"] == pytest.approx(
        math.log(0.60 / 0.30), abs=1e-5
    )
    assert result["frame_margins"][0]["delta_z_char_t"] == pytest.approx(
        math.log(0.60 / 0.10), abs=1e-5
    )


def test_run_ctc_margin_probe_missing_model_graceful_fallback(tmp_path: Path):
    """Scenario ID: AS-3 — Missing or None ONNX model returns unavailable_missing_model for v5."""
    strip_path = tmp_path / "il1o0.png"
    Image.new("RGB", (80, 48), color=(255, 255, 255)).save(strip_path)

    res_none = run_ctc_margin_probe([("Il1O0", strip_path)], model_path=None)
    assert res_none["status"] == "unavailable_missing_model"
    assert res_none["model_name"] == "en_PP-OCRv5_mobile_rec"

    missing_onnx = tmp_path / "does_not_exist.onnx"
    res_missing = run_ctc_margin_probe(
        [("Il1O0", strip_path)], model_path=missing_onnx
    )
    assert res_missing["status"] == "unavailable_missing_model"
    assert res_missing["model_name"] == "en_PP-OCRv5_mobile_rec"


# ---------------------------------------------------------------------------
# VS-10.2: AB/BA blind jury scoring & 3 recipe-driven family probes
# ---------------------------------------------------------------------------


def test_score_abba_jury_results_unbiased_canary_and_swap_flip_tie():
    """Scenario ID: AS-3 — p_a_first=0.5 gives PB=0.0; swap-flip pairs MUST be scored TIE."""
    pairs = [
        # Consistent win for inkcap_sans (wins as A in [A,B] and as B in [B,A])
        {
            "pair_id": "p1",
            "probe_id": "sans_smcp_bold_prose",
            "font_a": "inkcap_sans",
            "font_b": "inter",
            "winner_ab": "A",
            "winner_ba": "B",
        },
        # Consistent win for literata (wins as B in [A,B] and as A in [B,A])
        {
            "pair_id": "p2",
            "probe_id": "serif_oblique_vs_cursive",
            "font_a": "inkcap_serif",
            "font_b": "literata",
            "winner_ab": "B",
            "winner_ba": "A",
        },
        # Swap-flip: slot A wins both [A,B] and [B,A] -> TIE
        {
            "pair_id": "p3",
            "probe_id": "mono_compacted_wide_10pt",
            "font_a": "inkcap_mono",
            "font_b": "jetbrains_mono",
            "winner_ab": "A",
            "winner_ba": "A",
        },
        # Swap-flip: slot B wins both [A,B] and [B,A] -> TIE
        {
            "pair_id": "p4",
            "probe_id": "sans_smcp_bold_prose",
            "font_a": "inkcap_sans",
            "font_b": "atkinson_next",
            "winner_ab": "B",
            "winner_ba": "B",
        },
        # Calibration anchor pair: non-degraded wins cleanly (100%)
        {
            "pair_id": "cal1",
            "probe_id": "sans_smcp_bold_prose",
            "font_a": "inkcap_sans",
            "font_b": "degraded_anchor",
            "winner_ab": "A",
            "winner_ba": "B",
        },
    ]
    report = score_abba_jury_results(pairs, degraded_anchor_id="degraded_anchor")

    assert report["pair_count"] == 5
    assert report["position_bias_pb"] == pytest.approx(0.0, abs=1e-6)
    assert report["degraded_anchor_win_rate"] == pytest.approx(1.0, abs=1e-6)
    assert report["sanity_gate_passed"] is True
    assert report["pair_verdicts"]["p1"] == "inkcap_sans"
    assert report["pair_verdicts"]["p2"] == "literata"
    assert report["pair_verdicts"]["p3"] == "TIE"
    assert report["pair_verdicts"]["p4"] == "TIE"


def test_score_abba_jury_results_full_position_bias_and_sanity_gate_fail():
    """Scenario ID: AS-3 — Always picking slot A gives PB=1.0; degraded rate 0.80 fails gate."""
    pairs = []
    for i in range(10):
        # First 8 anchor pairs pass; last 2 fail (rate = 0.80 < 0.90)
        if i < 8:
            winner_ab, winner_ba = "A", "B"
        else:
            winner_ab, winner_ba = "A", "A"
        pairs.append(
            {
                "pair_id": f"cal_{i}",
                "probe_id": "sans_smcp_bold_prose",
                "font_a": "inkcap_sans",
                "font_b": "degraded_anchor",
                "winner_ab": winner_ab,
                "winner_ba": winner_ba,
            }
        )
    report = score_abba_jury_results(pairs, degraded_anchor_id="degraded_anchor")
    assert report["degraded_anchor_win_rate"] == pytest.approx(0.80, abs=1e-6)
    assert report["sanity_gate_passed"] is False

    biased_pairs = [
        {
            "pair_id": f"b_{i}",
            "probe_id": "sans_smcp_bold_prose",
            "font_a": "inkcap_sans",
            "font_b": "inter",
            "winner_ab": "A",
            "winner_ba": "A",
        }
        for i in range(6)
    ]
    biased_report = score_abba_jury_results(
        biased_pairs, degraded_anchor_id="degraded_anchor"
    )
    assert biased_report["position_bias_pb"] == pytest.approx(1.0, abs=1e-6)
    assert all(v == "TIE" for v in biased_report["pair_verdicts"].values())


def test_build_blind_assignment_deterministic_bijective_and_opaque():
    """Scenario ID: AS-3 — Blind labels are deterministic per seed, bijective, and leak no names."""
    font_ids = ["inkcap_sans", "inkcap_serif", "inkcap_mono", "inter", "literata"]
    a1 = build_blind_assignment(font_ids, seed=42)
    a2 = build_blind_assignment(font_ids, seed=42)

    assert a1 == a2
    assert set(a1.keys()) == set(font_ids)
    assert len(set(a1.values())) == len(font_ids)
    for font_id, label in a1.items():
        lowered = label.lower()
        assert font_id.lower() not in lowered
        for token in LEAKED_FAMILY_TOKENS:
            assert token not in lowered


def test_build_family_probe_manifest_default_and_custom_recipe_override():
    """Scenario ID: AS-3 — All 3 mandatory probes come from recipe.harness.probes dynamically."""
    recipe = read_recipe_file(DEFAULT_RECIPE_PATH)
    manifest = build_family_probe_manifest(recipe, seed=42)
    probe_ids = [item["probe_id"] for item in manifest]
    for required_id in MANDATORY_PROBE_IDS:
        assert required_id in probe_ids

    custom_recipe = copy.deepcopy(recipe)
    custom_probes = [
        {
            "probe_id": "custom_display_probe",
            "family": "sans",
            "anchor": "custom_anchor_font",
            "features": ["smcp", "zero"],
            "glyphs": ["a", "g", "0"],
        }
    ]
    custom_recipe.harness["probes"] = custom_probes
    custom_manifest = build_family_probe_manifest(custom_recipe, seed=7)
    assert [item["probe_id"] for item in custom_manifest] == ["custom_display_probe"]
    assert custom_manifest[0]["anchor"] == "custom_anchor_font"


# ---------------------------------------------------------------------------
# VS-10.3: Self-contained specimen_vector.html & Layer 3 checklist
# ---------------------------------------------------------------------------


def test_build_specimen_html_self_contained_contract(tmp_path: Path):
    """Scenario ID: AS-3 — 12 base64 TTFs, inline PNG, SVGPathPen, OT toggles, zero WASM."""
    workdir = tmp_path / "Specimen Build (2026) café"
    exported_dir = _build_12_exported_ttfs(workdir)
    proofs_dir = workdir / "proofs"
    _build_proof_png(proofs_dir)
    out_html = workdir / "out" / "specimen_vector.html"

    result_path = build_specimen_html(exported_dir, proofs_dir, out_html)
    assert result_path == out_html
    assert out_html.exists()

    html = out_html.read_text(encoding="utf-8")
    assert html.count("data:font/ttf;base64,") == 12
    assert "data:image/png;base64," in html
    assert "<svg" in html
    assert "<path" in html

    for hex_code in REQUIRED_POLARITY_HEX:
        assert hex_code in html

    for tag in REQUIRED_OT_TAGS:
        assert tag in html

    # No WASM embeds (no harfbuzzjs / diffenator3 WASM)
    lowered = html.lower()
    assert "harfbuzzjs" not in lowered
    assert "diffenator3" not in lowered
    assert "data:application/wasm" not in lowered

    # Zero external relative URLs to font/image/wasm assets
    external_asset_pattern = re.compile(
        r"""(?:src|href)\s*=\s*["'](?!(?:data:|https?://|#))[^"']*\.(?:ttf|png|woff2?|wasm)["']|url\(\s*["']?(?!data:)[^"')]*\.(?:ttf|png|woff2?|wasm)["']?\s*\)""",
        re.IGNORECASE,
    )
    assert external_asset_pattern.findall(html) == []

    # Waterfall ppem formula check for 8..18 pt at 150 DPI
    for pt in range(8, 19):
        expected_ppem = round(pt * 150 / 72)
        matches = re.findall(rf"\b{pt}\s*pt\b[^\n<]{{0,80}}\b(\d+(?:\.\d+)?)\s*ppem\b", html)
        assert matches, f"Missing waterfall ppem readout for {pt} pt"
        assert any(abs(float(m) - expected_ppem) <= 0.5 for m in matches)


def test_render_layer3_hardware_checklist_content(tmp_path: Path):
    """Scenario ID: AS-3 — Layer 3 Markdown includes exposure lock, front-light, ghosting, VFS."""
    checklist_path = tmp_path / "HARDWARE_EVAL_CHECKLIST.md"
    result_path = render_layer3_hardware_checklist(checklist_path)

    assert result_path == checklist_path
    assert checklist_path.exists()
    content = checklist_path.read_text(encoding="utf-8")
    lowered = content.lower()

    assert "locked" in lowered
    assert "exposure" in lowered
    assert "0%" in content
    assert "50%" in content
    assert "10-page" in lowered or "10 page" in lowered
    assert "ghosting" in lowered
    assert "yes" in lowered
    assert "no" in lowered
    assert "benedetto" in lowered
    assert "vfs" in lowered


# ---------------------------------------------------------------------------
# VS-10.3 & Wiring Seams: build_perceptual_eval_kit + CLI root shell
# ---------------------------------------------------------------------------


def _assert_valid_blind_epub(epub_path: Path) -> None:
    assert epub_path.exists()
    lowered_name = epub_path.name.lower()
    for token in LEAKED_FAMILY_TOKENS:
        assert token not in lowered_name

    with zipfile.ZipFile(epub_path, "r") as zf:
        infos = zf.infolist()
        assert infos, f"{epub_path.name} is an empty ZIP"
        first = infos[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"

        for info in infos:
            if info.filename.lower().endswith((".xhtml", ".html", ".xml", ".opf", ".ncx", ".css")):
                text = zf.read(info.filename).decode("utf-8", errors="ignore")
                assert "bookerly" not in text.lower()


def test_build_perceptual_eval_kit_wires_all_seams(tmp_path: Path):
    """Scenario ID: AS-3 — Full eval kit wires OCR, jury manifest, specimen, EPUBs, checklist."""
    exported_dir = _build_12_exported_ttfs(tmp_path)
    out_dir = tmp_path / "eval_kit_out"
    recipe = read_recipe_file(DEFAULT_RECIPE_PATH)

    summary = build_perceptual_eval_kit(exported_dir, out_dir, recipe, seed=42)

    sample_01 = out_dir / "Sample-01.epub"
    sample_02 = out_dir / "Sample-02.epub"
    blind_key_path = out_dir / "blind_key.json"
    checklist_path = out_dir / "HARDWARE_EVAL_CHECKLIST.md"
    specimen_path = out_dir / "specimen_vector.html"

    _assert_valid_blind_epub(sample_01)
    _assert_valid_blind_epub(sample_02)

    assert blind_key_path.exists()
    blind_key = json.loads(blind_key_path.read_text(encoding="utf-8"))
    assert blind_key["seed"] == 42
    for probe_id in MANDATORY_PROBE_IDS:
        assert probe_id in blind_key["included_probe_ids"]
    assert blind_key["assignment"]

    assert checklist_path.exists()
    assert specimen_path.exists()
    assert specimen_path.read_text(encoding="utf-8").count("data:font/ttf;base64,") == 12
    assert summary["ocr_report"]["status"] in ("ok", "unavailable_missing_model")

    missing_summary = build_perceptual_eval_kit(
        exported_dir,
        tmp_path / "eval_kit_missing_ocr",
        recipe,
        seed=42,
        ocr_model_path=tmp_path / "missing_en_PP-OCRv5_mobile_rec.onnx",
    )
    assert missing_summary["ocr_report"]["status"] == "unavailable_missing_model"


def test_cli_studio_root_shell_creates_eval_kit(tmp_path: Path):
    """Scenario ID: AS-3 — `python -m inkcap studio` exits 0 and emits complete Tier 4 kit."""
    exported_dir = _build_12_exported_ttfs(tmp_path)
    out_dir = tmp_path / "cli_studio_out"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "studio",
            "--recipe",
            str(DEFAULT_RECIPE_PATH),
            "--in",
            str(exported_dir),
            "--out",
            str(out_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"

    for filename in (
        "Sample-01.epub",
        "Sample-02.epub",
        "blind_key.json",
        "HARDWARE_EVAL_CHECKLIST.md",
        "specimen_vector.html",
    ):
        assert (out_dir / filename).exists(), f"Missing output artifact: {filename}"

    _assert_valid_blind_epub(out_dir / "Sample-01.epub")
    _assert_valid_blind_epub(out_dir / "Sample-02.epub")
