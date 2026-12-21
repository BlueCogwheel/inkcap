"""Slice 11 accessibility badge suite, CERTIFICATION.md, and README badge strip builder."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from inkcap import badge_hygiene_patcher, certification_runner
from inkcap.config_io import write_json_report
from inkcap.recipe import BuildRecipe


def _load_wording_firewall_data() -> dict[str, list[str]]:
    data_path = Path(__file__).parent / "data" / "wording_firewall.json"
    raw = json.loads(data_path.read_text(encoding="utf-8"))
    return {
        "extra_banned_claims": [str(x) for x in raw.get("extra_banned_claims", [])],
        "out_of_scope_disclaimers": [str(x) for x in raw.get("out_of_scope_disclaimers", [])],
    }


_FIREWALL_DATA = _load_wording_firewall_data()

EXPANDED_BANNED_CLAIMS: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *certification_runner.FORBIDDEN_CERTIFICATION_CLAIMS,
            *_FIREWALL_DATA["extra_banned_claims"],
        )
    )
)

_EXPANDED_CLAIM_PATTERNS = tuple(
    (claim, re.compile(re.escape(claim), re.IGNORECASE))
    for claim in EXPANDED_BANNED_CLAIMS
)

_REQUIRED_ISSUING_ORGANISMS: tuple[str, ...] = (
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

_GITHUB_PAGES_BASE_URL = "https://bluecogwheel.github.io/inkcap/badges"

_LANG_COUNT_RE = re.compile(r"(\d+)\s+languages?\s+supported\s+in\s+total", re.IGNORECASE)
_SCRIPT_LANG_RE = re.compile(r"(\d+)\s+languages?\s+of\s+", re.IGNORECASE)


def resolve_venv_cli(tool_name: str) -> Path | None:
    """Resolve an external CLI tool relative to sys.executable, then PATH."""
    bin_dir = Path(sys.executable).parent
    for candidate in (bin_dir / f"{tool_name}.exe", bin_dir / tool_name):
        if candidate.is_file():
            return candidate
    found = shutil.which(tool_name)
    return Path(found) if found is not None else None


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


def _parse_hyperglot_total(stdout: str) -> int | None:
    match = _LANG_COUNT_RE.search(stdout)
    if match:
        return int(match.group(1))
    matches = [int(m.group(1)) for m in _SCRIPT_LANG_RE.finditer(stdout)]
    return sum(matches) if matches else None


def _run_language_and_shaping_probes(
    patched_ttfs: list[Path],
) -> dict[str, Any]:
    """Run hyperglot and shaperglot strictly as external CLI subprocesses."""
    hg_exe = resolve_venv_cli("hyperglot")
    sg_exe = resolve_venv_cli("shaperglot")

    by_family: dict[str, Path] = {}
    for p in patched_ttfs:
        stem_low = p.stem.lower()
        if "regular" in stem_low:
            if "mono" in stem_low:
                by_family["mono"] = p
            elif "sans" in stem_low:
                by_family["sans"] = p
            elif "serif" in stem_low:
                by_family["serif"] = p
    if not by_family and patched_ttfs:
        by_family["default"] = patched_ttfs[0]

    lang_counts: dict[str, int] = {}
    hg_status = "unavailable_missing_binary"
    if hg_exe is not None:
        hg_status = "ran"
        for fam, ttf in sorted(by_family.items()):
            try:
                proc = subprocess.run(
                    [str(hg_exe), str(ttf)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
                count = _parse_hyperglot_total(proc.stdout or "")
                if count is not None:
                    lang_counts[fam] = count
            except (OSError, subprocess.SubprocessError):
                hg_status = "error"

    sg_status = "unavailable_missing_binary"
    sg_passed = False
    if sg_exe is not None:
        sg_results: list[bool] = []
        for _fam, ttf in sorted(by_family.items()):
            try:
                proc = subprocess.run(
                    [str(sg_exe), "check", str(ttf), "en_Latn"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
                out_low = (proc.stdout or "").lower()
                sg_results.append(proc.returncode == 0 and "fail" not in out_low)
            except (OSError, subprocess.SubprocessError):
                sg_results.append(False)
        sg_passed = bool(sg_results) and all(sg_results)
        sg_status = "passed" if sg_passed else "checked_with_warnings"

    return {
        "hyperglot_status": hg_status,
        "hyperglot_path": str(hg_exe) if hg_exe else None,
        "lang_counts": lang_counts,
        "min_langs": min(lang_counts.values()) if lang_counts else 0,
        "max_langs": max(lang_counts.values()) if lang_counts else 0,
        "shaperglot_status": sg_status,
        "shaperglot_path": str(sg_exe) if sg_exe else None,
        "shaperglot_passed": sg_passed,
    }


_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]+)\}")
_OVERRIDE_LOCK_RE = re.compile(
    r"(?:line-height|letter-spacing|word-spacing|margin-bottom)\s*:[^;]*!important"
)


def _check_wcag_text_spacing(eval_kit_dir: Path, proofs_dir: Path) -> dict[str, Any]:
    """Audit specimen HTML CSS blocks for WCAG 2.2 SC 1.4.12 override resilience."""
    thresholds = {
        "line_height_min": 1.5,
        "paragraph_spacing_min_em": 2.0,
        "letter_spacing_min_em": 0.12,
        "word_spacing_min_em": 0.16,
    }
    candidates = [
        eval_kit_dir / "specimen_vector.html",
        proofs_dir / "specimen_vector.html",
    ]
    specimen_path = next((p for p in candidates if p.is_file()), None)
    if specimen_path is None:
        return {
            "status": "unavailable_missing_specimen",
            "clipping_count": 0,
            "locked_override_count": 0,
            "css_rules_audited": 0,
            "thresholds": thresholds,
        }
    html = specimen_path.read_text(encoding="utf-8", errors="replace").lower()
    style_blocks = re.findall(r"<style[^>]*>(.*?)</style>", html, flags=re.DOTALL)
    css_text = "\n".join(style_blocks) if style_blocks else html
    clip_risk = 0
    locked_overrides = 0
    rules_audited = 0
    for _sel, decls in _CSS_RULE_RE.findall(css_text):
        rules_audited += 1
        has_fixed_h = bool(re.search(r"\b(?:max-)?height\s*:\s*\d+(?:\.\d+)?(?:px|pt)\b", decls))
        has_clip = bool(re.search(r"\boverflow(?:-[xy])?\s*:\s*(?:hidden|clip)\b", decls))
        if has_fixed_h and has_clip:
            clip_risk += 1
        locked_overrides += len(_OVERRIDE_LOCK_RE.findall(decls))
    total_issues = clip_risk + locked_overrides
    return {
        "status": "PASS" if total_issues == 0 else "WARN",
        "specimen_path": str(specimen_path),
        "clipping_count": total_issues,
        "locked_override_count": locked_overrides,
        "css_rules_audited": rules_audited,
        "thresholds": thresholds,
    }


def _resolve_epubcheck_cmd() -> list[str] | None:
    """Resolve epubcheck binary or portable java -jar epubcheck.jar command."""
    for name in ("epubcheck",):
        exe = resolve_venv_cli(name)
        if exe is not None:
            return [str(exe)]
    java_exe = shutil.which("java")
    if java_exe is not None:
        portable_root = Path("cache/tools/epubcheck")
        if portable_root.is_dir():
            jars = sorted(portable_root.rglob("epubcheck.jar"))
            if jars:
                return [java_exe, "-jar", str(jars[0])]
    return None


def _resolve_ace_cmd() -> list[str] | None:
    """Resolve @daisy/ace CLI binary cross-platform (Windows .cmd / POSIX)."""
    for name in ("ace", "ace.cmd"):
        exe = resolve_venv_cli(name)
        if exe is not None:
            return [str(exe)]
    bin_dir = Path("cache/tools/ace/node_modules/.bin")
    for candidate in (bin_dir / "ace.cmd", bin_dir / "ace"):
        if candidate.is_file():
            return [str(candidate.resolve())]
    return None


def _check_epub_accessibility(eval_kit_dir: Path) -> dict[str, Any]:
    """Validate eval_kit/*.epub using EPUBCheck / Ace by DAISY when installed."""
    import tempfile

    epubs = sorted(eval_kit_dir.glob("*.epub")) if eval_kit_dir.is_dir() else []
    epubcheck_cmd = _resolve_epubcheck_cmd()
    ace_cmd = _resolve_ace_cmd()

    epubcheck_status = "unavailable_missing_binary"
    epubcheck_errors = 0
    ace_status = "unavailable_missing_binary"
    ace_crit_serious = 0

    if epubcheck_cmd is not None and epubs:
        ok = True
        for epub in epubs:
            proc = subprocess.run(
                [*epubcheck_cmd, str(epub.resolve())],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
            if proc.returncode != 0:
                ok = False
                epubcheck_errors += 1
        epubcheck_status = "PASS" if ok else "FAIL"

    if ace_cmd is not None and epubs:
        ok = True
        for epub in epubs:
            with tempfile.TemporaryDirectory() as tmp_out:
                proc = subprocess.run(
                    [*ace_cmd, "-f", "-o", tmp_out, str(epub.resolve())],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    check=False,
                )
                rep_path = Path(tmp_out) / "report.json"
                if proc.returncode != 0:
                    ok = False
                    ace_crit_serious += 1
                elif rep_path.is_file():
                    data = json.loads(rep_path.read_text(encoding="utf-8"))
                    violations = data.get("assertions", [])
                    for assertion in violations:
                        for result in assertion.get("assertions", []):
                            impact = str(
                                result.get("earl:test", {}).get("earl:impact", "")
                            ).lower()
                            outcome = str(
                                result.get("earl:result", {}).get("earl:outcome", "")
                            ).lower()
                            if outcome == "fail" and impact in {"critical", "serious"}:
                                ace_crit_serious += 1
                                ok = False
                else:
                    ok = False
                    ace_crit_serious += 1
        ace_status = "PASS" if ok and ace_crit_serious == 0 else "FAIL"

    return {
        "epub_count": len(epubs),
        "epubcheck_status": epubcheck_status,
        "epubcheck_error_count": epubcheck_errors,
        "ace_status": ace_status,
        "ace_critical_or_serious_count": ace_crit_serious,
    }


def _laplacian_variance(gray: np.ndarray) -> float:
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    lap = (
        gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
        - 4.0 * gray[1:-1, 1:-1]
    )
    return float(np.var(lap))


def _measure_optical_sharpness(proofs_dir: Path) -> dict[str, Any]:
    """Compute 2D Laplacian variance on 3x nearest-neighbor proof vs. upstream baseline."""
    ablation_pair = proofs_dir / "ablation_diffs" / "01_baseline_vs_weight_3x_nearest.png"
    if ablation_pair.is_file():
        with Image.open(ablation_pair) as img:
            gray = np.asarray(img.convert("L"), dtype=np.float64)
        # Ablation sheet is a vertical 3-row stack (780x294 base geometry):
        # Row A (baseline) at y=[50, 114], Row B (+weight) at y=[136, 200], DIFF at y=[224, 288].
        h, w = gray.shape
        sy = h / 294.0
        sx = w / 780.0
        x0, x1 = int(round(10 * sx)), int(round(770 * sx))
        baseline_crop = gray[int(round(50 * sy)) : int(round(114 * sy)), x0:x1]
        inkcap_crop = gray[int(round(136 * sy)) : int(round(200 * sy)), x0:x1]
        baseline_var = _laplacian_variance(baseline_crop)
        inkcap_var = _laplacian_variance(inkcap_crop)
        ratio = round(inkcap_var / baseline_var, 3) if baseline_var > 0.0 else 0.0
        return {
            "status": "measured" if inkcap_var > 0.0 else "pending",
            "laplacian_var": round(inkcap_var, 2),
            "baseline_laplacian_var": round(baseline_var, 2),
            "sharpness_ratio_vs_baseline": ratio,
            "source": str(ablation_pair),
        }

    candidates = [
        proofs_dir / "eink_bands_1_to_3_3x_nearest.png",
        proofs_dir / "proof_sheet.png",
    ]
    img_path = next((p for p in candidates if p.is_file()), None)
    if img_path is None:
        return {"status": "pending", "laplacian_var": 0.0, "source": None}
    with Image.open(img_path) as img:
        gray = np.asarray(img.convert("L"), dtype=np.float64)
    var = _laplacian_variance(gray)
    return {
        "status": "measured" if var > 0.0 else "pending",
        "laplacian_var": round(var, 2),
        "source": str(img_path),
    }


def _find_cached_qc_statuses(
    proofs_dir: Path, exported_dir: Path
) -> tuple[str, str, str, str]:
    candidates = [
        proofs_dir / "qc_report.json",
        exported_dir.parent / "qc" / "exported" / "qc_report.json",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        fonts = data.get("fonts", [])
        if isinstance(fonts, list) and fonts:
            ots_passed = all(bool(f.get("ots_sanitize_passed", False)) for f in fonts)
            ots_pair = (
                ("PASS (cached)", "brightgreen") if ots_passed else ("FAIL (cached)", "critical")
            )
            leg_passed = all(
                f.get("dropout_count") == 0 and f.get("vertical_clip_count") == 0
                for f in fonts
            )
            leg_pair = (
                ("measured (cached)", "brightgreen")
                if leg_passed
                else ("FAIL (cached)", "critical")
            )
            return (*ots_pair, *leg_pair)
    return ("PENDING", "yellow", "pending", "yellow")


def _validate_strip_wording(text: str) -> list[str]:
    violations: list[str] = []
    for claim, pattern in _EXPANDED_CLAIM_PATTERNS:
        if pattern.search(text):
            violations.append(f"Forbidden claim detected: {claim}")
    return violations


def _sorted_override_items(hygiene: dict[str, Any]) -> list[tuple[str, int]]:
    breakdown = hygiene.get("excluded_override_breakdown", {})
    if isinstance(breakdown, dict):
        return sorted((str(k), int(v)) for k, v in breakdown.items())
    return []


def _render_certification_md(
    brand_name: str,
    hygiene: dict[str, Any],
    lang_probe: dict[str, Any],
    wcag: dict[str, Any],
    epub_check: dict[str, Any],
    sharpness: dict[str, Any],
    badges: list[tuple[str, dict[str, Any]]],
) -> str:
    lines = [
        f"# {brand_name} Accessibility & Certification Self-Attestation",
        "",
        (
            "> Inkcap publishes automated conformance measurements and reproducible test artifacts "
            "against open typography and legibility specifications (OpenType, OTS, GF_Latin_Core, "
            "DIN 1450, ISO 15008, ISO 9241-303). These are transparent self-attestations "
            "verifiable from local build logs and scripts, not third-party certifications or "
            "clinical endorsements."
        ),
        "",
        "## Badge Scorecard",
        "",
        "| Badge | Label | Message | Color |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for slug, payload in badges:
        lines.append(
            f"| `{slug}.json` | {payload['label']} | {payload['message']} | `{payload['color']}` |"
        )

    lines.extend(
        [
            "",
            "## Standards & Exact Issuing Organisms",
            "",
            "| Standard / Program | Exact Issuing Organism | Scope | Safe Wording |",
            "| :--- | :--- | :--- | :--- |",
            (
                "| DIN 1450 | DIN (Deutsches Institut fuer Normung) | "
                "Legibility criteria | Measured against DIN 1450 criteria |"
            ),
            (
                "| ISO 15008 & ISO 9241-303 | ISO | Visual display ergonomics | "
                "Measured against ISO 15008 / ISO 9241-303 principles |"
            ),
            (
                "| WCAG 2.2 SC 1.4.12 | W3C WAI | Text-spacing resilience | "
                "Tested for WCAG 2.2 SC 1.4.12 text-spacing resilience |"
            ),
            (
                "| EPUB Accessibility 1.1 | W3C | EPUB structure & metadata | "
                "Test EPUBs validated against EPUB Accessibility 1.1 |"
            ),
            (
                "| EPUBCheck | DAISY Consortium (for W3C) | Technical EPUB validity | "
                "Test EPUBs checked with EPUBCheck |"
            ),
            (
                "| Ace by DAISY | DAISY Consortium | Automated EPUB accessibility | "
                "Test EPUBs checked with Ace by DAISY |"
            ),
            (
                "| EN 301 549 / EAA (Directive (EU) 2019/882) | "
                "ETSI, CEN & CENELEC (European Commission mandate) | "
                "EU ICT & e-books | Supports EN 301 549 / EAA-ready EPUB workflows |"
            ),
            (
                "| OpenType / ISO/IEC 14496-22 | ISO/IEC & Microsoft/Adobe | "
                "Binary font tables | Passes OpenType / OFF structural checks |"
            ),
            (
                "| OTS | Google / Mozilla | Parser safety (validate-only) | "
                "OTS sanitized (validate-only) |"
            ),
            (
                "| GF_Latin_Core | Google Fonts | 319-324 codepoint coverage tier | "
                "GF_Latin_Core + verified hyperglot languages |"
            ),
            "| OFL-1.1 | SIL International | Font license | Licensed under SIL OFL-1.1 |",
            (
                "| E-Ink Optical Sharpness | Inkcap Project | "
                "3x Laplacian sharpness metric | Measured 3x crop optical sharpness |"
            ),
            (
                "| SLSA Provenance | OpenSSF / Linux Foundation (via GitHub / Sigstore) | "
                "Build provenance attestation | Pending CI release until Slice 12 |"
            ),
            "",
            "## Fontspector E-Ink Profile Override Justifications",
            "",
            f"- Total cuts audited: `{hygiene['cut_count']}`",
            (
                f"- Fontspector result: `{hygiene['fontspector_fail_count']} FAIL / "
                f"{hygiene['fontspector_warn_count']} WARN`"
            ),
            (
                f"- Deliberate override count: `{hygiene['excluded_override_count']}` "
                f"({', '.join(f'{k}={v}' for k, v in _sorted_override_items(hygiene))})"
            ),
            "",
            "| Excluded Check ID | Scope | Justification |",
            "| :--- | :--- | :--- |",
        ]
    )
    for check_id, scope, reason in badge_hygiene_patcher.EXCLUDED_CHECK_JUSTIFICATIONS:
        lines.append(f"| `{check_id}` | {scope} | {reason} |")

    lines.extend(
        [
            "",
            "## Live Verification Summary",
            "",
            (
                f"- Hyperglot language range: `{lang_probe['min_langs']}-"
                f"{lang_probe['max_langs']}` (`{lang_probe['hyperglot_status']}`)"
            ),
            f"- Shaperglot shaping check: `{lang_probe['shaperglot_status']}`",
            (
                f"- WCAG 2.2 SC 1.4.12 clipping risks: `{wcag['clipping_count']}` "
                f"(`{wcag['status']}`)"
            ),
            (
                f"- EPUBCheck: `{epub_check['epubcheck_status']}` | "
                f"Ace by DAISY: `{epub_check['ace_status']}` "
                f"(`{epub_check['epub_count']}` EPUB(s))"
            ),
            (
                f"- E-Ink 3x Optical Sharpness Laplacian variance: "
                f"`{sharpness['laplacian_var']}` (`{sharpness['status']}`)"
            ),
            "",
            "## Research & Design Lineage (Not Endorsements)",
            "",
            "- RNIB (Clear Print principles), Braille Institute "
            "(Atkinson Hyperlegible OFL-1.1 lineage), APH (APHont public guidance), "
            "BDA (plain-sans style guide; no weighted-bottom specialty font claims), "
            "University of Minnesota (MNREAD acuity definitions).",
            "",
            "## Out-of-Scope Third-Party Programs (Explicitly Disclaimed)",
            "",
            *_FIREWALL_DATA["out_of_scope_disclaimers"],
            "",
        ]
    )
    return "\n".join(lines)


def _render_readme_badge_strip(badges: list[tuple[str, dict[str, Any]]]) -> str:
    lines = [
        "<!-- Copy-ready GitHub README badge strip (GitHub Pages endpoints only) -->",
        "",
    ]
    for slug, payload in badges:
        endpoint = f"{_GITHUB_PAGES_BASE_URL}/{slug}.json"
        alt = payload["label"]
        lines.append(
            f"![{alt}](https://img.shields.io/endpoint?url={endpoint})"
        )
    lines.append("")
    return "\n".join(lines)


def build_accessibility_badge_suite(
    exported_dir: Path,
    proofs_dir: Path,
    eval_kit_dir: Path,
    out_dir: Path,
    recipe: BuildRecipe,
) -> dict[str, Any]:
    """Build Shields.io JSON badges, CERTIFICATION.md, and README badge strip."""
    exp_dir = Path(exported_dir)
    prf_dir = Path(proofs_dir)
    evl_dir = Path(eval_kit_dir)
    target_dir = Path(out_dir)
    badges_dir = target_dir / "badges"
    badges_dir.mkdir(parents=True, exist_ok=True)

    hygiene = badge_hygiene_patcher.apply_badge_hygiene_patches(
        exp_dir, target_dir / "patched_fonts", recipe
    )
    badge_hygiene_patcher.write_eink_fontspector_toml(target_dir / "fontspector_eink.toml")

    patched_ttfs = [Path(p) for p in hygiene["patched_files"]]
    lang_probe = _run_language_and_shaping_probes(patched_ttfs)
    wcag = _check_wcag_text_spacing(evl_dir, prf_dir)
    epub_check = _check_epub_accessibility(evl_dir)
    sharpness = _measure_optical_sharpness(prf_dir)
    ots_status, ots_color, leg_status, leg_color = _find_cached_qc_statuses(
        prf_dir, exp_dir
    )
    license_tag = certification_runner._inspect_font_license_tag(exp_dir)  # noqa: SLF001

    fs_ok = (
        hygiene["fontspector_fail_count"] == 0
        and hygiene["fontspector_warn_count"] == 0
    )
    fs_msg = (
        f"{hygiene['fontspector_fail_count']} FAIL / {hygiene['fontspector_warn_count']} WARN"
    )

    if hygiene["gf_latin_core_missing"]:
        glyphset_msg = f"missing {len(hygiene['gf_latin_core_missing'])}"
        glyphset_color = "yellow"
    elif lang_probe["hyperglot_status"] == "unavailable_missing_binary":
        glyphset_msg = "unavailable_missing_binary"
        glyphset_color = "yellow"
    elif lang_probe["min_langs"] and lang_probe["max_langs"]:
        glyphset_msg = (
            f"GF_Latin_Core · {lang_probe['min_langs']}-{lang_probe['max_langs']} langs"
        )
        glyphset_color = (
            "brightgreen" if lang_probe["shaperglot_passed"] else "yellow"
        )
    else:
        glyphset_msg = "GF_Latin_Core"
        glyphset_color = "yellow"

    epub_msg = (
        f"EPUBCheck:{epub_check['epubcheck_status']} / Ace:{epub_check['ace_status']}"
    )
    epub_color = (
        "brightgreen"
        if epub_check["epubcheck_status"] == "PASS" and epub_check["ace_status"] == "PASS"
        else "yellow"
    )

    if sharpness["status"] == "measured":
        ratio = sharpness.get("sharpness_ratio_vs_baseline")
        sharpness_msg = (
            f"3x Laplacian {sharpness['laplacian_var']:.1f} ({ratio:.2f}x vs base)"
            if ratio is not None
            else f"3x Laplacian {sharpness['laplacian_var']:.1f}"
        )
    else:
        sharpness_msg = "pending"

    if not fs_ok:
        build_ci_msg = f"FAIL ({hygiene['cut_count']} cuts)"
        build_ci_color = "critical"
    elif hygiene["cut_count"] == 12:
        build_ci_msg = f"PASS ({hygiene['cut_count']} cuts)"
        build_ci_color = "brightgreen"
    else:
        build_ci_msg = f"PARTIAL ({hygiene['cut_count']} cuts)"
        build_ci_color = "yellow"

    sharp_ratio = sharpness.get("sharpness_ratio_vs_baseline")
    sharp_ok = sharpness["status"] == "measured" and (
        sharp_ratio is None or sharp_ratio >= 1.0
    )

    badges: list[tuple[str, dict[str, Any]]] = [
        (
            "build_ci",
            _badge_payload(
                "build & test",
                build_ci_msg,
                build_ci_color,
            ),
        ),
        (
            "fontspector_qa",
            _badge_payload("fontspector qa", fs_msg, "brightgreen" if fs_ok else "critical"),
        ),
        ("ots_sanitize", _badge_payload("ots sanitize", ots_status, ots_color)),
        (
            "glyphset_coverage",
            _badge_payload("glyphset", glyphset_msg, glyphset_color),
        ),
        (
            "legibility_measured",
            _badge_payload(
                "DIN 1450 / ISO 15008 / ISO 9241-303",
                leg_status,
                leg_color,
            ),
        ),
        (
            "wcag_text_spacing",
            _badge_payload(
                "WCAG 2.2 SC 1.4.12",
                f"text-spacing {wcag['status']}",
                "brightgreen"
                if wcag["status"] == "PASS" and wcag["clipping_count"] == 0
                else "yellow",
            ),
        ),
        ("epub_accessibility", _badge_payload("EPUB A11y 1.1", epub_msg, epub_color)),
        (
            "eink_optical_sharpness",
            _badge_payload(
                "e-ink optical sharpness",
                sharpness_msg,
                "brightgreen" if sharp_ok else "yellow",
            ),
        ),
        (
            "device_matrix",
            _badge_payload(
                "device matrix",
                f"{len(recipe.device_profiles)} profiles",
                "brightgreen",
            ),
        ),
        (
            "license_ofl",
            _badge_payload(
                "license",
                license_tag,
                "brightgreen" if license_tag == "OFL-1.1" else "yellow",
            ),
        ),
        (
            "wording_firewall",
            _badge_payload("wording firewall", "PASS", "brightgreen"),
        ),
        (
            "ci_slsa",
            _badge_payload("slsa provenance", "pending_ci_release", "yellow"),
        ),
    ]

    strip_md = _render_readme_badge_strip(badges)
    strip_violations = _validate_strip_wording(strip_md)
    base_cert_violations = certification_runner.validate_certification_wording(strip_md)
    cert_md = _render_certification_md(
        recipe.brand_name, hygiene, lang_probe, wcag, epub_check, sharpness, badges
    )
    cert_violations = certification_runner.validate_certification_wording(cert_md)
    all_violations = list(
        dict.fromkeys([*strip_violations, *base_cert_violations, *cert_violations])
    )

    if all_violations:
        badges = [
            (
                slug,
                _badge_payload("wording firewall", f"FAIL ({len(all_violations)})", "critical")
                if slug == "wording_firewall"
                else payload,
            )
            for slug, payload in badges
        ]
        cert_md = _render_certification_md(
            recipe.brand_name, hygiene, lang_probe, wcag, epub_check, sharpness, badges
        )

    badge_files: list[str] = []
    for slug, payload in badges:
        bpath = badges_dir / f"{slug}.json"
        write_json_report(bpath, payload)
        badge_files.append(str(bpath))

    cert_md_path = target_dir / "CERTIFICATION.md"
    cert_md_path.write_text(cert_md, encoding="utf-8")

    readme_strip_path = target_dir / "README_BADGES.md"
    readme_strip_path.write_text(strip_md, encoding="utf-8")

    organisms_present = all(org in cert_md for org in _REQUIRED_ISSUING_ORGANISMS)

    suite: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "badges_dir": str(badges_dir),
        "certification_md_path": str(cert_md_path),
        "readme_strip_path": str(readme_strip_path),
        "badge_files": badge_files,
        "issuing_organisms_present": organisms_present,
        "wording_firewall_violations": all_violations,
        "hygiene_report": hygiene,
        "language_probe": lang_probe,
        "wcag_text_spacing": wcag,
        "epub_accessibility": epub_check,
        "optical_sharpness": sharpness,
    }
    write_json_report(target_dir / "badge_suite_report.json", suite)
    return suite
