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

from inkcap import license_auditor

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
    "carta_1300_static": (425, 645),
    "xteink_vector_ttf": (460, 660),
    "kaleido_3_heavy_static": (480, 690),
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


def _rename_variable_font(src_ttf: Path, dst_ttf: Path, spec: VariableFontSpec) -> None:
    """Copy a real variable TTF and update family name records without touching outlines."""
    dst_ttf.parent.mkdir(parents=True, exist_ok=True)
    subfamily = "Italic" if spec.is_italic else "Regular"
    compact = spec.family_name.replace(" ", "")
    ps_name = f"{compact}-{subfamily}"
    full_name = f"{spec.family_name} {subfamily}"
    unique_id = f"1.000;INKC;{ps_name}"

    with TTFont(src_ttf, recalcTimestamp=False) as tt:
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
) -> list[Path]:
    """Instantiate a distinct static optical-weight profile across Sans, Mono, and Serif."""
    if profile_name not in STATIC_OPTICAL_PROFILES:
        raise ValueError(f"Unknown static optical profile: {profile_name!r}")
    reg_wght, bold_wght = STATIC_OPTICAL_PROFILES[profile_name]
    src_root = DEFAULT_VARIABLE_CACHE_DIR if cache_dir is None else Path(cache_dir)
    fetch_variable_sources(src_root)

    out_dir.mkdir(parents=True, exist_ok=True)
    spec_index = {(s.family_key, s.is_italic): s for s in VARIABLE_FONT_SPECS}
    written: list[Path] = []

    for family_key in ("mono", "sans", "serif"):
        family_name = _STATIC_FAMILY_NAMES[family_key]
        compact = family_name.replace(" ", "")
        for style_name, is_bold, is_italic, us_weight, fs_sel_bits, mac_style in _RIBBI_CUTS:
            spec = spec_index[(family_key, is_italic)]
            src_vf = src_root / spec.local_name
            style_slug = style_name.replace(" ", "")
            dst_ttf = out_dir / f"{compact}-{style_slug}.ttf"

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
                static_tt.save(dst_ttf)
            written.append(dst_ttf)
    return written
