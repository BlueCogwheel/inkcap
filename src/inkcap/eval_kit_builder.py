"""Perceptual evaluation kit builder: Layer 1 crops, Layer 2 blind EPUBs, Layer 3 checklist."""

from __future__ import annotations

import html
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from inkcap import ocr_margin_probe, ocr_model_provisioner, perceptual_eval, specimen_builder
from inkcap.config_io import write_json_report
from inkcap.recipe import BuildRecipe

MNREAD_60_CHAR_SENTENCES: tuple[str, ...] = (
    "The quick reader moves steadily down each crisp line of text",
    "Soft matte paper light stays calm across a long quiet night",
    "Clear open counters help every small letter stand well apart",
)

CONFUSABLE_STRIPS: tuple[str, ...] = ocr_margin_probe.DEFAULT_CONFUSABLE_STRIPS
EINK_DPI = 150


def render_layer3_hardware_checklist(out_path: Path) -> Path:
    """Render Layer 3 physical e-ink hardware evaluation checklist Markdown."""
    content = """# Layer 3 Physical E-Ink Hardware Evaluation Checklist

Do not sign off fonts solely on glossy backlit LCD screens. Evaluate final packs on
reflective e-ink hardware (Xteink X4 / Kindle).

## Macro Photography Protocol
- [ ] Mount camera on a stable stand at fixed focus and **locked exposure** (manual ISO/shutter).
- [ ] Capture paired frames at **0% front-light** (ambient diffuse light only).
- [ ] Capture paired frames at **50% front-light** using identical exposure settings.
- [ ] Include both candidate packs side-by-side without revealing family names.

## 10-Page Partial-Refresh Ghosting Check
- [ ] Turn **10 consecutive pages** using partial refresh only (no forced full flash).
- [ ] Inspect clear margins and open counters (`o`, `e`, `a`) for retained ghost strokes.

## 6 Atomic Yes/No Visual Checks
- [ ] 1. Are `I`, `l`, `1`, `O`, `0` immediately distinct at 10-12 pt? (Yes / No)
- [ ] 2. Do `rn` vs `m` and `cl` vs `d` stay cleanly separated? (Yes / No)
- [ ] 3. Are Bold headings unmistakably heavier than Regular without filling counters? (Yes / No)
- [ ] 4. Do Serif oblique italics read clearly against upright Roman prose? (Yes / No)
- [ ] 5. Is the baseline steady across flat and rounded glyphs with zero wobble? (Yes / No)
- [ ] 6. Are full-page paragraphs free of distracting whitespace rivers at 480px? (Yes / No)

## Dark-Mode Inversion & Xteink SD Layout Notes
- [ ] Dark-mode polarity check: use **Inkcap Sans >= 10pt** as primary dark-mode body cut with
  **`stemDarkening=false`** (avoid Serif as default dark-mode body cut with `stemDarkening=true`).
- [ ] CrossPoint SD shadowing warning: verify `/.fonts` vs `/fonts` path shadowing before testing,
  and **never co-locate `.cpfont` and `.ttf`** inside the same Xteink SD folder.

## Benedetto (2013) 6-Item Visual Fatigue Scale (VFS)
Rate each item 1 (none) to 10 (severe) after >= 60 min sustained reading (with BPS checks):
- [ ] Eye strain: ___ / 10
- [ ] Blurred vision: ___ / 10
- [ ] Dryness / irritation: ___ / 10
- [ ] Headache / temple pressure: ___ / 10
- [ ] Difficulty maintaining focus: ___ / 10
- [ ] Overall visual comfort degradation: ___ / 10
"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _group_fonts_by_family(exported_dir: Path) -> dict[str, list[Path]]:
    """Group discovered TTFs by family key (sans, serif, mono, or parent folder)."""
    root = Path(exported_dir)
    if not root.is_dir():
        return {}
    groups: dict[str, list[Path]] = {}
    for ttf in sorted(root.rglob("*.ttf")):
        stem = ttf.stem.lower()
        if "serif" in stem:
            key = "serif"
        elif "mono" in stem:
            key = "mono"
        elif "sans" in stem:
            key = "sans"
        else:
            key = ttf.parent.name.lower() or "default"
        groups.setdefault(key, []).append(ttf)
    return groups


def _pick_representative_ttf(family_groups: dict[str, list[Path]]) -> Path:
    """Pick the primary Regular TTF for Layer 1 crop rendering."""
    for fam in ("sans", "serif", "mono"):
        paths = family_groups.get(fam, [])
        regular = next((p for p in paths if "regular" in p.stem.lower()), None)
        if regular is not None:
            return regular
        if paths:
            return paths[0]
    for paths in family_groups.values():
        if paths:
            return paths[0]
    raise FileNotFoundError("No TTF font files available to render Layer 1 crops")


def _generate_layer1_crops(
    font_path: Path,
    crops_dir: Path,
    pt_size: int = 11,
) -> list[tuple[str, Path]]:
    """Render 3x nearest-neighbor confusable crop strips using the compiled TTF."""
    crops_dir.mkdir(parents=True, exist_ok=True)
    normal_strips: list[tuple[str, Path]] = []
    px_size = max(12, round(pt_size * EINK_DPI / 72))
    pil_font = ImageFont.truetype(str(font_path), size=px_size)

    for idx, text in enumerate(CONFUSABLE_STRIPS):
        safe_name = f"strip_{idx:02d}"
        bbox = pil_font.getbbox(text)
        text_w = max(80, int(bbox[2] - bbox[0]))
        text_h = max(20, int(bbox[3] - bbox[1]))
        pad_x, pad_y = 10, 8
        base_img = Image.new("RGB", (text_w + 2 * pad_x, text_h + 2 * pad_y), color=(246, 244, 239))
        draw = ImageDraw.Draw(base_img)
        draw.text(
            (pad_x - int(bbox[0]), pad_y - int(bbox[1])),
            text,
            fill=(30, 30, 28),
            font=pil_font,
        )

        upscaled = base_img.resize(
            (base_img.width * 3, base_img.height * 3), Image.Resampling.NEAREST
        )
        normal_path = crops_dir / f"{safe_name}_normal_3x.png"
        upscaled.save(normal_path, format="PNG")
        normal_strips.append((text, normal_path))

        upside_down = upscaled.rotate(180)
        upside_down.save(crops_dir / f"{safe_name}_180deg_3x.png", format="PNG")

        squint = upscaled.filter(ImageFilter.GaussianBlur(radius=1.2))
        squint.save(crops_dir / f"{safe_name}_squint_3x.png", format="PNG")

    return normal_strips


def _font_weight_style(ttf_path: Path) -> tuple[int, str]:
    stem = ttf_path.stem.lower()
    if "bolditalic" in stem or "bold_italic" in stem or "bold-italic" in stem:
        return 700, "italic"
    if "bold" in stem:
        return 700, "normal"
    if "italic" in stem:
        return 400, "italic"
    return 400, "normal"


_BLIND_NAME_PATTERNS: tuple[tuple[str, str], ...] = (
    ("Inkcap Sans", "Candidate Sample"),
    ("Inkcap Serif", "Candidate Sample"),
    ("Inkcap Mono", "Candidate Sample"),
    ("Inkcap", "Candidate"),
)


def _sanitize_blind_text(text: str) -> str:
    cleaned = text
    for needle, replacement in _BLIND_NAME_PATTERNS:
        cleaned = cleaned.replace(needle, replacement)
    return cleaned


def _write_blind_epub(
    epub_path: Path,
    sample_label: str,
    probe_manifest: list[dict[str, Any]],
    font_paths: list[Path],
) -> None:
    """Write a valid EPUB 3 ZIP with uncompressed mimetype first and embedded blind TTFs."""
    epub_path.parent.mkdir(parents=True, exist_ok=True)
    safe_label = html.escape(sample_label)

    # Anonymize embedded font filenames so neither ZIP entries nor CSS leak family names.
    embedded_fonts: list[tuple[str, bytes, int, str]] = []
    for idx, fpath in enumerate(sorted(font_paths)):
        weight, style = _font_weight_style(fpath)
        zip_name = f"font_{idx:02d}.ttf"
        embedded_fonts.append((zip_name, fpath.read_bytes(), weight, style))

    font_manifest_items = "\n".join(
        f'    <item id="f{idx}" href="fonts/{zip_name}" media-type="font/ttf"/>'
        for idx, (zip_name, _, _, _) in enumerate(embedded_fonts)
    )
    font_face_css = "\n".join(
        "@font-face {"
        f" font-family: 'BlindSample';"
        f" src: url('fonts/{zip_name}') format('truetype');"
        f" font-weight: {weight};"
        f" font-style: {style};"
        " }"
        for zip_name, _, weight, style in embedded_fonts
    )

    probe_sections = "\n".join(
        f"<section id=\"probe-{idx + 1}\">"
        f"<h2>Probe {idx + 1}</h2>"
        f"<p>{html.escape(_sanitize_blind_text(str(p.get('description', ''))))}</p>"
        f"<p>Glyphs: {html.escape(' '.join(p.get('glyphs', [])))}</p></section>"
        for idx, p in enumerate(probe_manifest)
    )
    mnread_html = "\n".join(
        f"<p>{html.escape(line)}</p>" for line in MNREAD_60_CHAR_SENTENCES
    )
    confusable_html = html.escape("  ".join(CONFUSABLE_STRIPS))

    chapter_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="en" lang="en">
<head><title>{safe_label}</title><link rel="stylesheet" href="styles.css"/></head>
<body>
  <main id="main">
  <section epub:type="bodymatter chapter" role="doc-chapter">
  <h1>{safe_label}</h1>
  {probe_sections}
  <section id="mnread"><h2>MNREAD 60-Character Ladder</h2>{mnread_html}</section>
  <section id="confusables"><h2>Confusable Strip</h2><p>{confusable_html}</p></section>
  <section id="multilingual"><h2>Multilingual Microtypography</h2>
    <p>EN: &#8220;Quoted &#8216;nested&#8217; dash &#8212; figure 0123456789.&#8221;</p>
    <p>FR: Bonjour&#x202F;! Vous lisez &#x00AB;&#x202F;un texte clair&#x202F;&#x00BB;&#x202F;?</p>
    <p>DE: Gro&#x00DF;e Stra&#x00DF;e / GRO&#x1E9E;E STRA&#x1E9E;E.</p>
  </section>
  </section>
  </main>
</body>
</html>
"""
    nav_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="en" lang="en">
<head><title>Navigation</title></head>
<body>
  <nav epub:type="toc" role="doc-toc">
    <h1>Contents</h1>
    <ol>
      <li><a href="chapter.xhtml">{safe_label}</a></li>
    </ol>
  </nav>
  <nav epub:type="landmarks" hidden="">
    <h2>Landmarks</h2>
    <ol>
      <li><a epub:type="bodymatter" href="chapter.xhtml#main">Start of Content</a></li>
    </ol>
  </nav>
</body>
</html>
"""
    uid_suffix = f"{sample_label[-2:]:0>12}"
    content_opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid" xml:lang="en">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:00000000-0000-4000-8000-{uid_suffix}</dc:identifier>
    <dc:title>{safe_label}</dc:title>
    <dc:language>en</dc:language>
    <meta property="dcterms:modified">2026-12-21T00:00:00Z</meta>
    <meta property="schema:accessMode">textual</meta>
    <meta property="schema:accessModeSufficient">textual</meta>
    <meta property="schema:accessibilityFeature">structuralNavigation</meta>
    <meta property="schema:accessibilityFeature">displayTransformability</meta>
    <meta property="schema:accessibilityHazard">none</meta>
    <meta property="schema:accessibilitySummary">Reflowable text-only blind typography
      evaluation sample with embedded fonts and structural navigation.</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="chapter.xhtml" media-type="application/xhtml+xml"/>
    <item id="css" href="styles.css" media-type="text/css"/>
{font_manifest_items}
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>
"""
    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""
    styles_css = (
        f"{font_face_css}\n"
        "body { font-family: 'BlindSample', serif; line-height: 1.35; margin: 1em; }\n"
    )

    with zipfile.ZipFile(epub_path, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            container_xml.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/content.opf",
            content_opf.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            nav_xhtml.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/chapter.xhtml",
            chapter_xhtml.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/styles.css",
            styles_css.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        for zip_name, font_bytes, _, _ in embedded_fonts:
            zf.writestr(
                f"OEBPS/fonts/{zip_name}",
                font_bytes,
                compress_type=zipfile.ZIP_DEFLATED,
            )


DEFAULT_UPSTREAM_FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "sans": (
        "atkinson-hyperlegible-next/AtkinsonHyperlegibleNext-Regular.ttf",
        "noto-sans-fallback/NotoSans-Regular.ttf",
    ),
    "serif": (
        "literata/Literata-Regular.ttf",
        "noto-serif-fallback/NotoSerif-Regular.ttf",
    ),
    "mono": (
        "atkinson-hyperlegible-next-mono/AtkinsonHyperlegibleMono-Regular.ttf",
    ),
}


def _find_upstream_baseline_ttfs(upstream_dir: Path) -> dict[str, Path]:
    """Locate cached upstream Regular TTFs per family for candidate-vs-upstream jury pairs."""
    root = Path(upstream_dir)
    found: dict[str, Path] = {}
    if not root.is_dir():
        return found
    for fam, rel_paths in DEFAULT_UPSTREAM_FONT_CANDIDATES.items():
        for rel in rel_paths:
            candidate = root / rel
            if candidate.is_file():
                found[fam] = candidate
                break
    return found


def build_perceptual_eval_kit(
    exported_dir: Path,
    out_dir: Path,
    recipe: BuildRecipe,
    seed: int = 42,
    proofs_dir: Path | None = None,
    ocr_model_path: Path | None = None,
    upstream_dir: Path | None = None,
) -> dict[str, Any]:
    """Generate Layer 1 crops, Layer 2 blind EPUB pair, Layer 3 checklist, and studio bundle."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    effective_proofs_dir = Path(proofs_dir) if proofs_dir is not None else Path("build/proofs")
    effective_upstream_dir = (
        Path(upstream_dir) if upstream_dir is not None else Path("cache/upstream")
    )

    family_groups = _group_fonts_by_family(Path(exported_dir))
    representative_ttf = _pick_representative_ttf(family_groups)

    probe_manifest = perceptual_eval.build_family_probe_manifest(recipe, seed=seed)
    included_probe_ids = [item["probe_id"] for item in probe_manifest]

    available_families = sorted(family_groups.keys()) or sorted(recipe.families.keys())
    assignment = perceptual_eval.build_blind_assignment(available_families, seed=seed)

    # Order the two blind EPUB samples strictly by their randomized opaque assignment labels.
    ordered_by_label = sorted(assignment.items(), key=lambda kv: kv[1])
    sample_01_family = ordered_by_label[0][0]
    sample_02_family = ordered_by_label[1][0] if len(ordered_by_label) > 1 else sample_01_family

    crops_dir = target_dir / "crops"
    normal_strips: list[tuple[str, Path]] = []
    for fam_key, fam_paths in sorted(family_groups.items()):
        fam_ttf = next((p for p in fam_paths if "regular" in p.stem.lower()), fam_paths[0])
        fam_strips = _generate_layer1_crops(fam_ttf, crops_dir / fam_key)
        normal_strips.extend((f"{fam_key}:{label}", path) for label, path in fam_strips)

    upstream_crops_dir = crops_dir / "upstream"
    upstream_ttfs = _find_upstream_baseline_ttfs(effective_upstream_dir)
    for fam_key, upstream_ttf in sorted(upstream_ttfs.items()):
        _generate_layer1_crops(upstream_ttf, upstream_crops_dir / fam_key)

    resolved_model_path = ocr_model_path
    resolved_dict_path: Path | None = None
    if resolved_model_path is None:
        cached_model, cached_dict = ocr_model_provisioner.resolve_cached_ocr_assets(
            Path("cache/models")
        )
        if cached_model is not None:
            resolved_model_path = cached_model
            resolved_dict_path = cached_dict
    else:
        candidate_dict = Path(resolved_model_path).parent / ocr_model_provisioner.DICT_FILENAME
        if candidate_dict.is_file():
            resolved_dict_path = candidate_dict

    ocr_report = ocr_margin_probe.run_ctc_margin_probe(
        strip_images=normal_strips,
        model_path=resolved_model_path,
        dict_path=resolved_dict_path,
    )
    jury_bundle = perceptual_eval.write_colab_jury_runner(
        out_dir=target_dir / "jury",
        probe_manifest=probe_manifest,
        crops_dir=crops_dir,
        upstream_crops_dir=upstream_crops_dir if upstream_ttfs else None,
    )

    specimen_path = specimen_builder.build_specimen_html(
        exported_dir=Path(exported_dir),
        proofs_dir=effective_proofs_dir,
        out_path=target_dir / "specimen_vector.html",
    )

    sample_01 = target_dir / "Sample-01.epub"
    sample_02 = target_dir / "Sample-02.epub"
    _write_blind_epub(
        sample_01, "Sample-01", probe_manifest, family_groups.get(sample_01_family, [])
    )
    _write_blind_epub(
        sample_02, "Sample-02", probe_manifest, family_groups.get(sample_02_family, [])
    )

    checklist_path = render_layer3_hardware_checklist(target_dir / "HARDWARE_EVAL_CHECKLIST.md")

    blind_key = {
        "seed": int(seed),
        "sample_paths": [sample_01.name, sample_02.name],
        "sample_mapping": {
            "Sample-01.epub": sample_01_family,
            "Sample-02.epub": sample_02_family,
        },
        "included_probe_ids": included_probe_ids,
        "assignment": assignment,
    }
    blind_key_path = write_json_report(target_dir / "blind_key.json", blind_key)

    summary: dict[str, Any] = {
        "brand_name": recipe.brand_name,
        "seed": int(seed),
        "sample_paths": [str(sample_01), str(sample_02)],
        "blind_key_path": str(blind_key_path),
        "checklist_path": str(checklist_path),
        "specimen_path": str(specimen_path),
        "included_probe_ids": included_probe_ids,
        "ocr_crop_font": str(representative_ttf),
        "ocr_probe": ocr_report,
        "ocr_report": ocr_report,
        "jury_bundle": jury_bundle,
    }
    write_json_report(target_dir / "eval_kit_report.json", summary)
    return summary
