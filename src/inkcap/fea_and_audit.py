"""AFDKO .fea linter, lean cleanroom font audit, GDEF/outline checks, and RIBBI specs."""

from __future__ import annotations

import re
from typing import Any

from fontTools.ttLib import TTFont

GPOS_MAX_BYTES = 262144
GSUB_MAX_BYTES = 49152
KERN_FORMAT0_MAX_PAIRS = 10920
KERN_FORMAT0_MAX_BYTES = 65535
CU2QU_MAX_ERR_UPM_RATIO = 0.001
BOLD_SW_H_MAX = 0.285
BOLD_HAIRLINE_S_H_MIN = 0.1
N_COUNTER_XH_MIN = 0.45
DETACHED_DIACRITIC_GAP_MIN = 0.04
U202F_ADVANCE_MIN = 0.167
U202F_ADVANCE_MAX = 0.250

_LANGSYS_RE = re.compile(r"^\s*languagesystem\s+(\w+)\s+(\w+)\s*;", re.MULTILINE)
_CLASS_DEF_RE = re.compile(r"^\s*(@[A-Za-z0-9_.]+)\s*=\s*\[([^\]]*)\]\s*;", re.MULTILINE)
_FEATURE_BLOCK_RE = re.compile(r"feature\s+(\w+)\s*\{(.*?)\}\s*\1\s*;", re.DOTALL)
_LOOKUP_BLOCK_RE = re.compile(r"lookup\s+(\w+)\s*\{(.*?)\}\s*\1\s*;", re.DOTALL)
_KERN_POS_CLASS_RE = re.compile(r"\bpos\s+(@[A-Za-z0-9_.]+)\s+(@[A-Za-z0-9_.]+|\w+)\s+-?\d+")
_SS_TO_SS_RE = re.compile(r"\bsub\s+s\s+s\s+by\s+S\s+S\s*;", re.IGNORECASE)

_RIBBI_MATRIX: dict[str, dict[str, Any]] = {
    "Regular": {
        "usWeightClass": 400,
        "panose_bWeight": 5,
        "panose_bLetterForm": 2,
        "fsSelection": 0x80 | 0x40,
        "macStyle": 0x00,
        "subfamily_name": "Regular",
    },
    "Bold": {
        "usWeightClass": 700,
        "panose_bWeight": 8,
        "panose_bLetterForm": 2,
        "fsSelection": 0x80 | 0x20,
        "macStyle": 0x01,
        "subfamily_name": "Bold",
    },
    "Italic": {
        "usWeightClass": 400,
        "panose_bWeight": 5,
        "panose_bLetterForm": 3,
        "fsSelection": 0x80 | 0x01,
        "macStyle": 0x02,
        "subfamily_name": "Italic",
    },
    "Bold Italic": {
        "usWeightClass": 700,
        "panose_bWeight": 8,
        "panose_bLetterForm": 3,
        "fsSelection": 0x80 | 0x20 | 0x01,
        "macStyle": 0x03,
        "subfamily_name": "Bold Italic",
    },
}


def _strip_fea_comments(fea_text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in fea_text.splitlines())


def lint_fea_rules(fea_text: str) -> list[str]:
    """Lint AFDKO .fea source text for known compiler and e-reader traps."""
    findings: list[str] = []
    cleaned = _strip_fea_comments(fea_text)

    # 1. Explicit languagesystem DFLT dflt; required if any languagesystem is declared.
    lang_matches = _LANGSYS_RE.findall(cleaned)
    if lang_matches and not any(s == "DFLT" and lang == "dflt" for s, lang in lang_matches):
        findings.append(
            "FEA-DFLT: languagesystem declared without explicit 'languagesystem DFLT dflt;'"
        )

    # 2. liga must precede calt.
    feature_matches = list(_FEATURE_BLOCK_RE.finditer(cleaned))
    feature_positions: dict[str, int] = {}
    for match in feature_matches:
        tag = match.group(1)
        if tag not in feature_positions:
            feature_positions[tag] = match.start()
    if "liga" in feature_positions and "calt" in feature_positions:
        if feature_positions["calt"] < feature_positions["liga"]:
            findings.append("FEA-ORDER: feature 'calt' must not precede 'liga'")

    # 3. Unisolated ignore sub inside a feature block & unconditional calt ss -> SS.
    for match in feature_matches:
        tag = match.group(1)
        body = match.group(2)
        body_without_lookups = _LOOKUP_BLOCK_RE.sub("", body)
        if re.search(r"\bignore\s+(?:sub|pos)\b", body_without_lookups):
            findings.append(
                f"FEA-IGNORE: unisolated 'ignore sub/pos' in feature '{tag}' "
                "(wrap inside a named lookup block)"
            )
        if tag == "calt" and _SS_TO_SS_RE.search(body):
            findings.append(
                "FEA-CALT-SS: unconditional 'sub s s by S S;' forbidden in default-on 'calt'"
            )

    # 4. Format 2 kern left-class overlap check.
    class_members: dict[str, set[str]] = {}
    for cname, raw_members in _CLASS_DEF_RE.findall(cleaned):
        tokens = [tok for tok in raw_members.split() if tok]
        class_members[cname] = set(tokens)

    for match in feature_matches:
        if match.group(1) != "kern":
            continue
        left_classes = list(
            dict.fromkeys(m.group(1) for m in _KERN_POS_CLASS_RE.finditer(match.group(2)))
        )
        for i in range(len(left_classes)):
            for j in range(i + 1, len(left_classes)):
                c1, c2 = left_classes[i], left_classes[j]
                overlap = sorted(class_members.get(c1, set()) & class_members.get(c2, set()))
                if overlap:
                    findings.append(
                        f"FEA-KERN-OVERLAP: overlapping left classes {c1} and {c2} "
                        f"share glyphs {overlap[:5]}"
                    )

    return findings


def run_cleanroom_font_audit(font_summary: dict[str, Any]) -> list[str]:
    """Audit font table budgets and accessibility invariants against locked thresholds."""
    findings: list[str] = []

    def _check_max(key: str, limit: float, code: str, unit: str = "") -> None:
        raw = font_summary.get(key)
        if raw is None:
            return
        val = float(raw)
        if val > limit:
            findings.append(f"{code}: {key}={val}{unit} exceeds maximum {limit}{unit}")

    def _check_min(key: str, limit: float, code: str, unit: str = "") -> None:
        raw = font_summary.get(key)
        if raw is None:
            return
        val = float(raw)
        if val < limit:
            findings.append(f"{code}: {key}={val}{unit} is below minimum {limit}{unit}")

    _check_max("gpos_bytes", GPOS_MAX_BYTES, "BUDGET-GPOS", " B")
    _check_max("gsub_bytes", GSUB_MAX_BYTES, "BUDGET-GSUB", " B")
    _check_max("kern_format0_pairs", KERN_FORMAT0_MAX_PAIRS, "BUDGET-KERN-PAIRS")
    _check_max("kern_format0_bytes", KERN_FORMAT0_MAX_BYTES, "BUDGET-KERN-BYTES", " B")

    if font_summary.get("has_zero_override_masking_gpos") is True:
        findings.append(
            "KERN-ZERO-MASK: legacy kern contains explicit 0 override masking non-zero GPOS"
        )
    if font_summary.get("kern_gpos_synced") is False:
        findings.append("KERN-UNSYNCED: legacy kern Format 0 is out of sync with GPOS PairPos")

    _check_max("cu2qu_max_err_upm_ratio", CU2QU_MAX_ERR_UPM_RATIO, "GEOM-CU2QU")
    _check_max("bold_sw_h", BOLD_SW_H_MAX, "ACC-BOLD-SWH")
    _check_min("bold_hairline_s_h", BOLD_HAIRLINE_S_H_MIN, "ACC-BOLD-HAIRLINE")
    _check_min("n_counter_xh_ratio", N_COUNTER_XH_MIN, "ACC-N-COUNTER")
    _check_min("detached_diacritic_gap_upm_ratio", DETACHED_DIACRITIC_GAP_MIN, "ACC-MARK-GAP")

    u202f_val = font_summary.get("u202f_advance_upm_ratio")
    if u202f_val is not None:
        u202f = float(u202f_val)
        if u202f < U202F_ADVANCE_MIN or u202f > U202F_ADVANCE_MAX:
            findings.append(
                f"UNI-U202F: u202f_advance_upm_ratio={u202f} outside "
                f"[{U202F_ADVANCE_MIN}, {U202F_ADVANCE_MAX}]"
            )

    return findings


def expected_ribbi_metadata(style_role: str) -> dict[str, Any]:
    """Return strict 4-cut RIBBI metadata expectations for a style role."""
    if style_role not in _RIBBI_MATRIX:
        allowed = ", ".join(sorted(_RIBBI_MATRIX.keys()))
        raise ValueError(f"Unknown RIBBI style role {style_role!r}; expected one of: {allowed}")
    return dict(_RIBBI_MATRIX[style_role])


def _subtable_has_anchor_format2(obj: Any, _seen: set[int] | None = None) -> bool:
    """Return True if any nested GPOS Anchor table uses Format 2 (contour point)."""
    if obj is None:
        return False
    seen = _seen if _seen is not None else set()
    obj_id = id(obj)
    if obj_id in seen:
        return False
    seen.add(obj_id)
    if isinstance(obj, (list, tuple)):
        return any(_subtable_has_anchor_format2(item, seen) for item in obj)
    cls_name = type(obj).__name__
    if cls_name == "Anchor":
        return getattr(obj, "Format", None) == 2
    for attr in ("MarkArray", "BaseArray", "LigatureArray", "Mark1Array", "Mark2Array",
                 "MarkRecord", "BaseRecord", "LigatureAttach", "ComponentRecord", "Mark2Record",
                 "MarkAnchor", "BaseAnchor", "LigatureAnchor", "Mark1Anchor", "Mark2Anchor",
                 "EntryAnchor", "ExitAnchor", "EntryExitRecord"):
        if hasattr(obj, attr):
            if _subtable_has_anchor_format2(getattr(obj, attr), seen):
                return True
    return False


def audit_gdef_and_outlines(ttfont: TTFont) -> dict[str, list[str]]:
    """Run QC-OT-2 (GDEF orphan/overlap) and QC-OL-1a (degenerate/zero-area) checks."""
    hard_errors: list[str] = []
    advisories: list[str] = []

    mark_set_count = 0
    if "GDEF" in ttfont:
        gdef = ttfont["GDEF"].table
        class_defs = getattr(getattr(gdef, "GlyphClassDef", None), "classDefs", {}) or {}
        mark_sets = getattr(getattr(gdef, "MarkGlyphSetsDef", None), "Coverage", []) or []
        mark_set_count = len(mark_sets)
        for gname, cls in class_defs.items():
            if cls not in {1, 2, 3, 4}:
                hard_errors.append(f"QC-OT-2: invalid GDEF class {cls} on glyph {gname}")

    if "GPOS" in ttfont:
        lookup_list = getattr(ttfont["GPOS"].table, "LookupList", None)
        for idx, lookup in enumerate(getattr(lookup_list, "Lookup", []) or []):
            if getattr(lookup, "LookupFlag", 0) & 0x0010:
                mfs = getattr(lookup, "MarkFilteringSet", None)
                if mfs is None or mfs >= mark_set_count:
                    hard_errors.append(
                        f"QC-OT-2: GPOS lookup {idx} references orphan MarkFilteringSet {mfs}"
                    )
            subs = list(getattr(lookup, "SubTable", []) or [])
            if lookup.LookupType == 9:
                subs = [
                    s.ExtSubTable
                    for s in subs
                    if getattr(s, "ExtSubTable", None) is not None
                ]
            for sub in subs:
                if _subtable_has_anchor_format2(sub):
                    hard_errors.append(
                        f"QC-OT-2: GPOS lookup {idx} contains AnchorFormat2 (AnchorPoint)"
                    )
                    break

    if "glyf" in ttfont:
        glyf = ttfont["glyf"]
        for gname in ttfont.getGlyphOrder():
            glyph = glyf[gname]
            if glyph.numberOfContours <= 0:
                continue
            coords, end_pts, _ = glyph.getCoordinates(glyf)
            start = 0
            for c_idx, end in enumerate(end_pts):
                pts = [coords[i] for i in range(start, end + 1)]
                start = end + 1
                if len(pts) < 3:
                    hard_errors.append(
                        f"QC-OL-1a: degenerate contour {c_idx} in {gname} ({len(pts)} pts)"
                    )
                    continue
                area2 = sum(
                    pts[i][0] * pts[(i + 1) % len(pts)][1]
                    - pts[(i + 1) % len(pts)][0] * pts[i][1]
                    for i in range(len(pts))
                )
                if area2 == 0:
                    advisories.append(f"QC-OL-1b: zero-area contour {c_idx} in {gname}")

    return {"hard_errors": hard_errors, "advisories": advisories}
