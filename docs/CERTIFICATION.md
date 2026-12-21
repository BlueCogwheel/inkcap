# Inkcap Accessibility & Certification Self-Attestation

> Inkcap publishes automated conformance measurements and reproducible test artifacts against open typography and legibility specifications (OpenType, OTS, GF_Latin_Core, DIN 1450, ISO 15008, ISO 9241-303). These are transparent self-attestations verifiable from local build logs and scripts, not third-party certifications or clinical endorsements.

## Badge Scorecard

| Badge | Label | Message | Color |
| :--- | :--- | :--- | :--- |
| `build_ci.json` | build & test | PASS (12 cuts) | `brightgreen` |
| `fontspector_qa.json` | fontspector qa | 0 FAIL / 0 WARN | `brightgreen` |
| `ots_sanitize.json` | ots sanitize | PASS (cached) | `brightgreen` |
| `glyphset_coverage.json` | glyphset | GF_Latin_Core · 279-393 langs | `brightgreen` |
| `legibility_measured.json` | DIN 1450 / ISO 15008 / ISO 9241-303 | measured (cached) | `brightgreen` |
| `wcag_text_spacing.json` | WCAG 2.2 SC 1.4.12 | text-spacing PASS | `brightgreen` |
| `epub_accessibility.json` | EPUB A11y 1.1 | EPUBCheck:PASS / Ace:PASS | `brightgreen` |
| `eink_optical_sharpness.json` | e-ink optical sharpness | 3x Laplacian 1294.4 (1.01x vs base) | `brightgreen` |
| `device_matrix.json` | device matrix | 5 profiles | `brightgreen` |
| `license_ofl.json` | license | OFL-1.1 | `brightgreen` |
| `wording_firewall.json` | wording firewall | PASS | `brightgreen` |
| `ci_slsa.json` | slsa provenance | verified_ci_slsa (v1.0.2) | `brightgreen` |

## Standards & Exact Issuing Organisms

| Standard / Program | Exact Issuing Organism | Scope | Safe Wording |
| :--- | :--- | :--- | :--- |
| DIN 1450 | DIN (Deutsches Institut fuer Normung) | Legibility criteria | Measured against DIN 1450 criteria |
| ISO 15008 & ISO 9241-303 | ISO | Visual display ergonomics | Measured against ISO 15008 / ISO 9241-303 principles |
| WCAG 2.2 SC 1.4.12 | W3C WAI | Text-spacing resilience | Tested for WCAG 2.2 SC 1.4.12 text-spacing resilience |
| EPUB Accessibility 1.1 | W3C | EPUB structure & metadata | Test EPUBs validated against EPUB Accessibility 1.1 |
| EPUBCheck | DAISY Consortium (for W3C) | Technical EPUB validity | Test EPUBs checked with EPUBCheck |
| Ace by DAISY | DAISY Consortium | Automated EPUB accessibility | Test EPUBs checked with Ace by DAISY |
| EN 301 549 / EAA (Directive (EU) 2019/882) | ETSI, CEN & CENELEC (European Commission mandate) | EU ICT & e-books | Supports EN 301 549 / EAA-ready EPUB workflows |
| OpenType / ISO/IEC 14496-22 | ISO/IEC & Microsoft/Adobe | Binary font tables | Passes OpenType / OFF structural checks |
| OTS | Google / Mozilla | Parser safety (validate-only) | OTS sanitized (validate-only) |
| GF_Latin_Core | Google Fonts | 319-324 codepoint coverage tier | GF_Latin_Core + verified hyperglot languages |
| OFL-1.1 | SIL International | Font license | Licensed under SIL OFL-1.1 |
| E-Ink Optical Sharpness | Inkcap Project | 3x Laplacian sharpness metric | Measured 3x crop optical sharpness |
| SLSA Provenance | OpenSSF / Linux Foundation (via GitHub / Sigstore) | Build provenance attestation | Verified via `actions/attest@v4` on public tagged releases |

## Fontspector E-Ink Profile Override Justifications

- Total cuts audited: `12`
- Fontspector result: `0 FAIL / 0 WARN`
- Deliberate override count: `33` (alt_caron=6, contour_count=8, opentype/STAT/ital_axis=3, opentype/monospace=4, soft_hyphen=12)

| Excluded Check ID | Scope | Justification |
| :--- | :--- | :--- |
| `soft_hyphen` | 12 cuts | U+00AD is intentionally retained for Kobo and French soft hyphenation. |
| `opentype/STAT/ital_axis` | 12 cuts | Static RIBBI cuts omit STAT tables to preserve legacy Kindle/Kobo loaders. |
| `iso15008/stem_width` | iso15008 profile | Known Fontspector ceiling bug at 0.82 falsely flags valid e-ink stems. |
| `opentype/monospace` | 4 Mono cuts | Valid hmtx kept (fonttools#3014): 28 marks + U+00AD stay width 0; uni202F=569. |
| `alt_caron` | 6 cuts | Decomposed dcaron/tcaron outlines require manual visual check (no automated fix). |
| `contour_count` | 8 Sans/Serif cuts | False-positive heuristic on unencoded small-cap/alternate glyphs exposed by post 2.0. |

## Live Verification Summary

- Hyperglot language range: `279-393` (`ran`)
- Shaperglot shaping check: `passed`
- WCAG 2.2 SC 1.4.12 clipping risks: `0` (`PASS`)
- EPUBCheck: `PASS` | Ace by DAISY: `PASS` (`2` EPUB(s))
- E-Ink 3x Optical Sharpness Laplacian variance: `1294.42` (`measured`)

## Research & Design Lineage (Not Endorsements)

- RNIB (Clear Print principles), Braille Institute (Atkinson Hyperlegible OFL-1.1 lineage), APH (APHont public guidance), BDA (plain-sans style guide; no weighted-bottom specialty font claims), University of Minnesota (MNREAD acuity definitions).

## Out-of-Scope Third-Party Programs (Explicitly Disclaimed)

- Benetech GCA (certifies publisher e-books and workflows, not standalone font files).
- Fondazione LIA (Bollino LIA certifies finished e-books/PDFs, not standalone font files).
- Readium LCP Certified (certifies DRM apps/servers, unrelated to fonts).
- Myndex APCA (trademark authorization required; not claimed as certified).
