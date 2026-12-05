"""Side tabs of the litho window: Stage Positions, Chips and Exposure Schedule."""
from __future__ import annotations

import os

from PySide6 import QtCore, QtGui, QtWidgets

from ..schedule import (KEEP_AS_IS, MAGNIFICATIONS, BeamCalibrationStep, BeamCurrentStep, ColumnSetting, Exposure,
                        Operation, dose_readout, format_duration, written_point)

__all__ = ["StagePositionsTab", "PositionsHub", "ChipsTab", "HeightDialog", "ScheduleTab", "OpEditor"]

STATE_COLORS = {"pending": None, "running": "#fd4", "done": "#5c5", "skipped": "#999", "failed": "#f55",
                "aborted": "#f95"}
STATE_MARK = {"pending": "", "running": "▶ ", "done": "✓ ", "skipped": "– ", "failed": "✗ ", "aborted": "■ "}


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
    sx, sy = _spin(x, decimals=decimals), _spin(y, decimals=decimals)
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


def _selected_row(table) -> int:
    rows = table.selectionModel().selectedRows()
    return rows[0].row() if rows else -1


# ====================================================================== stage positions
class PositionsHub(QtCore.QObject):
    """Tells every Stage Positions tab that the positions of a settings object changed (the
    Lithography and the Microscope windows show the same list)."""

    changed = QtCore.Signal(object)  # the LithoSettings

    _instance = None

    @classmethod
    def instance(cls) -> "PositionsHub":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance


def _here(stage_position, stage_z):
    """(x, y, z) of the stage now, or an error text."""
    pos, z = stage_position(), stage_z()
    if pos is None or z is None:
        return "the stage position is not known (microscope not connected?)"
    return float(pos[0]), float(pos[1]), float(z)



class StagePositionsTab(QtWidgets.QWidget):
    """Named stage positions: X, Y and ΔZ (µm, relative to the calibration sample's Z; positive
    away from the gun).  The *Calibration sample* (its Z is Z_cal: 1000 × the schedule's field
    size's nominal WD) and the *Faraday cup* are always there (replaced, not deleted).  *Go to XYZ*
    moves to X, Y, Z_cal + ΔZ (the focus stays) – only where a field size is known (:attr:`z_cal`:
    the Lithography window's schedule; none in the Microscope window).  Saved at once; every tab on
    the same settings follows."""

    changed = QtCore.Signal()
    gotoRequested = QtCore.Signal(float, float, object, object)  # SCS µm, Z µm (None: keep Z), WD mm (always None)

    def __init__(self, settings, stage_position=None, stage_z=None, wd=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.stage_position = stage_position or (lambda: None)  # () -> (x, y) | None
        self.stage_z = stage_z or (lambda: None)  # () -> z µm | None
        self.wd = wd or (lambda: None)  # () -> the column's WD (mm) | None
        self.z_cal = lambda: None  # () -> Z_cal of the field size in use (µm) | None: none (ΔZ not known)
        self.field_size = lambda: ""  # () -> the name of the field size in use ("": none)
        self.table = _table(["Name", "X (µm)", "Y (µm)", "ΔZ (µm)", "Note"])
        self.table.itemChanged.connect(self._edited)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        self.l_cal = QtWidgets.QLabel()
        self.l_cal.setWordWrap(True)
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        b_cur = QtWidgets.QPushButton("Add current stage")
        b_cur.setToolTip("a new position at the stage's X, Y; ΔZ from the stage Z against the calibration sample's")
        b_cur.clicked.connect(self.add_current)
        b_add = QtWidgets.QPushButton("Add…")
        b_add.clicked.connect(self.add_manual)
        self.b_replace = QtWidgets.QPushButton("Replace with current")
        self.b_replace.setToolTip("the selected position becomes the stage's X, Y and ΔZ now (the calibration "
                                  "sample: X, Y only – its Z is Z_cal)")
        self.b_replace.clicked.connect(self.replace_selected)
        self.b_del = QtWidgets.QPushButton("Delete")
        self.b_del.clicked.connect(self.delete_selected)
        self.b_go = QtWidgets.QPushButton("Go to XYZ")
        self.b_go.setToolTip("move the stage to the selected X, Y and Z_cal + ΔZ (the schedule's field size); "
                             "the focus stays")
        self.b_go.clicked.connect(lambda: self._goto(True))
        self.b_go_xy = QtWidgets.QPushButton("Go to XY")
        self.b_go_xy.setToolTip("move the stage to the selected X, Y; Z and the focus stay")
        self.b_go_xy.clicked.connect(lambda: self._goto(False))
        # the list (and its notes) on the left, the buttons in a column on the right
        left = QtWidgets.QVBoxLayout()
        left.addWidget(self.table, 1)
        left.addWidget(self.l_cal)
        left.addWidget(self.msg)
        col = QtWidgets.QVBoxLayout()
        col.setSpacing(3)
        for b in (self.b_go, self.b_go_xy, None, b_cur, b_add, self.b_replace, None, self.b_del):
            if b is None:
                col.addSpacing(6)
            else:
                col.addWidget(b)
        col.addStretch(1)
        lay = QtWidgets.QHBoxLayout(self)
        lay.addLayout(left, 1)
        lay.addLayout(col)
        PositionsHub.instance().changed.connect(self._hub_changed)
        self.refresh()

    def _hub_changed(self, settings) -> None:
        if settings is self.settings:
            sel = _selected_row(self.table)
            self.refresh()
            if 0 <= sel < self.table.rowCount():
                self.table.selectRow(sel)
            self.changed.emit()

    def refresh(self) -> None:
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(self.settings.stage_positions))
            for r, p in enumerate(self.settings.stage_positions):
                dz = "0 (reference)" if p.role == "calibration" else ("" if p.dz is None else f"{p.dz:+.1f}")
                vals = (p.name, f"{p.x:.2f}", f"{p.y:.2f}", dz, p.note)
                for c, v in enumerate(vals):
                    it = QtWidgets.QTableWidgetItem(v)
                    if p.fixed and c == 0:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                        it.setToolTip("always kept (Replace with current, not deleted)")
                    if c == 3 and p.role == "calibration":
                        it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
                    elif c == 3 and p.dz is None:
                        it.setBackground(QtGui.QColor("#622"))
                        it.setToolTip("no ΔZ: Replace with current")
                    self.table.setItem(r, c, it)
        finally:
            self.table.blockSignals(False)
        cal = self.settings.calibration
        zc = self.z_cal()
        if zc is None:
            self.l_cal.setText(f"{cal.name}: ΔZ against Z_cal of a field size – none here (Go to XY only)")
            self.l_cal.setStyleSheet("color:#9aa")
        else:
            self.l_cal.setText(f"{cal.name}: Z_cal {zc:.1f} µm (field size {self.field_size()})")
            self.l_cal.setStyleSheet("")
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        p = self._selected()
        for b in (self.b_replace, self.b_go_xy):
            b.setEnabled(p is not None)
        self.b_del.setEnabled(p is not None and not p.fixed)
        self.b_go.setEnabled(p is not None and self.settings.z_of(p, self.z_cal()) is not None)

    def _selected(self):
        r = _selected_row(self.table)
        return self.settings.stage_positions[r] if 0 <= r < len(self.settings.stage_positions) else None

    def _save(self, text: str = "") -> None:
        try:
            self.settings.save()
            self.msg.setText(text)
            self.msg.setStyleSheet("")
        except OSError as e:
            self.msg.setText(f"not saved: {e}")
            self.msg.setStyleSheet("color:#f66")
        PositionsHub.instance().changed.emit(self.settings)  # this tab and the others refresh

    def _error(self, text: str) -> None:
        self.msg.setText(text)
        self.msg.setStyleSheet("color:#f66")

    def _edited(self, item) -> None:
        r, c = item.row(), item.column()
        p = self.settings.stage_positions[r]
        txt = item.text().strip()
        try:
            if c == 0:
                if not txt:
                    raise ValueError("a stage position needs a name")
                if txt != p.name and self.settings.find(txt) >= 0:
                    raise ValueError(f"a stage position named {txt!r} exists already")
                p.name = txt
            elif c in (1, 2):
                v = float(txt)
                if c == 1:
                    p.x = v
                else:
                    p.y = v
            elif c == 3:
                if p.role != "calibration":
                    p.dz = float(txt) if txt else None
            else:
                p.note = txt
        except ValueError as e:
            self.refresh()
            return self._error(str(e))
        self._save("saved")

    def add(self, name: str, x: float, y: float, dz: float | None = None) -> None:
        try:
            self.settings.add_position(name, x, y, dz)
        except ValueError as e:
            return self._error(str(e))
        self._save(f"added {name!r}")
        self.table.selectRow(len(self.settings.stage_positions) - 1)

    def add_current(self, name: str | None = None) -> None:
        here = _here(self.stage_position, self.stage_z)
        if isinstance(here, str):
            return self._error(here)
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, "Stage position", "Name:",
                                                      text=self.settings.unique_name())
            if not ok:
                return
        x, y, z = here
        self.add(name, x, y, self.settings.dz_here(z, self.z_cal()))

    def replace_selected(self, confirm: bool = True) -> None:
        p = self._selected()
        if p is None:
            return
        here = _here(self.stage_position, self.stage_z)
        if isinstance(here, str):
            return self._error(here)
        x, y, z = here
        if p.role == "calibration":
            what = "its Z stays Z_cal (from the field size)"
        else:
            dz = self.settings.dz_here(z, self.z_cal())
            what = "ΔZ kept (no field size here)" if dz is None else f"ΔZ {dz:+.1f} µm"
        if confirm and QtWidgets.QMessageBox.question(
                self, "Stage position", f"Replace {p.name!r} with the stage now: ({x:.2f}, {y:.2f}) µm, {what}?") \
                != QtWidgets.QMessageBox.Yes:
            return
        r = _selected_row(self.table)
        self.settings.replace_position(p.name, x, y, z, self.z_cal())
        self._save(f"{p.name!r}: ({x:.2f}, {y:.2f}) µm, {what}")
        self.table.selectRow(r)

    def add_manual(self) -> None:
        d = QtWidgets.QDialog(self)
        d.setWindowTitle("Stage position")
        f = QtWidgets.QFormLayout(d)
        name = QtWidgets.QLineEdit(self.settings.unique_name())
        x, y = _spin(0, 0, 1e6, 2), _spin(0, 0, 1e6, 2)
        dz = _spin(0, -1e6, 1e6, 1)
        dz.setToolTip("Its Z relative to the calibration sample's (µm, positive away from the gun)")
        f.addRow("Name", name)
        f.addRow("X", x)
        f.addRow("Y", y)
        f.addRow("ΔZ", dz)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        if d.exec() == QtWidgets.QDialog.Accepted:
            self.add(name.text(), x.value(), y.value(), dz.value())

    def delete_selected(self) -> None:
        p = self._selected()
        if p is None:
            return
        try:
            self.settings.delete_position(p.name)
        except ValueError as e:
            return self._error(str(e))
        self._save(f"deleted {p.name!r}")

    def _goto(self, xyz: bool) -> None:
        p = self._selected()
        if p is None:
            return
        z = None
        if xyz:
            z = self.settings.z_of(p, self.z_cal())
            if z is None:
                return self._error(f"{p.name!r}: Z not known (" + ("no field size here"
                                   if self.z_cal() is None else "no ΔZ: Replace with current") + ")")
        self.gotoRequested.emit(p.x, p.y, z, None)


# ====================================================================== chips
class ChipsTab(QtWidgets.QWidget):
    """The schedule's chips: name, the nominal stage position of the CCS origin, the alignment, the
    height (the WD in focus at Z_cal: none, constant WD2 or a map of WD2x)."""

    changed = QtCore.Signal()
    resetRequested = QtCore.Signal(str)  # forget the chip's Global Align
    moveRequested = QtCore.Signal(str)  # Move pattern… dialog
    heightRequested = QtCore.Signal(str)  # Height… dialog
    selectionChanged = QtCore.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.schedule = None
        self.stage_position = lambda: None
        self.alignment = lambda name: ""  # () -> status text of a chip's CCS → SCS map
        self.z_cal = lambda: None  # () -> the calibration sample's Z (µm) | None
        self.measured = lambda name: None  # () -> a chip's measured ChipTransform (Global Align) | None
        self.forget = lambda name: None  # forget a chip's measured map
        self.axes = lambda: None  # () -> StageAxes
        self.confirm = True  # ask before a typed value replaces a measured map
        self.table = _table(["Name", "Origin X (µm)", "Origin Y (µm)", "Rotation (mrad)", "Scale", "Shear (mrad)",
                             "Alignment", "Height", "Note"])
        for k, tip in ((3, "the chip's rotation on the stage beyond the stage axes (positive: counter-clockwise)"),
                       (4, "the chip's scale (1: as designed)"), (5, "the chip's shear")):
            self.table.horizontalHeaderItem(k).setToolTip(tip + " – typed for a first alignment by eye (the "
                                                          "pattern on the plot follows); green: measured by Global "
                                                          "Align (editing replaces the measured map)")
        self.table.itemChanged.connect(self._edited)
        self.table.itemSelectionChanged.connect(lambda: self.selectionChanged.emit(self.selected()))
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        info = QtWidgets.QLabel("A chip has its own coordinates (CCS, the GDS top level of its Exposures + their "
                                "offsets).  The origin is where CCS (0, 0) nominally is on the stage; a Global Align "
                                "measures the real map, used by every later Exposure on the chip.  Its height is "
                                "the WD in focus on it with the stage at the calibration sample's Z (WD2): the "
                                "focus follows it during the run, Z stays.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        b_add = QtWidgets.QPushButton("Add chip")
        b_add.setToolTip("a new chip with its origin at the current stage position (0, 0 if not known)")
        b_add.clicked.connect(self.add_chip)
        self.b_del = QtWidgets.QPushButton("Delete")
        self.b_del.clicked.connect(self.delete_selected)
        self.b_here = QtWidgets.QPushButton("Origin = stage")
        self.b_here.setToolTip("put the selected chip's origin at the current stage position")
        self.b_here.clicked.connect(self.origin_to_stage)
        self.b_move = QtWidgets.QPushButton("Move…")
        self.b_move.clicked.connect(lambda: self.selected() and self.moveRequested.emit(self.selected()))
        self.b_reset = QtWidgets.QPushButton("Reset alignment")
        self.b_reset.setToolTip("forget the selected chip's Global Align (back to the nominal origin)")
        self.b_reset.clicked.connect(lambda: self.selected() and self.resetRequested.emit(self.selected()))
        self.b_height = QtWidgets.QPushButton("Height…")
        self.b_height.setToolTip("the chip's height: the focus kept, one WD2 (focus on a feature at Z_cal), or a "
                                 "WD map (≥ 3 points)")
        self.b_height.clicked.connect(lambda: self.selected() and self.heightRequested.emit(self.selected()))
        g = QtWidgets.QGridLayout()
        g.addWidget(b_add, 0, 0)
        g.addWidget(self.b_del, 0, 1)
        g.addWidget(self.b_here, 0, 2)
        g.addWidget(self.b_move, 1, 0)
        g.addWidget(self.b_reset, 1, 1)
        g.addWidget(self.b_height, 1, 2)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addWidget(self.table, 1)
        lay.addLayout(g)
        lay.addWidget(self.msg)

    def set_schedule(self, schedule) -> None:
        self.schedule = schedule
        self.refresh()

    def refresh(self, select: str | None = None) -> None:
        if self.schedule is None:
            return
        cur = select if select is not None else self.selected()
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(self.schedule.chips))
            for r, c in enumerate(self.schedule.chips):
                rot, sc, sh = self._params(c)
                g = self.measured(c.name)
                vals = (c.name, f"{c.origin[0]:.3f}", f"{c.origin[1]:.3f}", f"{rot:+.3f}", f"{sc:.6f}", f"{sh:+.3f}",
                        self.alignment(c.name), c.height.describe(), c.note)
                for k, v in enumerate(vals):
                    it = QtWidgets.QTableWidgetItem(v)
                    if k in (6, 7):
                        it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
                    if k in (3, 4, 5) and g is not None:
                        it.setForeground(QtGui.QBrush(QtGui.QColor("#5d5")))
                        it.setToolTip("measured by Global Align – editing replaces the measured map")
                    if k == 7 and (c.height.mode == "none" or c.height.problem()):
                        it.setForeground(QtGui.QBrush(QtGui.QColor("#fb4")))
                        it.setToolTip(c.height.problem() or "the focus is kept")
                    self.table.setItem(r, k, it)
        finally:
            self.table.blockSignals(False)
        names = [c.name for c in self.schedule.chips]
        if cur in names:
            self.table.selectRow(names.index(cur))
        elif names:
            self.table.selectRow(0)

    def selected(self) -> str:
        r = _selected_row(self.table)
        return self.schedule.chips[r].name if self.schedule is not None and 0 <= r < len(self.schedule.chips) else ""

    def select(self, name: str) -> None:
        names = [c.name for c in self.schedule.chips] if self.schedule is not None else []
        if name in names:
            self.table.selectRow(names.index(name))

    def _error(self, text: str) -> None:
        self.msg.setText(text)
        self.msg.setStyleSheet("color:#f66")

    def _ok(self, text: str) -> None:
        self.msg.setText(text)
        self.msg.setStyleSheet("")
        self.changed.emit()

    def _params(self, c) -> tuple:
        """(rotation mrad, scale, shear mrad) shown for chip *c*: measured (Global Align) or typed."""
        from ..coords import linear_params

        g = self.measured(c.name)
        axes = self.axes()
        if g is None or axes is None:
            return c.rotation_mrad, c.scale, c.shear_mrad
        p = linear_params(g.correction(axes))
        return p["rotation_mrad"], p["scale"], p["shear"] * 1e3

    def _edited(self, item) -> None:
        r, k = item.row(), item.column()
        c = self.schedule.chips[r]
        txt = item.text().strip()
        try:
            if k == 0:
                self.schedule.rename_chip(c.name, txt)
            elif k in (1, 2):
                v = float(txt)
                c.origin = (v, c.origin[1]) if k == 1 else (c.origin[0], v)
            elif k in (3, 4, 5):
                v = float(txt)
                if k == 4 and not v > 0:
                    raise ValueError("the scale must be positive")
                g = self.measured(c.name)
                if g is not None:
                    if self.confirm and QtWidgets.QMessageBox.question(
                            self, "Chips", f"{c.name} is aligned (Global Align).  Replace its measured map with "
                            "typed values?") != QtWidgets.QMessageBox.Yes:
                        self.refresh(select=c.name)
                        return
                    # start from the measured map: its origin, rotation, scale and shear
                    c.rotation_mrad, c.scale, c.shear_mrad = self._params(c)
                    c.origin = tuple(float(x) for x in g.offset)
                    self.forget(c.name)
                if k == 3:
                    c.rotation_mrad = v
                elif k == 4:
                    c.scale = v
                else:
                    c.shear_mrad = v
            elif k == 8:
                c.note = txt
        except ValueError as e:
            self.refresh()
            return self._error(str(e))
        self.refresh(select=c.name)
        self._ok("")

    def add_chip(self, origin=None) -> str:
        pos = origin if origin is not None else (self.stage_position() or (0.0, 0.0))
        c = self.schedule.add_chip(origin=pos)
        self.refresh(select=c.name)
        self._ok(f"added {c.name!r} at ({pos[0]:.2f}, {pos[1]:.2f}) µm")
        return c.name

    def delete_selected(self) -> None:
        name = self.selected()
        if not name:
            return
        used = [e for e in self.schedule.exposures if e.chip == name]
        if used:
            return self._error(f"{name!r} is used by {len(used)} Exposure(s)")
        self.schedule.chips = [c for c in self.schedule.chips if c.name != name]
        self.refresh()
        self._ok(f"deleted {name!r}")

    def set_origin(self, name: str, x: float, y: float) -> None:
        c = self.schedule.chip(name)
        if c is None:
            return self._error("no chip selected (Chips tab)")
        c.origin = (float(x), float(y))
        self.refresh(select=name)
        self._ok(f"{name}: origin at ({x:.2f}, {y:.2f}) µm")

    def origin_to_stage(self) -> None:
        pos = self.stage_position()
        if pos is None:
            return self._error("the stage position is not known")
        self.set_origin(self.selected(), *pos)


class HeightDialog(QtWidgets.QDialog):
    """A chip's height as the WD in focus on it, with the stage at the schedule's field size's Z
    (*z_cal*): the focus kept, one WD2, or a map of WD2x at ≥ 3 points (CCS) with a least-squares
    plane.  *Record here* takes the WD and the stage now – focus on the chip first, the stage Z at
    Z_cal (at another Z: recorded, with a warning) – and converts its X, Y to CCS through the chip's present map
    (*to_ccs*); *Go to* moves to a point (*goto(x, y, z, wd)*, the point through *to_scs*, Z_cal,
    its WD).  :meth:`value` is the edited :class:`~easyebl.litho.height.ChipHeight`; *fields_ccs*:
    the chip's field centres (for the WD range); *nominal_wd*: the field size's (the value to start
    with)."""

    def __init__(self, chip, stage_position, stage_z, wd, to_ccs, to_scs, goto=None, fields_ccs=(),
                 z_cal=None, nominal_wd=None, parent=None):
        super().__init__(parent)
        from ..height import ChipHeight

        self.setWindowTitle(f"Height of {chip.name}")
        self.h = ChipHeight.from_dict(chip.height.to_dict())
        self.stage_position, self.stage_z, self.wd = stage_position, stage_z, wd
        self.to_ccs, self.to_scs, self.goto = to_ccs, to_scs, goto
        self.fields_ccs = list(fields_ccs)
        self.z_cal, self.nominal_wd = z_cal, nominal_wd
        intro = QtWidgets.QLabel(
            "The WD in focus on the chip (WD2), with the stage Z at the schedule's field size's Z_cal"
            + (f" ({z_cal:.1f} µm)" if z_cal is not None else " (the schedule has no field size)")
            + ".  During the run Z stays at Z_cal and the focus is set to the chip's WD at each field.")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#9aa")
        self.mode = QtWidgets.QComboBox()
        for k, t in (("none", "None: keep the focus"), ("constant", "Constant: one WD2"),
                     ("map", "Map: a plane through WD2 at ≥ 3 points")):
            self.mode.addItem(t, k)
        self.mode.setCurrentIndex(max(0, self.mode.findData(self.h.mode)))
        self.mode.currentIndexChanged.connect(self._mode)
        # constant
        self.g_const = QtWidgets.QGroupBox("Constant")
        fc = QtWidgets.QFormLayout(self.g_const)
        self.wd_value = _spin(self.h.wd_mm or nominal_wd or 15.0, 4, 60, 4, " mm", 0.01)
        self.wd_value.valueChanged.connect(self._typed)
        b_rec = QtWidgets.QPushButton("Record here")
        b_rec.setToolTip("The WD in focus now (focus on a feature of the chip first, the stage Z at Z_cal)")
        b_rec.clicked.connect(self.record_constant)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.wd_value, 1)
        row.addWidget(b_rec)
        fc.addRow("WD2", row)
        # map
        self.g_map = QtWidgets.QGroupBox("WD map (chip coordinates)")
        vm = QtWidgets.QVBoxLayout(self.g_map)
        self.table = _table(["X (µm)", "Y (µm)", "WD (mm)"])
        self.table.setMinimumHeight(130)
        self.table.itemChanged.connect(self._points_edited)
        vm.addWidget(self.table)
        hb = QtWidgets.QHBoxLayout()
        b_add = QtWidgets.QPushButton("Record here")
        b_add.setToolTip("A point at the stage now, the WD in focus (focus on the chip there first, Z at Z_cal)")
        b_add.clicked.connect(self.record_point)
        b_go = QtWidgets.QPushButton("Go to")
        b_go.setToolTip("Move to the selected point (Z_cal), the focus to its WD")
        b_go.clicked.connect(self._goto_point)
        b_go.setEnabled(goto is not None)
        b_del = QtWidgets.QPushButton("Delete")
        b_del.clicked.connect(self._delete_point)
        for b in (b_add, b_go, b_del):
            hb.addWidget(b)
        vm.addLayout(hb)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        self.msg.setStyleSheet("color:#f66")
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(intro)
        f = QtWidgets.QFormLayout()
        f.addRow("Mode", self.mode)
        lay.addLayout(f)
        lay.addWidget(self.g_const)
        lay.addWidget(self.g_map)
        lay.addWidget(self.info)
        lay.addWidget(self.msg)
        lay.addWidget(bb)
        self._fill()
        self._mode()
        self.resize(520, 520)

    def _typed(self, v):
        self.h.wd_mm = float(v)
        if self.h.z_um is None:  # typed: taken as focused at Z_cal
            self.h.z_um = self.z_cal
        self._info()

    def _mode(self, *_):
        self.h.mode = self.mode.currentData()
        if self.h.mode == "constant" and self.h.wd_mm is None:
            self._typed(self.wd_value.value())
        self.g_const.setVisible(self.h.mode == "constant")
        self.g_map.setVisible(self.h.mode == "map")
        self._info()

    def _fill(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.h.points))
        for r, pt in enumerate(self.h.points):
            for c, v in enumerate(pt):
                self.table.setItem(r, c, QtWidgets.QTableWidgetItem(f"{v:.2f}" if c < 2 else f"{v:.4f}"))
        self.table.blockSignals(False)
        self._info()

    def _info(self):
        txt = self.h.describe()
        warn = []
        if self.h.mode != "none":
            if self.fields_ccs:
                wds = [w for w in (self.h.wd_at(c) for c in self.fields_ccs) if w is not None]
                if wds:
                    txt += f" · WD over the {len(wds)} field(s): {min(wds):.4f} … {max(wds):.4f} mm"
            p = self.h.problem(self.z_cal, check_z=True)  # the one Z check: recorded at the field size's Z
            if p:
                warn.append(p)
        cap = lambda t: t[:1].upper() + t[1:]  # noqa: E731
        self.info.setText(cap(txt) + ("".join(f"\n⚠ {cap(w)}" for w in warn)))
        self.info.setStyleSheet("color:#fb4" if warn else "")

    def _here(self):
        """(x, y, z, wd) now (a stage Z other than Z_cal: a warning) – or None (the reason in the message)."""
        from ..height import z_problem

        pos, z, wd = self.stage_position(), self.stage_z(), self.wd()
        self.msg.setStyleSheet("color:#f66")
        if pos is None or z is None:
            self.msg.setText("The stage position is not known (microscope not connected?)")
            return None
        if wd is None:
            self.msg.setText("The working distance is not known (microscope not connected?)")
            return None
        p = z_problem(z, self.z_cal, "the stage")
        if p:  # recorded anyway, with a warning: the height is a WD at this Z
            p = p.replace("was recorded", "is") if self.z_cal is not None else p
            self.msg.setText("⚠ " + p[:1].upper() + p[1:])
            self.msg.setStyleSheet("color:#fb4")
        else:
            self.msg.clear()
        return float(pos[0]), float(pos[1]), float(z), float(wd)

    def record_constant(self):
        here = self._here()
        if here is not None:
            self.h.z_um = here[2]
            self.wd_value.setValue(round(here[3], 4))
            self._typed(round(here[3], 4))

    def record_point(self):
        here = self._here()
        if here is None:
            return
        c = self.to_ccs((here[0], here[1]))
        self.h.z_um = here[2]
        self.h.points.append((float(c[0]), float(c[1]), round(here[3], 4)))
        self._fill()
        self.table.selectRow(len(self.h.points) - 1)

    def _points_edited(self, *_):
        out = []
        try:
            for r in range(self.table.rowCount()):
                out.append(tuple(float(self.table.item(r, c).text()) for c in range(3)))
        except (ValueError, AttributeError):
            self.msg.setText("A point is X, Y in µm and the WD in mm")
            return
        self.msg.clear()
        self.h.points = out
        if self.h.z_um is None:
            self.h.z_um = self.z_cal
        self._info()

    def _delete_point(self):
        r = _selected_row(self.table)
        if 0 <= r < len(self.h.points):
            del self.h.points[r]
            self._fill()

    def _goto_point(self):
        r = _selected_row(self.table)
        if not 0 <= r < len(self.h.points) or self.goto is None:
            return
        x, y, wd = self.h.points[r]
        scs = self.to_scs((x, y))
        self.goto(float(scs[0]), float(scs[1]), self.z_cal, wd)

    def value(self):
        return self.h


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
    """Form for one operation; edits apply to the operation at once (``changed``).

    The window sets the providers: ``presets()`` (beam preset names | None), ``positions()``
    ({name: StagePosition}), ``chips()`` (chip names), ``top_cells(path)``, ``dose_text(op)`` (the
    doses per layer), ``local_fields(op)`` (the field name of each Local marker | None), ``current_for(op)``
    ((current pA, measured) in force at that step), ``fields_info(op)`` (text about the Exposure's fields
    and markers), ``field_centres(op)`` (CCS centres of its fields), ``field_sizes()``
    ([FieldSize]) and ``stored_beamcal()`` (the beam calibration stored for the schedule's field
    size | None)."""

    changed = QtCore.Signal()
    pickGdsRequested = QtCore.Signal()
    reloadGdsRequested = QtCore.Signal()
    #: pick markers on the plot: ("global", k) one Global marker, ("global_all", -1) all in turn, ("local", -1)
    #: Local markers added one per click, ("local_replace", r) a new position of Local marker r
    pickMarkersRequested = QtCore.Signal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.op: Operation | None = None
        self.schedule = None  # the schedule of the op (which steps are fixed)
        self.presets = lambda: None
        self.positions = lambda: {}
        self.chips = lambda: []
        self.top_cells = lambda path: []
        self.dose_text = lambda op: ""
        self.local_fields = lambda op: []
        self.current_for = lambda op: (0.0, False)
        self.plan_of = lambda op: None  # (op) -> its StepPlan | None (dwell, beam time)
        self.fields_info = lambda op: ""
        self.field_centres = lambda op: []
        self.field_sizes = lambda: []
        self.stored_beamcal = lambda: None
        self.readout = None
        self.info = None
        self.lay = QtWidgets.QVBoxLayout(self)
        self.lay.setContentsMargins(4, 4, 4, 4)
        self.title = QtWidgets.QLabel("(no step selected)")
        self.title.setStyleSheet("font-weight:bold")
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
            self.info.setText(self.fields_info(self.op))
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

    def set_op(self, op: Operation | None) -> None:
        self.op = None
        self.readout = None
        self.info = None
        self.local_table = None
        self.msg.clear()
        self.body.setParent(None)
        self.body.deleteLater()
        self.body = QtWidgets.QWidget()
        self.lay.insertWidget(1, self.body)
        if op is None:
            self.title.setText("(no step selected)")
            return
        self.op = op
        idx = next((k for k, o in enumerate(self.schedule.operations) if o is op), -1) \
            if self.schedule is not None else -1
        fixed = self.schedule is not None and self.schedule.is_fixed(idx)
        self.title.setText(op.TITLE + ("  (fixed step)" if fixed else ""))
        v = QtWidgets.QVBoxLayout(self.body)
        v.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QFormLayout()
        v.addLayout(top)
        lab = QtWidgets.QLineEdit(op.label)
        lab.setPlaceholderText("(optional)")
        lab.editingFinished.connect(lambda: self._set("label", lab.text()))
        top.addRow("label", lab)
        if not fixed:
            en = QtWidgets.QCheckBox("enabled")
            en.setChecked(op.enabled)
            en.toggled.connect(lambda on: self._set("enabled", bool(on)))
            top.addRow(en)
        if isinstance(op, ColumnSetting):
            self._column(top, first=idx == 0)
        elif isinstance(op, BeamCalibrationStep):
            self._beamcal(top)
        elif isinstance(op, BeamCurrentStep):
            self._beam_current(top, fixed)
        elif isinstance(op, Exposure):
            self._exposure(v)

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

    def _beamcal(self, f) -> None:
        op = self.op
        info = QtWidgets.QLabel(
            "On the calibration sample (Stage positions; the stage at Z_cal), focused by hand, "
            "then – when the run's chips have heights – Z moved and focused by hand again until the beam is in focus "
            "at their WD (the mean of WD2 / WD2x); the stage goes back to Z_cal afterwards.  One image of its "
            "square grid over the whole field of view, at ≤ 0.1 µm pixels (5000 × 5000 for a 500 µm field).  The "
            "fit gives the beam's X / Y scale, shear and every third-order distortion term (radial, spiral, 2-fold, 4-fold); valid for the field size, at any WD.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        f.addRow(info)
        self._int_spin(f, "image", "pixels", 200, 20000, 500, " px across")
        self._cfg_spin(f, "grid pitch", "pitch_um", lo=0.05, hi=100, decimals=3, suffix=" µm", step=0.1)
        self._int_spin(f, "frames averaged", "frames", 1, 64)
        self._cfg_spin(f, "refuse a fit worse than", "max_rms_um", 1e3, lo=1, hi=5000, decimals=0, suffix=" nm",
                       step=10)
        self._cfg_spin(f, "low-pass", "filter_periods", lo=0.5, hi=20, decimals=1, suffix=" periods", step=0.5)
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
        f.addRow("scan speed", row)
        for w in self.findChildren(QtWidgets.QSpinBox):  # pixels / frames change the time too
            w.valueChanged.connect(show_time)
        show_time()
        mm = mag_combo(op.config.focus_magnification, lambda m: self._cfg("focus_magnification", int(m)))
        mm.setToolTip("each focus by hand: zoomed in on the grid at this magnification (then at the chips' WD – it "
                      "should be close); the WD found is the one the beam is calibrated at")
        self.focus_mag = mm
        f.addRow("focus by hand at", mm)
        it = self._int_spin(f, "focus tries at the chips' WD", "focus_iterations", 1, 20)
        it.setToolTip("Z moved and focused by hand at most this many times to bring the focus to the chips' WD "
                      "(within depth of focus / 4, at least 4 fine-focus steps); more: the step fails")
        self.focus_tries = it
        ru = QtWidgets.QCheckBox("use a stored calibration of the field size (else measure)")
        ru.setChecked(op.reuse)
        ru.setToolTip("beam calibrations are stored per field size (litho.json, every accepted one); with this on "
                      "the step uses the stored one of the schedule's field size and measures nothing – it "
                      "measures when none is stored")
        ru.toggled.connect(lambda on: (self._set("reuse", bool(on)), self._stored_text()))
        f.addRow(ru)
        self.stored = QtWidgets.QLabel()
        self.stored.setWordWrap(True)
        f.addRow(self.stored)
        self._stored_text()

    def _beam_current(self, f, fixed: bool) -> None:
        op = self.op
        info = QtWidgets.QLabel("The stage goes to the Faraday cup's X / Y (Stage positions; Z is not moved), one "
                                "image finds the cup's centre, the beam is parked there and the picoammeter read. "
                                "The following Exposures calculate their dwell from that current; until it is "
                                "measured, their dwell and exposure time are planned with the beam current below.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        f.addRow(info)
        sk = QtWidgets.QCheckBox("Skip: do not measure, use the beam current below")
        sk.setChecked(op.skip)
        f.addRow(sk)
        cs = _spin(op.current_pa, 0, 1e6, 2, " pA", 10)
        cs.setSpecialValueText("not set")
        cs.setToolTip("The beam current the following Exposures calculate their dwell from (dose · step² / I): "
                      "when skipped, at run time too; else the reference until the step has measured one")
        cs.valueChanged.connect(lambda val: self._set("current_pa", float(val)))
        self.current_field = cs
        f.addRow("Beam current", cs)
        sk.toggled.connect(lambda on: self._set("skip", bool(on)))
        s = _spin(op.view_um or 0.0, 0, 5000, 1, " µm", 5)
        s.setSpecialValueText("full field")
        s.setToolTip("width of the image the cup is found in (the cup must be fully inside); lowest: the full "
                     "field of the field size")
        s.valueChanged.connect(lambda v: self._set("view_um", float(v) if v > 0 else None))
        self.cup_width = s
        f.addRow("image width", s)
        px = QtWidgets.QSpinBox()
        px.setRange(16, 4096)
        px.setValue(op.pixels)
        px.setSuffix(" px")
        px.setKeyboardTracking(False)
        px.valueChanged.connect(lambda v: self._set("pixels", int(v)))
        f.addRow("image", px)
        st = _spin(op.settle_s, 0, 60, 2, " s", 0.1)
        st.valueChanged.connect(lambda v: self._set("settle_s", float(v)))
        f.addRow("settle", st)
        n = QtWidgets.QSpinBox()
        n.setRange(1, 1000)
        n.setValue(op.samples)
        n.setKeyboardTracking(False)
        n.valueChanged.connect(lambda v: self._set("samples", int(v)))
        f.addRow("readings averaged", n)
        fc = next((p for p in (self.positions() or {}).values() if getattr(p, "role", "") == "faraday"), None)
        lab = QtWidgets.QLabel(f"Faraday cup at ({fc.x:.1f}, {fc.y:.1f}) µm" if fc is not None
                               else "the Faraday cup's position is not recorded (Stage positions)")
        lab.setStyleSheet("color:#9aa" if fc is not None else "color:#f88")
        f.addRow(lab)
        self._current_map(f)

    def _current_map(self, f) -> None:
        """Use saved beam current map, and the optional Map beam current group: the grid, its extent and
        the images' pixels."""
        op = self.op
        us = QtWidgets.QCheckBox("Use saved beam current map")
        us.setChecked(op.use_saved_map)
        us.setToolTip("the beam current map saved for the schedule's field size (measured by an earlier Map beam "
                      "current; Calibration → Field sizes… shows it) corrects the following Exposures' dwell – also "
                      "when the step is skipped.  Map beam current on: measured again (and saved) instead")
        us.toggled.connect(lambda on: self._set("use_saved_map", bool(on)))
        self.use_saved_map = us
        f.addRow(us)
        g = QtWidgets.QGroupBox("Map beam current (across the field)")
        g.setCheckable(True)
        g.setChecked(op.map_current)
        g.setToolTip("the stage moves the Faraday cup to an nx × ny grid of points of the field; at each a full-field "
                     "image finds it (or you click its centre) and the current is read there.  The following "
                     "Exposures' dwell is corrected point by point by the current there against the centre's, in "
                     "whole samples (the point step stays)")
        g.toggled.connect(lambda on: self._set("map_current", bool(on)))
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
        """What is stored for the schedule's field size (and what the step will do)."""
        lab = getattr(self, "stored", None)
        if lab is None or not isinstance(self.op, BeamCalibrationStep):
            return
        fs = self.schedule.field_size if self.schedule is not None else ""
        bc = self.stored_beamcal()
        if not fs:
            text, col = "no field size chosen (the first Column setting)", "#fb4"
        elif bc is None:
            text, col = f"none stored for field size {fs}: the step measures", "#9aa"
        else:
            text = (f"stored for field size {fs} ({bc.created.replace('T', ' ')}): {bc.describe()}"
                    + (" – used, nothing measured" if self.op.reuse else " – not used: the step measures a new one"))
            col = "#5d5" if self.op.reuse else "#9aa"
        lab.setText(text)
        lab.setStyleSheet(f"color:{col}")

    def _column(self, f, first: bool = False) -> None:
        op = self.op
        if first:
            fs = QtWidgets.QComboBox()
            for s in self.field_sizes() or []:
                fs.addItem(s.describe(), s.name)
            if op.field_size and fs.findData(op.field_size) < 0:
                fs.addItem(f"{op.field_size} (unknown)", op.field_size)
            if not op.field_size:
                fs.insertItem(0, "(choose a field size)", "")
            fs.setCurrentIndex(max(0, fs.findData(op.field_size)))
            fs.setToolTip("the schedule's field size (Calibration → Field sizes…): the run sets its magnification "
                          "and the stage Z (1000 × the nominal WD); the WD only when more than 2 mm from the "
                          "nominal; then you focus by hand")
            fs.currentIndexChanged.connect(lambda _: self._set("field_size", fs.currentData() or ""))
            f.addRow("field size", fs)
            self.field_size_combo = fs
        pr = QtWidgets.QComboBox()
        pr.addItem("Keep as is", KEEP_AS_IS)
        for n in self.presets() or []:
            pr.addItem(n, n)
        if op.preset and pr.findData(op.preset) < 0:
            pr.addItem(f"{op.preset} (unknown)", op.preset)
        pr.setCurrentIndex(max(0, pr.findData(op.preset)))
        pr.setToolTip("a beam preset of the microscope module (Microscope → Beam presets…)")
        pr.currentIndexChanged.connect(lambda _: self._set("preset", pr.currentData()))
        f.addRow("beam", pr)
        if not first:
            note = QtWidgets.QLabel("Another beam: its current is not known – add a Measure beam current step "
                                    "after this one.")
            note.setWordWrap(True)
            note.setStyleSheet("color:#9aa")
            f.addRow(note)
        if not first:
            note = QtWidgets.QLabel("The field size is the schedule's (the first Column setting).")
            note.setStyleSheet("color:#9aa")
            f.addRow(note)

    # ---------------------------------------------------------------- exposure
    def _exposure(self, v) -> None:
        op = self.op

        # --- chip and GDS
        g = QtWidgets.QGroupBox("Pattern (GDS top level = CCS − offset; one field per top-level cell)")
        f = QtWidgets.QFormLayout(g)
        chip = QtWidgets.QComboBox()
        for n in self.chips():
            chip.addItem(n, n)
        if op.chip and chip.findData(op.chip) < 0:
            chip.addItem(f"{op.chip} (unknown)", op.chip)
        chip.setCurrentIndex(max(0, chip.findData(op.chip)))
        chip.currentIndexChanged.connect(lambda _: self._set("chip", chip.currentData() or ""))
        f.addRow("chip", chip)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton(os.path.basename(op.path) if op.path else "Choose GDS file…")
        b.setToolTip(op.path or "no file: the step aligns only")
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
        f.addRow("file", row)
        if op.path:
            top = QtWidgets.QComboBox()
            top.addItem("(the only top-level cell)", "")
            try:
                names = self.top_cells(op.path)
            except Exception as e:  # noqa: BLE001
                names = []
                self.msg.setText(f"{type(e).__name__}: {e}")
            for n in names:
                top.addItem(n, n)
            if op.top and top.findData(op.top) < 0:
                top.addItem(op.top, op.top)
            top.setCurrentIndex(max(0, top.findData(op.top)))
            top.currentIndexChanged.connect(lambda _: self._set("top", top.currentData() or ""))
            f.addRow("top cell", top)
            lay_ed = QtWidgets.QLineEdit(_layers_text(op.layers))
            lay_ed.setPlaceholderText("all layers (e.g. 1/0, 2)")
            lay_ed.editingFinished.connect(lambda: self._set_layers(lay_ed.text()))
            f.addRow("layers", lay_ed)
        f.addRow("offset (GDS origin in CCS)", _pair(*op.offset, lambda p: self._set("offset", p)))
        co = QtWidgets.QCheckBox("field centre = the cell's origin (else its bounding-box centre)")
        co.setChecked(op.cell_origin)
        co.toggled.connect(lambda on: self._set("cell_origin", bool(on)))
        f.addRow(co)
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
            f.addRow("dose factor", self.dose_label)
            d = self._spin_for(f, "dose", "dose_uC_cm2", lo=0.001, hi=1e6, decimals=2, suffix=" µC/cm²", step=10)
            d.setToolTip("area dose (× the dose factor of the GDS datatype); the dwell per point is calculated from "
                         "the beam current: dwell = dose · step² / I")
            st = self._spin_for(f, "point step", "step_nm", lo=0.1, hi=1e5, decimals=2, suffix=" nm", step=1)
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
            f.addRow("markers", n)
            for k, mk in enumerate(op.global_markers):
                row = QtWidgets.QHBoxLayout()
                row.addWidget(_pair(*mk, lambda p, k=k: self._set_marker(k, p)), 1)
                b = QtWidgets.QPushButton("Pick")
                b.setToolTip("click a polygon corner or centre of the GDS on the plot (any layer)")
                b.clicked.connect(lambda _=False, k=k: self.pickMarkersRequested.emit("global", k))
                row.addWidget(b)
                f.addRow(f"marker {k + 1}", row)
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
            self._spin_for(g, "marker view", "view_um", lo=0.01, hi=1e5)
        if op.global_align:
            t = self._spin_for(g, "alignment tolerance", "align_tolerance_um", lo=0.001, hi=100, step=0.1)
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
        f.addRow("copies", row)
        f.addRow("shift (dx, dy)", _pair(*op.array_pitch, lambda p: (self._set("array_pitch", p), show())))
        ds = _spin(op.array_dose_step, -10, 10, 3, "", 0.05)
        ds.setToolTip("copy (i, j) is written at dose factor 1 + (j·nx + i)·Δ (× the GDS datatype's factor); "
                      "copy (0, 0) first, X fastest")
        ds.valueChanged.connect(lambda val: (self._set("array_dose_step", float(val)), show()))
        self.array_step = ds
        f.addRow("dose factor increment Δ", ds)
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
            lab.setText(f"{n} copies, dose factor {lo:.3f} … {hi:.3f} ({o.dose_uC_cm2 * lo:.4g} … "
                        f"{o.dose_uC_cm2 * hi:.4g} µC/cm² before the GDS's factor)")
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
            self.readout.setText(text)
            self.readout.setStyleSheet("color:#9aa" if measured or cur > 0 else "color:#f88")

    def _set_layers(self, text: str) -> None:
        try:
            self._set("layers", _parse_layers(text))
            self.msg.clear()
        except ValueError:
            self.msg.setText("layers: e.g. 1/0, 2 (layer/datatype, or a layer number)")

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
            self.msg.setText("a local marker is (X, Y) in µm")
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
            self.msg.setText("select the marker(s) to remove in the table")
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
            self.msg.setText("select one marker to replace in the table")
            return
        self.pickMarkersRequested.emit("local_replace", rows[0])


# ====================================================================== schedule
class ScheduleTab(QtWidgets.QWidget):
    """Steps list, step editor, schedule settings, run controls."""

    changed = QtCore.Signal()
    selectionChanged = QtCore.Signal(int)
    runRequested = QtCore.Signal(int)  # from this step
    pauseRequested = QtCore.Signal(bool)
    abortRequested = QtCore.Signal()
    clearCurrentRequested = QtCore.Signal()  # Clear Measured Current

    def __init__(self, parent=None):
        super().__init__(parent)
        self.schedule = None
        self.plans = None
        self.states: list = []
        self.new_exposure = lambda: Exposure()  # what Add → Exposure adds (the window sets the chip)
        self.output_rate = lambda: None  # () -> the DAQ's output rate the exposure streams at (the window sets it)
        self.measured_map = lambda: None  # () -> the beam current map measured last (the window sets it)
        t = QtWidgets.QTableWidget(0, 2)
        t.setHorizontalHeaderLabels(["Step", "Dose · dwell"])
        t.verticalHeader().setVisible(False)
        t.setShowGrid(False)
        t.setWordWrap(False)
        t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        t.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        t.verticalHeader().setDefaultSectionSize(t.fontMetrics().height() + 6)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        hh.setHighlightSections(False)
        t.currentCellChanged.connect(lambda r, _c, pr, _pc: self._select(r) if r != pr else None)
        self.table = t
        add = QtWidgets.QToolButton()
        add.setText("Add ▾")
        add.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        m = QtWidgets.QMenu(add)
        m.addAction(Exposure.TITLE, lambda: self.add_op(self.new_exposure()))
        m.addAction(ColumnSetting.TITLE, lambda: self.add_op(ColumnSetting()))
        m.addAction(BeamCalibrationStep.TITLE, lambda: self.add_op(self._new_beamcal()))
        m.addAction(BeamCurrentStep.TITLE, lambda: self.add_op(self._new_beam_current()))
        add.setMenu(m)
        self.add_menu = m
        self.b_add = add
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(add)
        self.b_dup = QtWidgets.QToolButton(text="Dup", toolTip="duplicate the selected step")
        self.b_del = QtWidgets.QToolButton(text="Del", toolTip="delete the selected step (not the three fixed "
                                                                    "first steps)")
        self.b_up = QtWidgets.QToolButton(text="▲", toolTip="move up")
        self.b_down = QtWidgets.QToolButton(text="▼", toolTip="move down")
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
        self.b_clear_current.setToolTip("forget the beam current (and beam current map) measured last: the Exposures "
                                        "are planned with the typed reference current again, and a run from a later "
                                        "step needs a new measurement (the saved maps per field size stay)")
        self.b_clear_current.setEnabled(False)
        self.b_clear_current.clicked.connect(self.clearCurrentRequested.emit)
        bar.addWidget(self.b_clear_current)

        self.editor = OpEditor()
        self.editor.changed.connect(self._op_edited)
        self.warn = QtWidgets.QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color:#f88")

        self.s_policy = QtWidgets.QComboBox()
        for k, t in (("ask", "ask (skip or abort)"), ("skip", "skip the field"), ("abort", "abort the schedule")):
            self.s_policy.addItem(t, k)
        self.s_fill = QtWidgets.QComboBox()
        self.s_fill.addItems(["x", "y"])
        sg = QtWidgets.QGroupBox("Schedule settings")
        sf = QtWidgets.QFormLayout(sg)
        self.s_maxz = _spin(2000.0, 1, 50000, 0, " µm", 100)
        self.s_maxz.setToolTip("a stage Z move larger than this (to bring a sample into focus) fails the step: "
                               "a wrong height or WD must not drive the sample into the lens")
        sf.addRow("pattern outside the FoV", self.s_policy)
        sf.addRow("area fill direction", self.s_fill)
        sf.addRow("largest Z move", self.s_maxz)
        self.s_policy.currentIndexChanged.connect(self._settings_edited)
        self.s_fill.currentIndexChanged.connect(self._settings_edited)
        self.s_maxz.valueChanged.connect(self._settings_edited)

        self.b_run = QtWidgets.QPushButton("Run")
        self.b_run.setToolTip("run the schedule from the first step")
        self.b_run.clicked.connect(lambda: self.runRequested.emit(0))
        self.b_from = QtWidgets.QPushButton("Run from selected")
        self.b_from.setToolTip("from the selected step, skipping the three fixed steps – only when the column is "
                               "at the schedule's WD and the beam and field calibrations are in force")
        self.b_from.clicked.connect(lambda: self.runRequested.emit(max(0, self.table.currentRow())))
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
        tl.addWidget(self.table, 1)
        sp.addWidget(top)
        bottom = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.editor)
        bl.addWidget(self.warn)
        bl.addWidget(sg)
        bl.addStretch(1)
        sc = QtWidgets.QScrollArea()
        sc.setWidget(bottom)
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        sp.addWidget(sc)
        sp.setSizes([220, 620])
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(sp, 1)
        lay.addLayout(rb)
        self.set_running(False)

    # ---------------------------------------------------------------- model
    def set_schedule(self, schedule) -> None:
        self.schedule = schedule
        self.editor.schedule = schedule
        self.states = ["pending"] * len(schedule)
        st = schedule.settings
        self.s_maxz.blockSignals(True)
        self.s_maxz.setValue(st.max_z_change_um)
        self.s_maxz.blockSignals(False)
        for w, val in ((self.s_policy, self.s_policy.findData(st.on_out_of_field)),
                       (self.s_fill, self.s_fill.findText(st.fill_direction))):
            w.blockSignals(True)
            w.setCurrentIndex(max(0, val))
            w.blockSignals(False)
        self.refresh(select=0)

    def set_plans(self, plans) -> None:
        self.plans = plans
        self._update_items()
        self._show_warnings()
        self.editor._readout()
        self.editor.refresh_info()

    def set_state(self, index: int, state: str, message: str = "") -> None:
        if 0 <= index < len(self.states):
            self.states[index] = state
            self._update_item(index, message)

    def reset_states(self) -> None:
        self.states = ["pending"] * len(self.schedule or [])
        self._update_items()

    def refresh(self, select: int | None = None) -> None:
        cur = self.table.currentRow() if select is None else select
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        if len(self.states) != len(self.schedule):
            self.states = (self.states + ["pending"] * len(self.schedule))[:len(self.schedule)]
        self.table.setRowCount(len(self.schedule))
        for i in range(len(self.schedule)):
            for c in (0, 1):
                self.table.setItem(i, c, QtWidgets.QTableWidgetItem())
        self._update_items()
        cur = max(0, min(cur, len(self.schedule) - 1))
        self.table.setCurrentCell(cur, 0)
        self.table.blockSignals(False)
        self._select(cur)
        self.count.setText(f"{len(self.schedule)} steps")

    def _update_items(self) -> None:
        for i in range(self.table.rowCount()):
            self._update_item(i)

    def row_text(self, i: int, column: int = 0) -> str:
        it = self.table.item(i, column)
        return it.text() if it is not None else ""

    def _dose_cell(self, op, p) -> tuple:
        """Column 2: (text, tooltip, colour | None) – an Exposure's actual dose and dwell ("–": not known
        yet), a Measure beam current step's current."""
        if isinstance(op, BeamCurrentStep):
            if p is None:
                return "", "", None
            if op.active:
                if p.beam_measured and p.beam_pa:
                    m = self.measured_map() if op.map_current else None
                    if m is not None:
                        lo, hi = m.spread()
                        return (f"{p.beam_pa:.4g} pA, map {100 * lo:+.1f}…{100 * hi:+.1f} %",
                                f"the beam current measured; across the field: {m.describe()} (the following "
                                "Exposures' dwell corrected by it)", None)
                    return f"{p.beam_pa:.4g} pA", "the beam current measured", None
                return ((f"{op.current_pa:g} pA (ref.)", "the reference current until the step measures one", None)
                        if op.current_pa else ("– pA", "measured when the step runs", None))
            return (f"{op.current_pa:g} pA", "typed (not measured)", None) if op.current_pa \
                else ("– pA", "skipped, no current typed", "#f88")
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
        tip = (f"dose (× the GDS datatype's factor), dwell per point – whole samples at {p.rate / 1e6:.4g} MS/s, at least {p.min_samples} "
               f"({p.min_samples / p.rate * 1e6:.3g} µs) – "
               f"and the point step written (nominal {op.step_nm:g} nm, scaled so the dose stays exact)")
        if bad:
            tip += f"; the step is more than {STEP_WARN_RATIO:g}× off the nominal one: change the current, dose or step"
        return text, tip, "#fb4" if bad else None

    def _update_item(self, i: int, message: str = "") -> None:
        it = self.table.item(i, 0)
        it2 = self.table.item(i, 1)
        if it is None or it2 is None or i >= len(self.schedule):
            return
        op = self.schedule[i]
        st = self.states[i] if i < len(self.states) else "pending"
        p = self.plans[i] if self.plans is not None and i < len(self.plans) else None
        warns = p.warnings if p is not None else []
        nf = f" ({len(p.fields)} fields)" if p is not None and isinstance(op, Exposure) and p.fields else ""
        if isinstance(op, BeamCalibrationStep) and op.reuse and p is not None:
            nf = (f" (stored {p.beamcal.created.replace('T', ' ')})" if p.beamcal is not None
                  else " (none stored: measures)")
        title = op.title()
        if isinstance(op, Exposure) and not op.alignment_only and p is not None and p.beam_time_s is not None:
            nf += f" – ≈ {format_duration(p.beam_time_s)}"
        text2, tip2, col2 = self._dose_cell(op, p)
        it2.setText(text2)
        it2.setToolTip(tip2)
        it.setText(f"{i + 1}. {STATE_MARK[st]}{title}{nf}" + ("  ⚠" if warns else "")
                   + (f"  – {message}" if message and st == "running" else ""))
        tip = "\n".join(warns)
        if message:
            tip = (tip + "\n" if tip else "") + message
        it.setToolTip(tip)
        col = STATE_COLORS.get(st)
        if not op.enabled:
            col = "#777"
        elif col is None and warns:
            col = "#f88"
        it.setForeground(QtGui.QBrush(QtGui.QColor(col)) if col else QtGui.QBrush())
        c2 = "#777" if not op.enabled else col2
        it2.setForeground(QtGui.QBrush(QtGui.QColor(c2)) if c2 else QtGui.QBrush())
        f = it.font()
        f.setStrikeOut(not op.enabled)
        f.setBold(isinstance(op, ColumnSetting) or self.schedule.is_fixed(i))
        it.setFont(f)

    def _show_warnings(self) -> None:
        i = self.table.currentRow()
        w = self.plans[i].warnings if self.plans is not None and 0 <= i < len(self.plans) else []
        self.warn.setText("\n".join("⚠ " + x for x in w))

    def _select(self, i: int) -> None:
        ok = self.schedule is not None and 0 <= i < len(self.schedule)
        self.editor.set_op(self.schedule[i] if ok else None)
        self._show_warnings()
        self._sync_buttons()
        self.selectionChanged.emit(i)

    def _sync_buttons(self) -> None:
        i = self.table.currentRow()
        s = self.schedule
        n = len(s) if s is not None else 0
        idle = self.b_run.isEnabled()
        self.b_del.setEnabled(idle and s is not None and s.can_delete(i))
        self.b_dup.setEnabled(idle and s is not None and not s.is_fixed(i) and 0 <= i < n)
        self.b_up.setEnabled(idle and s is not None and s.can_move(i, i - 1))
        self.b_down.setEnabled(idle and s is not None and s.can_move(i, i + 1))

    def selected(self) -> int:
        return self.table.currentRow()

    def select(self, i: int) -> None:
        self.table.setCurrentCell(i, 0)

    def _op_edited(self) -> None:
        self._update_item(self.table.currentRow())
        self.changed.emit()

    def _settings_edited(self, *_):
        if self.schedule is None:
            return
        self.schedule.settings.on_out_of_field = self.s_policy.currentData()
        self.schedule.settings.fill_direction = self.s_fill.currentText()
        self.schedule.settings.max_z_change_um = float(self.s_maxz.value())
        self.changed.emit()

    def _new_beamcal(self) -> BeamCalibrationStep:
        from ..beamcal import BeamCalConfig

        return BeamCalibrationStep(config=BeamCalConfig.from_dict(self.schedule[1].config.to_dict()))

    def _new_beam_current(self) -> BeamCurrentStep:
        from ..schedule import op_from_dict

        fixed = self.schedule[2]
        op = op_from_dict(fixed.to_dict())
        op.skip, op.label, op.enabled = False, "", True
        return op

    # ---------------------------------------------------------------- edits
    def add_op(self, op: Operation) -> None:
        from ..schedule import FIXED_STEPS

        i = self.table.currentRow()
        at = len(self.schedule) if i < 0 else max(i + 1, len(FIXED_STEPS))
        self.schedule.operations.insert(at, op)
        self.states.insert(at, "pending")
        self.refresh(select=at)
        self.changed.emit()

    def duplicate(self) -> None:
        from ..schedule import op_from_dict

        i = self.table.currentRow()
        if i > 0:
            self.add_op(op_from_dict(self.schedule[i].to_dict()))

    def delete(self) -> None:
        i = self.table.currentRow()
        if not self.schedule.can_delete(i):
            return
        del self.schedule.operations[i]
        del self.states[i]
        self.refresh(select=min(i, len(self.schedule) - 1))
        self.changed.emit()

    def move(self, d: int) -> None:
        i = self.table.currentRow()
        j = i + d
        if not self.schedule.can_move(i, j):
            return
        ops = self.schedule.operations
        ops[i], ops[j] = ops[j], ops[i]
        self.states[i], self.states[j] = self.states[j], self.states[i]
        self.refresh(select=j)
        self.changed.emit()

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
        self.b_add.setEnabled(not on)
        self._sync_buttons()
