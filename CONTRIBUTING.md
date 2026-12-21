# Contributing to Inkcap

Thank you for helping improve Inkcap! We welcome bug reports from real e-ink hardware, pull requests to the build and verification pipeline, and documentation improvements.

## Local Setup

Requirements:
- Python 3.11 or newer

```bash
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## Verification Checks

Before opening a pull request, run the full local quality suite:

```bash
ruff check src tests
mypy
pytest
```

## Design & Licensing Rules

- **License**: All font builds and upstream derivatives must stay compatible with SIL OFL-1.1. Never submit proprietary or EULA-restricted font binaries.
- **Naming**: Respect upstream Reserved Font Names (RFN) under OFL-1.1 Section 4.
- **Compatibility**: Static cuts must preserve legacy `kern` fallback alongside `GPOS` and keep `GSUB` compact for memory-constrained e-readers.
- **Honest Wording**: Do not claim third-party certifications or clinical endorsements. Use measured/tested self-attestation wording consistent with `docs/CERTIFICATION.md`.

## Reporting Device Rendering Bugs

Use the [Device Rendering Bug](.github/ISSUE_TEMPLATE/bug_report_device.yml) issue template and include your reader model, firmware version, font format (`.cpfont` or `.ttf`), font size, and front-light setting.

## Pull Request Checklist

- [ ] `ruff check src tests` passes
- [ ] `mypy` passes
- [ ] `pytest` passes
- [ ] No personal paths, secrets, or internal scratch artifacts added
- [ ] Any badge or wording changes preserve the `docs/CERTIFICATION.md` firewall
