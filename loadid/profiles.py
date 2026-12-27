"""Device power profiles and the site inventory of devices that may be running."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DEFAULT_PROFILES = Path(__file__).resolve().parent.parent / "data" / "appliance_load_profiles.json"

#: Profiles whose start-up surge can be seen at 1 Hz and is evidence for them.
MOTOR_PROFILES = {"CyclicMotorLoadProfile"}


@dataclass
class StateSpec:
    """One operating state of a device (off is implicit)."""

    name: str
    lo: float
    hi: float
    min_s: float
    max_s: float
    rare: bool = False

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2


@dataclass
class DeviceProfile:
    sumo_class: str
    profile: str
    states: List[StateSpec]
    standby: Tuple[float, float] = (0.0, 0.0)
    surge_ratio: float = 1.0
    activation_cost: float = 2.0
    always_on: bool = False
    sources: List[str] = field(default_factory=list)
    session: Tuple[float, float] = (0.0, 0.0)
    forward_only: bool = False
    #: The start-up surge measured on this particular device (peakPowerRange); when
    #: given, its presence and size are evidence for or against the device starting.
    peak: Optional[Tuple[float, float]] = None

    def session_range(self) -> Tuple[float, float]:
        """Total time out of the off state in one use."""
        if self.session != (0.0, 0.0):
            return self.session
        return (min(s.min_s for s in self.states), sum(s.max_s for s in self.states))


@dataclass
class Device:
    """A device in the site inventory: an instance of a profiled SUMO class."""

    id: str
    profile: DeviceProfile
    label: str = ""

    @property
    def sumo_class(self) -> str:
        return self.profile.sumo_class


@dataclass
class Inventory:
    site: str
    site_class: str
    devices: List[Device]
    baseline_w: Optional[Tuple[float, float]] = None
    dc_shunt: Optional[Dict] = None    # FLEXnet DC shunt settings, see mate3.DCShunt


def load_profiles(path: Path = DEFAULT_PROFILES) -> Dict[str, DeviceProfile]:
    data = json.loads(Path(path).read_text())
    out: Dict[str, DeviceProfile] = {}
    for d in data["devices"]:
        states = [StateSpec(s["name"], float(s["w"][0]), float(s["w"][1]),
                            float(s["s"][0]), float(s["s"][1]), bool(s.get("rare", False)))
                  for s in d["states"]]
        out[d["sumo_class"]] = DeviceProfile(
            sumo_class=d["sumo_class"], profile=d["profile"], states=states,
            standby=tuple(d["standby_w"]) if d.get("standby_w") else (0.0, 0.0),
            surge_ratio=float(d.get("surge_ratio", 1.0)),
            activation_cost=float(d.get("activation_cost", 2.0)),
            always_on=bool(d.get("always_on", False)),
            sources=list(d.get("sources", [])),
            session=tuple(d["session_s"]) if d.get("session_s") else (0.0, 0.0),
            forward_only=bool(d.get("forward_only", False)))
    return out


def load_inventory(path: Path, profiles: Dict[str, DeviceProfile]) -> Inventory:
    return inventory_from_dict(json.loads(Path(path).read_text()), profiles)


def inventory_from_dict(data: Dict, profiles: Dict[str, DeviceProfile]) -> Inventory:
    """Read a site inventory.

    Format::

        {"site": "HomeSystem", "site_class": "SolarBatteryPowerSystem",
         "baseline_w": [20, 60],
         "devices": [
           {"id": "KitchenFridge", "sumo_class": "Refrigerator",
            "states": {"compressor": [120, 160]}},
           {"id": "Router", "sumo_class": "NetworkRouter"}]}

    ``states`` optionally narrows a state's power range to the measured or
    rated power of that particular device, which sharpens recognition a lot.
    ``durations_s`` likewise narrows how long a spell in a state lasts
    (seconds), and ``peak_w`` gives the device's own start-up surge, e.g.
    ``"durations_s": {"compressor": [600, 1200]}, "peak_w": [600, 1000]``.
    ``always_on`` overrides the profile.  ``baseline_w`` is the range of the
    small loads that are not listed; it is estimated from the data if omitted.
    ``dc_shunt`` names the FLEXnet DC shunt that measures the inverter, e.g.
    ``{"shunt": "A", "measures": "inverter"}`` (see :class:`loadid.mate3.DCShunt`).
    """
    devices = []
    for d in data["devices"]:
        cls = d["sumo_class"]
        if cls not in profiles:
            raise ValueError(f"no profile for SUMO class {cls!r} (device {d['id']})")
        base = profiles[cls]
        states = []
        overrides = d.get("states", {})
        spells = d.get("durations_s", {})
        for s in base.states:
            lo, hi = overrides.get(s.name, (s.lo, s.hi))
            mn, mx = spells.get(s.name, (s.min_s, s.max_s))
            states.append(StateSpec(s.name, float(lo), float(hi), float(mn), float(mx), s.rare))
        session = base.session
        if spells and base.session != (0.0, 0.0):
            # A one-state device's use is one spell; its measured spell bounds the use too.
            if len(states) == 1 or all(s.rare for s in states[1:]):
                session = (states[0].min_s, states[0].max_s)
        peak = tuple(float(x) for x in d["peak_w"]) if d.get("peak_w") else None
        prof = DeviceProfile(base.sumo_class, base.profile, states, base.standby,
                             base.surge_ratio, base.activation_cost,
                             bool(d.get("always_on", base.always_on)), base.sources, session,
                             base.forward_only, peak)
        devices.append(Device(d["id"], prof, d.get("label", "")))
    bl = data.get("baseline_w")
    return Inventory(data.get("site", "PowerSystem"),
                     data.get("site_class", "SolarBatteryPowerSystem"),
                     devices, tuple(bl) if bl else None, data.get("dc_shunt"))
