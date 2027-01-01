# Inkcap Serif

Original e-ink and low-vision reading serif, designed and mastered in FontLab 9.

![Release v1.0.0](https://img.shields.io/badge/release-v1.0.0-2F4858)
![License SIL OFL-1.1](https://img.shields.io/badge/license-SIL%20OFL--1.1-5A5650)

![Inkcap Serif v1.0.0 Reading Specimen](specimens/svg/specimen_reading.svg)

Pure-vector specimens: [Reading Specimen (English & French)](specimens/svg/specimen_reading.svg) | [Character Distinction (Il1, 0O, bdpq, rn/m, cl/d)](specimens/svg/specimen_legibility.svg) | [Character Set](specimens/svg/specimen_charset.svg)

## Download

- **[InkcapSerif-v1.0.0-Fonts.zip](https://github.com/BlueCogwheel/inkcap/releases/download/v1.0.0/InkcapSerif-v1.0.0-Fonts.zip)**: Desktop (Windows, macOS, Linux), Web (WOFF2), Kindle, Kobo, and KOReader.
- **[InkcapSerif-v1.0.0-Xteink-cpfont.zip](https://github.com/BlueCogwheel/inkcap/releases/download/v1.0.0/InkcapSerif-v1.0.0-Xteink-cpfont.zip)**: Xteink X4 Pro / CrossPoint only (kept separate so `.cpfont` files never mix with `.ttf` files on the SD card).

## What It Includes

| Feature | Details |
| :--- | :--- |
| **E-Ink First** | Tuned for 220 to 300 PPI panels with zero +1px aperture closure across all 6 masters, legacy `kern` fallback alongside `GPOS` (up to 7,799 pairs), and a dedicated `Inkcap Book` (500) companion for readers without a weight slider. |
| **Legibility & Distinction** | Asymmetric `b`/`d`/`p`/`q`, distinct `I`/`l`/`1` and `0`/`O`, open `e`/`a`/`c`/`s`/`g` apertures, and positive `rn` and `cl` spacing. Measured at equal x-height under 20/70 blur: `e|o` 0.0676 vs. Atkinson Hyperlegible Next 0.0636, `rn|m` 0.1196 vs. 0.0705, and overall blur 0.1085 vs. 0.1073 (`cl|d` remains 0.1897 vs. 0.2380 to avoid wide gaps in crisp prose). |
| **6 Static Styles & 276 Codepoints** | `Inkcap` (Regular 400, Italic 400, Bold 700, Bold Italic 700) and `Inkcap Book` (Regular 500, Italic 500). True cursive italics with Roman/Italic coverage parity across 276 encoded codepoints (273 visible glyphs shown in [`specimen_charset.svg`](specimens/svg/specimen_charset.svg), plus 3 non-printing/control entries: `.null`, `CR`, and soft hyphen). |
| **FontLab 9 Mastered & Open Source** | 100% original outlines designed and mastered in FontLab 9. Includes 6 editable `.ufo` source packages in `sources/`, static TTFs, and compressed WOFF2 web fonts under the SIL Open Font License 1.1. |

## Quick Install

- **Desktop (Windows / macOS / Linux)**: Unzip `InkcapSerif-v1.0.0-Fonts.zip` and install the 6 `.ttf` files inside `ttf/`.
- **Kindle / Kobo / KOReader**: Copy `ttf/*.ttf` into the device's root `fonts/` folder over USB, eject safely, and restart. Choose `Inkcap` (400) or `Inkcap Book` (500, slightly darker for Kindle Paperwhite).
- **Xteink X4 Pro / CrossPoint**: Unzip `InkcapSerif-v1.0.0-Xteink-cpfont.zip` and copy `Inkcap/` and `InkcapBook/` `.cpfont` folders to their own SD folder (do not place `.ttf` files in the same folder).
- **Web**: Serve the 6 files in `woff2/` (31 to 34 KB each) with `@font-face` declarations for `400`, `500`, and `700`.

## Design Notes & Scope Limitations

- **Two family names (`Inkcap` vs. `Inkcap Book`)**: Kindle and Kobo map a single family name to Regular (400) and Bold (700) only. Splitting weight 500 into `Inkcap Book` prevents `OS/2` weight collisions so both grades appear cleanly in the font picker.
- **No dyslexia-cure claim**: Controlled reading research indicates specialized typefaces do not cure dyslexia, which is primarily phonological. Inkcap Serif aims to lower visual ambiguity, mirroring, and eye strain during long reading sessions.
- **v1.0.0 script scope**: Ships Latin (with Western and Central European diacritics), 8 Greek letters (`α β λ μ π σ Δ Ω`), and 20 math operators (`∀ ∂ ∃ ∇ ∈ ∉ ∏ ∑ − √ ∞ ∩ ∪ ∫ ≈ ≠ ≤ ≥ ⊂ ⊆`). Cyrillic, additional Greek letters, Indian Rupee (`U+20B9`), and true small caps are deferred to future versions.
- **QA status**: Passes internal 18/18 optical, spacing, kerning, and e-reader preflight checks. Under `fontspector --profile universal`, both `Inkcap` and `InkcapBook` exit 0 with 0 `FAIL`, 0 `FATAL`, and 0 `ERROR` (0 geometry/outline failures). CI excludes 3 known FontLab 9 export-metadata checks (`case_mapping`, `no_mac_entries`, `smart_dropout`); see [`.github/workflows/font-qa.yml`](.github/workflows/font-qa.yml) for the exact command.

## Sources & Verification

All 6 editable `.ufo` packages exported directly from FontLab 9 live in [`sources/`](sources/). Automated structural checks run via GitHub Actions in [`.github/workflows/font-qa.yml`](.github/workflows/font-qa.yml) using `fontspector --profile universal` separately on `Inkcap` and `InkcapBook`.

## License & Colophon

Licensed under the [SIL Open Font License, Version 1.1](OFL.txt) (Reserved Font Name: `Inkcap`). See [FONTLOG.txt](FONTLOG.txt) and [CHANGELOG.md](CHANGELOG.md) for release notes.

Designed and mastered in FontLab 9 by BlueCogwheel. AI development tools were used as helper utilities during prototyping and automated QA scripts.
