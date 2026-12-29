"""Best-guess recognition of which devices are running.

The total load is a sum of devices, each in one of its states (off, or one of
the operating states of its profile).  The recognizer searches over joint
states of all the devices in the site inventory, plateau by plateau, with a
beam search.  Each hypothesis is scored by

* how well the sum of its devices' power ranges, plus a baseline for loads
  that are not listed, explains the plateau's mean power;
* the cost of the switching events it needs: turning a device on costs more
  for a rarely used device, several devices switching at the same moment is
  unlikely, and a start-up surge is evidence for a motor turning on.  For a
  device whose own surge was measured (``peak_w``), a surge of that size is
  strong evidence that it started, and a start with no surge, or a surge of
  quite another size, is evidence against;
* how plausible the time each device spends in each state is, against the
  profile's duration range.

Because several devices often run at once and devices of similar power look
alike, the answer is a best guess.  Each reported activity carries a
confidence: the share of beam weight, a few plateaus later, of hypotheses in
which that device was on (fixed-lag smoothing over the beam).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .profiles import MOTOR_PROFILES, Device, DeviceProfile, Inventory, StateSpec
from .segment import COARSE_RES_W, Segment, default_threshold


@dataclass
class Settings:
    beam: int = 48
    lag: int = 8                    # plateaus of look-ahead for confidences
    temperature: float = 1.5        # softens beam weights (beam marginals)
    conf_scale: float = 4.0         # log-likelihood ratio units per logit
    conf_offset: float = 0.0        # logit offset (calibrated on simulations)
    max_changes: int = 2            # devices that may switch at one event
    multi_change_cost: float = 2.5
    off_cost: float = 0.3
    stage_change_cost: float = 0.3
    rare_state_cost: float = 2.0
    surge_bonus: float = 1.0
    # For a device with its own measured start-up surge (peakPowerRange):
    surge_match_bonus: float = 2.5  # a surge of its size at the step it starts on
    missing_surge_cost: float = 10.0  # no surge (or a far smaller one) where it would start
    wrong_surge_cost: float = 1.5   # a far larger surge: another device's start
    surge_tolerance: float = 0.4    # how far outside the measured range still matches
    short_stay_cost: float = 2.0
    long_stay_cost: float = 3.0
    hazard: float = 0.5             # cost per mean state duration spent in a state
    edge_weight: float = 2.0
    ripple: bool = False            # allow for modulated loads' drift at steps (hurt in tests)
    sigma_floor_w: float = 15.0
    sigma_rel: float = 0.03
    init_rounds: int = 4            # devices that may already be on at the start
    # Set brief excursions that no listed device can explain aside before the
    # search, as loads that are not on the list (see ``brief_unlisted``).
    unlisted: bool = True


@dataclass
class Activity:
    """A period during which one device is estimated to have been operating."""

    device: Device
    start: float
    end: float
    confidence: float
    states: Dict[str, float] = field(default_factory=dict)   # state name -> seconds
    mean_load_w: float = 0.0                                 # total load meanwhile
    evidence: float = 0.0                                    # log-likelihood ratio

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Result:
    segments: List[Segment]
    devices: List[Device]
    path: List[Tuple[int, ...]]               # MAP joint state per segment
    on_prob: np.ndarray                       # [segment, device] confidence
    activities: List[Activity]
    baseline: Tuple[float, float]
    residual_w: np.ndarray                    # plateau mean - explained mid power
    #: Brief excursions put down to a load that is not on the list.
    unlisted: List[Activity] = field(default_factory=list)


#: A plateau shorter than this that steps up and comes back is a brief
#: excursion (see ``brief_unlisted``).
BRIEF_S = 90.0
#: The smallest such step, and how close the level must come back: within
#: BRIEF_RETURN of the step or BRIEF_RETURN_W, whichever is smaller (a device
#: that switched on and stays on, such as a fridge after its start-up surge,
#: does not come back).  An excursion lasts at least BRIEF_MIN_S: one or two
#: samples are a surge, not a load.
BRIEF_MIN_S = 10.0
BRIEF_MIN_W = 30.0
BRIEF_RETURN = 0.3
BRIEF_RETURN_W = 30.0
#: A listed device can explain an excursion when it runs in one of its states
#: for as briefly as the excursion's length times this, at a power within
#: BRIEF_POWER_TOL of the state's range.
BRIEF_SPELL_SLACK = 2.0
BRIEF_POWER_TOL = 0.25
UNLISTED_DEVICE = Device("UnlistedBriefLoad",
                         DeviceProfile("ElectricDevice", "UnlistedBriefLoad", [StateSpec("on", 0.0, 1e6, 0.0, BRIEF_S)]),
                         "load not on the list")


#: An excursion whose start-up surge stands this many times its step above the
#: level before it was a motor starting.
BRIEF_SURGE_RATIO = 2.0


def _explains(dev: Device, step_w: float, dur_s: float, surge_w: Optional[float] = None) -> bool:
    """Could ``dev`` switch on by ``step_w`` for only ``dur_s`` seconds, with a
    start-up surge of ``surge_w`` above the level before (None: none seen)?"""
    p = dev.profile
    if p.always_on:
        return False
    if surge_w is not None and surge_w > BRIEF_SURGE_RATIO * step_w:
        # A large surge: only a motor, or a device whose own surge was measured.
        if not ((p.profile in MOTOR_PROFILES and p.surge_ratio >= 1.5) or p.peak):
            return False
    for st in p.states:
        lo, hi = st.lo * (1 - BRIEF_POWER_TOL), st.hi * (1 + BRIEF_POWER_TOL)
        if lo <= step_w <= hi and st.min_s <= dur_s * BRIEF_SPELL_SLACK:
            return True
    return False


def brief_unlisted(segs: List[Segment], inventory: Inventory) -> Tuple[List[Segment], List[Activity]]:
    """Set aside brief excursions that no listed device can explain.

    A plateau shorter than BRIEF_S that the power steps up into and comes back
    from is a brief excursion.  If no listed device runs that briefly at that
    power (a battery charger charges for twenty minutes or more), something not
    on the list was used for a moment: a drill, a hair dryer, a blender.  A
    start-up surge far larger than the step marks a motor, which rules out
    devices that do not surge (lights, chargers).  The
    search would otherwise have to give it to some listed device, however long
    that device's spells are.  The excursion is reported as an unlisted load
    and its plateau is joined to the ones around it.

    A plateau of a few seconds above the level that follows it, where a device
    switches on and stays on, is that device's start-up surge: it becomes the
    peak of the plateau after it.
    """
    out: List[Segment] = []
    found: List[Activity] = []
    k = 0
    while k < len(segs):
        seg = segs[k]
        if out and k + 1 < len(segs) and seg.duration < BRIEF_S and not seg.gap_before \
                and not segs[k + 1].gap_before:
            before, after = out[-1], segs[k + 1]
            up = seg.mean_w - before.mean_w
            back = after.mean_w - before.mean_w
            surge = None if seg.peak_w is None else seg.peak_w - before.mean_w
            if seg.duration < BRIEF_MIN_S and back >= BRIEF_MIN_W and seg.mean_w > after.mean_w:
                # A few samples above a device's new level as it starts: its
                # start-up surge, not a load of its own.
                peak = max(seg.peak_w or seg.mean_w, seg.mean_w, after.peak_w or 0.0)
                out.append(Segment(seg.start, after.end, after.mean_w, after.std_w, after.n, peak,
                                   seg.gap_before, after.res_w))
                k += 2
                continue
            if up >= BRIEF_MIN_W and seg.duration >= BRIEF_MIN_S \
                    and abs(back) <= min(BRIEF_RETURN_W, BRIEF_RETURN * up) \
                    and not any(_explains(d, up, seg.duration, surge) for d in inventory.devices):
                found.append(Activity(UNLISTED_DEVICE, seg.start, seg.end, 1.0, {"on": seg.duration},
                                      float(seg.mean_w)))
                # Join before and after into one plateau around the excursion.
                n = before.n + after.n
                mean = (before.mean_w * before.n + after.mean_w * after.n) / max(n, 1)
                out[-1] = Segment(before.start, after.end, mean, max(before.std_w, after.std_w), n,
                                  before.peak_w, before.gap_before, max(before.res_w, after.res_w))
                k += 2
                continue
        out.append(seg)
        k += 1
    return out, found


@dataclass
class _Hyp:
    states: Tuple[int, ...]
    durs: Tuple[float, ...]     # seconds in the current state
    sess: Tuple[float, ...]     # seconds since the device left off
    score: float
    back: int


class Recognizer:
    def __init__(self, inventory: Inventory, resolution_w: float,
                 settings: Optional[Settings] = None):
        self.inv = inventory
        self.cfg = settings or Settings()
        self.devs = inventory.devices
        self.res = resolution_w
        # Per device, per state (state 0 is off, drawing standby power):
        # mid power, power variance, duration limits, rarity.
        self.mid: List[List[float]] = []
        self.var: List[List[float]] = []
        self.min_s: List[List[float]] = []
        self.max_s: List[List[float]] = []
        self.rare: List[List[bool]] = []
        self.sess_rng: List[Tuple[float, float]] = []
        for d in self.devs:
            p = d.profile
            spans = [p.standby] + [(s.lo, s.hi) for s in p.states]
            self.mid.append([(a + b) / 2 for a, b in spans])
            self.var.append([((b - a) / 4) ** 2 for a, b in spans])
            self.min_s.append([0.0] + [s.min_s for s in p.states])
            self.max_s.append([math.inf] + [s.max_s for s in p.states])
            self.rare.append([False] + [s.rare for s in p.states])
            self.sess_rng.append(p.session_range())
        self.always = [d.profile.always_on for d in self.devs]
        self.forward = [d.profile.forward_only for d in self.devs]
        self.entry_max = []
        for d in self.devs:
            k = next((i for i, st in enumerate(d.profile.states) if st.hi >= 50.0), 0)
            self.entry_max.append(k + 1)
        self.ripple_var = [(0.2 * max(self.mid[i][1:])) ** 2
                           if d.profile.profile == "ModulatedElectronicLoadProfile" else 0.0
                           for i, d in enumerate(self.devs)]
        self.cheap_start = [d.profile.always_on or d.profile.profile in
                            ("CyclicMotorLoadProfile", "AlwaysOnBaselineLoadProfile") for d in self.devs]
        self.motor = [d.profile.profile in MOTOR_PROFILES and d.profile.surge_ratio >= 1.5
                      for d in self.devs]
        self.sigma0 = self._sigma0(resolution_w)

    def _sigma0(self, res_w: float) -> float:
        return max(self.cfg.sigma_floor_w, 0.35 * res_w)

    @staticmethod
    def _silent_w(seg: Segment) -> float:
        """Devices drawing less than this cannot be seen switching."""
        return default_threshold(seg.res_w)

    # -- scoring ---------------------------------------------------------
    def _sums(self, states: Sequence[int]) -> Tuple[float, float]:
        mid = self.base_mid + sum(self.mid[d][s] for d, s in enumerate(states))
        var = self.base_var + sum(self.var[d][s] for d, s in enumerate(states))
        return mid, var

    def _plateau(self, states: Sequence[int], seg: Segment) -> float:
        """The plateau's fit under a joint state."""
        return self._fit(*self._sums(states), seg)

    def _fit(self, mid: float, var: float, seg: Segment) -> float:
        """Log-likelihood of the plateau mean under a hypothesis.

        Each device in a state contributes the middle of its power range, with
        a variance of a quarter of the range squared; wide or many devices make
        the prediction vaguer and so score lower unless they are needed.
        """
        p = seg.mean_w
        var = var + self._sigma0(seg.res_w) ** 2 + (self.cfg.sigma_rel * p) ** 2
        weight = 1.0 + math.log1p(seg.duration / 20.0)
        return weight * (-0.5 * (p - mid) ** 2 / var - 0.5 * math.log(var))

    def _edge(self, h: _Hyp, st: Sequence[int], seg: Segment, prev: Segment) -> float:
        """Log-likelihood of the step between two plateaus.

        The size of a switching step is measured much more precisely than
        either plateau, because the power of devices that do not switch
        cancels; it is the main evidence for which device switched.
        """
        if seg.gap_before:
            return 0.0
        dp = seg.mean_w - prev.mean_w
        pred, var = 0.0, self._sigma0(max(seg.res_w, prev.res_w)) ** 2 + (self.cfg.sigma_rel * abs(dp)) ** 2
        for d, (a, b) in enumerate(zip(h.states, st)):
            if a != b:
                pred += self.mid[d][b] - self.mid[d][a]
                var += self.var[d][a] + self.var[d][b]
            elif a and self.cfg.ripple:
                var += self.ripple_var[d]          # a TV's draw drifts with the picture
        return self.cfg.edge_weight * (-0.5 * (dp - pred) ** 2 / var - 0.5 * math.log(var))

    def _surge_fit(self, d: int, seg: Segment, prev: Optional[Segment]) -> Optional[str]:
        """For a device with a measured surge starting at ``seg``: "match" if the
        step's surge has its size, "missing" if there is none or a far smaller
        one, "larger" if there is a far larger one (another device starting),
        None if the data cannot tell (no device surge, a gap before the step)."""
        peak = self.devs[d].profile.peak
        if peak is None or prev is None or seg.gap_before:
            return None
        if seg.peak_w is None and seg.res_w >= COARSE_RES_W:
            # Whole-amp AC readings every 2 s usually miss a motor's sub-second
            # surge, so its absence there says nothing.
            return None
        surge = 0.0 if seg.peak_w is None else seg.peak_w - prev.mean_w   # other loads cancel, as in _edge
        tol = self.cfg.surge_tolerance
        if surge < peak[0] * (1 - tol):
            return "missing"
        return "match" if surge <= peak[1] * (1 + tol) else "larger"

    def _transition(self, h: _Hyp, changes: Sequence[Tuple[int, int]], seg: Segment,
                    first: bool = False, prev: Optional[Segment] = None) -> float:
        cost = 0.0
        cfg = self.cfg
        surge_used = False
        for d, s_new in changes:
            s_old = h.states[d]
            if s_old == 0:
                c = 0.5 if (first and self.cheap_start[d]) else self.devs[d].profile.activation_cost
                fit = None if first else self._surge_fit(d, seg, prev)
                if fit == "match" and not surge_used:
                    c -= cfg.surge_match_bonus
                    surge_used = True
                elif fit == "missing":
                    c += cfg.missing_surge_cost
                elif fit == "larger":
                    c += cfg.wrong_surge_cost
                elif fit is None and self.motor[d] and seg.peak_w is not None and not surge_used:
                    c -= cfg.surge_bonus
                    surge_used = True
            elif s_new == 0:
                c = cfg.off_cost
                lo = self.sess_rng[d][0]
                if not first and lo > 0 and h.sess[d] < lo:
                    c += cfg.short_stay_cost * (1 - h.sess[d] / lo)
            else:
                c = cfg.stage_change_cost
            if self.rare[d][s_new]:
                c += cfg.rare_state_cost
            mn = self.min_s[d][s_old]
            if s_old != 0 and not first and mn > 0 and h.durs[d] < mn:
                c += cfg.short_stay_cost * (1 - h.durs[d] / mn)
            cost += c
        visible = sum(1 for d, s_new in changes
                      if abs(self.mid[d][s_new] - self.mid[d][h.states[d]]) >= self._silent_w(seg))
        if visible > 1 and not first:
            cost += cfg.multi_change_cost * (visible - 1)
        if seg.gap_before:
            cost *= 0.3
        return cost

    def _stay_penalty(self, states: Sequence[int], durs: Sequence[float],
                      sess: Sequence[float], seg: Segment) -> float:
        pen = 0.0
        for d, s in enumerate(states):
            if not s or self.always[d]:
                continue
            mean_s = (self.min_s[d][s] + self.max_s[d][s]) / 2
            pen += self.cfg.hazard * seg.duration / mean_s
            for elapsed, limit in ((durs[d], self.max_s[d][s]), (sess[d], self.sess_rng[d][1])):
                if elapsed > limit:
                    over = min(seg.duration, elapsed - limit)
                    pen += self.cfg.long_stay_cost * over / limit
        return pen

    # -- search ----------------------------------------------------------
    def _singles(self, h: _Hyp) -> List[Tuple[int, int]]:
        out = []
        for d, s_cur in enumerate(h.states):
            for s in range(len(self.mid[d])):
                if s == s_cur or (self.always[d] and s == 0):
                    continue
                # A use begins in a device's first listed state (an oven heats
                # before it holds), or in the first one that draws visible
                # power when the earlier ones do not (a washer fills unseen).
                if s_cur == 0 and s > self.entry_max[d]:
                    continue
                if self.forward[d] and s and s < s_cur:
                    continue
                out.append((d, s))
        return out

    def _candidates(self, h: _Hyp, seg: Segment) -> List[List[Tuple[int, int]]]:
        cands: List[List[Tuple[int, int]]] = [[]]
        singles = self._singles(h)
        cands += [[c] for c in singles]
        # Devices drawing less than one switching step turn off unseen; let
        # them do so alongside any visible event.
        silent = [(d, 0) for d, st in enumerate(h.states)
                  if st and not self.always[d] and self.mid[d][st] - self.mid[d][0] < self._silent_w(seg)]
        for c in list(cands):
            for so in silent:
                if all(x[0] != so[0] for x in c):
                    cands.append(c + [so])
        if self.cfg.max_changes >= 2 and singles:
            mid, _ = self._sums(h.states)
            need = seg.mean_w - mid
            if abs(need) > 2 * self._sigma0(seg.res_w):
                def delta(c: Tuple[int, int]) -> float:
                    d, s = c
                    return self.mid[d][s] - self.mid[d][h.states[d]]
                ranked = sorted(singles, key=lambda c: abs(need - delta(c)))[:14]
                for i in range(len(ranked)):
                    for j in range(i + 1, len(ranked)):
                        if ranked[i][0] != ranked[j][0]:
                            cands.append([ranked[i], ranked[j]])
        return cands

    def _apply(self, h: _Hyp, changes: Sequence[Tuple[int, int]], dur: float):
        states, durs, sess = list(h.states), list(h.durs), list(h.sess)
        for d, s in changes:
            if h.states[d] == 0:
                sess[d] = 0.0
            states[d] = s
            durs[d] = 0.0
        durs = [x + dur for x in durs]
        sess = [(x + dur) if st else 0.0 for x, st in zip(sess, states)]
        return tuple(states), tuple(durs), tuple(sess)

    def _estimate_baseline(self, segs: List[Segment]) -> Tuple[float, float]:
        if self.inv.baseline_w:
            return tuple(self.inv.baseline_w)  # type: ignore[return-value]
        return _baseline(self, segs, BASELINE_USUAL_Q)

    def run(self, segs: List[Segment]) -> Result:
        cfg = self.cfg
        n = len(self.devs)
        self.base = self._estimate_baseline(segs)
        self.base_mid = sum(self.base) / 2
        self.base_var = ((self.base[1] - self.base[0]) / 4) ** 2
        start_states = tuple(1 if self.always[d] else 0 for d in range(n))
        zeros = tuple(0.0 for _ in range(n))
        beams: List[List[_Hyp]] = []
        on_prob = np.zeros((len(segs), n))

        for k, seg in enumerate(segs):
            pool: Dict[Tuple[int, ...], _Hyp] = {}
            if k == 0:
                frontier = {start_states: _Hyp(start_states, zeros, zeros, 0.0, -1)}
                for _ in range(cfg.init_rounds):
                    nxt = dict(frontier)
                    for h in frontier.values():
                        for d, s in self._singles(h):
                            st, du, se = self._apply(h, [(d, s)], 0.0)
                            sc = h.score - self._transition(h, [(d, s)], seg, first=True)
                            if st not in nxt or nxt[st].score < sc:
                                nxt[st] = _Hyp(st, du, se, sc, -1)
                    ranked = sorted(nxt.values(), key=lambda h: h.score + self._plateau(h.states, seg),
                                    reverse=True)
                    frontier = {h.states: h for h in ranked[: cfg.beam * 4]}
                for h in frontier.values():
                    st, du, se = self._apply(h, [], seg.duration)
                    sc = h.score + self._plateau(st, seg) - self._stay_penalty(st, du, se, seg)
                    pool[st] = _Hyp(st, du, se, sc, -1)
            else:
                for bi, h in enumerate(beams[-1]):
                    for changes in self._candidates(h, seg):
                        st, du, se = self._apply(h, changes, seg.duration)
                        sc = (h.score - self._transition(h, changes, seg, prev=segs[k - 1])
                              + self._plateau(st, seg) + self._edge(h, st, seg, segs[k - 1])
                              - self._stay_penalty(st, du, se, seg))
                        old = pool.get(st)
                        if old is None or old.score < sc:
                            pool[st] = _Hyp(st, du, se, sc, bi)
            beam = sorted(pool.values(), key=lambda h: h.score, reverse=True)[: cfg.beam]
            beams.append(beam)
            if k >= cfg.lag:
                self._smooth_into(on_prob, beams, k, k - cfg.lag)
        last = len(segs) - 1
        for j in range(max(0, last - cfg.lag + 1), last + 1):
            self._smooth_into(on_prob, beams, last, j)

        path = self._trace(beams, last, 0)
        activities = self._activities(segs, path, on_prob)
        for act, run in zip(activities, self._runs):
            act.evidence = self._evidence(segs, path, act, run)
            act.confidence = 1.0 / (1.0 + math.exp(-(act.evidence / cfg.conf_scale + cfg.conf_offset)))
        resid = np.array([seg.mean_w - self._sums(st)[0] for seg, st in zip(segs, path)])
        return Result(segs, self.devs, path, on_prob, activities, self.base, resid)

    def _evidence(self, segs: List[Segment], path: List[Tuple[int, ...]], act: Activity,
                  run_info: Tuple[int, List[int]]) -> float:
        """Log-likelihood ratio of an activity against its best alternative.

        The alternative removes the device for the whole activity and lets at
        most one other device take a different state over the same span
        instead (paying that device's activation cost).  The ratio covers the
        plateau fits within the span and the switching steps at its two ends.
        A large ratio means nothing else in the inventory explains the power.
        """
        d, run = run_info
        if self.always[d]:
            return 20.0
        k0, k1 = run[0], run[-1]

        class _S:  # minimal stand-in for _Hyp in _edge
            def __init__(self, st):
                self.states = st

        def span_score(sts: List[Tuple[int, ...]]) -> float:
            sc = sum(self._plateau(st, segs[k]) for st, k in zip(sts, run))
            if k0 > 0:
                sc += self._edge(_S(path[k0 - 1]), sts[0], segs[k0], segs[k0 - 1])
            if k1 + 1 < len(segs):
                sc += self._edge(_S(sts[-1]), path[k1 + 1], segs[k1 + 1], segs[k1])
            return sc

        actual = span_score([path[k] for k in run])
        # Alternatives: per plateau, either nothing replaces the device or one
        # other device takes a different state; a Viterbi pass over the span
        # picks the best sequence, charging for each substitution it starts.
        base_alt = [tuple(0 if i == d else x for i, x in enumerate(path[k])) for k in run]
        options: List[Optional[Tuple[int, int]]] = [None]
        for e in range(len(self.devs)):
            if e != d and not self.always[e]:
                options += [(e, s_new) for s_new in range(len(self.mid[e]))]

        def alt_state(j: int, opt) -> Tuple[int, ...]:
            st = base_alt[j]
            if opt is None:
                return st
            e, s_new = opt
            return tuple(s_new if i == e else x for i, x in enumerate(st))

        def start_cost(j: int, opt) -> float:
            if opt is None:
                return 0.0
            e, s_new = opt
            cur = base_alt[j][e]
            if cur == s_new:
                return 0.0
            return self.devs[e].profile.activation_cost if cur == 0 else self.cfg.stage_change_cost

        m = len(run)
        prev_sc = []
        for opt in options:
            st = alt_state(0, opt)
            sc = self._plateau(st, segs[k0]) - start_cost(0, opt)
            if k0 > 0:
                sc += self._edge(_S(path[k0 - 1]), st, segs[k0], segs[k0 - 1])
            prev_sc.append(sc)
        for j in range(1, m):
            k = run[j]
            cur_sc = []
            best_prev = max(prev_sc)
            for oi, opt in enumerate(options):
                st = alt_state(j, opt)
                stay = prev_sc[oi]
                switch = best_prev - start_cost(j, opt)
                cur_sc.append(max(stay, switch) + self._plateau(st, segs[k]))
            prev_sc = cur_sc
        if k1 + 1 < len(segs):
            prev_sc = [sc + self._edge(_S(alt_state(m - 1, opt)), path[k1 + 1], segs[k1 + 1], segs[k1])
                       for sc, opt in zip(prev_sc, options)]
        best = max(prev_sc)
        own = self.devs[d].profile.activation_cost
        return actual - own - best

    def _weights(self, beam: List[_Hyp]) -> np.ndarray:
        sc = np.array([h.score for h in beam]) / self.cfg.temperature
        sc -= sc.max()
        w = np.exp(sc)
        return w / w.sum()

    def _smooth_into(self, on_prob: np.ndarray, beams: List[List[_Hyp]], k: int, j: int) -> None:
        """Confidence at plateau j from the beam at plateau k >= j."""
        w = self._weights(beams[k])
        acc = np.zeros(on_prob.shape[1])
        for weight, h in zip(w, beams[k]):
            hk = h
            for step in range(k, j, -1):
                hk = beams[step - 1][hk.back]
            acc += weight * (np.array(hk.states) != 0)
        on_prob[j] = acc

    def _trace(self, beams: List[List[_Hyp]], k: int, bi: int) -> List[Tuple[int, ...]]:
        out = []
        h = beams[k][bi]
        for step in range(k, -1, -1):
            out.append(h.states)
            if step:
                h = beams[step - 1][h.back]
        return out[::-1]

    def _activities(self, segs: List[Segment], path: List[Tuple[int, ...]],
                    on_prob: np.ndarray) -> List[Activity]:
        acts: List[Activity] = []
        runs: Dict[int, List[int]] = {}
        for d, dev in enumerate(self.devs):
            run: List[int] = []

            def flush() -> None:
                if not run:
                    return
                dur = np.array([segs[i].duration for i in run])
                conf = float(np.sum(on_prob[run, d] * dur) / dur.sum())
                states: Dict[str, float] = {}
                for i in run:
                    name = dev.profile.states[path[i][d] - 1].name
                    states[name] = states.get(name, 0.0) + segs[i].duration
                load = float(np.sum([segs[i].mean_w * segs[i].duration for i in run]) / dur.sum())
                act = Activity(dev, segs[run[0]].start, segs[run[-1]].end, conf, states, load)
                acts.append(act)
                runs[id(act)] = (d, list(run))
                run.clear()

            for k, seg in enumerate(segs):
                if path[k][d] == 0 or seg.gap_before:
                    flush()
                if path[k][d] != 0:
                    run.append(k)
            flush()
        acts.sort(key=lambda a: (a.start, a.device.id))
        self._runs = [runs[id(a)] for a in acts]
        return acts


#: The quantile of plateau levels (by time) taken as the always-on loads' usual
#: level within one recognition window: the lower quartile, not the lowest dip.
BASELINE_USUAL_Q = 0.25
#: The same over a day or more of history.  The always-on loads may draw a
#: little less at night (a laptop's screen dims); this quantile falls between
#: their night and day levels, so neither needs a small device to make it up.
BASELINE_HISTORY_Q = 0.30
#: A window with fewer fine (DC shunt) samples than this share cannot have its
#: AC readings aligned to the shunt's level, so the history's baseline does not
#: apply to it (see segment.align_sources).
BASELINE_MIN_FINE = 0.10


def _baseline(rec: "Recognizer", segs: List[Segment], usual_q: float) -> Tuple[float, float]:
    """The range of power not explained by the listed devices' stated ranges.

    Positive: loads that are not listed, from the lowest level (the 3% quantile
    by time) less the always-on loads and every other device's standby.

    Negative: the always-on loads' stated ranges are often estimates.  When the
    lowest level is below the middle of their sum, the baseline is a correction
    that puts them lower in their stated ranges (never below the bottoms),
    rather than every plateau being predicted too high and a small device's
    cycle being taken for nothing at all.  The correction follows their usual
    level, the ``usual_q`` quantile, not the lowest dip, which would leave a
    gap that another device is then invented to fill.
    """
    means = np.array([s.mean_w for s in segs])
    weights = np.array([s.duration for s in segs])
    order = np.argsort(means)
    cum = np.cumsum(weights[order]) / weights.sum()

    def level(q: float) -> float:
        return float(means[order][min(len(means) - 1, np.searchsorted(cum, q))])

    always = [d for d in range(len(rec.devs)) if rec.always[d]]
    always_mid = sum(rec.mid[d][1] for d in always)
    always_lo = sum(rec.devs[d].profile.states[0].lo for d in always)
    standby = sum(rec.mid[d][0] for d in range(len(rec.devs)) if not rec.always[d])
    b = level(0.03) - always_mid - standby
    if b < 0:
        b = max(always_lo - always_mid, min(0.0, level(usual_q) - always_mid - standby))
    if b >= 0:
        return (max(0.0, b - rec.sigma0), b + rec.sigma0)
    # Symmetric about the correction: clipping the top at 0 would move its
    # middle down, and a small device would be invented to make up the gap.
    return (b - rec.sigma0, b + rec.sigma0)


def estimate_baseline(segs: List[Segment], inventory: Inventory, resolution_w: float,
                      usual_q: float = BASELINE_HISTORY_Q) -> Tuple[float, float]:
    """The baseline over a long history (a day or more), to pass to the
    recognizer of a shorter window as ``inventory.baseline_w``.  A window of a
    few hours cannot tell an always-on load from one that is on for the whole
    window, such as a monitor used all day; the night in a day's history can."""
    return _baseline(Recognizer(inventory, resolution_w), segs, usual_q)


def recognize(segs: List[Segment], inventory: Inventory, resolution_w: float,
              settings: Optional[Settings] = None) -> Result:
    if not segs:
        raise ValueError("no data to analyse")
    settings = settings or Settings()
    unlisted: List[Activity] = []
    if settings.unlisted:
        segs, unlisted = brief_unlisted(segs, inventory)
    res = Recognizer(inventory, resolution_w, settings).run(segs)
    res.unlisted = unlisted
    return res
