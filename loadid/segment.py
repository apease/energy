"""Split a load power series into steady plateaus separated by switching events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import numpy as np

from .mate3 import PowerSeries


@dataclass
class Segment:
    start: float          # POSIX seconds
    end: float            # POSIX seconds
    mean_w: float         # mean of the raw samples (averages out amp rounding)
    std_w: float
    n: int
    peak_w: Optional[float] = None   # start-up surge seen at the switching event
    gap_before: bool = False         # data missing just before this segment
    res_w: float = 120.0             # measurement resolution over the plateau

    @property
    def duration(self) -> float:
        return max(self.end - self.start, 1e-6)


#: How far a coarse AC-side reading must stand above the new plateau to count
#: as a start-up surge (about two whole-ampere steps at 120 V).
AC_SURGE_MIN_W = 250.0


def median_filter(w: np.ndarray, k: int = 5) -> np.ndarray:
    if k <= 1 or len(w) < k:
        return w.copy()
    pad = k // 2
    padded = np.pad(w, pad, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, k)
    return np.median(windows, axis=1)


def default_threshold(resolution_w: float) -> float:
    """Smallest step treated as a switching event.

    With whole-ampere currents a steady load flickers between two adjacent
    ampere values, so the threshold must exceed one ampere step.
    """
    if resolution_w >= 60:
        return max(40.0, 1.05 * resolution_w)
    return max(40.0, 3 * resolution_w)   # fine (DC shunt) data: above lighting-level ripple


def segment(series: PowerSeries, threshold_w: Optional[float] = None,
            confirm: int = 3, max_gap_s: Optional[float] = None,
            filter_k: int = 5) -> List[Segment]:
    """Find plateaus.

    Switching events are found on a median-filtered copy of the series, which
    removes rounding flicker and single-sample spikes; plateau means and
    surges are measured on the raw samples.  A new plateau starts when
    ``confirm`` consecutive filtered samples differ from the current plateau's
    median by more than ``threshold_w``.  Gaps longer than ``max_gap_s`` end a
    plateau.
    """
    t, w = series.t, series.w
    if len(t) == 0:
        return []
    step = float(np.median(np.diff(t))) if len(t) > 1 else 1.0
    if max_gap_s is None:
        max_gap_s = max(10 * step, 30.0)
    if threshold_w is None:
        thr = np.array([default_threshold(r) for r in series.res])
    else:
        thr = np.full(len(t), float(threshold_w))
    wf = median_filter(w, filter_k)
    ac = series.ac_w

    segs: List[Segment] = []
    state = {"start": 0, "peak": None, "gap": False}

    def close(end_idx: int, end_t: float) -> None:
        s = state["start"]
        vals = w[s:end_idx]
        if len(vals):
            segs.append(Segment(float(t[s]), float(end_t), float(np.mean(vals)),
                                float(np.std(vals)), len(vals), state["peak"], state["gap"],
                                float(np.median(series.res[s:end_idx]))))
        state["start"] = end_idx

    pending: List[int] = []
    for i in range(1, len(t)):
        if t[i] - t[i - 1] > max_gap_s:
            close(i, t[i - 1] + step)
            state["peak"], state["gap"] = None, True
            pending = []
            continue
        s = state["start"]
        level = float(np.median(wf[s:i][-30:]))
        threshold_w = thr[i]
        if abs(wf[i] - level) > threshold_w:
            pending.append(i)
        else:
            pending = []
        if len(pending) >= confirm:
            j = pending[0]
            # The raw sample at the edge may hold a start-up surge; the AC side
            # sometimes catches one that a DC-derived series misses.
            lo = max(state["start"], j - 2)
            raw_peak = float(np.max(w[lo:j + 2]))
            new_level = float(np.median(w[pending[1:] + [i]]))
            if ac is not None:
                # Whole-ampere AC readings round up by a step or two; only a clear spike counts.
                ac_peak = float(np.max(ac[lo:j + 2]))
                if ac_peak - new_level > AC_SURGE_MIN_W:
                    raw_peak = max(raw_peak, ac_peak)
            peak = None
            if new_level > level and raw_peak - new_level > 0.5 * (new_level - level) + threshold_w:
                peak = raw_peak
            close(j, t[j])
            state["peak"], state["gap"] = peak, False
            pending = []
    close(len(t), t[-1] + step)
    return segs
