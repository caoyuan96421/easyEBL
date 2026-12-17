"""The litho window's Exposure Schedule side tab: the schedule tree (Field settings, chips,
Exposures), the editors of each (and the stage positions' change hub)."""
from __future__ import annotations

import math
import os
import re

from PySide6 import QtCore, QtGui, QtWidgets

from ..beamdelay import DELAY_MODES, beam_delay_us, chosen_us, image_lag_us
from ..schedule import (BEAMCAL_MODES, CURRENT_MODES, FIXED_STEPS, KEEP_AS_IS, MAGNIFICATIONS, BeamCalibrationStep,
                        BeamCurrentStep, ColumnSetting,
                        Exposure, FieldSetting, Operation, dose_readout, format_duration, written_point)
from ..writer import ORDERS

__all__ = ["PositionsHub", "ChipEditor", "ScheduleTab", "OpEditor", "cap", "capitalize_texts"]

STATE_COLORS = {"pending": None, "running": "#fd4", "waiting": "#f6f", "done": "#5c5", "skipped": "#999",
                "failed": "#f55", "aborted": "#f95"}
#: the tooltip of each writing order (writer.ORDERS)
ORDER_TIPS = {
    "serpentine": "rows of the typical shape's height, back and forth, starting from the end nearer the field "
                  "centre: one sweep across the field",
    "least_travel": "from the field centre, always the nearest shape next (from where the beam left the last "
                    "one to where the next starts): the shortest blanked jumps",
    "as_is": "the order of the shapes in the GDS file",
    "y": "rows from bottom to top (a row: the typical shape's height), back and forth across",
    "size": "dots, then lines, then areas, each from small to large (shapes of about the same size: least "
            "travel among them)",
    "dose": "dose factor from low to high (the shapes of one dose factor: least travel among them)",
    "layer": "GDS layer from low to high (the shapes of one layer: least travel among them)",
}
STATE_MARK = {"pending": "", "running": "▶ ", "waiting": "⚠ ", "done": "✓ ", "skipped": "– ", "failed": "✗ ",
              "aborted": "■ "}


def _spin(value=0.0, lo=-1e9, hi=1e9, decimals=3, suffix=" µm", step=1.0) -> QtWidgets.QDoubleSpinBox:
    s = QtWidgets.QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSuffix(suffix)
    s.setSingleStep(step)
    s.setValue(float(value))
    s.setKeyboardTracking(False)
    return s


def _pair(x, y, setter, decimals=3) -> QtWidgets.QWidget:
    """X, Y spin boxes (µm, ±1 m; no arrows: narrow enough for the side panel)."""
    sx, sy = _spin(x, -1e6, 1e6, decimals), _spin(y, -1e6, 1e6, decimals)
    for sp in (sx, sy):
        sp.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
    w = QtWidgets.QWidget()
    h = QtWidgets.QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(sx)
    h.addWidget(sy)
    upd = lambda *_: setter((float(sx.value()), float(sy.value())))  # noqa: E731
    sx.valueChanged.connect(upd)
    sy.valueChanged.connect(upd)
    w.spins = (sx, sy)
    return w


def _table(cols) -> QtWidgets.QTableWidget:
    t = QtWidgets.QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.horizontalHeader().setStretchLastSection(True)
    t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    t.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
    t.verticalHeader().setVisible(False)
    return t


def _idx(seq, obj) -> int:
    """The index of *obj* itself in *seq* (not of an equal one: two default Exposures compare equal)."""
    return next(k for k, x in enumerate(seq) if x is obj)


def _selected_row(table) -> int:
    rows = table.selectionModel().selectedRows()
    return rows[0].row() if rows else -1


# ====================================================================== stage positions
class PositionsHub(QtCore.QObject):
    """Tells everyone showing the stage positions that those of a settings object changed (the
    microscope's Stage tab edits them; the Lithography window draws them)."""

    changed = QtCore.Signal(object)  # the LithoSettings

    _instance = None

    @classmethod
    def instance(cls) -> "PositionsHub":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance


# ====================================================================== text
#: a sentence starts at the beginning, after ". ", "! ", "? " or a new line (a "⚠" / bracket before it kept)
_SENTENCE = re.compile(r"(^[\s\"'(⚠]*|[.!?]\s+[\"'(]*|\n[\s⚠]*)([a-z])")


def cap(text: str) -> str:
    """*text* with the first letter of every sentence capitalised (ASCII letters only: "µm" stays)."""
    if not text:
        return text

    def up(m):
        if m.group(1)[:1] == "." and text[:m.start() + 1].endswith(("e.g.", "i.e.", "vs.")):
            return m.group(0)
        return m.group(1) + m.group(2).upper()

    return _SENTENCE.sub(up, text)


def capitalize_texts(root: QtWidgets.QWidget) -> None:
    """The first letter of every sentence capitalised in *root*'s labels, check boxes, radio buttons,
    group titles, table headers and tool tips (a widget with the ``verbatim`` property – a file name – is
    left as it is)."""
    for w in [root] + root.findChildren(QtWidgets.QWidget):
        if w.property("verbatim"):
            continue
        if w.toolTip():
            w.setToolTip(cap(w.toolTip()))
        if isinstance(w, (QtWidgets.QLabel, QtWidgets.QCheckBox, QtWidgets.QRadioButton)):
            t = w.text()
            if t and not t.startswith("<"):
                w.setText(cap(t))
        elif isinstance(w, QtWidgets.QGroupBox):
            w.setTitle(cap(w.title()))
        elif isinstance(w, QtWidgets.QTableWidget):
            for c in range(w.columnCount()):
                it = w.horizontalHeaderItem(c)
                if it is not None:
                    it.setText(cap(it.text()))


# ====================================================================== chips
class ChipEditor(QtWidgets.QWidget):
    """A chip's settings: **Placement** – name, the nominal stage position of the CCS origin, the
    rotation / scale / shear typed for a first alignment by eye, the alignment (Global Align) – and
    **Focus**: Single height (one WD) or Height map (the WD at ≥ 3 points, chip coordinates; a plane
    through them), both the WD in focus with the stage at its field size's Z (Z_cal).

    The window sets the providers: ``stage_position()``, ``stage_z()``, ``wd()`` (None: not known),
    ``alignment(name)`` (text), ``measured(name)`` (its Global Align map | None), ``forget(name)``,
    ``axes()``, ``z_cal(name)`` (the chip's field size's Z_cal | None), ``to_ccs(name, scs)`` /
    ``to_scs(name, ccs)`` and ``field_centres(name)`` (the CCS centres of its Exposures' fields)."""

    changed = QtCore.Signal()
    addRequested = QtCore.Signal()
    deleteRequested = QtCore.Signal(str)
    moveRequested = QtCore.Signal(str)  # Move pattern…
    resetRequested = QtCore.Signal(str)  # forget the chip's Global Align
    pickRequested = QtCore.Signal(str)  # Click & Select: a height map point on the plot
    gotoRequested = QtCore.Signal(float, float, object, object)  # x, y (SCS), z, wd

    #: Record here updates the selected map point when the stage is this close to it (CCS µm), else adds one
    SAME_POINT_UM = 5.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.schedule = None
        self.chip = None
        self.confirm = lambda: True  # ask before a typed value replaces a measured map
        self.stage_position = lambda: None
        self.stage_z = lambda: None
        self.wd = lambda: None
        self.alignment = lambda name: ""
        self.measured = lambda name: None
        self.forget = lambda name: None
        self.axes = lambda: None
        self.z_cal = lambda name: None
        self.to_ccs = lambda name, scs: scs
        self.to_scs = lambda name, ccs: ccs
        self.field_centres = lambda name: []
        self._filling = False

        # --- placement
        g = QtWidgets.QGroupBox("Placement")
        f = QtWidgets.QFormLayout(g)
        self.name = QtWidgets.QLineEdit()
        self.name.editingFinished.connect(self._renamed)
        f.addRow("Name", self.name)
        self.origin = _pair(0.0, 0.0, self._origin_edited)
        self.b_here = QtWidgets.QToolButton(text="= Stage")
        self.b_here.setToolTip("Origin = stage: the chip's origin (CCS 0, 0) at the current stage position")
        self.b_here.clicked.connect(self.origin_to_stage)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.origin, 1)
        row.addWidget(self.b_here)
        f.addRow("Origin (X, Y)", row)
        tip = (" – typed for a first alignment by eye (the pattern on the plot follows); green: measured by Global "
               "Align (editing replaces the measured map)")
        self.rot = _spin(0.0, -1e4, 1e4, 3, " mrad", 0.1)
        self.rot.setToolTip("the chip's rotation on the stage beyond the stage axes (positive: counter-clockwise)" + tip)
        self.scale = _spin(1.0, 1e-3, 1e3, 6, "", 1e-4)
        self.scale.setToolTip("the chip's scale (1: as designed)" + tip)
        self.shear = _spin(0.0, -1e4, 1e4, 3, " mrad", 0.1)
        self.shear.setToolTip("the chip's shear" + tip)
        for k, (label, s) in enumerate((("Rotation", self.rot), ("Scale", self.scale), ("Shear", self.shear))):
            s.valueChanged.connect(lambda v, k=k: self._linear_edited(k, float(v)))
            f.addRow(label, s)
        self.l_align = QtWidgets.QLabel()
        self.l_align.setWordWrap(True)
        self.b_reset = QtWidgets.QPushButton("Reset")
        self.b_reset.setToolTip("forget the chip's Global Align (back to the nominal origin)")
        self.b_reset.clicked.connect(lambda: self.chip is not None and self.resetRequested.emit(self.chip.name))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.l_align, 1)
        row.addWidget(self.b_reset)
        f.addRow("Alignment", row)
        self.b_add = QtWidgets.QPushButton("Add")
        self.b_add.setToolTip("a new chip in this Field setting, its origin at the current stage position")
        self.b_add.clicked.connect(self.addRequested.emit)
        self.b_del = QtWidgets.QPushButton("Delete")
        self.b_del.setToolTip("delete the chip and its Exposures")
        self.b_del.clicked.connect(lambda: self.chip is not None and self.deleteRequested.emit(self.chip.name))
        self.b_move = QtWidgets.QPushButton("Move pattern…")
        self.b_move.clicked.connect(lambda: self.chip is not None and self.moveRequested.emit(self.chip.name))
        row = QtWidgets.QHBoxLayout()
        for b in (self.b_add, self.b_del, self.b_move):
            row.addWidget(b)
        f.addRow(row)
        self.g_place = g

        # --- focus
        g = QtWidgets.QGroupBox("Focus")
        g.setToolTip("the WD in focus on the chip with the stage at its field size's Z (Z_cal): during the run Z "
                     "stays at Z_cal and the focus is set to the chip's WD at each field")
        v = QtWidgets.QVBoxLayout(g)
        self.rb_single = QtWidgets.QRadioButton("Single height")
        self.rb_map = QtWidgets.QRadioButton("Height map")
        self.rb_map.setToolTip("the WD at ≥ 3 points of the chip: a plane through them gives the WD of each field")
        self.modes = QtWidgets.QButtonGroup(self)
        self.modes.addButton(self.rb_single)
        self.modes.addButton(self.rb_map)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.rb_single)
        row.addWidget(self.rb_map)
        row.addStretch(1)
        v.addLayout(row)
        self.rb_single.toggled.connect(lambda on: on and self._mode("constant"))
        self.rb_map.toggled.connect(lambda on: on and self._mode("map"))
        self.w_single = QtWidgets.QWidget()
        fs = QtWidgets.QFormLayout(self.w_single)
        fs.setContentsMargins(0, 0, 0, 0)
        self.wd_value = _spin(0.0, 0, 60, 4, " mm", 0.01)
        self.wd_value.setToolTip("the WD in focus on this chip; 0: not set – the schedule does not run")
        self.wd_value.valueChanged.connect(self._wd_typed)
        self.b_set = QtWidgets.QPushButton("Set")
        self.b_set.setToolTip("the WD in focus now (focus on the chip first, the stage Z at Z_cal)")
        self.b_set.clicked.connect(self.record_single)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.wd_value, 1)
        row.addWidget(self.b_set)
        fs.addRow("Focus (WD)", row)
        v.addWidget(self.w_single)
        self.w_map = QtWidgets.QWidget()
        vm = QtWidgets.QVBoxLayout(self.w_map)
        vm.setContentsMargins(0, 0, 0, 0)
        self.table = _table(["X (µm)", "Y (µm)", "WD (mm)"])
        self.table.setMinimumHeight(130)
        self.table.itemChanged.connect(self._points_edited)
        vm.addWidget(self.table)
        row = QtWidgets.QHBoxLayout()
        self.b_record = QtWidgets.QPushButton("Record here")
        self.b_record.setToolTip("the WD in focus now at the stage position (focus on the chip there first, Z at "
                                 "Z_cal): updates the selected point when the stage is at it, else adds a point")
        self.b_record.clicked.connect(self.record_point)
        self.b_pick = QtWidgets.QPushButton("Click && Select")
        self.b_pick.setToolTip("click a position on the plot: a point there, at the WD in focus now (go there, focus "
                               "and Record here to measure it)")
        self.b_pick.clicked.connect(lambda: self.chip is not None and self.pickRequested.emit(self.chip.name))
        self.b_go = QtWidgets.QPushButton("Go to")
        self.b_go.setToolTip("move to the selected point (Z_cal), the focus to its WD")
        self.b_go.clicked.connect(self.goto_point)
        self.b_pdel = QtWidgets.QPushButton("Delete")
        self.b_pdel.setToolTip("delete the selected point")
        self.b_pdel.clicked.connect(self.delete_point)
        for b in (self.b_record, self.b_pick, self.b_go, self.b_pdel):
            row.addWidget(b)
        vm.addLayout(row)
        v.addWidget(self.w_map)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.g_focus = g
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        self.msg.setStyleSheet("color:#f66")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.title = QtWidgets.QLabel("Chip")
        self.title.setStyleSheet("font-weight:bold")
        lay.addWidget(self.title)
        lay.addWidget(self.g_place)
        lay.addWidget(self.g_focus)
        lay.addWidget(self.msg)
        capitalize_texts(self)

    # ---------------------------------------------------------------- model
    def set_chip(self, schedule, chip) -> None:
        self.schedule, self.chip = schedule, chip
        self.msg.clear()
        self.refresh()

    def refresh(self) -> None:
        c = self.chip
        if c is None:
            return
        self._filling = True
        try:
            self.title.setText(f"Chip {c.name}")
            self.name.setText(c.name)
            for s, v in zip(self.origin.spins, c.origin):
                s.setValue(float(v))
            rot, sc, sh = self.params()
            measured = self.measured(c.name) is not None
            for s, v in ((self.rot, rot), (self.scale, sc), (self.shear, sh)):
                s.setValue(float(v))
                s.setStyleSheet("color:#5d5" if measured else "")
            self.l_align.setText(cap(self.alignment(c.name) or "nominal (origin)"))
            self.l_align.setStyleSheet("color:#5d5" if measured else "color:#9aa")
            self.b_reset.setEnabled(measured)
            h = c.height
            (self.rb_map if h.mode == "map" else self.rb_single).setChecked(True)
            self.w_single.setVisible(h.mode != "map")
            self.w_map.setVisible(h.mode == "map")
            self.wd_value.setValue(h.wd_mm or 0.0)  # 0: not set
            self._fill_points()
        finally:
            self._filling = False
        self._info()

    def params(self) -> tuple:
        """(rotation mrad, scale, shear mrad) shown: measured (Global Align) or typed."""
        from ..coords import linear_params

        c = self.chip
        g = self.measured(c.name)
        axes = self.axes()
        if g is None or axes is None:
            return c.rotation_mrad, c.scale, c.shear_mrad
        p = linear_params(g.correction(axes))
        return p["rotation_mrad"], p["scale"], p["shear"] * 1e3

    def _error(self, text: str) -> None:
        self.msg.setText(cap(text))

    def _edited(self) -> None:
        self.msg.clear()
        self.changed.emit()

    # ---------------------------------------------------------------- placement
    def _renamed(self) -> None:
        c = self.chip
        if c is None or self._filling or self.name.text().strip() == c.name:
            return
        try:
            self.schedule.rename_chip(c.name, self.name.text())
        except Exception as e:  # noqa: BLE001 - ScheduleError
            self.name.setText(c.name)
            return self._error(str(e))
        self.title.setText(f"Chip {c.name}")
        self._edited()

    def _origin_edited(self, p) -> None:
        if self.chip is None or self._filling:
            return
        self.chip.origin = (float(p[0]), float(p[1]))
        self._edited()

    def set_origin(self, x: float, y: float) -> None:
        self.chip.origin = (float(x), float(y))
        self.refresh()
        self._edited()

    def origin_to_stage(self) -> None:
        pos = self.stage_position()
        if self.chip is None:
            return
        if pos is None:
            return self._error("the stage position is not known")
        self.set_origin(*pos)

    def _linear_edited(self, k: int, v: float) -> None:
        c = self.chip
        if c is None or self._filling:
            return
        g = self.measured(c.name)
        if g is not None:
            if self.confirm() and QtWidgets.QMessageBox.question(
                    self, "Chip", f"{c.name} is aligned (Global Align).  Replace its measured map with typed "
                    "values?") != QtWidgets.QMessageBox.Yes:
                self.refresh()
                return
            # start from the measured map: its origin, rotation, scale and shear
            c.rotation_mrad, c.scale, c.shear_mrad = self.params()
            c.origin = tuple(float(x) for x in g.offset)
            self.forget(c.name)
        if k == 0:
            c.rotation_mrad = v
        elif k == 1:
            c.scale = v
        else:
            c.shear_mrad = v
        self.refresh()
        self._edited()

    # ---------------------------------------------------------------- focus
    def _mode(self, mode: str) -> None:
        h = self.chip.height if self.chip is not None else None
        if h is None or self._filling or h.mode == mode:
            return
        h.mode = mode
        self.refresh()
        self._edited()

    def _wd_typed(self, v) -> None:
        if self.chip is None or self._filling:
            return
        h = self.chip.height
        h.wd_mm = float(v) or None  # 0: not set
        if h.wd_mm is not None and h.z_um is None:  # typed: taken as focused at Z_cal
            h.z_um = self.z_cal(self.chip.name)
        self._info()
        self._edited()

    def _here(self):
        """(x, y, z, wd) now – or None (the reason in the message)."""
        pos, z, wd = self.stage_position(), self.stage_z(), self.wd()
        if pos is None or z is None:
            self._error("the stage position is not known (microscope not connected?)")
            return None
        if wd is None:
            self._error("the working distance is not known (microscope not connected?)")
            return None
        return float(pos[0]), float(pos[1]), float(z), float(wd)

    def record_single(self) -> None:
        """Set: the WD in focus now, at the stage Z now."""
        here = self._here()
        if here is None:
            return
        self.chip.height.z_um = here[2]
        self.wd_value.setValue(round(here[3], 4))  # (→ _wd_typed)
        self._wd_typed(round(here[3], 4))

    def record_point(self) -> None:
        """Record here: the selected point's WD when the stage is at it, else a new point."""
        here = self._here()
        if here is None:
            return
        h = self.chip.height
        c = self.to_ccs(self.chip.name, (here[0], here[1]))
        h.z_um = here[2]
        r = _selected_row(self.table)
        if 0 <= r < len(h.points) and math.hypot(h.points[r][0] - c[0], h.points[r][1] - c[1]) <= self.SAME_POINT_UM:
            h.points[r] = (h.points[r][0], h.points[r][1], round(here[3], 4))
        else:
            h.points.append((float(c[0]), float(c[1]), round(here[3], 4)))
            r = len(h.points) - 1
        self._fill_points()
        self.table.selectRow(r)
        self._info()
        self._edited()

    def add_point(self, ccs) -> None:
        """Click & Select: a map point at CCS *ccs*, at the WD in focus now (else the last point's / the typed one)."""
        h = self.chip.height
        wd = self.wd()
        if wd is None:
            wd = h.points[-1][2] if h.points else self.wd_value.value()
        if h.z_um is None:
            h.z_um = self.z_cal(self.chip.name)
        h.points.append((round(float(ccs[0]), 3), round(float(ccs[1]), 3), round(float(wd), 4)))
        self._fill_points()
        self.table.selectRow(len(h.points) - 1)
        self._info()
        self._edited()

    def _fill_points(self) -> None:
        h = self.chip.height
        self.table.blockSignals(True)
        self.table.setRowCount(len(h.points))
        for r, pt in enumerate(h.points):
            for k, v in enumerate(pt):
                self.table.setItem(r, k, QtWidgets.QTableWidgetItem(f"{v:.2f}" if k < 2 else f"{v:.4f}"))
        self.table.blockSignals(False)

    def _points_edited(self, *_):
        out = []
        try:
            for r in range(self.table.rowCount()):
                out.append(tuple(float(self.table.item(r, k).text()) for k in range(3)))
        except (ValueError, AttributeError):
            return self._error("a point is X, Y in µm and the WD in mm")
        h = self.chip.height
        h.points = out
        if h.z_um is None:
            h.z_um = self.z_cal(self.chip.name)
        self._info()
        self._edited()

    def delete_point(self) -> None:
        r = _selected_row(self.table)
        h = self.chip.height
        if 0 <= r < len(h.points):
            del h.points[r]
            self._fill_points()
            self._info()
            self._edited()

    def goto_point(self) -> None:
        r = _selected_row(self.table)
        h = self.chip.height
        if not 0 <= r < len(h.points):
            return self._error("select a point in the table")
        x, y, wd = h.points[r]
        scs = self.to_scs(self.chip.name, (x, y))
        self.gotoRequested.emit(float(scs[0]), float(scs[1]), self.z_cal(self.chip.name), float(wd))

    def _info(self) -> None:
        c = self.chip
        if c is None:
            return
        h = c.height
        txt = h.describe()
        centres = self.field_centres(c.name)
        wds = [w for w in (h.wd_at(p) for p in centres) if w is not None]
        if wds:
            txt += f" · WD over the {len(wds)} field(s): {min(wds):.4f} … {max(wds):.4f} mm"
        p = h.problem(self.z_cal(c.name), check_z=True)
        self.info.setText(cap(txt) + (f"\n⚠ {cap(p)}" if p else ""))
        self.info.setStyleSheet("color:#fb4" if p else "color:#9aa")


def mag_combo(value, setter=None) -> QtWidgets.QComboBox:
    """The SEM's permitted magnifications; a value off the list is shown as such until replaced."""
    c = QtWidgets.QComboBox()
    for m in MAGNIFICATIONS:
        c.addItem(f"×{m:,}", m)
    i = c.findData(value)
    if i < 0:
        c.addItem(f"×{value:g} (not permitted)", value)
        i = c.count() - 1
    c.setCurrentIndex(i)
    c.setMaxVisibleItems(20)
    if setter is not None:
        c.currentIndexChanged.connect(lambda _: setter(c.currentData()))
    return c


def _layers_text(layers) -> str:
    if layers is None:
        return ""
    return ", ".join(f"{x[0]}/{x[1]}" if isinstance(x, (tuple, list)) else str(x) for x in layers)


def _parse_layers(text: str):
    text = text.strip()
    if not text:
        return None
    out = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "/" in part:
            a, b = part.split("/", 1)
            out.append((int(a), int(b)))
        else:
            out.append(int(part))
    return out


# ====================================================================== op editor
class OpEditor(QtWidgets.QWidget):
    """Form for an Exposure (:meth:`set_op`) or a Field setting (:meth:`set_field`: its Beam setting,
    Beam calibration and Beam current, each in a group of its own – a *compact* editor
    each); edits apply at once (``changed``).

    The window sets the providers: ``presets()`` (beam preset names | None), ``positions()``
    ({name: StagePosition}), ``top_cells(path)``, ``dose_text(op)`` (the doses per layer),
    ``local_fields(op)`` (the field name of each Local marker | None), ``current_for(op)`` ((current
    pA, measured) in force at that step), ``fields_info(op)`` (text about the Exposure's fields and
    markers), ``field_centres(op)`` (CCS centres of its fields), ``field_sizes()`` ([FieldSize]) and
    ``stored_beamcal(field_size)`` (the beam calibration stored for a field size | None)."""

    PROVIDERS = ("presets", "positions", "top_cells", "dose_text", "local_fields", "current_for", "plan_of",
                 "fields_info", "field_centres", "field_sizes", "stored_beamcal")

    changed = QtCore.Signal()
    pickGdsRequested = QtCore.Signal()
    reloadGdsRequested = QtCore.Signal()
    #: pick markers on the plot: ("global", k) one Global marker, ("global_all", -1) all in turn, ("local", -1)
    #: Local markers added one per click, ("local_replace", r) a new position of Local marker r
    pickMarkersRequested = QtCore.Signal(str, int)

    def __init__(self, parent=None, compact: bool = False):
        super().__init__(parent)
        self.op: Operation | None = None
        self.fset = None  # the Field setting shown (set_field)
        self.subs: dict = {}  # its editors: column / beamcal / current
        self.compact = compact  # a Field setting's step: no title, no label
        self.schedule = None  # the schedule of the op
        self.presets = lambda: None
        self.positions = lambda: {}
        self.top_cells = lambda path: []
        self.dose_text = lambda op: ""
        self.local_fields = lambda op: []
        self.current_for = lambda op: (0.0, False)
        self.plan_of = lambda op: None  # (op) -> its StepPlan | None (dwell, beam time)
        self.fields_info = lambda op: ""
        self.field_centres = lambda op: []
        self.field_sizes = lambda: []
        self.stored_beamcal = lambda field_size: None
        self.readout = None
        self.info = None
        self.lay = QtWidgets.QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0) if compact else self.lay.setContentsMargins(4, 4, 4, 4)
        self.title = QtWidgets.QLabel("(No step selected)")
        self.title.setStyleSheet("font-weight:bold")
        self.title.setVisible(not compact)
        self.lay.addWidget(self.title)
        self.body = QtWidgets.QWidget()
        self.lay.addWidget(self.body)
        self.msg = QtWidgets.QLabel()
        self.msg.setStyleSheet("color:#f88")
        self.msg.setWordWrap(True)
        self.lay.addWidget(self.msg)

    # ---------------------------------------------------------------- helpers
    def _set(self, name, value, rebuild: bool = False) -> None:
        if self.op is not None and getattr(self.op, name) != value:
            setattr(self.op, name, value)
            self.changed.emit()
            if rebuild:
                self._rebuild()

    def _rebuild(self) -> None:
        QtCore.QTimer.singleShot(0, lambda op=self.op: self.set_op(op) if op is self.op else None)

    def _spin_for(self, form, label, name, **kw):
        s = _spin(getattr(self.op, name), **kw)
        s.valueChanged.connect(lambda v, n=name: self._set(n, float(v)))
        form.addRow(label, s)
        return s

    def refresh_info(self) -> None:
        if self.info is not None and isinstance(self.op, Exposure):
            self.info.setText(cap(self.fields_info(self.op)))
        self._local_fields()
        self._readout()

    def _local_fields(self) -> None:
        """The field each Local marker is assigned to (the table's last column; — : not used)."""
        t = getattr(self, "local_table", None)
        if t is None or not isinstance(self.op, Exposure):
            return
        try:
            if t.rowCount() != len(self.op.local_markers):
                return
        except RuntimeError:  # the table was deleted (the editor rebuilt)
            return
        names = list(self.local_fields(self.op))
        t.blockSignals(True)
        for r in range(t.rowCount()):
            it = t.item(r, 2)
            if it is None:
                continue
            name = names[r] if r < len(names) else None
            it.setText(name or "—")
            it.setForeground(QtGui.QBrush(QtGui.QColor("#ddd" if name else "#f88")))
            it.setToolTip("" if name else "not used: in no field's field of view, only in the Global Align "
                          "field, or its field has another marker (see the warnings)")
        t.blockSignals(False)

    def _clear(self) -> None:
        self.op = None
        self.fset = None
        self.subs = {}
        self.readout = None
        self.info = None
        self.local_table = None
        self.stored = None
        self.msg.clear()
        self.body.setParent(None)
        self.body.deleteLater()
        self.body = QtWidgets.QWidget()
        self.lay.insertWidget(1, self.body)

    def set_op(self, op: Operation | None) -> None:
        self._clear()
        if op is None:
            self.title.setText("(No step selected)")
            return
        self.op = op
        self.title.setText(op.TITLE)
        v = QtWidgets.QVBoxLayout(self.body)
        v.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QFormLayout()
        v.addLayout(top)
        if isinstance(op, Exposure):
            lab = QtWidgets.QLineEdit(op.label)
            lab.setPlaceholderText("(optional)")
            lab.editingFinished.connect(lambda: self._set("label", lab.text()))
            top.addRow("Label", lab)
            en = QtWidgets.QCheckBox("Enabled")
            en.setChecked(op.enabled)
            en.toggled.connect(lambda on: self._set("enabled", bool(on)))
            top.addRow(en)
            self._exposure(v)
        elif isinstance(op, ColumnSetting):
            self._column(top)
        elif isinstance(op, BeamCalibrationStep):
            self._beamcal(top)
        elif isinstance(op, BeamCurrentStep):
            self._beam_current(top)
        capitalize_texts(self.body)

    def set_field(self, fset) -> None:
        """A Field setting: its three steps, each in a group (the field size is chosen in the tree)."""
        self._clear()
        self.fset = fset
        self.op = fset.column
        self.title.setText(f"Field setting: {fset.field_size or '?'}")
        v = QtWidgets.QVBoxLayout(self.body)
        v.setContentsMargins(0, 0, 0, 0)
        for key, title, op in (("column", "Beam setting", fset.column), ("beamcal", "Beam calibration", fset.beamcal),
                               ("current", "Beam current", fset.current)):
            g = QtWidgets.QGroupBox(title)
            gl = QtWidgets.QVBoxLayout(g)
            sub = OpEditor(compact=True)
            for name in self.PROVIDERS:
                setattr(sub, name, getattr(self, name))
            sub.schedule = self.schedule
            sub.set_op(op)
            sub.changed.connect(self.changed.emit)
            gl.addWidget(sub)
            v.addWidget(g)
            self.subs[key] = sub
        capitalize_texts(self.body)

    # ---------------------------------------------------------------- column
    def _cfg(self, name, value) -> None:
        """Set a field of the step's calibration config."""
        if self.op is not None and getattr(self.op.config, name) != value:
            setattr(self.op.config, name, value)
            self.changed.emit()

    def _cfg_spin(self, form, label, name, scale=1.0, **kw):
        s = _spin(getattr(self.op.config, name) * scale, **kw)
        s.valueChanged.connect(lambda v, n=name: self._cfg(n, float(v) / scale))
        form.addRow(label, s)
        return s

    def _int_spin(self, form, label, name, lo, hi, step=1, suffix=""):
        s = QtWidgets.QSpinBox()
        s.setRange(lo, hi)
        s.setSingleStep(step)
        s.setSuffix(suffix)
        s.setValue(int(getattr(self.op.config, name)))
        s.setKeyboardTracking(False)
        s.valueChanged.connect(lambda v, n=name: self._cfg(n, int(v)))
        form.addRow(label, s)
        return s

    def _step_switch(self, f, text: str, on: bool, tip: str, setter):
        """The first row of a Field setting's step: a check box turning it on / off; returns the form the
        step's own rows go to (enabled with it)."""
        cb = QtWidgets.QCheckBox(text)
        cb.setChecked(on)
        cb.setToolTip(tip)
        f.addRow(cb)
        inner = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(inner)
        form.setContentsMargins(0, 0, 0, 0)
        inner.setEnabled(on)
        f.addRow(inner)

        def toggled(v):
            inner.setEnabled(bool(v))
            setter(bool(v))

        cb.toggled.connect(toggled)
        self.switch = cb
        self.outer_form = f
        return form

    def _step_mode(self, f, label: str, modes: dict, mode: str, tip: str, shown) -> QtWidgets.QFormLayout:
        """The first row of a Field setting's step: its mode (a combo box of *modes*); returns the form the
        step's own rows go to – shown while ``shown(mode)``."""
        cb = QtWidgets.QComboBox()
        for key, text in modes.items():
            cb.addItem(text, key)
        cb.setCurrentIndex(max(0, cb.findData(mode)))
        cb.setToolTip(tip)
        f.addRow(label, cb)
        inner = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(inner)
        form.setContentsMargins(0, 0, 0, 0)
        inner.setVisible(bool(shown(mode)))
        f.addRow(inner)

        def changed(_):
            m = cb.currentData()
            self._set("mode", m)
            inner.setVisible(bool(shown(m)))

        cb.currentIndexChanged.connect(changed)
        self.mode_combo = cb
        self.outer_form = f
        return form

    def _beamcal(self, f) -> None:
        op = self.op
        f = self._step_mode(
            f, "Beam calibration", BEAMCAL_MODES, op.mode,
            "Off (identity): the nominal beam – scale 1, no shear, no distortion.\n"
            "Measure: on the calibration sample (Stage positions; the stage at Z_cal), focused, then – "
            "when the chips have heights – Z moved and focused again until the beam is in focus at their "
            "WD (the mean of their WDs); the stage goes back to Z_cal afterwards.  One image of its square grid "
            "over the whole field of view, at ≤ 0.1 µm pixels (5000 × 5000 for a 500 µm field).  The fit gives "
            "the beam's X / Y scale, shear and every third-order distortion term (radial, spiral, 2-fold, "
            "4-fold); valid for the field size, at any WD.  A failure asks: Retry, Use Off (identity), or Abort.\n"
            "Use stored: the calibration stored for the field size, nothing done at the sample (none stored: the "
            "run does not start).",
            lambda m: m == "measure")
        self.mode_combo.currentIndexChanged.connect(lambda _: self._stored_text())
        self._int_spin(f, "Image", "pixels", 200, 20000, 500, " px across")
        self._cfg_spin(f, "Grid pitch", "pitch_um", lo=0.05, hi=100, decimals=3, suffix=" µm", step=0.1)
        self._int_spin(f, "Frames averaged", "frames", 1, 64)
        self._cfg_spin(f, "Refuse a fit worse than", "max_rms_um", 1e3, lo=1, hi=5000, decimals=0, suffix=" nm",
                       step=10)
        self._cfg_spin(f, "Low-pass", "filter_periods", lo=0.5, hi=20, decimals=1, suffix=" periods", step=0.5)
        from ..beamcal import BEAMCAL_SPEEDS, image_time_s
        from ...imaging.engine.settings import speed_by_name

        sc = QtWidgets.QComboBox()
        for name in BEAMCAL_SPEEDS:
            sc.addItem(speed_by_name(name).label(), name)
        sc.setCurrentIndex(max(0, sc.findData(op.config.speed)))
        sc.setToolTip("the scan speed of the grid image (easyEBL's scan presets: the pixel dwell)")
        self.speed_combo = sc
        self.image_time = QtWidgets.QLabel()
        self.image_time.setStyleSheet("color:#9aa")

        def show_time(*_):
            c = self.op.config
            try:
                t = image_time_s(c.pixels, c.frames, c.speed)
                self.image_time.setText(f"≈ {t / 60:.1f} min" if t >= 60 else f"≈ {t:.0f} s")
            except Exception:  # noqa: BLE001
                self.image_time.setText("")

        sc.currentIndexChanged.connect(lambda _: (self._cfg("speed", sc.currentData()), show_time()))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(sc, 1)
        row.addWidget(self.image_time)
        f.addRow("Scan speed", row)
        for w in self.body.findChildren(QtWidgets.QSpinBox):  # pixels / frames change the time too
            w.valueChanged.connect(show_time)
        show_time()
        mm = mag_combo(op.config.focus_magnification, lambda m: self._cfg("focus_magnification", int(m)))
        mm.setToolTip("each focus, automatic or by hand: zoomed in on the grid at this magnification (then at the chips' WD – it "
                      "should be close); the WD found is the one the beam is calibrated at")
        self.focus_mag = mm
        f.addRow("Focus by hand at", mm)
        it = self._int_spin(f, "Focus tries at the chips' WD", "focus_iterations", 1, 20)
        it.setToolTip("Z moved and focused again this many times to bring the focus to the chips' WD (within depth "
                      "of focus / 4, at least 4 fine-focus steps); more: you are asked to focus by hand, then it "
                      "goes on")
        self.focus_tries = it
        af = QtWidgets.QCheckBox("Use autofocus and auto stigmation")
        af.setToolTip("the first focus: auto focus within ±1 mm of WD, auto stigmation over the whole range, the "
                      "focus again.  Each later one (at the chips' WD): auto focus within ±0.3 mm, and auto "
                      "stigmation only when the sharpness is more than 10 % below the first one's.  When one "
                      "finds no peak you focus by hand.  Off: every focus by hand")
        af.setChecked(bool(op.config.auto_focus))
        af.toggled.connect(lambda on: self._cfg("auto_focus", bool(on)))
        self.auto_focus = af
        f.addRow(af)
        sk = self._cfg_spin(f, "Skip the left edge", "skip_left_um", lo=0, hi=1000, decimals=1, suffix=" µm", step=5)
        sk.setToolTip("the strip at the image's left edge left out of the fit and of the residuals: every line "
                      "starts there right after the flyback, while the deflection is still settling")
        self.skip_left = sk
        self.stored = QtWidgets.QLabel()
        self.stored.setWordWrap(True)
        self.outer_form.addRow(self.stored)  # shown also when the step is off
        self._stored_text()

    def _beam_current(self, f) -> None:
        op = self.op
        f0 = f
        cs = _spin(op.current_pa, 0, 1e6, 2, " pA", 10)  # (its row below the mode)
        f = self._step_mode(
            f, "Beam current", CURRENT_MODES, op.mode,
            "The beam current the following Exposures calculate their dwell from.\n"
            "Use typed value: the beam current below.\n"
            "Measure at centre: the stage goes to the Faraday cup's X / Y (Stage positions; Z is not moved), one "
            "image finds the cup's centre, the beam is parked there and the picoammeter read.  A failure asks: "
            "Retry, Use the typed value, or Abort.\n"
            "Measure beam current map: measured at the centre, then mapped across the field (saved for the field "
            "size); the dwell is corrected point by point.  A failed map asks: Retry, Use the centre current "
            "without a map, or Abort.\n"
            "Use saved map and measure at centre: measured at the centre, the map saved for the field size "
            "corrects the dwell (none saved: the run does not start).",
            lambda m: m != "typed")
        cs.setSpecialValueText("Not set")
        cs.setToolTip("The beam current typed: Use typed value – the Exposures' dwell at run time; measuring – the "
                      "reference the Exposures are planned with until the step has measured one, and the fallback "
                      "when the measurement fails")
        cs.valueChanged.connect(lambda val: self._set("current_pa", float(val)))
        self.current_field = cs
        f0.insertRow(f0.rowCount() - 1, "Typed value", cs)  # (always: the reference and the fallback)
        s = _spin(op.view_um or 0.0, 0, 5000, 1, " µm", 5)
        s.setSpecialValueText("Full field")
        s.setToolTip("width of the image the cup is found in (the cup must be fully inside); lowest: the full "
                     "field of the field size")
        s.valueChanged.connect(lambda v: self._set("view_um", float(v) if v > 0 else None))
        self.cup_width = s
        f.addRow("Image width", s)
        px = QtWidgets.QSpinBox()
        px.setRange(16, 4096)
        px.setValue(op.pixels)
        px.setSuffix(" px")
        px.setKeyboardTracking(False)
        px.valueChanged.connect(lambda v: self._set("pixels", int(v)))
        f.addRow("Image", px)
        st = _spin(op.settle_s, 0, 60, 2, " s", 0.1)
        st.valueChanged.connect(lambda v: self._set("settle_s", float(v)))
        f.addRow("Settle", st)
        n = QtWidgets.QSpinBox()
        n.setRange(1, 1000)
        n.setValue(op.samples)
        n.setKeyboardTracking(False)
        n.valueChanged.connect(lambda v: self._set("samples", int(v)))
        f.addRow("Readings averaged", n)
        fc = next((p for p in (self.positions() or {}).values() if getattr(p, "role", "") == "faraday"), None)
        lab = QtWidgets.QLabel(f"Faraday cup at ({fc.x:.1f}, {fc.y:.1f}) µm" if fc is not None
                               else "The Faraday cup's position is not recorded (Stage positions)")
        lab.setStyleSheet("color:#9aa" if fc is not None else "color:#f88")
        f.addRow(lab)
        self._current_map(f)

    def _current_map(self, f) -> None:
        """The map's settings (*f*; shown with Measure beam current map): the grid, its extent and the
        images' pixels."""
        op = self.op
        g = QtWidgets.QGroupBox("Map (across the field)")
        g.setToolTip("the stage moves the Faraday cup to an nx × ny grid of points of the field; at each a full-field "
                     "image finds it (or you click its centre) and the current is read there.  The following "
                     "Exposures' dwell is corrected point by point by the current there against the centre's, in "
                     "whole samples (the point step stays)")
        g.setVisible(op.mode == "map")
        self.mode_combo.currentIndexChanged.connect(lambda _: g.setVisible(self.op.mode == "map"))
        self.map_group = g
        mf = QtWidgets.QFormLayout(g)
        row = QtWidgets.QHBoxLayout()
        spins = []
        for k, name in enumerate(("x", "y")):
            s = QtWidgets.QSpinBox()
            s.setRange(2, 20)
            s.setValue(op.map_n[k])
            s.setPrefix(f"{name} ")
            s.setKeyboardTracking(False)
            spins.append(s)
            row.addWidget(s)
        self.map_nx, self.map_ny = spins
        for s in spins:
            s.valueChanged.connect(lambda *_: self._set("map_n", (spins[0].value(), spins[1].value())))
        mf.addRow("Points", row)
        ex = _spin(op.map_extent * 100.0, 10, 100, 0, " %", 5)
        ex.setToolTip("the outer points' spacing, as a fraction of the field (100 %: at the field's edges)")
        ex.valueChanged.connect(lambda v: self._set("map_extent", float(v) / 100.0))
        self.map_extent = ex
        mf.addRow("Extent", ex)
        mp = QtWidgets.QSpinBox()
        mp.setRange(16, 4096)
        mp.setValue(op.map_pixels)
        mp.setSuffix(" px")
        mp.setKeyboardTracking(False)
        mp.setToolTip("the full-field image the cup is found in at each point")
        mp.valueChanged.connect(lambda v: self._set("map_pixels", int(v)))
        mf.addRow("Image", mp)
        f.addRow(g)

    def _stored_text(self) -> None:
        """What is stored for the Field setting's field size (and what the step will do)."""
        for sub in self.subs.values():
            sub._stored_text()
        lab = getattr(self, "stored", None)
        if lab is None or not isinstance(self.op, BeamCalibrationStep):
            return
        try:
            lab.text()
        except RuntimeError:  # deleted (the editor rebuilt)
            return
        f = self.schedule.field_of(self.op) if self.schedule is not None else None
        fs = f.field_size if f is not None else ""
        bc = self.stored_beamcal(fs)
        mode = self.op.mode
        if not fs:
            text, col = "no field size chosen", "#fb4"
        elif mode == "off":
            text, col = "the identity (the nominal beam) is used – nothing stored is used", "#9aa"
        elif bc is None:
            text, col = ((f"none stored for field size {fs}: the step measures one", "#9aa") if mode == "measure" else
                         (f"none stored for field size {fs}: the run will not start – measure one, or type it "
                          "(Field sizes…)", "#f88"))
        else:
            text = (f"stored for field size {fs} ({bc.created.replace('T', ' ')}): {bc.describe()}"
                    + (" – used, nothing measured" if mode == "stored" else " – not used: the step measures a new one"))
            col = "#5d5" if mode == "stored" else "#9aa"
        lab.setText(cap(text))
        lab.setStyleSheet(f"color:{col}")

    def _column(self, f) -> None:
        """A Field setting's Beam setting: the beam preset recalled (or the beam kept as it is)."""
        op = self.op
        f = self._step_switch(f, "Recall a beam preset", op.set_beam,
                              "a beam preset of the microscope module (Microscope → Beam presets…); off: the beam "
                              "is kept as it is", lambda on: self._set("set_beam", on))
        pr = QtWidgets.QComboBox()
        pr.addItem("Keep as is", KEEP_AS_IS)
        for n in self.presets() or []:
            pr.addItem(n, n)
        if op.preset and pr.findData(op.preset) < 0:
            pr.addItem(f"{op.preset} (unknown)", op.preset)
        pr.setCurrentIndex(max(0, pr.findData(op.preset)))
        pr.currentIndexChanged.connect(lambda _: self._set("preset", pr.currentData()))
        self.preset_combo = pr
        f.addRow("Beam preset", pr)

    # ---------------------------------------------------------------- exposure
    def _exposure(self, v) -> None:
        op = self.op

        # --- GDS (the chip: its place in the schedule tree)
        g = QtWidgets.QGroupBox("Pattern (GDS top level = CCS − offset; one field per top-level cell)")
        f = QtWidgets.QFormLayout(g)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton(os.path.basename(op.path) if op.path else "Choose GDS file…")
        b.setToolTip(op.path or "No file: the step aligns only")
        b.setProperty("verbatim", bool(op.path))  # a file name
        b.clicked.connect(self.pickGdsRequested.emit)
        row.addWidget(b, 1)
        if op.path:
            rl = QtWidgets.QToolButton(text="⟳", toolTip="reload the GDS file from disk (after it was changed)")
            rl.clicked.connect(self.reloadGdsRequested.emit)
            row.addWidget(rl)
            self.b_reload = rl
            clr = QtWidgets.QToolButton(text="×", toolTip="no GDS file (alignment only)")
            clr.clicked.connect(lambda: self._set("path", "", rebuild=True))
            row.addWidget(clr)
        f.addRow("File", row)
        if op.path:
            top = QtWidgets.QComboBox()
            top.addItem("(The only top-level cell)", "")
            try:
                names = self.top_cells(op.path)
            except Exception as e:  # noqa: BLE001
                names = []
                self.msg.setText(cap(f"{type(e).__name__}: {e}"))
            for n in names:
                top.addItem(n, n)
            if op.top and top.findData(op.top) < 0:
                top.addItem(op.top, op.top)
            top.setCurrentIndex(max(0, top.findData(op.top)))
            top.currentIndexChanged.connect(lambda _: self._set("top", top.currentData() or ""))
            f.addRow("Top cell", top)
            lay_ed = QtWidgets.QLineEdit(_layers_text(op.layers))
            lay_ed.setPlaceholderText("all layers (e.g. 1/0, 2)")
            lay_ed.editingFinished.connect(lambda: self._set_layers(lay_ed.text()))
            f.addRow("Layers", lay_ed)
        f.addRow("Offset (GDS origin in CCS)", _pair(*op.offset, lambda p: self._set("offset", p)))
        if op.path:
            from ..schedule import FIELD_PLACEMENTS

            fp = QtWidgets.QComboBox()
            for mode, label in FIELD_PLACEMENTS.items():
                fp.addItem(label, mode)
            fp.setCurrentIndex(max(0, fp.findData(op.field_placement)))
            fp.setToolTip("where the field's centre (where the stage goes) lies on each cell.  Cell center: where the "
                          "cell is placed plus the middle of its bounding box, with all its layers – the same for "
                          "every choice of layers.  Bounding-box center: of the chosen layers only.")
            fp.currentIndexChanged.connect(lambda _: self._set("field_placement", fp.currentData()))
            self.field_placement = fp
            f.addRow("Field placement", fp)
            self.order = QtWidgets.QComboBox()
            for mode, label in ORDERS.items():
                self.order.addItem(label, mode)
                self.order.setItemData(self.order.count() - 1, ORDER_TIPS[mode], QtCore.Qt.ToolTipRole)
            self.order.setCurrentIndex(max(0, self.order.findData(op.order)))
            self.order.setToolTip("the order the shapes of each field are written in")
            self.order.currentIndexChanged.connect(lambda _: self._set("order", self.order.currentData()))
            f.addRow("Writing order", self.order)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color:#9aa")
        f.addRow(self.info)
        v.addWidget(g)

        # --- dose
        if op.path:
            g = QtWidgets.QGroupBox("Dose")
            f = QtWidgets.QFormLayout(g)
            self.readout = QtWidgets.QLabel()
            self.readout.setWordWrap(True)
            self.readout.setStyleSheet("color:#9aa")
            self.dose_label = QtWidgets.QLabel(self.dose_text(op))
            self.dose_label.setWordWrap(True)
            self.dose_label.setToolTip("decided per layer from the GDS datatypes: a layer of datatype 0 only is "
                                       "uniform (factor 1); otherwise factor = datatype / 1000 (2/500 → 0.500); "
                                       "datatype 0 on such a layer is dose 0 (not written)")
            f.addRow("Dose factor", self.dose_label)
            d = self._spin_for(f, "Dose", "dose_uC_cm2", lo=0.001, hi=1e6, decimals=2, suffix=" µC/cm²", step=10)
            d.setToolTip("area dose (× the dose factor of the GDS datatype); the dwell per point is calculated from "
                         "the beam current: dwell = dose · step² / I")
            st = self._spin_for(f, "Point step", "step_nm", lo=0.1, hi=1e5, decimals=2, suffix=" nm", step=1)
            d.valueChanged.connect(self._readout)
            st.valueChanged.connect(self._readout)
            f.addRow(self.readout)
            self._readout()
            v.addWidget(g)
            self._array(v)

        # --- global align
        g = QtWidgets.QGroupBox("Global Align (CCS markers, all in one field: written first)")
        g.setCheckable(True)
        g.setChecked(op.global_align)
        g.toggled.connect(self._toggle_global)
        f = QtWidgets.QFormLayout(g)
        if op.global_align:
            n = QtWidgets.QSpinBox()
            n.setRange(2, 4)
            n.setValue(max(2, min(4, len(op.global_markers))))
            n.valueChanged.connect(self._marker_count)
            f.addRow("Markers", n)
            for k, mk in enumerate(op.global_markers):
                row = QtWidgets.QHBoxLayout()
                row.addWidget(_pair(*mk, lambda p, k=k: self._set_marker(k, p)), 1)
                b = QtWidgets.QPushButton("Pick")
                b.setToolTip("click a polygon corner or centre of the GDS on the plot (any layer)")
                b.clicked.connect(lambda _=False, k=k: self.pickMarkersRequested.emit("global", k))
                row.addWidget(b)
                f.addRow(f"Marker {k + 1}", row)
            b = QtWidgets.QPushButton("Pick all on the plot…")
            b.setToolTip("marker 1, 2, … in turn: click a polygon corner or centre of the GDS (any layer)")
            b.clicked.connect(lambda: self.pickMarkersRequested.emit("global_all", -1))
            self.b_pick_global = b
            f.addRow(b)
            f.addRow(QtWidgets.QLabel("2 markers: rotation, scale, shift · 3–4: affine (scale and shear too)"))
        v.addWidget(g)

        # --- local markers
        g = QtWidgets.QGroupBox("Local markers (CCS, at most one per field: a shift for that field)")
        g.setCheckable(True)
        g.setChecked(op.local_align)
        g.toggled.connect(lambda on: self._set("local_align", bool(on), rebuild=True))
        lv = QtWidgets.QVBoxLayout(g)
        if op.local_align:
            t = _table(["X (µm)", "Y (µm)", "field"])
            t.setRowCount(len(op.local_markers))
            for r, m in enumerate(op.local_markers):
                t.setItem(r, 0, QtWidgets.QTableWidgetItem(f"{m[0]:g}"))
                t.setItem(r, 1, QtWidgets.QTableWidgetItem(f"{m[1]:g}"))
                it = QtWidgets.QTableWidgetItem()
                it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
                t.setItem(r, 2, it)
            t.setMinimumHeight(110)
            t.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)  # Remove: one or several
            t.itemChanged.connect(lambda it, t=t: self._local_edited(t))
            t.itemSelectionChanged.connect(self._local_buttons)
            self.local_table = t
            self._local_fields()
            lv.addWidget(t)
            h = QtWidgets.QHBoxLayout()
            b_add = QtWidgets.QPushButton("Add manually")
            b_add.setToolTip("a new row (0, 0): type its X and Y")
            b_add.clicked.connect(self.local_add_manually)
            b_pick = QtWidgets.QPushButton("Pick && Add")
            b_pick.setToolTip("each click on a polygon corner or centre of the GDS (any layer) adds a marker; "
                              "Shift-click: the point itself; Esc: done")
            b_pick.clicked.connect(lambda: self.pickMarkersRequested.emit("local", -1))
            b_rep = QtWidgets.QPushButton("Pick && Replace")
            b_rep.setToolTip("click on the plot: the new position of the selected marker")
            b_rep.clicked.connect(self._local_pick_replace)
            b_del = QtWidgets.QPushButton("Remove")
            b_del.setToolTip("remove the selected marker(s)")
            b_del.clicked.connect(lambda: self.local_remove(self._local_rows()))
            self.b_local_add, self.b_pick_local, self.b_local_replace, self.b_local_remove = b_add, b_pick, b_rep, b_del
            for w in (b_add, b_pick, b_rep, b_del):
                h.addWidget(w)
            lv.addLayout(h)
            self._local_buttons()
        v.addWidget(g)
        g = QtWidgets.QFormLayout()
        if op.global_align or op.local_align:
            self._spin_for(g, "Marker view", "view_um", lo=0.01, hi=1e5)
        if op.global_align:
            t = self._spin_for(g, "Alignment tolerance", "align_tolerance_um", lo=0.001, hi=100, step=0.1)
            t.setToolTip("the Global Align markers are measured twice (1 → 2 → 1 → 2): the two passes must agree "
                         "within this, else repeat / continue / abort")
        v.addLayout(g)
        self.refresh_info()

    def _array(self, v) -> None:
        """The optional Array group: nx × ny copies, their shift and dose factor increment."""
        op = self.op
        g = QtWidgets.QGroupBox("Array (copies of the pattern, the dose factor stepped)")
        g.setCheckable(True)
        g.setChecked(op.array)
        g.toggled.connect(lambda on: self._set("array", bool(on), rebuild=True))
        self.array_group = g
        v.addWidget(g)
        if not op.array:
            return
        f = QtWidgets.QFormLayout(g)
        row = QtWidgets.QHBoxLayout()
        spins = []
        for k, name in enumerate(("x", "y")):
            s = QtWidgets.QSpinBox()
            s.setRange(1, 1000)
            s.setValue(op.array_n[k])
            s.setPrefix(f"{name} ")
            s.setKeyboardTracking(False)
            spins.append(s)
            row.addWidget(s)
        self.array_nx, self.array_ny = spins

        def set_n(*_):
            self._set("array_n", (spins[0].value(), spins[1].value()))
            show()

        for s in spins:
            s.valueChanged.connect(set_n)
        f.addRow("Copies", row)
        f.addRow("Shift (dx, dy)", _pair(*op.array_pitch, lambda p: (self._set("array_pitch", p), show())))
        ds = _spin(op.array_dose_step, -10, 10, 3, "", 0.05)
        ds.setToolTip("copy (i, j) is written at dose factor 1 + (j·nx + i)·Δ (× the GDS datatype's factor); "
                      "copy (0, 0) first, X fastest")
        ds.valueChanged.connect(lambda val: (self._set("array_dose_step", float(val)), show()))
        self.array_step = ds
        f.addRow("Dose factor increment Δ", ds)
        sf = QtWidgets.QCheckBox("array within the same field (shapes cut at the field's edge)")
        sf.setChecked(op.array_same_field)
        sf.setToolTip("on: every field holds all the copies, the shapes clipped at the field's edge; off: each "
                      "copy is a field of its own (its own stage move, focus and Local marker)")
        sf.toggled.connect(lambda on: self._set("array_same_field", bool(on)))
        self.array_same = sf
        f.addRow(sf)
        ce = QtWidgets.QCheckBox("centre the array on the pattern (else copy (0, 0) stays where the GDS puts it)")
        ce.setChecked(op.array_centered)
        ce.toggled.connect(lambda on: self._set("array_centered", bool(on)))
        self.array_centre = ce
        f.addRow(ce)
        lab = QtWidgets.QLabel()
        lab.setWordWrap(True)
        self.array_info = lab
        f.addRow(lab)

        def show():
            o = self.op
            lo, hi = o.array_dose_factors()
            n = o.array_n[0] * o.array_n[1]
            lab.setText(cap(f"{n} copies, dose factor {lo:.3f} … {hi:.3f} ({o.dose_uC_cm2 * lo:.4g} … "
                        f"{o.dose_uC_cm2 * hi:.4g} µC/cm² before the GDS's factor)"))
            lab.setStyleSheet("color:#f88" if lo < 0 else "color:#9aa")

        show()

    def _readout(self, *_):
        op = self.op
        if isinstance(op, Exposure) and self.readout is not None:
            cur, measured = self.current_for(op)
            text = dose_readout(op.dose_uC_cm2, op.step_nm, cur, measured)
            p = self.plan_of(op)
            if p is not None and p.step_um is not None and p.samples:
                text += (f"; written: {p.samples} sample{'s' if p.samples != 1 else ''} = {p.dwell_s * 1e6:.4g} µs at "
                         f"{p.rate / 1e6:.4g} MS/s, point step {p.step_um * 1e3:.4g} nm (scaled from the nominal "
                         f"{op.step_nm:g} nm so the dose stays exact)")
            if p is not None and p.beam_time_s is not None:
                text += f"; beam time ≈ {format_duration(p.beam_time_s)} (exposure only: no stage, alignment "                         "or settling)"
            self.readout.setText(cap(text))
            self.readout.setStyleSheet("color:#9aa" if measured or cur > 0 else "color:#f88")

    def _set_layers(self, text: str) -> None:
        try:
            self._set("layers", _parse_layers(text))
            self.msg.clear()
        except ValueError:
            self.msg.setText(cap("layers: e.g. 1/0, 2 (layer/datatype, or a layer number)"))

    def _toggle_global(self, on: bool) -> None:
        op = self.op
        if op is None:
            return
        if on and len(op.global_markers) < 2:
            op.global_markers = (list(op.global_markers) + [(-10.0, -10.0), (10.0, 10.0)])[:2]
        self._set("global_align", bool(on), rebuild=True)

    def _marker_count(self, n: int) -> None:
        op = self.op
        mk = list(op.global_markers)
        defaults = [(-10.0, -10.0), (10.0, 10.0), (-10.0, 10.0), (10.0, -10.0)]
        while len(mk) < n:
            mk.append(defaults[len(mk)])
        op.global_markers = mk[:n]
        self.changed.emit()
        self._rebuild()

    def _set_marker(self, k: int, p) -> None:
        mk = list(self.op.global_markers)
        mk[k] = p
        self._set("global_markers", mk)

    def _local_edited(self, t) -> None:
        out = []
        try:
            for r in range(t.rowCount()):
                out.append((float(t.item(r, 0).text()), float(t.item(r, 1).text())))
        except (ValueError, AttributeError):
            self.msg.setText(cap("a local marker is (X, Y) in µm"))
            return
        self.msg.clear()
        self._set("local_markers", out)
        self.refresh_info()

    def _local_rows(self) -> list:
        """The selected rows of the Local marker table (else the current row; [] when none)."""
        t = getattr(self, "local_table", None)
        if t is None:
            return []
        rows = sorted({ix.row() for ix in t.selectionModel().selectedIndexes()})
        if not rows and 0 <= t.currentRow() < t.rowCount():
            rows = [t.currentRow()]
        return rows

    def _local_buttons(self) -> None:
        n = len(self._local_rows())
        self.b_local_remove.setEnabled(n > 0)
        self.b_local_replace.setEnabled(n == 1)

    def local_add_manually(self) -> None:
        """A new marker (0, 0) at the end of the table, its X cell open for typing."""
        self._set("local_markers", list(self.op.local_markers) + [(0.0, 0.0)])
        op = self.op
        self.set_op(op)
        t = self.local_table
        r = t.rowCount() - 1
        t.setCurrentCell(r, 0)
        t.editItem(t.item(r, 0))

    def local_remove(self, rows) -> None:
        """Remove the Local markers of table *rows*; the row after them is selected."""
        mk = list(self.op.local_markers)
        rows = sorted({r for r in rows if 0 <= r < len(mk)})
        if not rows:
            self.msg.setText(cap("select the marker(s) to remove in the table"))
            return
        self.msg.clear()
        for r in reversed(rows):
            del mk[r]
        self._set("local_markers", mk)
        self.set_op(self.op)
        if mk:
            self.local_table.selectRow(min(rows[0], len(mk) - 1))

    def _local_pick_replace(self) -> None:
        rows = self._local_rows()
        if len(rows) != 1:
            self.msg.setText(cap("select one marker to replace in the table"))
            return
        self.pickMarkersRequested.emit("local_replace", rows[0])


# ====================================================================== schedule
class _Item(QtWidgets.QTreeWidgetItem):
    """A row of the schedule tree: *kind* field | chip | exposure, *obj* the FieldSetting / Chip / Exposure."""

    def __init__(self, kind: str, obj):
        super().__init__()
        self.kind, self.obj = kind, obj


class ScheduleTab(QtWidgets.QWidget):
    """The schedule tree – Field settings (the field size chosen in the row), their chips, the chips'
    Exposures (numbered through the schedule) – with a Parameters column (a Field setting's beam
    current, a chip's focus, an Exposure's dose · dwell · point step), the editor of the selected row,
    the schedule settings and the run controls.

    Steps are addressed by their index in :attr:`Schedule.operations` (a Field setting's three steps
    show in its row)."""

    changed = QtCore.Signal()
    selectionChanged = QtCore.Signal(int)  # the selected step (a Field setting: its first step; a chip: -1)
    runRequested = QtCore.Signal(int)  # from this step
    pauseRequested = QtCore.Signal(bool)
    abortRequested = QtCore.Signal()
    clearCurrentRequested = QtCore.Signal()  # Clear Measured Current
    fieldSizeChanged = QtCore.Signal(object)  # a Field setting's field size chosen in its row

    def __init__(self, parent=None):
        super().__init__(parent)
        self.schedule = None
        self.plans = None
        self.states: list = []
        self.messages: dict = {}  # step index -> the running message
        self.new_exposure = lambda: Exposure()  # what Add → Exposure adds (the window sets it)
        self.new_chip = lambda fset: None  # (fset) -> a new Chip added to it (the window: origin, focus)
        self.field_sizes = lambda: []  # [FieldSize] offered in a Field setting's row
        self.confirm = lambda: True  # ask before deleting a Field setting / a chip with Exposures
        self.output_rate = lambda: None  # () -> the DAQ's output rate the exposure streams at (the window sets it)
        self.delay_cal = lambda: None  # () -> the calibrated beam delay (the window sets it)
        self.measured_map = lambda: None  # () -> the beam current map measured last (the window sets it)
        self._items: list = []  # every _Item, in tree order
        self._fs_combos: list = []
        t = QtWidgets.QTreeWidget()
        t.setColumnCount(2)
        t.setHeaderLabels(["Step", "Parameters"])
        t.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        t.setExpandsOnDoubleClick(False)
        hh = t.header()
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        t.currentItemChanged.connect(lambda cur, _prev: self._select(cur))
        self.tree = t
        add = QtWidgets.QToolButton()
        add.setText("Add ▾")
        add.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        m = QtWidgets.QMenu(add)
        m.addAction("Field setting", self.add_field)
        m.addAction("Chip", self.add_chip)
        m.addAction("Exposure", lambda: self.add_op(self.new_exposure()))
        add.setMenu(m)
        self.add_menu = m
        self.b_add = add
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(add)
        self.b_dup = QtWidgets.QToolButton(text="Dup", toolTip="Duplicate the selected Field setting, chip or Exposure")
        self.b_del = QtWidgets.QToolButton(text="Del", toolTip="Delete the selected Field setting, chip or Exposure")
        self.b_up = QtWidgets.QToolButton(text="▲", toolTip="Move up")
        self.b_down = QtWidgets.QToolButton(text="▼", toolTip="Move down")
        self.b_dup.clicked.connect(self.duplicate)
        self.b_del.clicked.connect(self.delete)
        self.b_up.clicked.connect(lambda: self.move(-1))
        self.b_down.clicked.connect(lambda: self.move(+1))
        for b in (self.b_dup, self.b_del, self.b_up, self.b_down):
            bar.addWidget(b)
        bar.addStretch(1)
        self.count = QtWidgets.QLabel()
        bar.addWidget(self.count)
        self.b_clear_current = QtWidgets.QPushButton("Clear Measured Current")
        self.b_clear_current.setToolTip("Forget the beam current (and beam current map) measured last: the Exposures "
                                        "are planned with the typed reference current again, and a run from an "
                                        "Exposure needs a new measurement (the saved maps per field size stay)")
        self.b_clear_current.setEnabled(False)
        self.b_clear_current.clicked.connect(self.clearCurrentRequested.emit)
        bar.addWidget(self.b_clear_current)

        self.editor = OpEditor()
        self.editor.changed.connect(self._op_edited)
        self.chip_editor = ChipEditor()
        self.chip_editor.changed.connect(self._chip_edited)
        self.chip_editor.addRequested.connect(self.add_chip)
        self.chip_editor.deleteRequested.connect(lambda name: self.delete_chip(name))
        self.chip_editor.hide()
        self.warn = QtWidgets.QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color:#f88")

        self.s_policy = QtWidgets.QComboBox()
        for k, t_ in (("ask", "Ask (skip or abort)"), ("skip", "Skip the field"), ("abort", "Abort the schedule")):
            self.s_policy.addItem(t_, k)
        self.s_fill = QtWidgets.QComboBox()
        self.s_fill.addItems(["X", "Y"])
        # Schedule settings…: a dialog next to Clear Measured Current (edits apply at once)
        d = QtWidgets.QDialog(self)
        d.setWindowTitle("Schedule settings")
        dl = QtWidgets.QVBoxLayout(d)
        sf = QtWidgets.QFormLayout()
        dl.addLayout(sf)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(d.accept)
        dl.addWidget(bb)
        self.settings_dialog = d
        self.b_settings = QtWidgets.QPushButton("Schedule settings…")
        self.b_settings.setToolTip("Pattern outside the FoV, area fill direction, largest Z move, beam delay and image "
                                   "lag correction, stage periodic error correction")
        self.b_settings.clicked.connect(lambda: (self._show_delays(), self.settings_dialog.exec()))
        bar.insertWidget(bar.indexOf(self.b_clear_current), self.b_settings)
        self.s_maxz = _spin(2000.0, 1, 50000, 0, " µm", 100)
        self.s_maxz.setToolTip("A stage Z move larger than this (to bring a sample into focus) fails the step: "
                               "a wrong height or WD must not drive the sample into the lens")
        sf.addRow("Pattern outside the FoV", self.s_policy)
        sf.addRow("Area fill direction", self.s_fill)
        sf.addRow("Largest Z move", self.s_maxz)
        self.s_delay, self.s_delay_us, self.l_delay = self._delay_row(
            sf, "Beam delay in exposures", "The beam follows X / Y later than the blanker: the blanker is sent later "
            "by whole samples, so lines start and end where they should", -50.0)
        self.s_lag, self.s_lag_us, self.l_lag = self._delay_row(
            sf, "Lag in images", "The detector signal is late by the beam's and the detector's delay, which shifts an "
            "image along the scan: the run's images (markers, calibrations) are corrected for it", 0.0)
        self.s_periodic = QtWidgets.QCheckBox("Use periodic error correction for XY stage")
        self.s_periodic.setToolTip("While the schedule runs, the stage's X / Y moves and positions are corrected for the error that "
                                   "repeats at every turn of the lead screws (measured with SEM → Tool → Stage periodic "
                                   "error…).  Afterwards the switch in the Stage group's Advanced… is as before")
        sf.addRow(self.s_periodic)
        self.s_periodic.toggled.connect(self._settings_edited)
        self.s_policy.currentIndexChanged.connect(self._settings_edited)
        self.s_fill.currentIndexChanged.connect(self._settings_edited)
        self.s_maxz.valueChanged.connect(self._settings_edited)
        for c, v in ((self.s_delay, self.s_delay_us), (self.s_lag, self.s_lag_us)):
            c.currentIndexChanged.connect(self._settings_edited)
            v.valueChanged.connect(self._settings_edited)

        self.b_run = QtWidgets.QPushButton("Run")
        self.b_run.setToolTip("Run the schedule from the first step")
        self.b_run.clicked.connect(lambda: self.runRequested.emit(0))
        self.b_from = QtWidgets.QPushButton("Run from selected")
        self.b_from.setToolTip("From the selected Field setting (all of it), chip or Exposure – from a chip or an "
                               "Exposure only when its Field setting's calibrations are in force")
        self.b_from.clicked.connect(lambda: self.runRequested.emit(self.run_index()))
        self.b_pause = QtWidgets.QPushButton("Pause")
        self.b_pause.setCheckable(True)
        self.b_pause.toggled.connect(self.pauseRequested.emit)
        self.b_abort = QtWidgets.QPushButton("Abort")
        self.b_abort.setStyleSheet("background:#a33;color:white")
        self.b_abort.clicked.connect(self.abortRequested.emit)
        rb = QtWidgets.QHBoxLayout()
        for b in (self.b_run, self.b_from, self.b_pause, self.b_abort):
            rb.addWidget(b)

        sp = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        top = QtWidgets.QWidget()
        tl = QtWidgets.QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addLayout(bar)
        tl.addWidget(self.tree, 1)
        sp.addWidget(top)
        bottom = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.editor)
        bl.addWidget(self.chip_editor)
        bl.addWidget(self.warn)
        bl.addStretch(1)
        sc = QtWidgets.QScrollArea()
        sc.setWidget(bottom)
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        sp.addWidget(sc)
        sp.setSizes([260, 580])
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(sp, 1)
        lay.addLayout(rb)
        self.set_running(False)

    # ---------------------------------------------------------------- model
    def set_schedule(self, schedule) -> None:
        self.schedule = schedule
        self.editor.schedule = schedule
        self.states = ["pending"] * len(schedule)
        self.messages = {}
        st = schedule.settings
        for w, val in ((self.s_maxz, st.max_z_change_um), (self.s_delay_us, st.beam_delay_us),
                       (self.s_lag_us, st.image_lag_us)):
            w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(False)
        self.s_periodic.blockSignals(True)
        self.s_periodic.setChecked(bool(st.periodic_correction))
        self.s_periodic.blockSignals(False)
        for w, val in ((self.s_policy, self.s_policy.findData(st.on_out_of_field)),
                       (self.s_fill, self.s_fill.findText(st.fill_direction.upper())),
                       (self.s_delay, self.s_delay.findData(st.beam_delay)),
                       (self.s_lag, self.s_lag.findData(st.image_lag))):
            w.blockSignals(True)
            w.setCurrentIndex(max(0, val))
            w.blockSignals(False)
        self._show_delays()
        self.refresh(select=schedule.fields[0] if schedule.fields else None)

    def set_plans(self, plans) -> None:
        self.plans = plans
        self._update_items()
        self._show_warnings()
        self.editor._readout()
        self.editor.refresh_info()
        if not self.chip_editor.isHidden():
            self.chip_editor._info()

    def set_state(self, index: int, state: str, message: str = "") -> None:
        if 0 <= index < len(self.states):
            self.states[index] = state
            self.messages[index] = message
            it = self._item_of_step(index)
            if it is not None:
                self._update_item(it)

    def reset_states(self) -> None:
        self.states = ["pending"] * len(self.schedule or [])
        self.messages = {}
        self._update_items()

    # ---------------------------------------------------------------- the tree
    def _step_index(self, obj) -> int:
        return self.schedule.index(obj.column if isinstance(obj, FieldSetting) else obj)

    def _item_of_step(self, index: int):
        """The row showing step *index* (a Field setting's three steps: its row)."""
        if self.schedule is None or not 0 <= index < len(self.schedule):
            return None
        op = self.schedule[index]
        target = self.schedule.field_of(index) if isinstance(op, FIXED_STEPS) else op
        return self.item_of(target)

    def item_of(self, obj):
        return next((it for it in self._items if it.obj is obj), None)

    def refresh(self, select=None) -> None:
        """Rebuild the tree; select *select* (a FieldSetting / Chip / Exposure, or a step index; None: the
        selection as it was)."""
        if self.schedule is None:
            return
        cur = self.selected_obj() if select is None else select
        if isinstance(cur, int):
            op = self.schedule[cur] if 0 <= cur < len(self.schedule) else None
            cur = self.schedule.field_of(cur) if isinstance(op, FIXED_STEPS) else op
        if len(self.states) != len(self.schedule):
            self.states = (self.states + ["pending"] * len(self.schedule))[:len(self.schedule)]
        t = self.tree
        t.blockSignals(True)
        t.clear()
        self._items, self._fs_combos = [], []
        for f in self.schedule.fields:
            fi = _Item("field", f)
            t.addTopLevelItem(fi)
            self._items.append(fi)
            t.setItemWidget(fi, 0, self._field_widget(f))
            for c in f.chips:
                ci = _Item("chip", c)
                fi.addChild(ci)
                self._items.append(ci)
                for e in c.exposures:
                    ei = _Item("exposure", e)
                    ci.addChild(ei)
                    self._items.append(ei)
        t.expandAll()
        self._update_items()
        it = self.item_of(cur) if cur is not None else None
        if it is None and self._items:
            it = self._items[0]
        t.setCurrentItem(it)
        t.blockSignals(False)
        self._select(it)
        n = len(self.schedule.exposures)
        self.count.setText(f"{n} Exposure{'s' if n != 1 else ''}")
        self.set_running(not self.b_run.isEnabled())

    def _field_widget(self, f) -> QtWidgets.QWidget:
        """A Field setting's row: its state, "Field setting" and the field size combo."""
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(2, 1, 2, 1)
        lab = QtWidgets.QLabel("Field setting")
        lab.setStyleSheet("font-weight:bold")
        h.addWidget(lab)
        fs = QtWidgets.QComboBox()
        for size in self.field_sizes() or []:
            fs.addItem(size.describe(), size.name)
        if fs.findData(f.field_size) < 0:
            fs.addItem(f"{f.field_size} (unknown)", f.field_size)
        fs.setCurrentIndex(max(0, fs.findData(f.field_size)))
        fs.setToolTip("The field size (Calibration → Field sizes…): the run sets its magnification and the stage Z "
                      "(1000 × the nominal WD); the WD only when more than 2 mm from the nominal; then you focus by "
                      "hand")
        fs.currentIndexChanged.connect(lambda _, f=f, fs=fs: self._field_size_chosen(f, fs.currentData()))
        h.addWidget(fs)
        h.addStretch(1)
        w.label, w.combo = lab, fs
        self._fs_combos.append(fs)
        return w

    def field_combo(self, f) -> QtWidgets.QComboBox | None:
        """The field size combo in Field setting *f*'s row."""
        it = self.item_of(f)
        w = self.tree.itemWidget(it, 0) if it is not None else None
        return getattr(w, "combo", None)

    def _field_size_chosen(self, f, name) -> None:
        if name and name != f.field_size:
            f.field_size = name
            if self.editor.fset is f:
                self.editor.set_field(f)
            self.fieldSizeChanged.emit(f)
            self.changed.emit()

    def _update_items(self) -> None:
        for it in self._items:
            self._update_item(it)

    def row_text(self, i: int, column: int = 0) -> str:
        """The text of step *i*'s row (a Field setting: "Field setting: <size>")."""
        it = self._item_of_step(i)
        if it is None:
            return ""
        if column == 0 and it.kind == "field":
            return f"Field setting: {it.obj.field_size}"
        return it.text(column)

    def _plan(self, op):
        i = self.schedule.index(op)
        return self.plans[i] if self.plans is not None and 0 <= i < len(self.plans) else None

    def _field_state(self, f) -> tuple:
        """(state, message, warnings) of Field setting *f*'s three steps."""
        s0 = self.schedule.field_start(f)
        ks = range(s0, s0 + len(FIXED_STEPS))
        sts = [self.states[k] if k < len(self.states) else "pending" for k in ks]
        st = next((x for x in ("waiting", "running", "failed", "aborted") if x in sts), None)
        if st is None:
            st = "done" if all(x in ("done", "skipped") for x in sts) and "done" in sts else "pending"
        msg = next((self.messages.get(k, "") for k, x in zip(ks, sts) if x == st and self.messages.get(k)), "")
        warns = [w for k in ks for w in (self.plans[k].warnings if self.plans is not None and k < len(self.plans)
                                         else [])]
        return st, msg, warns

    def _update_item(self, it) -> None:
        if self.schedule is None:
            return
        col2 = None
        if it.kind == "field":
            f = it.obj
            st, msg, warns = self._field_state(f)
            text2, tip2, col2 = self._current_cell(f.current, self._plan(f.current))
            w = self.tree.itemWidget(it, 0)
            if w is not None:
                w.label.setText(f"{STATE_MARK[st]}Field setting" + ("  ⚠" if warns else ""))
                col = STATE_COLORS.get(st) or ("#f88" if warns else None)
                w.label.setStyleSheet("font-weight:bold" + (f";color:{col}" if col else ""))
                w.label.setToolTip(cap("\n".join(warns + ([msg] if msg else []))))
            it.setText(1, text2)
            it.setToolTip(1, cap(tip2))
        elif it.kind == "chip":
            c = it.obj
            p = c.height.problem()
            it.setText(0, c.name)
            it.setText(1, cap(c.height.describe()) if c.height.mode == "map" or c.height.wd_mm is None
                       else f"WD {c.height.wd_mm:.3f} mm")
            it.setToolTip(1, cap(p or "The chip's focus"))
            col2 = "#fb4" if p else None
            fo = it.font(0)
            fo.setBold(True)
            it.setFont(0, fo)
        else:
            op = it.obj
            i = self.schedule.index(op)
            st = self.states[i] if 0 <= i < len(self.states) else "pending"
            p = self._plan(op)
            warns = p.warnings if p is not None else []
            nf = f" ({len(p.fields)} fields)" if p is not None and p.fields else ""
            if not op.alignment_only and p is not None and p.beam_time_s is not None:
                nf += f" – ≈ {format_duration(p.beam_time_s)}"
            n = next((k for k, e in enumerate(self.schedule.exposures) if e is op), 0) + 1
            msg = self.messages.get(i, "")
            it.setText(0, f"{n}. {STATE_MARK[st]}{op.title()}{nf}" + ("  ⚠" if warns else "")
                       + (f"  – {msg}" if msg and st == "running" else ""))
            tip = "\n".join(warns)
            if msg:
                tip = (tip + "\n" if tip else "") + msg
            it.setToolTip(0, cap(tip))
            text2, tip2, col2 = self._dose_cell(op, p)
            it.setText(1, text2)
            it.setToolTip(1, cap(tip2))
            col = STATE_COLORS.get(st)
            if not op.enabled:
                col = "#777"
            elif col is None and warns:
                col = "#f88"
            it.setForeground(0, QtGui.QBrush(QtGui.QColor(col)) if col else QtGui.QBrush())
            fo = it.font(0)
            fo.setStrikeOut(not op.enabled)
            it.setFont(0, fo)
            if not op.enabled:
                col2 = "#777"
        it.setForeground(1, QtGui.QBrush(QtGui.QColor(col2)) if col2 else QtGui.QBrush())

    def _current_cell(self, op, p) -> tuple:
        """A Field setting's Parameters: (text, tooltip, colour | None) – the beam current of its Beam current
        measurement (measured, the reference typed, or not known yet)."""
        if p is None:
            return "", "", None
        if op.active:
            if p.beam_measured and p.beam_pa:
                m = self.measured_map() if op.mode == "map" else None
                if m is not None:
                    lo, hi = m.spread()
                    return (f"{p.beam_pa:.4g} pA, map {100 * lo:+.1f}…{100 * hi:+.1f} %",
                            f"the beam current measured; across the field: {m.describe()} (the following "
                            "Exposures' dwell corrected by it)", None)
                return f"{p.beam_pa:.4g} pA", "the beam current measured", None
            return ((f"{op.current_pa:g} pA (ref.)", "the reference current until the step measures one", None)
                    if op.current_pa else ("– pA", "measured when the step runs", None))
        return (f"{op.current_pa:g} pA", "typed (not measured)", None) if op.current_pa \
            else ("– pA", "not measured and no current typed", "#f88")

    def _dose_cell(self, op, p) -> tuple:
        """An Exposure's Parameters: (text, tooltip, colour | None) – its actual dose and dwell ("–": not
        known yet)."""
        if not isinstance(op, Exposure) or op.alignment_only:
            return "", "", None
        from ..writer import STEP_WARN_RATIO

        lo, hi = op.array_dose_factors()
        d0 = op.dose_uC_cm2

        def rng(a, b, fmt, unit):
            return f"{fmt(a)} {unit}" if abs(b - a) <= 1e-12 * max(1.0, abs(a)) else f"{fmt(a)}–{fmt(b)} {unit}"

        g = lambda v: f"{v:.4g}"  # noqa: E731
        if p is None or p.dwell_s is None:
            return (f"{rng(d0 * lo, d0 * hi, g, 'µC/cm²')} · – µs", "nominal dose; the dwell once the beam current "
                    "is known", None)
        if not p.rate or not p.beam_pa:
            return (f"{rng(d0 * lo, d0 * hi, g, 'µC/cm²')} · {g(p.dwell_s * lo * 1e6)} µs", "dose and dwell per point",
                    None)
        # every dwell a whole number of samples, the point step scaled so the dose stays exact
        factors = sorted(f for f in {lo, hi} if f > 0)  # (× the GDS's factors: the plan warns about those)
        pts = [written_point(d0, op.step_nm, p.beam_pa, p.rate, p.min_samples, f) for f in factors] if factors else []
        if not pts:
            return f"{rng(d0 * lo, d0 * hi, g, 'µC/cm²')} · 0 µs", "dose 0: nothing written", None
        dws = [x[1] * 1e6 for x in pts]
        steps = [x[0] * 1e3 for x in pts]
        ratios = [x / op.step_nm for x in steps]
        bad = max(ratios) > STEP_WARN_RATIO or min(ratios) < 1 / STEP_WARN_RATIO
        text = (f"{rng(d0 * lo, d0 * hi, g, 'µC/cm²')} · {rng(min(dws), max(dws), g, 'µs')} · "
                f"{rng(min(steps), max(steps), lambda v: f'{v:.3g}', 'nm')}")
        tip = (f"dose (× the GDS datatype's factor), dwell per point – whole samples at {p.rate / 1e6:.4g} MS/s, at "
               f"least {p.min_samples} ({p.min_samples / p.rate * 1e6:.3g} µs) – "
               f"and the point step written (nominal {op.step_nm:g} nm, scaled so the dose stays exact)")
        if bad:
            tip += f"; the step is more than {STEP_WARN_RATIO:g}× off the nominal one: change the current, dose or step"
        return text, tip, "#fb4" if bad else None

    def _show_warnings(self) -> None:
        it = self.tree.currentItem()
        w = []
        if it is not None and it.kind == "field":
            w = self._field_state(it.obj)[2]
        elif it is not None and it.kind == "exposure":
            p = self._plan(it.obj)
            w = p.warnings if p is not None else []
        self.warn.setText("\n".join("⚠ " + cap(x) for x in w))

    # ---------------------------------------------------------------- selection
    def selected_obj(self):
        """The FieldSetting / Chip / Exposure selected (None: nothing)."""
        it = self.tree.currentItem()
        return it.obj if it is not None else None

    def selected(self) -> int:
        """The selected step: an Exposure's index, a Field setting's first step; a chip: -1."""
        it = self.tree.currentItem()
        if it is None or self.schedule is None or it.kind == "chip":
            return -1
        return self._step_index(it.obj)

    def selected_field(self):
        """The Field setting of the selected row (None: nothing selected)."""
        it = self.tree.currentItem()
        if it is None:
            return None
        if it.kind == "field":
            return it.obj
        return self.schedule.field_of(it.obj.name if it.kind == "chip" else it.obj)

    def selected_chip(self):
        """The chip of the selected row (a chip, or an Exposure's; None: a Field setting / nothing)."""
        it = self.tree.currentItem()
        if it is None:
            return None
        if it.kind == "chip":
            return it.obj
        if it.kind == "exposure":
            return self.schedule.chip(it.obj.chip)
        return None

    def run_index(self) -> int:
        """Where Run from selected starts: a Field setting's first step, a chip's first Exposure (none: the
        next one after it), an Exposure."""
        it = self.tree.currentItem()
        if it is None:
            return 0
        if it.kind == "chip":
            c = it.obj
            f = self.schedule.field_of(c.name)
            later = [e for g in f.chips[_idx(f.chips, c):] for e in g.exposures]
            return self.schedule.index(later[0]) if later else self.schedule.field_start(f)
        return max(0, self._step_index(it.obj))

    def select(self, x) -> None:
        """Select step index *x* (a Field setting's step: its row) or a FieldSetting / Chip / Exposure."""
        it = self._item_of_step(x) if isinstance(x, int) else self.item_of(x)
        if it is not None:
            self.tree.setCurrentItem(it)

    def _select(self, it) -> None:
        if it is None or self.schedule is None:
            self.editor.set_op(None)
            self.chip_editor.hide()
            self.editor.show()
        elif it.kind == "chip":
            self.editor.set_op(None)
            self.editor.hide()
            self.chip_editor.set_chip(self.schedule, it.obj)
            self.chip_editor.show()
        else:
            self.chip_editor.hide()
            self.editor.show()
            if it.kind == "field":
                self.editor.set_field(it.obj)
            else:
                self.editor.set_op(it.obj)
        self._show_warnings()
        self._sync_buttons()
        self.selectionChanged.emit(self.selected())

    def _sync_buttons(self) -> None:
        it = self.tree.currentItem()
        idle = self.b_run.isEnabled()
        ok = idle and it is not None and self.schedule is not None
        self.b_dup.setEnabled(ok)
        self.b_del.setEnabled(ok and not (it.kind == "field" and len(self.schedule.fields) < 2))
        self.b_up.setEnabled(ok and self._can_move(it, -1))
        self.b_down.setEnabled(ok and self._can_move(it, +1))

    def _op_edited(self) -> None:
        it = self.tree.currentItem()
        if it is not None:
            self._update_item(it)
        self._show_warnings()
        self.changed.emit()

    def _chip_edited(self) -> None:
        it = self.tree.currentItem()
        if it is not None:
            self._update_item(it)
            for k in range(it.childCount()):
                self._update_item(it.child(k))
        self.changed.emit()

    def _settings_edited(self, *_):
        if self.schedule is None:
            return
        self.schedule.settings.on_out_of_field = self.s_policy.currentData()
        self.schedule.settings.fill_direction = self.s_fill.currentText().lower()
        st = self.schedule.settings
        st.max_z_change_um = float(self.s_maxz.value())
        st.beam_delay, st.beam_delay_us = self.s_delay.currentData(), float(self.s_delay_us.value())
        st.image_lag, st.image_lag_us = self.s_lag.currentData(), float(self.s_lag_us.value())
        st.periodic_correction = self.s_periodic.isChecked()
        self._show_delays()
        self.changed.emit()

    def _delay_row(self, form, label: str, tip: str, lo: float) -> tuple:
        """(choice, typed value, what it comes to) of one delay correction, as a row of *form*."""
        c = QtWidgets.QComboBox()
        for k, t in DELAY_MODES.items():
            c.addItem(t, k)
        v = _spin(0.0, lo, 100.0, 2, " µs", 0.5)
        info = QtWidgets.QLabel()
        info.setStyleSheet("color:#9aa")
        for w in (c, v, info):
            w.setToolTip(tip)
        box = QtWidgets.QHBoxLayout()
        for w in (c, v, info):
            box.addWidget(w)
        box.addStretch(1)
        form.addRow(label, box)
        return c, v, info

    def _show_delays(self) -> None:
        """What the two corrections come to now."""
        cal = self.delay_cal()
        missing = "never calibrated: no correction (Calibration → Beam delay…)"
        for c, v, info, value in ((self.s_delay, self.s_delay_us, self.l_delay, beam_delay_us(cal)),
                                  (self.s_lag, self.s_lag_us, self.l_lag, image_lag_us(cal))):
            mode = c.currentData()
            v.setVisible(mode == "typed")
            info.setStyleSheet("color:#fb4" if mode == "calibrated" and not cal else "color:#9aa")
            if mode == "off":
                info.setText("")
            elif mode == "calibrated" and not cal:
                info.setText(missing)
            else:
                us = chosen_us(mode, v.value(), value)
                text = f"{us:.2f} µs" if mode == "calibrated" else ""
                rate = self.output_rate() if c is self.s_delay else None
                if rate:
                    n = round(us * 1e-6 * rate)
                    text += (" → " if text else "") + f"{n} samples ({n / rate * 1e6:.3g} µs)"
                info.setText(text)

    # ---------------------------------------------------------------- edits
    def _edited(self, select) -> None:
        self.states = ["pending"] * len(self.schedule)
        self.messages = {}
        self.refresh(select=select)
        self.changed.emit()

    def add_field(self) -> None:
        """A new Field setting (the default field size, its three steps) after the selected one."""
        f = FieldSetting()
        sel = self.selected_field()
        k = _idx(self.schedule.fields, sel) + 1 if sel is not None else len(self.schedule.fields)
        self.schedule.fields.insert(k, f)
        self._edited(f)

    def add_chip(self):
        """A new chip in the selected Field setting (the window places it: origin at the stage, focus)."""
        f = self.selected_field() or self.schedule.fields[-1]
        c = self.new_chip(f) or self.schedule.add_chip(fs=f)
        self._edited(c)
        return c

    def add_op(self, op: Exposure) -> None:
        """An Exposure: after the selected one, else at the end of the selected chip (the selected Field
        setting's last chip; none: a new chip)."""
        c = self.selected_chip()
        sel = self.selected_obj()
        if c is None:
            f = self.selected_field() or self.schedule.fields[-1]
            c = f.chips[-1] if f.chips else (self.new_chip(f) or self.schedule.add_chip(fs=f))
        at = next((k + 1 for k, e in enumerate(c.exposures) if e is sel), len(c.exposures))
        c.exposures.insert(at, op)
        op.chip = c.name
        self._edited(op)

    def duplicate(self) -> None:
        from ..schedule import Chip, op_from_dict

        it = self.tree.currentItem()
        if it is None:
            return
        s = self.schedule
        if it.kind == "exposure":
            c = s.chip(it.obj.chip)
            new = op_from_dict(it.obj.to_dict())
            c.exposures.insert(_idx(c.exposures, it.obj) + 1, new)
        elif it.kind == "chip":
            f = s.field_of(it.obj.name)
            new = Chip.from_dict(it.obj.to_dict())
            new.name = s.unique_chip_name(it.obj.name)
            f.chips.insert(_idx(f.chips, it.obj) + 1, new)
        else:
            new = FieldSetting.from_dict(it.obj.to_dict())
            taken = {c.name for c in s.chips}
            for c in new.chips:  # chip names stay unique in the schedule
                k = 2
                while f"{c.name} ({k})" in taken:
                    k += 1
                c.name = f"{c.name} ({k})"
                taken.add(c.name)
            s.fields.insert(_idx(s.fields, it.obj) + 1, new)
        for c in s.chips:
            for e in c.exposures:
                e.chip = c.name
        self._edited(new)

    def delete_chip(self, name: str) -> None:
        c = self.schedule.chip(name)
        if c is None:
            return
        if c.exposures and self.confirm() and QtWidgets.QMessageBox.question(
                self, "Delete chip", f"Delete chip {name} and its {len(c.exposures)} Exposure(s)?") \
                != QtWidgets.QMessageBox.Yes:
            return
        f = self.schedule.field_of(name)
        k = _idx(f.chips, c)
        self.schedule.delete_chip(name)
        self._edited(f.chips[min(k, len(f.chips) - 1)] if f.chips else f)

    def delete(self) -> None:
        it = self.tree.currentItem()
        if it is None:
            return
        s = self.schedule
        if it.kind == "chip":
            return self.delete_chip(it.obj.name)
        if it.kind == "exposure":
            c = s.chip(it.obj.chip)
            k = _idx(c.exposures, it.obj)
            del c.exposures[k]
            return self._edited(c.exposures[min(k, len(c.exposures) - 1)] if c.exposures else c)
        f = it.obj
        if len(s.fields) < 2:
            return
        n = len(f.exposures)
        if f.chips and self.confirm() and QtWidgets.QMessageBox.question(
                self, "Delete Field setting", f"Delete this Field setting ({f.field_size}), its {len(f.chips)} "
                f"chip(s) and {n} Exposure(s)?") != QtWidgets.QMessageBox.Yes:
            return
        k = _idx(s.fields, f)
        del s.fields[k]
        self._edited(s.fields[min(k, len(s.fields) - 1)])

    def _neighbours(self, it, d: int):
        """For a move of row *it* by *d*: (its list, its index, the list it goes to at the edge | None)."""
        s = self.schedule
        if it.kind == "field":
            return s.fields, _idx(s.fields, it.obj), None
        if it.kind == "chip":
            f = s.field_of(it.obj.name)
            k = _idx(s.fields, f) + d
            return f.chips, _idx(f.chips, it.obj), (s.fields[k].chips if 0 <= k < len(s.fields) else None)
        chips = s.chips
        c = s.chip(it.obj.chip)
        k = _idx(chips, c) + d
        return c.exposures, _idx(c.exposures, it.obj), (chips[k].exposures if 0 <= k < len(chips) else None)

    def _can_move(self, it, d: int) -> bool:
        if it is None or self.schedule is None:
            return False
        lst, k, other = self._neighbours(it, d)
        return 0 <= k + d < len(lst) or other is not None

    def move(self, d: int) -> None:
        """Move the selected row up (−1) / down (+1); a chip / an Exposure at the edge goes to the previous /
        next Field setting / chip."""
        it = self.tree.currentItem()
        if not self._can_move(it, d):
            return
        lst, k, other = self._neighbours(it, d)
        obj = lst[k]
        if 0 <= k + d < len(lst):
            lst[k], lst[k + d] = lst[k + d], lst[k]
        else:
            del lst[k]
            if d < 0:
                other.append(obj)
            else:
                other.insert(0, obj)
        for c in self.schedule.chips:
            for e in c.exposures:
                e.chip = c.name
        self._edited(obj)

    def set_running(self, on: bool) -> None:
        self.b_run.setEnabled(not on)
        self.b_from.setEnabled(not on)
        self.b_pause.setEnabled(on)
        self.b_abort.setEnabled(on)
        if not on:
            self.b_pause.blockSignals(True)
            self.b_pause.setChecked(False)
            self.b_pause.blockSignals(False)
        self.editor.setEnabled(not on)
        self.chip_editor.setEnabled(not on)
        for c in self._fs_combos:
            c.setEnabled(not on)
        self.b_add.setEnabled(not on)
        self.b_settings.setEnabled(not on)
        self._sync_buttons()
