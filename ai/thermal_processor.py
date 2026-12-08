"""
Raw 8x8 AMG8833 thermal grid processor:
- Configurable human-surface temperature filter
- Connected-component blob clustering (size, peak, mean, grid position, normalized bbox)
- Multi-frame temporal persistence & stillness tracking
"""

from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Tuple
import math
import numpy as np


@dataclass
class ThermalBlob:
    cells: List[Tuple[int, int]]  # list of (row, col)
    size: int
    peak_c: float
    mean_c: float
    cx_grid: float  # 0..7
    cy_grid: float  # 0..7
    cx_norm: float  # 0..1
    cy_norm: float  # 0..1
    bbox: List[float]  # [x, y, w, h] normalized 0..1
    in_filter: bool
    is_persistent: bool = False
    is_still: bool = False
    frame_count: int = 1


def extract_blobs(
    matrix_8x8: np.ndarray,
    temp_min_c: float,
    temp_max_c: float,
    min_cells: int = 1,
) -> List[ThermalBlob]:
    """
    Cluster thresholded 8x8 cells into connected thermal blobs (8-connectivity).
    First finds blobs inside [temp_min_c, temp_max_c]. If none, checks if any cell
    is significantly above ambient (> temp_max_c) as an out-of-filter anomaly.
    """
    if matrix_8x8.shape != (8, 8):
        matrix_8x8 = np.asarray(matrix_8x8, dtype=np.float32).reshape((8, 8))

    in_range_mask = (matrix_8x8 >= temp_min_c) & (matrix_8x8 <= temp_max_c)
    blobs = _cluster_mask(matrix_8x8, in_range_mask, min_cells=min_cells, in_filter=True)

    # Also detect hot out-of-filter anomalies above human range (e.g. fires/engines > temp_max_c)
    above_mask = matrix_8x8 > temp_max_c
    if np.any(above_mask):
        blobs.extend(_cluster_mask(matrix_8x8, above_mask, min_cells=min_cells, in_filter=False))

    blobs.sort(key=lambda b: b.peak_c, reverse=True)
    return blobs


def _cluster_mask(
    matrix: np.ndarray,
    mask: np.ndarray,
    min_cells: int,
    in_filter: bool,
) -> List[ThermalBlob]:
    visited = np.zeros((8, 8), dtype=bool)
    blobs: List[ThermalBlob] = []

    for r in range(8):
        for c in range(8):
            if not mask[r, c] or visited[r, c]:
                continue
            stack = [(r, c)]
            visited[r, c] = True
            cells: List[Tuple[int, int]] = []

            while stack:
                cr, cc = stack.pop()
                cells.append((cr, cc))
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        if dr == 0 and dc == 0:
                            continue
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < 8 and 0 <= nc < 8 and not visited[nr, nc] and mask[nr, nc]:
                            visited[nr, nc] = True
                            stack.append((nr, nc))

            if len(cells) < min_cells:
                continue

            temps = [float(matrix[cr, cc]) for cr, cc in cells]
            peak_c = max(temps)
            mean_c = sum(temps) / len(temps)

            rows = [cr for cr, _ in cells]
            cols = [cc for _, cc in cells]
            cx_grid = sum(cols) / len(cols)
            cy_grid = sum(rows) / len(rows)

            min_c, max_c = min(cols), max(cols)
            min_r, max_r = min(rows), max(rows)

            x0 = min_c / 8.0
            y0 = min_r / 8.0
            w = (max_c - min_c + 1) / 8.0
            h = (max_r - min_r + 1) / 8.0

            blobs.append(
                ThermalBlob(
                    cells=cells,
                    size=len(cells),
                    peak_c=round(peak_c, 2),
                    mean_c=round(mean_c, 2),
                    cx_grid=cx_grid,
                    cy_grid=cy_grid,
                    cx_norm=(cx_grid + 0.5) / 8.0,
                    cy_norm=(cy_grid + 0.5) / 8.0,
                    bbox=[round(x0, 4), round(y0, 4), round(w, 4), round(h, 4)],
                    in_filter=in_filter,
                )
            )
    return blobs


class PersistenceTracker:
    """
    Tracks thermal blobs across a rolling time window to distinguish
    transient single-frame noise from persistent thermal signatures.
    """

    def __init__(
        self,
        window_s: float = 2.0,
        min_frames: int = 4,
        stillness_max_drift_cells: float = 0.75,
    ) -> None:
        self.window_s = window_s
        self.min_frames = min_frames
        self.stillness_max_drift_cells = stillness_max_drift_cells
        self.history: Deque[Tuple[float, float, float]] = deque()  # (ts, cx_grid, cy_grid)

    def update(self, blobs: List[ThermalBlob], timestamp_s: float) -> List[ThermalBlob]:
        cutoff = timestamp_s - self.window_s
        while self.history and self.history[0][0] < cutoff:
            self.history.popleft()

        for b in blobs:
            matches = [
                (ts, hx, hy)
                for ts, hx, hy in self.history
                if math.hypot(b.cx_grid - hx, b.cy_grid - hy) <= 1.5
            ]
            b.frame_count = len(matches) + 1
            b.is_persistent = b.frame_count >= self.min_frames
            if b.is_persistent and matches:
                max_drift = max(
                    math.hypot(b.cx_grid - hx, b.cy_grid - hy) for _, hx, hy in matches
                )
                b.is_still = max_drift <= self.stillness_max_drift_cells
            else:
                b.is_still = False

        for b in blobs:
            self.history.append((timestamp_s, b.cx_grid, b.cy_grid))

        return blobs
