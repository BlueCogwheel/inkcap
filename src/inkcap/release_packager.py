"""Isolated 5-folder multi-device release packager with deterministic ZIP and SLSA workflow."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

from inkcap import cpfont_qc, proof_harness, release_validator, variant_profiles
from inkcap.config_io import write_json_report
from inkcap.recipe import BuildRecipe

DEFAULT_SOURCE_DATE_EPOCH = 1700000000
ZIP_FILENAME = "inkcap-release.zip"
SHA256_FILENAME = "SHA256SUMS.txt"
MANIFEST_FILENAME = "release_manifest.json"
SLSA_WORKFLOW_REL = Path(".github/workflows/release.yml")

SLSA_RELEASE_WORKFLOW_YAML = """name: Inkcap Deterministic Release & SLSA Provenance

on:
  push:
    tags:
      - "v*"
  workflow_dispatch:

permissions:
  contents: write
  id-token: write
  attestations: write
  pages: write

env:
  SOURCE_DATE_EPOCH: "1700000000"

jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Install Inkcap
        run: pip install -e .

      - name: Build deterministic release bundle (Run 1)
        run: |
          python -m inkcap package-release \\
            --recipe recipes/default.yaml \\
            --in build/exported \\
            --out dist/inkcap-release

      - name: Build deterministic release bundle (Run 2 - SHA-256 parity check)
        run: |
          python -m inkcap package-release \\
            --recipe recipes/default.yaml \\
            --in build/exported \\
            --out dist/inkcap-release-verify
          sha256sum dist/inkcap-release/inkcap-release.zip \\
            dist/inkcap-release-verify/inkcap-release.zip
          cmp dist/inkcap-release/inkcap-release.zip \\
            dist/inkcap-release-verify/inkcap-release.zip

      - name: Attest build provenance (OpenSSF / Linux Foundation SLSA)
        uses: actions/attest-build-provenance@v2
        with:
          subject-path: |
            dist/inkcap-release/inkcap-release.zip
            dist/inkcap-release/SHA256SUMS.txt

      - name: Upload release assets
        if: startsWith(github.ref, 'refs/tags/')
        uses: softprops/action-gh-release@v2
        with:
          files: |
            dist/inkcap-release/inkcap-release.zip
            dist/inkcap-release/SHA256SUMS.txt
            dist/inkcap-release/CERTIFICATION.md
            dist/inkcap-release/release_manifest.json

      - name: Publish Shields.io badge JSONs to gh-pages [skip ci]
        if: startsWith(github.ref, 'refs/tags/')
        uses: peaceiris/actions-gh-pages@v4
        with:
          github_token: ${{ secrets.GITHUB_TOKEN }}
          publish_branch: gh-pages
          publish_dir: dist/inkcap-release/badges
          destination_dir: badges
          commit_message: "chore: update certification badges [skip ci]"
"""


def _resolve_source_date_epoch() -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw:
        return DEFAULT_SOURCE_DATE_EPOCH
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid SOURCE_DATE_EPOCH value: {raw!r}") from exc


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_if_different(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() == dst.resolve():
        return
    shutil.copy2(src, dst)


def _strip_static_vf_tables(ttf_path: Path) -> None:
    with TTFont(ttf_path, recalcTimestamp=False) as tt:
        removed = [tag for tag in release_validator.FORBIDDEN_STATIC_TABLES if tag in tt]
        if not removed:
            return
        for tag in removed:
            del tt[tag]
        tt.save(ttf_path)


def _has_real_vf_tables(ttf_path: Path) -> bool:
    with TTFont(ttf_path, recalcTimestamp=False) as tt:
        return "fvar" in tt and "STAT" in tt and "gvar" in tt


def _precheck_input_colocation(exported_dir: Path) -> None:
    vec_in = exported_dir / "xteink_vector_ttf"
    if vec_in.is_dir() and list(vec_in.rglob("*.cpfont")):
        raise ValueError(
            "Release isolation violation: xteink_vector_ttf contains .cpfont files."
        )
    cp_in = exported_dir / "xteink_cpfont_v4"
    if cp_in.is_dir() and list(cp_in.rglob("*.ttf")):
        raise ValueError(
            "Release isolation violation: xteink_cpfont_v4 contains .ttf files."
        )
    for directory in sorted(p for p in exported_dir.rglob("*") if p.is_dir()):
        has_cp = any(f.suffix.lower() == ".cpfont" for f in directory.iterdir() if f.is_file())
        has_ttf = any(f.suffix.lower() == ".ttf" for f in directory.iterdir() if f.is_file())
        if has_cp and has_ttf:
            rel = directory.relative_to(exported_dir).as_posix()
            raise ValueError(
                f"Release isolation violation: '{rel}' co-locates .cpfont and .ttf files."
            )


def _find_static_source_ttfs(exported_dir: Path, folder_name: str) -> list[Path]:
    direct = exported_dir / folder_name
    if direct.is_dir():
        ttfs = sorted(direct.rglob("*.ttf"))
        if ttfs:
            return ttfs

    # Fallback: prefer patched Slice 11 fonts if present under build/certification
    repo_root = Path.cwd()
    patched = repo_root / "build" / "certification" / "patched_fonts"
    if patched.is_dir():
        patched_ttfs = sorted(
            p for p in patched.rglob("*.ttf") if p.parent.name in {"sans", "serif", "mono"}
        )
        if patched_ttfs:
            return patched_ttfs

    return sorted(
        p
        for p in exported_dir.rglob("*.ttf")
        if "koreader_variable" not in p.parts and "xteink_cpfont" not in p.parts
    )


def _populate_device_folders(
    exported_dir: Path,
    release_root: Path,
    recipe: BuildRecipe | None = None,
) -> str:
    same_root = exported_dir.resolve() == release_root.resolve()
    for folder in release_validator.RELEASE_FOLDERS:
        target = release_root / folder
        if target.is_dir() and not same_root:
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)

    for folder in release_validator.STATIC_FOLDERS:
        dst_dir = release_root / folder
        direct = exported_dir / folder
        if direct.is_dir() and list(direct.rglob("*.ttf")):
            src_ttfs = sorted(direct.rglob("*.ttf"))
            for src in src_ttfs:
                dst = dst_dir / src.name
                _copy_if_different(src, dst)
                _strip_static_vf_tables(dst)
        else:
            # Generate genuinely distinct, patched optical-weight static cuts from real VF masters
            variant_profiles.build_static_optical_profile_dir(folder, dst_dir, recipe=recipe)

    cp_src_dir = exported_dir / "xteink_cpfont_v4"
    if not cp_src_dir.is_dir():
        cp_src_dir = exported_dir / "xteink_cpfont"
    cp_files = sorted(cp_src_dir.rglob("*.cpfont")) if cp_src_dir.is_dir() else []
    if not cp_files:
        raise FileNotFoundError(f"No .cpfont v4 files found in {exported_dir}")
    cp_dst_dir = release_root / "xteink_cpfont_v4"
    for src in cp_files:
        header = src.read_bytes()[:32]
        if not release_validator.verify_cpfont_header(header):
            raise ValueError(f"Invalid .cpfont v4 header in {src}")
        _copy_if_different(src, cp_dst_dir / src.name)

    vf_dst_dir = release_root / "koreader_variable"
    vf_src_dir = exported_dir / "koreader_variable"
    vf_sources: list[Path] = []
    vf_mode = "copied"
    if vf_src_dir.is_dir():
        vf_sources = sorted(vf_src_dir.rglob("*.ttf"))
    if not vf_sources:
        vf_sources = [p for p in sorted(exported_dir.rglob("*.ttf")) if _has_real_vf_tables(p)]
    if vf_sources:
        for src in vf_sources:
            _copy_if_different(src, vf_dst_dir / src.name)
    else:
        vf_mode = "pinned_ofl_variable_masters"
        variant_profiles.prepare_koreader_variable_fonts(vf_dst_dir)
    return vf_mode


def _resolve_companion_file(
    filename: str,
    exported_dir: Path,
    fallbacks: tuple[Path, ...],
) -> Path | None:
    direct = exported_dir / filename
    if direct.is_file():
        return direct
    for fb in fallbacks:
        candidate = fb / filename
        if candidate.is_file():
            return candidate
    return None


def _bundle_companion_artifacts(exported_dir: Path, release_root: Path) -> None:
    repo_root = Path.cwd()
    cert_fallback = repo_root / "build" / "certification"
    eval_fallback = repo_root / "build" / "eval_kit"
    ofl_fallbacks = (
        repo_root,
        repo_root / "cache" / "upstream" / "atkinson-hyperlegible-next",
    )

    ofl_src = _resolve_companion_file("OFL.txt", exported_dir, ofl_fallbacks)
    if ofl_src is not None:
        _copy_if_different(ofl_src, release_root / "OFL.txt")

    for name in ("CERTIFICATION.md", "certification_report.json", "README_BADGES.md"):
        src = _resolve_companion_file(name, exported_dir, (cert_fallback,))
        if src is not None:
            _copy_if_different(src, release_root / name)

    badges_src = exported_dir / "badges"
    if not badges_src.is_dir():
        badges_src = cert_fallback / "badges"
    if badges_src.is_dir():
        badges_dst = release_root / "badges"
        badges_dst.mkdir(parents=True, exist_ok=True)
        for badge_file in sorted(badges_src.glob("*.json")):
            _copy_if_different(badge_file, badges_dst / badge_file.name)

    for name in ("specimen_vector.html", "HARDWARE_EVAL_CHECKLIST.md"):
        src = _resolve_companion_file(name, exported_dir, (eval_fallback,))
        if src is not None:
            _copy_if_different(src, release_root / name)

    eval_dst = release_root / "eval_kit"
    eval_dst.mkdir(parents=True, exist_ok=True)
    eval_src = exported_dir / "eval_kit"
    if not eval_src.is_dir():
        eval_src = eval_fallback
    for epub_name in ("Sample-01.epub", "Sample-02.epub", "blind_key.json", "eval_kit_report.json"):
        src = eval_src / epub_name
        if src.is_file():
            _copy_if_different(src, eval_dst / epub_name)

    live_qa_src = exported_dir / "live_qa"
    if not live_qa_src.is_dir():
        live_qa_src = repo_root / "build" / "live_qa"
    if live_qa_src.is_dir():
        live_qa_dst = release_root / "live_qa"
        live_qa_dst.mkdir(parents=True, exist_ok=True)
        for qa_name in ("profile_qa_report.json", "multiprofile_comparison_3x_nearest.png"):
            qa_file = live_qa_src / qa_name
            if qa_file.is_file():
                _copy_if_different(qa_file, live_qa_dst / qa_name)


def _write_slsa_workflow(release_root: Path) -> Path:
    wf_path = release_root / SLSA_WORKFLOW_REL
    wf_path.parent.mkdir(parents=True, exist_ok=True)
    wf_path.write_text(SLSA_RELEASE_WORKFLOW_YAML, encoding="utf-8", newline="\n")
    return wf_path


def _upgrade_ci_slsa_badge(
    release_root: Path,
    source_date_epoch: int,
    zip_sha256: str | None = None,
) -> None:
    badge_path = release_root / "badges" / "ci_slsa.json"
    if not badge_path.is_file():
        return
    in_ci = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    if zip_sha256 is None:
        payload: dict[str, Any] = {
            "schemaVersion": 1,
            "label": "slsa provenance",
            "message": "workflow_ready_pre_hash",
            "color": "yellow",
            "labelColor": "333333",
            "sourceDateEpoch": source_date_epoch,
            "attestationAction": "actions/attest-build-provenance@v2",
        }
    else:
        payload = {
            "schemaVersion": 1,
            "label": "slsa provenance",
            "message": "verified_ci_slsa" if in_ci else "sha256_verified_workflow_ready",
            "color": "brightgreen" if in_ci else "yellow",
            "labelColor": "333333",
            "sourceDateEpoch": source_date_epoch,
            "releaseZipSha256": zip_sha256,
            "attestationAction": "actions/attest-build-provenance@v2",
        }
    badge_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_deterministic_zip(release_root: Path, out_zip: Path, epoch: int) -> None:
    utc_dt = datetime.fromtimestamp(epoch, tz=UTC).timetuple()[:6]
    files = sorted(
        (
            p
            for p in release_root.rglob("*")
            if p.is_file()
            and p.suffix.lower() != ".zip"
            and p.name not in {SHA256_FILENAME, MANIFEST_FILENAME}
        ),
        key=lambda p: p.relative_to(release_root).as_posix(),
    )
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            arcname = file_path.relative_to(release_root).as_posix()
            info = zipfile.ZipInfo(filename=arcname, date_time=utc_dt)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.extra = b""
            zf.writestr(info, file_path.read_bytes())


def _write_sha256sums(release_root: Path) -> Path:
    entries = sorted(
        (
            p
            for p in release_root.rglob("*")
            if p.is_file() and p.name != SHA256_FILENAME
        ),
        key=lambda p: p.relative_to(release_root).as_posix(),
    )
    lines = [
        f"{_sha256_file(p)}  {p.relative_to(release_root).as_posix()}"
        for p in entries
    ]
    out_path = release_root / SHA256_FILENAME
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out_path


def build_release_bundle(
    exported_dir: Path,
    release_root: Path,
    recipe: BuildRecipe,
    *,
    strict_cpfont_p03: bool = True,
) -> dict[str, Any]:
    """Build isolated 5-folder multi-device release bundle with deterministic ZIP."""
    exported_path = Path(exported_dir)
    release_path = Path(release_root)
    if not exported_path.is_dir():
        raise FileNotFoundError(f"Exported input directory does not exist: {exported_path}")

    _precheck_input_colocation(exported_path)

    epoch = _resolve_source_date_epoch()
    if release_path.exists():
        # Remove only prior generated archives to keep runs clean and deterministic
        prior_zip = release_path / ZIP_FILENAME
        if prior_zip.exists():
            prior_zip.unlink()
    release_path.mkdir(parents=True, exist_ok=True)

    vf_mode = _populate_device_folders(exported_path, release_path, recipe=recipe)
    _bundle_companion_artifacts(exported_path, release_path)
    workflow_path = _write_slsa_workflow(release_path)

    isolation_errors = release_validator.validate_release_isolation(release_path)
    if isolation_errors:
        joined = "; ".join(isolation_errors)
        raise ValueError(f"Release isolation validation failed: {joined}")

    _upgrade_ci_slsa_badge(release_path, epoch, None)

    zip_path = release_path / ZIP_FILENAME
    verify_zip_path = release_path.parent / f".{release_path.name}_verify_{ZIP_FILENAME}"
    _write_deterministic_zip(release_path, zip_path, epoch)
    _write_deterministic_zip(release_path, verify_zip_path, epoch)
    sha_run1 = _sha256_file(zip_path)
    sha_run2 = _sha256_file(verify_zip_path)
    if verify_zip_path.exists():
        verify_zip_path.unlink()
    if sha_run1 != sha_run2:
        raise RuntimeError(
            f"Deterministic ZIP parity failed: run1={sha_run1} != run2={sha_run2}"
        )

    _upgrade_ci_slsa_badge(release_path, epoch, sha_run1)

    cp_files = sorted((release_path / "xteink_cpfont_v4").glob("*.cpfont"))
    if strict_cpfont_p03:
        if not cp_files:
            raise ValueError(
                "cpfont v4 P0-3 post-pack parity check is required for release packaging "
                "but no .cpfont files were found."
            )
        p03_report = cpfont_qc.run_cpfont_v4_qc(
            cpfont_files=cp_files,
            tier="standard",
            output_dir=release_path.parent / f".{release_path.name}_p03_qc",
            outline_euler_fn=proof_harness._compute_outline_euler_number,
            source_dirs=[release_path / "xteink_vector_ttf"],
        )
        cpfont_p03_status = "passed" if p03_report.get("all_passed") else "failed"
        if cpfont_p03_status != "passed":
            raise ValueError("cpfont v4 P0-3 post-pack parity check failed.")
    else:
        cpfont_p03_status = "skipped_non_strict"

    sha256sums_path = _write_sha256sums(release_path)

    static_profile_hashes: dict[str, str] = {}
    for folder in release_validator.STATIC_FOLDERS:
        sample = sorted((release_path / folder).glob("*.ttf"))
        if sample:
            static_profile_hashes[folder] = _sha256_file(sample[0])

    vf_tables: dict[str, dict[str, Any]] = {}
    for vf_path in sorted((release_path / "koreader_variable").glob("*.ttf")):
        with TTFont(vf_path, recalcTimestamp=False) as tt:
            vf_tables[vf_path.name] = {
                "axes": [a.axisTag for a in tt["fvar"].axes] if "fvar" in tt else [],
                "has_stat": "STAT" in tt,
                "has_gvar": "gvar" in tt,
                "has_hvar": "HVAR" in tt,
            }

    manifest: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "schema_version": recipe.schema_version,
        "xteink_vector_dir": str(release_path / "xteink_vector_ttf"),
        "xteink_cpfont_dir": str(release_path / "xteink_cpfont_v4"),
        "carta_1300_dir": str(release_path / "carta_1300_static"),
        "kaleido_3_dir": str(release_path / "kaleido_3_heavy_static"),
        "koreader_variable_dir": str(release_path / "koreader_variable"),
        "koreader_variable_source": vf_mode,
        "koreader_variable_tables": vf_tables,
        "static_profile_sample_hashes": static_profile_hashes,
        "specimen_html_path": str(release_path / "specimen_vector.html"),
        "eval_kit_dir": str(release_path / "eval_kit"),
        "checklist_path": str(release_path / "HARDWARE_EVAL_CHECKLIST.md"),
        "certification_report_path": str(release_path / "certification_report.json"),
        "certification_md_path": str(release_path / "CERTIFICATION.md"),
        "badges_dir": str(release_path / "badges"),
        "slsa_workflow_path": str(workflow_path),
        "deterministic_zip_path": str(zip_path),
        "deterministic_zip_sha256": sha_run1,
        "two_run_sha256_parity": True,
        "source_date_epoch": epoch,
        "sha256sums_path": str(sha256sums_path),
        "cpfont_p03_status": cpfont_p03_status,
        "verified": True,
    }
    write_json_report(release_path / MANIFEST_FILENAME, manifest)
    return manifest
