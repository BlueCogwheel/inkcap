"""Blind contract tests for Slice 3: Non-Destructive Patch Overlay (Inkcap Sans)."""

from __future__ import annotations

import hashlib
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont

import inkcap.cli
from inkcap.config_io import read_recipe_file
from inkcap.sans_geometry import (
    compute_small_cap_transform,
    validate_bowl_overshoot_and_relief,
)
from inkcap.sans_patcher import patch_sans_family

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
UPSTREAM_SANS_DIR = REPO_ROOT / "cache" / "upstream" / "atkinson-hyperlegible-next"
UPSTREAM_SANS_FILES = {
    "Regular": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-Regular.ttf",
    "Bold": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-Bold.ttf",
    "Italic": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-Italic.ttf",
    "Bold Italic": UPSTREAM_SANS_DIR / "AtkinsonHyperlegibleNext-BoldItalic.ttf",
}
GSUB_MAX_BYTES = 48 * 1024
PARITY_CODEPOINTS = (0x2009, 0x2014, 0x2015, 0x00A0)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unwrap_ext_subtable(subtable: Any) -> Any:
    return getattr(subtable, "ExtSubTable", subtable)


def _gsub_feature_tags(font: TTFont) -> set[str]:
    gsub = font["GSUB"].table
    if gsub.FeatureList is None:
        return set()
    return {record.FeatureTag for record in gsub.FeatureList.FeatureRecord}


def _gsub_feature_outputs(font: TTFont, tag: str) -> set[str]:
    gsub = font["GSUB"].table
    if gsub.FeatureList is None or gsub.LookupList is None:
        return set()
    lookup_indices: set[int] = set()
    for record in gsub.FeatureList.FeatureRecord:
        if record.FeatureTag == tag:
            lookup_indices.update(record.Feature.LookupListIndex)
    outputs: set[str] = set()
    for idx in sorted(lookup_indices):
        lookup = gsub.LookupList.Lookup[idx]
        for raw_sub in lookup.SubTable:
            subtable = _unwrap_ext_subtable(raw_sub)
            mapping = getattr(subtable, "mapping", None)
            if isinstance(mapping, dict):
                outputs.update(str(v) for v in mapping.values())
    return outputs


def _glyph_normalized_points(font: TTFont, glyph_name: str) -> list[tuple[float, float]]:
    glyph_set = font.getGlyphSet()
    pen = RecordingPen()
    glyph_set[glyph_name].draw(pen)
    points: list[tuple[float, float]] = []
    for _op, args in pen.value:
        for arg in args:
            if isinstance(arg, tuple) and len(arg) == 2:
                points.append((float(arg[0]), float(arg[1])))
    assert len(points) >= 4, f"Glyph {glyph_name!r} has insufficient outline points."
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    width = max(xs) - min(xs)
    height = max(ys) - min(ys)
    assert width > 0.0
    assert height > 0.0
    min_x, min_y = min(xs), min(ys)
    return [((x - min_x) / width, (y - min_y) / height) for x, y in points]


def _chamfer_distance(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    def _directed(src: list[tuple[float, float]], dst: list[tuple[float, float]]) -> float:
        return sum(
            min(math.hypot(px - qx, py - qy) for qx, qy in dst)
            for px, py in src
        ) / len(src)

    return 0.5 * (_directed(a, b) + _directed(b, a))


def _glyph_horizontal_bounds(font: TTFont, glyph_name: str) -> tuple[float, float]:
    glyph_set = font.getGlyphSet()
    pen = BoundsPen(glyph_set)
    glyph_set[glyph_name].draw(pen)
    assert pen.bounds is not None, f"Glyph {glyph_name!r} has no outline bounds."
    return float(pen.bounds[0]), float(pen.bounds[2])


def _pair_x_advance_adjust(font: TTFont, first: str, second: str) -> float:
    adjust = 0.0
    if "GPOS" in font:
        gpos = font["GPOS"].table
        if gpos.FeatureList is not None and gpos.LookupList is not None:
            kern_lookups: set[int] = set()
            for rec in gpos.FeatureList.FeatureRecord:
                if rec.FeatureTag == "kern":
                    kern_lookups.update(rec.Feature.LookupListIndex)
            for idx in sorted(kern_lookups):
                lookup = gpos.LookupList.Lookup[idx]
                for raw_sub in lookup.SubTable:
                    sub = _unwrap_ext_subtable(raw_sub)
                    if (
                        getattr(sub, "LookupType", None) != 2
                        and sub.__class__.__name__ != "PairPos"
                    ):
                        continue
                    coverage = getattr(sub, "Coverage", None)
                    if coverage is None or first not in coverage.glyphs:
                        continue
                    if sub.Format == 1:
                        pos_idx = coverage.glyphs.index(first)
                        pair_set = sub.PairSet[pos_idx]
                        for pvr in pair_set.PairValueRecord:
                            if pvr.SecondGlyph == second and pvr.Value1 is not None:
                                adjust += float(getattr(pvr.Value1, "XAdvance", 0) or 0)
                    elif sub.Format == 2:
                        c1 = sub.ClassDef1.classDefs.get(first, 0)
                        c2 = sub.ClassDef2.classDefs.get(second, 0)
                        val1 = sub.Class1Record[c1].Class2Record[c2].Value1
                        if val1 is not None:
                            adjust += float(getattr(val1, "XAdvance", 0) or 0)
    if "kern" in font:
        for table in font["kern"].kernTables:
            adjust += float(table.kernTable.get((first, second), 0))
    return adjust


def _assert_regular_font_contract(regular_ttf: Path) -> None:
    with TTFont(regular_ttf) as font:
        assert "GSUB" in font, "Patched Inkcap Sans Regular must contain GSUB table."
        gsub_bytes = font.getTableData("GSUB")
        assert len(gsub_bytes) <= GSUB_MAX_BYTES, (
            f"GSUB table exceeds 48 KB budget: {len(gsub_bytes)} bytes."
        )

        tags = _gsub_feature_tags(font)
        assert "smcp" in tags, "GSUB must contain 'smcp' feature."
        assert "c2sc" in tags, "GSUB must contain 'c2sc' feature."
        assert ("zero" in tags) or ("ss01" in tags), (
            "GSUB must expose non-slashed zero alternate via 'zero' or 'ss01'."
        )

        smcp_outputs = _gsub_feature_outputs(font, "smcp")
        c2sc_outputs = _gsub_feature_outputs(font, "c2sc")
        sc_glyphs = [name for name in font.getGlyphOrder() if name.endswith(".sc")]
        assert sc_glyphs, "Patched font must include .sc small-cap glyphs."
        assert any(name.endswith(".sc") for name in smcp_outputs), (
            "GSUB 'smcp' lookup must output .sc glyphs."
        )
        assert any(name.endswith(".sc") for name in c2sc_outputs), (
            "GSUB 'c2sc' lookup must output .sc glyphs."
        )

        cmap = font.getBestCmap()
        assert cmap is not None, "Patched font must expose a Unicode cmap."
        missing_cp = [f"U+{cp:04X}" for cp in PARITY_CODEPOINTS if cp not in cmap]
        assert not missing_cp, f"Missing parity codepoints in cmap: {missing_cp}"

        q_name = cmap[0x0071]
        b_name = cmap[0x0062]
        norm_q = _glyph_normalized_points(font, q_name)
        mirrored_b = [(1.0 - x, y) for x, y in _glyph_normalized_points(font, b_name)]
        assert _chamfer_distance(norm_q, mirrored_b) > 0.02, (
            "Lowercase 'q' must not be a horizontal mirror of lowercase 'b'."
        )

        qdown_name = cmap[0x00BF]
        j_name = cmap[0x006A]
        _, qdown_xmax = _glyph_horizontal_bounds(font, qdown_name)
        j_xmin, _ = _glyph_horizontal_bounds(font, j_name)
        qdown_adv = float(font["hmtx"][qdown_name][0])
        kern_adj = _pair_x_advance_adjust(font, qdown_name, j_name)
        upm = float(font["head"].unitsPerEm)
        clearance_pct = ((qdown_adv - qdown_xmax) + kern_adj + j_xmin) / upm * 100.0
        assert clearance_pct >= 1.0, (
            f"¿ + j horizontal clearance must be >= 1.0% UPM, got {clearance_pct:.3f}%."
        )


def test_small_cap_transform_analytic_canaries() -> None:
    """Scenario ID: AS-2 analytic small-cap height canaries at default 1.07x ratio."""
    spec_500 = compute_small_cap_transform(x_height=500.0, cap_height=700.0, uc_stem=90.0)
    spec_560 = compute_small_cap_transform(x_height=560.0, cap_height=750.0, uc_stem=96.0)

    h_sc_500 = spec_500.height_ratio_to_xheight * 500.0
    h_sc_560 = spec_560.height_ratio_to_xheight * 560.0

    assert math.isclose(h_sc_500, 535.0, abs_tol=1e-5)
    assert math.isclose(h_sc_560, 599.2, abs_tol=1e-5)
    assert not math.isclose(h_sc_500, h_sc_560, abs_tol=1e-3)


def test_small_cap_transform_invariants_and_anti_trap() -> None:
    """Scenario ID: AS-2 optical stem restoration invariants vs raw uppercase scaling."""
    spec = compute_small_cap_transform(x_height=500.0, cap_height=700.0, uc_stem=90.0)

    assert 1.05 <= spec.height_ratio_to_xheight <= 1.12
    assert 1.05 <= spec.width_scale <= 1.10
    assert 0.90 <= spec.stem_ratio_to_uc <= 0.96
    assert 5.0 <= spec.sidebearing_boost_pct <= 12.0

    raw_scale_ratio = (spec.height_ratio_to_xheight * 500.0) / 700.0
    assert raw_scale_ratio < 1.0
    assert spec.stem_ratio_to_uc >= 0.90


def test_small_cap_transform_rejects_invalid_inputs() -> None:
    """Invalid geometry dimensions must fail loudly with ValueError."""
    invalid_cases = (
        (0.0, 700.0, 90.0),
        (-500.0, 700.0, 90.0),
        (500.0, 500.0, 90.0),
        (500.0, 400.0, 90.0),
        (500.0, 700.0, 0.0),
        (500.0, 700.0, -12.0),
    )
    for x_height, cap_height, uc_stem in invalid_cases:
        with pytest.raises(ValueError, match="."):
            compute_small_cap_transform(
                x_height=x_height,
                cap_height=cap_height,
                uc_stem=uc_stem,
            )


def test_validate_bowl_overshoot_and_relief_valid_and_boundary() -> None:
    """Scenario ID: AS-2 valid and boundary overshoot, relief, and M-vertex bounds."""
    valid_cases = (
        (2.5, 73.0, 0.0),
        (2.0, 59.0, 0.0),
        (3.0, 87.0, 1.0),
    )
    for overshoot_pct, relief_pct, m_vertex_y in valid_cases:
        assert validate_bowl_overshoot_and_relief(overshoot_pct, relief_pct, m_vertex_y) == []


def test_validate_bowl_overshoot_and_relief_rejects_out_of_range() -> None:
    """Out-of-range overshoot, bowl-join relief, or M center vertex returns errors."""
    invalid_cases = (
        (0.5, 73.0, 0.0),
        (5.0, 73.0, 0.0),
        (2.5, 40.0, 0.0),
        (2.5, 95.0, 0.0),
        (2.5, 73.0, -10.0),
    )
    for overshoot_pct, relief_pct, m_vertex_y in invalid_cases:
        errors = validate_bowl_overshoot_and_relief(overshoot_pct, relief_pct, m_vertex_y)
        assert len(errors) >= 1


def test_patch_sans_family_rejects_empty_and_missing_inputs(tmp_path: Path) -> None:
    """Empty input map or missing upstream TTF path must fail closed."""
    recipe = read_recipe_file(RECIPE_PATH)
    out_dir = tmp_path / "sans_errors"

    with pytest.raises(ValueError, match="."):
        patch_sans_family({}, out_dir, recipe)

    missing_path = tmp_path / "does_not_exist.ttf"
    with pytest.raises(FileNotFoundError, match="."):
        patch_sans_family({"Regular": missing_path}, out_dir, recipe)


def test_patch_sans_family_real_upstream_non_destructive_and_tables(tmp_path: Path) -> None:
    """Scenario ID: AS-2 non-destructive Inkcap Sans overlay on pinned upstream masters."""
    recipe = read_recipe_file(RECIPE_PATH)
    for style, path in UPSTREAM_SANS_FILES.items():
        assert path.is_file(), f"Missing pinned upstream font for {style}: {path}"

    hashes_before = {style: _sha256_file(path) for style, path in UPSTREAM_SANS_FILES.items()}
    output_dir = tmp_path / "Inkcap Sans Output (café)"

    result = patch_sans_family(UPSTREAM_SANS_FILES, output_dir, recipe)
    assert isinstance(result, dict)

    hashes_after = {style: _sha256_file(path) for style, path in UPSTREAM_SANS_FILES.items()}
    assert hashes_after == hashes_before, "Upstream font files must never be mutated."

    ttf_files = sorted(output_dir.rglob("*.ttf"))
    assert len(ttf_files) >= 4, f"Expected >= 4 patched TTFs, got {len(ttf_files)}."
    regular_candidates = [p for p in ttf_files if "regular" in p.stem.lower()]
    assert len(regular_candidates) == 1, (
        f"Expected exactly one Regular TTF, found: {regular_candidates}"
    )

    _assert_regular_font_contract(regular_candidates[0])


def test_cli_patch_sans_wiring_seam(tmp_path: Path) -> None:
    """Scenario ID: AS-2 real subprocess wiring seam for `python -m inkcap patch-sans`."""
    output_dir = tmp_path / "sans"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "patch-sans",
            "--recipe",
            str(RECIPE_PATH),
            "--out",
            str(output_dir),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert proc.returncode == 0, (
        f"CLI exited {proc.returncode}.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    ttf_files = sorted(output_dir.rglob("*.ttf"))
    assert len(ttf_files) >= 4, f"CLI must emit >= 4 patched TTFs in {output_dir}."


def test_cli_main_patch_sans_wires_sans_patcher(tmp_path: Path) -> None:
    """Scenario ID: AS-2 in-process entrypoint wiring: inkcap.cli.main -> patch-sans."""
    out_cli = tmp_path / "inproc cli out"
    rc = inkcap.cli.main(
        [
            "patch-sans",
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
    recipe = read_recipe_file(RECIPE_PATH)
    summary = patch_sans_family(UPSTREAM_SANS_FILES, out_direct, recipe)
    assert isinstance(summary, dict)
    direct_emitted = sorted(out_direct.glob("*.ttf"))
    assert len(direct_emitted) == len(cli_emitted)
    assert [p.name for p in cli_emitted] == [p.name for p in direct_emitted]
