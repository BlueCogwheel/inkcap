"""Whole-pixel ppem ladder calibration and cleanroom gap crispening."""

from __future__ import annotations

import math
from collections import deque

RASTER_DPI = 150
PT_PER_IN = 72
MINRUN = 2
MINSTEM = 5
SUGGEST_TOL_PPEM = 3
STEM_SAMPLE_CHARS = "lihnmru"
UNEVEN_SAMPLE_CHARS = "ilhnu"


def nominal_ppem(slot_pt: int) -> int:
    """Compute nominal ppem at 150 DPI from a slot point size."""
    if slot_pt <= 0:
        raise ValueError(f"Point size must be positive, got {slot_pt}")
    return round(slot_pt * RASTER_DPI / PT_PER_IN)


def quantize_alpha_to_2bit(alpha: int) -> int:
    """Quantize an 8-bit coverage value to a 2-bit level using 4/8/12 thresholds."""
    n = max(0, min(255, int(alpha))) >> 4
    if n >= 12:
        return 3
    if n >= 8:
        return 2
    if n >= 4:
        return 1
    return 0


def compute_sharpness_score(
    base: float,
    uneven: float,
    ppem: int,
    ppem_nom: int,
) -> float:
    """Continuous whole-pixel sharpness objective from VS-7.1."""
    return -float(base) - 3.0 * float(uneven) - 4.0 * abs(ppem - ppem_nom) * PT_PER_IN / RASTER_DPI


def measure_stem_metrics(levels: list[list[int]]) -> tuple[float, float]:
    """Measure median leftmost stem coverage and gray fraction across [0.45h, 0.78h)."""
    if not levels or not levels[0]:
        return (0.0, 0.0)
    height = len(levels)
    y_start = int(math.floor(0.45 * height))
    y_end = max(y_start + 1, int(math.floor(0.78 * height)))
    y_end = min(height, y_end)

    covs: list[float] = []
    n_solid = 0
    n_gray = 0
    for y in range(y_start, y_end):
        row = levels[y]
        width = len(row)
        a = -1
        for x in range(width):
            if row[x] > 0:
                a = x
                break
        if a < 0:
            continue
        b = a
        while b + 1 < width and row[b + 1] > 0:
            b += 1
        cov = sum(row[x] / 3.0 for x in range(a, b + 1))
        covs.append(cov)
        for x in range(a, b + 1):
            lv = row[x]
            if lv == 3:
                n_solid += 1
            elif lv in (1, 2):
                n_gray += 1

    if not covs:
        return (0.0, 0.0)
    covs.sort()
    mid = len(covs) // 2
    cov_med = covs[mid] if len(covs) % 2 == 1 else 0.5 * (covs[mid - 1] + covs[mid])
    total = n_solid + n_gray
    gray_frac = (float(n_gray) / float(total)) if total > 0 else 0.0
    return (cov_med, gray_frac)


def suggest_monotonic_ppem_ladder(
    nominal_pts: list[int],
    scores_by_pt: dict[int, dict[int, float]],
) -> dict[int, int]:
    """Solve the globally optimal monotonic ppem ladder via exact DP.

    Enforces: ppem[i+1] - ppem[i] >= 0.75 * (nominal[i+1] - nominal[i])
    where nominal[i] = round(nominal_pts[i] * 150 / 72).
    """
    if not nominal_pts:
        raise ValueError("nominal_pts must be non-empty")

    pts = sorted(nominal_pts)
    noms = [nominal_ppem(pt) for pt in pts]
    candidates: list[list[tuple[int, float]]] = []
    for pt in pts:
        score_map = scores_by_pt.get(pt)
        if not score_map:
            raise ValueError(f"Missing candidate scores for point size {pt}")
        ordered = sorted((int(k), float(v)) for k, v in score_map.items())
        candidates.append(ordered)

    # DP state: dp[i][j] = best total score ending at candidate index j of pt i
    dp: list[list[float]] = [[-math.inf] * len(cands) for cands in candidates]
    back: list[list[int]] = [[-1] * len(cands) for cands in candidates]

    for j, (_ppem, sc) in enumerate(candidates[0]):
        dp[0][j] = sc

    for i in range(1, len(pts)):
        min_step = 0.75 * (noms[i] - noms[i - 1])
        prev_cands = candidates[i - 1]
        curr_cands = candidates[i]
        for j, (ppem_curr, sc_curr) in enumerate(curr_cands):
            best_score = -math.inf
            best_prev = -1
            for k, (ppem_prev, _sc_prev) in enumerate(prev_cands):
                if dp[i - 1][k] == -math.inf:
                    continue
                if (ppem_curr - ppem_prev) >= min_step - 1e-9:
                    cand_score = dp[i - 1][k] + sc_curr
                    # Strict '>' keeps smaller ppem on exact ties (candidates are sorted asc)
                    if cand_score > best_score:
                        best_score = cand_score
                        best_prev = k
            dp[i][j] = best_score
            back[i][j] = best_prev

    best_final_score = -math.inf
    best_final_idx = -1
    for j in range(len(candidates[-1])):
        if dp[-1][j] > best_final_score:
            best_final_score = dp[-1][j]
            best_final_idx = j

    if best_final_idx < 0:
        raise ValueError("No feasible monotonic ppem ladder satisfies the 0.75x step constraint")

    chosen = [0] * len(pts)
    idx = best_final_idx
    for i in range(len(pts) - 1, -1, -1):
        chosen[i] = candidates[i][idx][0]
        idx = back[i][idx]

    return {pts[i]: chosen[i] for i in range(len(pts))}


def count_connected_components(levels: list[list[int]], connectivity: int = 8) -> int:
    """Count ink connected components (> 0) using 4- or 8-connectivity."""
    if connectivity not in (4, 8):
        raise ValueError(f"connectivity must be 4 or 8, got {connectivity}")
    if not levels or not levels[0]:
        return 0

    height = len(levels)
    width = len(levels[0])
    visited = [[False] * width for _ in range(height)]
    offsets = (
        ((-1, 0), (1, 0), (0, -1), (0, 1))
        if connectivity == 4
        else (
            (-1, 0),
            (1, 0),
            (0, -1),
            (0, 1),
            (-1, -1),
            (-1, 1),
            (1, -1),
            (1, 1),
        )
    )

    components = 0
    for y in range(height):
        row = levels[y]
        for x in range(min(width, len(row))):
            if row[x] > 0 and not visited[y][x]:
                components += 1
                visited[y][x] = True
                queue: deque[tuple[int, int]] = deque([(x, y)])
                while queue:
                    cx, cy = queue.popleft()
                    for dx, dy in offsets:
                        nx, ny = cx + dx, cy + dy
                        if (
                            0 <= ny < height
                            and 0 <= nx < len(levels[ny])
                            and not visited[ny][nx]
                            and levels[ny][nx] > 0
                        ):
                            visited[ny][nx] = True
                            queue.append((nx, ny))
    return components


def _is_valid_stem_side(
    levels: list[list[int]],
    sx: int,
    y: int,
    step_dir: int,
    gy0: int,
    gy1: int,
) -> bool:
    """Check whether neighbor (sx, y) belongs to a valid vertical black stem."""
    height = len(levels)
    if sx < 0 or sx >= len(levels[y]) or levels[y][sx] != 3:
        return False

    # Contiguous vertical run [y0, y1] of level==3 at column sx
    y0 = y
    while y0 > 0 and sx < len(levels[y0 - 1]) and levels[y0 - 1][sx] == 3:
        y0 -= 1
    y1 = y
    while y1 + 1 < height and sx < len(levels[y1 + 1]) and levels[y1 + 1][sx] == 3:
        y1 += 1

    if (y1 - y0 + 1) < MINSTEM:
        return False

    # At least one stem endpoint must border 0 or grid boundary (rejects closed bowls)
    top_clear = y0 == 0 or sx >= len(levels[y0 - 1]) or levels[y0 - 1][sx] == 0
    bot_clear = y1 == height - 1 or sx >= len(levels[y1 + 1]) or levels[y1 + 1][sx] == 0
    if not (top_clear or bot_clear):
        return False

    # Outer clearance guard across the horizontal stem thickness on row y
    nx = sx
    while 0 <= nx < len(levels[y]) and levels[y][nx] == 3:
        nx += step_dir
    for yy in range(gy0, gy1 + 1):
        if 0 <= nx < len(levels[yy]) and levels[yy][nx] == 3:
            return False
    return True


def _find_candidate_gap_runs(levels: list[list[int]]) -> list[list[tuple[int, int]]]:
    """Identify vertical gray-gap runs passing MINRUN=2, MINSTEM=5, and no-fringe rules."""
    height = len(levels)
    max_width = max(len(row) for row in levels)
    runs: list[list[tuple[int, int]]] = []
    for x in range(max_width):
        y = 0
        while y < height:
            if x >= len(levels[y]) or levels[y][x] not in (1, 2):
                y += 1
                continue
            gy0 = y
            gy1 = y
            while gy1 + 1 < height and x < len(levels[gy1 + 1]) and levels[gy1 + 1][x] in (1, 2):
                gy1 += 1
            if (gy1 - gy0 + 1) >= MINRUN:
                run_pixels: list[tuple[int, int]] = []
                for yy in range(gy0, gy1 + 1):
                    left_ok = _is_valid_stem_side(levels, x - 1, yy, -1, gy0, gy1)
                    right_ok = _is_valid_stem_side(levels, x + 1, yy, +1, gy0, gy1)
                    if left_ok and right_ok:
                        run_pixels.append((x, yy))
                if run_pixels:
                    runs.append(run_pixels)
            y = gy1 + 1
    return runs


def _label_components_8(levels: list[list[int]]) -> list[list[int]]:
    """Assign 8-connected component IDs (0 for empty, >=1 for ink) to every pixel."""
    height = len(levels)
    labels = [[0] * len(row) for row in levels]
    comp_id = 0
    offsets = (
        (-1, 0),
        (1, 0),
        (0, -1),
        (0, 1),
        (-1, -1),
        (-1, 1),
        (1, -1),
        (1, 1),
    )
    for y in range(height):
        for x in range(len(levels[y])):
            if levels[y][x] > 0 and labels[y][x] == 0:
                comp_id += 1
                labels[y][x] = comp_id
                queue: deque[tuple[int, int]] = deque([(x, y)])
                while queue:
                    cx, cy = queue.popleft()
                    for dx, dy in offsets:
                        nx, ny = cx + dx, cy + dy
                        if (
                            0 <= ny < height
                            and 0 <= nx < len(levels[ny])
                            and labels[ny][nx] == 0
                            and levels[ny][nx] > 0
                        ):
                            labels[ny][nx] = comp_id
                            queue.append((nx, ny))
    return labels


def _apply_pixels_zero(levels: list[list[int]], pixels: list[tuple[int, int]]) -> list[list[int]]:
    out = [row[:] for row in levels]
    for x, y in pixels:
        out[y][x] = 0
    return out


def crispen_gaps_only(levels: list[list[int]]) -> list[list[int]]:
    """Order-independent gap-only crispening (MINRUN=2, MINSTEM=5, no fringe crisping).

    Reads only from the unmodified input grid and strictly preserves both 4- and
    8-connected ink component counts by rejecting any bridge run (or cycle-breaking
    run group) that would alter topology.
    """
    if not levels or not levels[0]:
        return [row[:] for row in levels]

    candidate_runs = _find_candidate_gap_runs(levels)
    if not candidate_runs:
        return [row[:] for row in levels]

    c4_before = count_connected_components(levels, connectivity=4)
    c8_before = count_connected_components(levels, connectivity=8)

    # Filter out individual bridge runs (e.g. fused quote marks) strictly against immutable input.
    safe_runs: list[list[tuple[int, int]]] = []
    for run_pixels in candidate_runs:
        trial = _apply_pixels_zero(levels, run_pixels)
        if (
            count_connected_components(trial, connectivity=4) == c4_before
            and count_connected_components(trial, connectivity=8) == c8_before
        ):
            safe_runs.append(run_pixels)

    if not safe_runs:
        return [row[:] for row in levels]

    all_safe_pixels = [pt for run in safe_runs for pt in run]
    out = _apply_pixels_zero(levels, all_safe_pixels)
    if (
        count_connected_components(out, connectivity=4) == c4_before
        and count_connected_components(out, connectivity=8) == c8_before
    ):
        return out

    # Rare cycle case: two individually safe runs jointly disconnect a component.
    # Reject runs inside any offending component together (order-independent).
    labels = _label_components_8(levels)
    runs_by_comp: dict[int, list[tuple[int, int]]] = {}
    for run in safe_runs:
        px, py = run[0]
        cid = labels[py][px]
        runs_by_comp.setdefault(cid, []).extend(run)

    accepted_pixels: list[tuple[int, int]] = []
    for comp_pixels in runs_by_comp.values():
        comp_trial = _apply_pixels_zero(levels, comp_pixels)
        if (
            count_connected_components(comp_trial, connectivity=4) == c4_before
            and count_connected_components(comp_trial, connectivity=8) == c8_before
        ):
            accepted_pixels.extend(comp_pixels)

    return _apply_pixels_zero(levels, accepted_pixels)


def find_min_separation_kern_fp4(
    levels_a: list[list[int]],
    left_a: int,
    top_a: int,
    adv_a_fp4: int,
    levels_b: list[list[int]],
    left_b: int,
    top_b: int,
    base_kern_fp4: int,
) -> int:
    """Return minimal non-negative fp4 delta separating 8-conn core ink (lv >= 2)."""
    la = [[v if v >= 2 else 0 for v in row] for row in levels_a]
    lb = [[v if v >= 2 else 0 for v in row] for row in levels_b]
    if not any(v for row in la for v in row) or not any(v for row in lb for v in row):
        return 0
    exp = count_connected_components(la, connectivity=8) + count_connected_components(
        lb, connectivity=8
    )
    ha, wa = len(la), len(la[0])
    hb, wb = len(lb), len(lb[0])
    max_y = max(top_a, top_b)
    min_y = min(top_a - ha, top_b - hb)
    last_dx: int | None = None
    for dk in range(0, 128 - base_kern_fp4):
        dx = (adv_a_fp4 + base_kern_fp4 + dk + 8) >> 4
        if dx == last_dx:
            continue
        last_dx = dx
        min_x = min(left_a, dx + left_b)
        max_x = max(left_a + wa, dx + left_b + wb)
        grid = [[0] * (max_x - min_x) for _ in range(max_y - min_y)]
        for y, row in enumerate(la):
            for x, v in enumerate(row):
                if v:
                    grid[max_y - (top_a - y)][left_a + x - min_x] = v
        for y, row in enumerate(lb):
            for x, v in enumerate(row):
                if v:
                    gx = dx + left_b + x - min_x
                    gy = max_y - (top_b - y)
                    grid[gy][gx] = max(grid[gy][gx], v)
        if count_connected_components(grid, connectivity=8) == exp:
            return dk
    return 0
