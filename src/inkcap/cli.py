"""Thin CLI composition root for Inkcap."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from inkcap import (
    ablation_runner,
    badge_suite_builder,
    config_io,
    cpfont_packer,
    eval_kit_builder,
    export_pipeline,
    harness_orchestrator,
    license_auditor,
    mono_patcher,
    profile_visual_qa,
    proof_harness,
    release_packager,
    sans_patcher,
    serif_patcher,
    upstream_fetcher,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inkcap",
        description="Inkcap e-ink typeface build and verification pipeline",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_cmd = subparsers.add_parser(
        "recipe-validate",
        help="Validate a declarative Inkcap YAML recipe",
    )
    validate_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    validate_cmd.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional path for a deterministic JSON validation report",
    )

    fetch_cmd = subparsers.add_parser(
        "fetch-audit",
        help="Fetch, SHA-256 pin, and license/RFN audit upstream font sources",
    )
    fetch_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    fetch_cmd.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="Path to upstream_manifest.json",
    )
    fetch_cmd.add_argument(
        "--cache-dir",
        type=Path,
        default=Path("cache/upstream"),
        help="Directory for cached upstream font files",
    )
    fetch_cmd.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify existing manifest and cache without fetching",
    )

    patch_mono_cmd = subparsers.add_parser(
        "patch-mono",
        help="Apply non-destructive patch overlays for Inkcap Mono",
    )
    patch_mono_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    patch_mono_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for patched Inkcap Mono artifacts",
    )

    patch_sans_cmd = subparsers.add_parser(
        "patch-sans",
        help="Apply non-destructive patch overlays for Inkcap Sans",
    )
    patch_sans_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    patch_sans_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for patched Inkcap Sans artifacts",
    )

    patch_serif_cmd = subparsers.add_parser(
        "patch-serif",
        help="Apply non-destructive static patch overlays for Inkcap Serif",
    )
    patch_serif_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    patch_serif_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for patched Inkcap Serif artifacts",
    )

    export_cmd = subparsers.add_parser(
        "export",
        help="Run the 5-stage deterministic export DAG for patched families",
    )
    export_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    export_cmd.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        required=True,
        help="Input directory containing patched family fonts",
    )
    export_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for exported fonts and DAG report",
    )
    export_cmd.add_argument(
        "--profile",
        type=str,
        default="xteink_vector",
        help="Device profile ID from the recipe (default: xteink_vector)",
    )

    qc_cmd = subparsers.add_parser(
        "qc",
        help="Run automated M4 -> M3 -> M1 Font QC harness",
    )
    qc_cmd.add_argument(
        "--stage",
        choices=("patched", "exported", "cpfont"),
        required=True,
        help="Pipeline stage under audit",
    )
    qc_cmd.add_argument(
        "--tier",
        choices=("fast", "standard", "release"),
        default="standard",
        help="QC execution tier: fast (<5s), standard (<30s), or release (default: standard)",
    )
    qc_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    qc_cmd.add_argument(
        "--in",
        dest="inputs",
        action="append",
        type=Path,
        required=True,
        help="Input directory or font file (repeatable)",
    )
    qc_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for QC reports and proof images",
    )
    qc_cmd.add_argument(
        "--source-dir",
        dest="source_dirs",
        action="append",
        type=Path,
        default=None,
        help="Source TTF directory for P0-3 .cpfont v4 release parity decode (repeatable)",
    )
    qc_cmd.add_argument(
        "--enable-ocr",
        action="store_true",
        help="Enable optional advisory rapidocr-onnxruntime Legge 2026 check",
    )
    autofit_group = qc_cmd.add_mutually_exclusive_group()
    autofit_group.add_argument(
        "--require-autofit-stem-darkening",
        action="store_true",
        help="Fail QC if FreeType autofit stem darkening is unavailable (overrides recipe flag)",
    )
    autofit_group.add_argument(
        "--allow-missing-autofit",
        action="store_true",
        help="Allow QC to pass when FreeType autofit module is missing (overrides recipe flag)",
    )

    pack_cmd = subparsers.add_parser(
        "pack-cpfont",
        help="Calibrate whole-pixel ppem ladder and pack .cpfont v4 files",
    )
    pack_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    pack_cmd.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        required=True,
        help="Input directory containing exported vector TTF fonts",
    )
    pack_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for isolated .cpfont v4 files",
    )
    pack_cmd.add_argument(
        "--qc-out",
        dest="qc_out",
        type=Path,
        default=None,
        help="Optional output directory for Slice 4 standard cpfont QC report",
    )

    verify_proof_cmd = subparsers.add_parser(
        "verify-proof",
        help="Generate Tier 3 ablation PNG diffs and full visual signoff proof sheet",
    )
    verify_proof_cmd.add_argument(
        "--tier",
        choices=("fast", "standard", "release"),
        default="release",
        help="Proof execution tier (default: release)",
    )
    verify_proof_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    verify_proof_cmd.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        required=True,
        help="Input directory containing exported fonts",
    )
    verify_proof_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for ablation PNG diffs and proof sheet",
    )
    badge_upgrade_cmd = subparsers.add_parser(
        "badge-upgrade",
        help="Run Slice 11 Fontspector 0-WARN hygiene patches and accessibility badge suite",
    )
    badge_upgrade_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    badge_upgrade_cmd.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        required=True,
        help="Input directory containing exported static TTF fonts",
    )
    badge_upgrade_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for certification artifacts and Shields.io badge JSONs",
    )
    badge_upgrade_cmd.add_argument(
        "--proofs",
        dest="proofs_dir",
        type=Path,
        default=Path("build/proofs"),
        help="Directory containing exported QC proofs and ablation diffs",
    )
    badge_upgrade_cmd.add_argument(
        "--eval-kit",
        dest="eval_kit_dir",
        type=Path,
        default=Path("build/eval_kit"),
        help="Directory containing eval kit EPUBs and specimen HTML",
    )
    release_cmd = subparsers.add_parser(
        "package-release",
        help="Package isolated 5-folder multi-device release bundle with deterministic ZIP",
    )
    release_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    release_cmd.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        required=True,
        help="Input directory containing exported fonts and optional companion artifacts",
    )
    release_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for isolated multi-device release bundle",
    )
    release_cmd.add_argument(
        "--skip-cpfont-p03",
        action="store_true",
        default=False,
        help="Skip cpfont v4 P0-3 post-pack parity check (non-strict synthetic fixture mode only)",
    )
    live_verify_cmd = subparsers.add_parser(
        "live-verify",
        help="Run Slice 13 multi-profile 3x nearest-neighbor visual QA proof sheets",
    )
    live_verify_cmd.add_argument(
        "--recipe",
        type=Path,
        required=True,
        help="Path to the YAML recipe file",
    )
    live_verify_cmd.add_argument(
        "--release-root",
        dest="release_root",
        type=Path,
        required=True,
        help="Path to packaged dist/inkcap-release directory",
    )
    live_verify_cmd.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for proof sheets and profile_qa_report.json",
    )
    harness_orchestrator.register_cli_subcommands(subparsers)
    return parser


def _cmd_recipe_validate(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"ERROR: Recipe validation failed: {exc}", file=sys.stderr)
        return 1

    payload: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "device_profiles": sorted(recipe.device_profiles.keys()),
        "families": sorted(recipe.families.keys()),
        "flag_count": len(recipe.flags),
        "schema_version": recipe.schema_version,
        "status": "valid",
    }
    if args.report is not None:
        config_io.write_json_report(args.report, payload)

    print(
        f"OK: Validated {recipe.brand_name} recipe v{recipe.schema_version} "
        f"({len(recipe.families)} families, {len(recipe.device_profiles)} device profiles)"
    )
    return 0


def _cmd_fetch_audit(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        banned_rfns = list(license_auditor.DEFAULT_BANNED_RFNS)
        license_auditor.check_primary_name_rfn_safe(recipe.brand_name, banned_rfns)
        for family in recipe.families.values():
            license_auditor.check_primary_name_rfn_safe(family.display_name, banned_rfns)

        if args.verify_only:
            results = upstream_fetcher.verify_pinned_sources(
                args.manifest,
                args.cache_dir,
                require_ofl=True,
            )
            if not results:
                print(
                    f"ERROR: Upstream manifest {args.manifest} contains no sources",
                    file=sys.stderr,
                )
                return 1
            failed = [item for item in results if not item.get("passed", False)]
            fallback_errors = upstream_fetcher.check_required_fallback_coverage(results)
            if failed or fallback_errors:
                for item in failed:
                    errs = "; ".join(item.get("errors", []))
                    print(
                        f"ERROR: Verification failed for {item.get('source_id')}: {errs}",
                        file=sys.stderr,
                    )
                for err in fallback_errors:
                    print(f"ERROR: {err}", file=sys.stderr)
                return 1
            print(f"OK: Verified {len(results)} pinned upstream source(s)")
            return 0

        pins = upstream_fetcher.download_and_pin_catalog(args.cache_dir, args.manifest)
        print(f"OK: Pinned and audited {len(pins)} upstream source(s) to {args.manifest}")
        return 0
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(f"ERROR: fetch-audit failed: {exc}", file=sys.stderr)
        return 1


def _cmd_patch_mono(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        mono_spec = recipe.families.get("mono")
        if mono_spec is None:
            print("ERROR: Recipe does not define a 'mono' family", file=sys.stderr)
            return 1
        upstream_group = mono_spec.upstream_source or "atkinson-hyperlegible-next-mono"
        cache_dir = Path("cache/upstream") / upstream_group
        style_files = {
            "Regular": cache_dir / "AtkinsonHyperlegibleMono-Regular.ttf",
            "Bold": cache_dir / "AtkinsonHyperlegibleMono-Bold.ttf",
            "Italic": cache_dir / "AtkinsonHyperlegibleMono-Italic.ttf",
            "Bold Italic": cache_dir / "AtkinsonHyperlegibleMono-BoldItalic.ttf",
        }
        summary = mono_patcher.patch_mono_family(style_files, args.out, recipe)
        print(
            f"OK: Patched {summary['style_count']} Inkcap Mono style(s) "
            f"({summary['narrow_pct']:.1f}% compaction) -> {args.out}"
        )
        return 0
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        print(f"ERROR: patch-mono failed: {exc}", file=sys.stderr)
        return 1


def _cmd_patch_sans(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        sans_spec = recipe.families.get("sans")
        if sans_spec is None:
            print("ERROR: Recipe does not define a 'sans' family", file=sys.stderr)
            return 1
        upstream_group = sans_spec.upstream_source or "atkinson-hyperlegible-next"
        cache_dir = Path("cache/upstream") / upstream_group
        style_files = {
            "Regular": cache_dir / "AtkinsonHyperlegibleNext-Regular.ttf",
            "Bold": cache_dir / "AtkinsonHyperlegibleNext-Bold.ttf",
            "Italic": cache_dir / "AtkinsonHyperlegibleNext-Italic.ttf",
            "Bold Italic": cache_dir / "AtkinsonHyperlegibleNext-BoldItalic.ttf",
        }
        summary = sans_patcher.patch_sans_family(style_files, args.out, recipe)
        print(
            f"OK: Patched {summary['style_count']} Inkcap Sans style(s) "
            f"(smcp={summary['smcp_height_ratio']:.2f}x) -> {args.out}"
        )
        return 0
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        print(f"ERROR: patch-sans failed: {exc}", file=sys.stderr)
        return 1


def _cmd_patch_serif(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        serif_spec = recipe.families.get("serif")
        if serif_spec is None:
            print("ERROR: Recipe does not define a 'serif' family", file=sys.stderr)
            return 1
        upstream_group = serif_spec.upstream_source or "literata"
        cache_dir = Path("cache/upstream") / upstream_group
        style_files = {
            "Regular": cache_dir / "Literata-Regular.ttf",
            "Bold": cache_dir / "Literata-Bold.ttf",
            "Italic": cache_dir / "Literata-Italic.ttf",
            "Bold Italic": cache_dir / "Literata-BoldItalic.ttf",
        }
        summary = serif_patcher.patch_serif_family(style_files, args.out, recipe)
        print(
            f"OK: Patched {summary['style_count']} Inkcap Serif style(s) "
            f"(theta_eff={summary['theta_eff_deg']:.1f} deg) -> {args.out}"
        )
        return 0
    except (OSError, ValueError, RuntimeError, NotImplementedError, yaml.YAMLError) as exc:
        print(f"ERROR: patch-serif failed: {exc}", file=sys.stderr)
        return 1


def _cmd_export(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        summary = export_pipeline.run_export_dag(
            patched_dir=Path(args.input_dir),
            output_dir=Path(args.out),
            recipe=recipe,
            profile_id=str(args.profile),
        )
        all_passed = bool(summary.get("all_passed", False))
        status_label = "OK" if all_passed else "FAIL"
        print(
            f"{status_label}: Exported {summary.get('font_count', 0)} font(s) "
            f"profile={summary.get('profile_id', args.profile)} -> {args.out}"
        )
        return 0 if all_passed else 1
    except (OSError, ValueError, RuntimeError, NotImplementedError, yaml.YAMLError) as exc:
        print(f"ERROR: export failed: {exc}", file=sys.stderr)
        return 1


def _cmd_qc(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        require_autofit_override: bool | None = None
        if getattr(args, "require_autofit_stem_darkening", False):
            require_autofit_override = True
        elif getattr(args, "allow_missing_autofit", False):
            require_autofit_override = False
        summary = proof_harness.run_qc_harness(
            font_inputs=list(args.inputs),
            stage=str(args.stage),
            out_dir=Path(args.out),
            recipe=recipe,
            enable_ocr=bool(args.enable_ocr),
            require_autofit=require_autofit_override,
            tier=str(getattr(args, "tier", "standard")),
            source_dirs=list(args.source_dirs) if getattr(args, "source_dirs", None) else None,
        )
        all_passed = bool(summary.get("all_passed", False))
        status_label = "OK" if all_passed else "FAIL"
        autofit_status = summary.get("autofit_stem_darkening_status", "unknown")
        print(
            f"{status_label}: QC stage={summary.get('stage', args.stage)} "
            f"fonts={len(summary.get('fonts', []))} "
            f"autofit={autofit_status} -> {args.out}"
        )
        return 0 if all_passed else 1
    except (OSError, ValueError, RuntimeError, NotImplementedError, yaml.YAMLError) as exc:
        print(f"ERROR: qc failed: {exc}", file=sys.stderr)
        return 1


def _match_style_role_from_name(ttf_path: Path) -> str | None:
    stem = ttf_path.stem.lower()
    if "bolditalic" in stem or "bold_italic" in stem or "bold-italic" in stem:
        return "BoldItalic"
    if "bold" in stem:
        return "Bold"
    if "italic" in stem:
        return "Italic"
    if "regular" in stem:
        return "Regular"
    return None


def _discover_cpfont_families(input_dir: Path) -> list[tuple[str, dict[str, Path]]]:
    """Resolve input directory into list of (family_key, {style: Path}) tuples."""
    resolved = input_dir
    if not resolved.is_dir():
        # Slice 6 closure path note: exported TTFs live in build/exported/{mono,sans,serif}
        # rather than a nested build/exported/xteink_vector copy (to keep rglob count at 12).
        parent = resolved.parent
        if resolved.name == "xteink_vector" and parent.is_dir():
            has_family_dirs = any(
                (parent / fam).is_dir() and any((parent / fam).glob("*.ttf"))
                for fam in ("mono", "sans", "serif")
            )
            if has_family_dirs:
                resolved = parent
            else:
                raise FileNotFoundError(f"Input directory not found: {input_dir}")
        else:
            raise FileNotFoundError(f"Input directory not found: {input_dir}")

    direct_ttfs = sorted(resolved.glob("*.ttf"))
    if direct_ttfs:
        style_map: dict[str, Path] = {}
        for ttf in direct_ttfs:
            role = _match_style_role_from_name(ttf)
            if role is not None:
                style_map[role] = ttf
        if len(style_map) == 4:
            fam_key = "serif" if "serif" in direct_ttfs[0].stem.lower() else "sans"
            return [(fam_key, style_map)]
        raise ValueError(
            f"Input directory {resolved} must contain all 4 RIBBI TTF styles; "
            f"found {list(style_map)}"
        )

    families: list[tuple[str, dict[str, Path]]] = []
    for child in sorted(p for p in resolved.iterdir() if p.is_dir()):
        ttfs = sorted(child.glob("*.ttf"))
        if not ttfs:
            continue
        style_map = {}
        for ttf in ttfs:
            role = _match_style_role_from_name(ttf)
            if role is not None:
                style_map[role] = ttf
        if len(style_map) == 4:
            families.append((child.name.lower(), style_map))
    if not families:
        raise FileNotFoundError(f"No valid 4-style TTF families found in: {resolved}")
    return families


def _resolve_style_matched_fallbacks(family_key: str) -> dict[str, Path]:
    cache_root = Path("cache/upstream")
    if "serif" in family_key:
        fb_dir = cache_root / "noto-serif-fallback"
        prefix = "NotoSerif"
    else:
        fb_dir = cache_root / "noto-sans-fallback"
        prefix = "NotoSans"
    return {
        "Regular": fb_dir / f"{prefix}-Regular.ttf",
        "Bold": fb_dir / f"{prefix}-Bold.ttf",
        "Italic": fb_dir / f"{prefix}-Italic.ttf",
        "BoldItalic": fb_dir / f"{prefix}-BoldItalic.ttf",
    }


def _resolve_cpfont_pt_sizes(recipe: Any) -> list[int]:
    """Read optional cpfont_pt_sizes from recipe options, defaulting to [8..18]."""
    for family_spec in recipe.families.values():
        raw_sizes = family_spec.options.get("cpfont_pt_sizes")
        if raw_sizes is not None:
            if (
                not isinstance(raw_sizes, (list, tuple))
                or not raw_sizes
                or not all(
                    isinstance(s, int) and not isinstance(s, bool) and s > 0 for s in raw_sizes
                )
            ):
                raise ValueError(
                    f"families.{family_spec.family_id}.options.cpfont_pt_sizes must be "
                    "a non-empty list of positive integers"
                )
            return sorted(int(s) for s in raw_sizes)
    return [8, 10, 12, 14, 16, 18]


def _default_cpfont_qc_out(out_dir: Path) -> Path:
    if out_dir.name == "xteink_cpfont" and out_dir.parent.name == "exported":
        return out_dir.parent.parent / "qc" / "cpfont"
    return out_dir.parent / f"{out_dir.name}_qc"


def _cmd_pack_cpfont(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        cpfont_profile = recipe.device_profiles.get("xteink_cpfont")
        if cpfont_profile is not None and cpfont_profile.output_format != "cpfont_v4":
            raise ValueError(
                "recipe device_profiles.xteink_cpfont must have output_format == 'cpfont_v4'"
            )
        pt_sizes = _resolve_cpfont_pt_sizes(recipe)
        enable_ligatures = bool(recipe.flags.get("enable_ligatures", True))
        enable_kern = bool(recipe.flags.get("enable_legacy_kern_sync", True))

        families = _discover_cpfont_families(Path(args.input_dir))
        if len(families) > 1:
            recipe_keys = set(recipe.families.keys())
            matched = [item for item in families if item[0] in recipe_keys]
            if matched:
                families = matched

        out_dir = Path(args.out)
        written_all: list[Path] = []
        for family_key, style_map in families:
            fallback_map = _resolve_style_matched_fallbacks(family_key)
            written = cpfont_packer.pack_cpfont_v4(
                family_ttfs=style_map,
                fallback_ttfs=fallback_map,
                pt_sizes=pt_sizes,
                out_dir=out_dir,
                enable_ligatures=enable_ligatures,
                enable_kern=enable_kern,
            )
            written_all.extend(written)

        qc_out_dir = (
            Path(args.qc_out)
            if getattr(args, "qc_out", None) is not None
            else _default_cpfont_qc_out(out_dir)
        )
        qc_summary = proof_harness.run_qc_harness(
            font_inputs=[out_dir],
            stage="cpfont",
            out_dir=qc_out_dir,
            recipe=recipe,
            tier="standard",
            source_dirs=[Path(args.input_dir)],
        )
        if not bool(qc_summary.get("all_passed", False)):
            print(
                f"ERROR: pack-cpfont QC stage=cpfont tier=standard failed -> {qc_out_dir}",
                file=sys.stderr,
            )
            return 1

        print(
            f"OK: Packed {len(written_all)} .cpfont v4 file(s) "
            f"({len(families)} family/families, {len(pt_sizes)} pt sizes, "
            f"qc=standard PASS -> {qc_out_dir}) -> {out_dir}"
        )
        return 0
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        print(f"ERROR: pack-cpfont failed: {exc}", file=sys.stderr)
        return 1


def _cmd_verify_proof(args: argparse.Namespace) -> int:
    try:
        recipe = config_io.read_recipe_file(args.recipe)
        exported_dir = Path(args.input_dir)
        out_dir = Path(args.out)
        sans_reg = exported_dir / "sans" / "InkcapSans-Regular.ttf"
        if sans_reg.is_file():
            base_ttf = sans_reg
        else:
            all_ttfs = sorted(exported_dir.rglob("*.ttf"))
            if not all_ttfs:
                raise FileNotFoundError(f"No exported TTFs found in {exported_dir}")
            base_ttf = all_ttfs[0]
        stage_fonts = ablation_runner.build_single_parameter_ablation_ladder(
            base_ttf,
            out_dir / "ablation_stages",
        )
        diff_paths = ablation_runner.generate_ablation_diffs(
            stage_fonts,
            out_dir / "ablation_diffs",
        )
        report = ablation_runner.run_tier3_visual_signoff(
            recipe=recipe,
            exported_dir=exported_dir,
            out_dir=out_dir,
            tier=str(args.tier),
            ablation_diff_paths=diff_paths,
        )
        print(
            f"OK: Tier {report['tier']} proof sheet ready -> {report['proof_sheet_path']} "
            f"(stages={len(report['ablation_stage_names'])}, "
            f"diff3proof={report['diff3proof_status']})"
        )
        return 0
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        print(f"ERROR: verify-proof failed: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning process exit status."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "recipe-validate":
        return _cmd_recipe_validate(args)
    if args.command == "fetch-audit":
        return _cmd_fetch_audit(args)
    if args.command == "patch-mono":
        return _cmd_patch_mono(args)
    if args.command == "patch-sans":
        return _cmd_patch_sans(args)
    if args.command == "patch-serif":
        return _cmd_patch_serif(args)
    if args.command == "export":
        return _cmd_export(args)
    if args.command == "qc":
        return _cmd_qc(args)
    if args.command == "pack-cpfont":
        return _cmd_pack_cpfont(args)
    if args.command == "verify-proof":
        return _cmd_verify_proof(args)
    if args.command == "badge-upgrade":
        try:
            recipe = config_io.read_recipe_file(args.recipe)
            result = badge_suite_builder.build_accessibility_badge_suite(
                exported_dir=Path(args.input_dir),
                proofs_dir=Path(args.proofs_dir),
                eval_kit_dir=Path(args.eval_kit_dir),
                out_dir=Path(args.out),
                recipe=recipe,
            )
            print(
                f"OK: badge-upgrade -> {args.out} "
                f"(badges={len(result.get('badge_files', []))})"
            )
            return 0
        except (OSError, ValueError, RuntimeError, NotImplementedError, yaml.YAMLError) as exc:
            print(f"ERROR: badge-upgrade failed: {exc}", file=sys.stderr)
            return 1
    if args.command == "live-verify":
        try:
            recipe = config_io.read_recipe_file(args.recipe)
            report = profile_visual_qa.render_multiprofile_proof_sheets(
                release_root=Path(args.release_root),
                out_dir=Path(args.out),
            )
            print(
                f"OK: live-verify ({recipe.brand_name}) -> {args.out} "
                f"(monotonic={report['monotonic_weight_passed']}, "
                f"vfs={report['variable_font_count']})"
            )
            return 0
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            print(f"ERROR: live-verify failed: {exc}", file=sys.stderr)
            return 1
    if args.command == "package-release":
        try:
            recipe = config_io.read_recipe_file(args.recipe)
            manifest = release_packager.build_release_bundle(
                exported_dir=Path(args.input_dir),
                release_root=Path(args.out),
                recipe=recipe,
                strict_cpfont_p03=not args.skip_cpfont_p03,
            )
            print(
                f"OK: package-release -> {args.out} "
                f"(zip_sha256={manifest['deterministic_zip_sha256']}, "
                f"parity={manifest['two_run_sha256_parity']})"
            )
            return 0
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            print(f"ERROR: package-release failed: {exc}", file=sys.stderr)
            return 1
    if args.command == "studio" and getattr(args, "input_dir", None) is not None:
        try:
            recipe = config_io.read_recipe_file(args.recipe)
            out_dir = Path(args.out) if args.out is not None else Path("build/eval_kit")
            summary = eval_kit_builder.build_perceptual_eval_kit(
                exported_dir=Path(args.input_dir),
                out_dir=out_dir,
                recipe=recipe,
                seed=int(getattr(args, "seed", 42)),
                proofs_dir=args.proofs_dir,
                ocr_model_path=getattr(args, "ocr_model", None),
            )
            ocr_status = summary["ocr_report"]["status"]
            jury_status = summary["jury_bundle"]["status"]
            prefix = "WARN" if jury_status == "sanity_gate_failed" else "OK"
            print(
                f"{prefix}: studio eval kit -> {out_dir} "
                f"(probes={len(summary['included_probe_ids'])}, "
                f"ocr={ocr_status}, jury={jury_status})"
            )
            return 0
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            print(f"ERROR: studio failed: {exc}", file=sys.stderr)
            return 1
    if args.command in ("grade", "studio"):
        try:
            recipe = config_io.read_recipe_file(args.recipe)
            tier = "studio" if args.command == "studio" else str(args.tier)
            out_dir = (
                Path(args.out)
                if getattr(args, "out", None) is not None
                else Path("build/grade") / tier
            )
            scorecard = harness_orchestrator.run_grade_tier(
                recipe=recipe, tier=tier, out_dir=out_dir
            )
            status = scorecard["gate_status"]
            print(
                f"{status}: grade tier={tier} fonts={scorecard['font_count']} "
                f"actions={len(scorecard['actions_ranked'])} -> {out_dir}"
            )
            return 1 if status == "FAIL" else 0
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            print(f"ERROR: {args.command} failed: {exc}", file=sys.stderr)
            return 1
    print(f"ERROR: Unknown command: {args.command}", file=sys.stderr)
    return 2
