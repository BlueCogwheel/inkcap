<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="specimens/svg/hero_dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="specimens/svg/hero_light.svg">
    <img alt="Inkcap Serif: an original e-ink and low-vision reading serif" src="specimens/svg/hero_light.svg" width="100%">
  </picture>
</p>

<p align="center">
  Original e-ink and low-vision reading serif, designed and mastered in FontLab 9.
</p>

<p align="center">
  <strong><a href="https://github.com/BlueCogwheel/inkcap/releases/download/v1.0.0/InkcapSerif-v1.0.0-Fonts.zip">Download Fonts (v1.0.0)</a></strong>
  &nbsp;&middot;&nbsp;
  <strong><a href="https://github.com/BlueCogwheel/inkcap/releases/download/v1.0.0/InkcapSerif-v1.0.0-Xteink-cpfont.zip">Download Xteink / CrossPoint</a></strong>
  <br>
  <sub>Kindle, Kobo, KOReader, Desktop &amp; Web (TTF + WOFF2) &nbsp;|&nbsp; Xteink X4 Pro only (separate <code>.cpfont</code> SD folder)</sub>
</p>

## Weight Grades

`Inkcap Book` (500) ships under its own family name so Kindle and Kobo pickers offer a darker reading grade without colliding with Regular (400) or Bold (700).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="specimens/svg/weights_dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="specimens/svg/weights_light.svg">
  <img alt="Inkcap Serif weight grades: Regular 400, Book 500, Italic 400, and Bold 700" src="specimens/svg/weights_light.svg" width="100%">
</picture>

## Character Distinction

Asymmetric bowls, a narrow oval zero, distinct `I`/`l`/`1`, and open `e`/`o`/`a` counters reduce visual ambiguity and ink-spread closure on 220 to 300 PPI e-ink panels.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="specimens/svg/distinction_dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="specimens/svg/distinction_light.svg">
  <img alt="Inkcap Serif character distinction: Il1, 0O, bdpq, rn/m, cl/d, and eoa" src="specimens/svg/distinction_light.svg" width="100%">
</picture>

## Reading Specimen

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="specimens/svg/reading_dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="specimens/svg/reading_light.svg">
  <img alt="Inkcap Serif reading specimen in English, French, Greek, and math operators" src="specimens/svg/reading_light.svg" width="100%">
</picture>

<details>
<summary>Full character set (273 visible glyphs)</summary>
<br>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="specimens/svg/charset_dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="specimens/svg/charset_light.svg">
  <img alt="Inkcap Serif full character set: 273 visible glyphs in Regular and Italic" src="specimens/svg/charset_light.svg" width="100%">
</picture>
</details>

## Quick Install

- **Desktop (Windows, macOS, Linux)**: Unzip `InkcapSerif-v1.0.0-Fonts.zip` and install the 6 `.ttf` files from `ttf/`.
- **Kindle / Kobo / KOReader**: Copy `ttf/*.ttf` into the device root `fonts/` folder over USB, eject safely, and restart. Choose `Inkcap` (400) or `Inkcap Book` (500, darker for Paperwhite).
- **Xteink X4 Pro / CrossPoint**: Unzip `InkcapSerif-v1.0.0-Xteink-cpfont.zip` and copy `Inkcap/` and `InkcapBook/` into their own SD folder (never mix `.cpfont` with `.ttf` files).
- **Web (WOFF2)**: Serve the 6 files in `woff2/` (31 to 34 KB each) with `@font-face` rules for weights `400`, `500`, and `700`.

## Sources, Verification & Notes

- **Sources**: All 6 editable `.ufo` packages exported directly from FontLab 9 live in [`sources/`](sources/) (`Inkcap` 400/700 and `Inkcap Book` 500, Roman and true cursive Italic).
- **Automated QA**: [`.github/workflows/font-qa.yml`](.github/workflows/font-qa.yml) runs `fontspector --profile universal` separately on `Inkcap` and `InkcapBook` (0 `FAIL`, 0 `FATAL`, 0 `ERROR`; excludes 3 known FontLab 9 export-metadata checks: `case_mapping`, `no_mac_entries`, `smart_dropout`).
- **v1.0.0 script scope**: Ships Latin with Western and Central European diacritics, 8 Greek letters (`α β λ μ π σ Δ Ω`), and 20 math operators (`∀ ∂ ∃ ∇ ∈ ∉ ∏ ∑ − √ ∞ ∩ ∪ ∫ ≈ ≠ ≤ ≥ ⊂ ⊆`), totaling 276 encoded codepoints (273 visible glyphs plus `.null`, `CR`, and soft hyphen). Cyrillic, additional Greek letters, Indian Rupee (`U+20B9`), and true small caps are deferred to future versions.
- **No dyslexia-cure claim**: Reading research indicates specialized typefaces do not cure dyslexia, which is primarily phonological. Inkcap Serif aims to lower visual ambiguity, mirroring, and eye strain during long reading sessions.
- **License & changelog**: Licensed under the [SIL Open Font License, Version 1.1](OFL.txt) (Reserved Font Name: `Inkcap`, Copyright 2027 BlueCogwheel). See [`FONTLOG.txt`](FONTLOG.txt) and [`CHANGELOG.md`](CHANGELOG.md) for release notes.

<sub>Designed and mastered in FontLab 9 by BlueCogwheel. AI development tools were used as helper utilities during prototyping and automated QA scripts.</sub>
