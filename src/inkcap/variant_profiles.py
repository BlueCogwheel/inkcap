"""Real OFL-1.1 variable font preparation and distinct static optical-weight profiles."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

from inkcap import (
    config_io,
    export_pipeline,
    license_auditor,
    mono_patcher,
    sans_ot_helpers,
    sans_patcher,
    serif_oblique,
    serif_patcher,
)
from inkcap.recipe import BuildRecipe

DEFAULT_VARIABLE_CACHE_DIR = Path("cache/upstream/variable")
VARIABLE_MANIFEST_NAME = "variable_manifest.json"
MAX_FAMILY_NAME_CHARS = 16
REQUIRED_VF_TABLES: tuple[str, ...] = ("fvar", "STAT", "gvar")
FORBIDDEN_STATIC_TABLES: tuple[str, ...] = (
    "STAT",
    "fvar",
    "avar",
    "gvar",
    "HVAR",
    "MVAR",
    "VVAR",
)


@dataclass(frozen=True)
class VariableFontSpec:
    """Pinned upstream SIL OFL-1.1 variable TTF specification."""

    family_key: str
    family_name: str
    is_italic: bool
    repo: str
    commit_sha: str
    remote_path: str
    local_name: str
    output_name: str


VARIABLE_FONT_SPECS: tuple[VariableFontSpec, ...] = (
    VariableFontSpec(
        family_key="sans",
        family_name="Inkcap Sans VF",
        is_italic=False,
        repo="googlefonts/atkinson-hyperlegible-next",
        commit_sha="7925f50f649b3813257faf2f4c0b381011f434f1",
        remote_path="fonts/variable/AtkinsonHyperlegibleNext[wght].ttf",
        local_name="AtkinsonHyperlegibleNext[wght].ttf",
        output_name="InkcapSansVF[wght].ttf",
    ),
    VariableFontSpec(
        family_key="sans",
        family_name="Inkcap Sans VF",
        is_italic=True,
        repo="googlefonts/atkinson-hyperlegible-next",
        commit_sha="7925f50f649b3813257faf2f4c0b381011f434f1",
        remote_path="fonts/variable/AtkinsonHyperlegibleNext-Italic[wght].ttf",
        local_name="AtkinsonHyperlegibleNext-Italic[wght].ttf",
        output_name="InkcapSansVF-Italic[wght].ttf",
    ),
    VariableFontSpec(
        family_key="mono",
        family_name="Inkcap Mono VF",
        is_italic=False,
        repo="googlefonts/atkinson-hyperlegible-next-mono",
        commit_sha="154d50362016cc3e873eb21d242cd0772384c8f9",
        remote_path="fonts/variable/AtkinsonHyperlegibleMono[wght].ttf",
        local_name="AtkinsonHyperlegibleMono[wght].ttf",
        output_name="InkcapMonoVF[wght].ttf",
    ),
    VariableFontSpec(
        family_key="mono",
        family_name="Inkcap Mono VF",
        is_italic=True,
        repo="googlefonts/atkinson-hyperlegible-next-mono",
        commit_sha="154d50362016cc3e873eb21d242cd0772384c8f9",
        remote_path="fonts/variable/AtkinsonHyperlegibleMono-Italic[wght].ttf",
        local_name="AtkinsonHyperlegibleMono-Italic[wght].ttf",
        output_name="InkcapMonoVF-Italic[wght].ttf",
    ),
    VariableFontSpec(
        family_key="serif",
        family_name="Inkcap Serif VF",
        is_italic=False,
        repo="googlefonts/literata",
        commit_sha="0c2761b727a1b3a7cffd313c37f0f5163dfc7a63",
        remote_path="fonts/variable/Literata[opsz,wght].ttf",
        local_name="Literata[opsz,wght].ttf",
        output_name="InkcapSerifVF[opsz,wght].ttf",
    ),
    VariableFontSpec(
        family_key="serif",
        family_name="Inkcap Serif VF",
        is_italic=True,
        repo="googlefonts/literata",
        commit_sha="0c2761b727a1b3a7cffd313c37f0f5163dfc7a63",
        remote_path="fonts/variable/Literata-Italic[opsz,wght].ttf",
        local_name="Literata-Italic[opsz,wght].ttf",
        output_name="InkcapSerifVF-Italic[opsz,wght].ttf",
    ),
)

STATIC_OPTICAL_PROFILES: dict[str, tuple[int, int]] = {
    "carta_1300_static": (390, 660),
    "xteink_vector_ttf": (420, 700),
    "kaleido_3_heavy_static": (460, 730),
}

_PROFILE_TO_RECIPE_ID: dict[str, str] = {
    "xteink_vector_ttf": "xteink_vector",
    "carta_1300_static": "carta_1300_static",
    "kaleido_3_heavy_static": "kaleido_3_heavy",
}

_STATIC_FAMILY_NAMES: dict[str, str] = {
    "sans": "Inkcap Sans",
    "mono": "Inkcap Mono",
    "serif": "Inkcap Serif",
}

_RIBBI_CUTS: tuple[tuple[str, bool, bool, int, int, int], ...] = (
    ("Regular", False, False, 400, 0x0040, 0),
    ("Bold", True, False, 700, 0x0020, 1),
    ("Italic", False, True, 400, 0x0001, 2),
    ("Bold Italic", True, True, 700, 0x0021, 3),
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "inkcap-variable-fetcher"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        payload = resp.read()
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(payload)
            tmp.flush()
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _verify_real_vf_tables(path: Path) -> list[str]:
    with TTFont(path, recalcTimestamp=False) as tt:
        return [tag for tag in REQUIRED_VF_TABLES if tag not in tt]


def fetch_variable_sources(cache_dir: Path | None = None) -> dict[str, Path]:
    """Ensure pinned SIL OFL-1.1 variable TTFs exist locally and write/verify manifest."""
    dest_root = DEFAULT_VARIABLE_CACHE_DIR if cache_dir is None else Path(cache_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    banned_rfns = list(license_auditor.DEFAULT_BANNED_RFNS)

    manifest_path = dest_root / VARIABLE_MANIFEST_NAME
    pinned_hashes: dict[str, str] = {}
    if manifest_path.is_file():
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in raw_manifest.get("sources", []):
            pinned_hashes[str(entry["local_name"])] = str(entry["sha256"])

    resolved: dict[str, Path] = {}
    records: list[dict[str, Any]] = []
    for spec in VARIABLE_FONT_SPECS:
        license_auditor.check_primary_name_rfn_safe(spec.family_name, banned_rfns)
        if len(spec.family_name) > MAX_FAMILY_NAME_CHARS:
            raise ValueError(
                f"Variable family name {spec.family_name!r} exceeds {MAX_FAMILY_NAME_CHARS} chars"
            )
        target = dest_root / spec.local_name
        if not target.is_file():
            encoded = urllib.parse.quote(spec.remote_path, safe="/")
            url = f"https://raw.githubusercontent.com/{spec.repo}/{spec.commit_sha}/{encoded}"
            _atomic_download(url, target)

        actual_sha = _sha256_file(target)
        expected_sha = pinned_hashes.get(spec.local_name)
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 mismatch for variable font {spec.local_name}: "
                f"expected {expected_sha}, got {actual_sha}"
            )

        missing_tables = _verify_real_vf_tables(target)
        if missing_tables:
            raise ValueError(
                f"Upstream variable font {target.name} missing required tables: {missing_tables}"
            )

        with TTFont(target, recalcTimestamp=False) as tt:
            axes = [
                {
                    "tag": axis.axisTag,
                    "min": float(axis.minValue),
                    "default": float(axis.defaultValue),
                    "max": float(axis.maxValue),
                }
                for axis in tt["fvar"].axes
            ]
            has_hvar = "HVAR" in tt

        resolved[spec.output_name] = target
        records.append(
            {
                "family_key": spec.family_key,
                "family_name": spec.family_name,
                "is_italic": spec.is_italic,
                "repo": spec.repo,
                "commit_sha": spec.commit_sha,
                "remote_path": spec.remote_path,
                "local_name": spec.local_name,
                "output_name": spec.output_name,
                "sha256": actual_sha,
                "license_spdx": "OFL-1.1",
                "axes": axes,
                "has_gvar": True,
                "has_hvar": has_hvar,
            }
        )

    if not manifest_path.is_file():
        manifest_path.write_text(
            json.dumps({"sources": records}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return resolved


def _set_name_both(name_tbl: Any, name_id: int, value: str) -> None:
    name_tbl.setName(value, name_id, 3, 1, 0x0409)
    name_tbl.setName(value, name_id, 1, 0, 0)


def _shear_variable_serif_italic(tt: TTFont) -> None:
    """Apply exact affine delta-shear to a variable serif italic font and its gvar deltas."""
    from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

    theta_base = max(0.0, -float(tt["post"].italicAngle))
    x_height = float(tt["OS/2"].sxHeight)
    spec = serif_oblique.compute_oblique_shear_spec(
        theta_base_deg=theta_base,
        theta_eff_deg=serif_patcher._DEFAULT_THETA_EFF_DEG,
        x_height=x_height,
        stem_v=88.0,
    )
    k = spec.k_shear
    pivot_y = spec.pivot_y

    glyf = tt["glyf"]
    simple_names: set[str] = set()
    for gname in tt.getGlyphOrder():
        glyph = glyf[gname]
        if glyph.isComposite():
            if hasattr(glyph, "components"):
                for comp in glyph.components:
                    cx = float(getattr(comp, "x", 0))
                    cy = float(getattr(comp, "y", 0))
                    comp.x = int(round(cx + k * cy))
            glyph.recalcBounds(glyf)
        elif glyph.numberOfContours > 0:
            simple_names.add(gname)
            glyph.coordinates = GlyphCoordinates(
                [(int(round(x + k * (y - pivot_y))), int(y)) for x, y in glyph.coordinates]
            )
            glyph.recalcBounds(glyf)

    if "gvar" in tt:
        gvar = tt["gvar"]
        for gname in simple_names:
            tvs = gvar.variations.get(gname)
            if not tvs:
                continue
            for tv in tvs:
                coords = tv.coordinates
                n_pts = max(0, len(coords) - 4)
                for idx in range(n_pts):
                    pt = coords[idx]
                    if pt is None:
                        continue
                    dx, dy = pt
                    coords[idx] = (int(round(dx + k * dy)), int(dy))

    serif_patcher._shear_gpos_anchors(tt, k, pivot_y)
    tt["post"].italicAngle = spec.post_italic_angle
    tt["hhea"].caretSlopeRun = spec.caret_slope_run
    tt["hhea"].caretSlopeRise = spec.caret_slope_rise


def _ensure_kai_case_counterpart_vf(tt: TTFont) -> bool:
    """Add U+03CF (Greek Capital Kai Symbol) to a variable serif font preserving gvar/HVAR."""
    import copy

    from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates

    cmap = tt.getBestCmap() or {}
    if 0x03D7 not in cmap or 0x03CF in cmap:
        return False

    glyf = tt["glyf"]
    hmtx = tt["hmtx"]
    src_name = cmap[0x03D7]
    src_glyph = glyf[src_name]
    if src_glyph.isComposite() or getattr(src_glyph, "numberOfContours", 0) <= 0:
        return serif_patcher._ensure_kai_case_counterpart(tt)

    # Force lazy decompile of glyph-indexed tables BEFORE extending glyphOrder
    gvar = tt["gvar"] if "gvar" in tt else None
    hvar = tt["HVAR"] if "HVAR" in tt else None
    vmtx = tt["vmtx"] if "vmtx" in tt else None

    dst_name = "uni03CF"
    glyph_order = list(tt.getGlyphOrder())
    if dst_name not in glyph_order:
        glyph_order.append(dst_name)
        tt.setGlyphOrder(glyph_order)

    x_height = float(getattr(tt["OS/2"], "sxHeight", 460) or 460)
    cap_height = float(getattr(tt["OS/2"], "sCapHeight", 700) or 700)
    scale_y = cap_height / max(1.0, x_height)
    scale_x = scale_y * 0.92

    new_glyph = copy.deepcopy(src_glyph)
    new_glyph.coordinates = GlyphCoordinates(
        [(int(round(x * scale_x)), int(round(y * scale_y))) for x, y in new_glyph.coordinates]
    )
    new_glyph.recalcBounds(glyf)
    glyf[dst_name] = new_glyph

    src_adv, _ = hmtx[src_name]
    new_adv = max(int(round(src_adv * scale_x)), int(new_glyph.xMax) + 40)
    hmtx[dst_name] = (new_adv, int(new_glyph.xMin))

    if vmtx is not None:
        if src_name in vmtx.metrics:
            vmtx[dst_name] = vmtx[src_name]
        else:
            vmtx[dst_name] = (int(tt["head"].unitsPerEm), 0)

    if gvar is not None and src_name in gvar.variations:
        scaled_tvs = []
        for tv in gvar.variations[src_name]:
            tv_copy = copy.deepcopy(tv)
            coords = tv_copy.coordinates
            n_pts = max(0, len(coords) - 4)
            for idx in range(n_pts):
                pt = coords[idx]
                if pt is not None:
                    coords[idx] = (int(round(pt[0] * scale_x)), int(round(pt[1] * scale_y)))
            # Scale horizontal advance phantom point delta (index n_pts + 1)
            if len(coords) == n_pts + 4:
                adv_pt = coords[n_pts + 1]
                if adv_pt is not None:
                    coords[n_pts + 1] = (int(round(adv_pt[0] * scale_x)), int(adv_pt[1]))
            scaled_tvs.append(tv_copy)
        gvar.variations[dst_name] = scaled_tvs

    if hvar is not None:
        adv_map = hvar.table.AdvWidthMap
        if adv_map is not None and src_name in adv_map.mapping:
            adv_map.mapping[dst_name] = adv_map.mapping[src_name]
        lsb_map = hvar.table.LsbMap
        if lsb_map is not None and src_name in lsb_map.mapping:
            lsb_map.mapping[dst_name] = lsb_map.mapping[src_name]

    sans_ot_helpers.add_unicode_mapping(tt, 0x03CF, dst_name)
    return True


def _rename_variable_font(src_ttf: Path, dst_ttf: Path, spec: VariableFontSpec) -> None:
    """Copy a real variable TTF, apply serif VF patches, and update family name records."""
    dst_ttf.parent.mkdir(parents=True, exist_ok=True)
    subfamily = "Italic" if spec.is_italic else "Regular"
    compact = spec.family_name.replace(" ", "")
    ps_name = f"{compact}-{subfamily}"
    full_name = f"{spec.family_name} {subfamily}"
    unique_id = f"1.000;INKC;{ps_name}"

    with TTFont(src_ttf, recalcTimestamp=False) as tt:
        if spec.family_key == "serif":
            if spec.is_italic:
                _shear_variable_serif_italic(tt)
            serif_patcher._fix_zero_width_bases(tt)
            serif_patcher._normalize_serif_space_widths(tt, is_italic=spec.is_italic)
            _ensure_kai_case_counterpart_vf(tt)
            k_comma_existing = serif_patcher._lookup_existing_kern(tt, "k", "comma")
            k_comma_delta = -24 - k_comma_existing
            if k_comma_delta != 0:
                serif_patcher._append_pair_pos_delta_lookup(
                    tt, {("k", "comma"): k_comma_delta}
                )

        name_tbl = tt["name"]
        _set_name_both(name_tbl, 1, spec.family_name)
        _set_name_both(name_tbl, 2, subfamily)
        _set_name_both(name_tbl, 3, unique_id)
        _set_name_both(name_tbl, 4, full_name)
        _set_name_both(name_tbl, 6, ps_name)
        name_tbl.removeNames(nameID=16)
        name_tbl.removeNames(nameID=17)
        name_tbl.setName(
            "This Font Software is licensed under the SIL Open Font License, Version 1.1.",
            13,
            3,
            1,
            0x0409,
        )
        name_tbl.setName("https://openfontlicense.org", 14, 3, 1, 0x0409)
        tt.save(dst_ttf)


def prepare_koreader_variable_fonts(
    dst_dir: Path,
    cache_dir: Path | None = None,
) -> list[Path]:
    """Produce renamed real OFL-1.1 variable fonts preserving fvar, STAT, and gvar intact."""
    src_root = DEFAULT_VARIABLE_CACHE_DIR if cache_dir is None else Path(cache_dir)
    fetch_variable_sources(src_root)
    dst_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for spec in VARIABLE_FONT_SPECS:
        src = src_root / spec.local_name
        dst = dst_dir / spec.output_name
        _rename_variable_font(src, dst, spec)
        missing = _verify_real_vf_tables(dst)
        if missing:
            raise ValueError(f"Prepared variable font {dst} lost required tables: {missing}")
        outputs.append(dst)
    return outputs


def _apply_static_ribbi_hygiene(
    tt: TTFont,
    family_name: str,
    style_name: str,
    us_weight: int,
    fs_sel_bits: int,
    mac_style: int,
) -> None:
    """Apply static VF-table strip, RIBBI nameID 1/2/3/4/6 matrix, and OS/2/macStyle flags."""
    for tag in FORBIDDEN_STATIC_TABLES:
        if tag in tt:
            del tt[tag]
    name_tbl = tt["name"]
    compact = family_name.replace(" ", "")
    style_slug = style_name.replace(" ", "")
    ps_name = f"{compact}-{style_slug}"
    full_name = f"{family_name} {style_name}"
    unique_id = f"1.000;INKC;{ps_name}"

    _set_name_both(name_tbl, 1, family_name)
    _set_name_both(name_tbl, 2, style_name)
    _set_name_both(name_tbl, 3, unique_id)
    _set_name_both(name_tbl, 4, full_name)
    _set_name_both(name_tbl, 6, ps_name)
    name_tbl.removeNames(nameID=16)
    name_tbl.removeNames(nameID=17)
    name_tbl.setName(
        "This Font Software is licensed under the SIL Open Font License, Version 1.1.",
        13,
        3,
        1,
        0x0409,
    )
    name_tbl.setName("https://openfontlicense.org", 14, 3, 1, 0x0409)

    os2 = tt["OS/2"]
    os2.usWeightClass = us_weight
    # Clear Regular/Bold/Italic bits (0x0061), preserve others, set USE_TYPO_METRICS (0x0080)
    os2.fsSelection = (os2.fsSelection & ~0x0061) | fs_sel_bits | 0x0080
    tt["head"].macStyle = (tt["head"].macStyle & ~0x0003) | mac_style


def build_static_optical_profile_dir(
    profile_name: str,
    out_dir: Path,
    cache_dir: Path | None = None,
    recipe: BuildRecipe | None = None,
) -> list[Path]:
    """Instantiate, patch, and export a distinct static optical-weight profile."""
    if profile_name not in STATIC_OPTICAL_PROFILES:
        raise ValueError(f"Unknown static optical profile: {profile_name!r}")
    reg_wght, bold_wght = STATIC_OPTICAL_PROFILES[profile_name]
    src_root = DEFAULT_VARIABLE_CACHE_DIR if cache_dir is None else Path(cache_dir)
    fetch_variable_sources(src_root)

    active_recipe = (
        recipe if recipe is not None else config_io.read_recipe_file(Path("recipes/default.yaml"))
    )
    recipe_profile_id = _PROFILE_TO_RECIPE_ID[profile_name]

    out_dir.mkdir(parents=True, exist_ok=True)
    spec_index = {(s.family_key, s.is_italic): s for s in VARIABLE_FONT_SPECS}
    written: list[Path] = []

    with tempfile.TemporaryDirectory(prefix=f"inkcap_{profile_name}_") as tmp_str:
        tmp_root = Path(tmp_str)
        raw_root = tmp_root / "raw"
        patched_root = tmp_root / "patched"
        exported_root = tmp_root / "exported"

        raw_inputs: dict[str, dict[str, Path]] = {"mono": {}, "sans": {}, "serif": {}}
        for family_key in ("mono", "sans", "serif"):
            family_name = _STATIC_FAMILY_NAMES[family_key]
            compact = family_name.replace(" ", "")
            fam_raw_dir = raw_root / family_key
            fam_raw_dir.mkdir(parents=True, exist_ok=True)
            for style_name, is_bold, is_italic, us_weight, fs_sel_bits, mac_style in _RIBBI_CUTS:
                spec = spec_index[(family_key, is_italic)]
                src_vf = src_root / spec.local_name
                style_slug = style_name.replace(" ", "")
                raw_ttf = fam_raw_dir / f"{compact}-{style_slug}.ttf"

                with TTFont(src_vf, recalcTimestamp=False) as tt:
                    coords: dict[str, float] = {
                        "wght": float(bold_wght if is_bold else reg_wght)
                    }
                    axis_tags = {a.axisTag for a in tt["fvar"].axes}
                    if "opsz" in axis_tags:
                        coords["opsz"] = 12.0
                    static_tt = instancer.instantiateVariableFont(
                        tt,
                        coords,
                        inplace=False,
                        updateFontNames=False,
                    )
                    _apply_static_ribbi_hygiene(
                        static_tt,
                        family_name=family_name,
                        style_name=style_name,
                        us_weight=us_weight,
                        fs_sel_bits=fs_sel_bits,
                        mac_style=mac_style,
                    )
                    static_tt.save(raw_ttf)
                raw_inputs[family_key][style_name] = raw_ttf

        sans_patcher.patch_sans_family(raw_inputs["sans"], patched_root / "sans", active_recipe)
        mono_patcher.patch_mono_family(raw_inputs["mono"], patched_root / "mono", active_recipe)
        serif_patcher.patch_serif_family(
            raw_inputs["serif"], patched_root / "serif", active_recipe
        )

        export_pipeline.run_export_dag(
            patched_root,
            exported_root,
            active_recipe,
            profile_id=recipe_profile_id,
        )

        for family_key in ("mono", "sans", "serif"):
            family_name = _STATIC_FAMILY_NAMES[family_key]
            compact = family_name.replace(" ", "")
            for style_name, _is_bold, _is_italic, _us_w, _fs_sel, _mac_s in _RIBBI_CUTS:
                style_slug = style_name.replace(" ", "")
                src_exp = exported_root / family_key / f"{compact}-{style_slug}.ttf"
                dst_ttf = out_dir / f"{compact}-{style_slug}.ttf"
                dst_ttf.write_bytes(src_exp.read_bytes())
                written.append(dst_ttf)
    return written
