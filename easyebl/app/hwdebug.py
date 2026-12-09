"""Hardware → Hardware Debug… and the menu bar's *Release Beam Blanker* button.

* :class:`HardwareDebugDialog` – a live readout of the scan DAQ (NI USB-6363): every AO
  channel (set value and, where the board can measure it, the readback through the
  X-series internal ``_aoN_vs_aognd`` channels), every AI channel of the input mode
  (mean / RMS), the blanker and the two SEM external-scan wires (state, electrical level,
  settable), the Keithley 486 picoammeter (the global beam current: live reading, zero
  correction), and the Amptek DP-5's status fields and raw diagnostic block.  Everything goes
  through the HAL (a ``"hardware debug"`` handle), so claims, leases and the "no static
  I/O while a stream runs" rule apply: while a scan runs the inputs show *busy*.
* :class:`BlankerReleaseButton` – releases the beam blanker
  (:meth:`~easyebl.hal.manager.DAQManager.release_blanker`) so the SEM's own computer can
  image; it follows the manager's ``blanker`` events, so it is grey while the blanker is
  released and enabled again as soon as anything in easyEBL uses the beam.
"""
from __future__ import annotations

import dataclasses
import threading
import time

import numpy as np
from PySide6 import QtCore, QtWidgets

from ..hal.wiring import USB6363

__all__ = ["HardwareDebugDialog", "BlankerReleaseButton", "hexdump"]


def hexdump(data: bytes, width: int = 16) -> str:
    """Classic offset / hex / ASCII dump."""
    rows = []
    for o in range(0, len(data), width):
        b = data[o:o + width]
        hx = " ".join(f"{c:02X}" for c in b).ljust(3 * width - 1)
        asc = "".join(chr(c) if 32 <= c < 127 else "." for c in b)
        rows.append(f"{o:04X}  {hx}  {asc}")
    return "\n".join(rows) if rows else "(empty)"


def _item(text: str) -> QtWidgets.QTableWidgetItem:
    it = QtWidgets.QTableWidgetItem(text)
    it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
    return it


def _table(headers, rows: int) -> QtWidgets.QTableWidget:
    t = QtWidgets.QTableWidget(rows, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(True)
    t.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
    t.verticalHeader().setDefaultSectionSize(18)
    return t


def _level(v: bool | None) -> str:
    return "?" if v is None else ("HIGH" if v else "LOW")


class BlankerReleaseButton(QtWidgets.QPushButton):
    """The big orange button of the side bar (between the Column / Stage tabs and the beam monitor)."""

    blankerChanged = QtCore.Signal(bool)  # released (from the HAL's listener thread, queued)
    STYLE = ("QPushButton{background:#ff7a00;border:1px solid #803d00;border-radius:4px;padding:2px 12px}"
             "QPushButton:hover{background:#ff9933}"
             "QPushButton:disabled{background:#8a8a8a;border-color:#666}"
             "QLabel{color:black;background:transparent}"
             "QLabel:disabled{color:#e0e0e0}"
             "QLabel#blanker_main{font-weight:bold;font-size:20pt}")
    HINT = "(Click this if you want to use SEM computer)"

    def __init__(self, parent=None, notify=None):
        super().__init__(parent)
        self.setObjectName("release_blanker")
        self.setStyleSheet(self.STYLE)
        self.setProperty("keep_font", True)
        # two lines: the action (big) and, while it can be clicked, what it is for
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(2)
        self.l_main = QtWidgets.QLabel()
        self.l_main.setObjectName("blanker_main")
        self.l_hint = QtWidgets.QLabel(self.HINT)
        for lab in (self.l_main, self.l_hint):
            lab.setAlignment(QtCore.Qt.AlignCenter)
            lab.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
            lab.setProperty("keep_font", True)
        lay.addStretch(1)
        lay.addWidget(self.l_main)
        lay.addWidget(self.l_hint)
        lay.addStretch(1)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.manager = None
        self.compact = False  # one line: the hint only in the tooltip (set_compact)
        self.notify = notify or (lambda msg: None)
        #: called before the release: stops a running SEM scan; returns True if it stopped one
        self.prepare = None
        self._deadline = 0.0
        self.clicked.connect(self.release)
        self.blankerChanged.connect(self._show)
        self._show(False)
        self.setEnabled(False)  # until a DAQ is attached

    def attach(self, manager) -> None:
        """Follow *manager* (None: no DAQ – disabled)."""
        self.detach()
        self.manager = manager
        if manager is not None:
            manager.add_listener(self._on_event)
        self._show(bool(manager.blanker_released) if manager is not None else False)

    def detach(self) -> None:
        if self.manager is not None:
            self.manager.remove_listener(self._on_event)
        self.manager = None
        self._show(False)

    def _on_event(self, event: str, data: dict) -> None:  # any thread
        if event == "blanker":
            self.blankerChanged.emit(bool(data.get("released")))

    @property
    def released(self) -> bool:
        return self.manager is not None and self.manager.blanker_released

    def set_compact(self, on: bool) -> None:
        """One line (a low button): the hint "(Click this if …)" goes to the tooltip."""
        self.compact = bool(on)
        self._show(self.released)

    def _show(self, released: bool) -> None:
        ok = self.manager is not None
        self.setEnabled(ok and not released)
        self.l_main.setText("Beam Blanker Released" if released else "Release Beam Blanker")
        self.l_hint.setVisible(not released and not self.compact)
        self.setToolTip(
            "No scan DAQ" if not ok else
            "The beam is on and the SEM scans by itself: image from the SEM's own computer.\n"
            "Any scan, capture, exposure or EDS acquisition in easyEBL engages the blanker again."
            if released else
            ("Click this if you want to use SEM computer: " if self.compact else "")
            + "Unblank the beam and hand the scan to the SEM, so it can image from its own computer.")

    def text(self) -> str:  # noqa: D102 - the big line (the button's own text is empty)
        return self.l_main.text()

    #: how long a stopped scan may take to hand the DAQ back before the release counts as failed (s)
    HANDOVER_S = 10.0

    def release(self) -> bool:
        """Release the blanker; a running SEM scan is stopped first (:attr:`prepare`) and the release
        retried until the scan has handed the DAQ back.  True: released now; False: failed, or still
        waiting for the hand-over (it goes on by itself)."""
        if self.manager is None:
            return False
        stopped = False
        if self.prepare is not None:
            try:
                stopped = bool(self.prepare())
            except Exception as e:  # noqa: BLE001
                self.notify(f"Release Beam Blanker: {e}")
                return False
        self._deadline = time.monotonic() + (self.HANDOVER_S if stopped else 0.0)
        return self._try_release()

    def _try_release(self) -> bool:
        from ..hal.backend import DeviceBusyError, ResourceConflictError

        try:
            self.manager.release_blanker()
        except (DeviceBusyError, ResourceConflictError) as e:  # the stopped scan still holds the DAQ
            if time.monotonic() < self._deadline:
                self.setEnabled(False)
                QtCore.QTimer.singleShot(50, self._try_release)
                return False
            self.notify(f"Release Beam Blanker: {e}")
            self._show(self.released)
            return False
        except Exception as e:  # noqa: BLE001 - e.g. an EDS acquisition or an exposure is running
            self.notify(f"Release Beam Blanker: {e}")
            self._show(self.released)
            return False
        self.notify("Beam blanker released: the SEM scans by itself (any beam use in easyEBL blanks again).")
        return True


class HardwareDebugDialog(QtWidgets.QDialog):
    """See module docstring.  *backend* is the :class:`~easyebl.app.backend.SystemBackend`."""

    diagReady = QtCore.Signal(object)  # bytes or an exception text (from the worker thread)

    def __init__(self, backend, parent=None, interval_ms: int = 500):
        super().__init__(parent)
        self.setWindowTitle("Hardware Debug")
        self.setObjectName("hardware_debug")
        self.resize(820, 760)
        self.backend = backend
        self.mgr = getattr(backend, "manager", None)
        self.handle = self.mgr.get_handle("hardware debug") if self.mgr is not None else None
        self.catalog = USB6363
        self._updating = False
        lay = QtWidgets.QVBoxLayout(self)

        self.state = QtWidgets.QLabel()
        self.state.setWordWrap(True)
        lay.addWidget(self.state)

        split = QtWidgets.QHBoxLayout()
        lay.addLayout(split, 3)
        left = QtWidgets.QVBoxLayout()
        split.addLayout(left, 1)
        # --- AO
        g = QtWidgets.QGroupBox("Analog outputs (DAC)")
        v = QtWidgets.QVBoxLayout(g)
        self.ao_names = list(self.catalog.ao)
        self.ao = _table(["Channel", "Function", "Set (V)", "Measured (V)"], len(self.ao_names))
        v.addWidget(self.ao)
        left.addWidget(g, 1)
        # --- digital lines
        g = QtWidgets.QGroupBox("Digital lines")
        f = QtWidgets.QGridLayout(g)
        self.blank_line = QtWidgets.QLabel()
        self.blank_state = QtWidgets.QLabel()
        self.c_blank = QtWidgets.QCheckBox("Blanked")
        self.c_blank.setToolTip("Drive the blanker now (refused while a scan runs)")
        self.c_blank.toggled.connect(self._set_blank)
        f.addWidget(QtWidgets.QLabel("<b>Beam blanker</b>"), 0, 0)
        f.addWidget(self.blank_line, 0, 1)
        f.addWidget(self.blank_state, 0, 2)
        f.addWidget(self.c_blank, 0, 3)
        self.c_ext = QtWidgets.QCheckBox("External scan (DAQ)")
        self.c_ext.setToolTip("Switch the SEM between its own scan and the DAQ (both wires together, "
                              "each with its polarity; the beam is blanked first)")
        self.c_ext.toggled.connect(self._set_external)
        f.addWidget(QtWidgets.QLabel("<b>SEM scan control</b>"), 1, 0, 1, 3)
        f.addWidget(self.c_ext, 1, 3)
        self.wire_labels: dict = {}
        wires = list(self.mgr.config.external_control_map()) if self.mgr is not None else []
        for i, w in enumerate(wires):
            name = QtWidgets.QLabel(f"  SEM control line {i + 1}")
            lab = QtWidgets.QLabel()
            f.addWidget(name, 2 + i, 0)
            f.addWidget(QtWidgets.QLabel(w), 2 + i, 1)
            f.addWidget(lab, 2 + i, 2)
            self.wire_labels[w] = lab
        left.addWidget(g)
        # --- AI
        g = QtWidgets.QGroupBox("Analog inputs (ADC)")
        v = QtWidgets.QVBoxLayout(g)
        term = self.mgr.config.ai_terminal if self.mgr is not None else "RSE"
        self.ai_names = list(self.catalog.ai_for(term))
        self.ai_label = QtWidgets.QLabel(f"{term}, 200 samples per channel")
        v.addWidget(self.ai_label)
        self.ai = _table(["Channel", "Function", "Mean (V)", "RMS (mV)"], len(self.ai_names))
        v.addWidget(self.ai)
        self.b_scope = QtWidgets.QPushButton("Oscilloscope / FFT…")
        self.b_scope.setToolTip("Stream one input on its own: waveform and spectrum (stops SEM / EDS imaging)")
        self.b_scope.clicked.connect(self.open_scope)
        self.b_scope.setEnabled(self.mgr is not None)
        v.addWidget(self.b_scope)
        self.scope = None
        split.addWidget(g, 1)

        # --- picoammeter (beam current)
        g = QtWidgets.QGroupBox("Picoammeter (beam current)")
        row = QtWidgets.QHBoxLayout(g)
        self.pico_state = QtWidgets.QLabel()
        self.pico_state.setWordWrap(True)
        self.pico_value = QtWidgets.QLabel("—")
        self.pico_value.setStyleSheet("font-weight:bold")
        self.b_pico_read = QtWidgets.QPushButton("Read now")
        self.b_pico_read.clicked.connect(lambda: self._pico_work(lambda m: m.read()))
        self.b_pico_zero = QtWidgets.QPushButton("Zero correct")
        self.b_pico_zero.setToolTip("Zero check + zero correct, then zero check off (about 2 s)")
        self.b_pico_zero.clicked.connect(lambda: self._pico_work(lambda m: m.zero_correct()))
        row.addWidget(self.pico_state, 1)
        row.addWidget(self.pico_value)
        row.addWidget(self.b_pico_read)
        row.addWidget(self.b_pico_zero)
        self.pico_box = g
        self.pico_error = ""
        lay.addWidget(g)

        # --- DP-5
        g = QtWidgets.QGroupBox("Amptek DP-5")
        v = QtWidgets.QVBoxLayout(g)
        row = QtWidgets.QHBoxLayout()
        self.dp5_summary = QtWidgets.QLabel()
        self.dp5_summary.setWordWrap(True)
        self.b_status = QtWidgets.QPushButton("Read status")
        self.b_status.clicked.connect(self.read_dp5_status)
        self.b_diag = QtWidgets.QPushButton("Read diagnostics")
        self.b_diag.setToolTip("The DP-5's raw diagnostic block (request 0x03 0x05; takes up to 2.5 s)")
        self.b_diag.clicked.connect(self.read_diagnostics)
        row.addWidget(self.dp5_summary, 1)
        row.addWidget(self.b_status)
        row.addWidget(self.b_diag)
        v.addLayout(row)
        tabs = QtWidgets.QTabWidget()
        self.dp5_fields = _table(["Field", "Value"], 0)
        self.dp5_raw = QtWidgets.QPlainTextEdit(readOnly=True)
        self.dp5_diag = QtWidgets.QPlainTextEdit(readOnly=True)
        for w in (self.dp5_raw, self.dp5_diag):
            w.setStyleSheet("font-family:Consolas,monospace")
        tabs.addTab(self.dp5_fields, "Status fields")
        tabs.addTab(self.dp5_raw, "Raw status")
        tabs.addTab(self.dp5_diag, "Diagnostic data")
        self.dp5_tabs = tabs
        v.addWidget(tabs)
        lay.addWidget(g, 2)
        self.diagReady.connect(self._show_diag)
        self.diag_data: bytes | None = None

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self._fill_static()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(int(interval_ms))
        self.timer.timeout.connect(self.refresh)
        self.refresh()
        self._show_dp5(self._dp5_cached())
        self.timer.start()

    # ------------------------------------------------------------------ DAQ
    def _fill_static(self) -> None:
        cfg = self.mgr.config if self.mgr is not None else None
        fn_ao = {}
        if cfg is not None:
            fn_ao = {cfg.ao_x: "X deflection", cfg.ao_y: "Y deflection"}
            for n in ("aux0", "aux1"):
                p = cfg.aux_physical(n)
                if p:
                    fn_ao[p] = n
        for i, ch in enumerate(self.ao_names):
            self.ao.setItem(i, 0, _item(ch))
            self.ao.setItem(i, 1, _item(fn_ao.get(ch, "—")))
        fn_ai = {v: k for k, v in (cfg.ai_channels.items() if cfg is not None else [])}
        for i, ch in enumerate(self.ai_names):
            self.ai.setItem(i, 0, _item(ch))
            self.ai.setItem(i, 1, _item(fn_ai.get(ch, "")))
        if cfg is not None:
            self.blank_line.setText(cfg.blank_line + ("" if cfg.blank_active_high else " (active LOW)"))

    def _set_values(self) -> dict:
        """What the outputs were last set to, by physical AO channel."""
        cfg, mgr = self.mgr.config, self.mgr
        b = mgr.beam_state
        vals = {cfg.ao_x: b.x_v, cfg.ao_y: b.y_v}
        for n, (phys, v) in mgr.aux_state.items():
            if phys:
                vals[phys] = v
        return vals

    # ------------------------------------------------------------------ picoammeter
    def _pico(self):
        return getattr(self.backend, "beam_current", None)

    def _pico_work(self, fn) -> None:
        """Run *fn(monitor)* in a thread (a zero correction takes seconds); errors show in the box."""
        m = self._pico()
        if m is None:
            return

        def work():
            try:
                fn(m)
                self.pico_error = ""
            except Exception as e:  # noqa: BLE001
                self.pico_error = str(e) or type(e).__name__

        threading.Thread(target=work, name="picoammeter debug", daemon=True).start()

    def refresh_pico(self) -> None:
        from ..hal.picoammeter import format_current

        m = self._pico()
        for b in (self.b_pico_read, self.b_pico_zero):
            b.setEnabled(m is not None and m.connected)
        if m is None:
            why = getattr(self.backend, "errors", {}).get("picoammeter", "")
            self.pico_state.setText("<b>No picoammeter</b> " + (why or "(not configured)"))
            self.pico_value.setText("—")
            return
        r = m.last
        bits = [f"<b>{m.description}</b>",
                "connected" if m.connected else f"<span style='color:#c00'>not connected: {m.error}</span>"]
        if r.error and m.connected:
            bits.append(f"<span style='color:#b60'>{r.error}</span>")
        if self.pico_error:
            bits.append(f"<span style='color:#c00'>{self.pico_error}</span>")
        self.pico_state.setText(" · ".join(bits))
        self.pico_value.setText(format_current(r.current_a))

    def refresh(self) -> None:
        """One update of every DAQ reading (the timer's)."""
        self.refresh_pico()
        mgr, h = self.mgr, self.handle
        if mgr is None:
            self.state.setText("<b>No scan DAQ</b> " + str(getattr(self.backend, "errors", {}).get("daq", "")))
            for w in (self.c_blank, self.c_ext):
                w.setEnabled(False)
            return
        busy = mgr.active_owner
        lease = mgr.lease
        bits = [f"<b>{mgr.backend.capabilities().name}</b>",
                "simulated" if mgr.backend.capabilities().simulated else "hardware",
                "connected" if mgr.connected else f"<span style='color:#c00'>disconnected: {mgr.lost_reason}</span>"]
        if busy:
            bits.append(f"<span style='color:#b60'>stream running ({busy}): inputs not read</span>")
        if lease is not None:
            bits.append(f"reserved by '{lease.owner}' ({lease.reason})")
        if mgr.blanker_released:
            bits.append("<span style='color:#d60'><b>blanker released</b></span>")
        self.state.setText(" · ".join(bits))
        # AO set values (+ the live beam position from the scan monitor while a stream runs)
        set_v = self._set_values()
        tap = mgr.backend.output_tap
        live = None
        if busy and tap is not None and hasattr(tap, "position"):
            try:
                live = tap.position()
            except Exception:  # noqa: BLE001
                live = None
        for i, ch in enumerate(self.ao_names):
            v = set_v.get(ch)
            self.ao.setItem(i, 2, _item("" if v is None else f"{v:+.4f}"))
        meas = None
        can_read = mgr.connected and not busy and (lease is None or lease.owner == h.owner)
        if can_read:
            try:
                meas = h.read_ao_readback(self.ao_names)
            except Exception:  # noqa: BLE001 - a display only
                meas = None
        for i, ch in enumerate(self.ao_names):
            if meas is not None:
                txt = f"{meas[ch]:+.4f}"
            elif busy and live is not None and ch in (mgr.config.ao_x, mgr.config.ao_y):
                txt = f"{live[0 if ch == mgr.config.ao_x else 1]:+.4f} (scan)"
            else:
                txt = "busy" if busy else "n/a"
            self.ao.setItem(i, 3, _item(txt))
        # AI
        data = None
        if can_read:
            try:
                data = h.read_ai_physical(self.ai_names, samples=200, rate=100e3)
            except Exception as e:  # noqa: BLE001
                self.ai_label.setText(f"cannot read: {e}")
        for i in range(len(self.ai_names)):
            if data is None:
                self.ai.setItem(i, 2, _item("busy" if busy else "—"))
                self.ai.setItem(i, 3, _item(""))
            else:
                self.ai.setItem(i, 2, _item(f"{float(np.mean(data[i])):+.4f}"))
                self.ai.setItem(i, 3, _item(f"{float(np.std(data[i])) * 1e3:.2f}"))
        # digital lines
        b = mgr.beam_state
        known = bool(np.isfinite(b.x_v))
        lvl = mgr.backend.blank_level(b.blank) if known else None
        self.blank_state.setText(
            ("released (beam on)" if mgr.blanker_released else "blanked" if b.blank else "beam on")
            + f" · {_level(lvl)}")
        ext = mgr.external_control
        levels = mgr.backend.external_levels(ext) if ext is not None else {}
        for w, lab in self.wire_labels.items():
            lab.setText(_level(levels.get(w)) + ("" if ext is None else " · " + ("external" if ext else "internal")))
        self._updating = True
        try:
            self.c_blank.setChecked(bool(b.blank))
            self.c_ext.setChecked(bool(ext))
        finally:
            self._updating = False
        idle = mgr.connected and not busy
        self.c_blank.setEnabled(idle)
        self.c_ext.setEnabled(idle and mgr.has_external_control)

    def _set_blank(self, blank: bool) -> None:
        if self._updating or self.handle is None:
            return
        try:
            self.handle.set_blank(bool(blank))
        except Exception as e:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(self, "Beam blanker", str(e))
        self.refresh()

    def _set_external(self, on: bool) -> None:
        if self._updating or self.handle is None:
            return
        try:
            self.handle.set_external_control(bool(on))
            if not on:
                self.handle.release()  # give the switch back: other modules may claim it
        except Exception as e:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(self, "SEM scan control", str(e))
        self.refresh()

    # ------------------------------------------------------------------ DP-5
    def _dp5(self):
        mca = getattr(self.backend, "mca", None)
        return getattr(mca, "device", None) if mca is not None else None

    def _dp5_cached(self):
        dev = self._dp5()
        return getattr(dev, "cached_status", None) if dev is not None else None

    def read_dp5_status(self) -> None:
        dev = self._dp5()
        if dev is None:
            return
        try:
            st = dev.status()
        except Exception as e:  # noqa: BLE001
            self.dp5_summary.setText(f"status: {e}")
            return
        self._show_dp5(st)

    def _show_dp5(self, st) -> None:
        dev = self._dp5()
        if dev is None:
            self.dp5_summary.setText("No DP-5 (EDS not configured or not open)")
            for b in (self.b_status, self.b_diag):
                b.setEnabled(False)
            return
        if st is None:
            self.dp5_summary.setText("No status received yet: Read status")
            return
        self.dp5_summary.setText(st.summary())
        rows = [(f.name, getattr(st, f.name)) for f in dataclasses.fields(st) if f.name != "raw"]
        self.dp5_fields.setRowCount(len(rows))
        for i, (k, v) in enumerate(rows):
            self.dp5_fields.setItem(i, 0, _item(k))
            self.dp5_fields.setItem(i, 1, _item(f"{v:.4g}" if isinstance(v, float) else str(v)))
        self.dp5_raw.setPlainText(hexdump(bytes(st.raw or b"")))

    def read_diagnostics(self) -> None:
        """Request the diagnostic block off the GUI thread (it takes up to 2.5 s)."""
        dev = self._dp5()
        if dev is None:
            return
        self.b_diag.setEnabled(False)
        self.dp5_diag.setPlainText("reading…")
        self.dp5_tabs.setCurrentWidget(self.dp5_diag)

        def work():
            try:
                self.diagReady.emit(bytes(dev.diagnostic_data()))
            except Exception as e:  # noqa: BLE001
                self.diagReady.emit(f"{type(e).__name__}: {e}")

        threading.Thread(target=work, name="dp5-diagnostics", daemon=True).start()

    def _show_diag(self, data) -> None:
        self.b_diag.setEnabled(True)
        if isinstance(data, bytes):
            self.diag_data = data
            self.dp5_diag.setPlainText(f"{len(data)} bytes\n\n" + hexdump(data))
        else:
            self.dp5_diag.setPlainText(f"cannot read: {data}")

    # ------------------------------------------------------------------ oscilloscope
    def open_scope(self):
        """The Oscilloscope / FFT window (one), on the input selected in the AI table."""
        from .scope import ScopeDialog

        if self.scope is not None:
            self.scope.raise_()
            self.scope.activateWindow()
            return self.scope
        row = self.ai.currentRow()
        ch = self.ai_names[row] if 0 <= row < len(self.ai_names) else None
        mw = self.parent()
        prepare = getattr(mw, "free_daq", None)
        users = getattr(mw, "beam_users", None)
        mgr = self.mgr

        def scanning():  # a scan to ride along: SEM / EDS imaging (or any stream but the scope's)
            return bool(users and users()) or mgr.active_owner not in (None, "oscilloscope")

        d = ScopeDialog(self.backend, mw or self, prepare=prepare, channel=ch, scanning=scanning)
        d.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        d.finished.connect(lambda _r: setattr(self, "scope", None))
        self.scope = d
        d.show()
        return d

    # ------------------------------------------------------------------ closing
    def done(self, r) -> None:  # noqa: D401 - Qt override
        if self.scope is not None:
            self.scope.reject()
        self.timer.stop()
        if self.handle is not None:
            try:
                self.handle.close()  # releases what it claimed (external scan back to the SEM)
            except Exception:  # noqa: BLE001
                pass
            self.handle = None
        super().done(r)
