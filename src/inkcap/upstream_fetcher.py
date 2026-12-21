"""Fetch, cache, and SHA-256 verify pinned upstream SIL OFL-1.1 font sources."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inkcap import config_io, license_auditor
from inkcap.recipe import BuildRecipe

ALLOWED_STYLE_ROLES: frozenset[str] = frozenset(
    {"regular", "bold", "italic", "bold_italic", "variable"}
)
REQUIRED_FALLBACK_GROUPS: tuple[str, ...] = ("noto-sans-fallback", "noto-serif-fallback")
REQUIRED_FALLBACK_STYLES: frozenset[str] = frozenset(
    {"regular", "bold", "italic", "bold_italic"}
)
SHA256_LOWER_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_LICENSE_SPDX = "OFL-1.1"
_CATALOG_PATH = Path(__file__).resolve().parent / "data" / "upstream_sources.json"
_REQUIRED_PIN_FIELDS: tuple[str, ...] = (
    "source_id",
    "repo_url",
    "commit_sha",
    "rel_path",
    "sha256",
    "style_role",
    "license_spdx",
)
_READ_CHUNK_BYTES = 65536


@dataclass(frozen=True)
class UpstreamSourcePin:
    """Immutable pinned upstream SIL OFL-1.1 font input record."""

    source_id: str
    repo_url: str
    commit_sha: str
    rel_path: str
    sha256: str
    style_role: str
    license_spdx: str


def compute_sha256(path: Path) -> str:
    """Compute the lowercase 64-hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def load_upstream_catalog(catalog_path: Path | None = None) -> list[dict[str, Any]]:
    """Load the declarative pinned SIL OFL-1.1 upstream font source catalog."""
    path = _CATALOG_PATH if catalog_path is None else Path(catalog_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("families"), list):
        raise ValueError(f"Upstream catalog {path} must contain a 'families' list")
    return [dict(item) for item in data["families"]]


def _raw_github_url(repo_url: str, commit_sha: str, remote_path: str) -> str:
    """Construct a pinned raw.githubusercontent.com URL from repo_url + commit_sha."""
    stripped = repo_url.rstrip("/")
    prefix = "https://github.com/"
    if not stripped.startswith(prefix):
        raise ValueError(f"Unsupported upstream repo URL for raw fetch: {repo_url!r}")
    slug = stripped[len(prefix) :]
    return f"https://raw.githubusercontent.com/{slug}/{commit_sha}/{remote_path.lstrip('/')}"


def _download_file(url: str, dest: Path) -> None:
    """Download a single pinned upstream file to dest atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "inkcap-upstream-fetcher"})
    with urllib.request.urlopen(req, timeout=30) as response:
        payload = response.read()
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(payload)
            tmp_file.flush()
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def validate_pin_record(pin: UpstreamSourcePin) -> list[str]:
    """Validate structural invariants on a single UpstreamSourcePin record."""
    errors: list[str] = []
    if not pin.source_id.strip():
        errors.append("source_id must be a non-empty string")
    if not SHA256_LOWER_HEX_RE.match(pin.sha256):
        errors.append(
            f"sha256 must be 64 lowercase hex characters, got {pin.sha256!r}"
        )
    if pin.license_spdx != REQUIRED_LICENSE_SPDX:
        errors.append(
            f"license_spdx must be {REQUIRED_LICENSE_SPDX!r}, got {pin.license_spdx!r}"
        )
    if pin.style_role not in ALLOWED_STYLE_ROLES:
        errors.append(
            f"style_role {pin.style_role!r} not in {sorted(ALLOWED_STYLE_ROLES)}"
        )
    return errors


def _locate_ofl_text(font_path: Path, cache_dir: Path) -> str | None:
    """Look for an OFL.txt file next to the font or in its upstream cache folder."""
    for candidate_dir in (font_path.parent, font_path.parent.parent, cache_dir):
        ofl_path = candidate_dir / "OFL.txt"
        if ofl_path.is_file():
            return ofl_path.read_text(encoding="utf-8")
    return None


def write_upstream_manifest(manifest_path: Path, pins: list[UpstreamSourcePin]) -> Path:
    """Serialize pinned upstream source records deterministically to JSON."""
    payload: dict[str, Any] = {
        "sources": [
            {
                "commit_sha": pin.commit_sha,
                "license_spdx": pin.license_spdx,
                "rel_path": pin.rel_path,
                "repo_url": pin.repo_url,
                "sha256": pin.sha256,
                "source_id": pin.source_id,
                "style_role": pin.style_role,
            }
            for pin in pins
        ]
    }
    return config_io.write_json_report(manifest_path, payload)


def download_and_pin_catalog(
    cache_dir: Path,
    manifest_path: Path,
    *,
    catalog_path: Path | None = None,
) -> list[UpstreamSourcePin]:
    """Download missing pinned upstream masters + Noto fallbacks, audit, and write manifest."""
    catalog = load_upstream_catalog(catalog_path)
    cache_root = Path(cache_dir)
    cache_root.mkdir(parents=True, exist_ok=True)
    banned_rfns = list(license_auditor.DEFAULT_BANNED_RFNS)
    pins: list[UpstreamSourcePin] = []

    for group in catalog:
        source_group = str(group["source_group"])
        repo_url = str(group["repo_url"])
        commit_sha = str(group["commit_sha"])
        ofl_rel = str(group["ofl_rel_path"])
        license_spdx = str(group["license_spdx"])

        group_dir = cache_root / source_group
        group_dir.mkdir(parents=True, exist_ok=True)
        ofl_dest = group_dir / "OFL.txt"
        if not ofl_dest.is_file():
            _download_file(_raw_github_url(repo_url, commit_sha, ofl_rel), ofl_dest)
        ofl_text = ofl_dest.read_text(encoding="utf-8")

        for file_spec in group["files"]:
            style_role = str(file_spec["style_role"])
            remote_path = str(file_spec["remote_path"])
            cache_name = str(file_spec["cache_name"])
            font_dest = group_dir / cache_name
            if not font_dest.is_file():
                _download_file(_raw_github_url(repo_url, commit_sha, remote_path), font_dest)

            report = license_auditor.audit_font_license_and_rfn(
                font_dest,
                ofl_text,
                banned_rfns,
            )
            if not report.passed:
                joined = "; ".join(report.violations)
                raise ValueError(f"License/RFN audit failed for {font_dest}: {joined}")

            pin = UpstreamSourcePin(
                source_id=f"{source_group}-{style_role}",
                repo_url=repo_url,
                commit_sha=commit_sha,
                rel_path=f"{source_group}/{cache_name}",
                sha256=compute_sha256(font_dest),
                style_role=style_role,
                license_spdx=license_spdx,
            )
            pin_errors = validate_pin_record(pin)
            if pin_errors:
                raise ValueError(f"Invalid pin record {pin.source_id}: {'; '.join(pin_errors)}")
            pins.append(pin)

    write_upstream_manifest(manifest_path, pins)
    return pins


def _resolve_contained_path(root: Path, rel_path: str, *, label: str) -> Path:
    """Resolve rel_path under root, rejecting empty, absolute, drive-letter, or escaping paths."""
    if not rel_path or not rel_path.strip():
        raise ValueError(f"{label} must be a non-empty relative path")
    raw = Path(rel_path)
    if raw.is_absolute() or raw.drive or raw.root:
        raise ValueError(f"{label} must be a relative path inside cache root: {rel_path!r}")
    root_resolved = root.resolve()
    target = (root_resolved / raw).resolve()
    if not target.is_relative_to(root_resolved):
        raise ValueError(f"{label} escapes cache root {root_resolved}: {rel_path!r}")
    return target


def fetch_and_pin_sources(recipe: BuildRecipe, cache_dir: Path) -> dict[str, Path]:
    """Audit recipe names and pin all cached upstream SIL OFL-1.1 font sources."""
    banned_rfns = list(license_auditor.DEFAULT_BANNED_RFNS)
    license_auditor.check_primary_name_rfn_safe(recipe.brand_name, banned_rfns)
    for family in recipe.families.values():
        license_auditor.check_primary_name_rfn_safe(family.display_name, banned_rfns)

    cache_root = Path(cache_dir)
    if not cache_root.is_dir():
        raise FileNotFoundError(f"Upstream cache directory does not exist: {cache_root}")

    resolved: dict[str, Path] = {}
    for family_id, family in recipe.families.items():
        source_key = family.upstream_source.strip()
        if not source_key:
            raise ValueError(f"families.{family_id}: upstream_source must be non-empty")

        source_dir = _resolve_contained_path(
            cache_root,
            source_key,
            label=f"families.{family_id}.upstream_source",
        )
        if not source_dir.is_dir():
            raise FileNotFoundError(
                f"Cached upstream source directory missing for {family_id!r}: {source_dir}"
            )

        font_files = sorted(source_dir.rglob("*.ttf"))
        if not font_files:
            raise FileNotFoundError(
                f"No cached .ttf font files found for {family_id!r} in {source_dir}"
            )

        ofl_text = _locate_ofl_text(font_files[0], cache_root)
        if ofl_text is None:
            raise FileNotFoundError(
                f"Missing OFL.txt for upstream source {source_key!r} in {source_dir}"
            )

        for font_file in font_files:
            report = license_auditor.audit_font_license_and_rfn(
                font_file,
                ofl_text,
                banned_rfns,
            )
            if not report.passed:
                joined = "; ".join(report.violations)
                raise ValueError(
                    f"License/RFN audit failed for {font_file}: {joined}"
                )
            resolved[f"{family_id}:{font_file.stem}"] = font_file

    return resolved


def _parse_pin_dict(raw_entry: Any) -> UpstreamSourcePin:
    if not isinstance(raw_entry, dict):
        raise ValueError(f"Manifest source entry must be a mapping, got {type(raw_entry).__name__}")
    missing = [key for key in _REQUIRED_PIN_FIELDS if key not in raw_entry]
    if missing:
        raise ValueError(f"Manifest source entry missing required fields: {missing}")
    return UpstreamSourcePin(
        source_id=str(raw_entry["source_id"]),
        repo_url=str(raw_entry["repo_url"]),
        commit_sha=str(raw_entry["commit_sha"]),
        rel_path=str(raw_entry["rel_path"]),
        sha256=str(raw_entry["sha256"]),
        style_role=str(raw_entry["style_role"]),
        license_spdx=str(raw_entry["license_spdx"]),
    )


def verify_pinned_sources(
    manifest_path: Path,
    cache_dir: Path,
    *,
    require_ofl: bool = False,
) -> list[dict[str, Any]]:
    """Verify every cached upstream font file against its pinned SHA-256 manifest."""
    manifest_file = Path(manifest_path)
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        raise ValueError(f"Manifest {manifest_file} must contain a JSON object with 'sources' list")

    cache_root = Path(cache_dir)
    banned_rfns = list(license_auditor.DEFAULT_BANNED_RFNS)
    results: list[dict[str, Any]] = []

    for raw_entry in data["sources"]:
        pin = _parse_pin_dict(raw_entry)
        errors = validate_pin_record(pin)
        target = _resolve_contained_path(cache_root, pin.rel_path, label="rel_path")
        actual_sha256 = ""

        if not target.is_file():
            errors.append(f"Missing cached file: {target}")
        else:
            actual_sha256 = compute_sha256(target)
            if SHA256_LOWER_HEX_RE.match(pin.sha256) and actual_sha256 != pin.sha256:
                errors.append(
                    f"SHA-256 mismatch for {pin.source_id}: "
                    f"expected {pin.sha256}, got {actual_sha256}"
                )
            ofl_text = _locate_ofl_text(target, cache_root)
            if ofl_text is None:
                if require_ofl:
                    report = license_auditor.audit_font_license_and_rfn(
                        target,
                        "",
                        banned_rfns,
                    )
                    errors.extend(report.violations)
            else:
                report = license_auditor.audit_font_license_and_rfn(
                    target,
                    ofl_text,
                    banned_rfns,
                )
                if not report.passed:
                    errors.extend(report.violations)

        results.append(
            {
                "actual_sha256": actual_sha256,
                "errors": errors,
                "expected_sha256": pin.sha256,
                "license_spdx": pin.license_spdx,
                "passed": len(errors) == 0,
                "rel_path": pin.rel_path,
                "source_id": pin.source_id,
                "style_role": pin.style_role,
            }
        )

    return results


def check_required_fallback_coverage(results: list[dict[str, Any]]) -> list[str]:
    """Ensure style-matched Noto Sans/Serif fallback faces are present across all 4 styles."""
    errors: list[str] = []
    for group in REQUIRED_FALLBACK_GROUPS:
        found_roles = {
            str(item.get("style_role", ""))
            for item in results
            if str(item.get("source_id", "")).startswith(f"{group}-")
            and bool(item.get("passed", False))
        }
        missing = sorted(REQUIRED_FALLBACK_STYLES - found_roles)
        if missing:
            errors.append(f"Missing style-matched fallback faces for {group}: {missing}")
    return errors
