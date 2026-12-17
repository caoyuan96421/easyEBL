"""Persistent lithography settings (JSON, no Qt): the exposure field sizes, the named stage
positions, the beam calibrations and the field calibration of each field size.

* **Field sizes** – each a magnification and a nominal WD (editable; three to start with).  There is
  no field size "selected": a schedule has one (its first Column setting), set when it runs.  The
  field size gives the stage Z of the calibration sample: ``Z_cal`` = 1000 × its nominal WD (µm).
* **Stage positions** – named X, Y (µm; no Z: a run keeps the stage at Z_cal).  Two are always
  there (set again, never deleted): the **Calibration sample** and the **Faraday cup**; the user's
  own come after them.
* **Field calibrations** – one per field size, kept across sessions (only its stage ↔ beam
  rotation is used).
* **How to calibrate** – each field size has its own beam calibration and field calibration settings
  (Calibration → Field sizes…).

Stored per user in ``%APPDATA%\\easyEBL\\litho.json`` (Windows) or
``~/.config/easyebl/litho.json``; ``EASYEBL_LITHO_SETTINGS`` overrides the path.  The stage axes
are hardware settings (Hardware → Configure… → Microscope), not stored here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os

from .beamcal import BeamCalConfig, BeamCalibration
from .fieldcal import Condition, FieldCalConfig, FieldCalResult

__all__ = ["SAMPLE_STAGES", "SAMPLE_STAGE_CENTRE_UM", "LithoSettings", "StagePosition", "FieldSize", "DEFAULT_FIELD_SIZES", "default_litho_settings_path",
           "CALIBRATION", "FARADAY", "STAGE_CENTRE", "ROLE_NAMES"]

CALIBRATION = "calibration"
FARADAY = "faraday"
#: the stage's X, Y with the R axis under the beam: the sample stages are drawn around it, R turns
#: the sample about it (Align Rotation)
STAGE_CENTRE = "centre"
ROLE_NAMES = {CALIBRATION: "Calibration sample", FARADAY: "Faraday cup", STAGE_CENTRE: "Stage center"}


def default_litho_settings_path() -> str:
    env = os.environ.get("EASYEBL_LITHO_SETTINGS")
    if env:
        return env
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "easyEBL", "litho.json")
    return os.path.join(os.path.expanduser("~"), ".config", "easyebl", "litho.json")


@dataclass
class FieldSize:
    """An exposure field size: *name* (e.g. "100 µm"), the *magnification*, the nominal WD and the
    SEM's *scan rotation* (whole degrees, −180 … 359 – sent modulo 360; 0: off) – it turns the external X / Y scan too, so it can
    bring the beam's X close to the stage's (the field rotation near zero).  *beamcal_config* /
    *fieldcal_config*: how its beam calibration and its field calibration are measured."""

    name: str
    magnification: int
    wd_mm: float
    rotation_deg: int = 0
    beamcal_config: BeamCalConfig = field(default_factory=BeamCalConfig)
    fieldcal_config: FieldCalConfig = field(default_factory=FieldCalConfig)

    def __post_init__(self):
        self.name = str(self.name).strip()
        if not self.name:
            raise ValueError("a field size needs a name")
        self.magnification = int(self.magnification)
        if self.magnification <= 0:
            raise ValueError("the magnification must be positive")
        self.wd_mm = float(self.wd_mm)
        if not 4.0 <= self.wd_mm <= 60.0:
            raise ValueError(f"the nominal WD must be 4–60 mm (got {self.wd_mm:g})")
        r = float(self.rotation_deg)
        if r != int(r) or not -180 <= r <= 359:
            raise ValueError(f"the scan rotation is whole degrees −180 … 359 (got {self.rotation_deg:g})")
        self.rotation_deg = int(r)

    def describe(self) -> str:
        return (f"{self.name}: ×{self.magnification:g}, WD {self.wd_mm:g} mm"
                + (f", rotation {self.rotation_deg}°" if self.rotation_deg else ""))

    def to_dict(self) -> dict:
        return {"name": self.name, "magnification": self.magnification, "wd_mm": self.wd_mm,
                "rotation_deg": self.rotation_deg,
                "beamcal_config": self.beamcal_config.to_dict(), "fieldcal_config": self.fieldcal_config.to_dict()}

    @classmethod
    def from_dict(cls, d: dict) -> "FieldSize":
        return cls(d["name"], d["magnification"], d["wd_mm"], d.get("rotation_deg", 0),
                   BeamCalConfig.from_dict(d.get("beamcal_config")), FieldCalConfig.from_dict(d.get("fieldcal_config")))


#: the sample stages (mounts) configured at first: {name: diameter (mm)} – all round (the list is
#: edited in Stage → Sample stages… and kept in litho.json)
SAMPLE_STAGES: dict = {"15mm Hitachi mount": 15.0, "40mm Hitachi mount": 40.0, "150mm Wafer mount": 150.0}
#: the Stage center's position (µm) to start with: a mount's centre (and the R axis) is under the beam there
SAMPLE_STAGE_CENTRE_UM: tuple = (60000.0, 25000.0)

#: where the sample is exchanged (µm, deg) to start with
EXCHANGE_POSITION: dict = {"X": 10000.0, "Y": 25000.0, "Z": 27000.0, "T": 0.0, "R": 0.0}


def _exchange(d: dict) -> dict:
    from ..microscope.stage import T_SOFT_LIMITS_DEG

    out = {a: float(d[a]) for a in EXCHANGE_POSITION}
    lo, hi = T_SOFT_LIMITS_DEG
    if (not all(math.isfinite(v) for v in out.values()) or min(out[a] for a in "XYZ") < 0
            or not lo <= out["T"] <= hi):
        raise ValueError(f"not a stage position: {out}")
    return out


def DEFAULT_FIELD_SIZES() -> list:  # noqa: N802 - a fresh list each time
    return [FieldSize("100 µm", 1200, 7.0), FieldSize("250 µm", 500, 11.0), FieldSize("500 µm", 250, 24.0)]


@dataclass
class StagePosition:
    """A named place on the stage: X, Y (SCS µm).  *role* calibration | faraday | centre | "" (a user's)."""

    name: str
    x: float
    y: float
    role: str = ""

    @property
    def fixed(self) -> bool:
        """The calibration sample, the Faraday cup or the Stage center (set again, never deleted or renamed)."""
        return bool(self.role)

    def to_dict(self) -> dict:
        return {"name": self.name, "x": self.x, "y": self.y, "role": self.role}

    @classmethod
    def from_dict(cls, d: dict) -> "StagePosition":
        return cls(str(d["name"]), float(d["x"]), float(d["y"]), str(d.get("role", "")))


_SHARED: dict = {}


def _current_map(d):
    from .currentmap import CurrentMap

    return CurrentMap.from_dict(d)


@dataclass
class LithoSettings:
    stage_positions: list = field(default_factory=list)  # [StagePosition], the three fixed ones first
    #: a schedule step fails when the stage reads back farther than this from its target (µm)
    stage_tolerance_um: float = 1.0
    beamcals: list = field(default_factory=list)  # [BeamCalibration], one per condition (field size, magnification)
    field_sizes: list = field(default_factory=DEFAULT_FIELD_SIZES)  # [FieldSize]
    fieldcals: dict = field(default_factory=dict)  # {field size name: FieldCalResult}
    #: {field size name: CurrentMap} – the relative beam current map (Map beam current), kept for later runs
    current_maps: dict = field(default_factory=dict)
    last_dir: str = ""
    sample_stages: dict = field(default_factory=lambda: dict(SAMPLE_STAGES))  # {name: diameter mm}
    sample_stage: str = "15mm Hitachi mount"  # the mount outlined in the Litho window ("": none)
    #: +1 / −1: the way + R turns the sample in stage X / Y (counter-clockwise: +1) – found and kept by
    #: Align Rotation
    r_direction: int = 1
    #: the beam current read last with the beam in the Faraday cup by Measure beam current (or a Map beam
    #: current's centre): pA and when (seconds since the epoch); None: never – the Beam monitor shows it
    cup_current_pa: float | None = None
    cup_current_time: float | None = None
    #: the calibrated beam delay (Calibration → Beam delay…): {x_us, y_us, detector_us, sample_us, time}, see
    #: :mod:`easyebl.litho.beamdelay`; None: never measured
    beam_delay_measured: dict | None = None
    #: the focus used last on the calibration sample: {wd_mm, z_um} – noted while the stage is near it, and after
    #: a run's focus by hand there; None: never.  A beam calibration starts focused at it
    grid_focus: dict | None = None
    #: the same at the other stage positions a field calibration focuses at (the Faraday cup …):
    #: {position name: {wd_mm, z_um}}, noted by the runs only
    position_focus: dict = field(default_factory=dict)
    #: the Exchange Position button's {axis: µm / deg} (Stage → Exchange position…); not a :class:`StagePosition`:
    #: it has Z, T and R, and is in no list of positions
    exchange_position: dict = field(default_factory=lambda: dict(EXCHANGE_POSITION))
    path: str = field(default="", repr=False, compare=False)

    def __post_init__(self):
        self._ensure_fixed()

    def z_cal(self, name: str | None) -> float | None:
        """Z_cal of field size *name*: 1000 × its nominal WD (µm; None: no such field size)."""
        fs = self.find_field_size(name)
        return None if fs is None else 1000.0 * fs.wd_mm

    @classmethod
    def shared(cls, path: str | None = None) -> "LithoSettings":
        """The one instance of the settings file *path* in this process (the Lithography and the
        Microscope windows share it, so their stage positions and field sizes agree)."""
        key = os.path.normcase(os.path.abspath(path or default_litho_settings_path()))
        s = _SHARED.get(key)
        if s is None:
            s = _SHARED[key] = cls.load(path)
        return s

    # ---------------------------------------------------------------- field sizes
    def find_field_size(self, name: str | None) -> FieldSize | None:
        return next((f for f in self.field_sizes if f.name == name), None)

    def set_field_sizes(self, sizes: list) -> None:
        names = [s.name for s in sizes]
        if len(set(names)) != len(names):
            raise ValueError("two field sizes have the same name")
        self.field_sizes = list(sizes)

    def current_map(self, name: str | None):
        """The beam current map saved for field size *name* (None: none)."""
        return self.current_maps.get(name) if name else None

    def fieldcal(self, name: str | None) -> FieldCalResult | None:
        """The field calibration of field size *name*."""
        return self.fieldcals.get(name) if name else None

    # ---------------------------------------------------------------- positions
    def _ensure_fixed(self) -> None:
        for k, role in enumerate((CALIBRATION, FARADAY, STAGE_CENTRE)):
            i = next((j for j, p in enumerate(self.stage_positions) if p.role == role), -1)
            p = self.stage_positions.pop(i) if i >= 0 else None
            if p is None:
                name = ROLE_NAMES[role]
                j = self.find(name)  # an older file's position of that name becomes the fixed one
                if j >= 0:
                    old = self.stage_positions.pop(j)
                    p = StagePosition(old.name, old.x, old.y, role)
                else:
                    x, y = SAMPLE_STAGE_CENTRE_UM if role == STAGE_CENTRE else (0.0, 0.0)
                    p = StagePosition(name, x, y, role)
            self.stage_positions.insert(k, p)

    def positions(self) -> dict:
        """{name: StagePosition}."""
        return {p.name: p for p in self.stage_positions}

    def role(self, role: str) -> StagePosition:
        return next(p for p in self.stage_positions if p.role == role)

    @property
    def calibration(self) -> StagePosition:
        """The calibration sample."""
        return self.role(CALIBRATION)

    @property
    def faraday(self) -> StagePosition:
        return self.role(FARADAY)

    @property
    def stage_centre(self) -> tuple:
        """(x, y) µm of the Stage center (the R axis under the beam; the sample stages drawn around it)."""
        p = self.role(STAGE_CENTRE)
        return float(p.x), float(p.y)

    def set_cup_current(self, pa: float, when: float | None = None) -> None:
        """The beam current just read in the Faraday cup (pA), now (or at *when*, epoch seconds)."""
        import time

        self.cup_current_pa = float(pa)
        self.cup_current_time = float(time.time() if when is None else when)

    def find(self, name: str) -> int:
        return next((i for i, p in enumerate(self.stage_positions) if p.name == name), -1)

    def custom_name(self) -> str:
        """The next free "Custom<k>" (k = 1, 2, …)."""
        names = {p.name for p in self.stage_positions}
        k = 1
        while f"Custom{k}" in names:
            k += 1
        return f"Custom{k}"

    def add_position(self, name: str, x: float, y: float) -> StagePosition:
        name = name.strip()
        if not name:
            raise ValueError("a stage position needs a name")
        if self.find(name) >= 0:
            raise ValueError(f"a stage position named {name!r} exists already")
        p = StagePosition(name, float(x), float(y))
        self.stage_positions.append(p)
        return p

    def delete_position(self, name: str) -> None:
        i = self.find(name)
        if i < 0:
            raise ValueError(f"no stage position named {name!r}")
        if self.stage_positions[i].fixed:
            raise ValueError(f"{name!r} is always kept (set it again instead)")
        del self.stage_positions[i]
        self.position_focus.pop(name, None)

    def set_position(self, name: str, x: float, y: float) -> StagePosition:
        """Position *name* to (x, y)."""
        i = self.find(name)
        if i < 0:
            raise ValueError(f"no stage position named {name!r}")
        p = self.stage_positions[i]
        p.x, p.y = float(x), float(y)
        return p

    def rename_position(self, name: str, new: str) -> StagePosition:
        """A user's position *name* is called *new* from now on."""
        i = self.find(name)
        if i < 0:
            raise ValueError(f"no stage position named {name!r}")
        p = self.stage_positions[i]
        if p.fixed:
            raise ValueError(f"{name!r} keeps its name")
        new = new.strip()
        if not new:
            raise ValueError("a stage position needs a name")
        if new != name and self.find(new) >= 0:
            raise ValueError(f"a stage position named {new!r} exists already")
        p.name = new
        if name in self.position_focus:
            self.position_focus[new] = self.position_focus.pop(name)
        return p

    def set_exchange_position(self, position: dict) -> None:
        """{axis: µm / deg}, all five axes."""
        self.exchange_position = _exchange(position)

    # ---------------------------------------------------------------- beam calibrations
    def set_beamcal(self, bc: BeamCalibration) -> None:
        """Keep *bc*, replacing the one of the same condition (field size, magnification)."""
        self.beamcals = [b for b in self.beamcals
                         if b.condition is None or not b.condition.matches(bc.condition, preset=False)] + [bc]

    def forget_beamcal(self, condition: Condition) -> bool:
        n = len(self.beamcals)
        self.beamcals = [b for b in self.beamcals if b.condition is None or not b.condition.matches(condition, preset=False)]
        return len(self.beamcals) != n

    # ---------------------------------------------------------------- file
    def to_dict(self) -> dict:
        return {"stage_positions": [p.to_dict() for p in self.stage_positions],
                "stage_tolerance_um": self.stage_tolerance_um,
                "beamcals": [b.to_dict() for b in self.beamcals],
                "field_sizes": [f.to_dict() for f in self.field_sizes],
                "fieldcals": {k: v.to_dict() for k, v in self.fieldcals.items()},
                "current_maps": {k: v.to_dict() for k, v in self.current_maps.items()},
                "last_dir": self.last_dir,
                "sample_stages": dict(self.sample_stages), "sample_stage": self.sample_stage,
                "r_direction": self.r_direction,
                "cup_current_pa": self.cup_current_pa, "cup_current_time": self.cup_current_time,
                "beam_delay_measured": self.beam_delay_measured, "grid_focus": self.grid_focus,
                "position_focus": {k: dict(v) for k, v in self.position_focus.items()},
                "exchange_position": dict(self.exchange_position)}

    @classmethod
    def load(cls, path: str | None = None) -> "LithoSettings":
        path = path or default_litho_settings_path()
        s = cls()
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            d = {}
        for key, fn in (
                ("stage_positions", lambda v: [StagePosition.from_dict(p) for p in v]),
                ("stage_tolerance_um", float),
                ("beamcals", lambda v: [BeamCalibration.from_dict(b, Condition.from_dict) for b in v]),
                ("field_sizes", lambda v: [FieldSize.from_dict(f) for f in v] or DEFAULT_FIELD_SIZES()),
                ("fieldcals", lambda v: {str(k): FieldCalResult.from_dict(c) for k, c in v.items()}),
                ("current_maps", lambda v: {str(k): _current_map(c) for k, c in v.items()}),
                ("last_dir", str),
                ("sample_stages", lambda v: {str(k): float(x) for k, x in v.items() if float(x) > 0}),
                ("sample_stage", str),
                ("r_direction", lambda v: -1 if int(v) < 0 else 1),
                ("cup_current_pa", lambda v: None if v is None else float(v)),
                ("cup_current_time", lambda v: None if v is None else float(v)),
                ("beam_delay_measured", lambda v: None if v is None else {str(k): float(x) for k, x in v.items()}),
                ("grid_focus", lambda v: None if v is None else {k: float(v[k]) for k in ("wd_mm", "z_um")}),
                ("position_focus", lambda v: {str(n): {k: float(g[k]) for k in ("wd_mm", "z_um")} for n, g in v.items()}),
                ("exchange_position", _exchange)):
            if key in d:
                try:
                    setattr(s, key, fn(d[key]))
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass
        old = d.get("fieldcal_config")
        if isinstance(old, dict):  # an older file: one for every field size
            own = {f.get("name") for f in d.get("field_sizes") or [] if isinstance(f, dict) and "fieldcal_config" in f}
            for f in s.field_sizes:
                if f.name not in own:
                    f.fieldcal_config = FieldCalConfig.from_dict(old)
        s._ensure_fixed()
        if s.sample_stage not in s.sample_stages:
            s.sample_stage = ""
        s.path = path
        return s

    def save(self, path: str | None = None) -> str:
        path = path or self.path or default_litho_settings_path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2)
        os.replace(tmp, path)
        self.path = path
        return path
