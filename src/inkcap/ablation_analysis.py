"""Pure NumPy analytics for Tier 3 advisories (A-01, A-05) and QC-AC-5 visual previews."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

# c_MTF = 0.10 Gaussian defocus calibration factor (slice_8.json VS-8.2).
_MTF_DEFOCUS_FACTOR = 0.683
_ARCMIN_PER_RAD_DENOM = 10800.0  # 180 * 60


def compute_qc_ac5_viewing_angle(d_in: float, ppi: float, mar: float) -> dict[str, float]:
    """Compute viewing-angle pixel scale and Gaussian defocus sigma_px in float64."""
    if d_in <= 0.0 or ppi <= 0.0 or mar <= 0.0:
        raise ValueError("d_in, ppi, and mar must be strictly positive")
    px_per_arcmin = float(d_in) * float(ppi) * math.pi / _ARCMIN_PER_RAD_DENOM
    sigma_px = _MTF_DEFOCUS_FACTOR * float(mar) * px_per_arcmin
    return {
        "d_in": float(d_in),
        "ppi": float(ppi),
        "mar": float(mar),
        "px_per_arcmin": px_per_arcmin,
        "sigma_px": sigma_px,
    }


def build_cauchy_cataract_psf(
    px_per_arcmin: float,
    gamma_arcmin: float = 12.0,
    sigma_core: float = 0.4,
    weight: float = 0.30,
    min_radius_arcmin: float = 60.0,
) -> tuple[np.ndarray[Any, Any], dict[str, float]]:
    """Build normalized float64 integrable 2D Cauchy (exponent -3/2) + sharp core PSF.

    PSF_cat(r) = (1 - w) * G(r; sigma_core) + w / (2*pi*gamma^2 * (1 + (r/gamma)^2)^(3/2)).
    Never substitutes divergent 2D Lorentzian exponent -1.0.
    """
    if not (0.20 <= weight <= 0.40):
        raise ValueError(f"Cataract scatter weight must be in [0.20, 0.40], got {weight}")
    if not (0.0 < sigma_core <= 0.5):
        raise ValueError(f"Cataract sharp core sigma_core must be in (0, 0.5], got {sigma_core}")
    if px_per_arcmin <= 0.0 or gamma_arcmin <= 0.0:
        raise ValueError("px_per_arcmin and gamma_arcmin must be strictly positive")

    gamma_px = float(gamma_arcmin) * float(px_per_arcmin)
    radius_px = max(16, int(math.ceil(float(min_radius_arcmin) * float(px_per_arcmin))))
    # Keep kernel bounded for fast deterministic CPU rendering while preserving R >= 60 arcmin.
    coords = np.arange(-radius_px, radius_px + 1, dtype=np.float64)
    yy, xx = np.meshgrid(coords, coords, indexing="ij")
    r2 = xx * xx + yy * yy

    core = np.exp(-0.5 * r2 / (sigma_core * sigma_core))
    core_sum = float(core.sum())
    if core_sum > 0.0:
        core = core / core_sum

    exponent = -1.5
    cauchy = np.power(1.0 + r2 / (gamma_px * gamma_px), exponent) / (
        2.0 * math.pi * gamma_px * gamma_px
    )
    cauchy_sum = float(cauchy.sum())
    if cauchy_sum > 0.0:
        cauchy = cauchy / cauchy_sum

    psf = (1.0 - float(weight)) * core + float(weight) * cauchy
    psf = psf / float(psf.sum())
    psf_sum = float(psf.sum())

    meta = {
        "exponent": exponent,
        "gamma_arcmin": float(gamma_arcmin),
        "gamma_px": gamma_px,
        "psf_sum": psf_sum,
        "radius_arcmin": float(radius_px) / float(px_per_arcmin),
        "radius_px": float(radius_px),
        "sigma_core": float(sigma_core),
        "w": float(weight),
    }
    return psf, meta


def _fft_convolve_2d_white_pad(
    img_linear: np.ndarray[Any, Any],
    kernel: np.ndarray[Any, Any],
) -> np.ndarray[Any, Any]:
    """Pure NumPy 2D FFT convolution with constant_values=1.0 paper-white padding."""
    ih, iw = img_linear.shape
    kh, kw = kernel.shape
    pad_y = kh // 2
    pad_x = kw // 2

    padded = np.pad(
        img_linear,
        ((pad_y, pad_y), (pad_x, pad_x)),
        mode="constant",
        constant_values=1.0,
    )
    ph, pw = padded.shape
    fft_h = 1 << (ph + kh - 2).bit_length()
    fft_w = 1 << (pw + kw - 2).bit_length()

    spec = np.fft.rfft2(padded, s=(fft_h, fft_w))
    filt = np.fft.rfft2(kernel, s=(fft_h, fft_w))
    conv = np.fft.irfft2(spec * filt, s=(fft_h, fft_w))

    # Extract centered "same" region matching input dimensions.
    start_y = pad_y + (kh - 1) // 2
    start_x = pad_x + (kw - 1) // 2
    out: np.ndarray[Any, Any] = np.clip(
        conv[start_y : start_y + ih, start_x : start_x + iw], 0.0, 1.0
    )
    return out


def convolve_linear_light_preview(
    specimen_u8: np.ndarray[Any, Any],
    kernel: np.ndarray[Any, Any],
) -> np.ndarray[Any, Any]:
    """QUARANTINED visual-only convolution in linear reflectance (black=0, white=1)."""
    u8 = np.asarray(specimen_u8, dtype=np.float64) / 255.0
    if u8.ndim != 2 or u8.size == 0:
        return np.asarray(specimen_u8, dtype=np.uint8).copy()
    # Convert grayscale luminance to linear reflectance (paper white ~1.0, ink ~0.0).
    linear = np.power(np.clip(u8, 0.0, 1.0), 2.2)
    convolved = _fft_convolve_2d_white_pad(linear, np.asarray(kernel, dtype=np.float64))
    srgb = np.power(np.clip(convolved, 0.0, 1.0), 1.0 / 2.2)
    result: np.ndarray[Any, Any] = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
    return result


def build_gaussian_defocus_kernel(sigma_px: float) -> np.ndarray[Any, Any]:
    """Build normalized 2D isotropic Gaussian kernel for QC-AC-5 defocus preview."""
    radius = max(2, int(math.ceil(3.5 * float(sigma_px))))
    coords = np.arange(-radius, radius + 1, dtype=np.float64)
    yy, xx = np.meshgrid(coords, coords, indexing="ij")
    kernel = np.exp(-0.5 * (xx * xx + yy * yy) / (float(sigma_px) ** 2))
    out: np.ndarray[Any, Any] = kernel / float(kernel.sum())
    return out


def _anisotropic_gaussian_potential(
    field: np.ndarray[Any, Any],
    sigma_x: float = 2.0,
    sigma_y: float = 6.0,
) -> np.ndarray[Any, Any]:
    """Apply separable anisotropic Gaussian smoothing (sigma_y >= 2.5 * sigma_x)."""
    if sigma_y < 2.5 * sigma_x:
        raise ValueError(f"Expected sigma_y >= 2.5 * sigma_x, got ({sigma_x}, {sigma_y})")

    def _k1d(sigma: float) -> np.ndarray[Any, Any]:
        rad = max(1, int(math.ceil(3.0 * sigma)))
        c = np.arange(-rad, rad + 1, dtype=np.float64)
        k = np.exp(-0.5 * (c / sigma) ** 2)
        return k / float(k.sum())

    kx = _k1d(sigma_x)
    ky = _k1d(sigma_y)
    px = len(kx) // 2
    py = len(ky) // 2
    horiz = np.apply_along_axis(
        lambda r: np.convolve(np.pad(r, px, mode="reflect"), kx, mode="valid"),
        axis=1,
        arr=field,
    )
    vert: np.ndarray[Any, Any] = np.apply_along_axis(
        lambda col: np.convolve(np.pad(col, py, mode="reflect"), ky, mode="valid"),
        axis=0,
        arr=horiz,
    )
    return vert


def _a01_page_uniformity_score(
    page_u8: np.ndarray[Any, Any],
    line_height_px: float,
) -> dict[str, float]:
    """EX-S8-A01: 2D FFT row-line harmonic notch + anisotropic Gaussian uniformity score."""
    arr = np.asarray(page_u8, dtype=np.float64) / 255.0
    if arr.ndim != 2 or arr.size == 0:
        return {"variance": 0.0, "std": 0.0, "p95_deviation": 0.0, "mean_ink": 0.0}
    ink = 1.0 - arr  # ink density in [0, 1]
    centered = ink - float(ink.mean())
    pad_y = max(8, centered.shape[0] // 8)
    pad_x = max(8, centered.shape[1] // 8)
    padded = np.pad(centered, ((pad_y, pad_y), (pad_x, pad_x)), mode="reflect")
    ph, pw = padded.shape

    # Suppress horizontal text-line harmonics at |u| <= eps_u, v = +/- k / H_line.
    spec = np.fft.fftshift(np.fft.fft2(padded))
    fy = np.fft.fftshift(np.fft.fftfreq(ph))
    fx = np.fft.fftshift(np.fft.fftfreq(pw))
    v_grid, u_grid = np.meshgrid(fy, fx, indexing="ij")
    eps_u = 0.025
    v_line = 1.0 / max(4.0, float(line_height_px))
    notch = np.ones_like(u_grid, dtype=np.float64)
    for k in range(1, 5):
        target_v = k * v_line
        if target_v > 0.5:
            break
        band = (np.abs(u_grid) <= eps_u) & (np.abs(np.abs(v_grid) - target_v) <= 0.25 * v_line)
        notch[band] = 0.0

    filtered = np.real(np.fft.ifft2(np.fft.ifftshift(spec * notch)))
    cropped = filtered[pad_y : pad_y + arr.shape[0], pad_x : pad_x + arr.shape[1]]
    potential = _anisotropic_gaussian_potential(cropped, sigma_x=2.0, sigma_y=6.0)
    var = float(np.var(potential))
    std = float(np.std(potential))
    p95 = float(np.percentile(np.abs(potential), 95))
    return {
        "variance": var,
        "std": std,
        "p95_deviation": p95,
        "mean_ink": float(ink.mean()),
    }


def _make_a01_control_fixtures(
    width: int = 480,
    height: int = 240,
    line_h: int = 24,
) -> tuple[np.ndarray[Any, Any], np.ndarray[Any, Any]]:
    """Create river-heavy and ragged-left control fixtures for A-01 calibration reference."""
    river = np.full((height, width), 255, dtype=np.uint8)
    ragged = np.full((height, width), 255, dtype=np.uint8)
    for row_idx in range(0, height - 10, line_h):
        # River-heavy: repeated aligned wide white gaps creating vertical rivers.
        for x0 in range(16, width - 20, 72):
            river[row_idx + 4 : row_idx + 16, x0 : x0 + 44] = 32
        # Ragged-left: alternating indented line starts without vertical alignment.
        indent = 16 + (row_idx * 13) % 88
        end_x = min(width - 16, indent + 320 + ((row_idx * 7) % 60))
        ragged[row_idx + 4 : row_idx + 16, indent:end_x] = 32
    return river, ragged


def compute_ex_s8_a01_uniformity(
    page_u8: np.ndarray[Any, Any],
    line_height_px: float = 24.0,
) -> dict[str, Any]:
    """Run EX-S8-A01 480px uniformity advisory with river-heavy and ragged-left controls."""
    candidate = _a01_page_uniformity_score(page_u8, line_height_px)
    river_ctrl, ragged_ctrl = _make_a01_control_fixtures(
        width=max(240, page_u8.shape[1]),
        height=max(120, page_u8.shape[0]),
        line_h=max(12, int(round(line_height_px))),
    )
    river_score = _a01_page_uniformity_score(river_ctrl, line_height_px)
    ragged_score = _a01_page_uniformity_score(ragged_ctrl, line_height_px)
    return {
        "id": "EX-S8-A01",
        "tier": "release",
        "advisory": True,
        "ci_gate": False,
        "method": (
            "2D FFT row-line harmonic notch + anisotropic Gaussian "
            "(sigma_y=6.0 >= 2.5*sigma_x=2.0)"
        ),
        "candidate": candidate,
        "controls": {
            "river_heavy": river_score,
            "ragged_left": ragged_score,
        },
        "below_river_control": candidate["variance"] <= river_score["variance"],
    }


def _pappas_neuhoff_dot_overlap(mask_ink: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Pappas-Neuhoff dot-overlap approximation P(W_ij) = f1*alpha + f2*beta - f3*gamma."""
    alpha = 0.28
    beta = 0.14
    gamma = 0.06
    p = np.pad(mask_ink.astype(np.float64), 1, mode="edge")
    # 4-connected orthogonal neighbors (f1) and diagonal neighbors (f2).
    orth = p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]
    diag = p[:-2, :-2] + p[:-2, 2:] + p[2:, :-2] + p[2:, 2:]
    f1 = (orth > 0.0).astype(np.float64) * (orth / 4.0)
    f2 = (diag > 0.0).astype(np.float64) * (diag / 4.0)
    f3 = f1 * f2
    overlap = alpha * f1 + beta * f2 - gamma * f3
    out: np.ndarray[Any, Any] = np.clip(mask_ink + (1.0 - mask_ink) * overlap, 0.0, 1.0)
    return out


def _nasanen_csf_filter(
    shape: tuple[int, int],
    luminance_cd_m2: float = 100.0,
) -> np.ndarray[Any, Any]:
    """Nasanen CSF H(u_bar, v_bar) = exp(-180*r/(pi*(0.525*ln(L)+3.91)))."""
    h, w = shape
    fy = np.fft.fftfreq(h)
    fx = np.fft.fftfreq(w)
    v_grid, u_grid = np.meshgrid(fy, fx, indexing="ij")
    # Map normalized pixel cycles to cycles/degree at 35 cm, 150-212 PPI (~0.7 px/arcmin).
    cycles_per_deg = np.sqrt(u_grid * u_grid + v_grid * v_grid) * 42.0
    denom = math.pi * (0.525 * math.log(max(1.0, luminance_cd_m2)) + 3.91)
    csf: np.ndarray[Any, Any] = np.exp(-180.0 * cycles_per_deg / denom)
    return csf


def compute_ex_s8_a05_ribbi_energy(
    bitmaps_by_style: dict[str, np.ndarray[Any, Any]],
    luminance_cd_m2: float = 100.0,
) -> dict[str, Any]:
    """EX-S8-A05: Nasanen CSF + Pappas-Neuhoff dot-overlap dual DC/AC energy parity."""
    styles = ("Regular", "Bold", "Italic", "Bold Italic")
    metrics: dict[str, dict[str, float]] = {}
    dc_energies: dict[str, float] = {}
    ac_energies: dict[str, float] = {}
    total_energies: dict[str, float] = {}
    hotspots: list[float] = []

    for style in styles:
        raw = bitmaps_by_style.get(style)
        if raw is None or raw.size == 0:
            raise ValueError(f"Missing bitmap for RIBBI style {style!r}")
        ink = 1.0 - np.asarray(raw, dtype=np.float64) / 255.0
        eff = _pappas_neuhoff_dot_overlap(ink)
        csf = _nasanen_csf_filter(eff.shape, luminance_cd_m2=luminance_cd_m2)
        perc = np.real(np.fft.ifft2(np.fft.fft2(eff) * csf))
        dc = float(np.mean(perc))
        ac = float(np.sqrt(np.mean((perc - dc) ** 2)))
        total = dc + ac
        p95 = float(np.percentile(np.abs(perc), 95))
        dc_energies[style] = dc
        ac_energies[style] = ac
        total_energies[style] = total
        hotspots.append(p95)
        metrics[style] = {"dc": dc, "ac": ac, "total": total, "p95": p95}

    reg_lt_bold = dc_energies["Regular"] < dc_energies["Bold"]
    ital_lt_bi = dc_energies["Italic"] < dc_energies["Bold Italic"]

    return {
        "id": "EX-S8-A05",
        "tier": "release",
        "advisory": True,
        "ci_gate": False,
        "luminance_cd_m2": float(luminance_cd_m2),
        "frozen_d_params": {"alpha": 0.28, "beta": 0.14, "gamma": 0.06},
        "styles": metrics,
        "Regular": dc_energies["Regular"],
        "Bold": dc_energies["Bold"],
        "Italic": dc_energies["Italic"],
        "Bold Italic": dc_energies["Bold Italic"],
        "ordering": {
            "regular_lt_bold": reg_lt_bold,
            "italic_lt_bold_italic": ital_lt_bi,
        },
        "regular_lt_bold": reg_lt_bold,
        "italic_lt_bold_italic": ital_lt_bi,
        "p95_hotspot": float(max(hotspots)),
    }
