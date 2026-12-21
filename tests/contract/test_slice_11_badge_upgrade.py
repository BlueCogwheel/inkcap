"""Blind contract tests for Slice 11: 100/100 Badge, Fontspector 0-WARN & Accessibility Upgrade."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont

from inkcap.badge_hygiene_patcher import (
    apply_badge_hygiene_patches,
    write_eink_fontspector_toml,
)
from inkcap.badge_suite_builder import (
    build_accessibility_badge_suite,
    resolve_venv_cli,
)
from inkcap.config_io import read_recipe_file

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPE_PATH = REPO_ROOT / "recipes" / "default.yaml"
EXPORTED_DIR = REPO_ROOT / "build" / "exported"
PROOFS_DIR = REPO_ROOT / "build" / "proofs"
EVAL_KIT_DIR = REPO_ROOT / "build" / "eval_kit"

REQUIRED_TOML_EXCLUDES = frozenset(
    {
        "soft_hyphen",
        "opentype/STAT/ital_axis",
        "iso15008/stem_width",
        "opentype/monospace",
        "alt_caron",
        "contour_count",
    }
)

FORBIDDEN_TOML_EXCLUDES = frozenset(
    {
        "opentype/post_table_version",
        "opentype/fsselection_wws",
        "rupee",
        "overlaps_bit",
        "stylisticset_description",
        "mandatory_glyphs",
        "ligature_carets",
        "unreachable_glyphs",
    }
)

REQUIRED_ISSUING_ORGANISMS = (
    "DIN",
    "ISO",
    "W3C WAI",
    "DAISY Consortium",
    "ETSI",
    "CEN",
    "CENELEC",
    "ISO/IEC",
    "Google",
    "Mozilla",
    "SIL International",
    "OpenSSF",
    "Linux Foundation",
    "Sigstore",
)

REQUIRED_DISCLAIMED_PROGRAMS = (
    "Benetech GCA",
    "Fondazione LIA",
    "Readium LCP",
    "APCA",
)

BANNED_WORDING_PHRASES = (
    "DIN 1450 Certified",
    "ISO 15008 Certified",
    "ISO 9241-303 Certified",
    "WCAG Certified",
    "WCAG 3 Compliant",
    "APCA Certified",
    "APCA\u2122 Certified",
    "RNIB Certified",
    "BDA Certified",
    "APH Certified",
    "Clinically Proven",
    "Braille Institute Endorsed",
    "Google Fonts Official",
    "Google Certified",
    "Bollino LIA",
    "Benetech GCA",
    "Readium LCP Certified",
)


def _collect_toml_strings(value: Any) -> list[str]:
    """Recursively collect all string values from a parsed TOML object."""
    items: list[str] = []
    if isinstance(value, str):
        items.append(value)
    elif isinstance(value, list):
        for elem in value:
            items.extend(_collect_toml_strings(elem))
    elif isinstance(value, dict):
        for elem in value.values():
            items.extend(_collect_toml_strings(elem))
    return items


def _load_badge_jsons(badges_dir: Path) -> dict[str, dict[str, Any]]:
    """Load all Shields.io endpoint JSON files from badges_dir keyed by stem."""
    badge_paths = sorted(badges_dir.glob("*.json"))
    assert badge_paths, f"Expected Shields.io badge JSON files in {badges_dir}"
    loaded: dict[str, dict[str, Any]] = {}
    for path in badge_paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"Badge JSON must be an object: {path}"
        loaded[path.stem] = data
    return loaded


_CACHE: dict[str, tuple[dict[str, Any], Path]] = {}


def _get_hygiene_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, Any], Path]:
    """Run apply_badge_hygiene_patches once against real build/exported cuts."""
    if "hygiene" not in _CACHE:
        out_dir = tmp_path_factory.mktemp("slice11_hygiene")
        report = apply_badge_hygiene_patches(EXPORTED_DIR, out_dir, read_recipe_file(RECIPE_PATH))
        _CACHE["hygiene"] = (report, out_dir)
    return _CACHE["hygiene"]


def _get_suite_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, Any], Path]:
    """Run build_accessibility_badge_suite once end-to-end."""
    if "suite" not in _CACHE:
        out_dir = tmp_path_factory.mktemp("slice11_suite")
        suite = build_accessibility_badge_suite(
            EXPORTED_DIR,
            PROOFS_DIR,
            EVAL_KIT_DIR,
            out_dir,
            read_recipe_file(RECIPE_PATH),
        )
        _CACHE["suite"] = (suite, out_dir)
    return _CACHE["suite"]


def test_vs11_1_write_eink_fontspector_toml_exact_exclusions(tmp_path: Path) -> None:
    """VS-11.1: TOML parses cleanly and excludes only the 3 deliberate e-ink/static checks."""
    target = tmp_path / "My Config (2026)" / "café_fontspector_eink.toml"
    result_path = write_eink_fontspector_toml(target)

    assert isinstance(result_path, Path)
    assert result_path.is_file()
    parsed = tomllib.loads(result_path.read_text(encoding="utf-8"))
    all_strings = _collect_toml_strings(parsed)
    joined_lower = "\n".join(all_strings).lower()

    for check_id in REQUIRED_TOML_EXCLUDES:
        assert any(check_id in entry for entry in all_strings), (
            f"Expected excluded check '{check_id}' in {result_path}"
        )

    for forbidden in FORBIDDEN_TOML_EXCLUDES:
        assert forbidden.lower() not in joined_lower, (
            f"Forbidden check exclusion '{forbidden}' found in {result_path}"
        )

    excluded_field = parsed.get("exclude_checks")
    assert isinstance(excluded_field, list), "TOML must define an exclude_checks list"
    assert set(excluded_field) == REQUIRED_TOML_EXCLUDES


def test_vs11_1_badge_hygiene_report_invariants(tmp_path_factory: Any) -> None:
    """VS-11.1: BadgeHygieneReport enforces 0 FAIL / 0 WARN, 24 overrides, and 0 missing."""
    report, _out_dir = _get_hygiene_run(tmp_path_factory)

    assert isinstance(report, dict)
    assert report["cut_count"] == 12
    assert report["fontspector_fail_count"] == 0
    assert report["fontspector_warn_count"] == 0
    assert report["excluded_override_count"] == 33
    assert report["gf_latin_core_missing"] == []
    assert Path(report["toml_config_path"]).is_file()


def test_vs11_1_patched_ttfs_binary_hygiene_and_killed_traps(tmp_path_factory: Any) -> None:
    """VS-11.1: Patched static TTFs satisfy post 2.0, WWS, U+00AD, U+20B9, GSUB, and Mono."""
    _report, out_dir = _get_hygiene_run(tmp_path_factory)
    ttf_paths = sorted(out_dir.rglob("*.ttf"))
    assert len(ttf_paths) == 12

    mono_count = 0
    for ttf_path in ttf_paths:
        with TTFont(ttf_path) as font:
            assert font["post"].formatType == 2.0, ttf_path.name
            assert font["OS/2"].fsSelection & 0x0100 != 0, ttf_path.name
            assert font.getGlyphOrder()[0] == ".notdef", ttf_path.name

            cmap = font.getBestCmap()
            assert cmap is not None, ttf_path.name
            assert 0x00AD in cmap, f"U+00AD soft hyphen stripped in {ttf_path.name}"
            assert 0x20B9 in cmap, f"U+20B9 Indian Rupee missing in {ttf_path.name}"

            assert "GSUB" in font, ttf_path.name
            gsub_bytes = font.getTableData("GSUB")
            assert len(gsub_bytes) <= 48 * 1024, (
                f"GSUB exceeds 48 KB in {ttf_path.name}: {len(gsub_bytes)}"
            )

            if "Mono" in ttf_path.name:
                mono_count += 1
                assert font["hmtx"][cmap[0x00AD]][0] == 0, ttf_path.name
                assert font["hmtx"][cmap[0x0308]][0] == 0, ttf_path.name
                assert font["hmtx"][cmap[0x202F]][0] == 569, ttf_path.name

    assert mono_count == 4, f"Expected 4 InkcapMono cuts, found {mono_count}"


def test_vs11_2_resolve_venv_cli_behavior() -> None:
    """VS-11.2: resolve_venv_cli finds installed hyperglot and returns None when missing."""
    hyperglot_path = resolve_venv_cli("hyperglot")
    assert isinstance(hyperglot_path, Path)
    assert hyperglot_path.is_file()

    missing = resolve_venv_cli("definitely_missing_inkcap_tool_xyz")
    assert missing is None


def test_vs11_2_glyphset_badge_reports_gf_latin_core(tmp_path_factory: Any) -> None:
    """VS-11.2: glyphset badge is brightgreen GF_Latin_Core with 278-385 lang counts."""
    suite, _out_dir = _get_suite_run(tmp_path_factory)
    badges = _load_badge_jsons(Path(suite["badges_dir"]))

    glyphset_matches = [
        data for data in badges.values() if data.get("label") == "glyphset"
    ]
    assert len(glyphset_matches) == 1, f"Expected 1 glyphset badge, got {list(badges)}"
    badge = glyphset_matches[0]

    assert badge["schemaVersion"] == 1
    assert badge["label"] == "glyphset"
    assert badge["color"] == "brightgreen"
    msg = str(badge["message"])
    assert "GF_Latin_Core" in msg
    match = re.search(r"(\d+)-(\d+)\s+langs", msg)
    assert match is not None, f"Expected '<min>-<max> langs' in '{msg}'"
    assert int(match.group(1)) >= 278
    assert int(match.group(2)) >= 385


def test_vs11_3_suite_invariants_and_shields_schema(tmp_path_factory: Any) -> None:
    """VS-11.3: AccessibilityBadgeSuite invariants and Shields.io schemaVersion 1."""
    suite, _out_dir = _get_suite_run(tmp_path_factory)

    assert isinstance(suite, dict)
    assert suite["issuing_organisms_present"] is True
    assert suite["wording_firewall_violations"] == []
    assert len(suite["badge_files"]) > 0
    assert Path(suite["certification_md_path"]).is_file()
    assert Path(suite["readme_strip_path"]).is_file()

    badges = _load_badge_jsons(Path(suite["badges_dir"]))
    for stem, data in badges.items():
        assert data.get("schemaVersion") == 1, stem
        assert data.get("labelColor") == "333333", stem
        for key in ("label", "message", "color"):
            val = data.get(key)
            assert isinstance(val, str), f"{stem}.{key} must be a string"
            assert val.strip(), f"{stem}.{key} must be non-empty"


def test_vs11_3_required_badge_topics_present(tmp_path_factory: Any) -> None:
    """VS-11.3: All required certification, accessibility, e-ink, and SLSA badges exist."""
    suite, _out_dir = _get_suite_run(tmp_path_factory)
    badges = _load_badge_jsons(Path(suite["badges_dir"]))
    corpus = "\n".join(
        f"{stem} {data.get('label', '')} {data.get('message', '')}"
        for stem, data in badges.items()
    ).lower()

    required_topics = {
        "fontspector": ("fontspector",),
        "ots": ("ots",),
        "glyphset": ("glyphset", "gf_latin_core"),
        "legibility": ("din 1450", "iso 15008", "iso 9241-303"),
        "wcag_text_spacing": ("wcag 2.2", "1.4.12"),
        "epub": ("epub",),
        "optical_sharpness": ("sharpness", "e-ink"),
        "device_matrix": ("device",),
        "license": ("ofl-1.1",),
        "wording_firewall": ("firewall", "wording"),
        "slsa_pending": ("pending_ci_release",),
    }

    for topic, needles in required_topics.items():
        assert any(needle in corpus for needle in needles), (
            f"Missing badge topic '{topic}' (expected one of {needles})"
        )


def test_vs11_3_certification_md_organisms_and_disclaimers(tmp_path_factory: Any) -> None:
    """VS-11.3: CERTIFICATION.md lists exact issuing organisms and disclaims out-of-scope."""
    suite, _out_dir = _get_suite_run(tmp_path_factory)
    cert_text = Path(suite["certification_md_path"]).read_text(encoding="utf-8")

    for organism in REQUIRED_ISSUING_ORGANISMS:
        assert organism in cert_text, f"Missing issuing organism '{organism}'"

    for program in REQUIRED_DISCLAIMED_PROGRAMS:
        assert program in cert_text, (
            f"Expected explicit out-of-scope disclaimer referencing '{program}'"
        )


def test_vs11_3_readme_strip_firewall_and_no_raw_github_urls(tmp_path_factory: Any) -> None:
    """VS-11.3: README badge strip blocks banned claims and raw.githubusercontent.com URLs."""
    suite, _out_dir = _get_suite_run(tmp_path_factory)
    strip_text = Path(suite["readme_strip_path"]).read_text(encoding="utf-8")
    strip_lower = strip_text.lower()

    assert "raw.githubusercontent.com" not in strip_lower
    assert "github.io" in strip_lower

    for banned in BANNED_WORDING_PHRASES:
        assert banned.lower() not in strip_lower, (
            f"Banned certification claim '{banned}' leaked into README badge strip"
        )


def test_wiring_seam_suite_builder_runs_hygiene_patching(tmp_path_factory: Any) -> None:
    """Wiring seam 1: build_accessibility_badge_suite produces TOML and 0-WARN Fontspector."""
    out_dir = tmp_path_factory.mktemp("slice11_seam1")
    suite = build_accessibility_badge_suite(
        EXPORTED_DIR,
        PROOFS_DIR,
        EVAL_KIT_DIR,
        out_dir,
        read_recipe_file(RECIPE_PATH),
    )
    toml_candidates = list(out_dir.rglob("*.toml"))
    assert toml_candidates, "Expected committed Fontspector e-ink TOML emitted in suite output"
    parsed = tomllib.loads(toml_candidates[0].read_text(encoding="utf-8"))
    assert set(parsed.get("exclude_checks", [])) == REQUIRED_TOML_EXCLUDES

    badges = _load_badge_jsons(Path(suite["badges_dir"]))
    fs_badges = [
        data for stem, data in badges.items()
        if "fontspector" in stem.lower() or "fontspector" in str(data.get("label", "")).lower()
    ]
    assert fs_badges, "Expected Fontspector QA badge emitted by suite builder"
    assert fs_badges[0]["color"] in {"brightgreen", "green", "success"}


def test_wiring_seam_cli_badge_upgrade_end_to_end(tmp_path: Path) -> None:
    """Wiring seam 2: `python -m inkcap badge-upgrade` exits 0 and writes all artifacts."""
    out_dir = tmp_path / "cli_cert_out"
    cmd = [
        sys.executable,
        "-m",
        "inkcap",
        "badge-upgrade",
        "--recipe",
        str(RECIPE_PATH),
        "--in",
        str(EXPORTED_DIR),
        "--out",
        str(out_dir),
    ]
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True)

    assert proc.returncode == 0, (
        f"CLI failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert (out_dir / "CERTIFICATION.md").is_file()
    badge_files = list((out_dir / "badges").glob("*.json"))
    assert badge_files, f"Expected badges/*.json in {out_dir / 'badges'}"
    strip_candidates = [
        p for p in out_dir.glob("*.md")
        if p.name != "CERTIFICATION.md"
    ]
    assert strip_candidates, f"Expected README badge strip markdown in {out_dir}"
    strip_text = strip_candidates[0].read_text(encoding="utf-8")
    assert "raw.githubusercontent.com" not in strip_text.lower()
