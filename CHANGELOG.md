# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
