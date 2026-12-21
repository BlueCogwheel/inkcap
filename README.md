# Inkcap

**by [BlueCogwheel](https://github.com/BlueCogwheel)**

An open-source, e-ink-native typeface family and deterministic build/verification pipeline for **Sans**, **Serif**, and **Mono** (12 static cuts plus variable masters for KOReader), built on SIL OFL-1.1 upstream lineages (Atkinson Hyperlegible Next and Literata).

[![build & test](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/build_ci.json&logo=githubactions&logoColor=white)](https://github.com/BlueCogwheel/inkcap/actions)
[![fontspector qa](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/fontspector_qa.json)](./docs/CERTIFICATION.md)
[![ots sanitize](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/ots_sanitize.json)](./docs/CERTIFICATION.md)
[![glyphset](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/glyphset_coverage.json)](./docs/CERTIFICATION.md)
[![DIN 1450 / ISO 15008 / ISO 9241-303](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/legibility_measured.json)](./docs/CERTIFICATION.md)
[![WCAG 2.2 SC 1.4.12](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/wcag_text_spacing.json)](./docs/CERTIFICATION.md)
[![EPUB A11y 1.1](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/epub_accessibility.json)](./docs/CERTIFICATION.md)
[![e-ink optical sharpness](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/eink_optical_sharpness.json)](./docs/CERTIFICATION.md)
[![device matrix](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/device_matrix.json)](./docs/CERTIFICATION.md)
[![license](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/license_ofl.json&logo=creativecommons&logoColor=white)](./OFL.txt)
[![wording firewall](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/wording_firewall.json)](./docs/CERTIFICATION.md)
[![slsa provenance](https://img.shields.io/endpoint?url=https://bluecogwheel.github.io/inkcap/badges/ci_slsa.json)](./SECURITY.md)

![Inkcap multi-profile 3x optical comparison on e-ink targets](./docs/images/specimen-preview.png)

**[Live Interactive Showcase](https://bluecogwheel.github.io/inkcap/inkcap_full_showcase.html)** | **[Vector Specimen](https://bluecogwheel.github.io/inkcap/specimen_vector.html)** | **[Releases](https://github.com/BlueCogwheel/inkcap/releases)** | **[Self-Attestation Notes](./docs/CERTIFICATION.md)**

---

## Real E-Ink Hardware Showcase

Unedited framebuffer captures from real e-ink hardware running the `v1.0.1` release builds.

### Xteink X4 Pro (480x800, 1-Bit Monochrome, CrossPoint)

Native `1:1` pixel parity covering Serif/Sans/Mono vector cuts, bitmap `.cpfont` v4, the 3-profile optical weight ladder (`390/660`, `420/700`, `460/730`), and recommended `12pt` Dark Mode prose.

![Inkcap real 1-bit monochrome captures on Xteink X4 Pro](./docs/images/hardware_showcase_x4_pro.png)

### Kindle Paperwhite SE (1272x1696, 300 PPI Carta 1300, KOReader)

Verified Serif VF and Carta 1300 Static cuts with widened `240u`/`255u` word spacing, synced `k,` kerning, Greek kai (`Ϗ`/`ϗ`), and French guillemets, paired with Sans VF and Mono VF on the same 300 PPI panel.

![Inkcap real 300 PPI captures on Kindle Paperwhite SE](./docs/images/hardware_showcase_kindle_pw6.png)

---

## Device Profiles

Inkcap ships dedicated builds tuned for the contrast, DPI, and rendering stacks of common e-readers:

| Profile | Format | Target Weight (Reg / Bold) | Notes |
| :--- | :--- | :--- | :--- |
| `xteink_vector_ttf` | Static TTF | 420 / 700 | Minimal `gasp` v1, vertical grid-fit hints, `cpsp` stripped, dual `kern` + `GPOS` |
| `xteink_cpfont_v4` | Bitmap `.cpfont` v4 | 460 / 730 | Pre-rasterized bitmap format for ESP32-C3 CrossPoint firmware (`<Family>_<size>.cpfont`) |
| `carta_1300_static` | Static TTF | 390 / 660 | Balanced stroke weight for high-contrast Carta 1300 monochrome panels |
| `kaleido_3_heavy_static` | Static TTF | 460 / 730 | Slightly heavier stems to counter Kaleido 3 color-filter attenuation |
| `koreader_variable` | Variable TTF | `wght` (+ `opsz` Serif) | Full variable masters with `gvar`, `HVAR`, and `STAT` for KOReader |

## Quick Install

Download the latest release bundle from [GitHub Releases](https://github.com/BlueCogwheel/inkcap/releases) and verify its checksum and SLSA provenance (see [SECURITY.md](./SECURITY.md)).

> **Copy ONLY the one folder for your device so your reader shows just 3 clean fonts (Inkcap Serif, Inkcap Sans, Inkcap Mono) instead of cluttering your font menu.** Never mix `.cpfont` and `.ttf` files in the same SD card folder.

### Xteink (CrossPoint Firmware)
- Copy **`xteink_vector_ttf/`** into `fonts/` on your SD card (3 clean fonts: **Inkcap Serif**, **Inkcap Sans**, **Inkcap Mono**). Supports every size from 8–22 pt, all 4 styles, and full kerning.
- **Dark Mode note**: X4 Pro Dark Mode uses bitwise hardware inversion; **12pt or larger** is recommended for comfortable reading of hairline crossbars.

<details>
<summary>Optional: Pre-baked bitmap packs for older / low-RAM firmware</summary>

For older or memory-constrained CrossPoint firmware builds without vector TTF rendering, use `xteink_cpfont_v4/` (pre-rasterized `.cpfont` files named `InkcapSerif_12.cpfont`, `InkcapSans_14.cpfont`, etc.) in a separate folder under `fonts/`. Do not install both `xteink_vector_ttf/` and `xteink_cpfont_v4/` at the same time.

</details>

### Kindle (Paperwhite / Scribe / Carta 1300)
1. Connect your Kindle over USB.
2. Copy **`carta_1300_static/`** into the `fonts/` folder at the root of the device.
3. Eject safely and choose **Inkcap Serif**, **Inkcap Sans**, or **Inkcap Mono** from the **Aa > Font** menu.

### Color E-Ink (Kaleido 3 / Kobo Colour)
1. Connect your reader over USB.
2. Copy **`kaleido_3_heavy_static/`** into the `fonts/` folder at the root of the device.
3. Eject safely and select **Inkcap Serif**, **Inkcap Sans**, or **Inkcap Mono** in the **Aa** menu.

### KOReader / Kobo (Variable Fonts)
- Copy **`koreader_variable/`** into `koreader/fonts/` (or `fonts/` on Kobo).
- Open a book, go to the font selector, and pick **Inkcap Serif VF**, **Inkcap Sans VF**, or **Inkcap Mono VF**.

## Build & Verification Pipeline

This repository contains the reproducible Python build, patching, QA, and packaging toolchain (`src/inkcap/`):

```bash
python -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -e ".[dev]"

ruff check src tests
mypy
pytest
```

See [CONTRIBUTING.md](./CONTRIBUTING.md) for development guidelines and our device-bug reporting template.

## License & Conformance Notice

Inkcap is licensed under the **SIL Open Font License, Version 1.1** ([OFL.txt](./OFL.txt)). Upstream design lineages (Atkinson Hyperlegible Next and Literata) remain credited to their respective authors under OFL-1.1.

> Inkcap publishes automated conformance measurements and reproducible test artifacts against open typography and legibility specifications (OpenType, OTS, GF_Latin_Core, DIN 1450, ISO 15008, ISO 9241-303, WCAG 2.2 SC 1.4.12, EPUB Accessibility 1.1). These are transparent self-attestations verifiable from local build logs and scripts, not third-party certifications or clinical endorsements.
