"""The exposure schedule (no Qt): Field settings, each with its chips and their Exposures.

* **Field setting** – a field size (a magnification and a nominal WD,
  :class:`~easyebl.litho.settings.FieldSize`; the run sets the magnification and the stage Z
  ``Z_cal`` = 1000 × the nominal WD; the WD only when more than 2 mm from the nominal) and four
  steps, each of which can be skipped: **Beam setting** (a beam preset of the microscope module),
  **Beam calibration** (the grid image on the calibration sample, :mod:`easyebl.litho.beamcal`),
  **Field calibration** (the stage ↔ beam rotation, :mod:`easyebl.litho.fieldcal`) and **Measure beam
  current** (the Faraday cup; skipped: a typed current).
* **Focus** – the stage Z stays at ``Z_cal``; the focus (WD) does the rest: one WD on a chip, or a
  plane through WDs at ≥ 3 points (:mod:`easyebl.litho.height`), recorded with the stage at ``Z_cal``.
* **Chip** – a sample with its own chip coordinates (CCS, :mod:`easyebl.litho.coords`) in a Field
  setting: a name (unique in the schedule), the stage position of the CCS origin (nominal, through
  the stage axes), its height and its Exposures.  A Global Align measures where the chip really is
  (CCS → SCS, affine); that holds for every later Exposure on the chip.
* **Exposure** (``exposure``) – a whole GDS file on its chip.  Its origin is the CCS origin + an
  offset (no rotation).  Each cell of the top level is one *field*: its centre (the cell's
  bounding-box centre, or its origin) is the field centre, its coordinates relative to that are
  FCS.  Markers are CCS points (= GDS top-level coordinates + offset):

  - Global Align (2–4 markers) – all inside the field of view of one field, which is written
    first; measured twice (1 → 2 → 1 → 2), the passes must agree within the alignment tolerance;
    it measures the chip's CCS → SCS map;
  - Local markers – each assigned to the field whose field of view holds it (nearest centre),
    at most one per field: a shift for that field only.

  An Exposure without a GDS file aligns only (one field at the Global Align markers).

The runner and the planner walk :attr:`Schedule.operations`: per Field setting its four steps,
then its chips' Exposures.  Saved as JSON (``format: easyebl-schedule``, version 7 only).
:func:`plan` walks a schedule without hardware: fields, stage targets, maps and warnings per step.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import os
import re
import threading
import weakref
from typing import ClassVar

import numpy as np

from ..core.transforms import AffineTransform
from ..microscope.s3000.commands import ALLOWED_MAGNIFICATIONS
from . import dose as dosemod
from .coords import S3000_AXES, ChipTransform, FieldMap, StageAxes, check_field, stage_rotation
from .gds import GdsFile, dose_summary, dose_warnings, load_library, pattern_from_file
from .geometry import Dot, Pattern, Polyline, Shapes, as_shapes, clip_pattern, rectangle
from .height import ChipHeight

__all__ = ["Operation", "ColumnSetting", "BeamCalibrationStep", "FieldCalibrationStep", "BeamCurrentStep", "BEAMCAL_MODES", "FIELDCAL_MODES", "CURRENT_MODES", "Exposure", "Chip", "PatternSpec", "PatternLibrary",
           "FieldDef", "MarkerAssignment", "exposure_fields", "assign_markers", "FIELD0_NAME", "FIELD_PLACEMENTS", "field_name_order", "ScheduleSettings", "Schedule",
           "StepPlan", "FieldPlan", "plan", "OP_TYPES", "SCHEDULE_FORMAT", "ScheduleError", "dummy_pattern",
           "KEEP_AS_IS", "position_problem", "dose_readout", "exposure_points", "format_duration",
           "exposure_dose_factors", "written_dose_factors", "written_counts", "written_point", "step_problem", "field_pattern",
           "clip_to_field", "MAGNIFICATIONS", "nearest_magnification", "op_from_dict", "find_beamcal",
           "FIXED_STEPS", "FieldSetting", "DEFAULT_FIELD_SIZE", "field_size_of", "calibration_problem", "beam_current_for",
           "faraday_problem"]

SCHEDULE_FORMAT = "easyebl-schedule"
SCHEDULE_VERSION = 7
KEEP_AS_IS = ""  # the column setting's preset: keep the beam as it is
#: the magnifications the S-3000 accepts (manual section 8)
MAGNIFICATIONS: tuple = ALLOWED_MAGNIFICATIONS


def nearest_magnification(mag: float) -> int:
    """The permitted magnification closest to *mag* (on a log scale)."""
    return min(MAGNIFICATIONS, key=lambda m: abs(np.log(m / float(mag))))


class ScheduleError(ValueError):
    pass


def _xy(v) -> tuple:
    a = tuple(float(x) for x in v)
    if len(a) != 2:
        raise ScheduleError("a point is (x, y)")
    return a


# ====================================================================== patterns
def dummy_pattern(size_um: float = 20.0) -> Pattern:
    """Test pattern centred on (0, 0): a cross of lines, four squares, a dot in the middle."""
    s = float(size_um)
    h, q = s / 2.0, s / 10.0
    els = [Polyline(np.array([[-h, 0.0], [h, 0.0]])), Polyline(np.array([[0.0, -h], [0.0, h]])), Dot(0.0, 0.0)]
    for sx in (-1, 1):
        for sy in (-1, 1):
            cx, cy = sx * s / 3.0, sy * s / 3.0
            els.append(rectangle(cx - q, cy - q, cx + q, cy + q))
    return Pattern(els, name=f"dummy {s:g} µm")


def _layers_from(v):
    if v is None:
        return None
    return [tuple(x) if isinstance(x, list) else x for x in v]


@dataclass
class PatternSpec:
    """A pattern to load: ``"gds"`` – *cell* of GDS file *path*, flattened, *layers* kept (None: all),
    doses from the datatypes (:mod:`~easyebl.litho.gds`), then *placement* (cell → wanted coordinates); ``"dummy"`` –
    :func:`dummy_pattern` of *size_um*; ``"none"`` – nothing.  *copies*: ((dx, dy, dose factor), …) –
    the pattern repeated at those shifts, each copy's dose factors × its factor (empty: as it is)."""

    kind: str = "dummy"
    path: str = ""
    cell: str = ""
    layers: list | None = None
    placement: AffineTransform = field(default_factory=AffineTransform.identity)
    size_um: float = 20.0
    copies: tuple = ()

    def __post_init__(self):
        if self.kind not in ("gds", "dummy", "none"):
            raise ScheduleError("pattern kind must be 'gds', 'dummy' or 'none'")


class PatternLibrary:
    """Loads :class:`PatternSpec` patterns, reading each GDS file once (held packed: a
    :class:`~easyebl.litho.gds.GdsFile`).  The patterns it hands out are packed and share their arrays
    with its cache – not to be changed in place."""

    #: the placed copies kept (a field's pattern in FCS) hold at most this many points in all
    PLACED_POINTS = 60_000_000

    def __init__(self):
        self._libs: dict = {}
        self._cells: dict = {}
        self._fields: dict = {}
        self._placed: dict = {}  # a cell's pattern through a placement (a field of a large GDS: kept)
        self.generation = 0  # counts forget / clear: patterns kept elsewhere from before are stale
        self._lock = threading.RLock()  # the reading thread and the GUI's
        self._reading: dict = {}  # path key -> Event: being read

    def library(self, path: str) -> GdsFile:
        """GDS *path* read (once: a second thread asking while it is read waits for it; the lock is not
        held while reading – a large file takes seconds)."""
        key = os.path.normcase(os.path.abspath(path))
        with self._lock:
            hit = self._libs.get(key)
            if hit is not None:
                return hit
            ev = self._reading.get(key)
            mine = ev is None
            if mine:
                ev = self._reading[key] = threading.Event()
        if not mine:
            ev.wait()
            with self._lock:
                hit = self._libs.get(key)
            if hit is None:
                raise ScheduleError(f"GDS file could not be read: {path}")
            return hit
        try:
            if not os.path.exists(path):
                raise ScheduleError(f"GDS file not found: {path}")
            gf = load_library(path)
            with self._lock:
                self._libs[key] = gf
            return gf
        finally:
            with self._lock:
                self._reading.pop(key, None)
            ev.set()

    def is_loaded(self, path: str) -> bool:
        """GDS *path* is read already (:meth:`library` returns at once)."""
        with self._lock:
            return os.path.normcase(os.path.abspath(path)) in self._libs

    def cells(self, path: str) -> list:
        gf = self.library(path)
        return gf.tops + [c for c in gf.names if c not in gf.tops]

    def encoded(self, path: str) -> frozenset:
        """The layers of GDS *path* whose datatype is the dose (:func:`~easyebl.litho.gds.encoded_layers`)."""
        return self.library(path).encoded

    def dose_summary(self, path: str, layers=None) -> dict:
        """:func:`~easyebl.litho.gds.dose_summary` of GDS *path* (its layers kept by *layers*)."""
        return dose_summary(self.library(path), layers)

    def top_cells(self, path: str) -> list:
        return list(self.library(path).tops)

    def get(self, spec: PatternSpec) -> Pattern:
        pat = self._get(spec)
        if not spec.copies:
            return pat
        s = pat.packed()
        parts = []
        for dx, dy, f in spec.copies:
            c = s.transformed(AffineTransform.translation(float(dx), float(dy))) if dx or dy else s
            parts.append(c.with_dose(c.dose * f) if f != 1.0 else c)
        return Pattern(Shapes.concat(parts), pat.name, pat.source)

    def _cell(self, spec: PatternSpec) -> tuple:
        """(cache key, the cell's pattern, untransformed) of a GDS *spec*."""
        if not spec.path or not spec.cell:
            raise ScheduleError("no GDS file / cell chosen")
        key = (os.path.normcase(os.path.abspath(spec.path)), spec.cell,
               None if spec.layers is None else tuple(spec.layers))
        with self._lock:
            pat = self._cells.get(key)
        if pat is None:
            gf = self.library(spec.path)
            if spec.cell not in gf.cells:
                raise ScheduleError(f"cell {spec.cell!r} not in {os.path.basename(spec.path)}")
            pat = pattern_from_file(gf, spec.cell, spec.layers)
            pat.source = spec.path
            with self._lock:
                pat = self._cells.setdefault(key, pat)
        return key, pat

    def _get(self, spec: PatternSpec) -> Pattern:
        if spec.kind == "none":
            return Pattern([])
        if spec.kind == "dummy":
            return dummy_pattern(spec.size_um)
        key, pat = self._cell(spec)
        if not spec.placement.is_identity():
            pk = key + (tuple(np.round(np.asarray(spec.placement.matrix, float).ravel(), 12)),)
            with self._lock:
                placed = self._placed.get(pk)
            if placed is None:
                placed = pat.transformed(spec.placement)
                with self._lock:
                    held = sum(len(p.packed().xy) for p in self._placed.values())
                    if len(self._placed) > 2048 or held + len(placed.packed().xy) > self.PLACED_POINTS:
                        self._placed.clear()
                    self._placed[pk] = placed
            pat = placed
        els = pat.elements
        return Pattern(els if isinstance(els, Shapes) else list(els), pat.name, pat.source)

    def extent(self, spec: PatternSpec) -> tuple:
        """(how many elements, bbox) of a GDS *spec*'s pattern – its placement applied, nothing kept."""
        key, pat = self._cell(spec)
        s = pat.packed()
        if not len(s):
            return 0, None
        t = spec.placement
        if t.is_identity():
            return len(s), s.bbox
        lo, hi = np.full(2, np.inf), np.full(2, -np.inf)
        for a in range(0, len(s.xy), 2_000_000):  # a chunk at a time: no copy of it all
            p = np.atleast_2d(t.apply(s.xy[a:a + 2_000_000]))
            lo, hi = np.minimum(lo, p.min(0)), np.maximum(hi, p.max(0))
        return len(s), (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]))

    def cell_bbox(self, path: str, cell: str) -> tuple:
        """The bounding box of *cell* in its own coordinates, every layer of it."""
        key = (os.path.normcase(os.path.abspath(path)), "bbox", cell)
        return self.cached_fields(key, lambda: self.library(path).flat(cell).bbox)

    def cached_fields(self, key, make):
        with self._lock:
            hit = self._fields.get(key)
        if hit is None:
            hit = make()
            with self._lock:
                self._fields[key] = hit
        return hit

    def forget(self, path: str) -> None:
        """Drop everything cached from the GDS file *path*: the next use reads it again from disk."""
        key = os.path.normcase(os.path.abspath(path))
        with self._lock:
            self._libs.pop(key, None)
            self.generation += 1
            for d in (self._cells, self._fields, self._placed):
                for k in [k for k in d if k[0] == key]:
                    del d[k]

    def clear(self) -> None:
        with self._lock:
            self.generation += 1
            self._libs.clear()
            self._cells.clear()
            self._fields.clear()
            self._placed.clear()


# ====================================================================== chips
@dataclass
class Chip:
    """A sample with its own CCS: *origin* is the nominal stage position of the CCS origin;
    *rotation_mrad*, *scale* and *shear_mrad* its nominal rotation / uniform scale / shear on the
    stage beyond the stage axes (typed for a first alignment by eye; a Global Align measures the
    real map); *height* the WD in focus on it at ``Z_cal`` (:class:`~easyebl.litho.height.ChipHeight`,
    map points in CCS)."""

    name: str = "Chip 1"
    origin: tuple = (0.0, 0.0)
    height: ChipHeight = field(default_factory=ChipHeight)
    rotation_mrad: float = 0.0
    scale: float = 1.0
    shear_mrad: float = 0.0
    exposures: list = field(default_factory=list)  # [Exposure], written in this order

    def __post_init__(self):
        self.origin = _xy(self.origin)
        if isinstance(self.height, dict):
            self.height = ChipHeight.from_dict(self.height)
        for e in self.exposures:
            e.chip = self.name
        self.rotation_mrad, self.scale, self.shear_mrad = (float(self.rotation_mrad), float(self.scale),
                                                           float(self.shear_mrad))
        if not self.scale > 0:
            raise ScheduleError("a chip's scale must be positive")

    def correction(self) -> np.ndarray:
        """The typed rotation · shear · scale (the map beyond the stage axes, ``A·M``)."""
        return AffineTransform.from_params(rotation_rad=self.rotation_mrad * 1e-3, sx=self.scale, sy=self.scale,
                                           shear=self.shear_mrad * 1e-3).linear.copy()

    def nominal(self, axes: StageAxes) -> ChipTransform:
        """CCS → SCS from the origin and the typed rotation / scale / shear."""
        return ChipTransform(self.correction() @ np.linalg.inv(axes.matrix), np.asarray(self.origin, float))

    def wd_at(self, ccs) -> float | None:
        """The WD (mm) in focus at CCS *ccs* with the stage at Z_cal (None: not set / not usable)."""
        return self.height.wd_at(ccs)

    def to_dict(self, base_dir: str | None = None) -> dict:
        return {"name": self.name, "origin": list(self.origin), "height": self.height.to_dict(),
                "rotation_mrad": self.rotation_mrad, "scale": self.scale, "shear_mrad": self.shear_mrad,
                "exposures": [e.to_dict(base_dir) for e in self.exposures]}

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | None = None) -> "Chip":
        return cls(str(d.get("name", "Chip 1")), d.get("origin", (0.0, 0.0)),
                   ChipHeight.from_dict(d.get("height")), float(d.get("rotation_mrad", 0.0)),
                   float(d.get("scale", 1.0)), float(d.get("shear_mrad", 0.0)),
                   [op_from_dict(e, base_dir) for e in d.get("exposures", [])])


# ====================================================================== operations
@dataclass
class Operation:
    TYPE: ClassVar[str] = ""
    TITLE: ClassVar[str] = ""
    label: str = ""
    enabled: bool = True

    def summary(self) -> str:
        return ""

    def title(self) -> str:
        s = self.summary()
        return f"{self.TITLE}: {s}" if s else self.TITLE

    def to_dict(self, base_dir: str | None = None) -> dict:
        d = {"type": self.TYPE}
        for f in fields(self):
            v = getattr(self, f.name)
            d[f.name] = list(v) if isinstance(v, tuple) else v
        return d

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | None = None) -> "Operation":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


#: the field size a new Field setting starts with
DEFAULT_FIELD_SIZE = "500 µm"


@dataclass
class ColumnSetting(Operation):
    """A Field setting's first step: the field size (the magnification, the stage Z ``Z_cal``) and –
    *set_beam* – the beam preset."""

    TYPE: ClassVar[str] = "column"
    TITLE: ClassVar[str] = "Field setting"
    preset: str = KEEP_AS_IS  # beam preset name; "" keeps the beam as it is
    field_size: str = DEFAULT_FIELD_SIZE  # FieldSize name
    set_beam: bool = True  # Beam setting on: the preset recalled (off: the beam kept as it is)

    def beam(self) -> str:
        """The preset recalled ("" : the beam kept as it is)."""
        return self.preset if self.set_beam else KEEP_AS_IS

    def summary(self) -> str:
        return f"{self.field_size or '?'}, beam {repr(self.beam()) if self.beam() else 'kept as is'}"


def field_size_of(name: str, field_sizes=None):
    """The :class:`~easyebl.litho.settings.FieldSize` named *name* in *field_sizes* (None: the
    defaults), or None."""
    if field_sizes is None:
        from .settings import DEFAULT_FIELD_SIZES
        field_sizes = DEFAULT_FIELD_SIZES()
    return next((f for f in field_sizes if f.name == name), None)


#: the Beam calibration step's modes: mode → label
BEAMCAL_MODES = {
    "off": "Off (identity)",
    "measure": "Measure",
    "stored": "Use stored",
}


@dataclass
class BeamCalibrationStep(Operation):
    """Beam calibration (*mode*: :data:`BEAMCAL_MODES`): ``measure`` – one image of the calibration
    grid on the calibration sample (at Z_cal, focused by hand), fitted (:mod:`easyebl.litho.beamcal`;
    failed: the user may fall back to ``off``); ``stored`` – the calibration stored for the field size
    (none stored: the run does not start); ``off`` – the identity (the nominal beam: scale 1, no shear,
    no distortion).  Valid for the field size (at any WD).  How it is measured is the field size's
    (:attr:`~easyebl.litho.settings.FieldSize.beamcal_config`), but for *auto_focus* (auto focus and stigmation,
    or by hand), which is the schedule's.  Of an older schedule's ``config`` only that is taken."""

    TYPE: ClassVar[str] = "beam_calibration"
    TITLE: ClassVar[str] = "Beam calibration"
    mode: str = "measure"
    auto_focus: bool = True

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | None = None) -> "Operation":
        old = d.get("config")
        if "auto_focus" not in d and isinstance(old, dict) and "auto_focus" in old:
            d = dict(d, auto_focus=bool(old["auto_focus"]))
        return super().from_dict(d, base_dir)

    def __post_init__(self):
        if self.mode not in BEAMCAL_MODES:
            raise ScheduleError(f"beam calibration mode must be one of {', '.join(BEAMCAL_MODES)} (not {self.mode!r})")

    def summary(self) -> str:
        return {"off": "off: the identity", "measure": "measured on the calibration sample",
                "stored": "the stored one of the field size"}[self.mode]


#: the Field calibration step's modes: mode → label
FIELDCAL_MODES = {
    "off": "Off (no rotation)",
    "measure": "Measure",
    "stored": "Use stored",
}


@dataclass
class FieldCalibrationStep(Operation):
    """Field calibration, the stage ↔ beam rotation (*mode*: :data:`FIELDCAL_MODES`): ``measure`` – images at
    known stage shifts at the stage position of the field size's settings
    (:attr:`~easyebl.litho.settings.FieldSize.fieldcal_config`), focused there at the chips' WD as the beam
    calibration is (*auto_focus*: the schedule's own), through the beam calibration in force; ``stored`` – the one
    kept for the field size; ``off`` – no rotation (the stage mirror only), this run only.  Schedules saved before
    this step existed use the stored one, and so does a step made without a mode."""

    TYPE: ClassVar[str] = "field_calibration"
    TITLE: ClassVar[str] = "Field calibration"
    mode: str = "stored"
    auto_focus: bool = True

    def __post_init__(self):
        if self.mode not in FIELDCAL_MODES:
            raise ScheduleError(f"field calibration mode must be one of {', '.join(FIELDCAL_MODES)} (not {self.mode!r})")

    def summary(self) -> str:
        return {"off": "off: no rotation", "measure": "measured at its stage position",
                "stored": "the stored one of the field size"}[self.mode]


#: the Beam current step's modes: mode → label
CURRENT_MODES = {
    "typed": "Use typed value",
    "centre": "Measure at centre",
    "map": "Measure beam current map",
    "saved_map": "Use saved map and measure at centre",
}


@dataclass
class BeamCurrentStep(Operation):
    """The beam current the following Exposures calculate their dwell from (*mode*:
    :data:`CURRENT_MODES`): ``typed`` – *current_pa*; ``centre`` – measured: the stage to the
    Faraday cup's X / Y (Z is not moved: slightly out of focus is fine), one image to find the cup's
    centre, the beam parked there, the picoammeter read; ``map`` – measured at the centre, then mapped
    across the field (saved for the field size); ``saved_map`` – measured at the centre, the map saved
    for the field size correcting the dwell (none saved: the run does not start).  A measurement that
    fails may fall back (the user's choice): the map to the centre's current, the centre to the typed
    one.  *current_pa* is always typed: the reference the Exposures are planned with until the step
    has measured one.  A Field setting (another field size and beam) forgets the current in force."""

    TYPE: ClassVar[str] = "beam_current"
    TITLE: ClassVar[str] = "Beam current"
    mode: str = "centre"
    current_pa: float = 100.0  # the typed (reference) beam current, pA; 0: not set
    view_um: float | None = None  # width of the image the cup is found in (None: the full field)
    pixels: int = 256
    settle_s: float = 0.5  # beam parked in the cup before reading
    samples: int = 5  # readings averaged
    #: ``map``: the cup moved by the stage to an nx × ny grid of the field (the outer points *map_extent*
    #: of the field apart), a full-field image of *map_pixels* finds it at each (else a click), the
    #: current read there; the following Exposures' dwell is corrected by the map
    map_n: tuple = (4, 4)
    map_extent: float = 0.8
    map_pixels: int = 512

    def __post_init__(self):
        if self.mode not in CURRENT_MODES:
            raise ScheduleError(f"beam current mode must be one of {', '.join(CURRENT_MODES)} (not {self.mode!r})")
        if self.view_um is not None and not float(self.view_um) > 0:
            self.view_um = None
        self.map_n = (int(self.map_n[0]), int(self.map_n[1]))
        self.map_extent, self.map_pixels = float(self.map_extent), int(self.map_pixels)
        if min(self.map_n) < 2 or not 0 < self.map_extent <= 1 or self.map_pixels < 16:
            raise ScheduleError("the beam current map needs at least 2 × 2 points, an extent of 0–100 % of the field "
                                "and ≥ 16 pixels")
        self.current_pa = float(self.current_pa or 0.0)
        if self.current_pa < 0:
            raise ScheduleError("the beam current cannot be negative")
        if int(self.pixels) < 16 or int(self.samples) < 1 or self.settle_s < 0:
            raise ScheduleError("the beam current step needs a positive view, ≥ 16 pixels and ≥ 1 reading")
        self.pixels, self.samples = int(self.pixels), int(self.samples)

    @property
    def active(self) -> bool:
        """The current is measured (in the Faraday cup)."""
        return self.mode != "typed"

    @property
    def maps(self) -> bool:
        """A map corrects the dwell: measured (``map``) or saved (``saved_map``)."""
        return self.mode in ("map", "saved_map")

    def summary(self) -> str:
        if self.mode == "typed":
            return f"typed: {self.current_pa:g} pA" if self.current_pa else "typed: no current set"
        return ({"centre": "in the Faraday cup", "map": f"in the Faraday cup, mapped {self.map_n[0]}×{self.map_n[1]}",
                 "saved_map": "in the Faraday cup, the saved current map"}[self.mode]
                + (f" (reference {self.current_pa:g} pA)" if self.current_pa else ""))


#: where a field lies on its cell (Exposure.field_placement) -> the editor's text
FIELD_PLACEMENTS = {
    "lower_left": "Cell center, all layers (BEAMER export)",
    "centre": "Cell origin as center",
    "bbox": "Bounding-box center as center",
}


@dataclass
class Exposure(Operation):
    TYPE: ClassVar[str] = "exposure"
    TITLE: ClassVar[str] = "Exposure"
    chip: str = ""  # Chip.name
    path: str = ""  # GDS file ("": alignment only); relative paths: relative to the schedule file
    top: str = ""  # the top cell placing the fields ("": the only top-level cell)
    layers: list | None = None  # [(layer, datatype)] or [layer]; None: all  (the dose: the datatype, per layer)
    offset: tuple = (0.0, 0.0)  # GDS origin in CCS
    #: the field on its cell (FIELD_PLACEMENTS): centred on the bounding box of the whole cell ("lower_left",
    #: the name in saved schedules: where the cell is placed + its lower left corner + half its size, whatever
    #: layers are written), on the cell's origin, or on the bounding box of the layers written ("bbox")
    field_placement: str = "lower_left"
    dose_uC_cm2: float = 300.0  # area dose (× the GDS dose factor); dwell = dose · step² / beam current
    step_nm: float = 20.0  # point spacing (area fill and lines)
    order: str = "serpentine"  # the shapes' writing order in each field (writer.ORDERS)
    global_align: bool = False
    global_markers: list = field(default_factory=list)  # 2–4 CCS points, inside one field
    local_align: bool = False
    local_markers: list = field(default_factory=list)  # CCS points, at most one per field
    view_um: float = 10.0  # width of the zoomed SEM scan around a predicted marker
    align_tolerance_um: float = 0.5  # the two Global Align passes must agree within this (µm)
    #: Array: the pattern repeated nx × ny times, copy (i, j) shifted by (i·dx, j·dy) – copy (0, 0)
    #: where the GDS puts it, or the array centred there – at dose factor 1 + (j·nx + i)·Δ (× the
    #: GDS's).  *array_same_field*: the copies in the field of the original, cut at the field's edge;
    #: else every copy is a field of its own
    array: bool = False
    array_n: tuple = (2, 2)
    array_pitch: tuple = (10.0, 10.0)  # µm
    array_dose_step: float = 0.1  # Δ, the dose factor increment from one copy to the next
    array_same_field: bool = True
    array_centered: bool = False

    def __post_init__(self):
        self.array_n = (int(self.array_n[0]), int(self.array_n[1]))
        self.array_pitch = _xy(self.array_pitch)
        self.array_dose_step = float(self.array_dose_step)
        if min(self.array_n) < 1:
            raise ScheduleError("an array needs at least 1 × 1 copies")
        if self.array and min(self.array_dose_factors()) < 0:
            raise ScheduleError("the array's dose factors would go below 0")
        self.offset = _xy(self.offset)
        self.global_markers = [_xy(m) for m in self.global_markers]
        self.local_markers = [_xy(m) for m in self.local_markers]
        self.layers = _layers_from(self.layers)
        if self.field_placement not in FIELD_PLACEMENTS:
            raise ScheduleError(f"the field placement must be one of {', '.join(FIELD_PLACEMENTS)}")
        from .writer import order_mode

        try:
            self.order = order_mode(str(self.order))
        except ValueError as e:
            raise ScheduleError(str(e)) from e
        if not self.dose_uC_cm2 > 0 or not self.step_nm > 0:
            raise ScheduleError("dose and step must be positive")
        if not self.align_tolerance_um > 0:
            raise ScheduleError("the alignment tolerance must be positive")

    @property
    def alignment_only(self) -> bool:
        return not self.path

    def array_copies(self) -> list:
        """[(i, j, dx, dy, dose factor)] of the array's copies, X fastest ([(0, 0, 0, 0, 1)]: no array)."""
        if not self.array:
            return [(0, 0, 0.0, 0.0, 1.0)]
        nx, ny = self.array_n
        px, py = self.array_pitch
        ox, oy = ((-(nx - 1) * px / 2.0, -(ny - 1) * py / 2.0) if self.array_centered else (0.0, 0.0))
        return [(i, j, ox + i * px, oy + j * py, 1.0 + (j * nx + i) * self.array_dose_step)
                for j in range(ny) for i in range(nx)]

    def array_dose_factors(self) -> tuple:
        """(lowest, highest) dose factor of the array's copies ((1, 1): no array)."""
        if not self.array:
            return (1.0, 1.0)
        n = self.array_n[0] * self.array_n[1]
        a, b = 1.0, 1.0 + (n - 1) * self.array_dose_step
        return (min(a, b), max(a, b))

    def summary(self) -> str:
        al = []
        if self.global_align:
            al.append(f"global {len(self.global_markers)}")
        if self.local_align:
            al.append(f"local {len(self.local_markers)}")
        what = self.label or (os.path.basename(self.path) if self.path else "alignment only")
        arr = ""
        if self.array and not self.alignment_only:
            arr = f", array {self.array_n[0]}×{self.array_n[1]}" + ("" if self.array_same_field else " fields")
        return (what + (f" [{', '.join(al)}]" if al else "") + arr
                + ("" if self.alignment_only else f", {self.dose_uC_cm2:g} µC/cm²"))

    def to_dict(self, base_dir: str | None = None) -> dict:
        d = super().to_dict(base_dir)
        path = self.path
        if base_dir and path and os.path.isabs(path):
            try:
                path = os.path.relpath(path, base_dir)
            except ValueError:  # another drive
                pass
        d["path"] = path.replace("\\", "/")
        d["layers"] = [list(x) if isinstance(x, (tuple, list)) else x for x in self.layers] \
            if self.layers is not None else None
        d["global_markers"] = [list(m) for m in self.global_markers]
        d["local_markers"] = [list(m) for m in self.local_markers]
        d["array_n"], d["array_pitch"] = list(self.array_n), list(self.array_pitch)
        return d

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | None = None) -> "Exposure":
        d = dict(d)
        path = d.get("path", "")
        if base_dir and path and not os.path.isabs(path):
            d["path"] = os.path.normpath(os.path.join(base_dir, path))
        if "field_placement" not in d:  # saved before: the checkbox "field centre = the cell's origin"
            d["field_placement"] = "centre" if d.get("cell_origin") else "bbox"
        d.pop("cell_origin", None)
        return super().from_dict(d, base_dir)


OP_TYPES: dict = {c.TYPE: c for c in (ColumnSetting, BeamCalibrationStep, FieldCalibrationStep, BeamCurrentStep,
                                        Exposure)}
#: the steps of every Field setting, in this order (before its chips' Exposures)
FIXED_STEPS: tuple = (ColumnSetting, BeamCalibrationStep, FieldCalibrationStep, BeamCurrentStep)


@dataclass
class FieldSetting:
    """One field size of a schedule: its steps – the field size and beam preset (*column*), the beam
    calibration, the field calibration and the beam current measurement (each may be skipped) – then its chips' Exposures."""

    column: ColumnSetting = field(default_factory=ColumnSetting)
    beamcal: BeamCalibrationStep = field(default_factory=BeamCalibrationStep)
    current: BeamCurrentStep = field(default_factory=BeamCurrentStep)
    chips: list = field(default_factory=list)  # [Chip]
    fieldcal: FieldCalibrationStep = field(default_factory=FieldCalibrationStep)

    @classmethod
    def new(cls) -> "FieldSetting":
        """As the program makes one: both calibrations measured."""
        return cls(fieldcal=FieldCalibrationStep(mode="measure"))

    def __post_init__(self):
        self.column.enabled = True  # (Beam setting on / off: column.set_beam)
        self.beamcal.enabled = True  # (its mode says what it does)
        self.fieldcal.enabled = True
        self.current.enabled = True

    @property
    def field_size(self) -> str:
        return self.column.field_size

    @field_size.setter
    def field_size(self, name: str) -> None:
        self.column.field_size = str(name)

    @property
    def steps(self) -> list:
        return [self.column, self.beamcal, self.fieldcal, self.current]

    @property
    def exposures(self) -> list:
        return [e for c in self.chips for e in c.exposures]

    @property
    def operations(self) -> list:
        for c in self.chips:
            for e in c.exposures:
                e.chip = c.name
        return self.steps + self.exposures

    def to_dict(self, base_dir: str | None = None) -> dict:
        return {"column": self.column.to_dict(base_dir), "beam_calibration": self.beamcal.to_dict(base_dir),
                "field_calibration": self.fieldcal.to_dict(base_dir),
                "beam_current": self.current.to_dict(base_dir),
                "chips": [c.to_dict(base_dir) for c in self.chips]}

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | None = None) -> "FieldSetting":
        def op(key, kind):
            o = op_from_dict(d[key], base_dir) if d.get(key) else kind()
            if not isinstance(o, kind):
                raise ScheduleError(f"a field setting's {key} is a {type(o).__name__}")
            return o

        return cls(op("column", ColumnSetting), op("beam_calibration", BeamCalibrationStep),
                   op("beam_current", BeamCurrentStep), [Chip.from_dict(c, base_dir) for c in d.get("chips", [])],
                   op("field_calibration", FieldCalibrationStep))


def op_from_dict(d: dict, base_dir: str | None = None) -> Operation:
    t = d.get("type")
    if t not in OP_TYPES:
        raise ScheduleError(f"unknown operation type {t!r}")
    return OP_TYPES[t].from_dict({k: v for k, v in d.items() if k != "type"}, base_dir)


def dose_readout(dose_uC_cm2: float, step_nm: float, current_pa: float | None, measured: bool = False) -> str:
    """The dwell per point of an area dose / step at the beam current (and the equivalent line / dot doses)."""
    if measured and not (current_pa and current_pa > 0):
        return "dwell from the measured beam current (Measure beam current, at run time)"
    if not current_pa or current_pa <= 0:
        return "beam current 0 pA: no dwell – the Exposure cannot run"
    st, i = step_nm * 1e-3, current_pa * 1e-12
    dw = dosemod.area_dwell_s(dose_uC_cm2, st, i)
    return (f"dwell {dw * 1e6:.4g} µs/point at {current_pa:g} pA (≙ {dosemod.line_dose_pC_cm(dw, st, i):.4g} pC/cm, "
            f"{dosemod.dot_dose_fC(dw, i):.4g} fC/dot)"
            + ("; at run time from the measured beam current" if measured else ""))


def _current_after(o, k: int, cur: float, measured: bool) -> tuple:
    """(current_pa, measured) after step *o*: a Field setting (another field size and beam) forgets
    it; a Measure beam current step measures it (known at run time only) or, when skipped, sets its
    typed current."""
    if isinstance(o, ColumnSetting):
        return 0.0, False
    if isinstance(o, BeamCurrentStep):
        return (float(o.current_pa), o.active)
    return cur, measured


def beam_current_for(schedule, index: int) -> tuple:
    """(current_pa, measured) in force for step *index* – its Field setting's Measure beam current
    step's: its typed current (when it measures: the reference until the measured one is known,
    *measured*)."""
    cur, measured = 0.0, False
    for k, o in enumerate(schedule.operations[:index]):
        cur, measured = _current_after(o, k, cur, measured)
    return cur, measured


def faraday_problem(positions: dict) -> str | None:
    """Why the Faraday cup cannot be used (None: its X / Y are recorded)."""
    p = next((q for q in (positions or {}).values() if getattr(q, "role", "") == "faraday"), None)
    if p is None or p.x is None or p.y is None:
        return "the Faraday cup's position is not recorded (Stage positions → Faraday cup)"
    return None


# ====================================================================== fields of an exposure
@dataclass
class FieldDef:
    """One field of an Exposure: a top-level cell (placement) with its centre."""

    name: str
    cell: str
    placement: AffineTransform  # cell → GDS
    bbox_gds: tuple
    centre_gds: tuple
    centre_ccs: tuple
    n_elements: int
    path: str = ""
    copies: tuple = ()  # PatternSpec.copies (in FCS): an array in the field (or one copy's dose factor)
    clip: bool = False  # cut at the field's edge (an array in the field)

    @property
    def size(self) -> tuple:
        b = self.bbox_gds
        return (b[2] - b[0], b[3] - b[1])

    @property
    def center(self) -> tuple:  # for fracture.order_fields
        return self.centre_gds

    def spec(self, exp: "Exposure") -> PatternSpec:
        """The field's pattern in FCS."""
        if not self.path:
            return PatternSpec("none")
        cx, cy = self.centre_gds
        return PatternSpec("gds", self.path, self.cell, exp.layers,
                           AffineTransform.translation(-cx, -cy) @ self.placement, copies=self.copies)

    def contains(self, ccs, field_um: float) -> bool:
        h = field_um / 2.0
        return bool(abs(ccs[0] - self.centre_ccs[0]) <= h and abs(ccs[1] - self.centre_ccs[1]) <= h)


def exposure_fields(exp: Exposure, library: PatternLibrary | None = None) -> list:
    """The non-empty fields of *exp* in file order (an alignment-only Exposure: one empty field
    at the centroid of its Global Align markers).  An array in the field: each field holds the
    copies (cut at its edge: :func:`field_pattern`); an array of fields: one field per copy and
    field, ``"name [i,j]"``, copy by copy."""
    from .fracture import ImportOptions, find_fields

    library = library or PatternLibrary()
    ox, oy = exp.offset
    if exp.alignment_only:
        pts = exp.global_markers or exp.local_markers
        if not pts:
            return []
        c = tuple(float(v) for v in np.mean(np.asarray(pts, float), axis=0))
        return [FieldDef("alignment", "", AffineTransform.identity(), (c[0], c[1], c[0], c[1]), (c[0] - ox, c[1] - oy),
                         c, 0)]
    key = (os.path.normcase(os.path.abspath(exp.path)), exp.top, None if exp.layers is None else tuple(exp.layers))
    raw = library.cached_fields(key, lambda: find_fields(
        exp.path, ImportOptions(source="auto", top=exp.top or None, layers=exp.layers), library))
    out = []
    for f in raw:
        if exp.field_placement == "bbox":
            c = f.center
        elif exp.field_placement == "centre":
            c = tuple(map(float, f.placement.offset))
        else:  # the middle of the whole cell, turned with it
            b = library.cell_bbox(f.path, f.cell)
            c = tuple(map(float, np.ravel(f.placement.apply(np.array([[(b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0]])))))
        out.append(FieldDef(f.name, f.cell, f.placement, f.bbox, c, (c[0] + ox, c[1] + oy), f.n_elements, f.path))
    if not exp.array:
        return out
    copies = exp.array_copies()
    if exp.array_same_field:
        cp = tuple((dx, dy, fac) for _, _, dx, dy, fac in copies)
        for f in out:
            f.copies, f.clip = cp, True
        return out
    arr = []
    for f in out:
        for i, j, dx, dy, fac in copies:
            b = f.bbox_gds
            arr.append(FieldDef(f"{f.name} [{i},{j}]", f.cell, AffineTransform.translation(dx, dy) @ f.placement,
                                (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy),
                                (f.centre_gds[0] + dx, f.centre_gds[1] + dy),
                                (f.centre_ccs[0] + dx, f.centre_ccs[1] + dy), f.n_elements, f.path,
                                copies=((0.0, 0.0, fac),) if fac != 1.0 else ()))
    return arr


#: an array cut at the field's edge stays this far inside (µm): the beam calibration's inverse is
#: not exact
CLIP_MARGIN_UM = 0.001


class _PointMap:
    """*f* (N × 2 → N × 2) as an ``apply`` for the elements' ``transformed``."""

    def __init__(self, f):
        self.f = f

    def apply(self, p):
        a = np.asarray(p, float)
        return np.asarray(self.f(np.atleast_2d(a)), float).reshape(a.shape)


def clip_to_field(pat: Pattern, fmap: FieldMap | None, field_um: float) -> tuple:
    """*pat* (FCS) cut at the deflection field ``±field_um / 2`` in XCS (through *fmap*; None: FCS =
    XCS): (pattern, how many elements were cut or dropped)."""
    h = float(field_um) / 2.0 - CLIP_MARGIN_UM
    box = (-h, -h, h, h)
    if fmap is None or fmap.is_identity():
        return clip_pattern(pat, box)
    fwd = _PointMap(fmap.apply)
    back = _PointMap(lambda x: fmap.bcs_to_fcs(fmap.xcs_to_bcs(x)))
    x, cut = clip_pattern(pat.transformed(fwd), box)
    if not cut:
        return pat, 0
    return x.transformed(back), cut


def field_pattern(fdef: FieldDef, exp: Exposure, library: PatternLibrary, fmap: FieldMap | None = None,
                  field_um: float | None = None) -> Pattern:
    """The pattern field *fdef* of *exp* writes (FCS): an array in the field cut at the field's edge
    (through *fmap*, when *field_um* is given)."""
    pat = library.get(fdef.spec(exp))
    if fdef.clip and field_um:
        pat = clip_to_field(pat, fmap, field_um)[0]
    return pat


#: the name of the dummy field that only holds the Global Align markers
FIELD0_NAME = "Field 0 (Global Align)"


def _natural_key(text: str) -> list:
    """Cell-name order with numbers compared as numbers (Field_2 before Field_10)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def field_name_order(fields_: list, indices) -> list:
    """*indices* into *fields_* in their cell-name order (then the placement name)."""
    return sorted(indices, key=lambda i: (_natural_key(fields_[i].cell or fields_[i].name),
                                          _natural_key(fields_[i].name)))


@dataclass
class MarkerAssignment:
    global_field: int | None  # index into *fields* (None: no Global Align / the markers fit no field)
    local: dict  # field index -> CCS marker
    order: list  # field indices in writing order (the Global Align field first)
    warnings: list
    errors: list = field(default_factory=list)  # the Exposure cannot run
    fields: list = field(default_factory=list)  # the Exposure's fields (+ Field 0 at the end, when made)
    marker_field: list = field(default_factory=list)  # per Local marker: its field index (None: not used)

    @property
    def field0(self) -> bool:
        """The Global Align markers are in the dummy Field 0 (the last of *fields*)."""
        return self.global_field is not None and not self.fields[self.global_field].path \
            and self.fields[self.global_field].name == FIELD0_NAME


def _assign_local(fields_: list, real: int, g, markers: list, field_um: float):
    """Local markers → fields, at most one per field, as many fields as possible covered (a maximum
    matching of marker ↔ field whose field of view holds it), then the nearest centres (least total
    distance).  The Global Align field takes none.  Returns ({field: marker}, [field per marker or
    None], warnings)."""
    from scipy.optimize import linear_sum_assignment

    warns = []
    n = len(markers)
    per = [None] * n
    if not n or not real:
        return {}, per, [f"Local marker ({m[0]:g}, {m[1]:g}) is in no field's field of view" for m in markers]
    cand = [i for i in range(real) if i != g]
    big = 1e12  # not in the field's field of view
    cost = np.full((n, max(1, len(cand))), big)
    for r, m in enumerate(markers):
        for c, i in enumerate(cand):
            if fields_[i].contains(m, field_um):
                cost[r, c] = float(np.hypot(fields_[i].centre_ccs[0] - m[0], fields_[i].centre_ccs[1] - m[1]))
    local = {}
    if cand:
        rows, cols = linear_sum_assignment(cost)
        for r, c in zip(rows, cols):
            if cost[r, c] < big:
                per[r] = cand[c]
                local[cand[c]] = tuple(markers[r])
    for r, m in enumerate(markers):
        if per[r] is not None:
            continue
        inside = [i for i in range(real) if fields_[i].contains(m, field_um)]
        if not inside:
            warns.append(f"Local marker ({m[0]:g}, {m[1]:g}) is in no field's field of view")
        elif inside == [g]:
            warns.append(f"Local marker ({m[0]:g}, {m[1]:g}) is only in the Global Align field "
                         f"{fields_[g].name}: not used")
        else:
            names = ", ".join(fields_[i].name for i in inside if i != g)
            warns.append(f"Local marker ({m[0]:g}, {m[1]:g}) is not used: its field(s) {names} have another")
    return local, per, warns


def assign_markers(fields_: list, exp: Exposure, field_um: float) -> MarkerAssignment:
    """Global Align markers → the field whose field of view holds all of them (nearest centre); in no
    field's but within one field size: a dummy Field 0 centred on them (alignment only, first); not
    within one field size: an error.  Local markers → fields whose field of view holds them, one per
    field, as many fields covered as possible (:func:`_assign_local`).  Writing order: the Global
    Align field, then the others in cell-name order (with Field 0: every field in cell-name order)."""
    warns, errors = [], []
    fields_ = list(fields_)
    real = len(fields_)
    g = None
    if exp.global_align:
        mk = np.asarray(exp.global_markers, float).reshape(-1, 2)
        if not 2 <= len(mk) <= 4:
            warns.append(f"Global Align needs 2–4 markers (has {len(mk)})")
        elif len({tuple(m) for m in exp.global_markers}) != len(exp.global_markers):
            warns.append("two Global Align markers are at the same position")
        if len(mk):
            cand = [i for i, f in enumerate(fields_) if all(f.contains(m, field_um) for m in mk)]
            if cand:
                c = mk.mean(0)
                g = min(cand, key=lambda i: float(np.hypot(*(np.asarray(fields_[i].centre_ccs) - c))))
            else:
                lo, hi = mk.min(0), mk.max(0)
                c = (lo + hi) / 2.0
                if np.all(hi - lo <= field_um + 1e-9):
                    ox, oy = exp.offset
                    f0 = FieldDef(FIELD0_NAME, "", AffineTransform.identity(), (c[0], c[1], c[0], c[1]),
                                  (float(c[0] - ox), float(c[1] - oy)), (float(c[0]), float(c[1])), 0)
                    fields_.append(f0)
                    g = len(fields_) - 1
                else:
                    span = hi - lo
                    errors.append(f"the Global Align markers span {span[0]:.1f} × {span[1]:.1f} µm: they do not fit "
                                  f"in one field ({field_um:.1f} µm)")
    local: dict = {}
    marker_field: list = []
    if exp.local_align:
        local, marker_field, w = _assign_local(fields_, real, g, exp.local_markers, field_um)
        warns.extend(w)
        missing = [fields_[i].name for i in range(real) if i != g and i not in local]
        if missing and real and not exp.alignment_only:
            warns.append(f"{len(missing)} field(s) without a Local marker: " + ", ".join(missing[:5])
                         + (" …" if len(missing) > 5 else ""))
    rest = field_name_order(fields_, [i for i in range(real) if i != g])
    order = ([g] if g is not None else []) + rest
    return MarkerAssignment(g, local, order, warns, errors, fields_, marker_field)


def find_beamcal(beamcals, condition):
    """The beam calibration stored for *condition*: the same field size (when *condition* has one, a
    stored one must have the same – one without a field size, from an older file, does not count)
    and magnification; any beam preset and WD.  None: none."""
    fs = getattr(condition, "field_size", None)
    for bc in reversed(list(beamcals or [])):
        c = getattr(bc, "condition", None)
        if c is None or (fs and c.field_size != fs):
            continue
        if c.matches(condition, preset=False):
            return bc
    return None


# ====================================================================== schedule
@dataclass
class ScheduleSettings:
    fill_direction: str = "x"
    serpentine: bool = False
    order: str = "least_travel"  # unused (each Exposure has its own order); kept for older files
    on_out_of_field: str = "ask"  # ask (skip the field or abort) | skip | abort
    max_z_change_um: float = 2000.0  # a stage Z move (to a stage position) larger than this fails
    #: exposures: the blanker sent later by the beam delay – off | calibrated | typed (beamdelay.DELAY_MODES)
    beam_delay: str = "calibrated"
    beam_delay_us: float = 0.0  # typed
    #: the run's images (marks, calibrations): corrected for the lag of beam + detector – as above
    image_lag: str = "calibrated"
    image_lag_us: float = 0.0  # typed
    #: the stage's X / Y corrected for the periodic error of its drives while the schedule runs (off: not)
    periodic_correction: bool = True


class Schedule:
    """Field settings (each: a field size, its beam steps, its chips with their Exposures), run in
    order.  :attr:`operations` is the flat list of steps the runner and the planner walk: per Field
    setting its four steps, then its chips' Exposures (chip by chip)."""

    def __init__(self, fields_: list | None = None, name: str = "", settings: ScheduleSettings | None = None,
                 vector_settings: dict | None = None, path: str = ""):
        self.fields: list = list(fields_) if fields_ else [FieldSetting()]
        self.name = name
        self.settings = settings or ScheduleSettings()
        self.vector_settings = dict(vector_settings or {})  # VectorScanSettings overrides
        self.path = path

    def __eq__(self, other) -> bool:
        return isinstance(other, Schedule) and self.to_dict() == other.to_dict()

    @classmethod
    def from_ops(cls, ops=(), chips=(), **kw) -> "Schedule":
        """A schedule from a flat list of steps (scripts, tests): see :meth:`add`; *chips*: the chips
        of the first Field setting (their Exposures are added by name)."""
        ops = list(ops)
        first = FieldSetting(ops.pop(0)) if ops and isinstance(ops[0], ColumnSetting) else FieldSetting()
        first.chips = list(chips)
        s = cls([first], **kw)
        s.add(*ops)
        return s

    # ---------------------------------------------------------------- the steps
    @property
    def field_size(self) -> str:
        """The first Field setting's field size."""
        return self.fields[0].field_size

    @field_size.setter
    def field_size(self, name: str) -> None:
        self.fields[0].field_size = name

    @property
    def operations(self) -> list:
        return [o for f in self.fields for o in f.operations]

    def __len__(self) -> int:
        return sum(len(FIXED_STEPS) + len(f.exposures) for f in self.fields)

    def __iter__(self):
        return iter(self.operations)

    def __getitem__(self, i):
        return self.operations[i]

    def index(self, op) -> int:
        """The step index of *op* (-1: not in the schedule)."""
        return next((k for k, o in enumerate(self.operations) if o is op), -1)

    def add(self, *ops) -> "Schedule":
        """Append steps: a Field setting step (ColumnSetting) starts a new Field setting; a Beam calibration / Field calibration / Measure beam
        current step replaces the last Field setting's; an Exposure goes to the end of the chip named by
        its ``chip`` (created in the last Field setting when there is none)."""
        for op in ops:
            last = self.fields[-1]
            if isinstance(op, ColumnSetting):
                self.fields.append(FieldSetting(op))
            elif isinstance(op, BeamCalibrationStep):
                last.beamcal = op
                op.enabled = True
            elif isinstance(op, FieldCalibrationStep):
                last.fieldcal = op
                op.enabled = True
            elif isinstance(op, BeamCurrentStep):
                last.current = op
                op.enabled = True
            elif isinstance(op, Exposure):
                c = self.chip(op.chip) or self.add_chip(op.chip or "", fs=last)
                c.exposures.append(op)
                op.chip = c.name
            else:
                raise ScheduleError(f"not a step: {op!r}")
        return self

    @staticmethod
    def is_fixed_op(op) -> bool:
        return isinstance(op, FIXED_STEPS)

    def is_fixed(self, i: int) -> bool:
        """Step *i* is one of a Field setting's steps (not an Exposure)."""
        ops = self.operations
        return 0 <= i < len(ops) and isinstance(ops[i], FIXED_STEPS)

    @property
    def exposures(self) -> list:
        return [e for f in self.fields for e in f.exposures]

    @property
    def chips(self) -> list:
        """Every chip, Field setting by Field setting."""
        return [c for f in self.fields for c in f.chips]

    def field_of(self, x) -> FieldSetting | None:
        """The Field setting of step index *x*, of an operation, or of the chip named *x*."""
        if isinstance(x, int):
            n = 0
            for f in self.fields:
                m = len(FIXED_STEPS) + len(f.exposures)
                if n <= x < n + m:
                    return f
                n += m
            return None
        if isinstance(x, str):
            return next((f for f in self.fields if any(c.name == x for c in f.chips)), None)
        return next((f for f in self.fields if any(o is x for o in f.steps) or any(e is x for e in f.exposures)),
                    None)

    def field_start(self, f: FieldSetting) -> int:
        """The step index of Field setting *f*'s first step."""
        n = 0
        for g in self.fields:
            if g is f:
                return n
            n += len(FIXED_STEPS) + len(g.exposures)
        return -1

    def run_start(self, i: int) -> int:
        """Where a run "from step *i*" starts: a Field setting's step – its first step (the whole Field
        setting); an Exposure – itself (its Field setting's steps assumed in force)."""
        f = self.field_of(max(0, int(i)))
        if f is None:
            return 0
        s0 = self.field_start(f)
        return s0 if i < s0 + len(FIXED_STEPS) else int(i)

    # ---------------------------------------------------------------- chips
    def chip(self, name: str) -> Chip | None:
        return next((c for c in self.chips if c.name == name), None)

    def unique_chip_name(self, base: str = "Chip") -> str:
        names = {c.name for c in self.chips}
        k = 1
        while f"{base} {k}" in names:
            k += 1
        return f"{base} {k}"

    def add_chip(self, name: str = "", origin=(0.0, 0.0), fs: FieldSetting | None = None,
                 height: ChipHeight | None = None, at: int | None = None) -> Chip:
        """A new chip in Field setting *fs* (None: the last), at position *at* (None: the end)."""
        name = (name or self.unique_chip_name()).strip()
        if self.chip(name) is not None:
            raise ScheduleError(f"a chip named {name!r} exists already")
        c = Chip(name, origin, height or ChipHeight())
        f = fs if fs is not None else self.fields[-1]
        f.chips.insert(len(f.chips) if at is None else int(at), c)
        return c

    def delete_chip(self, name: str) -> None:
        for f in self.fields:
            f.chips = [c for c in f.chips if c.name != name]

    def rename_chip(self, old: str, new: str) -> None:
        new = new.strip()
        if not new:
            raise ScheduleError("a chip needs a name")
        if new != old and self.chip(new) is not None:
            raise ScheduleError(f"a chip named {new!r} exists already")
        c = self.chip(old)
        if c is None:
            raise ScheduleError(f"no chip {old!r}")
        c.name = new
        for e in c.exposures:
            e.chip = new

    def shift_chip(self, name: str, dx: float, dy: float) -> None:
        c = self.chip(name)
        if c is None:
            raise ScheduleError(f"no chip {name!r}")
        c.origin = (c.origin[0] + float(dx), c.origin[1] + float(dy))

    # ---------------------------------------------------------------- file
    def to_dict(self, base_dir: str | None = None) -> dict:
        return {"format": SCHEDULE_FORMAT, "version": SCHEDULE_VERSION, "name": self.name,
                "settings": asdict(self.settings), "vector_settings": dict(self.vector_settings),
                "fields": [f.to_dict(base_dir) for f in self.fields]}

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | None = None) -> "Schedule":
        if d.get("format") != SCHEDULE_FORMAT:
            raise ScheduleError("not an easyEBL schedule file")
        v = int(d.get("version", 1))
        if v != SCHEDULE_VERSION:
            raise ScheduleError(f"schedule file version {v} is not supported (this program reads version "
                                f"{SCHEDULE_VERSION} only)")
        known = {f.name for f in fields(ScheduleSettings)}
        st = ScheduleSettings(**{k: v for k, v in (d.get("settings") or {}).items() if k in known})
        return cls([FieldSetting.from_dict(f, base_dir) for f in d.get("fields", [])], d.get("name", ""), st,
                   dict(d.get("vector_settings") or {}))

    def save(self, path: str | None = None) -> str:
        path = path or self.path
        if not path:
            raise ScheduleError("no file name")
        path = os.path.abspath(path)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(os.path.dirname(path)), fh, indent=1)
        os.replace(tmp, path)
        self.path = path
        return path

    @classmethod
    def load(cls, path: str) -> "Schedule":
        path = os.path.abspath(path)
        with open(path, encoding="utf-8") as fh:
            try:
                d = json.load(fh)
            except ValueError as e:
                raise ScheduleError(f"not a schedule file: {e}") from e
        s = cls.from_dict(d, os.path.dirname(path))
        s.path = path
        return s


# ====================================================================== plan
@dataclass
class FieldPlan:
    """One field of an Exposure step, as planned (assuming the alignments measure what is known)."""

    index: int  # into the Exposure's fields
    name: str
    centre_ccs: tuple
    target: tuple  # SCS
    map: FieldMap  # FCS → XCS
    wd: float | None = None  # the WD the focus is set to at the field (None: kept)
    local_marker: tuple | None = None
    is_global: bool = False
    fov_check: object = None
    warnings: list = field(default_factory=list)
    points: float = 0.0  # exposure points × their dose factors (beam time = points · base dwell)
    counts: tuple = (0, 0, 0)  # the polygons, lines and dots it writes (dose factor > 0)


def written_counts(pattern) -> tuple:
    """(polygons, lines, dots) of *pattern* that are written (dose factor > 0)."""
    s = as_shapes(pattern)
    c = np.bincount(s.kind[s.dose > 0], minlength=3) if len(s) else np.zeros(3, np.int64)
    return int(c[0]), int(c[1]), int(c[2])


def exposure_points(pattern, step_um: float) -> float:
    """The pattern's exposure points weighted by their dose factors: area / step² of a polygon, length
    / step of a line, 1 of a dot – times its dose factor.  Its beam time is this × the base dwell
    (no settling, flyback or blanking)."""
    return float(exposure_point_weights(pattern, step_um).sum())


def exposure_point_weights(pattern, step_um: float) -> np.ndarray:
    """:func:`exposure_points` of each element of *pattern* (in its order)."""
    s = as_shapes(pattern)
    if not len(s):
        return np.zeros(0)
    st = float(step_um)
    per = np.where(s.kind == 0, 1.0 / (st * st), np.where(s.kind == 1, 1.0 / st, 1.0))
    return s.sizes() * per * s.dose


#: field checks kept by :func:`_field_checks` (per library)
FIELD_CHECKS_KEPT = 256


def _field_checks(library, pat, fmap, field_um: float, step_um: float) -> tuple:
    """(:func:`~easyebl.litho.coords.check_field`, :func:`exposure_points`, :func:`written_dose_factors`,
    :func:`written_counts`) of
    a field's pattern *pat* – kept in *library* for a packed pattern (the same shapes: the library's
    cached copy), the same field map, field size and step: an edit that moves no field (a dose, a
    label, the order) plans a field of millions of shapes again in no time."""
    els = getattr(pat, "elements", None)
    key = None
    if isinstance(els, Shapes):
        key = (id(els), tuple(np.round(np.asarray(fmap.linear, float).ravel(), 12)),
               tuple(np.round(np.asarray(fmap.shift, float).ravel(), 9)), id(fmap.beamcal), float(field_um),
               float(step_um))
        memo = library.__dict__.setdefault("_checks", {})
        hit = memo.get(key)
        if hit is not None and hit[0]() is els and hit[1] is fmap.beamcal:
            return hit[2]
    got = (check_field(pat, fmap, field_um), exposure_points(pat, step_um), written_dose_factors(pat),
           written_counts(pat))
    if key is not None:
        if len(memo) >= FIELD_CHECKS_KEPT:
            memo.clear()
        memo[key] = (weakref.ref(els), fmap.beamcal, got)  # (weak: the shapes not kept alive by it)
    return got


def written_dose_factors(pattern) -> set:
    """The dose factors (> 0) of the areas and lines of *pattern*."""
    s = as_shapes(pattern)
    return set(np.unique(s.dose[(s.kind != 2) & (s.dose > 0)]).tolist())


def exposure_dose_factors(op, library, flds=None) -> set:
    """The dose factors (> 0) of the areas and lines *op* writes (every field; *flds*: its fields)."""
    out = set()
    for f in (flds if flds is not None else exposure_fields(op, library)):
        if not f.path:
            continue
        out.update(written_dose_factors(field_pattern(f, op, library)))
    return out


def written_point(dose_uC_cm2: float, step_nm: float, current_pa: float, rate: float, min_samples: int = 1,
                  factor: float = 1.0) -> tuple:
    """(point step µm, dwell s, samples) written for an area: the nominal *step_nm*'s dwell rounded to
    whole samples at *rate*, the step scaled to keep the dose."""
    from .runner import params_for_dose

    return params_for_dose(dose_uC_cm2, step_nm * 1e-3, current_pa * 1e-12, None, rate,
                           min_samples).area_point(factor)


def step_problem(dose_uC_cm2: float, step_nm: float, current_pa: float, rate: float, min_samples: int = 1,
                 factors=(1.0,)) -> str | None:
    """Why the point step written is more than STEP_WARN_RATIO × off the nominal one (None: it is not)."""
    from .runner import params_for_dose
    from .writer import STEP_WARN_RATIO

    if not current_pa or current_pa <= 0 or not rate:
        return None
    pr = params_for_dose(dose_uC_cm2, step_nm * 1e-3, current_pa * 1e-12, None, rate, min_samples)
    bad = []
    for f in sorted(set(factors) or {1.0}):
        if f <= 0:
            continue
        st, dw, n = pr.area_point(f)
        r = st / pr.area_step_um
        if r > STEP_WARN_RATIO or r < 1.0 / STEP_WARN_RATIO:
            bad.append(f"{st * 1e3:.3g} nm at dose factor {f:g} ({n} sample{'s' if n != 1 else ''}, {r:.2g}×)")
    if not bad:
        return None
    return (f"the point step written is more than {STEP_WARN_RATIO:g}× off the nominal {step_nm:g} nm (the dwell "
            f"rounded to whole samples at {rate / 1e6:.4g} MS/s): " + ", ".join(bad[:4])
            + (f" and {len(bad) - 4} more" if len(bad) > 4 else "")
            + " – change the beam current, the dose or the nominal step")


def format_duration(t_s: float) -> str:
    """1.2 ms, 3.4 s, 5 min 20 s, 2 h 05 min."""
    t = float(t_s)
    if t < 1.0:
        return f"{t * 1e3:.3g} ms"
    if t < 60.0:
        return f"{t:.3g} s"
    if t < 3600.0:
        return f"{int(t // 60)} min {int(round(t % 60)):02d} s"
    return f"{int(t // 3600)} h {int(round(t % 3600 / 60)):02d} min"


@dataclass
class StepPlan:
    """What a step will do, computed without hardware."""

    index: int
    field_um: float
    current_pa: float | None  # the typed current in force (pA; 0: none – or *measured*)
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)  # the step cannot run (also in *warnings*, "ERROR: …")
    fields: list = field(default_factory=list)  # [FieldPlan] of an Exposure, in writing order
    chip: ChipTransform | None = None  # the chip map in force for the Exposure
    stage_to_beam: np.ndarray | None = None  # B used (SCS → BCS)
    calibrated: bool = False  # a field calibration applies
    beamcal: object = None  # the beam calibration that applies (None: none)
    condition: object = None
    measured: bool = False  # the current in force is measured by a Measure beam current step (at run time)
    dwell_s: float | None = None  # an Exposure's base dwell (dose factor 1) at the current in force (None: not known)
    beam_time_s: float | None = None  # its beam time (every field's points × dose factor × dwell)
    beam_pa: float | None = None  # the beam current in force after the step (the measured one once known)
    beam_measured: bool = False  # *beam_pa* is the measured current (else the typed / reference one)
    points: float = 0.0  # its fields' weighted exposure points
    dose_factors: set = field(default_factory=set)  # an Exposure's area / line dose factors (> 0)
    step_um: float | None = None  # the point step written at dose factor 1 (the nominal one scaled: whole samples)
    samples: int | None = None  # the dwell at dose factor 1 in samples
    rate: float | None = None  # the DAC's sample rate planned with
    min_samples: int = 1  # the fewest samples a point gets (5, at any rate)

    @property
    def target(self) -> tuple | None:  # the first field's stage target
        return self.fields[0].target if self.fields else None


def position_problem(name: str, positions: dict, what: str) -> str | None:
    """Why the named stage position *name* cannot be used for *what* (None: it can)."""
    if not name:
        return f"no stage position chosen for the {what}"
    p = positions.get(name)
    if p is None:
        return f"no stage position named {name!r} for the {what}"
    if getattr(p, "role", "") == "calibration":
        return calibration_problem(p)
    return None


def calibration_problem(p) -> str | None:
    """Why the calibration sample *p* cannot be used (None: it can – at Z_cal of the field size)."""
    if p is None:
        return "no calibration sample"
    return None


def _calibration_of(positions: dict):
    return next((p for p in (positions or {}).values() if getattr(p, "role", "") == "calibration"), None)


def plan(schedule: Schedule, field_at_1x_um: float, axes: StageAxes | None = None, presets=None,
         library: PatternLibrary | None = None, chips: dict | None = None, calibration=None,
         preset: str | None = None, positions: dict | None = None, beamcals=None, start: int = 0,
         field_sizes=None, measured_pa: float | None = None, rate: float | None = None,
         current_maps: dict | None = None, calibrations: dict | None = None) -> list:
    """Walk *schedule* without hardware.  *chips*: {chip name: measured ChipTransform} (else the
    nominal map from the chip origin; a Global Align is assumed to measure what is known);
    *calibrations*: {field size name: field calibration} (or *calibration*: one for every field
    size; None: none), *beamcals*: the stored beam calibrations; *field_at_1x_um*: the global field
    calibration (field = K / mag); *preset*: the beam preset in force before the schedule (None: not
    known); *positions*: {name: StagePosition} (with the calibration sample); *field_sizes*:
    [FieldSize] (None: the defaults); *rate*: the DAC's output rate the exposure streams at (None:
    the schedule's vector-scan settings' default) – each dwell is rounded to whole samples and the
    point step scaled; *current_maps*: {field size: CurrentMap} saved (None: not checked); *start*: a
    run from that step (:meth:`Schedule.run_start`: from an Exposure its Field setting's steps are
    not run – the column, calibrations and current in force are assumed as it says);
    *measured_pa*: the beam current a Measure beam current step measured (its Exposures' dwell and
    beam time; None: not measured yet).  One :class:`StepPlan` per operation."""
    from .fieldcal import Condition, FieldCalResult

    axes = axes or S3000_AXES
    library = library or PatternLibrary()
    positions = positions or {}
    chips = {k: v.copy() for k, v in (chips or {}).items()}
    start = schedule.run_start(start) if start else 0
    cal_pos = _calibration_of(positions)
    cur, measured = 0.0, False
    beams = list(beamcals or [])
    beam_measured: list = []  # conditions a Beam calibration step of the schedule measures
    field_measured = False  # the Field setting's Field calibration step measures (nothing known before: the nominal rotation)
    fs = fs_name = mag = cal = None
    field_um = float(field_at_1x_um) / 1000
    out = []
    for i, op in enumerate(schedule.operations):
        if isinstance(op, ColumnSetting):  # a Field setting: its field size from here on
            fs_name = op.field_size
            fs = field_size_of(fs_name, field_sizes)
            mag = fs.magnification if fs is not None else None
            field_um = float(field_at_1x_um) / (mag or 1000)
            cal = calibrations.get(fs_name) if calibrations is not None else calibration
            field_measured = False
        sp = StepPlan(i, field_um, cur, measured=measured)
        out.append(sp)
        if i < start:  # not run: the Field setting's steps assumed in force
            if isinstance(op, ColumnSetting):
                preset = op.beam() or preset
            elif isinstance(op, BeamCalibrationStep) and op.mode == "off":
                from .beamcal import BeamCalibration

                beams.append(BeamCalibration(condition=Condition(mag, preset, None, fs.name if fs is not None else None)))
            elif isinstance(op, FieldCalibrationStep) and op.mode == "off":
                cal = FieldCalResult.typed_rotation(0.0, axes, Condition(mag, None, None, fs_name or None), field_um)
            cur, measured = _current_after(op, i, cur, measured)
            continue
        if not op.enabled and not isinstance(op, (ColumnSetting, BeamCurrentStep)):
            continue
        try:
            cond = Condition(mag, preset, None, fs.name if fs is not None else None)
            if isinstance(op, ColumnSetting):
                preset = op.beam() or preset
                if presets is not None and op.beam() and op.beam() not in presets:
                    sp.warnings.append(f"no beam preset named {op.preset!r} in the microscope module")
                cur, measured = _current_after(op, i, cur, measured)
                if not fs_name:
                    sp.warnings.append("no field size chosen")
                elif fs is None:
                    sp.warnings.append(f"no field size named {fs_name!r} (Field sizes…)")
                elif fs.magnification not in MAGNIFICATIONS:
                    sp.warnings.append(f"field size {fs.name}: ×{fs.magnification:g} is not a magnification "
                                       f"the SEM accepts (nearest: ×{nearest_magnification(fs.magnification)})")
                w = calibration_problem(cal_pos)
                if w:
                    sp.warnings.append(w)
            elif isinstance(op, BeamCalibrationStep):
                if op.mode == "measure":
                    w = calibration_problem(cal_pos)
                    if w:
                        sp.warnings.append(w)
                    beam_measured.append(cond)
                elif op.mode == "stored":
                    sp.beamcal = find_beamcal(beams, cond)
                    if sp.beamcal is None:
                        e = (f"no beam calibration stored for field size {fs_name or '?'}: measure one (Beam "
                             "calibration: Measure) or type it (Field sizes…)")
                        sp.errors.append(e)
                        sp.warnings.append("ERROR: " + e)
                else:  # off: the identity in force for the Field setting's Exposures
                    from .beamcal import BeamCalibration

                    sp.beamcal = BeamCalibration(condition=cond)
                    beams.append(sp.beamcal)
            elif isinstance(op, FieldCalibrationStep):
                if op.mode == "measure":
                    field_measured = True
                    w = None if fs is None else position_problem(fs.fieldcal_config.position, positions,
                                                                 "field calibration")
                    if fs is not None and not w and getattr(positions[fs.fieldcal_config.position], "role", "") == "faraday":
                        w = faraday_problem(positions)
                    if w:
                        w += " (Field sizes… → Field calibration setting…)"
                        sp.errors.append(w)
                        sp.warnings.append("ERROR: " + w)
                elif op.mode == "off":
                    cal = FieldCalResult.typed_rotation(0.0, axes, cond, field_um)
            elif isinstance(op, BeamCurrentStep):
                if op.active:
                    w = faraday_problem(positions)
                    if w:
                        sp.errors.append(w)
                        sp.warnings.append("ERROR: " + w)
                if op.mode == "saved_map" and current_maps is not None and fs_name not in current_maps:
                    e = (f"no beam current map saved for field size {fs_name or '?'}: measure one (Beam current: "
                         "Measure beam current map)")
                    sp.errors.append(e)
                    sp.warnings.append("ERROR: " + e)
                cur, measured = _current_after(op, i, cur, measured)
            elif isinstance(op, Exposure):
                bc = find_beamcal(beams, cond)
                ok = cal is not None and cal.valid_for(cond)
                b = cal.stage_to_beam if ok else None
                bmat = stage_rotation(b, axes) if b is not None else axes.matrix
                sp.calibrated, sp.beamcal, sp.condition, sp.stage_to_beam = ok, bc, cond, bmat
                if not ok and not field_measured:
                    e = (f"no field calibration for field size {fs_name or '?'}: measure it (its Field setting's "
                         "Field calibration, or Calibration → Field sizes…) or type its rotation there")
                    sp.errors.append(e)
                    sp.warnings.append("ERROR: " + e)
                if bc is None and not any(c.matches(cond, False) for c in beam_measured):
                    e = (f"no beam calibration for {cond.describe()}: set its Field setting's Beam calibration to "
                         "Measure (or Off), or type one (Field sizes…)")
                    sp.errors.append(e)
                    sp.warnings.append("ERROR: " + e)
                if op.array and not op.alignment_only and op.array_dose_factors()[0] < 0:
                    e = "the array's dose factors go below 0 (dose factor increment)"
                    sp.errors.append(e)
                    sp.warnings.append("ERROR: " + e)
                if not op.alignment_only and not measured and not cur > 0:
                    e = ("no beam current: measure it (its Field setting's Beam current measurement) or type it "
                         "there")
                    sp.errors.append(e)
                    sp.warnings.append("ERROR: " + e)
                _plan_exposure(sp, op, schedule, chips, axes, bmat, bc, field_um, library, i)
                i_pa = ((measured_pa if measured else None) or cur) or 0.0
                if not op.alignment_only and i_pa > 0:
                    from .compiler import scan_settings

                    try:
                        vs = scan_settings(schedule.vector_settings, rate)
                        sp.rate, n_min = vs.rate, vs.min_point_samples
                    except Exception:  # noqa: BLE001
                        sp.rate, n_min = None, 1
                    sp.min_samples = n_min
                    t0 = dosemod.area_dwell_s(op.dose_uC_cm2, op.step_nm * 1e-3, i_pa * 1e-12)
                    sp.beam_time_s = sp.points * t0  # the dose exact: the beam time of the nominal points
                    sp.dwell_s, sp.step_um = t0, op.step_nm * 1e-3
                    if sp.rate:
                        sp.step_um, sp.dwell_s, sp.samples = written_point(op.dose_uC_cm2, op.step_nm, i_pa, sp.rate,
                                                                           n_min)
                        w = step_problem(op.dose_uC_cm2, op.step_nm, i_pa, sp.rate, n_min,
                                         sp.dose_factors or {1.0})
                        if w:
                            sp.warnings.append(w)
        except Exception as e:  # noqa: BLE001 - reported per step
            sp.warnings.append(f"{type(e).__name__}: {e}")
        sp.field_um, sp.current_pa, sp.measured = field_um, cur, measured
        sp.beam_pa = ((measured_pa if measured else None) or cur) or None
        sp.beam_measured = bool(measured and measured_pa)
    return out


def _plan_exposure(sp: StepPlan, op: Exposure, schedule: Schedule, chips: dict, axes, bmat, bc, field_um,
                   library, i) -> None:
    chip = schedule.chip(op.chip)
    if chip is None:
        sp.warnings.append(f"no chip named {op.chip!r}" if op.chip else "no chip")
        return
    g = chips.get(chip.name) or chip.nominal(axes)
    sp.chip = g
    if chip.height.problem():
        sp.warnings.append(f"chip {chip.name}: {chip.height.problem()}")
    flds = exposure_fields(op, library)
    if not flds:
        sp.warnings.append("no fields: the GDS has no non-empty top-level cells" if op.path
                           else "alignment only, but no markers")
        return
    asg = assign_markers(flds, op, field_um)
    flds = asg.fields
    sp.errors.extend(asg.errors)
    sp.warnings.extend("ERROR: " + e for e in asg.errors)
    sp.warnings.extend(asg.warnings)
    if op.path:
        try:
            sp.warnings.extend(dose_warnings(library.dose_summary(op.path, op.layers)))
        except Exception:  # noqa: BLE001 - the file's problem shows elsewhere
            pass
    if op.alignment_only and not op.global_align:
        sp.warnings.append("no GDS file and no Global Align: the step does nothing")
    if (op.global_align or op.local_align) and op.view_um > field_um:
        sp.warnings.append("the marker view is wider than the field")
    for k in asg.order:
        f = flds[k]
        tgt = g.to_scs(np.asarray(f.centre_ccs, float))
        fm = FieldMap.make(g, f.centre_ccs, tgt, bmat, beamcal=bc)
        fp = FieldPlan(k, f.name, f.centre_ccs, (float(tgt[0]), float(tgt[1])), fm,
                       chip.wd_at(f.centre_ccs), asg.local.get(k), k == asg.global_field)
        if fp.wd is not None and not 4.0 <= fp.wd <= 60.0:
            fp.warnings.append(f"WD {fp.wd:.3f} mm outside 4–60 mm (the height map?)")
        if tgt[0] < 0 or tgt[1] < 0:
            fp.warnings.append("stage target below 0 (the stage refuses negative coordinates)")
        if not op.alignment_only and f.path:
            pat = field_pattern(f, op, library, fm, field_um)
            fc, fp.points, doses, fp.counts = _field_checks(library, pat, fm, field_um, op.step_nm * 1e-3)
            fp.fov_check = fc
            sp.points += fp.points
            sp.dose_factors.update(doses)
            if not fc.ok:
                fp.warnings.append("pattern outside the field of view: " + fc.message())
        sp.fields.append(fp)
        sp.warnings.extend(f"field {f.name}: {w}" for w in fp.warnings)
    if op.global_align and asg.global_field is not None:
        chips[chip.name] = g.copy()  # later Exposures on the chip use the (assumed) measured map
        chips[chip.name].measured = True
