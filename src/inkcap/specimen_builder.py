"""Self-contained file://-safe HTML/SVG specimen showcase builder."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
from typing import Any

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

SPECIMEN_WATERFALL_PTS: tuple[int, ...] = tuple(range(8, 19))
EINK_DPI = 150
GSUB_BUDGET_BYTES = 48 * 1024
OT_FEATURE_TAGS: tuple[str, ...] = (
    "zero",
    "ss01",
    "smcp",
    "c2sc",
    "liga",
    "dlig",
    "tnum",
    "onum",
    "frac",
    "kern",
)
_INSPECTOR_CODEPOINTS: tuple[int, ...] = tuple(
    ord(ch) for ch in "AMIOabcdefgilmnpqrw01`ßẞ"
)
_MAX_EMBEDDED_PNGS = 6

_PROBE_PRESETS: dict[str, dict[str, str]] = {
    "sans_smcp_bold_prose": {
        "family": "'InkcapSansSpec', sans-serif",
        "text": (
            "The swift reader notices Il1O0, rn/m, cl/d, bdpq, fi/fl/ff. "
            "SMALL CAPS and Bold optical headroom next to Regular prose."
        ),
    },
    "serif_oblique_vs_cursive": {
        "family": "'InkcapSerifSpec', serif",
        "text": (
            "Oblique italic harmony: a f g d H e S k — "
            "Bonjour\u202f! Große Straße / GROẞE STRAẞE."
        ),
    },
    "mono_compacted_wide_10pt": {
        "family": "'InkcapMonoSpec', monospace",
        "text": "m w M W `0O1l` -> 10 pt compacted wide stems & 0123456789.",
    },
}


def _discover_ttfs(exported_dir: Path) -> list[Path]:
    root = Path(exported_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"Exported directory not found: {root}")
    ttfs = sorted(root.rglob("*.ttf"))
    if len(ttfs) != 12:
        raise ValueError(f"Expected exactly 12 TTF files in {root}, found {len(ttfs)}")
    return ttfs


def _font_meta_from_path(ttf_path: Path) -> tuple[str, str, int, str]:
    stem = ttf_path.stem.lower()
    if "bolditalic" in stem or "bold_italic" in stem or "bold-italic" in stem:
        weight, style = 700, "italic"
    elif "bold" in stem:
        weight, style = 700, "normal"
    elif "italic" in stem:
        weight, style = 400, "italic"
    else:
        weight, style = 400, "normal"

    if "serif" in stem:
        family_alias = "InkcapSerifSpec"
    elif "mono" in stem:
        family_alias = "InkcapMonoSpec"
    else:
        family_alias = "InkcapSansSpec"
    return family_alias, style, weight, ttf_path.name


def _extract_glyph_inspector_data(
    ttfs: list[Path],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    glyph_entries: list[dict[str, Any]] = []
    gsub_sizes: dict[str, int] = {}

    for ttf_path in ttfs:
        with TTFont(str(ttf_path)) as font:
            gsub_sizes[ttf_path.name] = len(font.getTableData("GSUB")) if "GSUB" in font else 0

    representative = next(
        (p for p in ttfs if "sans" in p.stem.lower() and "regular" in p.stem.lower()),
        ttfs[0],
    )
    with TTFont(str(representative)) as font:
        cmap = font.getBestCmap() or {}
        glyph_set = font.getGlyphSet()
        hmtx = font["hmtx"].metrics if "hmtx" in font else {}
        upm = int(font["head"].unitsPerEm) if "head" in font else 1000
        asc = int(font["hhea"].ascent) if "hhea" in font else 800
        desc = int(font["hhea"].descent) if "hhea" in font else -200
        x_height = int(getattr(font["OS/2"], "sxHeight", 500)) if "OS/2" in font else 500
        cap_height = int(getattr(font["OS/2"], "sCapHeight", 700)) if "OS/2" in font else 700

        seen: set[str] = set()
        for cp in _INSPECTOR_CODEPOINTS:
            gname = cmap.get(cp)
            if not gname or gname in seen or gname not in glyph_set:
                continue
            seen.add(gname)
            svg_pen = SVGPathPen(glyph_set)
            tpen = TransformPen(svg_pen, (1, 0, 0, -1, 0, 0))
            glyph_set[gname].draw(tpen)
            adv, lsb = hmtx.get(gname, (500, 0))
            glyph_entries.append(
                {
                    "char": chr(cp),
                    "codepoint": f"U+{cp:04X}",
                    "glyph_name": gname,
                    "advance_width": int(adv),
                    "lsb": int(lsb),
                    "upm": upm,
                    "ascent": asc,
                    "descent": desc,
                    "x_height": x_height,
                    "cap_height": cap_height,
                    "path_d": svg_pen.getCommands(),
                }
            )
    return glyph_entries, gsub_sizes


def _discover_pngs(proofs_dir: Path) -> list[Path]:
    root = Path(proofs_dir)
    if not root.is_dir():
        return []
    candidates = sorted(root.rglob("*.png"))
    preferred = [
        p for p in candidates if "nearest" in p.name.lower() or "4x" in p.name.lower()
    ]
    others = [p for p in candidates if p not in preferred]
    return (preferred + others)[:_MAX_EMBEDDED_PNGS]


def _encode_data_uri(path: Path, mime: str) -> str:
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _build_font_faces_css(ttfs: list[Path]) -> str:
    rules: list[str] = []
    for ttf_path in ttfs:
        family_alias, style, weight, _ = _font_meta_from_path(ttf_path)
        data_uri = _encode_data_uri(ttf_path, "font/ttf")
        rules.append(
            "@font-face {"
            f" font-family: '{family_alias}';"
            f" src: url('{data_uri}') format('truetype');"
            f" font-weight: {weight};"
            f" font-style: {style};"
            " font-display: block;"
            " }"
        )
    return "\n".join(rules)


def _build_waterfall_rows() -> str:
    rows: list[str] = []
    sample = "Hamburgefonstiv Il1O0 rn/m cl/d bdpq 0123456789 fi fl ff"
    for pt in SPECIMEN_WATERFALL_PTS:
        ppem = round(pt * EINK_DPI / 72)
        px = pt * 96.0 / 72.0
        rows.append(
            f'<div class="wf-row">'
            f'<span class="wf-meta">{pt} pt &middot; {px:.1f} px &middot; {ppem} ppem</span>'
            f'<span class="wf-sample" style="font-size:{pt}pt">{html.escape(sample)}</span>'
            f"</div>"
        )
    return "\n".join(rows)


def _build_png_cards(pngs: list[Path]) -> str:
    if not pngs:
        return '<p class="muted">No raster proof PNGs found in proofs directory.</p>'
    cards: list[str] = []
    for png_path in pngs:
        uri = _encode_data_uri(png_path, "image/png")
        label = html.escape(png_path.name)
        cards.append(
            f'<figure class="png-card">'
            f'<img src="{uri}" alt="{label}" style="image-rendering:pixelated">'
            f"<figcaption>{label}</figcaption>"
            f"</figure>"
        )
    return "\n".join(cards)


_DEFAULT_ACTIVE_OT = frozenset({"liga", "kern"})


def _build_ot_controls() -> str:
    css_vars = ", ".join(
        f'"{tag}" var(--ot-{tag}, {1 if tag in _DEFAULT_ACTIVE_OT else 0})'
        for tag in OT_FEATURE_TAGS
    )
    buttons = "\n".join(
        f'<button type="button" class="pill{" active" if tag in _DEFAULT_ACTIVE_OT else ""}" '
        f'data-ot="{tag}" aria-pressed="{"true" if tag in _DEFAULT_ACTIVE_OT else "false"}">'
        f"{tag}</button>"
        for tag in OT_FEATURE_TAGS
    )
    return (
        f'<div class="ot-controls">{buttons}</div>'
        f'<pre class="css-preview" id="ot-css-out">font-feature-settings: {css_vars};</pre>'
    )


def _build_initial_inspector_svg(glyphs: list[dict[str, Any]]) -> str:
    if not glyphs:
        return '<svg viewBox="0 -850 600 1100" width="220" height="220"></svg>'
    g = glyphs[0]
    path_d = html.escape(str(g["path_d"]))
    adv = int(g["advance_width"])
    x_h = int(g["x_height"])
    cap_h = int(g["cap_height"])
    x_max = adv + 40
    vw = max(adv + 120, 620)
    vh = cap_h + 380
    return (
        f'<svg id="inspector-svg" viewBox="-60 {-cap_h - 140} {vw + 48} {vh}" '
        f'width="260" height="260" aria-label="Glyph contour inspector">'
        f'<line x1="-40" y1="0" x2="{x_max}" y2="0" '
        f'stroke="var(--accent)" stroke-width="2" stroke-dasharray="8,6"/>'
        f'<text x="{x_max + 6}" y="8" font-size="28" fill="var(--accent)">base</text>'
        f'<line x1="-40" y1="{-x_h}" x2="{x_max}" y2="{-x_h}" '
        f'stroke="#6E6A61" stroke-width="2" stroke-dasharray="6,6"/>'
        f'<text x="{x_max + 6}" y="{-x_h + 8}" font-size="28" fill="#6E6A61">x</text>'
        f'<line x1="-40" y1="{-cap_h}" x2="{x_max}" y2="{-cap_h}" '
        f'stroke="#6E6A61" stroke-width="2" stroke-dasharray="6,6"/>'
        f'<text x="{x_max + 6}" y="{-cap_h + 8}" font-size="28" fill="#6E6A61">cap</text>'
        f'<path id="inspector-path" d="{path_d}" fill="currentColor" opacity="0.9"/>'
        f"</svg>"
    )


def _build_specimen_css(
    font_faces_css: str,
    ot_var_decls: str,
    ot_feature_expr: str,
) -> str:
    return f"""{font_faces_css}
:root {{
  color-scheme: light dark;
  --bg: oklch(0.967 0.008 85);
  --surface: oklch(0.935 0.011 85);
  --ink: oklch(0.220 0.006 85);
  --muted: oklch(0.455 0.009 85);
  --line: oklch(0.835 0.014 85);
  --accent: oklch(0.485 0.195 262);
  --accent-ink: oklch(0.985 0.003 85);
  {ot_var_decls};
}}
body[data-polarity="warm"] {{
  color-scheme: light;
  --bg: oklch(0.928 0.024 85); --surface: oklch(0.888 0.028 85);
  --ink: oklch(0.228 0.014 78); --muted: oklch(0.440 0.018 78);
  --line: oklch(0.790 0.028 80); --accent: oklch(0.455 0.180 262);
}}
body[data-polarity="dark"] {{
  color-scheme: dark;
  --bg: oklch(0.185 0.004 85); --surface: oklch(0.235 0.006 85);
  --ink: oklch(0.945 0.008 85); --muted: oklch(0.755 0.010 85);
  --line: oklch(0.365 0.008 85); --accent: oklch(0.695 0.145 258);
  --accent-ink: oklch(0.165 0.010 258);
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: clamp(1rem, 2.5vw, 1.75rem); background: var(--bg); color: var(--ink);
  font-family: 'InkcapSansSpec', sans-serif; line-height: 1.5;
  -webkit-font-smoothing: grayscale; -moz-osx-font-smoothing: grayscale;
  transition: background-color 150ms ease-out, color 150ms ease-out;
}}
h1, h2, h3 {{ text-wrap: balance; }}
p {{ text-wrap: pretty; }}
:where(button, a, input):focus-visible {{
  outline: 2px solid var(--accent); outline-offset: 2px;
}}
@media (forced-colors: active) {{
  .pill, .glyph-chip, .badge, .reading-frame, .png-card {{ border: 1px solid CanvasText; }}
  .pill.active, .glyph-chip.active {{ background: Highlight; color: HighlightText; }}
}}
@media (prefers-reduced-motion: reduce) {{
  body, .pill, .glyph-chip {{ transition: opacity 150ms ease-out !important; }}
}}
header {{
  display: flex; flex-wrap: wrap; gap: 12px; align-items: center;
  justify-content: space-between; border-bottom: 1px solid var(--line);
  padding-bottom: 14px; margin-bottom: 20px;
}}
.badges {{
  display: flex; gap: 8px; flex-wrap: wrap;
  font-variant-numeric: tabular-nums; font-size: 12px;
}}
.badge {{ padding: 4px 8px; border: 1px solid var(--line); background: var(--surface); }}
.toolbar, .ot-controls {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }}
.pill, .glyph-chip {{
  border: 1px solid var(--line); background: var(--surface); color: var(--ink);
  padding: 5px 10px; cursor: pointer; font: inherit; font-size: 13px;
}}
.pill.active {{ border-color: var(--accent); background: var(--accent); color: #fff; }}
section {{ margin: 24px 0; padding-top: 16px; border-top: 1px solid var(--line); }}
.reading-frame {{
  max-width: 480px; padding: 14px; border: 1px solid var(--line);
  background: var(--bg); font-feature-settings: {ot_feature_expr};
}}
.wf-row {{
  display: grid; grid-template-columns: 200px 1fr; gap: 12px;
  align-items: baseline; padding: 6px 0; border-bottom: 1px dashed var(--line);
}}
.wf-meta {{ font-variant-numeric: tabular-nums; font-size: 12px; color: var(--muted); }}
.wf-sample {{ font-feature-settings: {ot_feature_expr}; }}
.ghost-wrap {{
  display: grid; border: 1px solid var(--line); padding: 14px; background: var(--bg);
}}
.ghost-layer {{
  grid-area: 1 / 1; font-size: 42px; line-height: 1.15; margin: 0; mix-blend-mode: multiply;
}}
body[data-polarity="dark"] .ghost-layer {{ mix-blend-mode: screen; }}
.ghost-a {{ color: #1d4ed8; font-family: 'InkcapSansSpec', sans-serif; }}
.ghost-b {{
  color: #dc2626; font-family: 'InkcapSerifSpec', serif;
  font-style: italic; opacity: 0.7;
}}
.inspector-grid {{
  display: grid; grid-template-columns: 280px 1fr; gap: 18px; align-items: start;
}}
.glyph-list {{ display: flex; flex-wrap: wrap; gap: 6px; }}
.png-grid {{ display: flex; flex-wrap: wrap; gap: 14px; }}
.png-card {{
  margin: 0; border: 1px solid var(--line); padding: 8px; background: var(--surface);
}}
.png-card img {{ max-width: 100%; display: block; }}
.css-preview {{
  background: var(--surface); border: 1px solid var(--line);
  padding: 8px; font-size: 12px; white-space: pre-wrap; word-break: break-word;
}}
.ghost-legend {{
  display: flex; gap: 16px; font-size: 12px; color: var(--muted); margin-bottom: 8px;
}}
.glyph-chip.active {{ border-color: var(--accent); background: var(--accent); color: #fff; }}"""


def build_specimen_html(
    exported_dir: Path,
    proofs_dir: Path,
    out_path: Path,
) -> Path:
    """Build self-contained file://-safe specimen_vector.html with inline assets and inspector."""
    ttfs = _discover_ttfs(exported_dir)
    pngs = _discover_pngs(proofs_dir)
    glyph_entries, gsub_sizes = _extract_glyph_inspector_data(ttfs)

    font_faces_css = _build_font_faces_css(ttfs)
    waterfall_html = _build_waterfall_rows()
    png_cards_html = _build_png_cards(pngs)
    ot_controls_html = _build_ot_controls()
    inspector_svg_html = _build_initial_inspector_svg(glyph_entries)
    max_gsub = max(gsub_sizes.values(), default=0)
    ot_var_decls = "; ".join(
        f"--ot-{tag}: {1 if tag in _DEFAULT_ACTIVE_OT else 0}" for tag in OT_FEATURE_TAGS
    )
    ot_feature_expr = ", ".join(
        f'"{tag}" var(--ot-{tag}, {1 if tag in _DEFAULT_ACTIVE_OT else 0})'
        for tag in OT_FEATURE_TAGS
    )
    initial_meta = ""
    if glyph_entries:
        g0 = glyph_entries[0]
        initial_meta = (
            f'{html.escape(str(g0["glyph_name"]))} {html.escape(str(g0["codepoint"]))}'
            f' | adv={g0["advance_width"]} | lsb={g0["lsb"]}'
        )
    css_text = _build_specimen_css(font_faces_css, ot_var_decls, ot_feature_expr)
    glyph_json = json.dumps(glyph_entries).replace("</", "<\\/")
    presets_json = json.dumps(_PROBE_PRESETS).replace("</", "<\\/")
    tags_json = json.dumps(list(OT_FEATURE_TAGS))

    glyph_chips = "\n".join(
        f'<button type="button" class="glyph-chip{" active" if i == 0 else ""}" data-idx="{i}">'
        f'{html.escape(g["char"])}</button>'
        for i, g in enumerate(glyph_entries)
    )

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Inkcap E-Ink Type Specimen</title>
<link rel="icon" href="./favicon.svg" type="image/svg+xml">
<link rel="icon" href="./favicon.ico" sizes="32x32">
<style>
{css_text}
</style>
</head>
<body data-polarity="paper">
<header>
  <div>
    <h1 style="margin:0;font-size:22px;">Inkcap E-Ink Type Specimen</h1>
    <div style="font-size:13px;color:var(--muted);">
      Self-contained file:// specimen &middot; grayscale smoothing &middot; 150 DPI Xteink ladder
    </div>
  </div>
  <div class="badges">
    <span class="badge">{len(ttfs)} TTF cuts embedded</span>
    <span class="badge">{len(pngs)} inline PNG proofs</span>
    <span class="badge">GSUB max {max_gsub} B / {GSUB_BUDGET_BYTES} B</span>
  </div>
</header>

<div class="toolbar">
  <button type="button" class="pill active" data-polarity-btn="paper">Paper #F6F4EF</button>
  <button type="button" class="pill" data-polarity-btn="warm">Warm #EFE7D6</button>
  <button type="button" class="pill" data-polarity-btn="dark">Dark E-Ink #1E1E1C</button>
  <button type="button" class="pill" data-preset="sans_smcp_bold_prose">
    Probe: Sans smcp/Bold
  </button>
  <button type="button" class="pill" data-preset="serif_oblique_vs_cursive">
    Probe: Serif Oblique
  </button>
  <button type="button" class="pill" data-preset="mono_compacted_wide_10pt">
    Probe: Mono 10pt
  </button>
</div>

<section>
  <h2>OpenType Toggles (Cascade-Safe)</h2>
  {ot_controls_html}
  <div class="reading-frame" id="probe-sample">
    The swift reader notices Il1O0, rn/m, cl/d, bdpq, fi/fl/ff at 480px width.
    FR: Bonjour&nbsp;!&thinsp;DE: Straße / STRAẞE. 0123456789.
  </div>
</section>

<section>
  <h2>Full Character Set &amp; IRL Book Reading Passage</h2>
  <div class="reading-frame" style="margin-top:0.5rem;">
    <div style="font-size:11px;color:var(--muted);margin-bottom:0.25rem;">
      Inkcap Sans Regular
    </div>
    <p style="margin:0 0 0.5rem;font-family:'InkcapSansSpec',sans-serif;word-break:break-word;">
      ABCDEFGHIJKLMNOPQRSTUVWXYZ &middot; abcdefghijklmnopqrstuvwxyz &middot; 0123456789<br>
      !@#$%^&amp;*()-_=+[]{{}}|;:'&quot;,.&lt;&gt;/?`~
      &laquo;&raquo; &ldquo;&rdquo; &lsquo;&rsquo; &mdash; &ndash; &hellip;
      &iquest;&iexcl; &euro; &pound;<br>
      &Agrave;&Acirc;&Auml;&Ccedil;&Eacute;&Egrave;&Ecirc;&Euml;
      &Icirc;&Iuml;&Ocirc;&Ouml;&Ugrave;&Ucirc;&Uuml;&Yuml;
      &agrave;&acirc;&auml;&ccedil;&eacute;&egrave;&ecirc;&euml;
      &icirc;&iuml;&ocirc;&ouml;&ugrave;&ucirc;&uuml;&yuml; &szlig; &#7838;
    </p>
    <p style="margin:0 0 1rem;font-family:'InkcapSansSpec',sans-serif;">
      &ldquo;The quick brown fox jumps over 13 lazy dogs,&rdquo; she read calmly at 07:45.
      Rain tapped softly against the library window while dusk settled over the harbor;
      chapter 42 felt effortless, crisp, and quiet on matte e-ink paper, even with French
      (&laquo;&nbsp;Caf&eacute; cr&egrave;me&nbsp;&raquo;) and German
      (Stra&szlig;e / STRA&#7838;E) words mixed in.
    </p>
    <div style="font-size:11px;color:var(--muted);margin-bottom:0.25rem;">
      Inkcap Serif Regular &amp; Italic
    </div>
    <p style="margin:0 0 1rem;font-family:'InkcapSerifSpec',serif;">
      &ldquo;The quick brown fox jumps over 13 lazy dogs,&rdquo; she read calmly at 07:45.
      <em>Rain tapped softly against the library window while dusk settled over the harbor;</em>
      chapter 42 felt effortless, crisp, and quiet on matte e-ink paper, even with French
      (&laquo;&nbsp;Caf&eacute; cr&egrave;me&nbsp;&raquo;) and German
      (Stra&szlig;e / STRA&#7838;E) words mixed in.
    </p>
    <div style="font-size:11px;color:var(--muted);margin-bottom:0.25rem;">
      Inkcap Mono Regular
    </div>
    <p style="margin:0;font-family:'InkcapMonoSpec',monospace;font-size:10.5pt;">
      ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz 0123456789<br>
      def score_glyph(id_0: int, l1: float) -&gt; bool:
      return (id_0 != 0) &amp;&amp; (l1 &lt;= 1.0) # `ok` [] {{}}
    </p>
  </div>
</section>

<section>
  <h2>8&ndash;18 pt Waterfall (150 DPI ppem)</h2>
  {waterfall_html}
</section>

<section>
  <h2>Ghost Overlay Compare (Multiply)</h2>
  <div class="ghost-legend">
    <span><strong style="color:#1d4ed8;">&#9632;</strong> Inkcap Sans Regular</span>
    <span><strong style="color:#dc2626;">&#9632;</strong> Inkcap Serif Italic</span>
  </div>
  <div class="ghost-wrap">
    <p class="ghost-layer ghost-a">Hamburgefonstiv afg</p>
    <p class="ghost-layer ghost-b">Hamburgefonstiv afg</p>
  </div>
</section>

<section>
  <h2>SVG Glyph Contour Inspector</h2>
  <div class="inspector-grid">
    <div>
      {inspector_svg_html}
      <div id="inspector-meta"
           style="font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums;">{initial_meta}</div>
    </div>
    <div class="glyph-list">{glyph_chips}</div>
  </div>
</section>

<section>
  <h2>Inline Nearest-Neighbor E-Ink Proofs</h2>
  <div class="png-grid">{png_cards_html}</div>
</section>

<script id="glyph-data" type="application/json">{glyph_json}</script>
<script>
const glyphs = JSON.parse(document.getElementById('glyph-data').textContent || '[]');
const presets = {presets_json};
const otTags = {tags_json};
const otState = {{ liga: 1, kern: 1 }};
document.querySelectorAll('[data-polarity-btn]').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.body.dataset.polarity = btn.dataset.polarityBtn;
    document.querySelectorAll('[data-polarity-btn]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
  }});
}});
document.querySelectorAll('[data-preset]').forEach(btn => {{
  btn.addEventListener('click', () => {{
    const p = presets[btn.dataset.preset];
    if (!p) return;
    const sample = document.getElementById('probe-sample');
    sample.style.fontFamily = p.family;
    sample.textContent = p.text;
    document.querySelectorAll('[data-preset]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
  }});
}});
document.querySelectorAll('[data-ot]').forEach(btn => {{
  btn.addEventListener('click', () => {{
    const tag = btn.dataset.ot;
    otState[tag] = otState[tag] ? 0 : 1;
    document.documentElement.style.setProperty('--ot-' + tag, String(otState[tag]));
    btn.classList.toggle('active', otState[tag] === 1);
    btn.setAttribute('aria-pressed', otState[tag] === 1 ? 'true' : 'false');
    const expr = otTags.map(t => '"' + t + '" ' + (otState[t] || 0)).join(', ');
    document.getElementById('ot-css-out').textContent = 'font-feature-settings: ' + expr + ';';
  }});
}});
document.querySelectorAll('.glyph-chip').forEach(chip => {{
  chip.addEventListener('click', () => {{
    const g = glyphs[Number(chip.dataset.idx)];
    if (!g) return;
    document.querySelectorAll('.glyph-chip').forEach(c => c.classList.remove('active'));
    chip.classList.add('active');
    document.getElementById('inspector-path').setAttribute('d', g.path_d);
    document.getElementById('inspector-meta').textContent =
      g.glyph_name + ' ' + g.codepoint + ' | adv=' + g.advance_width + ' | lsb=' + g.lsb;
  }});
}});
</script>
</body>
</html>
"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(doc, encoding="utf-8")
    return target
