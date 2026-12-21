"""Release isolation, static/variable table hygiene, and .cpfont v4 validation."""

from __future__ import annotations

import math
import re
import struct
from pathlib import Path

from fontTools.ttLib import TTFont

from inkcap.certification_runner import FORBIDDEN_CERTIFICATION_CLAIMS

RELEASE_FOLDERS: tuple[str, ...] = (
    "xteink_vector_ttf",
    "xteink_cpfont_v4",
    "carta_1300_static",
    "kaleido_3_heavy_static",
    "koreader_variable",
)
STATIC_FOLDERS: tuple[str, ...] = (
    "xteink_vector_ttf",
    "carta_1300_static",
    "kaleido_3_heavy_static",
)
FORBIDDEN_STATIC_TABLES: tuple[str, ...] = (
    "STAT",
    "fvar",
    "avar",
    "gvar",
    "HVAR",
    "MVAR",
    "VVAR",
)
REQUIRED_ARTIFACTS: tuple[str, ...] = (
    "OFL.txt",
    "CERTIFICATION.md",
    "specimen_vector.html",
    "HARDWARE_EVAL_CHECKLIST.md",
)
MAX_FAMILY_NAME_CHARS = 16
MAX_STATIC_CUTS_PER_FAMILY = 4
MAX_GSUB_BYTES = 48 * 1024
MIN_SERIF_UPRIGHT_SPACE_RATIO = 0.230
MIN_SERIF_ITALIC_SPACE_RATIO = 0.245
CPFONT_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+_([1-9][0-9]{0,2})\.cpfont$")
_BAD_FAMILY_SUFFIX_RE = re.compile(r"(?:_ttf|-ttf|-carta\d*|-kaleido\d*)$", re.IGNORECASE)
CPFONT_HEADER_FMT = "<8sHHB19x"
CPFONT_MAGIC = b"CPFONT\x00\x00"
CPFONT_VERSION = 4
CPFONT_FLAGS = 1
CPFONT_STYLE_COUNT = 4

EXTRA_FORBIDDEN_CLAIMS: tuple[str, ...] = (
    "ISO 9241-303 Certified",
    "RNIB Certified",
    "BDA Certified",
    "APH Certified",
    "Readium LCP Certified",
)
_ALL_FORBIDDEN_CLAIMS: tuple[str, ...] = FORBIDDEN_CERTIFICATION_CLAIMS + EXTRA_FORBIDDEN_CLAIMS
_CLAIM_PATTERNS = tuple(
    (claim, re.compile(re.escape(claim), re.IGNORECASE))
    for claim in _ALL_FORBIDDEN_CLAIMS
)


def verify_cpfont_header(header_bytes: bytes) -> bool:
    """Verify exact 32-byte little-endian .cpfont v4 header."""
    if len(header_bytes) != struct.calcsize(CPFONT_HEADER_FMT):
        return False
    magic, version, flags, style_count = struct.unpack(CPFONT_HEADER_FMT, header_bytes)[:4]
    return bool(
        magic == CPFONT_MAGIC
        and version == CPFONT_VERSION
        and flags == CPFONT_FLAGS
        and style_count == CPFONT_STYLE_COUNT
    )


def _get_font_family_name(tt: TTFont) -> str:
    if "name" not in tt:
        return ""
    name_tbl = tt["name"]
    for name_id in (1, 16):
        rec = name_tbl.getName(name_id, 3, 1, 0x0409) or name_tbl.getName(name_id, 1, 0, 0)
        if rec is not None:
            return str(rec.toUnicode()).strip()
    return ""


def _validate_colocation(release_root: Path) -> list[str]:
    errors: list[str] = []
    for directory in sorted(p for p in release_root.rglob("*") if p.is_dir()):
        has_cpfont = any(f.suffix.lower() == ".cpfont" for f in directory.iterdir() if f.is_file())
        has_ttf = any(f.suffix.lower() == ".ttf" for f in directory.iterdir() if f.is_file())
        if has_cpfont and has_ttf:
            rel = directory.relative_to(release_root).as_posix()
            errors.append(
                f"Co-location violation in '{rel}': contains both .cpfont and .ttf files."
            )
    vec_dir = release_root / "xteink_vector_ttf"
    if vec_dir.is_dir():
        leaked_cp = sorted(vec_dir.rglob("*.cpfont"))
        if leaked_cp:
            errors.append(
                f"xteink_vector_ttf must not contain .cpfont files (found {len(leaked_cp)})."
            )
    cp_dir = release_root / "xteink_cpfont_v4"
    if cp_dir.is_dir():
        leaked_ttf = sorted(cp_dir.rglob("*.ttf"))
        if leaked_ttf:
            errors.append(
                f"xteink_cpfont_v4 must not contain .ttf files (found {len(leaked_ttf)})."
            )
    return errors


def _validate_serif_space_widths(
    tt: TTFont,
    label: str,
    *,
    is_italic: bool,
) -> list[str]:
    """Fail closed if Serif U+0020 is too narrow or not strictly wider than U+202F."""
    errors: list[str] = []
    if "cmap" not in tt or "hmtx" not in tt or "head" not in tt:
        missing = [tbl for tbl in ("cmap", "hmtx", "head") if tbl not in tt]
        errors.append(
            f"Serif font '{label}' missing required table(s) for space width check: "
            f"{', '.join(missing)}."
        )
        return errors
    cmap = tt.getBestCmap() or {}
    hmtx = tt["hmtx"].metrics
    upm = float(tt["head"].unitsPerEm)
    if upm <= 0:
        errors.append(f"Serif font '{label}' has invalid unitsPerEm={upm} (must be > 0).")
        return errors
    space_gname = cmap.get(0x0020)
    if not space_gname or space_gname not in hmtx:
        errors.append(f"Serif font '{label}' missing U+0020 (space) advance metric.")
        return errors
    space_adv = int(hmtx[space_gname][0])
    space_ratio = space_adv / upm
    min_ratio = MIN_SERIF_ITALIC_SPACE_RATIO if is_italic else MIN_SERIF_UPRIGHT_SPACE_RATIO
    style_lbl = "italic" if is_italic else "upright"
    if space_ratio < min_ratio - 1e-9:
        errors.append(
            f"Serif {style_lbl} font '{label}' U+0020 width {space_adv}u "
            f"({space_ratio * 100:.1f}% UPM) < minimum {min_ratio * 100:.1f}% UPM."
        )
    u202f_gname = cmap.get(0x202F)
    if u202f_gname and u202f_gname in hmtx:
        u202f_adv = int(hmtx[u202f_gname][0])
        if space_adv <= u202f_adv:
            errors.append(
                f"Serif font '{label}' inverted space hierarchy: "
                f"U+0020 ({space_adv}u) <= U+202F ({u202f_adv}u)."
            )
    return errors


def _validate_ribbi_matrix(tt: TTFont, label: str) -> list[str]:
    """Validate RIBBI nameID 1/2/4/6/16/17 + OS/2.usWeightClass + fsSelection + head.macStyle."""
    errors: list[str] = []
    if "name" not in tt or "OS/2" not in tt or "head" not in tt:
        return errors
    name_tbl = tt["name"]

    def _name_text(nid: int) -> str:
        rec = name_tbl.getName(nid, 3, 1, 0x0409) or name_tbl.getName(nid, 1, 0, 0)
        return str(rec.toUnicode()).strip() if rec is not None else ""

    for req_nid, nid_label in ((1, "family"), (4, "full"), (6, "PostScript")):
        if not _name_text(req_nid):
            errors.append(f"RIBBI nameID {req_nid} ({nid_label}) missing in '{label}'.")
    for forbidden_nid in (16, 17):
        if _name_text(forbidden_nid):
            errors.append(
                f"Static RIBBI font '{label}' retains redundant nameID {forbidden_nid}."
            )

    subfamily = _name_text(2)
    expected_map = {
        "Regular": (400, 0x0040, 0),
        "Bold": (700, 0x0020, 1),
        "Italic": (400, 0x0001, 2),
        "Bold Italic": (700, 0x0021, 3),
    }
    if subfamily not in expected_map:
        errors.append(
            f"Unexpected non-RIBBI subfamily '{subfamily}' (nameID 2) in '{label}'."
        )
        return errors
    exp_weight, exp_sel_bits, exp_mac = expected_map[subfamily]
    os2 = tt["OS/2"]
    if os2.usWeightClass != exp_weight:
        errors.append(
            f"RIBBI weight mismatch in '{label}' ({subfamily}): "
            f"usWeightClass={os2.usWeightClass}, expected {exp_weight}."
        )
    if (os2.fsSelection & 0x0080) == 0:
        errors.append(
            f"RIBBI fsSelection missing USE_TYPO_METRICS (bit 7) in '{label}'."
        )
    if (os2.fsSelection & exp_sel_bits) != exp_sel_bits:
        errors.append(
            f"RIBBI fsSelection bits mismatch in '{label}' ({subfamily}): "
            f"got {os2.fsSelection:#06x}, expected bits {exp_sel_bits:#06x}."
        )
    mac_style = tt["head"].macStyle & 0x0003
    if mac_style != exp_mac:
        errors.append(
            f"RIBBI head.macStyle mismatch in '{label}' ({subfamily}): "
            f"got {mac_style}, expected {exp_mac}."
        )
    return errors


def _validate_static_folder(folder_path: Path, folder_name: str) -> list[str]:
    errors: list[str] = []
    ttfs = sorted(folder_path.rglob("*.ttf"))
    if not ttfs:
        errors.append(f"Static folder '{folder_name}' contains no .ttf files.")
        return errors

    counts_by_family: dict[str, int] = {}
    for ttf_path in ttfs:
        with TTFont(ttf_path) as tt:
            family = _get_font_family_name(tt) or ttf_path.stem.split("-")[0]
            counts_by_family[family] = counts_by_family.get(family, 0) + 1
            if len(family) > MAX_FAMILY_NAME_CHARS:
                errors.append(
                    f"Family name '{family}' exceeds {MAX_FAMILY_NAME_CHARS} chars "
                    f"({len(family)}) in {folder_name}/{ttf_path.name}."
                )
            if _BAD_FAMILY_SUFFIX_RE.search(family):
                errors.append(
                    f"Family name '{family}' contains forbidden profile/test suffix "
                    f"in {folder_name}/{ttf_path.name}."
                )
            for tag in FORBIDDEN_STATIC_TABLES:
                if tag in tt:
                    errors.append(
                        f"Static font '{folder_name}/{ttf_path.name}' retains forbidden "
                        f"table '{tag}'."
                    )
            is_mono = (
                "mono" in family.lower()
                or "mono" in ttf_path.stem.lower()
                or bool("post" in tt and getattr(tt["post"], "isFixedPitch", 0))
            )
            if not is_mono and "kern" not in tt:
                errors.append(
                    f"Static font '{folder_name}/{ttf_path.name}' missing required legacy "
                    "'kern' table."
                )
            if "GSUB" in tt:
                gsub_bytes = len(tt.getTableData("GSUB"))
                if gsub_bytes > MAX_GSUB_BYTES:
                    errors.append(
                        f"Static font '{folder_name}/{ttf_path.name}' GSUB size "
                        f"{gsub_bytes} B exceeds {MAX_GSUB_BYTES} B limit."
                    )
            if "post" in tt and "hhea" in tt:
                italic_angle = float(tt["post"].italicAngle)
                abs_angle = abs(italic_angle)
                stem_lower = ttf_path.stem.lower()
                if "italic" in stem_lower:
                    is_serif = "serif" in family.lower() or "serif" in stem_lower
                    min_angle = 6.0 if is_serif else 10.0
                    if abs_angle < min_angle:
                        errors.append(
                            f"Italic font '{folder_name}/{ttf_path.name}' has "
                            f"|post.italicAngle|={abs_angle:.2f} deg < {min_angle:.1f} deg."
                        )
                rise = int(tt["hhea"].caretSlopeRise)
                run = int(tt["hhea"].caretSlopeRun)
                if rise != 0:
                    caret_deg = abs(math.degrees(math.atan(run / rise)))
                    if abs(caret_deg - abs_angle) > 0.1:
                        errors.append(
                            f"Font '{folder_name}/{ttf_path.name}' caret slope "
                            f"({caret_deg:.2f} deg) disagrees with |post.italicAngle| "
                            f"({abs_angle:.2f} deg) by > 0.1 deg."
                        )
            if "serif" in family.lower() or "serif" in ttf_path.stem.lower():
                errors.extend(
                    _validate_serif_space_widths(
                        tt,
                        f"{folder_name}/{ttf_path.name}",
                        is_italic="italic" in ttf_path.stem.lower(),
                    )
                )
            errors.extend(_validate_ribbi_matrix(tt, f"{folder_name}/{ttf_path.name}"))
            if "cmap" in tt:
                subtables = {(t.platformID, t.platEncID, t.format) for t in tt["cmap"].tables}
                if (3, 1, 4) not in subtables:
                    errors.append(
                        f"Font '{folder_name}/{ttf_path.name}' missing BMP cmap Format 4 (3,1)."
                    )
                best = tt.getBestCmap() or {}
                if any(cp > 0xFFFF for cp in best) and (3, 10, 12) not in subtables:
                    errors.append(
                        f"Font '{folder_name}/{ttf_path.name}' has >U+FFFF glyphs "
                        "without cmap Format 12 (3,10)."
                    )
            else:
                errors.append(f"Font '{folder_name}/{ttf_path.name}' missing cmap table.")

    for family, count in sorted(counts_by_family.items()):
        if count > MAX_STATIC_CUTS_PER_FAMILY:
            errors.append(
                f"Static folder '{folder_name}' family '{family}' has {count} style cuts "
                f"(max {MAX_STATIC_CUTS_PER_FAMILY})."
            )
    return errors


def _validate_cpfont_folder(cp_dir: Path) -> list[str]:
    errors: list[str] = []
    cp_files = sorted(cp_dir.rglob("*.cpfont"))
    if not cp_files:
        errors.append("xteink_cpfont_v4 contains no .cpfont files.")
        return errors
    for cp_path in cp_files:
        match = CPFONT_FILENAME_RE.match(cp_path.name)
        if match is None or not (1 <= int(match.group(1)) <= 255):
            errors.append(
                f"Invalid .cpfont filename 'xteink_cpfont_v4/{cp_path.name}': "
                "must match <Family>_<size>.cpfont with 1 <= size <= 255."
            )
        raw = cp_path.read_bytes()
        if not verify_cpfont_header(raw[:32]):
            errors.append(
                f"Invalid .cpfont v4 header in 'xteink_cpfont_v4/{cp_path.name}'."
            )
    return errors


def _validate_variable_folder(vf_dir: Path) -> list[str]:
    errors: list[str] = []
    ttfs = sorted(vf_dir.rglob("*.ttf"))
    if not ttfs:
        errors.append("koreader_variable contains no .ttf files.")
        return errors
    for ttf_path in ttfs:
        with TTFont(ttf_path) as tt:
            family = _get_font_family_name(tt)
            if len(family) > MAX_FAMILY_NAME_CHARS:
                errors.append(
                    f"Family name '{family}' exceeds {MAX_FAMILY_NAME_CHARS} chars "
                    f"({len(family)}) in koreader_variable/{ttf_path.name}."
                )
            for req_tag in ("fvar", "STAT", "gvar"):
                if req_tag not in tt:
                    errors.append(
                        f"Variable font 'koreader_variable/{ttf_path.name}' missing "
                        f"required table '{req_tag}'."
                    )
            stem_lower = ttf_path.stem.lower()
            is_serif = "serif" in family.lower() or "serif" in stem_lower
            if "post" in tt and "hhea" in tt:
                italic_angle = float(tt["post"].italicAngle)
                abs_angle = abs(italic_angle)
                if is_serif and "italic" in stem_lower and abs_angle < 6.0:
                    errors.append(
                        f"Variable italic font 'koreader_variable/{ttf_path.name}' has "
                        f"|post.italicAngle|={abs_angle:.2f} deg < 6.0 deg."
                    )
                rise = int(tt["hhea"].caretSlopeRise)
                run = int(tt["hhea"].caretSlopeRun)
                if rise != 0:
                    caret_deg = abs(math.degrees(math.atan(run / rise)))
                    if abs(caret_deg - abs_angle) > 0.1:
                        errors.append(
                            f"Variable font 'koreader_variable/{ttf_path.name}' caret slope "
                            f"({caret_deg:.2f} deg) disagrees with |post.italicAngle| "
                            f"({abs_angle:.2f} deg) by > 0.1 deg."
                        )
            if is_serif:
                cmap = tt.getBestCmap() or {}
                if 0x03CF not in cmap:
                    errors.append(
                        f"Variable serif font 'koreader_variable/{ttf_path.name}' missing "
                        "required U+03CF (Greek Capital Kai Symbol)."
                    )
                is_italic_vf = "italic" in stem_lower
                errors.extend(
                    _validate_serif_space_widths(
                        tt,
                        f"koreader_variable/{ttf_path.name}",
                        is_italic=is_italic_vf,
                    )
                )
                if "fvar" in tt:
                    raw_fvar = tt.getTableData("fvar") if tt.reader is not None else b""
                    if raw_fvar != b"\x00" * 16 and hasattr(tt["fvar"], "axes"):
                        from fontTools.varLib import instancer

                        axis_tags = {a.axisTag for a in tt["fvar"].axes}
                        if "opsz" in axis_tags and "wght" in axis_tags:
                            for wght in (400, 700):
                                inst = instancer.instantiateVariableFont(
                                    tt,
                                    {"opsz": 16.0, "wght": float(wght)},
                                    inplace=False,
                                    updateFontNames=False,
                                )
                                errors.extend(
                                    _validate_serif_space_widths(
                                        inst,
                                        f"koreader_variable/{ttf_path.name}@opsz=16,wght={wght}",
                                        is_italic=is_italic_vf,
                                    )
                                )
    return errors


def _validate_distinct_static_profiles(release_root: Path) -> list[str]:
    """Fail fast if any two static device-profile folders contain identical font hashes."""
    import hashlib

    profile_hashes: dict[str, dict[str, str]] = {}
    for folder in STATIC_FOLDERS:
        folder_path = release_root / folder
        if not folder_path.is_dir():
            continue
        hashes: dict[str, str] = {}
        for ttf_path in sorted(folder_path.rglob("*.ttf")):
            rel = ttf_path.relative_to(folder_path).as_posix()
            hashes[rel] = hashlib.sha256(ttf_path.read_bytes()).hexdigest()
        if hashes:
            profile_hashes[folder] = hashes

    errors: list[str] = []
    names = sorted(profile_hashes)
    for i, name_a in enumerate(names):
        for name_b in names[i + 1 :]:
            if profile_hashes[name_a] == profile_hashes[name_b]:
                errors.append(
                    f"Duplicate static optical profile detected: '{name_a}' and '{name_b}' "
                    "contain byte-identical font files."
                )
    return errors


def _validate_wording(cert_md: Path) -> list[str]:
    text = cert_md.read_text(encoding="utf-8")
    # Exclude the explicit disclaimer section so disclaimed program names are not false positives
    disclaimer_marker = "## Out-of-Scope Third-Party Programs"
    if disclaimer_marker in text:
        before, rest = text.split(disclaimer_marker, 1)
        next_heading = rest.find("\n## ")
        scannable = before + (rest[next_heading:] if next_heading != -1 else "")
    else:
        scannable = text
    errors: list[str] = []
    lower_text = text.lower()
    if "self-attestation" not in lower_text:
        errors.append(
            "CERTIFICATION.md missing mandatory self-attestation disclaimer."
        )
    if "issuing organism" not in lower_text:
        errors.append(
            "CERTIFICATION.md missing mandatory issuing organisms table."
        )
    for claim, pattern in _CLAIM_PATTERNS:
        if pattern.search(scannable):
            errors.append(f"Forbidden certification claim in CERTIFICATION.md: {claim}")
    return errors


def validate_release_isolation(release_root: Path) -> list[str]:
    """Validate isolated release layout and static/variable/cpfont hygiene."""
    root = Path(release_root)
    if not root.is_dir():
        return [f"Release root directory does not exist: {root}"]

    errors: list[str] = []
    for folder in RELEASE_FOLDERS:
        if not (root / folder).is_dir():
            errors.append(f"Missing isolated release folder: {folder}")

    errors.extend(_validate_colocation(root))

    for folder in STATIC_FOLDERS:
        folder_path = root / folder
        if folder_path.is_dir():
            errors.extend(_validate_static_folder(folder_path, folder))

    errors.extend(_validate_distinct_static_profiles(root))

    cp_dir = root / "xteink_cpfont_v4"
    if cp_dir.is_dir():
        errors.extend(_validate_cpfont_folder(cp_dir))

    vf_dir = root / "koreader_variable"
    if vf_dir.is_dir():
        errors.extend(_validate_variable_folder(vf_dir))

    for rel in REQUIRED_ARTIFACTS:
        if not (root / rel).is_file():
            errors.append(f"Missing required release artifact: {rel}")

    cert_md = root / "CERTIFICATION.md"
    if cert_md.is_file():
        errors.extend(_validate_wording(cert_md))

    return errors
