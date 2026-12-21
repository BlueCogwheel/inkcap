"""Core quantitative raster metrics for CrossPoint e-ink proofs."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from statistics import median
from typing import Any

import numpy as np

FLAT_BASELINE_COHORT: tuple[str, ...] = ("h", "f", "t")
BOWL_BASELINE_COHORT: tuple[str, ...] = ("o", "u", "s")


def quantize_1bit(arr: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Quantize a uint8 grayscale bitmap strictly at threshold >= 128.

    Never uses Floyd-Steinberg dithering (such as Pillow Image.convert('1')).
    """
    u8 = np.asarray(arr, dtype=np.uint8)
    return (u8 >= 128).astype(np.uint8)


def quantize_2bit(arr: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Quantize a uint8 grayscale bitmap into 4 e-ink levels via arr >> 6."""
    u8 = np.asarray(arr, dtype=np.uint8)
    return (u8 >> 6).astype(np.uint8)


def _cohort_span(baselines: Mapping[str, Sequence[int]]) -> float:
    """Return peak-to-peak baseline jitter in pixels across one cohort."""
    all_values: list[int] = []
    for values in baselines.values():
        all_values.extend(int(v) for v in values)
    if len(all_values) < 2:
        return 0.0
    return float(max(all_values) - min(all_values))


def compute_cohort_baseline_jitter(
    flat_baselines: dict[str, list[int]],
    bowl_baselines: dict[str, list[int]],
) -> dict[str, float]:
    """Compute split flat-baseline (h, f, t) and overshoot-bowl (o, u, s) jitter."""
    return {
        "flat_baseline_jitter_px": _cohort_span(flat_baselines),
        "bowl_overshoot_jitter_px": _cohort_span(bowl_baselines),
    }


def linear_hori_advance_to_fp4(linear_hori_advance: int) -> int:
    """Convert FreeType 16.16 linearHoriAdvance to CrossPoint 12.4 fp4 units."""
    return (int(linear_hori_advance) + 2048) >> 12


def advance_26_6_to_fp4(advance_x_26_6: int) -> int:
    """Convert FreeType 26.6 advance.x (1/64 px) to 12.4 fp4 (1/16 px)."""
    return (int(advance_x_26_6) + 2) >> 2


def accumulate_fp4_advances(advances_fp4: list[int]) -> float:
    """Accumulate CrossPoint 12.4 fixed-point horizontal advances into pixels."""
    if not advances_fp4:
        return 0.0
    return float(sum(int(val) for val in advances_fp4)) / 16.0


def measure_stem_widths_px(bitmap: list[list[int]]) -> tuple[float, float]:
    """Measure minimum and median vertical stem widths in pixels on >= 128 ink."""
    if not bitmap or not bitmap[0]:
        return (0.0, 0.0)
    mask = quantize_1bit(np.asarray(bitmap, dtype=np.uint8))
    run_lengths: list[int] = []
    for row in mask:
        run = 0
        for val in row:
            if val:
                run += 1
            elif run > 0:
                run_lengths.append(run)
                run = 0
        if run > 0:
            run_lengths.append(run)
    if not run_lengths:
        return (0.0, 0.0)
    return (float(min(run_lengths)), float(median(run_lengths)))


def count_connected_components(mask: np.ndarray[Any, Any]) -> int:
    """Count 8-connected foreground components in a binary array."""
    height, width = mask.shape
    visited = np.zeros((height, width), dtype=bool)
    components = 0
    for y in range(height):
        for x in range(width):
            if mask[y, x] and not visited[y, x]:
                components += 1
                queue: deque[tuple[int, int]] = deque([(y, x)])
                visited[y, x] = True
                while queue:
                    cy, cx = queue.popleft()
                    for dy in (-1, 0, 1):
                        ny = cy + dy
                        if ny < 0 or ny >= height:
                            continue
                        for dx in (-1, 0, 1):
                            nx = cx + dx
                            if nx < 0 or nx >= width:
                                continue
                            if mask[ny, nx] and not visited[ny, nx]:
                                visited[ny, nx] = True
                                queue.append((ny, nx))
    return components


def _count_connected_components_4(mask: np.ndarray[Any, Any]) -> int:
    """Count 4-connected foreground components in a binary array."""
    height, width = mask.shape
    visited = np.zeros((height, width), dtype=bool)
    components = 0
    for y in range(height):
        for x in range(width):
            if mask[y, x] and not visited[y, x]:
                components += 1
                queue: deque[tuple[int, int]] = deque([(y, x)])
                visited[y, x] = True
                while queue:
                    cy, cx = queue.popleft()
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        ny = cy + dy
                        nx = cx + dx
                        if ny < 0 or ny >= height or nx < 0 or nx >= width:
                            continue
                        if mask[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            queue.append((ny, nx))
    return components


def compute_raster_euler_number(
    bitmap_u8: np.ndarray[Any, Any],
    mode: str = "1bit",
) -> int:
    """Compute 2D Euler characteristic (8-conn foreground - 4-conn holes).

    Supports mode="1bit" (threshold >= 128) and mode="2bit" (arr >> 6 > 0).
    """
    if mode not in ("1bit", "2bit"):
        raise ValueError(f"Unsupported Euler quantization mode {mode!r}; expected '1bit' or '2bit'")
    u8 = np.asarray(bitmap_u8, dtype=np.uint8)
    if u8.size == 0:
        return 0
    if mode == "1bit":
        mask = quantize_1bit(u8)
    else:
        mask = (quantize_2bit(u8) > 0).astype(np.uint8)
    fg_cc = count_connected_components(mask)
    padded_bg = np.pad(1 - mask, pad_width=1, mode="constant", constant_values=1)
    bg_cc = _count_connected_components_4(padded_bg)
    holes = max(0, bg_cc - 1)
    return int(fg_cc - holes)


def detect_1bit_dropout(bitmap_u8: np.ndarray[Any, Any], is_blank: bool) -> int:
    """Return dropout count: empty non-blank raster OR broken 1-bit connected components."""
    if is_blank:
        return 0
    u8 = np.asarray(bitmap_u8, dtype=np.uint8)
    mask = quantize_1bit(u8)
    if mask.size == 0 or int(np.count_nonzero(mask)) == 0:
        return 1
    ref_mask = (u8 > 0).astype(np.uint8)
    cc_1bit = count_connected_components(mask)
    cc_ref = count_connected_components(ref_mask)
    if cc_1bit > cc_ref:
        return int(cc_1bit - cc_ref)
    return 0


def compute_gray_coverage_ratio(levels_2bit: np.ndarray[Any, Any]) -> float:
    """Compute EQ-2 gray coverage ratio N_gray / (N_solid + N_gray)."""
    levels = np.asarray(levels_2bit, dtype=np.uint8)
    n_gray = int(np.count_nonzero((levels == 1) | (levels == 2)))
    n_solid = int(np.count_nonzero(levels == 3))
    denom = n_solid + n_gray
    if denom == 0:
        return 0.0
    return float(n_gray) / float(denom)


def compute_chars_per_line_480px(avg_advance_px: float) -> float:
    """Compute estimated characters per line across a 480 px Xteink viewport."""
    if not math.isfinite(avg_advance_px) or avg_advance_px <= 0.0:
        return 0.0
    return 480.0 / float(avg_advance_px)


def _gaussian_kernel_1d(sigma: float) -> np.ndarray[Any, Any]:
    """Construct a normalized 1D Gaussian kernel."""
    radius = max(1, int(math.ceil(3.0 * sigma)))
    coords = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (coords / sigma) ** 2)
    return kernel / float(kernel.sum())


def render_optical_gain_preview(
    raw_u8: np.ndarray[Any, Any],
    sigma_native: float = 0.25,
) -> np.ndarray[Any, Any]:
    """Produce a QUARANTINED visual-only optical-gain preview in linear reflectance.

    Uses sigma_4x = 4 * sigma_native. Never pass this array into quantitative
    dropout, stem-width, or baseline-jitter metrics.
    """
    if sigma_native <= 0.0:
        return np.asarray(raw_u8, dtype=np.uint8).copy()
    arr = np.asarray(raw_u8, dtype=np.float64)
    if arr.ndim != 2 or arr.size == 0:
        return np.asarray(raw_u8, dtype=np.uint8).copy()
    # Upsample 4x by nearest-neighbor, convert to linear reflectance, blur at sigma_4x.
    up = np.repeat(np.repeat(arr, 4, axis=0), 4, axis=1) / 255.0
    linear = np.power(np.clip(up, 0.0, 1.0), 2.2)
    sigma_4x = 4.0 * float(sigma_native)
    kernel = _gaussian_kernel_1d(sigma_4x)
    pad = len(kernel) // 2
    horiz = np.apply_along_axis(
        lambda r: np.convolve(np.pad(r, pad, mode="edge"), kernel, mode="valid"),
        axis=1,
        arr=linear,
    )
    blurred = np.apply_along_axis(
        lambda c: np.convolve(np.pad(c, pad, mode="edge"), kernel, mode="valid"),
        axis=0,
        arr=horiz,
    )
    srgb = np.power(np.clip(blurred, 0.0, 1.0), 1.0 / 2.2)
    result: np.ndarray[Any, Any] = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
    return result
