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


#: Samples coarser than this come from whole-ampere AC readings; finer ones
#: from the FLEXnet DC shunt.
COARSE_RES_W = 60.0


def _low_level(w: np.ndarray, block: int) -> float:
    """The level with cycling devices off: the lower quartile of ``block``-sample
    means (the means smooth whole-ampere flicker; with block 1, of the samples)."""
    if block > 1 and len(w) >= 2 * block:
        w = w[: len(w) // block * block].reshape(-1, block).mean(axis=1)
    return float(np.percentile(w, 25))


def align_sources(series: PowerSeries, window: int = 900, block: int = 30,
                  min_run: int = 15) -> PowerSeries:
    """Make the level continuous where the series changes measurement source.

    While a generator or the grid charges the battery, the shunt cannot give
    the load, so the series switches from DC-derived values to the inverter's
    whole-ampere AC readings.  Taken while it charges, those differ from the
    shunt's by tens of watts (about 110 W high on a real system), and left
    alone that offset looks like a device switching on when the AC source
    starts and off when it stops.

    The shunt's values are the reference.  Each run of coarse samples is
    shifted by the difference between its low level and the neighbouring fine
    run's, over ``window`` samples at each boundary (averaged when it has two;
    900 samples is 30 minutes at the MATE3's 2-second rate, longer than a
    fridge's run, so the window always holds some time with it off).
    The low level is used rather than the mean so that a fridge that happens
    to be running at the boundary is not carried through the whole run, where
    its cycles are too small to see.  Runs shorter than ``min_run`` samples are
    flicker, not a change of source, and are left as they are.
    """
    n = len(series.t)
    if n < 2 * min_run:
        return series
    coarse = series.res >= COARSE_RES_W
    runs: List[List] = []        # [start, end, coarse]
    for i in range(n):
        if runs and coarse[i] == runs[-1][2]:
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, bool(coarse[i])])
    merged: List[List] = []
    for r in runs:
        if merged and (r[1] - r[0] < min_run or merged[-1][2] == r[2]):
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    if len(merged) < 2:
        return series
    w = series.w.astype(float).copy()
    shifted = []
    for k, (s0, e0, is_coarse) in enumerate(merged):
        if not is_coarse:
            continue
        offs = []
        if k > 0:
            ps, pe, _ = merged[k - 1]
            offs.append(_low_level(series.w[s0:min(e0, s0 + window)], block)
                        - _low_level(series.w[max(ps, pe - window):pe], 1))
        if k + 1 < len(merged):
            ns, ne, _ = merged[k + 1]
            offs.append(_low_level(series.w[max(s0, e0 - window):e0], block)
                        - _low_level(series.w[ns:min(ne, ns + window)], 1))
        off = float(np.mean(offs))
        w[s0:e0] -= off
        shifted.append(round(off))
    notes = list(series.notes) + [f"AC readings shifted by {', '.join(f'{o:+d}' for o in shifted)} W to the DC shunt's level"]
    return PowerSeries(series.t, w, series.res, notes, series.dc_fit, series.ac_w)


#: Coarse plateaus are split again on means of this many samples (one minute at
#: the MATE3's 2-second rate), where a change smaller than one ampere step shows.
COARSE_BLOCK = 30
#: Smallest change of the block means taken as a switch inside a coarse plateau.
#: One-minute means of whole-ampere readings wander by about 35 W with nothing
#: switching; a small fridge's compressor adds about 55 W.
COARSE_SPLIT_W = 40.0
#: The same for the DC shunt's fine readings, whose one-minute means wander by
#: about 10 W: a small fridge switching off (about 40 W on the AC side) is at
#: the edge of the 40 W switching threshold for single samples.
FINE_SPLIT_W = 25.0


def _split_coarse(t: np.ndarray, w: np.ndarray, a: int, b: int, block: int = COARSE_BLOCK,
                  thr: float = COARSE_SPLIT_W, confirm: int = 3) -> List[int]:
    """Where a coarse plateau w[a:b] changes level by less than one ampere step.

    Whole-ampere readings flicker between two adjacent values, and the median
    filter that finds switching events keeps that flicker, so a device smaller
    than one step (a fridge while a generator charges) is merged into the
    plateau around it.  The flicker averages out over a minute: here the
    plateau is split where ``confirm`` consecutive ``block``-sample means lie
    on one side of the current level (the median of its last ten means), each
    by more than 0.6 ``thr`` and together by more than ``thr`` on average.  Each split is placed at the sample in the block before or the
    block of the change that best separates the means on its two sides.
    A switch on with a start-up surge in that range is placed at the surge.
    Returns the indices of the splits.
    """
    nb = (b - a) // block
    if nb < 2 * confirm:
        return []
    m = w[a:a + nb * block].reshape(nb, block).mean(axis=1)
    cuts: List[int] = []
    start, pending = 0, []
    for j in range(1, nb):
        level = float(np.median(m[start:j][-10:]))
        if abs(m[j] - level) > 0.6 * thr and (not pending or np.sign(m[j] - level) == np.sign(m[pending[0]] - level)):
            pending.append(j)
        else:
            pending = []
        if len(pending) >= confirm and abs(float(np.mean(m[pending[-confirm:]])) - level) <= thr:
            pending = pending[1:]
        elif len(pending) >= confirm:
            j0 = pending[0]
            lo, hi = a + (j0 - 1) * block, min(b, a + (j + 1) * block)
            best = max(range(max(a + 1, lo), min(b - 1, hi)),
                       key=lambda k: abs(w[max(a, k - block):k].mean() - w[k:min(b, k + block)].mean()))
            if m[j0] > level:
                # A start-up surge marks the switch exactly.
                after = float(np.mean(m[pending[-confirm:]]))
                surge = [k for k in range(max(a + 1, lo), min(b - 1, hi)) if w[k] - after > AC_SURGE_MIN_W]
                if surge:
                    best = surge[0]
            cuts.append(best)
            start, pending = min(j, (best - a + block - 1) // block), []
    return cuts


def segment(series: PowerSeries, threshold_w: Optional[float] = None,
            confirm: int = 3, max_gap_s: Optional[float] = None,
            filter_k: int = 5) -> List[Segment]:
    """Find plateaus.

    Switching events are found on a median-filtered copy of the series, which
    removes rounding flicker and single-sample spikes; plateau means and
    surges are measured on the raw samples.  A new plateau starts when
    ``confirm`` consecutive filtered samples differ from the current plateau's
    median by more than ``threshold_w``.  Gaps longer than ``max_gap_s`` end a
    plateau.  Runs of AC readings are first aligned with the DC shunt's level
    (``align_sources``), so a change of source is not taken for a switch.
    """
    series = align_sources(series)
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
    return _refine_coarse(segs, series, step)


def _refine_coarse(segs: List[Segment], series: PowerSeries, step: float) -> List[Segment]:
    """Split long plateaus on one-minute means (``_split_coarse``): coarse ones
    where a device smaller than one ampere step switched, fine ones where a
    step at the edge of the switching threshold was missed.  A start-up surge
    at a split is kept as its peak."""
    t, w = series.t, series.w
    out: List[Segment] = []
    for seg in segs:
        a = int(np.searchsorted(t, seg.start))
        b = int(np.searchsorted(t, seg.end))
        thr = COARSE_SPLIT_W if seg.res_w >= COARSE_RES_W else FINE_SPLIT_W
        cuts = _split_coarse(t, w, a, b, thr=thr)
        if not cuts:
            out.append(seg)
            continue
        bounds = [a] + cuts + [b]
        for k in range(len(bounds) - 1):
            s0, e0 = bounds[k], bounds[k + 1]
            vals = w[s0:e0]
            peak, gap = (seg.peak_w, seg.gap_before) if k == 0 else (None, False)
            if k > 0:
                before = float(np.mean(w[max(bounds[k - 1], s0 - COARSE_BLOCK):s0]))
                after = float(np.mean(w[s0:min(e0, s0 + COARSE_BLOCK)]))
                raw_peak = float(np.max(w[max(0, s0 - 3):s0 + 4]))
                if after > before and raw_peak - after > AC_SURGE_MIN_W:
                    peak = raw_peak
            end_t = float(t[e0]) if e0 < len(t) and k < len(bounds) - 2 else seg.end
            out.append(Segment(float(t[s0]), end_t, float(np.mean(vals)), float(np.std(vals)),
                               len(vals), peak, gap, float(np.median(series.res[s0:e0]))))
    return out
