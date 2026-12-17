"""Align Rotation in the SEM window (:mod:`easyebl.imaging.align_rotation` on the window's imaging
engine, the microscope's stage and the picoammeter).

The run is a worker thread behind the window's modal progress window (Cancel / Esc).  What has to happen
on the GUI thread – the progress text, and the click on the cup when it is not found (the progress
window steps aside meanwhile) – goes through :class:`_Bridge`.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import math
import threading
import time

import numpy as np

from PySide6 import QtCore

from ..align_rotation import AlignCancelled, AlignError, AlignRig, CupNotFound, align_rotation

__all__ = ["SEMAlignRig", "AlignRotationRun"]

#: the image the cup is found in (pixels across the field) …
ALIGN_PIXELS = 512
#: … more in a wide field: pixels no larger than this (µm; the hole is about 120 µm wide), up to so many
ALIGN_PIXEL_UM, ALIGN_PIXELS_MAX = 7.0, 2048
#: the beam parked in the cup: settling (s) and picoammeter readings averaged
CURRENT_SETTLE_S, CURRENT_SAMPLES = 0.3, 3


class _Bridge(QtCore.QObject):
    """Run ``fn(future)`` on the GUI thread and wait (from the worker) for the future."""

    _call = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._call.connect(self._run, QtCore.Qt.QueuedConnection)

    def _run(self, item):
        fn, fut = item
        try:
            fn(fut)
        except Exception as e:  # noqa: BLE001 - handed to the worker
            if not fut.done():
                fut.set_exception(e)

    def post(self, fn) -> None:
        """Run ``fn()`` on the GUI thread (not waited for)."""
        self._call.emit((lambda f: (fn(), f.set_result(None)), concurrent.futures.Future()))

    def call(self, fn, cancelled: threading.Event, on_cancel=None):
        """Blocking; ``on_cancel()`` (GUI thread) and :class:`AlignCancelled` when *cancelled* is set."""
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._call.emit((fn, fut))
        while True:
            try:
                return fut.result(0.1)
            except concurrent.futures.TimeoutError:
                if cancelled.is_set():
                    if on_cancel is not None:
                        self.post(on_cancel)
                    raise AlignCancelled("cancelled") from None


class SEMAlignRig(AlignRig):
    """The SEM window's rig: images with its engine (centred, scan rotation 0, the full field), the stage
    move that brings a field point to the middle with *stage_move* (2 × 2, the window's
    :meth:`~easyebl.imaging.sem.window.SEMWindow.stage_move_matrix`), the picoammeter from *monitor*
    (``() -> BeamCurrentMonitor | None``)."""

    def __init__(self, window, stage, stage_move, monitor=None, log=None):
        self.window = window
        self.engine = window.engine
        self.stage = stage
        self.m = np.asarray(stage_move, float).reshape(2, 2)
        self.monitor = monitor or (lambda: None)
        self.cancelled = threading.Event()
        self.bridge = _Bridge()
        self.bridge.moveToThread(window.thread())
        self._log = log
        self._handle = None
        self.lines: list = []

    # ---------------------------------------------------------------- AlignRig
    def log(self, text):
        self.lines.append(text)
        if self._log is not None:
            self.bridge.post(lambda t=text: self._log(t))

    def check(self):
        if self.cancelled.is_set():
            raise AlignCancelled("cancelled")

    def cancel(self):
        """(GUI thread) Cancel: the stage stops, the run ends at its next step."""
        self.cancelled.set()
        try:
            self.stage.stop()
        except Exception:  # noqa: BLE001
            pass

    def _read(self, axes):
        self.stage.refresh(axes).result(30)
        v = [self.stage.positions.get(a) for a in axes]
        if any(x is None for x in v):
            raise AlignError(f"the stage's {'/'.join(axes)} is not known")
        return [float(x) for x in v]

    def _move(self, targets: dict):
        from ...microscope import StageBusy

        t0 = time.monotonic()
        while getattr(self.stage, "busy", False):  # a move already in progress (the user's): waited for
            self.check()
            if time.monotonic() - t0 > 600:
                raise AlignError("the stage stayed busy")
            time.sleep(0.1)
        try:
            fut = self.stage.move(targets)
        except StageBusy as e:
            raise AlignError(f"stage busy: {e}") from e
        while True:
            try:
                return fut.result(0.1)
            except concurrent.futures.TimeoutError:
                if self.cancelled.is_set():
                    try:
                        fut.result(30)  # the stop given by cancel(): the move ends
                    except Exception:  # noqa: BLE001
                        pass
                    raise AlignCancelled("cancelled") from None
            except concurrent.futures.CancelledError:
                raise AlignCancelled("cancelled") from None

    def read_xy(self):
        return tuple(self._read(("X", "Y")))

    def move_xy(self, x, y):
        self._move({"X": float(x), "Y": float(y)})

    def read_r(self):
        return self._read(("R",))[0]

    def turn_r(self, r_deg):
        self._move({"R": float(r_deg) % 360.0})

    def _reads_held(self):
        link = getattr(getattr(self.window, "bundle", None), "link", None)
        poller = getattr(link, "_poller", None) if link is not None else None
        return poller.held() if poller is not None else contextlib.nullcontext()

    def _capture(self):
        e = self.engine
        w = float(e.calibration.field_size_um)
        n = min(ALIGN_PIXELS_MAX, max(ALIGN_PIXELS, 256 * math.ceil(w / ALIGN_PIXEL_UM / 256)))
        geo = dict(nx=n, ny=n, center_um=(0.0, 0.0), rotation_rad=0.0)
        w = min(w, float(e.capture_width(w, **geo)))  # checked on this capture's own waveform
        if w <= 0:
            raise AlignError("no scan fits the deflection range")
        with self._reads_held():  # nothing moves while the image is taken
            f = e.capture(frames=1, width_um=w, narrow=True, **geo)
            frame = None
            t0 = time.monotonic()
            while frame is None:
                try:
                    frame = f.result(0.2)
                except concurrent.futures.TimeoutError:
                    if self.cancelled.is_set():
                        e.stop()
                        raise AlignCancelled("cancelled") from None
                    if time.monotonic() - t0 > 300:
                        raise AlignError("the image was not taken")
            e.stop()
        return frame.image, tuple(frame.config.pixel_size_um), float(frame.config.width_um)

    def find_cup(self, label, click):
        from ...litho.faraday import FaradayCupError, find_cup_centre

        image, pix, w = self._capture()
        try:
            c = find_cup_centre(image, pix)
        except FaradayCupError as e:
            if not click:
                raise CupNotFound(str(e)) from e
            self.log(f"Align Rotation: the Faraday cup{label} was not found automatically ({e}): click its centre "
                     "in the SEM image")
            c = self._pick(f"Align Rotation: the Faraday cup{label} was not found automatically – click the centre "
                           "of its hole", w)
        d = self.m @ np.asarray(c, float)
        return float(d[0]), float(d[1])

    def _pick(self, prompt, width):
        win = self.window

        def ask(fut):
            busy = win.busy
            if busy is not None:
                busy.hide()  # (modal) out of the way of the click

            def answered(xy):
                if busy is not None and not busy.is_done:
                    busy.show()
                if not fut.done():
                    fut.set_result(xy)

            win.request_pick(prompt, answered, targets=[(0.0, 0.0)], centre=True, width_um=width)

        xy = self.bridge.call(ask, self.cancelled, on_cancel=win.cancel_pick)
        if xy is None:
            raise AlignCancelled("Faraday cup centre not clicked")
        return float(xy[0]), float(xy[1])

    def read_current(self):
        mon = self.monitor()
        if mon is None:
            return None
        from ..beam_current import read_current_at

        if self._handle is None:
            self._handle = self.engine.handle.manager.get_handle("align rotation")
        return read_current_at(self.engine, self._handle, mon, 0.0, 0.0, CURRENT_SETTLE_S, CURRENT_SAMPLES)


class AlignRotationRun:
    """One Align Rotation on a worker thread: ``future`` resolves with the result dict, or raises
    (:class:`AlignCancelled`, :class:`AlignError`, …).  *done(result | exception)* runs on the GUI thread.
    *prepare(rig)*: called first, on the worker (Exchange In)."""

    def __init__(self, rig: AlignRig, cup, centre, r_direction: int, done=None, prepare=None):
        self.rig = rig
        self.future: concurrent.futures.Future = concurrent.futures.Future()
        self._done = done

        def work():
            try:
                if prepare is not None:
                    prepare(rig)
                out = align_rotation(rig, cup, centre, r_direction)
            except BaseException as e:  # noqa: BLE001 - handed to the GUI
                self.future.set_exception(e)
                res = e
            else:
                self.future.set_result(out)
                res = out
            if self._done is not None:
                rig.bridge.post(lambda: self._done(res))

        self.thread = threading.Thread(target=work, name="sem-align-rotation", daemon=True)
        self.thread.start()
