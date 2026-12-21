"""Blind contract tests for Inkcap Slice 1: Upstream Fetch & License/RFN Verifier.

Derived solely from:
- .blueprint/slices/slice_1.json
- .intent/intent.json
- .blueprint/blueprint.json (state_machine)
- recipes/default.yaml
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

import inkcap.cli
from inkcap.config_io import read_recipe_file
from inkcap.license_auditor import (
    LicenseAuditReport,
    audit_font_license_and_rfn,
    check_primary_name_rfn_safe,
)
from inkcap.upstream_fetcher import (
    UpstreamSourcePin,
    fetch_and_pin_sources,
    verify_pinned_sources,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"

BANNED_RFNS: list[str] = [
    "Bitter Pro",
    "Source",
    "Plex",
    "Libron",
    "Charis",
    "SIL",
    "OpenDyslexic",
]

VALID_OFL_TEXT = (
    "Copyright (c) 2026 Inkcap Project Authors\n"
    "SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007\n"
    "PREAMBLE\n"
    "The goals of the Open Font License (OFL) are to stimulate worldwide "
    "development of collaborative font projects.\n"
    "PERMISSION & CONDITIONS\n"
    "Permission is hereby granted, free of charge, to any person obtaining "
    "a copy of the Font Software.\n"
)

VALID_NAME_ID_0 = "Copyright 2026 The Inkcap Project Authors"
VALID_NAME_ID_13 = (
    "This Font Software is licensed under the SIL Open Font License, "
    "Version 1.1. This license is available with a FAQ at: "
    "https://openfontlicense.org"
)
VALID_NAME_ID_14 = "https://openfontlicense.org"


def _build_test_ttf(
    path: Path,
    *,
    family_name: str = "Inkcap Sans",
    name_id_0: str | None = VALID_NAME_ID_0,
    name_id_13: str | None = VALID_NAME_ID_13,
    name_id_14: str | None = VALID_NAME_ID_14,
) -> Path:
    """Write a minimal valid TrueType font with explicit name table records."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A"])
    fb.setupCharacterMap({32: "space", 65: "A"})

    glyphs: dict[str, Any] = {}
    for gname in (".notdef", "space"):
        pen = TTGlyphPen(None)
        glyphs[gname] = pen.glyph()

    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((550, 700))
    pen.lineTo((550, 0))
    pen.closePath()
    glyphs["A"] = pen.glyph()

    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(
        {
            ".notdef": (500, 0),
            "space": (250, 0),
            "A": (600, 50),
        }
    )
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable(
        {
            "familyName": family_name,
            "styleName": "Regular",
            "fullName": f"{family_name} Regular",
            "psName": f"{family_name.replace(' ', '')}-Regular",
        }
    )
    fb.setupOS2()
    fb.setupPost()

    name_table = fb.font["name"]
    for name_id, value in (
        (0, name_id_0),
        (1, family_name),
        (13, name_id_13),
        (14, name_id_14),
    ):
        name_table.removeNames(nameID=name_id)
        if value is not None:
            name_table.setName(value, name_id, 3, 1, 0x0409)

    try:
        fb.font.save(path)
    finally:
        fb.font.close()
    return path


def _sha256_hex(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_manifest(path: Path, sources: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sources": sources}, indent=2), encoding="utf-8")
    return path


def _make_pin_dict(
    source_id: str,
    rel_path: str,
    sha256: str,
    style_role: str = "regular",
    license_spdx: str = "OFL-1.1",
) -> dict[str, Any]:
    pin = UpstreamSourcePin(
        source_id=source_id,
        repo_url="https://example.invalid/fonts.git",
        commit_sha="a" * 40,
        rel_path=rel_path,
        sha256=sha256,
        style_role=style_role,
        license_spdx=license_spdx,
    )
    return {
        "source_id": pin.source_id,
        "repo_url": pin.repo_url,
        "commit_sha": pin.commit_sha,
        "rel_path": pin.rel_path,
        "sha256": pin.sha256,
        "style_role": pin.style_role,
        "license_spdx": pin.license_spdx,
    }


def _find_result(results: list[dict[str, Any]], source_id: str) -> dict[str, Any]:
    matches = [item for item in results if item.get("source_id") == source_id]
    assert len(matches) == 1, f"Expected exactly 1 result for {source_id}, got {matches}"
    return matches[0]


# ---------------------------------------------------------------------------
# Joint 4-surface license audit contracts
# ---------------------------------------------------------------------------


def test_audit_passes_clean_ofl_1_1_font(tmp_path: Path) -> None:
    """Scenario ID: AS-1 — Clean OFL-1.1 font passes all 4 license surfaces."""
    font_path = _build_test_ttf(tmp_path / "InkcapSans-Regular.ttf")
    report = audit_font_license_and_rfn(font_path, VALID_OFL_TEXT, BANNED_RFNS)

    assert isinstance(report, LicenseAuditReport)
    assert report.passed is True
    assert report.ofl_txt_present is True
    assert report.violations == []
    assert report.name_id_0 == VALID_NAME_ID_0
    assert "SIL Open Font License" in report.name_id_13
    assert "openfontlicense.org" in report.name_id_14


@pytest.mark.parametrize("ofl_text", ["", "   \n\t  "])
def test_audit_fails_when_ofl_txt_missing_or_empty(tmp_path: Path, ofl_text: str) -> None:
    """Scenario ID: AS-2 — Missing or blank OFL.txt fails joint audit."""
    font_path = _build_test_ttf(tmp_path / "InkcapSans-Regular.ttf")
    report = audit_font_license_and_rfn(font_path, ofl_text, BANNED_RFNS)

    assert report.ofl_txt_present is False
    assert report.passed is False
    assert len(report.violations) >= 1
    assert report.passed == (len(report.violations) == 0)


def test_audit_rejects_stale_non_ofl_name_id_13(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — Reject stale non-OFL nameID 13 strings."""
    stale_license = "Free for personal use without derivatives or alteration."
    font_path = _build_test_ttf(
        tmp_path / "StaleLicense-Regular.ttf",
        name_id_13=stale_license,
    )
    report = audit_font_license_and_rfn(font_path, VALID_OFL_TEXT, BANNED_RFNS)

    assert report.passed is False
    assert len(report.violations) >= 1
    assert report.name_id_13 == stale_license
    assert report.passed == (len(report.violations) == 0)


@pytest.mark.parametrize("bad_copy", [None, "", "   "])
def test_audit_rejects_missing_or_empty_name_id_0(tmp_path: Path, bad_copy: str | None) -> None:
    """Scenario ID: AS-2 — Missing or blank nameID 0 copyright fails joint audit."""
    font_path = _build_test_ttf(
        tmp_path / "MissingCopyright-Regular.ttf",
        name_id_0=bad_copy,
    )
    report = audit_font_license_and_rfn(font_path, VALID_OFL_TEXT, BANNED_RFNS)

    assert report.passed is False
    assert len(report.violations) >= 1
    assert report.passed == (len(report.violations) == 0)


@pytest.mark.parametrize(
    "bad_url",
    [
        None,
        "",
        "https://example.com/proprietary-eula",
    ],
)
def test_audit_rejects_missing_or_non_ofl_name_id_14(tmp_path: Path, bad_url: str | None) -> None:
    """Scenario ID: AS-2 — Missing or non-OFL nameID 14 URL fails joint audit."""
    font_path = _build_test_ttf(
        tmp_path / "BadUrl-Regular.ttf",
        name_id_14=bad_url,
    )
    report = audit_font_license_and_rfn(font_path, VALID_OFL_TEXT, BANNED_RFNS)

    assert report.passed is False
    assert len(report.violations) >= 1
    assert report.passed == (len(report.violations) == 0)


def test_audit_supports_windows_unicode_spaces_path(tmp_path: Path) -> None:
    """Scenario ID: AS-1 — Joint audit handles spaces and non-ASCII Unicode paths."""
    unicode_dir = tmp_path / "My Folder (2026)" / "café"
    font_path = _build_test_ttf(unicode_dir / "Inkcap Sans Regular.ttf")

    report = audit_font_license_and_rfn(font_path, VALID_OFL_TEXT, BANNED_RFNS)

    assert report.passed is True
    assert report.ofl_txt_present is True
    assert report.violations == []


# ---------------------------------------------------------------------------
# Banned RFN & visual bar contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("banned_rfn", BANNED_RFNS)
def test_primary_name_rejects_all_banned_rfns(banned_rfn: str) -> None:
    """Scenario ID: AS-1 — Reject all 7 upstream RFNs in derivative primary name."""
    with pytest.raises(ValueError, match=r".+"):
        check_primary_name_rfn_safe(f"{banned_rfn} Reader", BANNED_RFNS)


@pytest.mark.parametrize(
    "mixed_case_name",
    [
        "bitter pro serif",
        "SOURCE SANS",
        "pLeX mono",
        "libron book",
        "charis reader",
        "sil display",
        "opendyslexic e-ink",
    ],
)
def test_primary_name_rejects_banned_rfns_case_insensitively(mixed_case_name: str) -> None:
    """Scenario ID: AS-1 — RFN check must be case-insensitive."""
    with pytest.raises(ValueError, match=r".+"):
        check_primary_name_rfn_safe(mixed_case_name, BANNED_RFNS)


@pytest.mark.parametrize("clean_name", ["Inkcap Sans", "Inkcap Serif", "Inkcap Mono"])
def test_primary_name_allows_clean_inkcap_families(clean_name: str) -> None:
    """Scenario ID: AS-1 — Official Inkcap family names pass RFN guard."""
    assert check_primary_name_rfn_safe(clean_name, BANNED_RFNS) is None


def test_primary_name_rejects_lcd_term_subpixel() -> None:
    """Scenario ID: AS-1 — Brand names must stay free of LCD term 'Subpixel'."""
    with pytest.raises(ValueError, match=r".+"):
        check_primary_name_rfn_safe("Subpixel Sans", BANNED_RFNS)


# ---------------------------------------------------------------------------
# SHA-256 pinning & manifest verification contracts
# ---------------------------------------------------------------------------


def test_verify_pinned_sources_passes_valid_style_matched_manifest(tmp_path: Path) -> None:
    """Scenario ID: AS-1 — Valid 64-hex lowercase SHA-256 pins pass across all 4 styles."""
    cache_dir = tmp_path / "My Folder (2026)" / "café"
    roles = ("regular", "bold", "italic", "bold_italic")
    sources: list[dict[str, Any]] = []
    for role in roles:
        rel_path = f"noto-sans/{role}.ttf"
        font_file = _build_test_ttf(cache_dir / rel_path)
        sources.append(
            _make_pin_dict(
                source_id=f"noto-sans-{role}",
                rel_path=rel_path,
                sha256=_sha256_hex(font_file),
                style_role=role,
            )
        )

    manifest_path = _write_manifest(tmp_path / "upstream_manifest.json", sources)
    results = verify_pinned_sources(manifest_path, cache_dir)

    assert len(results) == 4
    for role in roles:
        entry = _find_result(results, f"noto-sans-{role}")
        assert isinstance(entry["passed"], bool)
        assert entry["passed"] is True


def test_verify_pinned_sources_rejects_tampered_bytes(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — Modified font bytes fail SHA-256 digest check."""
    cache_dir = tmp_path / "cache"
    rel_path = "atkinson/regular.ttf"
    font_file = _build_test_ttf(cache_dir / rel_path)
    original_digest = _sha256_hex(font_file)
    font_file.write_bytes(font_file.read_bytes() + b"\x00")

    manifest_path = _write_manifest(
        tmp_path / "upstream_manifest.json",
        [_make_pin_dict("atkinson-reg", rel_path, original_digest)],
    )
    results = verify_pinned_sources(manifest_path, cache_dir)

    entry = _find_result(results, "atkinson-reg")
    assert entry["passed"] is False


@pytest.mark.parametrize(
    "bad_digest",
    [
        "A" * 64,
        "deadbeef",
        "z" * 64,
        "",
    ],
)
def test_verify_pinned_rejects_invalid_sha256_format(tmp_path: Path, bad_digest: str) -> None:
    """Scenario ID: AS-2 — Uppercase, short, or non-hex SHA-256 values fail."""
    cache_dir = tmp_path / "cache"
    rel_path = "literata/regular.ttf"
    _build_test_ttf(cache_dir / rel_path)

    manifest_path = _write_manifest(
        tmp_path / "upstream_manifest.json",
        [_make_pin_dict("literata-reg", rel_path, bad_digest)],
    )
    results = verify_pinned_sources(manifest_path, cache_dir)
    entry = _find_result(results, "literata-reg")
    assert entry["passed"] is False


def test_verify_pinned_sources_rejects_non_ofl_license_spdx(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — Non-OFL-1.1 license_spdx entries fail verification."""
    cache_dir = tmp_path / "cache"
    rel_path = "proprietary/regular.ttf"
    font_file = _build_test_ttf(cache_dir / rel_path)

    manifest_path = _write_manifest(
        tmp_path / "upstream_manifest.json",
        [
            _make_pin_dict(
                "prop-reg",
                rel_path,
                _sha256_hex(font_file),
                license_spdx="Proprietary",
            )
        ],
    )
    results = verify_pinned_sources(manifest_path, cache_dir)
    entry = _find_result(results, "prop-reg")
    assert entry["passed"] is False


def test_verify_pinned_sources_fails_on_missing_cached_file(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — Missing cached upstream file fails verification."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = _write_manifest(
        tmp_path / "upstream_manifest.json",
        [_make_pin_dict("missing-reg", "missing/regular.ttf", "0" * 64)],
    )
    results = verify_pinned_sources(manifest_path, cache_dir)

    entry = _find_result(results, "missing-reg")
    assert entry["passed"] is False


# ---------------------------------------------------------------------------
# Offline fail-closed adapter & root-shell CLI wiring contracts
# ---------------------------------------------------------------------------


def test_fetch_and_pin_sources_fails_closed_on_missing_cache(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — fetch_and_pin_sources fails closed without silent fallback."""
    recipe = read_recipe_file(DEFAULT_RECIPE_PATH)
    nonexistent_cache = tmp_path / "no_such_cache_dir"

    with pytest.raises(FileNotFoundError):
        fetch_and_pin_sources(recipe, nonexistent_cache)


def test_cli_fetch_audit_verify_only_exits_nonzero_on_missing_manifest(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — Root CLI returns non-zero when manifest is missing."""
    missing_manifest = tmp_path / "does_not_exist_manifest.json"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "fetch-audit",
            "--recipe",
            str(DEFAULT_RECIPE_PATH),
            "--manifest",
            str(missing_manifest),
            "--verify-only",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0


def test_cli_fetch_audit_verify_only_exits_nonzero_on_tampered_manifest(tmp_path: Path) -> None:
    """Scenario ID: AS-2 — Root CLI returns non-zero on SHA-256 mismatch."""
    cache_dir = tmp_path / "cache"
    rel_path = "atkinson/regular.ttf"
    _build_test_ttf(cache_dir / rel_path)
    bad_manifest = _write_manifest(
        tmp_path / "bad_manifest.json",
        [_make_pin_dict("atkinson-reg", rel_path, "f" * 64)],
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "fetch-audit",
            "--recipe",
            str(DEFAULT_RECIPE_PATH),
            "--manifest",
            str(bad_manifest),
            "--cache-dir",
            str(cache_dir),
            "--verify-only",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode != 0


def test_cli_main_fetch_audit_rejects_bad_and_missing_manifest(tmp_path: Path) -> None:
    """Scenario ID: AS-1, AS-2 — cli.main fetch-audit seam fails closed on bad manifest."""
    recipe = read_recipe_file(DEFAULT_RECIPE_PATH)
    missing_cache = tmp_path / "missing_cache"
    with pytest.raises(FileNotFoundError):
        fetch_and_pin_sources(recipe, missing_cache)

    cache_dir = tmp_path / "cache"
    rel_path = "atkinson/regular.ttf"
    font_file = _build_test_ttf(cache_dir / rel_path)
    bad_manifest = _write_manifest(
        tmp_path / "tampered.json",
        [_make_pin_dict("atkinson-reg", rel_path, "0" * 64)],
    )
    results = verify_pinned_sources(bad_manifest, cache_dir)
    assert _find_result(results, "atkinson-reg")["passed"] is False

    rc = inkcap.cli.main(
        [
            "fetch-audit",
            "--recipe",
            str(DEFAULT_RECIPE_PATH),
            "--manifest",
            str(bad_manifest),
            "--cache-dir",
            str(cache_dir),
            "--verify-only",
        ]
    )
    assert rc != 0
    assert font_file.exists()
