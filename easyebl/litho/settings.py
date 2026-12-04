"""Persistent lithography settings (JSON, no Qt): the exposure field sizes, the named stage
positions, the beam calibrations and the field calibration of each field size.

* **Field sizes** – each a magnification and a nominal WD (editable; three to start with).  The
  Microscope window selects one (:attr:`LithoSettings.field_size`); a schedule runs only at the
  field size selected there.  The field size gives the calibration sample's stage Z: ``Z_cal`` =
  1000 × its nominal WD (µm).
* **Stage positions** – X, Y and ΔZ (µm, relative to Z_cal; positive moves the stage away from
  the gun).  Two are always there (replaced, never deleted): the **Calibration sample** – X, Y,
  ΔZ 0 – and the **Faraday cup**.  The WD in focus on the calibration sample (``WD1``) starts as
  the nominal WD and is set by the first focus by hand of a beam calibration; it is kept for the
  session only (not saved).
* **Field calibrations** – one per field size, kept across sessions (only its stage ↔ beam
  rotation is used).

Stored per user in ``%APPDATA%\\easyEBL\\litho.json`` (Windows) or
``~/.config/easyebl/litho.json``; ``EASYEBL_LITHO_SETTINGS`` overrides the path.  The stage axes
are hardware settings (Hardware → Configure… → Microscope), not stored here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os

from .beamcal import BeamCalibration
from .fieldcal import Condition, FieldCalConfig, FieldCalResult

__all__ = ["SAMPLE_STAGES", "SAMPLE_STAGE_CENTRE_UM", "LithoSettings", "StagePosition", "FieldSize", "DEFAULT_FIELD_SIZES", "default_litho_settings_path",
           "CALIBRATION", "FARADAY", "ROLE_NAMES"]

CALIBRATION = "calibration"
FARADAY = "faraday"
ROLE_NAMES = {CALIBRATION: "Calibration sample", FARADAY: "Faraday cup"}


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
    """An exposure field size: *name* (e.g. "100 µm"), the *magnification* and the nominal WD."""

    name: str
    magnification: int
    wd_mm: float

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

    def describe(self) -> str:
        return f"{self.name}: ×{self.magnification:g}, WD {self.wd_mm:g} mm"

    def to_dict(self) -> dict:
        return {"name": self.name, "magnification": self.magnification, "wd_mm": self.wd_mm}

    @classmethod
    def from_dict(cls, d: dict) -> "FieldSize":
        return cls(d["name"], d["magnification"], d["wd_mm"])


#: the sample stages (mounts) configured at first: {name: diameter (mm)} – all round (the list is
#: edited in Stage → Sample stages… and kept in litho.json)
SAMPLE_STAGES: dict = {"15mm Hitachi mount": 15.0, "40mm Hitachi mount": 40.0, "150mm Wafer mount": 150.0}
#: the stage position (µm) a mount's centre is under the beam at
SAMPLE_STAGE_CENTRE_UM: tuple = (60000.0, 25000.0)


def DEFAULT_FIELD_SIZES() -> list:  # noqa: N802 - a fresh list each time
    return [FieldSize("100 µm", 1200, 7.0), FieldSize("250 µm", 500, 11.0), FieldSize("500 µm", 250, 24.0)]


@dataclass
class StagePosition:
    """A fixed object on the stage: X, Y (SCS µm) and *dz* – its Z relative to the calibration
    sample's (µm, positive away from the gun; None: not recorded).  *role* calibration | faraday |
    "" (a user's position).  The calibration sample also has *z_um* (``Z_cal``) and *wd_mm*
    (``WD1``) of the selected field size – set by the settings, not saved."""

    name: str
    x: float
    y: float
    dz: float | None = None
    note: str = ""
    role: str = ""
    z_um: float | None = field(default=None, compare=False)
    wd_mm: float | None = field(default=None, compare=False)

    def __post_init__(self):
        if self.role == CALIBRATION:
            self.dz = 0.0

    @property
    def fixed(self) -> bool:
        """The calibration sample or the Faraday cup (replaced, never deleted)."""
        return bool(self.role)

    def to_dict(self) -> dict:
        return {"name": self.name, "x": self.x, "y": self.y, "dz": self.dz, "note": self.note, "role": self.role}

    @classmethod
    def from_dict(cls, d: dict) -> "StagePosition":
        def f(k):
            v = d.get(k)
            return None if v is None else float(v)
        # an older file's "h" (= WD − Z) or "z" cannot be converted: ΔZ not recorded
        return cls(str(d["name"]), float(d["x"]), float(d["y"]), f("dz"), str(d.get("note", "")),
                   str(d.get("role", "")))


_SHARED: dict = {}


@dataclass
class LithoSettings:
    stage_positions: list = field(default_factory=list)  # [StagePosition], the two fixed ones first
    #: a schedule step fails when the stage reads back farther than this from its target (µm)
    stage_tolerance_um: float = 0.5
    beamcals: list = field(default_factory=list)  # [BeamCalibration], one per condition (field size, magnification)
    field_sizes: list = field(default_factory=DEFAULT_FIELD_SIZES)  # [FieldSize]
    field_size: str = ""  # the one selected (Microscope window)
    fieldcals: dict = field(default_factory=dict)  # {field size name: FieldCalResult}
    fieldcal_config: FieldCalConfig = field(default_factory=FieldCalConfig)
    last_dir: str = ""
    sample_stages: dict = field(default_factory=lambda: dict(SAMPLE_STAGES))  # {name: diameter mm}
    sample_stage: str = "15mm Hitachi mount"  # the mount outlined in the Litho window ("": none)
    show_stage: bool = True  # Show Stage (toolbar)
    path: str = field(default="", repr=False, compare=False)
    #: {field size: WD1} focused by hand this session (not saved; else the nominal WD)
    wd1_session: dict = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        self._ensure_fixed()
        self._sync_wd1()

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        if name == "field_size" and "stage_positions" in self.__dict__:
            self._sync_wd1()

    def _sync_wd1(self) -> None:
        """The calibration sample's Z_cal and WD1 := the selected field size's (None: none selected)."""
        try:
            cal = self.calibration
        except StopIteration:
            return
        cal.z_um = self.z_cal()
        cal.wd_mm = self.wd1()

    def z_cal(self, name: str | None = None) -> float | None:
        """Z_cal of field size *name* (None: the selected one): 1000 × its nominal WD (µm)."""
        fs = self.find_field_size(self.field_size if name is None else name)
        return None if fs is None else 1000.0 * fs.wd_mm

    def wd1(self, name: str | None = None) -> float | None:
        """WD1 of field size *name* (None: the selected one): focused by hand this session, else its
        nominal WD (None: no such field size)."""
        name = self.field_size if name is None else name
        fs = self.find_field_size(name)
        return None if fs is None else float(self.wd1_session.get(name, fs.wd_mm))

    def wd1_focused(self, name: str | None = None) -> bool:
        """WD1 of field size *name* was focused by hand this session (else: the nominal WD)."""
        return (self.field_size if name is None else name) in self.wd1_session

    @classmethod
    def shared(cls, path: str | None = None) -> "LithoSettings":
        """The one instance of the settings file *path* in this process (the Lithography and the
        Microscope windows share it, so their Stage Positions and field sizes agree)."""
        key = os.path.normcase(os.path.abspath(path or default_litho_settings_path()))
        s = _SHARED.get(key)
        if s is None:
            s = _SHARED[key] = cls.load(path)
        return s

    # ---------------------------------------------------------------- field sizes
    def find_field_size(self, name: str | None) -> FieldSize | None:
        return next((f for f in self.field_sizes if f.name == name), None)

    @property
    def selected_field_size(self) -> FieldSize | None:
        return self.find_field_size(self.field_size)

    def set_field_sizes(self, sizes: list) -> None:
        names = [s.name for s in sizes]
        if len(set(names)) != len(names):
            raise ValueError("two field sizes have the same name")
        self.field_sizes = list(sizes)
        if self.field_size not in names:
            self.field_size = ""
        self._sync_wd1()

    def fieldcal(self, name: str | None = None) -> FieldCalResult | None:
        """The field calibration of field size *name* (None: the selected one)."""
        return self.fieldcals.get(self.field_size if name is None else name)

    # ---------------------------------------------------------------- positions
    def _ensure_fixed(self) -> None:
        for k, role in enumerate((CALIBRATION, FARADAY)):
            i = next((j for j, p in enumerate(self.stage_positions) if p.role == role), -1)
            p = self.stage_positions.pop(i) if i >= 0 else None
            if p is None:
                name = ROLE_NAMES[role]
                j = self.find(name)  # an older file's position of that name becomes the fixed one
                if j >= 0:
                    old = self.stage_positions.pop(j)
                    p = StagePosition(old.name, old.x, old.y, None, old.note, role)
                else:
                    p = StagePosition(name, 0.0, 0.0, None, "", role)
                if role == CALIBRATION:
                    p.dz = 0.0
            self.stage_positions.insert(k, p)

    def positions(self) -> dict:
        """{name: StagePosition}."""
        return {p.name: p for p in self.stage_positions}

    def role(self, role: str) -> StagePosition:
        return next(p for p in self.stage_positions if p.role == role)

    @property
    def calibration(self) -> StagePosition:
        """The calibration sample (``Z_cal``: its *z_um*, ``WD1``: its *wd_mm*)."""
        return self.role(CALIBRATION)

    @property
    def faraday(self) -> StagePosition:
        return self.role(FARADAY)

    def find(self, name: str) -> int:
        return next((i for i, p in enumerate(self.stage_positions) if p.name == name), -1)

    def unique_name(self, base: str = "Position") -> str:
        names = {p.name for p in self.stage_positions}
        if base not in names:
            return base
        k = 2
        while f"{base} {k}" in names:
            k += 1
        return f"{base} {k}"

    def dz_here(self, z_um: float | None) -> float | None:
        """ΔZ of the stage Z *z_um* against the calibration sample (None: either not known)."""
        zc = self.calibration.z_um
        return None if z_um is None or zc is None else float(z_um) - zc

    def z_of(self, p: StagePosition) -> float | None:
        """The stage Z of position *p*: ``Z_cal + ΔZ`` (None: not known)."""
        zc = self.calibration.z_um
        if p.role == CALIBRATION:
            return zc
        return None if zc is None or p.dz is None else zc + p.dz

    def add_position(self, name: str, x: float, y: float, dz: float | None = None, note: str = "") -> StagePosition:
        if not name.strip():
            raise ValueError("a stage position needs a name")
        if self.find(name) >= 0:
            raise ValueError(f"a stage position named {name!r} exists already")
        p = StagePosition(name.strip(), float(x), float(y), None if dz is None else float(dz), note)
        self.stage_positions.append(p)
        return p

    def delete_position(self, name: str) -> None:
        i = self.find(name)
        if i < 0:
            raise ValueError(f"no stage position named {name!r}")
        if self.stage_positions[i].fixed:
            raise ValueError(f"{name!r} is always kept (replace it instead)")
        del self.stage_positions[i]

    def replace_position(self, name: str, x: float, y: float, z_um: float | None) -> StagePosition:
        """Position *name* to the stage at (x, y, z_um).  The calibration sample: X, Y only (its Z is
        Z_cal, from the field size); another position: ΔZ from Z_cal."""
        i = self.find(name)
        if i < 0:
            raise ValueError(f"no stage position named {name!r}")
        p = self.stage_positions[i]
        p.x, p.y = float(x), float(y)
        if p.role != CALIBRATION:
            p.dz = self.dz_here(z_um)
        return p

    def record_wd(self, wd_mm: float, field_size: str | None = None) -> StagePosition:
        """WD1 of field size *field_size* (None: the selected one): the WD focused by hand on the
        calibration sample – for this session (not saved)."""
        name = self.field_size if field_size is None else field_size
        self.wd1_session[name] = round(float(wd_mm), 4)
        self._sync_wd1()
        return self.calibration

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
                "field_size": self.field_size,
                "fieldcals": {k: v.to_dict() for k, v in self.fieldcals.items()},
                "fieldcal_config": self.fieldcal_config.to_dict(),
                "last_dir": self.last_dir,
                "sample_stages": dict(self.sample_stages), "sample_stage": self.sample_stage,
                "show_stage": self.show_stage}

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
                ("field_size", str),
                ("fieldcals", lambda v: {str(k): FieldCalResult.from_dict(c) for k, c in v.items()}),
                ("fieldcal_config", FieldCalConfig.from_dict),
                ("last_dir", str),
                ("sample_stages", lambda v: {str(k): float(x) for k, x in v.items() if float(x) > 0}),
                ("sample_stage", str),
                ("show_stage", bool)):
            if key in d:
                try:  # as stored: the sync to the selected field size comes after the migration below
                    object.__setattr__(s, key, fn(d[key]))
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass
        s._ensure_fixed()
        if s.sample_stage not in s.sample_stages:
            s.sample_stage = ""
        if s.field_size and s.find_field_size(s.field_size) is None:
            s.field_size = ""
        s._sync_wd1()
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
