"""Blind contract tests for Inkcap Slice 2 (Non-Destructive Patch Overlay: Inkcap Mono).

Covers:
- Scenario ID: AS-2 (Inkcap Mono backtick U+0060 restoration, 8-12% horizontal compaction
  via sidebearing tightening + anisotropic stem preservation, uniform advance width,
  distinct [] vs {} delimiters, M baseline rule, x-height harmonization, and shared
  typography parity U+2009 / U+2014 / U+2015 / U+00A0).
- Wiring seams:
  1. mono_compaction -> mono_patcher (real cached AtkinsonHyperlegibleMono TTF inputs)
  2. cli_main -> mono_patcher (`python -m inkcap patch-mono --recipe ... --out ...`)
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont

import inkcap.cli
from inkcap.config_io import read_recipe_file
from inkcap.mono_compaction import (
    MonoCompactionPlan,
    compute_mono_compaction_plan,
    verify_mono_uniform_advance,
)
from inkcap.mono_patcher import patch_mono_family

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
UPSTREAM_MONO_DIR = REPO_ROOT / "cache" / "upstream" / "atkinson-hyperlegible-next-mono"

STYLE_FILES: dict[str, str] = {
    "Regular": "AtkinsonHyperlegibleMono-Regular.ttf",
    "Bold": "AtkinsonHyperlegibleMono-Bold.ttf",
    "Italic": "AtkinsonHyperlegibleMono-Italic.ttf",
    "Bold Italic": "AtkinsonHyperlegibleMono-BoldItalic.ttf",
}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_upstream_mono_to_tmp(tmp_path: Path) -> dict[str, Path]:
    """Copy real cached Mono TTFs into a Windows-safe path with spaces and Unicode."""
    source_dir = tmp_path / "upstream café (2026)"
    source_dir.mkdir(parents=True, exist_ok=True)
    copied: dict[str, Path] = {}
    for style, filename in STYLE_FILES.items():
        src = UPSTREAM_MONO_DIR / filename
        dst = source_dir / filename
        dst.write_bytes(src.read_bytes())
        copied[style] = dst
    return copied


def _sample_glyph_metrics(base_advance: int = 600) -> dict[str, dict[str, float]]:
    """Build representative monospace glyph metrics covering narrow and wide glyphs."""
    return {
        "i": {"advance": base_advance, "lsb": 180, "rsb": 180, "stem_v": 84, "x_min": 180},
        "l": {"advance": base_advance, "lsb": 190, "rsb": 190, "stem_v": 84, "x_min": 190},
        "n": {"advance": base_advance, "lsb": 65, "rsb": 65, "stem_v": 84, "x_min": 65},
        "o": {"advance": base_advance, "lsb": 55, "rsb": 55, "stem_v": 82, "x_min": 55},
        "M": {"advance": base_advance, "lsb": 30, "rsb": 30, "stem_v": 80, "x_min": 30},
        "W": {"advance": base_advance, "lsb": 25, "rsb": 25, "stem_v": 78, "x_min": 25},
        "m": {"advance": base_advance, "lsb": 32, "rsb": 32, "stem_v": 78, "x_min": 32},
        "w": {"advance": base_advance, "lsb": 28, "rsb": 28, "stem_v": 76, "x_min": 28},
    }


def _combining_glyph_names(font: TTFont) -> set[str]:
    """Return GDEF mark-class (class 3) glyph names plus zero-advance glyphs."""
    marks: set[str] = set()
    if "GDEF" in font:
        gdef_table = font["GDEF"].table
        class_def = gdef_table.GlyphClassDef
        if class_def is not None:
            marks.update(name for name, cls in class_def.classDefs.items() if cls == 3)
    hmtx = font["hmtx"]
    for name in font.getGlyphOrder():
        if hmtx[name][0] == 0:
            marks.add(name)
    return marks


def _glyph_recording(font: TTFont, glyph_name: str) -> list[tuple[str, tuple[object, ...]]]:
    pen = RecordingPen()
    font.getGlyphSet()[glyph_name].draw(pen)
    return pen.value


def _glyph_bounds(font: TTFont, glyph_name: str) -> tuple[float, float, float, float] | None:
    pen = BoundsPen(font.getGlyphSet())
    font.getGlyphSet()[glyph_name].draw(pen)
    return pen.bounds


def test_mono_compaction_plan_canary_8pct() -> None:
    """Scenario ID: AS-2. Numeric canary: 600 UPM narrowed by 8.0% -> exact 552."""
    metrics = _sample_glyph_metrics(base_advance=600)
    plan = compute_mono_compaction_plan(metrics, 8.0)

    assert isinstance(plan, MonoCompactionPlan)
    assert plan.base_advance == 600
    assert plan.target_advance == 552
    assert plan.narrow_pct == pytest.approx(8.0, abs=0.0)
    assert 8.0 <= plan.narrow_pct <= 12.0


def test_mono_compaction_plan_canary_12pct() -> None:
    """Scenario ID: AS-2. Numeric canary: 600 UPM narrowed by 12.0% -> exact 528."""
    metrics = _sample_glyph_metrics(base_advance=600)
    plan = compute_mono_compaction_plan(metrics, 12.0)

    assert isinstance(plan, MonoCompactionPlan)
    assert plan.base_advance == 600
    assert plan.target_advance == 528
    assert plan.narrow_pct == pytest.approx(12.0, abs=0.0)
    assert 8.0 <= plan.narrow_pct <= 12.0


@pytest.mark.parametrize("pct", [-1.0, 0.0, 7.9, 12.1, 50.0])
def test_mono_compaction_plan_rejects_out_of_range_narrow_pct(pct: float) -> None:
    """Scenario ID: AS-2. Narrowing outside [8.0, 12.0] must fail loudly with ValueError."""
    metrics = _sample_glyph_metrics(base_advance=600)
    with pytest.raises(ValueError, match=r"narrow"):
        compute_mono_compaction_plan(metrics, pct)


def test_mono_compaction_plan_rejects_empty_glyph_metrics() -> None:
    """Scenario ID: AS-2. Empty glyph metric input must raise ValueError."""
    with pytest.raises(ValueError, match=r"glyph_metrics"):
        compute_mono_compaction_plan({}, 10.0)


def test_mono_compaction_plan_preserves_stems_and_avoids_naive_uniform_scale() -> None:
    """Scenario ID: AS-2. Killed trap: reject naive uniform X-scale without stem compensation."""
    metrics = _sample_glyph_metrics(base_advance=600)
    plan = compute_mono_compaction_plan(metrics, 10.0)
    naive_scale = plan.target_advance / plan.base_advance

    assert plan.target_advance == 540
    assert plan.stem_preserve_floor > 0.0
    assert set(plan.glyph_adjustments.keys()) == set(metrics.keys())

    # Sidebearing tightening handles narrow glyphs (i, l) without distorting their vertical stem.
    for narrow_glyph in ("i", "l"):
        adj = plan.glyph_adjustments[narrow_glyph]
        assert adj["target_advance"] == plan.target_advance
        assert adj["stem_scale_x"] >= plan.stem_preserve_floor

    # Wide glyphs (M, W, m, w) must apply anisotropic stem protection rather than naive X-scale.
    for wide_glyph in ("M", "W", "m", "w"):
        adj = plan.glyph_adjustments[wide_glyph]
        assert adj["target_advance"] == plan.target_advance
        assert adj["stem_scale_x"] >= plan.stem_preserve_floor
        assert adj["stem_scale_x"] > naive_scale
        assert adj["sidebearing_trim"] > 0


def test_verify_mono_uniform_advance_accepts_uniform_with_zero_marks() -> None:
    """Scenario ID: AS-2. Uniform non-combining advance with zero-width marks returns True."""
    advances = {
        ".notdef": 552,
        "A": 552,
        "M": 552,
        "i": 552,
        "space": 552,
        "acutecomb": 0,
        "gravecomb": 0,
    }
    assert verify_mono_uniform_advance(advances, {"acutecomb", "gravecomb"}) is True


def test_verify_mono_uniform_advance_rejects_divergent_non_combining() -> None:
    """Scenario ID: AS-2. Any divergent non-combining advance must return False."""
    advances = {
        "A": 552,
        "M": 553,
        "i": 552,
        "acutecomb": 0,
    }
    assert verify_mono_uniform_advance(advances, {"acutecomb"}) is False


def test_verify_mono_uniform_advance_rejects_nonzero_combining_mark() -> None:
    """Scenario ID: AS-2. Combining marks with non-zero advance must return False."""
    advances = {
        "A": 552,
        "i": 552,
        "acutecomb": 120,
    }
    assert verify_mono_uniform_advance(advances, {"acutecomb"}) is False


def test_patch_mono_family_real_font_contract_and_non_destructive(tmp_path: Path) -> None:
    """Scenario ID: AS-2. Real-font adapter contract from cached Atkinson Mono TTFs."""
    input_paths = _copy_upstream_mono_to_tmp(tmp_path)
    before_hashes = {style: _sha256_file(path) for style, path in input_paths.items()}
    output_dir = tmp_path / "patched café out"
    recipe = read_recipe_file(RECIPE_PATH)

    summary = patch_mono_family(input_paths, output_dir, recipe)

    # Non-destructive guarantee: upstream copies must remain byte-for-byte unchanged.
    after_hashes = {style: _sha256_file(path) for style, path in input_paths.items()}
    assert after_hashes == before_hashes
    assert isinstance(summary, dict)
    assert output_dir.is_dir()

    patched_ttfs = sorted(output_dir.glob("*.ttf"))
    assert len(patched_ttfs) == 4

    with TTFont(input_paths["Regular"]) as ref_font:
        ref_marks = _combining_glyph_names(ref_font)
        ref_hmtx = ref_font["hmtx"]
        ref_advances = {
            ref_hmtx[g][0] for g in ref_font.getGlyphOrder() if g not in ref_marks
        }
        assert len(ref_advances) == 1
        base_advance = next(iter(ref_advances))

    min_allowed_adv = round(base_advance * (1.0 - 12.0 / 100.0))
    max_allowed_adv = round(base_advance * (1.0 - 8.0 / 100.0))

    for ttf_path in patched_ttfs:
        with TTFont(ttf_path) as font:
            cmap = font.getBestCmap()
            hmtx = font["hmtx"]
            marks = _combining_glyph_names(font)
            advances = {g: hmtx[g][0] for g in font.getGlyphOrder()}

            # Identical advance across all non-combining glyphs; combining marks == 0.
            assert verify_mono_uniform_advance(advances, marks) is True
            non_mark_adv = {advances[g] for g in font.getGlyphOrder() if g not in marks}
            assert len(non_mark_adv) == 1
            new_advance = next(iter(non_mark_adv))
            assert min_allowed_adv <= new_advance <= max_allowed_adv
            assert new_advance < base_advance

            # U+0060 backtick restored, non-empty, and distinct from U+0027 apostrophe.
            assert 0x0060 in cmap
            assert 0x0027 in cmap
            backtick_ops = _glyph_recording(font, cmap[0x0060])
            apostrophe_ops = _glyph_recording(font, cmap[0x0027])
            assert len(backtick_ops) > 0
            assert backtick_ops != apostrophe_ops
            backtick_bounds = _glyph_bounds(font, cmap[0x0060])
            apostrophe_bounds = _glyph_bounds(font, cmap[0x0027])
            assert backtick_bounds != apostrophe_bounds

            # [] and {} delimiters present and visually distinct.
            for codepoint in (0x005B, 0x005D, 0x007B, 0x007D):
                assert codepoint in cmap
            assert _glyph_recording(font, cmap[0x005B]) != _glyph_recording(font, cmap[0x007B])
            assert _glyph_recording(font, cmap[0x005D]) != _glyph_recording(font, cmap[0x007D])

            # Shared typography parity codepoints must all be present in cmap.
            for parity_cp in (0x2009, 0x2014, 0x2015, 0x00A0):
                assert parity_cp in cmap

            # M baseline rule: glyph sits on or above baseline (>= 0).
            assert ord("M") in cmap
            m_bounds = _glyph_bounds(font, cmap[ord("M")])
            assert m_bounds is not None
            assert m_bounds[1] >= 0

            # x-height harmonized and valid relative to UPM.
            upm = font["head"].unitsPerEm
            x_height = font["OS/2"].sxHeight
            assert x_height > 0
            assert 0.40 <= (x_height / upm) <= 0.65


def test_cli_patch_mono_emits_patched_ttfs(tmp_path: Path) -> None:
    """Scenario ID: AS-2. CLI wiring seam: patch-mono produces narrowed Mono TTFs."""
    out_dir = tmp_path / "cli patched mono"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "patch-mono",
            "--recipe",
            str(RECIPE_PATH),
            "--out",
            str(out_dir),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}"
    emitted = sorted(out_dir.glob("*.ttf"))
    assert len(emitted) == 4

    with TTFont(emitted[0]) as font:
        cmap = font.getBestCmap()
        hmtx = font["hmtx"]
        marks = _combining_glyph_names(font)
        advances = {g: hmtx[g][0] for g in font.getGlyphOrder()}
        assert verify_mono_uniform_advance(advances, marks) is True
        new_advance = next(iter({advances[g] for g in font.getGlyphOrder() if g not in marks}))
        assert 556 <= new_advance <= 581
        assert 0x0060 in cmap
        assert len(_glyph_recording(font, cmap[0x0060])) > 0
        assert 0x2015 in cmap


def test_cli_patch_mono_missing_recipe_fails_nonzero(tmp_path: Path) -> None:
    """Scenario ID: AS-2. Invalid/missing recipe must transition to Error with non-zero exit."""
    missing_recipe = tmp_path / "does-not-exist.yaml"
    out_dir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "patch-mono",
            "--recipe",
            str(missing_recipe),
            "--out",
            str(out_dir),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0


def test_cli_main_patch_mono_wires_mono_patcher(tmp_path: Path) -> None:
    """Scenario ID: AS-2. In-process entrypoint wiring check: inkcap.cli.main -> patch-mono."""
    out_cli = tmp_path / "inproc cli out"
    rc = inkcap.cli.main(
        [
            "patch-mono",
            "--recipe",
            str(RECIPE_PATH),
            "--out",
            str(out_cli),
        ]
    )
    assert rc == 0
    cli_emitted = sorted(out_cli.glob("*.ttf"))
    assert len(cli_emitted) == 4

    out_direct = tmp_path / "inproc direct out"
    input_paths = _copy_upstream_mono_to_tmp(tmp_path)
    recipe = read_recipe_file(RECIPE_PATH)
    summary = patch_mono_family(input_paths, out_direct, recipe)
    assert isinstance(summary, dict)
    direct_emitted = sorted(out_direct.glob("*.ttf"))
    assert len(direct_emitted) == len(cli_emitted)
    assert [p.name for p in cli_emitted] == [p.name for p in direct_emitted]
