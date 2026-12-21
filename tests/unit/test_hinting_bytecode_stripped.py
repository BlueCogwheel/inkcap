"""Regression tests verifying stale TrueType hinting bytecode is stripped."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

from inkcap import config_io, mono_patcher, sans_patcher

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"

SANS_INPUTS = {
    "Regular": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next"
        / "AtkinsonHyperlegibleNext-Regular.ttf"
    ),
    "Bold": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next"
        / "AtkinsonHyperlegibleNext-Bold.ttf"
    ),
    "Italic": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next"
        / "AtkinsonHyperlegibleNext-Italic.ttf"
    ),
    "Bold Italic": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next"
        / "AtkinsonHyperlegibleNext-BoldItalic.ttf"
    ),
}

MONO_INPUTS = {
    "Regular": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next-mono"
        / "AtkinsonHyperlegibleMono-Regular.ttf"
    ),
    "Bold": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next-mono"
        / "AtkinsonHyperlegibleMono-Bold.ttf"
    ),
    "Italic": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next-mono"
        / "AtkinsonHyperlegibleMono-Italic.ttf"
    ),
    "Bold Italic": (
        REPO_ROOT
        / "cache"
        / "upstream"
        / "atkinson-hyperlegible-next-mono"
        / "AtkinsonHyperlegibleMono-BoldItalic.ttf"
    ),
}


def _bytecode_len(glyph: Any) -> int:
    program = getattr(glyph, "program", None)
    if program is None:
        return 0
    return len(program.getBytecode())


def _glyph_signature(glyph: Any) -> tuple[object, ...]:
    if getattr(glyph, "numberOfContours", 0) == 0:
        return ("empty",)
    if glyph.isComposite():
        return (
            "composite",
            tuple(
                (comp.glyphName, getattr(comp, "x", None), getattr(comp, "y", None))
                for comp in glyph.components
            ),
        )
    return (
        "simple",
        tuple((int(x), int(y)) for x, y in glyph.coordinates),
        tuple(glyph.endPtsOfContours),
        bytes(glyph.flags),
    )


def test_sans_modified_and_synthesized_glyphs_have_no_stale_bytecode(tmp_path: Path) -> None:
    recipe = config_io.read_recipe_file(RECIPE_PATH)
    summary = sans_patcher.patch_sans_family(SANS_INPUTS, tmp_path / "sans", recipe)

    offenders: list[str] = []
    for style, info in summary["styles"].items():
        with TTFont(info["output_path"]) as font:
            glyf = font["glyf"]
            cmap = font.getBestCmap()

            for gname in font.getGlyphOrder():
                if gname.endswith(".sc") and _bytecode_len(glyf[gname]) > 0:
                    offenders.append(f"{style}:{gname}({_bytecode_len(glyf[gname])}B)")

            zero_alt = info.get("zero_alt_glyph")
            if zero_alt and _bytecode_len(glyf[zero_alt]) > 0:
                offenders.append(f"{style}:{zero_alt}({_bytecode_len(glyf[zero_alt])}B)")

            if info.get("q_softened") and 0x0071 in cmap:
                q_name = cmap[0x0071]
                if _bytecode_len(glyf[q_name]) > 0:
                    offenders.append(f"{style}:{q_name}({_bytecode_len(glyf[q_name])}B)")

            if "U+2015" in info.get("added_parity_codepoints", []) and 0x2015 in cmap:
                h_name = cmap[0x2015]
                if _bytecode_len(glyf[h_name]) > 0:
                    offenders.append(f"{style}:{h_name}({_bytecode_len(glyf[h_name])}B)")

    assert not offenders, f"Stale TrueType bytecode retained in Sans glyphs: {offenders}"


def test_mono_modified_and_synthesized_glyphs_have_no_stale_bytecode(tmp_path: Path) -> None:
    recipe = config_io.read_recipe_file(RECIPE_PATH)
    summary = mono_patcher.patch_mono_family(MONO_INPUTS, tmp_path / "mono", recipe)

    offenders: list[str] = []
    for style, info in summary["styles"].items():
        with TTFont(MONO_INPUTS[style]) as src_font, TTFont(info["output_path"]) as dst_font:
            src_glyf = src_font["glyf"]
            dst_glyf = dst_font["glyf"]
            dst_cmap = dst_font.getBestCmap()

            for gname in dst_font.getGlyphOrder():
                bc_len = _bytecode_len(dst_glyf[gname])
                if bc_len == 0:
                    continue
                if gname not in src_glyf or _glyph_signature(src_glyf[gname]) != _glyph_signature(
                    dst_glyf[gname]
                ):
                    offenders.append(f"{style}:{gname}({bc_len}B)")

            if info.get("backtick_restored") and 0x0060 in dst_cmap:
                g_name = dst_cmap[0x0060]
                if _bytecode_len(dst_glyf[g_name]) > 0:
                    offenders.append(f"{style}:{g_name}({_bytecode_len(dst_glyf[g_name])}B)")

            if "U+2015" in info.get("added_parity_codepoints", []) and 0x2015 in dst_cmap:
                h_name = dst_cmap[0x2015]
                if _bytecode_len(dst_glyf[h_name]) > 0:
                    offenders.append(f"{style}:{h_name}({_bytecode_len(dst_glyf[h_name])}B)")

    assert not offenders, f"Stale TrueType bytecode retained in Mono glyphs: {offenders}"
