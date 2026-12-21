# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.2] - 2026-12-21

### Fixed
- Fixed unescaped double quotes inside inline `style="..."` on `docs/inkcap_full_showcase.html` so `zero`, `tnum`, and `ss01` OpenType buttons and `VF Weight` / `VF Serif opsz` sliders properly update computed typography without flattening `<strong>`/`<h2>` weights.
- Renamed CI-built release archive in `.github/workflows/release.yml` to `inkcap-<tag>-source.zip` and attached the deterministic `inkcap-v1.0.2-fonts.zip` bundle containing all 60 compiled font binaries (42 TTFs + 18 `.cpfont`s) across all 5 device folders.
- Updated `docs/inkcap_full_showcase.html` profile weights (`390/660`, `420/700`, `460/730`) and SLSA provenance scorecard status (`verified_ci_slsa (v1.0.2)`).
- Enabled `liga` and `kern` by default in `src/inkcap/specimen_builder.py` and `docs/specimen_vector.html`, with `.active` and `aria-pressed="true"` state.
- Populated `#inspector-meta` immediately on load in `src/inkcap/specimen_builder.py` and `docs/specimen_vector.html`.
- Hardened `src/inkcap/release_validator.py:_validate_serif_space_widths()` to fail closed when `cmap`/`hmtx`/`head` tables are missing or `unitsPerEm <= 0`.
- Updated `src/inkcap/release_packager.py`, `docs/CERTIFICATION.md`, `SECURITY.md`, and `tests/contract/test_slice_12_release.py` to align with `actions/attest@v4` and `v1.0.2` assets.

### Added
- Crisp `docs/favicon.svg` and multi-size `docs/favicon.ico` linked across all three GitHub Pages HTML files (zero 404 console errors).

### Changed
- Upgraded `docs/index.html`, `docs/inkcap_full_showcase.html`, and `docs/specimen_vector.html` with OKLCH color tokens, dark-mode `color-scheme` support, `:focus-visible` outlines, `forced-colors` fallbacks, `prefers-reduced-motion` opacity fades, `text-wrap: balance`/`pretty`, and accessible `aria-pressed` toggle states.

## [1.0.1] - 2026-12-21

### Fixed
- Fixed a static profile bypass in `src/inkcap/release_packager.py` so all 4 release folders (including KOReader variable fonts) ship patched `-8.2°` Serif Italic/BoldItalic, `U+03CF`/`U+02BB`, custom glyphs, and legacy `kern` tables.
- Widened Serif `U+0020` and `U+00A0` word spaces to `240u` upright and `255u` italic across all Static, Variable (`opsz=12..28`), and `.cpfont` cuts, eliminating justified italic word-spacing collapse and enforcing `U+0020 > U+202F`.
- Synced `("k", "comma") = -24` kerning to both Static and Variable Serif cuts.
- Rebalanced the 1-bit optical weight ladder (`Carta 1300 390/660 < Xteink 420/700 < Kaleido 3 460/730`) for open counters and strong Bold contrast on 1-bit EPDs.
- Switched `.cpfont` v4 output filenames to canonical CrossPoint auto-discovery naming (`<Family>_<size>.cpfont`).

### Added
- Real-hardware contact sheets in `docs/images/` for Xteink X4 Pro (native 1:1 1-bit monochrome) and Kindle Paperwhite SE (300 PPI Carta 1300 + KOReader).
- Regression tests covering Serif space widening, `k,` kerning parity, and X4 Pro optical ladder/filename fixes (`tests/unit/test_kpw6_space_and_kern_fixes.py`, `tests/unit/test_x4_pro_fixes.py`).

### Changed
- Clarified 1-flavor-per-device Quick Install instructions and added Dark Mode `>= 12pt` guidance in `README.md`.
- Embedded the dual-device real-hardware showcase in `README.md` and `docs/index.html`.
- Scoped `.github/workflows/ci.yml` and `.github/workflows/pages.yml` to manual `workflow_dispatch` triggers.

## [1.0.0] - 2026-12-21

### Added
- Initial public open-source release of **Inkcap** by **BlueCogwheel**.
- Reproducible Python build, hinting, optical grading, QA, and deterministic release packaging pipeline under `src/inkcap/`.
- Contract test suite under `tests/contract/` covering upstream licensing, family patching, export DAG, `.cpfont` v4 generation, grading, studio, badge hygiene, release packaging, and live QA.
- Five e-ink device profiles in `recipes/default.yaml`: `xteink_vector`, `xteink_cpfont`, `carta_1300_static`, `kaleido_3_heavy`, and `koreader_variable`.
- GitHub Pages deployment (`.github/workflows/pages.yml`) serving all 12 official Shields.io endpoint JSON badges, the interactive showcase, and the vector specimen at `https://bluecogwheel.github.io/inkcap/`.
- GitHub Actions CI (`.github/workflows/ci.yml`) running `ruff`, `mypy`, and `pytest`.
- Tag-triggered release workflow (`.github/workflows/release.yml`) with deterministic `SOURCE_DATE_EPOCH` packaging, `SHA256SUMS.txt`, GitHub Release upload, and public-only `actions/attest@v4` SLSA build provenance attestation.
- Standard open-source governance files: `OFL.txt`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `.github/dependabot.yml`, PR template, and device/feature issue templates.

### Fixed
- Corrected GitHub Pages badge endpoint base URL from `inkcap.github.io` to `bluecogwheel.github.io` in `src/inkcap/badge_suite_builder.py` and generated badge strips.
- Verified UTF-8 encoding (`ensure_ascii=False`, `encoding="utf-8"`) for `glyphset_coverage.json` middle-dot (`·`) rendering.
- Upgraded public release provenance workflow from legacy `actions/attest-build-provenance@v2` to `actions/attest@v4` with least-privilege job-level permissions and a public-repository guard.
