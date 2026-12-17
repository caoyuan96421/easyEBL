"""The litho runner's hardware on the easyEBL backend, and the GUI-thread bridge.

:class:`BackendHardware` drives the shared backend:

* stage – :class:`~easyebl.microscope.stage.StageControl` (X, Y, Z; every move behind the modal wait dialog);
* magnification – the SEM (the field follows through the global field calibration);
* beam condition – the microscope module's beam presets (never HV, never the beam itself);
* focus by hand – a prompt that does not block the other windows, with the SEM window scanning
  live (before a beam calibration);
* marks – the SEM imaging window: the scan zooms onto the predicted mark (beam shift + scan
  width, the column is not touched) but does not start – the user takes a Single image or Loops
  (the blanker stays engaged until then); each click centres the scan there, *Confirm* takes the
  scan centre (centring pick mode);
* exposure – :class:`~easyebl.litho.writer.LithoWriter` on its own DAQ handle (the imaging
  engine is stopped first, so it does not scan over the resist).

Interactive steps run on the GUI thread through :class:`GuiBridge`; the runner thread waits.
"""
from __future__ import annotations

import concurrent.futures
import threading
import time

from PySide6 import QtCore, QtWidgets

from ..runner import LithoHardware

__all__ = ["GuiBridge", "BackendHardware", "FocusPrompt", "show_prompt"]


def show_prompt(box: QtWidgets.QDialog) -> None:
    """Show a question of the lithography: on top, but not modal – the rest of the program stays usable (the
    Litho view can be panned and zoomed) while it waits for the answer (``finished``)."""
    box.setWindowModality(QtCore.Qt.NonModal)
    box.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, True)
    box.finished.connect(box.deleteLater)
    box.show()
    box.raise_()
    box.activateWindow()


class FocusPrompt(QtWidgets.QDialog):
    """Not modal (the SEM and Microscope windows stay usable), on top: *Continue* / *Abort*.
    ``answered(bool)`` once; closing it is Abort."""

    answered = QtCore.Signal(bool)

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Lithography: focus and stigmate")
        self.setModal(False)
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, True)
        self._done = False
        lab = QtWidgets.QLabel(text)
        lab.setWordWrap(True)
        self.text = lab
        self.b_continue = QtWidgets.QPushButton("Continue")
        self.b_continue.setDefault(True)
        self.b_abort = QtWidgets.QPushButton("Abort")
        self.b_continue.clicked.connect(lambda: self.finish(True))
        self.b_abort.clicked.connect(lambda: self.finish(False))
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.b_abort)
        row.addWidget(self.b_continue)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(lab)
        lay.addLayout(row)
        self.resize(440, 160)

    def finish(self, ok: bool) -> None:
        if not self._done:
            self._done = True
            self.answered.emit(bool(ok))
        self.hide()
        self.deleteLater()

    def reject(self):  # Esc / closing
        self.finish(False)

    def closeEvent(self, ev):  # noqa: N802
        self.finish(False)
        ev.accept()


class GuiBridge(QtCore.QObject):
    """Run ``fn(future)`` on the GUI thread (it resolves the future, now or later) and wait for it."""

    _call = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._call.connect(self._run, QtCore.Qt.QueuedConnection)
        self.cancelled = threading.Event()

    def _run(self, item):
        fn, fut = item
        try:
            fn(fut)
        except Exception as e:  # noqa: BLE001 - handed to the waiting thread
            if not fut.done():
                fut.set_exception(e)

    def call(self, fn, timeout: float | None = None, on_cancel=None):
        """Blocking (not on the GUI thread).  Returns the future's result, or None when
        :attr:`cancelled` is set while waiting (then ``on_cancel()`` runs on the GUI thread)."""
        fut: concurrent.futures.Future = concurrent.futures.Future()
        if QtCore.QThread.currentThread() is self.thread():
            self._run((fn, fut))
            return fut.result(timeout)
        self._call.emit((fn, fut))
        waited = 0.0
        while True:
            try:
                return fut.result(0.1)
            except concurrent.futures.TimeoutError:
                waited += 0.1
                if self.cancelled.is_set():
                    if on_cancel is not None:
                        self._call.emit((lambda f: (on_cancel(), f.set_result(None)), concurrent.futures.Future()))
                    return None
                if timeout is not None and waited >= timeout:
                    raise


class BackendHardware(LithoHardware):
    def __init__(self, engine, manager, bundle, bridge: GuiBridge, open_sem=None, parent_widget=None,
                 owner: str = "litho", axes=None, beam_current=None):
        from ..coords import S3000_AXES

        #: () -> the global :class:`~easyebl.hal.picoammeter.BeamCurrentMonitor` (or None)
        self.beam_current = beam_current or (lambda: None)
        self.axes = axes or S3000_AXES  # Hardware → Configure… → Microscope
        self.engine = engine
        self.manager = manager
        self.bundle = bundle
        self.bridge = bridge
        self.open_sem = open_sem  # () -> SEMWindow
        self.parent = parent_widget
        self._monitor = None  # the stream of the exposure being written
        self.handle = manager.get_handle(owner) if manager is not None else None
        self.status = lambda text: None  # set by the window (what the run waits for)
        self.show_litho = lambda: None  # (GUI thread) brings the Lithography tab forward (the program sets it)
        self.move_dialog = None  # the "Stage moving" dialog while a programmed move runs
        self.move_dialogs = 0  # how many were shown
        self._move_notes: list = []  # see move_notes
        self._was_correcting: bool | None = None  # the stage's correction before the run (correct_stage)
        self.focus_prompt = None  # the "focus and stigmate" prompt while it waits
        self.on_focus_prompt = lambda on: None  # (GUI thread) True: the prompt shows, False: answered

    # ---------------------------------------------------------------- output rate
    #: the simulator streams no faster than this (as the imaging engine: it is lighter)
    SIMULATED_RATE = 500e3

    def max_output_rate(self):
        """The DAQ's limit for the X / Y stream, on its clock (2 MS/s on the USB-6363)."""
        from ..compiler import device_rate

        cfg = getattr(self.manager, "config", None) if self.manager is not None else None
        if cfg is None:
            return None
        return device_rate(cfg.max_ao_rate_for(cfg.stream_ao_channels))

    def output_rate(self):
        """The exposure streams at the DAQ's top output rate (the simulator at most 500 kS/s)."""
        r = self.max_output_rate()
        if r is None:
            return None
        from ...hal.simulated import SimulatedBackend

        if isinstance(getattr(self.manager, "backend", None), SimulatedBackend):
            r = min(r, self.SIMULATED_RATE)
        return r

    # ---------------------------------------------------------------- column
    def _autotune(self):
        t = getattr(self.bundle, "autotune", None) if self.bundle is not None else None
        if t is None:
            raise RuntimeError("auto focus / stigmation needs the microscope and the imaging engine")
        return t

    def auto_focus(self):
        self.status("auto focus")
        return self._autotune().run_focus()

    def auto_stigmate(self):
        self.status("auto stigmation")
        return self._autotune().run_stigmate()

    def focus_far(self):
        self.status("auto focus and stigmation")
        return self._tune_full_field("run_far")

    def focus_near(self, reference=None):
        self.status("auto focus near the present WD")
        return self._tune_full_field("run_near", reference)

    def _tune_full_field(self, run: str, *args):
        """Over the full scan field; the SEM window shows it (the plot of the sharpness)."""
        t = self._autotune()

        def show(fut):
            try:
                if self.open_sem is not None:
                    self.open_sem()
                self.engine.full_field()
            finally:
                fut.done() or fut.set_result(None)

        self.bridge.call(show)
        return getattr(t, run)(*args)

    # ---------------------------------------------------------------- stage
    @property
    def stage(self):
        return self.bundle.stage if self.bundle is not None else None

    def stage_axes(self):
        return self.axes

    def stage_busy(self):
        return bool(getattr(self.stage, "busy", False))

    def stage_z(self):
        st = self.stage
        z = st.positions.get("Z") if st is not None else None
        return None if z is None else float(z)

    def working_distance_mm(self):
        sem = getattr(self.bundle, "sem", None) if self.bundle is not None else None
        try:
            wd = sem.working_distance_mm() if sem is not None else None
        except Exception:  # noqa: BLE001
            wd = None
        return None if wd is None else float(wd)

    def depth_of_focus_mm(self):
        """The auto focus's acceptable defocus (blur = the larger of the live pixel and the
        diffraction-limited probe, over 2α) in mm of WD; None without the auto focus."""
        t = getattr(self.bundle, "autotune", None) if self.bundle is not None else None
        if t is None:
            return None
        try:
            from ...microscope.s3000.focus_wd import FINE_WEIGHT

            return float(t.focus_tolerance_counts()) * FINE_WEIGHT / float(t.counts_per_mm())
        except Exception:  # noqa: BLE001
            return None

    def fine_focus_step_mm(self):
        """One FOCUS F count in mm of WD at the present focus and accelerating voltage (the focus table)."""
        sem = getattr(self.bundle, "sem", None) if self.bundle is not None else None
        try:
            from ...microscope.s3000.focus_wd import FINE_WEIGHT, counts_per_mm, focus_kv

            wd = sem.working_distance_mm() if sem is not None else None
            return FINE_WEIGHT / counts_per_mm(float(wd if wd is not None else 15.0), focus_kv(sem))
        except Exception:  # noqa: BLE001
            return None

    def clear_beam_monitor(self):
        """The beam monitor (main window) shows the scan outputs' tap: ask it to clear its screen."""
        tap = getattr(getattr(self.manager, "backend", None), "output_tap", None)
        if tap is not None and hasattr(tap, "request_screen_clear"):
            tap.request_screen_clear()

    def set_working_distance(self, wd_mm):
        """The focus to *wd_mm* through FOCUS C / F (read back: :meth:`working_distance_mm` follows)."""
        sem = getattr(self.bundle, "sem", None) if self.bundle is not None else None
        if sem is None or not self.bundle.connected:
            raise RuntimeError("no microscope: the working distance cannot be set")
        self.status(f"working distance {float(wd_mm):g} mm")
        sem.set_working_distance(float(wd_mm)).result(30)

    def stage_position(self):
        st = self.stage
        if st is None:
            return None
        x, y = st.positions.get("X"), st.positions.get("Y")
        return None if x is None or y is None else (float(x), float(y))

    def read_stage(self):
        st = self.stage
        if st is None:
            raise RuntimeError("no stage (microscope not connected)")
        st.refresh(("X", "Y")).result(30)
        pos = self.stage_position()
        if pos is None:
            raise RuntimeError("the stage position is not known")
        return pos

    def move_stage(self, x, y, z=None):
        """One programmed move (one-way approach in X / Y; Z too when given), behind the modal "Stage moving" dialog of
        the microscope module: it blocks the user's interaction until the move ends and has STOP.
        A move already in progress (e.g. the user's) is waited for first.  Abort stops the stage.
        A move that fails, or ends farther from the target than :attr:`stage_tolerance_um`, is asked about in that
        dialog (Retry / Abort); only after Abort there its error is raised."""
        from ...microscope import StageBusy

        st = self.stage
        if st is None:
            raise RuntimeError("no stage (microscope not connected)")
        self._wait_not_busy(st)
        where = f"({x:.1f}, {y:.1f}" + (f", Z {z:.1f}" if z is not None else "") + ") µm"
        self.status(f"stage moving to {where}")
        targets = {"X": float(x), "Y": float(y)}
        if z is not None:
            targets["Z"] = float(z)
        try:
            fut = st.move(targets, free=not self.stage_held)
        except StageBusy as e:
            raise RuntimeError(f"stage busy: {e}") from e

        def off(final):
            """Why where the move ended is not good enough (as ScheduleRunner.move_stage checks it), or None."""
            lim = {"X": self.stage_tolerance_um, "Y": self.stage_tolerance_um, "Z": max(self.stage_tolerance_um, 1.0)}
            bad = {a: final[a] - v for a, v in targets.items() if final.get(a) is not None and abs(final[a] - v) > lim[a]}
            return None if not bad else ("the stage is " + ", ".join(f"{a} {d:+.2f} µm" for a, d in bad.items())
                                         + f" from the target (tolerance {self.stage_tolerance_um:g} µm)")

        last = self.bridge.call(lambda done: self._show_move(st, fut, f"lithography: to {where}", done, off),
                                on_cancel=st.stop)
        final = (last or fut).result(st.move_timeout_s + 30)  # the positions the move ended with, or its error
        x_, y_ = (final or {}).get("X"), (final or {}).get("Y")
        return None if x_ is None or y_ is None else (float(x_), float(y_))

    def hold_stage(self, on):
        was, self.stage_held = self.stage_held, bool(on)
        if was and not on and self.stage is not None:
            self._wait_not_busy(self.stage, 30.0)
            self.stage.free_motors(("X", "Y"))

    def correct_stage(self, on):
        st = self.stage
        if st is None:
            return ""
        if on is None:  # the run is over
            was, self._was_correcting = self._was_correcting, None
            st.keep_correction("")
            if was is None or was == st.correcting:
                return ""
            t = time.monotonic() + 30.0
            while st.busy and time.monotonic() < t:  # (an aborted move still stopping)
                time.sleep(0.05)
            st.set_correcting(was)
            return f"stage X / Y: periodic error correction {'on' if was else 'off'} again, as before the run"
        if self._was_correcting is None:
            self._was_correcting = st.correcting
        self._wait_not_busy(st)
        st.keep_correction("")
        st.set_correcting(bool(on) and st.correction is not None)
        st.keep_correction("a schedule is running")
        if not on:
            return "stage X / Y: not corrected for the periodic error (schedule settings)"
        if st.correction is None:
            return ("WARNING stage X / Y not corrected for the periodic error: never measured (SEM → Tool → Stage periodic "
                    "error…)")
        return f"stage X / Y: corrected for the periodic error ({st.correction.describe()}, measured {st.correction.measured})"

    def _wait_not_busy(self, st, timeout: float | None = None):
        if not st.busy:
            return
        self.status("waiting for another stage move to end")
        t = 0.0
        limit = st.move_timeout_s if timeout is None else timeout
        while st.busy:
            if self.bridge.cancelled.is_set():
                raise RuntimeError("aborted while another stage move was in progress")
            if t >= limit:
                raise RuntimeError("another stage move did not end")
            threading.Event().wait(0.1)
            t += 0.1

    def _show_move(self, st, fut, description, done, check=None):
        """(GUI thread) The modal wait dialog until *fut* is done – after a failure until the user chose Abort or a
        Retry worked; then resolves *done* with the last try's Future."""
        from ...microscope.movewait import StageMoveDialog

        d = StageMoveDialog(st, fut, description, self.parent, check=check, cancelled=self.bridge.cancelled.is_set)
        self.move_dialog = d
        self.move_dialogs += 1
        try:
            d.exec()
        finally:
            self.move_dialog = None
            self._move_notes += d.notes
            d.deleteLater()
        done.set_result(d.future)

    def move_notes(self):
        out, self._move_notes = self._move_notes, []
        return out

    # ---------------------------------------------------------------- column
    def set_image_lag(self, lag_us):
        before = self.__dict__.setdefault("_lag_before", None)
        if lag_us is None:
            if before is not None:
                self._lag_before = None
                self.engine.update(lag_comp_s=before)
            return
        if before is None:
            self._lag_before = float(self.engine.config.lag_comp_s)
        self.engine.update(lag_comp_s=float(lag_us) * 1e-6)

    def scan_area(self):
        """The SEM imaging window's scan now (the engine's config): centre (XCS µm), width, height, rotation."""
        eng = self.engine
        if eng is None:
            return None
        c = eng.config
        return (tuple(map(float, c.center_um)), float(c.width_um), float(c.height), float(c.rotation_rad))

    def magnification(self):
        if self.bundle is None:
            return None
        return self.bundle.sem.magnification() or getattr(self.bundle.field_scale, "magnification", None)

    def read_magnification(self):
        """``R MAG`` now: the magnification known otherwise is the last one read in the background."""
        if self.bundle is None or not self.bundle.connected:
            raise RuntimeError("no microscope: the magnification cannot be read")
        sem = self.bundle.sem
        sem.refresh(("MAG",)).result(30)
        fs = self.bundle.field_scale
        if fs is not None:
            fs.apply()  # the field follows it (mostly done by the reading)
        return sem.magnification()

    def capture_image(self, width_um, px, frames=1, speed=None):
        """A centred photo scan of *width_um* (scan rotation 0) with the imaging engine – narrowed to the
        widest that fits the ±10 V range when the scan waveform (line start, flyback) would not; the
        returned pixel size is the one scanned.  *speed*: a scan speed preset name (None: as set)."""
        n = int(px)
        geo = dict(nx=n, ny=n, center_um=(0.0, 0.0), rotation_rad=0.0)
        w = float(width_um)
        # the widest this very capture can scan: checked on its own waveform – the speed's dwell, line
        # start and flyback – not the live scan's
        fit = float(self.engine.capture_width(w, speed=speed, **geo))
        if fit <= 0:
            raise RuntimeError(f"no {n} px scan fits the deflection range at this speed")
        if fit < w * (1 - 1e-6):
            self.status(f"imaging {fit:.4g} µm: {w:.4g} µm does not fit the deflection range")
            w = fit
        else:
            self.status(f"imaging {w:.4g} µm at {n} px")
        with self._reads_held():  # nothing moves while the image is taken: no background SEM / stage reads
            # narrow: should the live settings change meanwhile, the capture still narrows rather than fail
            f = self.engine.capture(frames=int(frames), width_um=w, speed=speed, narrow=True, **geo)
            c = self.engine.config
            per_frame = self.engine.frame_time_s() * n * n / max(1, c.nx * c.ny)  # this capture's pixels
            frame = f.result(max(60.0, 4 * frames * per_frame + 30.0))
            self.engine.stop()
        return frame.image, tuple(frame.config.pixel_size_um)

    def _link(self):
        return getattr(self.bundle, "link", None) if self.bundle is not None else None

    def _reads_held(self):
        """The microscope's background reads held (a context manager; nothing without a link)."""
        import contextlib

        link = self._link()
        poller = getattr(link, "_poller", None) if link is not None else None
        return poller.held() if poller is not None else contextlib.nullcontext()

    # ---------------------------------------------------------------- errors during a run
    def link_problem(self):
        bad = [k for k in self._links() if k.state not in ("connected", "closed")]
        if not bad:
            return None
        return "; ".join(f"{'the stage link' if getattr(k, 'role', '') == 'stage' else 'the SEM link'} not connected"
                         + (f" ({k.error})" if k.error else "") for k in bad)

    def _links(self) -> list:
        """The SEM's link and the stage controller's (those there are)."""
        link = self._link()
        return link.links() if link is not None and hasattr(link, "links") else ([link] if link else [])

    def link_log(self):
        import os

        logs = [p for k in self._links() for p in (getattr(k, "saved_logs", None) or [])]
        if not logs:
            return None
        return max(enumerate(logs), key=lambda ip: (os.path.getmtime(ip[1]) if os.path.exists(ip[1]) else 0.0,
                                                    ip[0]))[1]

    def resync_link(self):
        """Reconnect the link(s) that are not connected (nothing resent) and read the stage's X, Y and Z back."""
        links = [k for k in self._links() if k.state not in ("connected", "closed")] or self._links()
        if not links:
            return ""
        for k in links:
            k.reconnect().result(30)
        st = self.stage
        if st is None:
            return "reconnected"
        st.refresh(("X", "Y", "Z")).result(30)
        p = st.positions
        return (f"stage reads X {p.get('X', float('nan')):.1f}, Y {p.get('Y', float('nan')):.1f}, "
                f"Z {p.get('Z', float('nan')):.1f} µm")

    def ask_error(self, report):
        """Resume / Retry / Ignore / Abort (of ``report.choices``) for an error during a run; not modal, the run
        waits.  The run's Abort answers it with Abort."""
        self.status("an error: waiting for you")

        def show(fut):
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Critical, "Lithography – error during the run",
                                        report.text(), parent=self.parent)
            buttons = {}
            if "resume" in report.choices:
                buttons["resume"] = box.addButton("Resume from the break point", QtWidgets.QMessageBox.AcceptRole)
            if "retry" in report.choices:
                buttons["retry"] = box.addButton("Reconnect and retry" if report.link else "Retry",
                                                 QtWidgets.QMessageBox.AcceptRole)
            if "fallback" in report.choices:
                buttons["fallback"] = box.addButton(report.fallback or "Fall back and continue",
                                                    QtWidgets.QMessageBox.AcceptRole)
            if "ignore" in report.choices:
                buttons["ignore"] = box.addButton("Ignore and continue", QtWidgets.QMessageBox.DestructiveRole)
            if "abort" in report.choices:
                buttons["abort"] = box.addButton("Abort the run", QtWidgets.QMessageBox.RejectRole)
            if "resume" in buttons:
                box.setDefaultButton(buttons["resume"])
            elif "retry" in buttons and not report.written:
                box.setDefaultButton(buttons["retry"])
            elif "abort" in buttons:
                box.setDefaultButton(buttons["abort"])
            self.error_box = box

            def done(*_):
                self.error_box = None
                c = box.clickedButton()
                ans = next((k for k, b in buttons.items() if b is c), None)
                if ans is None:  # closed (Esc): the safe answer
                    ans = "abort" if "abort" in buttons else "ignore"
                if not fut.done():
                    fut.set_result(ans)

            box.finished.connect(done)
            self.show_litho()
            show_prompt(box)

        def cancel():
            box = getattr(self, "error_box", None)
            if box is not None:
                box.reject()

        self.error_box = None
        return self.bridge.call(show, on_cancel=cancel) or "abort"

    def field_um(self):
        return float(self.engine.calibration.field_size_um)

    def field_at_1x_um(self):
        fs = getattr(self.bundle, "field_scale", None)
        if fs is not None:
            return float(fs.k_um)
        mag = self.bundle.sem.magnification() if self.bundle is not None else None
        return self.field_um() * float(mag or 1000.0)

    def scan_rotation(self):
        if self.bundle is None:
            return None
        return self.bundle.sem.state.get("rotation")

    def set_scan_rotation(self, degrees):
        if self.bundle is None or not self.bundle.connected:
            raise RuntimeError("no microscope: the scan rotation cannot be set")
        self.bundle.sem.set_rotation(int(degrees)).result(30)

    def set_magnification(self, mag):
        if self.bundle is None or not self.bundle.connected:
            raise RuntimeError("no microscope: the magnification cannot be set")
        m = float(mag)
        self.bundle.sem.set_magnification(int(m) if m.is_integer() else m).result(30)  # the driver takes ints
        fs = self.bundle.field_scale
        if fs is not None:
            fs.apply()
        return self.field_um()

    def preset_names(self):
        if self.bundle is None:
            return None
        return [p.get("name", "") for p in self.bundle.settings.beam_presets]

    def apply_preset(self, name):
        from ...microscope.sem import PRESET_KEYS

        if self.bundle is None or not self.bundle.connected:
            raise RuntimeError("no microscope: the beam preset cannot be recalled")
        p = next((p for p in self.bundle.settings.beam_presets if p.get("name") == name), None)
        if p is None:
            raise KeyError(f"no beam preset named {name!r} (Microscope → Beam presets…)")
        self.status(f"recalling beam preset {name!r}")
        self.bundle.sem.apply_preset({k: p[k] for k in PRESET_KEYS}).result(60)
        self.last_preset = name

    # ---------------------------------------------------------------- interactive
    def measure_marks(self, requests):
        if self.open_sem is None:
            raise RuntimeError("the SEM imaging window is not available for mark picking")
        out = []
        try:
            for r in requests:
                self.status(f"{r.label}: Single or Loop in the SEM window, then click the mark")

                def show(fut, r=r):
                    sem = self.open_sem()
                    if sem is None:
                        raise RuntimeError("cannot open the SEM imaging window")
                    self._sem = sem
                    # centred on the prediction (not started: the user scans); near the field edge the scan
                    # narrows to fit instead of moving away from it
                    self.engine.center_and_fit(r.predicted_xcs, r.view_um)
                    sem.request_pick(r.prompt or f"{r.label} (CCS {r.ccs[0]:.2f}, {r.ccs[1]:.2f} µm) – "
                                                 "predicted at the magenta cross, centre it on the green one",
                                     lambda xy: fut.done() or fut.set_result(xy), targets=[r.predicted_xcs],
                                     width_um=r.view_um)
                    sem.view.clear()  # the last image is of another place: not mistaken for the prediction

                def cancel():
                    sem = getattr(self, "_sem", None)
                    if sem is not None:
                        sem.cancel_pick()

                xy = self.bridge.call(show, on_cancel=cancel)
                if xy is None:
                    return None
                out.append((float(xy[0]), float(xy[1])))
            return out
        finally:
            self.bridge._call.emit((lambda f: self._after_marks(), concurrent.futures.Future()))

    def show_cup(self, xy, label=""):
        """The Faraday cup's centre found: a ring on the SEM image (the SEM window opened; None clears it)."""
        if self.open_sem is None:
            return

        def show(fut):
            try:
                sem = self.open_sem() if xy is not None else getattr(self, "_sem", None)
                if sem is not None:
                    self._sem = sem
                    sem.view.set_marks([] if xy is None else [(float(xy[0]), float(xy[1]), label)])
            finally:
                fut.done() or fut.set_result(None)

        try:
            self.bridge.call(show)
        except Exception:  # noqa: BLE001 - only a display
            pass

    def _after_marks(self):
        try:  # stop scanning over the resist; the next scan starts from the full field
            self.engine.stop()
            self.engine.full_field()
        except Exception:  # noqa: BLE001
            pass

    def ask(self, text):
        def show(fut):
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Question, "Lithography", text,
                                        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, self.parent)
            self.question_box = box

            def done(r):
                self.question_box = None
                if not fut.done():
                    fut.set_result(r == QtWidgets.QMessageBox.Yes)

            box.finished.connect(done)
            self.show_litho()
            show_prompt(box)

        def cancel():
            box = getattr(self, "question_box", None)
            if box is not None:
                box.reject()

        return bool(self.bridge.call(show, on_cancel=cancel))

    def ask_alignment(self, text):
        """The Global Align passes disagree: Repeat / Continue (anyway) / Abort."""
        def show(fut):
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Global Align", text, parent=self.parent)
            b_rep = box.addButton("Repeat", QtWidgets.QMessageBox.AcceptRole)
            b_cont = box.addButton("Continue anyway", QtWidgets.QMessageBox.DestructiveRole)
            box.addButton("Abort", QtWidgets.QMessageBox.RejectRole)
            box.setDefaultButton(b_rep)
            self.alignment_box = box

            def done(*_):
                self.alignment_box = None
                c = box.clickedButton()
                if not fut.done():
                    fut.set_result("repeat" if c is b_rep else "continue" if c is b_cont else "abort")

            box.finished.connect(done)
            self.show_litho()
            show_prompt(box)

        def cancel():
            box = getattr(self, "alignment_box", None)
            if box is not None:
                box.reject()

        return self.bridge.call(show, on_cancel=cancel) or "abort"

    def ask_out_of_field(self, text, retry):
        """A field's pattern is outside the field of view: Retry (when the stage can help) / Skip / Abort."""
        self.status("pattern outside the field: waiting for you")

        def show(fut):
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Pattern outside the field", text,
                                        parent=self.parent)
            b_retry = box.addButton("Retry (move the stage)", QtWidgets.QMessageBox.AcceptRole)
            b_skip = box.addButton("Skip this field", QtWidgets.QMessageBox.DestructiveRole)
            b_abort = box.addButton("Abort the run", QtWidgets.QMessageBox.RejectRole)
            b_retry.setEnabled(bool(retry))
            box.setDefaultButton(b_retry if retry else b_abort)
            box.setEscapeButton(b_abort)
            self.field_box = box

            def done(*_):
                self.field_box = None
                c = box.clickedButton()
                if not fut.done():
                    fut.set_result("retry" if c is b_retry else "skip" if c is b_skip else "abort")

            box.finished.connect(done)
            self.show_litho()  # the red dots are there
            show_prompt(box)

        def cancel():
            box = getattr(self, "field_box", None)
            if box is not None:
                box.reject()

        return self.bridge.call(show, on_cancel=cancel) or "abort"

    def prepare_run(self):
        sem = getattr(self.bundle, "sem", None) if self.bundle is not None else None
        if sem is None or not self.bundle.connected:
            raise RuntimeError("the microscope is not connected")
        self.status("SEM: RUN mode, Slow scan 2")
        # only what is not so already: the SEM refuses RUN ON when running (E2, "unexecutable")
        self._ensure(sem, "RUN", "running", True, lambda: sem.set_running(True))
        self._ensure(sem, "SCAN", "scan", "2", lambda: sem.set_scan("2"))

    @staticmethod
    def _ensure(sem, item: str, key: str, want, send) -> None:
        """Read *item*; send only when ``sem.state[key]`` is not *want*.  A refusal is an error only
        when the SEM is still not so afterwards."""
        sem.refresh((item,)).result(30)
        if sem.state.get(key) == want:
            return
        try:
            send().result(30)
        except Exception:
            sem.refresh((item,)).result(30)
            if sem.state.get(key) != want:
                raise

    def ask_focus(self, text):
        """The SEM window scans live over the full field; the prompt waits (not modal) – focus and
        stigmate on the SEM panel or in the Microscope / SEM windows.  The scan stops afterwards."""
        self.status("focus and stigmate by hand, then Continue")

        def show(fut):
            if self.open_sem is not None:
                try:
                    sem = self.open_sem()
                    if sem is not None:
                        self.engine.full_field()
                        self.engine.run()
                except Exception:  # noqa: BLE001 - the prompt still shows (the SEM's own display works too)
                    pass
            d = FocusPrompt(text, self.parent)
            self.focus_prompt = d
            self.on_focus_prompt(True)

            def answered(ok):
                self.focus_prompt = None
                self.on_focus_prompt(False)
                try:
                    self.engine.stop()
                except Exception:  # noqa: BLE001
                    pass
                if not fut.done():
                    fut.set_result(bool(ok))

            d.answered.connect(answered)
            d.show()
            d.raise_()

        def cancel():
            d = getattr(self, "focus_prompt", None)
            if d is not None:
                d.finish(False)

        return bool(self.bridge.call(show, on_cancel=cancel))

    # ---------------------------------------------------------------- beam current
    def read_beam_current(self, x_um, y_um, settle_s, samples):
        """The beam parked (not blanked) at (x, y) µm of the field – the Faraday cup – with the SEM on
        external scan, *settle_s*, the mean of *samples* picoammeter readings; blanked again after."""
        from ...imaging.beam_current import read_current_at

        return read_current_at(self.engine, self.handle, self.beam_current(), x_um, y_um, settle_s, samples,
                               status=self.status)

    # ---------------------------------------------------------------- exposure
    def expose(self, pattern, params, transform, settings):
        from ..writer import LithoWriter

        try:
            self.engine.stop()
            self.engine.wait_idle(5.0)
            w = LithoWriter(self.handle, self.engine.calibration, settings)
            # before the lease: compiling does not hold the DAQ
            job = w.compile(pattern, params, transform, progress=self.compile_progress)
            if self.before_stream is not None:
                self.before_stream()
        except Exception as e:
            e.nothing_written = True  # (the run's question says so)
            raise
        return self._stream_job(w, job, 0, f"exposing {len(pattern)} element(s)")

    def resume_exposure(self, point):
        self.engine.stop()
        self.engine.wait_idle(5.0)
        if self.before_stream is not None:
            self.before_stream()
        return self._stream_job(point.writer, point.job, point.start, "resuming the exposure")

    def stream_monitor(self):
        return self._monitor

    def _stream_job(self, w, job, start: int, text: str):
        from ...hal import StreamMonitor

        # The DAQ reserved for the exposure (the imaging engine cannot scan over the resist meanwhile)
        # and the SEM on external scan for it (the HAL blanks the beam before switching; the previous
        # scan source comes back when the lease ends, also on failure).  The writer refuses to stream
        # if the SEM is not on external scan.
        with self._reads_held(), self.handle.exclusive("lithography exposure", timeout=30.0,
                                                        external_control=True):
            self.status(text)
            self._monitor = StreamMonitor()
            try:
                return w.expose_job(job, start=start, monitor=self._monitor)
            finally:
                self._monitor = None

    def measure_beam_delay(self, config=None, progress=None, abort=None):
        """On the pattern under the beam now, at the field's centre and the present magnification, with the
        SEM at Slow scan 2 (its scan speed sets the delay; the runs use it).  *abort*: an event; set it,
        then :meth:`abort`."""
        from ..beamdelay import measure_beam_delay

        if self.handle is None or self.engine is None:
            raise RuntimeError("the beam delay needs the DAQ")
        self.engine.stop()
        self.engine.wait_idle(5.0)
        self.prepare_run()
        rate = min(self.output_rate(), self.handle.config.max_scan_rate(1))
        with self._reads_held():
            return measure_beam_delay(self.handle, self.engine.calibration, config, rate,
                                      self.engine.config.ai_channels[0], self.engine.options.ai_range_v,
                                      progress, abort)

    def abort(self):
        self.bridge.cancelled.set()
        t = getattr(self.bundle, "autotune", None) if self.bundle is not None else None
        if t is not None:
            t.cancel()
        if self.handle is not None:
            self.handle.abort()

    def close(self):
        if self.handle is not None:
            try:
                self.handle.close()
            except Exception:  # noqa: BLE001
                pass
