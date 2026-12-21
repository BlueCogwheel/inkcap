"""Blind contract tests for Inkcap Slice 12: Isolated Multi-Device Release Packager & SLSA Signing.

Derived strictly from `.intent/intent.json` (AS-1, AS-4) and `.blueprint/slices/slice_12.json`
(VS-12.1, VS-12.2, VS-12.3).
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.otlLib.builder import buildStatTable
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._f_v_a_r import Axis

import inkcap.release_validator
from inkcap import cli
from inkcap.config_io import read_recipe_file
from inkcap.release_packager import build_release_bundle
from inkcap.release_validator import validate_release_isolation, verify_cpfont_header

RELEASE_FOLDERS = (
    "xteink_vector_ttf",
    "xteink_cpfont_v4",
    "carta_1300_static",
    "kaleido_3_heavy_static",
    "koreader_variable",
)
STATIC_FOLDERS = (
    "xteink_vector_ttf",
    "carta_1300_static",
    "kaleido_3_heavy_static",
)
FORBIDDEN_STATIC_TABLES = ("STAT", "fvar", "avar", "gvar", "HVAR", "MVAR", "VVAR")
FOUR_CUTS = (
    ("Regular", 400, 0x0040, 0),
    ("Bold", 700, 0x0020, 1),
    ("Italic", 400, 0x0001, 2),
    ("Bold Italic", 700, 0x0021, 3),
)
REQUIRED_MANIFEST_FIELDS = (
    "xteink_vector_dir",
    "xteink_cpfont_dir",
    "carta_1300_dir",
    "kaleido_3_dir",
    "koreader_variable_dir",
    "specimen_html_path",
    "eval_kit_dir",
    "checklist_path",
    "certification_report_path",
    "certification_md_path",
    "badges_dir",
    "slsa_workflow_path",
    "verified",
)
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SOURCE_DATE_EPOCH = 1700000000
SAFE_CERTIFICATION_MD = (
    "# Inkcap Self-Attestation\n\n"
    "This report is a self-attestation generated locally from automated checks.\n\n"
    "| Check | Issuing Organism |\n"
    "| --- | --- |\n"
    "| SLSA Provenance | OpenSSF / Linux Foundation |\n"
)


def _make_cpfont_header(
    magic: bytes = b"CPFONT\x00\x00",
    version: int = 4,
    flags: int = 1,
    style_count: int = 4,
) -> bytes:
    return struct.pack("<8sHHB19x", magic, version, flags, style_count)


def _write_ttf(
    path: Path,
    family_name: str,
    subfamily_name: str,
    weight_class: int = 400,
    fs_selection: int = 0x0040,
    mac_style: int = 0,
    include_fvar: bool = False,
    include_stat: bool = False,
    include_gvar: bool = False,
    rect_width: int = 400,
    extra_empty_tables: tuple[str, ...] = (),
) -> Path:
    """Build a minimal valid TrueType font with BMP cmap Format 4 (3, 1)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A", "a"])
    fb.setupCharacterMap({0x0020: "space", 0x0041: "A", 0x0061: "a"})

    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((50 + rect_width, 700))
    pen.lineTo((50 + rect_width, 0))
    pen.closePath()
    rect = pen.glyph()
    empty = TTGlyphPen(None).glyph()

    fb.setupGlyf({".notdef": rect, "space": empty, "A": rect, "a": rect})
    fb.setupHorizontalMetrics(
        {".notdef": (500, 50), "space": (250, 0), "A": (550, 50), "a": (500, 50)}
    )
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    ps_name = f"{family_name.replace(' ', '')}-{subfamily_name.replace(' ', '')}"
    fb.setupNameTable(
        {
            "familyName": family_name,
            "styleName": subfamily_name,
            "fullName": f"{family_name} {subfamily_name}",
            "psName": ps_name,
        }
    )
    fb.setupOS2(usWeightClass=weight_class, fsSelection=fs_selection | 0x0080)
    fb.setupPost()
    tt = fb.font
    tt["head"].macStyle = mac_style
    if "italic" in subfamily_name.lower():
        angle = 8.2 if "serif" in family_name.lower() else 12.0
        tt["post"].italicAngle = -angle
        tt["hhea"].caretSlopeRise = 1000
        tt["hhea"].caretSlopeRun = round(
            1000 * __import__("math").tan(__import__("math").radians(angle))
        )
    else:
        tt["post"].italicAngle = 0.0
        tt["hhea"].caretSlopeRise = 1
        tt["hhea"].caretSlopeRun = 0
    if not include_fvar:
        kern = newTable("kern")
        kern.version = 0
        subtable = __import__(
            "fontTools.ttLib.tables._k_e_r_n", fromlist=["KernTable_format_0"]
        ).KernTable_format_0()
        subtable.version = 0
        subtable.coverage = 1
        subtable.kernTable = {("A", "a"): -10}
        kern.kernTables = [subtable]
        tt["kern"] = kern

    if include_fvar:
        tt["name"].setName("Weight", 256, 3, 1, 0x409)
        fvar = newTable("fvar")
        axis = Axis()
        axis.axisTag = "wght"
        axis.minValue = 400.0
        axis.defaultValue = 400.0
        axis.maxValue = 700.0
        axis.axisNameID = 256
        fvar.axes = [axis]
        tt["fvar"] = fvar

    if include_stat:
        buildStatTable(
            tt,
            [
                {
                    "tag": "wght",
                    "name": "Weight",
                    "values": [
                        {"value": 400, "name": "Regular", "flags": 0x2},
                        {"value": 700, "name": "Bold"},
                    ],
                }
            ],
        )

    if include_gvar:
        gvar = newTable("gvar")
        gvar.version = 1
        gvar.reserved = 0
        gvar.variations = {}
        tt["gvar"] = gvar

    for tag in extra_empty_tables:
        tbl = newTable(tag)
        tbl.data = b"\x00" * 16
        tt[tag] = tbl

    tt.save(path)
    return path


def _populate_valid_release_tree(root: Path, family_name: str = "Inkcap Sans") -> Path:
    """Create a complete, valid isolated release layout with 5 folders and companion artifacts."""
    root.mkdir(parents=True, exist_ok=True)
    slug = family_name.replace(" ", "")

    profile_widths = {
        "xteink_vector_ttf": 400,
        "carta_1300_static": 360,
        "kaleido_3_heavy_static": 440,
    }
    for folder in STATIC_FOLDERS:
        fdir = root / folder
        for style, weight, fs_sel, mac_style in FOUR_CUTS:
            tag = style.replace(" ", "")
            _write_ttf(
                fdir / f"{slug}-{tag}.ttf",
                family_name=family_name,
                subfamily_name=style,
                weight_class=weight,
                fs_selection=fs_sel,
                mac_style=mac_style,
                rect_width=profile_widths[folder],
            )

    cp_dir = root / "xteink_cpfont_v4"
    cp_dir.mkdir(parents=True, exist_ok=True)
    for pt in (8, 10, 12, 14, 16, 18):
        (cp_dir / f"{slug}_{pt}.cpfont").write_bytes(_make_cpfont_header() + b"\x00" * 32)

    _write_ttf(
        root / "koreader_variable" / f"{slug}-VF.ttf",
        family_name=family_name,
        subfamily_name="Regular",
        include_fvar=True,
        include_stat=True,
        include_gvar=True,
    )

    (root / "OFL.txt").write_text("SIL OPEN FONT LICENSE Version 1.1\n", encoding="utf-8")
    (root / "CERTIFICATION.md").write_text(SAFE_CERTIFICATION_MD, encoding="utf-8")
    (root / "certification_report.json").write_text(
        json.dumps({"score": 100, "self_attestation": True}), encoding="utf-8"
    )
    (root / "README_BADGES.md").write_text("![CI](badges/ci_slsa.json)\n", encoding="utf-8")
    badges = root / "badges"
    badges.mkdir(parents=True, exist_ok=True)
    (badges / "ci_slsa.json").write_text(
        json.dumps({"schemaVersion": 1, "label": "slsa", "message": "pending_ci_release"}),
        encoding="utf-8",
    )
    (root / "specimen_vector.html").write_text(
        "<html><body>Specimen</body></html>\n", encoding="utf-8"
    )
    (root / "HARDWARE_EVAL_CHECKLIST.md").write_text(
        "# Hardware Eval Checklist\n\n"
        "- >= 60 min reading session\n"
        "- 2-bit ghosting check\n"
        "- /.fonts shadowing warning\n",
        encoding="utf-8",
    )
    eval_kit = root / "eval_kit"
    eval_kit.mkdir(parents=True, exist_ok=True)
    (eval_kit / "Sample-01.epub").write_bytes(b"EPUB1")
    (eval_kit / "Sample-02.epub").write_bytes(b"EPUB2")
    (eval_kit / "blind_key.json").write_text(
        json.dumps({"Sample-01": "A", "Sample-02": "B"}), encoding="utf-8"
    )
    return root


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_default_recipe() -> object:
    return read_recipe_file(Path("recipes/default.yaml"))


# --- VS-12.1: .cpfont v4 header validation ---


def test_cpfont_v4_header_accepts_exact_valid_bytes() -> None:
    """VS-12.1: Exact 32-byte CPFONT v4 header must validate True."""
    valid_hdr = _make_cpfont_header(magic=b"CPFONT\x00\x00", version=4, flags=1, style_count=4)
    assert len(valid_hdr) == 32
    assert verify_cpfont_header(valid_hdr) is True


@pytest.mark.parametrize(
    ("label", "bad_header"),
    [
        ("wrong_magic", _make_cpfont_header(magic=b"CPFONT\x00\x01")),
        ("ascii_garbage_magic", _make_cpfont_header(magic=b"WRONG!\x00\x00")),
        ("wrong_version_3", _make_cpfont_header(version=3)),
        ("wrong_version_5", _make_cpfont_header(version=5)),
        ("wrong_flags_0", _make_cpfont_header(flags=0)),
        ("wrong_flags_2", _make_cpfont_header(flags=2)),
        ("wrong_style_count_2", _make_cpfont_header(style_count=2)),
        ("wrong_style_count_5", _make_cpfont_header(style_count=5)),
        ("empty_bytes", b""),
        ("truncated_16_bytes", _make_cpfont_header()[:16]),
        ("short_31_bytes", _make_cpfont_header()[:31]),
        ("extra_trailing_byte_33", _make_cpfont_header() + b"\x00"),
    ],
)
def test_cpfont_v4_header_rejects_malformed_bytes(label: str, bad_header: bytes) -> None:
    """VS-12.1: Any deviation in magic, version, flags, style_count, or length returns False."""
    assert verify_cpfont_header(bad_header) is False, f"Expected False for case: {label}"


# --- AS-1 / AS-4 / VS-12.1: validate_release_isolation ---


def test_validate_release_isolation_accepts_valid_layout(tmp_path: Path) -> None:
    """Scenario ID: AS-1, AS-4 - Valid 5-folder isolated layout returns zero errors."""
    release_root = _populate_valid_release_tree(tmp_path / "Release Out (2026) cafe")
    errors = validate_release_isolation(release_root)
    assert errors == []


def test_isolation_rejects_cpfont_in_vector_folder(tmp_path: Path) -> None:
    """Scenario ID: AS-1 / VS-12.1 - .cpfont inside xteink_vector_ttf must fail isolation."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    (release_root / "xteink_vector_ttf" / "shadow.cpfont").write_bytes(_make_cpfont_header())
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any("cpfont" in e.lower() for e in errors)


def test_validate_release_isolation_rejects_ttf_inside_cpfont_folder(tmp_path: Path) -> None:
    """Scenario ID: AS-1 / VS-12.1 - .ttf inside xteink_cpfont_v4 must fail isolation."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    _write_ttf(
        release_root / "xteink_cpfont_v4" / "leak.ttf",
        family_name="Inkcap Sans",
        subfamily_name="Regular",
    )
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any("ttf" in e.lower() for e in errors)


def test_validate_release_isolation_rejects_more_than_four_static_cuts(tmp_path: Path) -> None:
    """Scenario ID: AS-1 / VS-12.1 - >4 static cuts per family violates Kobo/KOReader hygiene."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    _write_ttf(
        release_root / "carta_1300_static" / "InkcapSans-Medium.ttf",
        family_name="Inkcap Sans",
        subfamily_name="Medium",
        weight_class=500,
    )
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any("4" in e or "cut" in e.lower() or "style" in e.lower() for e in errors)


def test_validate_release_isolation_rejects_family_name_over_16_chars(tmp_path: Path) -> None:
    """Scenario ID: AS-4 / VS-12.1 - Family names > 16 codepoints truncate on 480px pickers."""
    long_name = "Inkcap Sans ExtraLong"  # 21 codepoints
    assert len(long_name) == 21
    release_root = _populate_valid_release_tree(tmp_path / "release", family_name=long_name)
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any("16" in e or "family" in e.lower() for e in errors)


@pytest.mark.parametrize("bad_table", ["STAT", "fvar"])
def test_isolation_rejects_vf_tables_in_static(tmp_path: Path, bad_table: str) -> None:
    """VS-12.2: Static release folders must not retain STAT or fvar tables."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    target = release_root / "kaleido_3_heavy_static" / "InkcapSans-Regular.ttf"
    _write_ttf(
        target,
        family_name="Inkcap Sans",
        subfamily_name="Regular",
        include_fvar=(bad_table == "fvar"),
        include_stat=(bad_table == "STAT"),
    )
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any(bad_table.lower() in e.lower() for e in errors)


@pytest.mark.parametrize(
    ("has_fvar", "has_stat", "tag"),
    [(False, True, "fvar"), (True, False, "STAT")],
)
def test_vf_fvar_stat(tmp_path: Path, has_fvar: bool, has_stat: bool, tag: str) -> None:
    """VS-12.2: koreader_variable must retain both fvar and STAT tables."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    vf_path = release_root / "koreader_variable" / "InkcapSans-VF.ttf"
    _write_ttf(
        vf_path,
        family_name="Inkcap Sans",
        subfamily_name="Regular",
        include_fvar=has_fvar,
        include_stat=has_stat,
    )
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any(tag.lower() in e.lower() for e in errors)


@pytest.mark.parametrize(
    "missing_rel",
    [
        "OFL.txt",
        "CERTIFICATION.md",
        "specimen_vector.html",
        "HARDWARE_EVAL_CHECKLIST.md",
    ],
)
def test_isolation_rejects_missing_artifact(tmp_path: Path, missing_rel: str) -> None:
    """VS-12.1 / VS-12.3: Missing OFL.txt or required bundled artifacts must be reported."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    (release_root / missing_rel).unlink()
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any(Path(missing_rel).name.lower() in e.lower() for e in errors)


@pytest.mark.parametrize(
    "banned_claim",
    [
        "DIN 1450 Certified",
        "WCAG Certified",
        "Clinically Proven",
        "Google Fonts Official",
    ],
)
def test_isolation_rejects_banned_claim(tmp_path: Path, banned_claim: str) -> None:
    """VS-12.3: Legal wording firewall must reject prohibited claims in CERTIFICATION.md."""
    release_root = _populate_valid_release_tree(tmp_path / "release")
    (release_root / "CERTIFICATION.md").write_text(
        SAFE_CERTIFICATION_MD + f"\nProudly {banned_claim}!\n",
        encoding="utf-8",
    )
    errors = validate_release_isolation(release_root)
    assert len(errors) > 0
    assert any(banned_claim.lower() in e.lower() for e in errors)


# --- VS-12.2 / VS-12.3: build_release_bundle seam & determinism ---


def test_bundle_manifest_and_hygiene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Seam 1 (VS-12.1, VS-12.2, VS-12.3): Bundle exports 5 folders, artifacts, and SLSA."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(SOURCE_DATE_EPOCH))
    exported_dir = _populate_valid_release_tree(tmp_path / "exported")
    release_root = tmp_path / "dist" / "inkcap-release"
    recipe = _load_default_recipe()

    manifest = build_release_bundle(exported_dir, release_root, recipe, strict_cpfont_p03=False)

    assert isinstance(manifest, dict)
    for field in REQUIRED_MANIFEST_FIELDS:
        assert field in manifest, f"Missing manifest field: {field}"
    assert manifest["verified"] is True
    assert manifest["xteink_vector_dir"] != manifest["xteink_cpfont_dir"]

    for folder in RELEASE_FOLDERS:
        assert (release_root / folder).is_dir(), f"Missing isolated folder: {folder}"

    assert list((release_root / "xteink_vector_ttf").rglob("*.cpfont")) == []
    assert list((release_root / "xteink_cpfont_v4").rglob("*.ttf")) == []

    for folder in STATIC_FOLDERS:
        for ttf_path in (release_root / folder).rglob("*.ttf"):
            with TTFont(ttf_path) as tt:
                for forbidden in FORBIDDEN_STATIC_TABLES:
                    assert forbidden not in tt, f"{forbidden} leaked into static font {ttf_path}"
                cmap_subtables = [(t.platformID, t.platEncID, t.format) for t in tt["cmap"].tables]
                assert (3, 1, 4) in cmap_subtables, f"Missing BMP cmap Format 4 in {ttf_path}"

    vf_files = list((release_root / "koreader_variable").rglob("*.ttf"))
    assert len(vf_files) >= 1
    for vf_path in vf_files:
        with TTFont(vf_path) as tt:
            assert "fvar" in tt
            assert "STAT" in tt

    assert (release_root / "OFL.txt").is_file()
    assert (release_root / "CERTIFICATION.md").is_file()
    assert (release_root / "certification_report.json").is_file()
    assert (release_root / "README_BADGES.md").is_file()
    assert list((release_root / "badges").glob("*.json")) != []
    assert (release_root / "specimen_vector.html").is_file()
    assert (release_root / "HARDWARE_EVAL_CHECKLIST.md").is_file()
    eval_kit = Path(manifest["eval_kit_dir"])
    assert (eval_kit / "Sample-01.epub").is_file()
    assert (eval_kit / "Sample-02.epub").is_file()
    assert (eval_kit / "blind_key.json").is_file()

    workflow_path = Path(manifest["slsa_workflow_path"])
    assert workflow_path.is_file()
    workflow_text = workflow_path.read_text(encoding="utf-8")
    assert "actions/attest-build-provenance@v2" in workflow_text

    sha_files = list(release_root.glob("*SHA256*")) + list(release_root.glob("*.sha256"))
    assert len(sha_files) >= 1
    digest_lines = [
        line.strip()
        for sf in sha_files
        for line in sf.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(digest_lines) >= 1
    for line in digest_lines:
        token = line.split()[0]
        assert SHA256_HEX_RE.fullmatch(token), f"Invalid lowercase 64-hex SHA-256: {token}"


def test_bundle_zip_sha256_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """VS-12.2: Two runs under identical SOURCE_DATE_EPOCH produce byte-identical ZIPs."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(SOURCE_DATE_EPOCH))
    exported_dir = _populate_valid_release_tree(tmp_path / "exported")
    recipe = _load_default_recipe()
    expected_dt = datetime.fromtimestamp(SOURCE_DATE_EPOCH, tz=UTC).timetuple()[:6]

    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"
    build_release_bundle(exported_dir, out_a, recipe, strict_cpfont_p03=False)
    build_release_bundle(exported_dir, out_b, recipe, strict_cpfont_p03=False)

    zips_a = sorted(out_a.rglob("*.zip"))
    zips_b = sorted(out_b.rglob("*.zip"))
    assert len(zips_a) >= 1
    assert [p.relative_to(out_a) for p in zips_a] == [p.relative_to(out_b) for p in zips_b]

    for za, zb in zip(zips_a, zips_b, strict=True):
        assert _sha256_file(za) == _sha256_file(zb), f"Non-deterministic ZIP: {za.name}"
        with zipfile.ZipFile(za, "r") as zf:
            names = zf.namelist()
            assert names == sorted(names), f"ZIP entries not POSIX/C sorted in {za.name}"
            for info in zf.infolist():
                assert info.date_time == expected_dt, f"Bad mtime for {info.filename}"
                assert info.extra == b"", f"Unexpected extra field on {info.filename}"


# --- Seam 2: Real CLI integration (subprocess, no mocking) ---


def test_cli_package_release_succeeds_on_valid_input(tmp_path: Path) -> None:
    """Seam 2: Real CLI `package-release` exits 0 and emits 5 isolated release folders."""
    exported_dir = _populate_valid_release_tree(tmp_path / "exported")
    out_dir = tmp_path / "dist" / "inkcap-release"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "package-release",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(exported_dir),
            "--out",
            str(out_dir),
            "--skip-cpfont-p03",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
    for folder in RELEASE_FOLDERS:
        assert (out_dir / folder).is_dir()
    assert validate_release_isolation(out_dir) == []


def test_cli_main_package_release_seam(tmp_path: Path) -> None:
    """Seam 2: In-process `inkcap.cli.main` routes `package-release` to `build_release_bundle`."""
    exported_dir = _populate_valid_release_tree(tmp_path / "exported")
    out_dir = tmp_path / "dist" / "inprocess-release"
    exit_code = cli.main(
        [
            "package-release",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(exported_dir),
            "--out",
            str(out_dir),
            "--skip-cpfont-p03",
        ]
    )
    assert exit_code == 0
    assert inkcap.release_validator.validate_release_isolation(out_dir) == []


def test_cli_package_release_fails_nonzero_on_missing_input(tmp_path: Path) -> None:
    """Seam 2 / proof_expect_nonzero: Missing --in directory exits non-zero cleanly."""
    missing_dir = tmp_path / "does_not_exist"
    out_dir = tmp_path / "dist" / "should_fail"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "package-release",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(missing_dir),
            "--out",
            str(out_dir),
            "--skip-cpfont-p03",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    combined = (proc.stdout + proc.stderr).lower()
    assert "invalid choice" not in combined
    assert any(tok in combined for tok in ("missing", "not found", "does not exist"))


def test_cli_package_release_fails_nonzero_on_isolation_violation(tmp_path: Path) -> None:
    """Seam 2: Co-located .cpfont + .ttf in exported input must halt CLI with non-zero exit."""
    exported_dir = _populate_valid_release_tree(tmp_path / "exported")
    (exported_dir / "xteink_vector_ttf" / "bad.cpfont").write_bytes(_make_cpfont_header())
    out_dir = tmp_path / "dist" / "should_fail_isolation"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkcap",
            "package-release",
            "--recipe",
            "recipes/default.yaml",
            "--in",
            str(exported_dir),
            "--out",
            str(out_dir),
            "--skip-cpfont-p03",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    combined = (proc.stdout + proc.stderr).lower()
    assert "invalid choice" not in combined
    assert any(tok in combined for tok in ("cpfont", "isolation", "co-locat"))
