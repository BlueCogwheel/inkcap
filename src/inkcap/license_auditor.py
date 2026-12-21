"""Joint SIL OFL-1.1, nameID 0/13/14, and Reserved Font Name (RFN) auditor."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from fontTools.ttLib import TTFont

_POLICY_PATH = Path(__file__).resolve().parent / "data" / "banned_rfns.json"
_POLICY_DATA = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))

DEFAULT_BANNED_RFNS: tuple[str, ...] = tuple(str(x) for x in _POLICY_DATA["banned_rfns"])
BANNED_BRAND_TERMS: tuple[str, ...] = tuple(str(x) for x in _POLICY_DATA["banned_brand_terms"])

STALE_NON_OFL_MARKERS: tuple[str, ...] = (
    "without derivatives or alteration",
    "no derivatives",
    "all rights reserved",
)

OFL_LICENSE_MARKERS: tuple[str, ...] = (
    "open font license",
    "ofl-1.1",
    "ofl 1.1",
)

OFL_URL_MARKERS: tuple[str, ...] = (
    "openfontlicense.org",
    "scripts.sil.org/ofl",
)


@dataclass(frozen=True)
class LicenseAuditReport:
    """Combined audit result across OFL.txt, nameID 0, nameID 13, and nameID 14."""

    passed: bool
    ofl_txt_present: bool
    name_id_0: str
    name_id_13: str
    name_id_14: str
    violations: list[str] = field(default_factory=list)


def check_primary_name_rfn_safe(family_name: str, banned_rfns: list[str]) -> None:
    """Raise ValueError if family_name contains a banned RFN or invalid brand term."""
    if not isinstance(family_name, str) or not family_name.strip():
        raise ValueError("Primary font family name must be a non-empty string")

    lowered = family_name.lower()
    for term in BANNED_BRAND_TERMS:
        if term in lowered:
            raise ValueError(
                f"Primary font name {family_name!r} uses banned LCD brand term {term!r}"
            )

    for rfn in banned_rfns:
        cleaned = rfn.strip()
        if not cleaned:
            continue
        pattern = re.compile(rf"\b{re.escape(cleaned)}\b", re.IGNORECASE)
        if pattern.search(family_name):
            raise ValueError(
                f"Primary font name {family_name!r} contains reserved font name {cleaned!r}"
            )


def _read_name_record(name_table: object, name_id: int) -> str:
    """Extract a name table record preferring Windows Unicode US-English (3, 1, 0x0409)."""
    if name_table is None:
        return ""
    get_name = getattr(name_table, "getName", None)
    if callable(get_name):
        record = get_name(name_id, 3, 1, 0x0409)
        if record is not None:
            return str(record.toUnicode())
    get_debug_name = getattr(name_table, "getDebugName", None)
    if callable(get_debug_name):
        debug_val = get_debug_name(name_id)
        if debug_val is not None:
            return str(debug_val)
    return ""


def audit_font_license_and_rfn(
    font_path: Path,
    ofl_text: str,
    banned_rfns: list[str],
) -> LicenseAuditReport:
    """Audit OFL.txt, nameID 0, nameID 13, and nameID 14 jointly."""
    violations: list[str] = []

    ofl_txt_present = bool(isinstance(ofl_text, str) and ofl_text.strip())
    if not ofl_txt_present:
        violations.append("OFL.txt is missing or empty")
    else:
        ofl_lower = ofl_text.lower()
        if not any(marker in ofl_lower for marker in OFL_LICENSE_MARKERS):
            violations.append("OFL.txt does not identify the SIL Open Font License")

    with TTFont(Path(font_path)) as font:
        name_table = font["name"] if "name" in font else None
        name_id_0 = _read_name_record(name_table, 0)
        name_id_1 = _read_name_record(name_table, 1)
        name_id_13 = _read_name_record(name_table, 13)
        name_id_14 = _read_name_record(name_table, 14)

    if not name_id_0.strip():
        violations.append("Missing or empty nameID 0 (Copyright)")

    if not name_id_13.strip():
        violations.append("Missing or empty nameID 13 (License Description)")
    else:
        desc_lower = name_id_13.lower()
        for stale_marker in STALE_NON_OFL_MARKERS:
            if stale_marker in desc_lower:
                violations.append(
                    f"Stale non-OFL string in nameID 13: {stale_marker!r}"
                )
        if not any(marker in desc_lower for marker in OFL_LICENSE_MARKERS):
            violations.append("nameID 13 does not reference SIL Open Font License 1.1")

    if not name_id_14.strip():
        violations.append("Missing or empty nameID 14 (License Info URL)")
    else:
        url_lower = name_id_14.lower()
        if not any(marker in url_lower for marker in OFL_URL_MARKERS):
            violations.append(
                f"nameID 14 does not point to a recognized SIL OFL URL: {name_id_14!r}"
            )

    if name_id_1.strip():
        try:
            check_primary_name_rfn_safe(name_id_1, banned_rfns)
        except ValueError as exc:
            violations.append(str(exc))

    return LicenseAuditReport(
        passed=len(violations) == 0,
        ofl_txt_present=ofl_txt_present,
        name_id_0=name_id_0,
        name_id_13=name_id_13,
        name_id_14=name_id_14,
        violations=violations,
    )
