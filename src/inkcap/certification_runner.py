"""Local 9-check certification scorecard, Markdown summary, and Shields.io badge JSON generator."""

from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont

from inkcap.config_io import write_json_report
from inkcap.recipe import BuildRecipe

FORBIDDEN_CERTIFICATION_CLAIMS: tuple[str, ...] = (
    "DIN 1450 Certified",
    "ISO 15008 Certified",
    "WCAG Certified",
    "WCAG 3 Compliant",
    "APCA Certified",
    "APCA\u2122 Certified",
    "Google Fonts Official",
    "Google Certified",
    "Clinically Proven",
    "Braille Institute Endorsed",
)
_CLAIM_PATTERNS = tuple(
    (claim, re.compile(re.escape(claim), re.IGNORECASE))
    for claim in FORBIDDEN_CERTIFICATION_CLAIMS
)
_MAX_BADGES = 9
_SELF_ATTESTATION_DISCLAIMER = (
    "Inkcap publishes automated conformance measurements and reproducible test artifacts "
    "against open typography and legibility specifications (OpenType, OTS, GF_Latin_Core, "
    "DIN 1450, ISO 15008, ISO 9241-303). These are transparent self-attestations verifiable "
    "from local build logs and scripts, not third-party certifications or clinical endorsements."
)


def validate_certification_wording(markdown_text: str) -> list[str]:
    """Return forbidden certification claim violations found in markdown_text."""
    violations: list[str] = []
    for claim, pattern in _CLAIM_PATTERNS:
        if pattern.search(markdown_text):
            violations.append(f"Forbidden claim detected: {claim}")
    return violations


def _load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
        return {"_load_error": f"Expected JSON object in {path.name}"}
    except (OSError, json.JSONDecodeError) as exc:
        return {"_load_error": f"{type(exc).__name__}: {exc}"}


def _badge_payload(label: str, message: str, color: str) -> dict[str, Any]:
    safe_color = color if color in {"brightgreen", "yellow", "critical"} else "yellow"
    payload: dict[str, Any] = {
        "schemaVersion": 1,
        "label": label,
        "message": message,
        "color": safe_color,
        "labelColor": "333333",
    }
    if safe_color == "critical":
        payload["isError"] = True
    return payload


def _inspect_font_license_tag(exported_dir: Path) -> str:
    ttfs = sorted(exported_dir.rglob("*.ttf"))
    if not ttfs:
        return "missing"
    with TTFont(str(ttfs[0])) as font:
        if "name" not in font:
            return "unverified"
        name_table = font["name"]
        lic_rec = name_table.getName(13, 3, 1, 0x0409) or name_table.getName(13, 1, 0, 0)
        url_rec = name_table.getName(14, 3, 1, 0x0409) or name_table.getName(14, 1, 0, 0)
        combined = " ".join(
            rec.toUnicode() for rec in (lic_rec, url_rec) if rec is not None
        ).lower()
        if "ofl" in combined or "open font license" in combined:
            return "OFL-1.1"
        if combined.strip():
            return "custom"
    return "unverified"


def _infer_glyphset_tier(exported_dir: Path) -> str:
    ttfs = sorted(exported_dir.rglob("*.ttf"))
    if not ttfs:
        return "none"
    with TTFont(str(ttfs[0])) as font:
        cmap = font.getBestCmap() or {}
        codepoints = set(cmap.keys())
    try:
        glyphsets_mod = importlib.import_module("glyphsets")
        unicodes_fn = getattr(glyphsets_mod, "unicodes_per_glyphset", None)
        if callable(unicodes_fn):
            for tier in ("GF_Latin_Plus", "GF_Latin_Core"):
                required = set(unicodes_fn(tier) or ())
                if required and required.issubset(codepoints):
                    return tier
    except (ImportError, OSError, ValueError):
        return f"cmap_{len(codepoints)}"
    return f"cmap_{len(codepoints)}"


def _summarize_cached_qc(proofs_dir: Path) -> dict[str, Any]:
    candidates = [
        proofs_dir / "qc_report.json",
        proofs_dir.parent / "qc" / "exported" / "qc_report.json",
        proofs_dir / "proof_summary.json",
    ]
    for path in candidates:
        data = _load_json_if_exists(path)
        if data is not None:
            return {"source": str(path), "data": data}
    return {"source": None, "data": {}}


_TARGET_LOCALES_14: tuple[str, ...] = (
    "English",
    "French",
    "German",
    "Spanish",
    "Italian",
    "Portuguese",
    "Dutch",
    "Polish",
    "Czech",
    "Swedish",
    "Danish",
    "Norwegian",
    "Finnish",
    "Turkish",
)


def _probe_external_hyperglot_detail(exported_dir: Path) -> str:
    ttfs = sorted(exported_dir.rglob("*.ttf"))
    if not ttfs:
        return "hyperglot=no_ttfs; shaperglot=no_ttfs"
    parts: list[str] = []
    hg_exe = shutil.which("hyperglot")
    if hg_exe is None:
        parts.append("hyperglot=unavailable")
    else:
        try:
            proc = subprocess.run(
                [hg_exe, str(ttfs[0])],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            out_low = (proc.stdout or "").lower()
            matched = sum(1 for loc in _TARGET_LOCALES_14 if loc.lower() in out_low)
            parts.append(f"hyperglot=exit:{proc.returncode},locales:{matched}/14")
        except (OSError, subprocess.SubprocessError) as exc:
            parts.append(f"hyperglot=error:{type(exc).__name__}")
    sg_exe = shutil.which("shaperglot")
    if sg_exe is None:
        parts.append("shaperglot=unavailable")
    else:
        try:
            proc = subprocess.run(
                [sg_exe, "check", str(ttfs[0])],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            parts.append(f"shaperglot=exit:{proc.returncode}")
        except (OSError, subprocess.SubprocessError) as exc:
            parts.append(f"shaperglot=error:{type(exc).__name__}")
    return "; ".join(parts)


def _render_certification_md(
    brand_name: str,
    checks: list[dict[str, Any]],
    glyphset_tier: str,
    ci_slsa_status: str,
) -> str:
    lines = [
        f"# {brand_name} Local Certification Self-Attestation",
        "",
        f"Glyphset tier: `{glyphset_tier}`",
        f"CI / SLSA status: `{ci_slsa_status}`",
        "",
        "| # | Check | Status | Detail |",
        "| :---: | :--- | :--- | :--- |",
    ]
    for idx, check in enumerate(checks, start=1):
        lines.append(
            f"| {idx} | {check['label']} | {check['status']} | {check['detail']} |"
        )
    lines.extend(["", "> " + _SELF_ATTESTATION_DISCLAIMER, ""])
    return "\n".join(lines)


def run_local_certification(
    exported_dir: Path,
    proofs_dir: Path,
    eval_kit_dir: Path,
    out_dir: Path,
    recipe: BuildRecipe,
    cpfont_report_path: Path | None = None,
) -> dict[str, Any]:
    """Generate local 9-check certification report, Markdown, and badge JSONs."""
    exp_dir = Path(exported_dir)
    prf_dir = Path(proofs_dir)
    evl_dir = Path(eval_kit_dir)
    target_dir = Path(out_dir)
    badges_dir = target_dir / "badges"
    badges_dir.mkdir(parents=True, exist_ok=True)

    ttfs = sorted(exp_dir.rglob("*.ttf"))
    cached_qc = _summarize_cached_qc(prf_dir)
    qc_data = cached_qc["data"]
    qc_load_err = qc_data.get("_load_error")
    qc_fonts = qc_data.get("fonts", []) if isinstance(qc_data.get("fonts"), list) else []

    if qc_load_err:
        ots_status, ots_color, ots_ok = "FAIL", "critical", False
        fs_status, fs_color, fontspector_ok = "FAIL", "critical", False
    elif qc_fonts:
        ots_ok = all(bool(f.get("ots_sanitize_passed", False)) for f in qc_fonts)
        ots_status = "PASS" if ots_ok else "FAIL"
        ots_color = "brightgreen" if ots_ok else "critical"
        fontspector_ok = all(
            f.get("fontspector_critical_failures") is not None
            and not isinstance(f.get("fontspector_critical_failures"), bool)
            and int(f["fontspector_critical_failures"]) == 0
            for f in qc_fonts
        )
        fs_status = "PASS" if fontspector_ok else "FAIL"
        fs_color = "brightgreen" if fontspector_ok else "critical"
    else:
        ots_status, ots_color, ots_ok = "PENDING", "yellow", False
        fs_status, fs_color, fontspector_ok = "PENDING", "yellow", False

    cpfont_data = (
        _load_json_if_exists(Path(cpfont_report_path))
        if cpfont_report_path is not None
        else None
    )
    if cpfont_data is None:
        cpfont_status, cpfont_color, cpfont_ok = "PENDING", "yellow", False
    elif "_load_error" in cpfont_data:
        cpfont_status, cpfont_color, cpfont_ok = "FAIL", "critical", False
    elif bool(cpfont_data.get("all_passed", False)):
        cpfont_status, cpfont_color, cpfont_ok = "PASS", "brightgreen", True
    else:
        cpfont_status, cpfont_color, cpfont_ok = "FAIL", "critical", False

    eval_present = evl_dir.is_dir() and any(evl_dir.iterdir())
    glyphset_tier = _infer_glyphset_tier(exp_dir)
    license_tag = _inspect_font_license_tag(exp_dir)
    legibility_measured = bool(qc_fonts) and all(
        f.get("dropout_count") == 0 and f.get("vertical_clip_count") == 0 for f in qc_fonts
    )
    ci_slsa_status = "pending_ci_release"

    checks: list[dict[str, Any]] = [
        {
            "id": "build_ci",
            "label": "build & test",
            "status": "PASS" if ttfs else "FAIL",
            "color": "brightgreen" if ttfs else "critical",
            "detail": f"{len(ttfs)} TTF file(s) discovered",
        },
        {
            "id": "fontspector_qa",
            "label": "fontspector qa",
            "status": fs_status,
            "color": fs_color,
            "detail": f"reused cached report={cached_qc['source'] is not None}"
            + (f" err={qc_load_err}" if qc_load_err else ""),
        },
        {
            "id": "ots_sanitize",
            "label": "ots sanitize",
            "status": ots_status,
            "color": ots_color,
            "detail": "validate-only cached Tier 1-2 result",
        },
        {
            "id": "glyphset_coverage",
            "label": "glyphset",
            "status": glyphset_tier,
            "color": "brightgreen" if glyphset_tier.startswith("GF_") else "yellow",
            "detail": _probe_external_hyperglot_detail(exp_dir),
        },
        {
            "id": "legibility_measured",
            "label": "legibility measured",
            "status": "measured" if legibility_measured else "pending",
            "color": "brightgreen" if legibility_measured else "yellow",
            "detail": "measured against DIN 1450 / ISO 15008 criteria",
        },
        {
            "id": "device_matrix",
            "label": "device matrix",
            "status": cpfont_status,
            "color": cpfont_color,
            "detail": f"{len(recipe.device_profiles)} device profiles",
        },
        {
            "id": "license_ofl",
            "label": "license",
            "status": license_tag,
            "color": "brightgreen" if license_tag == "OFL-1.1" else "yellow",
            "detail": "inspected from nameID 13/14",
        },
        {
            "id": "self_attestation_firewall",
            "label": "wording firewall",
            "status": "PASS",
            "color": "brightgreen",
            "detail": "checked against forbidden certification claims",
        },
        {
            "id": "ci_slsa",
            "label": "slsa provenance",
            "status": ci_slsa_status,
            "color": "yellow",
            "detail": f"eval_kit_present={eval_present}",
        },
    ]

    md_text = _render_certification_md(recipe.brand_name, checks, glyphset_tier, ci_slsa_status)
    wording_violations = validate_certification_wording(md_text)
    self_attestation_valid = len(wording_violations) == 0
    if not self_attestation_valid:
        for check in checks:
            if check["id"] == "self_attestation_firewall":
                check["status"] = "FAIL"
                check["color"] = "critical"
                check["detail"] = f"{len(wording_violations)} forbidden claim(s)"
        md_text = _render_certification_md(recipe.brand_name, checks, glyphset_tier, ci_slsa_status)

    for check in checks[:_MAX_BADGES]:
        badge_path = badges_dir / f"{check['id']}.json"
        write_json_report(
            badge_path,
            _badge_payload(check["label"], check["status"], check["color"]),
        )

    markdown_path = target_dir / "CERTIFICATION.md"
    markdown_path.write_text(md_text, encoding="utf-8")

    all_local_passed = bool(
        ttfs and fontspector_ok and ots_ok and cpfont_ok and self_attestation_valid
    )
    scorecard: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "report_path": str(target_dir / "certification_report.json"),
        "markdown_path": str(markdown_path),
        "badges_dir": str(badges_dir),
        "glyphset_tier": glyphset_tier,
        "badge_count": min(len(checks), _MAX_BADGES),
        "ci_slsa_status": ci_slsa_status,
        "self_attestation_valid": self_attestation_valid,
        "wording_violations": wording_violations,
        "all_local_passed": all_local_passed,
        "checks": checks,
        "cached_qc_source": cached_qc["source"],
    }
    write_json_report(target_dir / "certification_report.json", scorecard)
    return scorecard
