"""Dialogs of the litho window: stage settings, moving a chip / the stage, the field sizes, the
field calibration."""
from __future__ import annotations

import math

from PySide6 import QtCore, QtGui, QtWidgets

from ..coords import S3000_AXES, StageAxes
from .tabs import _selected_row, _spin, _table

__all__ = ["ExchangePositionDialog", "SampleStagesDialog", "StageAxesDialog", "MoveFieldsDialog", "MoveStageDialog", "FieldSizesDialog", "FieldCalSetupDialog"]


class SampleStagesDialog(QtWidgets.QDialog):
    """The sample stages (mounts) the toolbar's stage list offers: name and diameter (mm), all round,
    centred on the Stage center (*centre_um*, the Stage tab's).  :meth:`value` is the edited ``{name:
    diameter mm}`` (ValueError for a bad row).  Display only."""

    COLS = ["Name", "Diameter (mm)"]

    def __init__(self, stages: dict, parent=None, centre_um=None):
        super().__init__(parent)
        from ..settings import SAMPLE_STAGE_CENTRE_UM

        self.setWindowTitle("Sample stages")
        cx, cy = centre_um if centre_um is not None else SAMPLE_STAGE_CENTRE_UM
        info = QtWidgets.QLabel(f"The stages Show Stage's menu offers (toolbar).  It outlines the chosen one in "
                                f"grey, centred on the Stage center (Stage tab): stage ({cx / 1000:g} mm, "
                                f"{cy / 1000:g} mm).  Display only: no effect on exposure.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        self.table = _table(self.COLS)
        for n, d in stages.items():
            self._add_row(n, d)
        self.table.itemChanged.connect(self._update)
        b_add = QtWidgets.QPushButton("Add")
        b_add.clicked.connect(lambda: self._add_row(self._new_name(), 25.0))
        b_del = QtWidgets.QPushButton("Delete")
        b_del.clicked.connect(self._delete)
        h = QtWidgets.QHBoxLayout()
        h.addWidget(b_add)
        h.addWidget(b_del)
        h.addStretch(1)
        self.msg = QtWidgets.QLabel()
        self.msg.setStyleSheet("color:#f66")
        self.bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addWidget(self.table, 1)
        lay.addLayout(h)
        lay.addWidget(self.msg)
        lay.addWidget(self.bb)
        self._update()
        self.resize(460, 300)

    def _new_name(self) -> str:
        names = {self.table.item(r, 0).text() for r in range(self.table.rowCount())}
        k = 1
        while f"Stage {k}" in names:
            k += 1
        return f"Stage {k}"

    def _add_row(self, name: str, diameter_mm: float) -> None:
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QtWidgets.QTableWidgetItem(str(name)))
        self.table.setItem(r, 1, QtWidgets.QTableWidgetItem(f"{float(diameter_mm):g}"))
        self.table.blockSignals(False)
        self._update()

    def _delete(self) -> None:
        r = _selected_row(self.table)
        if r >= 0:
            self.table.removeRow(r)
            self._update()

    def value(self) -> dict:
        out = {}
        for r in range(self.table.rowCount()):
            name = (self.table.item(r, 0).text() or "").strip()
            if not name:
                raise ValueError(f"Row {r + 1}: a name")
            try:
                d = float(self.table.item(r, 1).text())
            except (ValueError, AttributeError) as e:
                raise ValueError(f"Row {r + 1}: the diameter is a number in mm") from e
            if not d > 0:
                raise ValueError(f"Row {r + 1}: the diameter is above 0")
            if name in out:
                raise ValueError(f"Two stages are named {name!r}")
            out[name] = d
        return out

    def _update(self, *_):
        if not hasattr(self, "bb"):
            return
        try:
            self.value()
            self.msg.clear()
            ok = True
        except ValueError as e:
            self.msg.setText(str(e))
            ok = False
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(ok)


class ExchangePositionDialog(QtWidgets.QDialog):
    """Where the Exchange Position button (Stage group) takes the stage: X, Y, Z, T, R.  *current*: {axis: where it
    is now} (an axis None: not read).  Only edits: the stage does not move."""

    def __init__(self, position: dict, current: dict | None = None, parent=None):
        super().__init__(parent)
        from ...microscope.stage import T_SOFT_LIMITS_DEG
        from ..settings import EXCHANGE_POSITION

        self.setWindowTitle("Exchange position")
        self.current = {a: (current or {}).get(a) for a in EXCHANGE_POSITION}
        info = QtWidgets.QLabel("Where the Exchange Position button in the Stage group takes the stage.  "
                                "The stage does not move now.")
        info.setWordWrap(True)
        f = QtWidgets.QFormLayout()
        self.boxes = {}
        for a in EXCHANGE_POSITION:
            if a in "XYZ":
                b = _spin(0.0, 0, 1e6, 1, " µm", 100)
            else:
                lo, hi = T_SOFT_LIMITS_DEG if a == "T" else (-360, 360)
                b = _spin(0.0, lo, hi, 3, "°", 1)
            self.boxes[a] = b
            f.addRow(a, b)
        self.b_current = QtWidgets.QPushButton("Use current position")
        self.b_current.setToolTip("fill in where the stage is now")
        self.b_current.setEnabled(all(v is not None for v in self.current.values()))
        self.b_current.clicked.connect(lambda: self.set_value(self.current))
        self.b_defaults = QtWidgets.QPushButton("Restore defaults")
        self.b_defaults.clicked.connect(lambda: self.set_value(EXCHANGE_POSITION))
        h = QtWidgets.QHBoxLayout()
        h.addWidget(self.b_current)
        h.addWidget(self.b_defaults)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addLayout(f)
        lay.addLayout(h)
        lay.addWidget(bb)
        self.set_value(position)

    def set_value(self, position: dict) -> None:
        for a, b in self.boxes.items():
            v = float(position[a])
            b.setValue(math.remainder(v, 360.0) if a == "R" and abs(v) > 360.0 else v)

    def value(self) -> dict:
        return {a: float(b.value()) for a, b in self.boxes.items()}


class StageAxesDialog(QtWidgets.QDialog):
    """Stage settings of the litho module: the position tolerance.  The stage axes (mirror) are shown
    only: they are a hardware setting (Hardware → Configure… → Microscope)."""

    def __init__(self, axes: StageAxes, parent=None, tolerance_um: float = 0.5):
        super().__init__(parent)
        self.setWindowTitle("Stage settings")
        self.axes = axes
        text = QtWidgets.QLabel(
            f"Stage axes: {axes.describe()}.\nThey are set in the easyEBL menu: Hardware → Configure… → "
            "Devices → Microscope (mirror X: moving the stage to +X moves the image of the sample to +x).")
        text.setWordWrap(True)
        self.tol = _spin(tolerance_um, 0.01, 1000, 2, " µm", 0.1)
        self.tol.setToolTip("A schedule step fails when the stage reads back farther than this from its target")
        tf = QtWidgets.QFormLayout()
        tf.addRow("Position tolerance", self.tol)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(text)
        lay.addLayout(tf)
        lay.addWidget(bb)
        self.resize(520, 200)

    def value(self) -> StageAxes:
        return self.axes

    def tolerance(self) -> float:
        return float(self.tol.value())


class MoveFieldsDialog(QtWidgets.QDialog):
    """Move a chip (its nominal CCS origin, with all its fields): a reference point → a target stage position.

    *anchors*: {key: (label, (x, y) | None)} – e.g. the first field's centre, the pattern centre (of
    the bounding box of all fields); the "marker" key holds a list ``[(label, (x, y))]`` instead – the
    chip's Global and Local markers, chosen in a dropdown (empty: not available).
    *stage* / *click*: the current stage position and the clicked plot position (None: unknown).

    *Select on screen* (the Move group): the dialog closes with :attr:`PICK` – the window then picks a
    point on the stage plot (snapping to the chip's polygons) and opens the dialog again with it
    (*picked*, stage µm) and the choices as they were (*state*, from :meth:`state`)."""

    PICK = 2  # exec() result: pick the reference point on screen

    def __init__(self, anchors: dict, stage=None, click=None, parent=None, picked=None, state: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Move pattern")
        self.picked = None if picked is None else (float(picked[0]), float(picked[1]))
        self.anchors = dict(anchors)
        self.anchors["screen"] = ("Select on screen", self.picked)
        self.markers = list(self.anchors["marker"][1] or []) if "marker" in self.anchors else []
        self.targets = {"stage": ("Current stage position", stage), "click": ("Clicked position", click),
                        "abs": ("Stage coordinate", None)}
        self.from_group = QtWidgets.QButtonGroup(self)
        self.to_group = QtWidgets.QButtonGroup(self)
        gf = QtWidgets.QGroupBox("Move")
        lf = QtWidgets.QVBoxLayout(gf)
        self.from_buttons = {}
        for k, (label, pt) in self.anchors.items():
            if k == "screen":
                b = QtWidgets.QRadioButton(label + (f"  ({pt[0]:.2f}, {pt[1]:.2f})" if pt is not None else
                                                    "  (click a point on the stage plot)"))
                b.setToolTip("Pick the reference point on the stage plot: a click snaps to the nearest corner or "
                             "centre of the chip's polygons; Shift-click: the point itself; Esc: back")
                b.clicked.connect(lambda *_: self.done(self.PICK))  # also when chosen already: pick again
            elif k == "marker":
                b = QtWidgets.QRadioButton(label + ("" if self.markers else "  (none)"))
                b.setEnabled(bool(self.markers))
                self.marker = QtWidgets.QComboBox()
                for j, (ml, mp) in enumerate(self.markers):
                    self.marker.addItem(f"{ml}  ({mp[0]:.2f}, {mp[1]:.2f})", j)
                self.marker.setEnabled(bool(self.markers))
                self.marker.currentIndexChanged.connect(lambda *_: self._pick_marker())
                self.marker.activated.connect(lambda *_: self._pick_marker())
                self.from_group.addButton(b)
                self.from_buttons[k] = b
                hm = QtWidgets.QHBoxLayout()
                hm.addWidget(b)
                hm.addWidget(self.marker, 1)
                lf.addLayout(hm)
                continue
            else:
                b = QtWidgets.QRadioButton(label + (f"  ({pt[0]:.2f}, {pt[1]:.2f})" if pt is not None else "  (none)"))
                b.setEnabled(pt is not None)
            self.from_group.addButton(b)
            self.from_buttons[k] = b
            lf.addWidget(b)
        gt = QtWidgets.QGroupBox("To")
        lt = QtWidgets.QVBoxLayout(gt)
        self.to_buttons = {}
        for k, (label, pt) in self.targets.items():
            text = label if k == "abs" else label + (f"  ({pt[0]:.2f}, {pt[1]:.2f})" if pt is not None else
                                                     "  (unknown)")
            b = QtWidgets.QRadioButton(text)
            b.setEnabled(k == "abs" or pt is not None)
            self.to_group.addButton(b)
            self.to_buttons[k] = b
            lt.addWidget(b)
        self.ax, self.ay = _spin(0, decimals=3), _spin(0, decimals=3)
        h = QtWidgets.QHBoxLayout()
        h.addSpacing(20)
        h.addWidget(self.ax)
        h.addWidget(self.ay)
        lt.addLayout(h)
        self.shift = QtWidgets.QLabel()
        for b in list(self.from_buttons.values()) + list(self.to_buttons.values()):
            b.toggled.connect(self._update)
        self.ax.valueChanged.connect(self._update)
        self.ay.valueChanged.connect(self._update)
        if state and 0 <= int(state.get("marker", -1)) < len(self.markers):
            self.marker.blockSignals(True)
            self.marker.setCurrentIndex(int(state["marker"]))
            self.marker.blockSignals(False)
        first = "screen" if self.picked is not None else next(
            (k for k, b in self.from_buttons.items() if k != "screen" and b.isEnabled()), None)
        if (state and self.picked is None and state.get("from") in self.from_buttons
                and self.from_buttons[state["from"]].isEnabled() and state["from"] != "screen"):
            first = state["from"]
        if first is not None:
            self.from_buttons[first].setChecked(True)
            pt = self._anchor(first)
            self.ax.setValue(pt[0])
            self.ay.setValue(pt[1])
        to = state.get("to") if state else None
        for k in ((to,) if to in self.to_buttons else ()) + ("click", "stage", "abs"):
            if self.to_buttons[k].isEnabled():
                self.to_buttons[k].setChecked(True)
                break
        if state and "abs" in state:
            self.ax.setValue(state["abs"][0])
            self.ay.setValue(state["abs"][1])
        self.bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setText("Move")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(gf)
        lay.addWidget(gt)
        lay.addWidget(self.shift)
        lay.addWidget(self.bb)
        self._update()

    def state(self) -> dict:
        """The choices (for opening the dialog again after Select on screen)."""
        return {"from": self._key(self.from_buttons), "to": self._key(self.to_buttons),
                "abs": (self.ax.value(), self.ay.value()),
                "marker": self.marker.currentIndex() if self.markers else -1}

    def _key(self, buttons: dict) -> str | None:
        return next((k for k, b in buttons.items() if b.isChecked()), None)

    def _anchor(self, k: str):
        """The reference point of anchor *k* (the marker: the one chosen in the dropdown), or None."""
        if k == "marker":
            j = self.marker.currentIndex() if self.markers else -1
            return self.markers[j][1] if 0 <= j < len(self.markers) else None
        return self.anchors[k][1]

    def _pick_marker(self) -> None:
        """A marker chosen in the dropdown: *Selected marker* too."""
        b = self.from_buttons.get("marker")
        if b is not None and b.isEnabled() and not b.isChecked():
            b.setChecked(True)
        self._update()

    def source(self):
        k = self._key(self.from_buttons)
        return None if k is None else self._anchor(k)

    def target(self):
        k = self._key(self.to_buttons)
        if k is None:
            return None
        if k == "abs":
            return (self.ax.value(), self.ay.value())
        return self.targets[k][1]

    def value(self) -> tuple | None:
        """(dx, dy) stage µm, or None."""
        a, b = self.source(), self.target()
        if a is None or b is None:
            return None
        return (float(b[0] - a[0]), float(b[1] - a[1]))

    def _update(self, *_):
        self.ax.setEnabled(self.to_buttons["abs"].isChecked())
        self.ay.setEnabled(self.to_buttons["abs"].isChecked())
        v = self.value()
        self.shift.setText("Chip origin moves by " + (f"({v[0]:+.3f}, {v[1]:+.3f}) µm" if v else "–"))
        if hasattr(self, "bb"):
            self.bb.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(v is not None)


class MoveStageDialog(QtWidgets.QDialog):
    """Move the stage in X / Y only (Z and the focus stay): to the clicked position, to or by typed
    coordinates (of the chip or of the stage), to a marker of the chip, or to a named stage position.

    Every target is ``(label, (x, y))`` in SCS µm.  *click*: a target or None; *markers*: {chip name:
    [targets]}; *positions*: [targets]; *chip*: the chip shown first; *maps*: {chip name:
    :class:`~easyebl.litho.coords.ChipTransform`} for the chip coordinates; *stage*: a function giving the
    stage position (x, y) now, or None; *axes*: the stage axes – *By* in chip coordinates needs only
    directions (as shown on the plot), so it works without a chip too.

    Shown first: the clicked position when there is one (the plot's context menu), else *By*."""

    CHIP, STAGE = "chip", "stage"

    def __init__(self, click=None, markers=None, positions=(), chip: str = "", parent=None, maps=None, stage=None,
                 axes: StageAxes = S3000_AXES):
        super().__init__(parent)
        self.setWindowTitle("Move stage")
        self.click = click
        self.markers = dict(markers or {})
        self.positions = list(positions)
        self.maps = dict(maps or {})
        self.axes = axes
        self._stage = stage or (lambda: None)
        self._to_typed = False  # To: the present position is shown until a number is typed
        self.group = QtWidgets.QButtonGroup(self)
        self.b_click = QtWidgets.QRadioButton("To the clicked position")
        self.b_to = QtWidgets.QRadioButton("To")
        self.b_by = QtWidgets.QRadioButton("By")
        self.b_marker = QtWidgets.QRadioButton("To a marker of the chip")
        self.b_position = QtWidgets.QRadioButton("To a stage position")
        self._options = (self.b_click, self.b_to, self.b_by, self.b_marker, self.b_position)
        for b in self._options:
            self.group.addButton(b)
        self.l_click = QtWidgets.QLabel(self._text(click) if click is not None else "(no click)")
        self.chip = QtWidgets.QComboBox()
        self.chip.setToolTip("the chip of the chip coordinates and the markers below")
        for n in self.markers:
            self.chip.addItem(n, n)
        self.chip.setCurrentIndex(max(0, self.chip.findData(chip)))
        self.chip.setEnabled(self.chip.count() > 0)
        self.to_coord, self.to_x, self.to_y = self._xy_row("a position: the stage goes there", chip=bool(self.maps))
        self.by_coord, self.by_x, self.by_y = self._xy_row("a distance from where the stage is now")
        self.marker = QtWidgets.QComboBox()
        self.position = QtWidgets.QComboBox()
        for k, t in enumerate(self.positions):
            self.position.addItem(self._text(t), k)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        f = QtWidgets.QGridLayout()
        f.addWidget(QtWidgets.QLabel("Chip"), 0, 0)
        f.addWidget(self.chip, 0, 1)
        f.addWidget(self.b_click, 1, 0)
        f.addWidget(self.l_click, 1, 1, 1, 5)
        for row, (b, coord, x, y) in enumerate(((self.b_to, self.to_coord, self.to_x, self.to_y),
                                                (self.b_by, self.by_coord, self.by_x, self.by_y)), 2):
            for col, w in enumerate((b, coord, QtWidgets.QLabel("X:"), x, QtWidgets.QLabel("Y:"), y)):
                f.addWidget(w, row, col)
        f.addWidget(self.b_marker, 4, 0)
        f.addWidget(self.marker, 4, 1, 1, 5)
        f.addWidget(self.b_position, 5, 0)
        f.addWidget(self.position, 5, 1, 1, 5)
        f.setColumnStretch(3, 1)
        f.setColumnStretch(5, 1)
        self.b_click.setEnabled(click is not None)
        self.b_marker.setEnabled(any(self.markers.values()))
        self.b_position.setEnabled(bool(self.positions))
        self.bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setText("Move")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(f)
        lay.addWidget(self.info)
        lay.addWidget(self.bb)
        self.chip.currentIndexChanged.connect(self._fill_markers)
        for w in self._options:
            w.toggled.connect(self._update)
        self.marker.currentIndexChanged.connect(lambda *_: self._select(self.b_marker))
        self.position.currentIndexChanged.connect(lambda *_: self._select(self.b_position))
        self.marker.activated.connect(lambda *_: self._select(self.b_marker))  # the same item picked again
        self.position.activated.connect(lambda *_: self._select(self.b_position))
        self.to_coord.activated.connect(lambda *_: self._select(self.b_to))
        self.by_coord.activated.connect(lambda *_: self._select(self.b_by))
        self.to_coord.currentIndexChanged.connect(self._update)
        self.by_coord.currentIndexChanged.connect(self._update)
        for s in (self.to_x, self.to_y):
            s.valueChanged.connect(self._to_changed)
        for s in (self.by_x, self.by_y):
            s.valueChanged.connect(lambda *_: self._select(self.b_by))
        self._fill_markers()
        (self.b_click if click is not None else self.b_by).setChecked(True)
        self._update()
        self._timer = QtCore.QTimer(self)  # the stage may move meanwhile (trackball, Stage panel)
        self._timer.timeout.connect(self._update)
        self._timer.start(300)
        self.resize(620, 280)

    def _xy_row(self, tip: str, chip: bool = True) -> tuple:
        coord = QtWidgets.QComboBox()
        if chip:
            coord.addItem("Chip coordinate", self.CHIP)
        coord.addItem("Stage coordinate", self.STAGE)
        coord.setToolTip("Chip coordinate: the directions on the plot (the chip's axes, with its alignment when it has "
                         "one).\nStage coordinate: the stage's own X / Y"
                         + (" (mirrored against the plot)" if self.axes.mirror_x or self.axes.mirror_y else ""))
        out = [coord]
        for a in "XY":
            s = _spin(0.0, -1e6, 1e6, 3, " µm", 10.0)
            s.setKeyboardTracking(True)  # (the target below follows the typing)
            s.setToolTip(f"{a} of {tip}")
            out.append(s)
        return tuple(out)

    @staticmethod
    def _text(t) -> str:
        label, (x, y) = t[0], t[1]
        return f"{label}  ({x:.2f}, {y:.2f}) µm"

    def _select(self, b) -> None:
        if b.isEnabled() and not b.isChecked():
            b.setChecked(True)
        self._update()

    def _to_changed(self, *_):
        self._to_typed = True
        self._select(self.b_to)

    def _fill_markers(self, *_):
        self.marker.blockSignals(True)
        self.marker.clear()
        for k, t in enumerate(self.markers.get(self.chip.currentData(), [])):
            self.marker.addItem(self._text(t), k)
        self.marker.blockSignals(False)
        self._update()

    def _map(self, coord):
        """The chip's map when *coord* (a combo) says chip coordinates, else None (stage coordinates)."""
        return self.maps.get(self.chip.currentData()) if coord.currentData() == self.CHIP else None

    def target(self):
        """The chosen ``(label, (x, y))`` or None."""
        if self.b_click.isChecked():
            return self.click
        if self.b_to.isChecked():
            m, xy = self._map(self.to_coord), (self.to_x.value(), self.to_y.value())
            return "typed position", tuple(xy if m is None else m.to_scs(xy))
        if self.b_by.isChecked():
            pos, d = self._stage(), (self.by_x.value(), self.by_y.value())
            if pos is None or d == (0.0, 0.0):
                return None
            if self.by_coord.currentData() == self.CHIP:  # turned and mirrored like the chip, not shifted
                m = self._map(self.by_coord)
                d = (m.linear if m is not None else self.axes.matrix) @ d
            return "typed distance", (pos[0] + d[0], pos[1] + d[1])
        if self.b_marker.isChecked():
            ts = self.markers.get(self.chip.currentData(), [])
            k = self.marker.currentData()
            return ts[k] if k is not None and 0 <= k < len(ts) else None
        if self.b_position.isChecked():
            k = self.position.currentData()
            return self.positions[k] if k is not None else None
        return None

    def value(self):
        """(x, y) stage µm, or None."""
        t = self.target()
        if t is None:
            return None
        x, y = t[1]
        return float(x), float(y)

    def _update(self, *_):
        pos = self._stage()
        editing = self.to_x.hasFocus() or self.to_y.hasFocus()
        if not (self._to_typed or editing) and pos is not None:  # To starts from where the stage is
            m = self._map(self.to_coord)
            for s, v in zip((self.to_x, self.to_y), pos if m is None else m.to_ccs(pos)):
                s.blockSignals(True)
                s.setValue(float(v))
                s.blockSignals(False)
        v = self.value()
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(v is not None)
        if v is not None:
            self.info.setText(f"Stage → ({v[0]:.2f}, {v[1]:.2f}) µm; Z and the focus stay")
        elif self.b_by.isChecked():
            self.info.setText("The stage position is not known" if pos is None else "Type the distance to move")
        else:
            self.info.setText("Nothing to move to")


def _num(text: str) -> float:
    """A calibration cell: a number, or NaN (empty / "NaN": not set)."""
    t = (text or "").strip()
    return float("nan") if t == "" or t.lower() == "nan" else float(t)


class FieldSizesDialog(QtWidgets.QDialog):
    """The exposure field sizes: name, magnification, nominal WD and scan rotation (a schedule's Field
    setting has one; its run sets it), with the calibrations of each: the field calibration's rotation and the
    beam calibration's sx, sy and shear – shown, and typed here (NaN: not set; an Exposure needs
    both).  :meth:`value` is the edited list of :class:`~easyebl.litho.settings.FieldSize`,
    :meth:`calibrations` the field and beam calibrations to store (ValueError for a bad row)."""

    COLS = ["Name", "Magnification", "Nominal WD (mm)", "Scan rotation (°)", "Field (µm)", "Field cal rot (mrad)",
            "Beam sx", "Beam sy", "Beam shear (mrad)", "Beam distortion", "Beam current map"]
    C_SCANROT, C_FIELD = 3, 4
    C_ROT, C_SX, C_SY, C_SHEAR, C_DIST, C_MAP = 5, 6, 7, 8, 9, 10
    _ORIG = QtCore.Qt.UserRole  # on the Name item: the field size's name when the dialog opened
    _BASE = QtCore.Qt.UserRole + 1  # on a calibration item: its text as stored (unchanged: kept as is)

    def __init__(self, sizes, field_at_1x_um: float | None = None, parent=None, fieldcals: dict | None = None,
                 beamcals=None, axes: StageAxes | None = None, current_maps: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Field sizes")
        self.maps = dict(current_maps or {})  # {field size name as opened: CurrentMap} (Forget removes)
        self.k = field_at_1x_um
        self.fieldcals = dict(fieldcals or {})
        self.beamcals = list(beamcals or [])
        self.axes = axes or StageAxes()
        info = QtWidgets.QLabel(
            "Each field size is a magnification, a stage Z (1000 × the nominal WD) and the SEM's scan rotation (whole "
            "degrees; 0: off – it turns the external scan too: set it so the field calibration's rotation is near 0); "
            "a schedule's run sets them, and the WD only when more than 2 mm from the nominal.  The calibrations are kept per field size: the "
            "field calibration's rotation (stage ↔ beam) and the beam calibration (sx, sy, shear; its third-order "
            "distortion is measured only – largest over the field shown).  NaN: not set – "
            "an Exposure needs both: measure them, or type them here.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        self.table = _table(self.COLS)
        self.table.itemChanged.connect(self._changed)
        for s_ in sizes:
            self._add_row(s_.name, s_.magnification, s_.wd_mm, orig=s_.name, rot=s_.rotation_deg)
        b_add = QtWidgets.QPushButton("Add")
        b_add.clicked.connect(lambda: self._add_row("new", 1000, 15.0))
        b_del = QtWidgets.QPushButton("Delete")
        b_del.clicked.connect(self._delete)
        self.b_map = QtWidgets.QPushButton("Beam current map…")
        self.b_map.setToolTip("the beam current across the field saved for the selected field size (Measure beam "
                              "current → Map beam current), relative to the centre")
        self.b_map.clicked.connect(lambda: self.show_map())
        self.b_dist = QtWidgets.QPushButton("Beam distortion…")
        self.b_dist.setToolTip("the selected field size's beam calibration: scale, shear, each third-order "
                               "distortion term, the beam position error over the field and the fit residual")
        self.b_dist.clicked.connect(lambda: self.show_distortion())
        self.table.itemSelectionChanged.connect(self._map_button)
        h = QtWidgets.QHBoxLayout()
        h.addWidget(b_add)
        h.addWidget(b_del)
        h.addStretch(1)
        h.addWidget(self.b_dist)
        h.addWidget(self.b_map)
        self.msg = QtWidgets.QLabel()
        self.msg.setStyleSheet("color:#f66")
        self.msg.setWordWrap(True)
        self.bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addWidget(self.table, 1)
        lay.addLayout(h)
        lay.addWidget(self.msg)
        lay.addWidget(self.bb)
        self._update()
        self.resize(1150, 340)
        self._map_button()

    # ---------------------------------------------------------------- rows
    def _add_row(self, name, mag, wd, orig: str | None = None, rot: int = 0) -> None:
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        m = self.maps.get(orig) if orig else None
        for c, v in enumerate((name, f"{int(mag)}", f"{float(wd):g}", f"{int(rot)}", "", "", "", "", "", "",
                               _map_text(m))):
            it = QtWidgets.QTableWidgetItem(v)
            if c in (self.C_FIELD, self.C_DIST, self.C_MAP):
                it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
            self.table.setItem(r, c, it)
        self.table.item(r, 0).setData(self._ORIG, orig)
        self._load_cals(r)
        self.table.blockSignals(False)
        self._update()

    def _stored(self, r: int):
        """(field calibration, beam calibration) stored for row *r*: its field size as opened, at the
        row's magnification (None: none)."""
        from ..fieldcal import Condition
        from ..schedule import find_beamcal

        orig = self.table.item(r, 0).data(self._ORIG)
        try:
            mag = float(int(float(self.table.item(r, 1).text())))
        except (ValueError, AttributeError):
            return None, None
        if not orig:
            return None, None
        cond = Condition(mag, None, None, orig)
        fc = self.fieldcals.get(orig)
        if fc is not None and not fc.valid_for(cond):
            fc = None
        return fc, find_beamcal(self.beamcals, cond)

    def _load_cals(self, r: int) -> None:
        """Show what is stored for row *r* (at its magnification)."""
        fc, bc = self._stored(r)
        vals = {self.C_ROT: f"{fc.rotation_mrad(self.axes):.4f}" if fc is not None else "NaN",
                self.C_SX: f"{bc.sx:.7f}" if bc is not None else "NaN",
                self.C_SY: f"{bc.sy:.7f}" if bc is not None else "NaN",
                self.C_SHEAR: f"{bc.shear * 1e3:.4f}" if bc is not None else "NaN"}
        tips = {self.C_ROT: "Field calibration: " + (fc.describe(self.axes) if fc is not None else "none (NaN)"),
                self.C_SX: "Beam calibration: " + (bc.describe() if bc is not None else "none (NaN)")}
        tips[self.C_SY] = tips[self.C_SHEAR] = tips[self.C_SX]
        for c, v in vals.items():
            it = self.table.item(r, c)
            it.setText(v)
            it.setData(self._BASE, v)
            it.setToolTip(tips[c])
        it = self.table.item(r, self.C_DIST)
        if bc is None:
            it.setText("—")
            it.setToolTip("no beam calibration")
        else:
            f = self._field_of(r) or bc.field_um
            it.setText(f"≤ {bc.max_distortion_um(f) * 1e3:.0f} nm" if f else ("none" if bc.is_identity else "?"))
            it.setToolTip("Third-order beam distortion at the field corner (Beam distortion… for the maps):\n"
                          + "\n".join(f"{n}: {d * 1e3:+.1f} nm" + (f" at {a:+.0f}°" if a is not None else "")
                                      for n, _, d, a in bc.terms(f))
                          + ("\nSecond order at the edge:\n" + "\n".join(f"{n}: {d * 1e3:+.1f} nm"
                                                                       for n, d in bc.quad_terms(f))
                             if any(bc.quad) else ""))
        self._map_button()

    def _field_of(self, r: int) -> float:
        try:
            return self.k / float(self.table.item(r, 1).text()) if self.k else 0.0
        except (ValueError, AttributeError, ZeroDivisionError):
            return 0.0

    def _changed(self, item) -> None:
        if item.column() == 1:  # another magnification: its calibrations
            self.table.blockSignals(True)
            self._load_cals(item.row())
            self.table.blockSignals(False)
        self._update()

    def _delete(self) -> None:
        r = _selected_row(self.table)
        if r >= 0:
            self.table.removeRow(r)
            self._update()

    # ---------------------------------------------------------------- beam current maps
    def _map_of(self, r: int):
        it = self.table.item(r, 0) if r >= 0 else None
        orig = it.data(self._ORIG) if it is not None else None
        return orig, (self.maps.get(orig) if orig else None)

    def _map_button(self) -> None:
        r = _selected_row(self.table)
        if hasattr(self, "b_map"):
            self.b_map.setEnabled(self._map_of(r)[1] is not None)
        if hasattr(self, "b_dist"):
            self.b_dist.setEnabled(r >= 0 and self._stored(r)[1] is not None)

    def show_distortion(self, row: int | None = None, exec_: bool = True):
        """The beam calibration stored for the selected field size (*row*): its terms and maps."""
        r = _selected_row(self.table) if row is None else row
        bc = self._stored(r)[1] if r >= 0 else None
        if bc is None:
            return None
        d = BeamDistortionDialog(bc, self.table.item(r, 0).text(), self._field_of(r), self)
        self._dist_dialog = d
        if exec_:
            d.exec()
        return d

    def show_map(self, row: int | None = None, exec_: bool = True):
        """The beam current map of the selected field size (*row*): a dialog; *Forget* drops it."""
        r = _selected_row(self.table) if row is None else row
        orig, m = self._map_of(r)
        if m is None:
            return None
        d = CurrentMapDialog(m, self.table.item(r, 0).text(), self)
        self._map_dialog = d
        if not exec_:
            return d
        if d.exec() == CurrentMapDialog.FORGET:
            self.forget_map(r)
        return d

    def forget_map(self, r: int) -> None:
        orig, _ = self._map_of(r)
        if orig:
            self.maps.pop(orig, None)
            self.table.blockSignals(True)
            self.table.item(r, self.C_MAP).setText(_map_text(None))
            self.table.blockSignals(False)
            self._map_button()

    def current_maps(self) -> dict:
        """{field size name: CurrentMap} to store: a renamed field size keeps its map, a forgotten one is
        dropped, a deleted field size's is kept."""
        sizes = self.value()
        rename = {}
        for r in range(len(sizes)):
            o = self.table.item(r, 0).data(self._ORIG)
            if o:
                rename[o] = sizes[r].name
        return {rename.get(k, k): m for k, m in self.maps.items()}

    # ---------------------------------------------------------------- values
    def value(self) -> list:
        from ..schedule import MAGNIFICATIONS
        from ..settings import FieldSize

        out = []
        for r in range(self.table.rowCount()):
            try:
                name = self.table.item(r, 0).text()
                mag = int(float(self.table.item(r, 1).text()))
                wd = float(self.table.item(r, 2).text())
                rot = float(self.table.item(r, self.C_SCANROT).text() or 0)
            except (ValueError, AttributeError) as e:
                raise ValueError(f"Row {r + 1}: a name, a whole magnification, a WD in mm and a scan rotation in "
                                 "degrees") from e
            if mag not in MAGNIFICATIONS:
                raise ValueError(f"Row {r + 1}: ×{mag} is not a magnification the SEM accepts")
            try:
                out.append(FieldSize(name, mag, wd, rot))
            except ValueError as e:
                raise ValueError(f"Row {r + 1}: {e}") from e
        names = [f.name for f in out]
        if len(set(names)) != len(names):
            raise ValueError("Two field sizes have the same name")
        return out

    def _cell(self, r: int, c: int) -> tuple[bool, float]:
        """(changed, value) of a calibration cell."""
        it = self.table.item(r, c)
        try:
            v = _num(it.text())
        except ValueError as e:
            raise ValueError(f"Row {r + 1}: {self.COLS[c]} is a number or NaN") from e
        return it.text().strip() != (it.data(self._BASE) or ""), v

    def calibrations(self) -> tuple[dict, list]:
        """({field size name: FieldCalResult}, [BeamCalibration]) to store: renamed field sizes keep
        theirs; a typed value sets (or edits) one, NaN removes it; an unchanged cell keeps it as is."""
        import math
        from dataclasses import replace

        from ..beamcal import BeamCalibration
        from ..fieldcal import Condition, FieldCalResult

        sizes = self.value()
        rows = [(r, self.table.item(r, 0).data(self._ORIG), sizes[r]) for r in range(len(sizes))]
        rename = {o: f.name for _, o, f in rows if o and o != f.name}

        def renamed(cond):
            if cond is None or cond.field_size not in rename:
                return cond
            return Condition(cond.magnification, cond.preset, cond.wd_mm, rename[cond.field_size])

        taken = {f.name for f in sizes}
        fcs = {}
        kept = {o for _, o, _ in rows if o}
        for name, fc in self.fieldcals.items():
            if name in rename:
                fcs[rename[name]] = replace(fc, condition=renamed(fc.condition))
            elif name in kept or name not in taken:  # unchanged, or a deleted field size's (kept)
                fcs.setdefault(name, fc)
        bcs = [replace(b, condition=renamed(b.condition))
               if getattr(getattr(b, "condition", None), "field_size", None) in rename else b for b in self.beamcals]
        for r, _, f in rows:
            cond = Condition(float(f.magnification), None, None, f.name)
            field_um = self.k / f.magnification if self.k else 0.0
            ch, rot = self._cell(r, self.C_ROT)
            if ch:
                cur = fcs.get(f.name)
                if math.isnan(rot):
                    fcs.pop(f.name, None)
                elif cur is not None and cur.valid_for(cond):
                    fcs[f.name] = cur.with_rotation(rot, self.axes, replace(cur.condition, field_size=f.name))
                else:
                    fcs[f.name] = FieldCalResult.typed_rotation(rot, self.axes, cond, field_um)
            cells = [self._cell(r, c) for c in (self.C_SX, self.C_SY, self.C_SHEAR)]
            if not any(c for c, _ in cells):
                continue
            sx, sy, sh = (v for _, v in cells)
            same = [b for b in bcs if getattr(b, "condition", None) is not None and b.condition.field_size == f.name
                    and b.condition.matches(cond, preset=False)]
            ids = {id(b) for b in same}
            if all(math.isnan(v) for v in (sx, sy, sh)):
                bcs = [b for b in bcs if id(b) not in ids]
                continue
            if any(math.isnan(v) for v in (sx, sy, sh)):
                raise ValueError(f"Row {r + 1}: type the beam sx, sy and shear together (or NaN in all three)")
            if not (sx > 0 and sy > 0):
                raise ValueError(f"Row {r + 1}: the beam sx and sy are above 0")
            base = same[-1] if same else BeamCalibration(condition=cond, field_um=field_um)
            new = replace(base, sx=sx, sy=sy, shear=sh * 1e-3, typed=True)
            bcs = [b for b in bcs if id(b) not in ids] + [new]
        return fcs, bcs

    def _update(self, *_):
        if not hasattr(self, "bb"):  # still being built
            return
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            try:
                mag = float(self.table.item(r, 1).text())
                f = f"{self.k / mag:.4g}" if self.k else "?"
            except (ValueError, AttributeError, ZeroDivisionError):
                f = "?"
            self.table.item(r, self.C_FIELD).setText(f)
            for c in (self.C_ROT, self.C_SX, self.C_SY, self.C_SHEAR):
                it = self.table.item(r, c)
                nan = it.text().strip().lower() in ("", "nan")
                it.setForeground(QtGui.QColor("#888") if nan else self.table.palette().text())
        self.table.blockSignals(False)
        try:
            self.calibrations()
            self.msg.clear()
            ok = True
        except ValueError as e:
            self.msg.setText(str(e))
            ok = False
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(ok)


def _map_text(m) -> str:
    if m is None:
        return "—"
    lo, hi = m.spread()
    return f"{100 * lo:+.1f} … {100 * hi:+.1f} %"


class BeamDistortionDialog(QtWidgets.QDialog):
    """A stored beam calibration: scales, shear, each third-order term, the beam position error over
    the field and the fit residual (when the calibration kept it)."""

    def __init__(self, cal, field_size: str = "", field_um: float = 0.0, parent=None):
        super().__init__(parent)
        from dataclasses import replace

        from .beamcal_window import DistortionView, calibration_table

        self.setWindowTitle(f"Beam distortion – {field_size}" if field_size else "Beam distortion")
        shown = cal if (cal.field_um or not field_um) else replace(cal, field_um=float(field_um))
        self.cal = shown
        self.numbers = QtWidgets.QLabel(calibration_table(shown, fit=not cal.typed and bool(cal.rms_um)))
        self.numbers.setTextFormat(QtCore.Qt.RichText)
        self.numbers.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.numbers.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        cond = cal.condition.describe() if getattr(cal, "condition", None) is not None else "?"
        info = QtWidgets.QLabel(f"{cond} · field {shown.field_um:.4g} µm · " + ("typed" if cal.typed else
                                f"measured {cal.created.replace('T', ' ')}"))
        info.setStyleSheet("color:#9aa")
        info.setWordWrap(True)
        self.maps = DistortionView()
        self.maps.set_result(shown)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.numbers)
        top.addWidget(self.maps, 1)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addLayout(top, 1)
        lay.addWidget(bb)
        self.resize(1000, 560)


class CurrentMapDialog(QtWidgets.QDialog):
    """A beam current map: the current across the field against the centre (%), interpolated as the
    dwell correction uses it, the measured points marked with their values.  *Forget* closes it with
    :attr:`FORGET`."""

    FORGET = 2

    def __init__(self, cmap, field_size: str = "", parent=None):
        super().__init__(parent)
        import numpy as np
        import pyqtgraph as pg

        self.setWindowTitle(f"Beam current map – {field_size}" if field_size else "Beam current map")
        self.map = cmap
        pts = cmap.points_um
        half = 0.5 * cmap.field_um if cmap.field_um > 0 else (1.1 * float(np.max(np.abs(pts))) or 1.0)
        n = 121
        u = np.linspace(-half, half, n)
        gx, gy = np.meshgrid(u, u)  # rows: y
        z = (cmap.at(np.column_stack([gx.ravel(), gy.ravel()])) - 1.0).reshape(n, n) * 100.0
        self.values = z
        lo, hi = cmap.spread()
        lo, hi = 100 * lo, 100 * hi
        span = max(abs(lo), abs(hi), 0.1)
        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.setLabel("bottom", "scan x", "µm")
        self.plot.setLabel("left", "scan y", "µm")
        img = pg.ImageItem(z, axisOrder="row-major")  # rows: y (said here: the EDS views change the default)
        img.setRect(QtCore.QRectF(-half, -half, 2 * half, 2 * half))
        cm = pg.colormap.get("CET-D1")  # diverging: blue lower, red higher than the centre
        img.setLookupTable(cm.getLookupTable(nPts=256))
        img.setLevels((-span, span))
        self.plot.addItem(img)
        self.image = img
        bar = pg.ColorBarItem(values=(-span, span), colorMap=cm, label="current vs. centre (%)", interactive=False)
        bar.setImageItem(img, insert_in=self.plot.getPlotItem())
        sc = pg.ScatterPlotItem(pos=pts, symbol="o", size=9, pen=pg.mkPen("k"), brush=pg.mkBrush(255, 255, 255))
        self.plot.addItem(sc)
        self.labels = []
        for (x, y), r in zip(pts, cmap.ratio):
            t = pg.TextItem(f"{100 * (r - 1):+.1f} %", color=(255, 255, 255), anchor=(0.5, 1.3))
            t.setPos(float(x), float(y))
            self.plot.addItem(t)
            self.labels.append(t)
        info = QtWidgets.QLabel(
            f"Field size {field_size or '?'}" + (f" ({cmap.field_um:.4g} µm)" if cmap.field_um > 0 else "")
            + f" · {len(cmap.ratio)} points · {lo:+.1f} … {hi:+.1f} % against the centre"
            + (f" ({cmap.reference_pa:.4g} pA)" if cmap.reference_pa else "")
            + (f" · measured {cmap.measured.replace('T', ' ')}" if cmap.measured else "")
            + ".  The following Exposures' dwell is corrected by it: n · I_centre / I(x, y), whole samples "
              "(between the points linear, outside them the nearest point's).")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        forget = bb.addButton("Forget this map", QtWidgets.QDialogButtonBox.DestructiveRole)
        forget.setToolTip("drop the saved map of this field size (stored when the Field sizes dialog is confirmed)")
        forget.clicked.connect(lambda: self.done(self.FORGET))
        self.b_forget = forget
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addWidget(self.plot, 1)
        lay.addWidget(bb)
        self.resize(640, 600)


class FieldCalSetupDialog(QtWidgets.QDialog):
    """The field calibration (outside a schedule): the stage position with a feature with structure
    and how to measure, at the schedule's field size (*field_size*; the measurement sets its
    magnification and stage Z).  :meth:`value` is the edited
    :class:`~easyebl.litho.fieldcal.FieldCalConfig`; OK (*Measure*) starts it."""

    def __init__(self, config, positions: dict, field_size: str = "", current=None, parent=None):
        super().__init__(parent)
        from ..fieldcal import FieldCalConfig

        self.setWindowTitle("Field calibration")
        self.cfg = FieldCalConfig.from_dict(config.to_dict())
        info = QtWidgets.QLabel(
            f"Field size {field_size or '(the schedule has none)'}: images at known stage shifts of a "
            "feature with structure give the stage ↔ beam rotation (through the beam calibration of the field size).  "
            "One is kept per field size, across sessions; the schedules use it automatically.  The stage goes to the "
            "position (X, Y at Z_cal) after the magnification and Z of the field size are set; the focus stays."
            + (f"\n\nIn force now: {current}" if current else "\n\nNone in force for this field size."))
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        f = QtWidgets.QFormLayout()
        pos = QtWidgets.QComboBox()
        pos.addItem("(choose a stage position)", "")
        for n, p in positions.items():
            pos.addItem(f"{n}  ({p.x:.1f}, {p.y:.1f})", n)
        if self.cfg.position and pos.findData(self.cfg.position) < 0:
            pos.addItem(f"{self.cfg.position} (unknown)", self.cfg.position)
        pos.setCurrentIndex(max(0, pos.findData(self.cfg.position)))
        pos.currentIndexChanged.connect(lambda _: (setattr(self.cfg, "position", pos.currentData() or ""),
                                                   self._update()))
        self.position = pos
        f.addRow("At", pos)
        pat = QtWidgets.QComboBox()
        pat.addItem("3 × 3 grid (9 images)", "grid")
        pat.addItem("Cross (5 images)", "cross")
        pat.setCurrentIndex(max(0, pat.findData(self.cfg.pattern)))
        pat.currentIndexChanged.connect(lambda _: setattr(self.cfg, "pattern", pat.currentData()))
        f.addRow("Stage shifts", pat)

        def spin(label, name, scale=1.0, **kw):
            w = _spin(getattr(self.cfg, name) * scale, **kw)
            w.valueChanged.connect(lambda v: setattr(self.cfg, name, float(v) / scale))
            f.addRow(label, w)
            return w

        spin("Shift", "step_fraction", 100.0, lo=1, hi=45, decimals=1, suffix=" % of the field", step=5)
        spin("Image width", "image_fraction", 100.0, lo=10, hi=100, decimals=0, suffix=" % of the field", step=5)
        px = QtWidgets.QComboBox()
        for n in (128, 256, 512, 1024):
            px.addItem(f"{n} × {n}", n)
        px.setCurrentIndex(max(0, px.findData(self.cfg.image_px)))
        px.currentIndexChanged.connect(lambda _: setattr(self.cfg, "image_px", int(px.currentData())))
        f.addRow("Image", px)
        fr = QtWidgets.QSpinBox()
        fr.setRange(1, 64)
        fr.setValue(int(self.cfg.frames))
        fr.valueChanged.connect(lambda v: setattr(self.cfg, "frames", int(v)))
        f.addRow("Frames averaged", fr)
        spin("Settle after a move", "settle_s", lo=0, hi=60, decimals=2, suffix=" s", step=0.1)
        spin("Refuse a fit worse than", "max_residual_px", lo=0.1, hi=50, decimals=1, suffix=" px", step=0.5)
        dn = spin("De-noise", "denoise_px", lo=0, hi=20, decimals=1, suffix=" px", step=0.5)
        dn.setSpecialValueText("Off")
        dn.setToolTip("Gaussian low-pass (σ) before matching: about the size of the feature's detail; more for "
                      "noisier images")
        bg = spin("Flatten (background)", "background_fraction", 100.0, lo=0, hi=50, decimals=1,
                  suffix=" % of the image", step=2.5)
        bg.setSpecialValueText("Off")
        wh = spin("Whitening", "whitening", lo=0, hi=1, decimals=2, suffix="", step=0.1)
        wh.setToolTip("1: pure phase correlation; lower is more robust on noisy, low-contrast images")
        self.bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setText("Measure")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(info)
        lay.addLayout(f)
        lay.addWidget(self.bb)
        self.field_size = field_size
        self._update()
        self.resize(560, 560)

    def _update(self) -> None:
        self.bb.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(bool(self.cfg.position and self.field_size))

    def value(self):
        return self.cfg
