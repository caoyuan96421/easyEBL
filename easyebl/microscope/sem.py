"""SEM (column) HAL module: magnification, beam, focus, stigmation, detector settings.

:class:`SEMControl` implements :class:`~easyebl.microscope.control.MicroscopeControl`
on top of a :class:`~easyebl.microscope.link.MicroscopeLink`:

* **readbacks** are cached (``state``) and returned at once; they are refreshed
  when the module starts, after every setting and on demand (:meth:`SEMControl.refresh`,
  *Read All*).  Only what is changed on the SEM's own panel during work is read in the
  background (:data:`POLLED`, the link's :class:`~easyebl.microscope.poll.Poller`): MAG and
  the coarse / fine focus (the WD) every round, HV every second round;
* **settings** are queued at the highest priority (``SEM_SET``) and return a
  Future.  Repeated settings of the same quantity *coalesce*: ten mouse-wheel
  steps while one ``MAG`` transaction is on the wire become one more
  transaction with the final value, not ten.

Raw numbers (``BEAM C 0–99``, ``FOCUS``, ``STG``, ``CONT``/``BRT``, ``EMI``)
are control settings, not physical units – the S-3000 protocol reports no
calibrated probe current.
"""
from __future__ import annotations

import concurrent.futures
import re
import threading
import time
from typing import Callable

from .control import MicroscopeControl, NotAvailable
from .link import READ, SEM_SET, MicroscopeLink
from .s3000 import commands as C
from .s3000.errors import CommandFailed
from .s3000.focus_wd import WD_RANGE_MM, focus_for_wd, focus_kv, kv_from_wd_readback, wd_from_focus

__all__ = ["SEMControl", "STATUS_ITEMS", "ALL_ITEMS", "POLLED", "ON_DEMAND_ITEMS", "MAGNIFICATIONS", "SCAN_MODES",
           "PRESET_KEYS", "vacuum_text", "pressure_text"]

#: read on start and by "Refresh"
ALL_ITEMS = ("HV", "MAG", "EMI", "BEAM C", "BEAM F", "FOCUS C", "FOCUS F", "STG X", "STG Y",
             "CONT", "BRT", "RUN", "INPUTS AF", "SCAN", "ROTATION")
#: the readbacks that matter most to imaging / EDS
STATUS_ITEMS = ("MAG", "HV", "FOCUS C", "FOCUS F")
#: the background reads (easyebl.microscope.poll): item -> (place in the round, every n rounds).
#: The working distance is not read from the SEM – it is computed from the coarse and fine focus and the
#: accelerating voltage (s3000.focus_wd), with µm resolution
POLLED = {"MAG": (0, 1), "FOCUS C": (1, 1), "FOCUS F": (2, 1), "HV": (3, 2)}
#: what Read All reads: everything but the focus (polled all the time)
ON_DEMAND_ITEMS = tuple(i for i in ALL_ITEMS if i not in ("FOCUS C", "FOCUS F"))

MAGNIFICATIONS: tuple[int, ...] = C.ALLOWED_MAGNIFICATIONS
SCAN_MODES = C.SCAN_MODES  # {"F": "TV scan 1", …}

# readback item -> state key
_KEYS = {"HV": "hv_kv", "MAG": "mag", "EMI": "emission", "BEAM C": "beam_coarse",
         "BEAM F": "beam_fine", "FOCUS C": "focus_coarse", "FOCUS F": "focus_fine", "STG X": "stig_x",
         "STG Y": "stig_y", "CONT": "contrast", "BRT": "brightness", "RUN": "running", "INPUTS AF": "detector",
         "SCAN": "scan", "ROTATION": "rotation", "VAC": "vacuum", "VACD": "pressure"}
_LIMITS = {"focus_coarse": (0, 16383), "focus_fine": (0, 4095), "stig_x": (0, 4095), "stig_y": (0, 4095),
           "beam_coarse": (0, 99), "beam_fine": (0, 99), "contrast": (0, 4095), "brightness": (0, 4095)}
#: what a beam preset holds (state key -> readback item), in the order a recall sends them
PRESET_KEYS = {"beam_coarse": "BEAM C", "beam_fine": "BEAM F", "stig_x": "STG X", "stig_y": "STG Y",
               "contrast": "CONT", "brightness": "BRT"}


def vacuum_text(data: str | None) -> str:
    """The SEM's ``R VAC`` answer – the vacuum mode – in words."""
    d = (data or "").strip()
    return {"": "–", "HIGH": "High vacuum", "LOW": "Low vacuum"}.get(d.upper(), d)


def pressure_text(data: str | None) -> str:
    """The SEM's ``R VACD`` answer – the chamber pressure – with its unit: ``10`` → "10 Pa", ``<1Pa`` (below
    the gauge's range) → "< 1 Pa", ``>270Pa`` (above it) → "> 270 Pa"."""
    d = (data or "").strip()
    m = re.fullmatch(r"([<>]?)\s*(\d+(?:\.\d+)?)\s*(?:Pa)?", d, re.IGNORECASE)
    return (d or "–") if m is None else f"{m[1]} {m[2]} Pa".strip()


def _parse(item: str, data: str) -> dict:
    """Readback data string -> {state key: value} (raw strings stay where the format is unknown)."""
    d = data.strip()
    if item == "HV":
        if d.upper() == "OFF":
            return {"hv_on": False, "hv_kv": None}
        try:
            return {"hv_on": True, "hv_kv": float(d), "hv_setpoint_kv": float(d)}
        except ValueError:
            return {"hv_on": None, "hv_kv": None}
    if item == "MAG":
        return {"mag": C.MAG_VALUES.get(d.lower())}
    if item in ("VAC", "VACD"):
        return {_KEYS[item]: d}
    if item == "RUN":
        return {"running": d.upper() == "ON"}
    if item == "SCAN":
        return {"scan": d.upper()}
    if item == "ROTATION":  # the raster rotation: OFF, or the angle (whole degrees) while on
        if d.upper() == "OFF":
            return {"rotation": 0}
        try:
            return {"rotation": int(d) % 360}
        except ValueError:
            return {"rotation": None}
    if item == "INPUTS AF":
        inv = {v: k for k, v in C.SIGNAL_TOKENS.items()}
        return {"detector": inv.get(d.upper(), d)}
    try:
        return {_KEYS[item]: int(d)}
    except ValueError:
        return {_KEYS[item]: d}


class SEMControl(MicroscopeControl):
    """The S-3000 column through the shared link (see module docstring)."""

    def __init__(self, link: MicroscopeLink, polling: bool = True, focus_step: int = 8,
                 coarse_focus_step: int = 64, stig_step: int = 16, refresh_on_start: bool = True):
        self.link = link
        link.sem = self
        self.name = f"Hitachi S-3000 ({link.port})"
        self.focus_step, self.coarse_focus_step, self.stig_step = int(focus_step), int(coarse_focus_step), int(stig_step)
        self.state: dict = {"hv_on": None, "hv_kv": None, "hv_setpoint_kv": None, "mag": None, "wd_mm": None}
        self.t_read: dict = {}  # state key -> time of the last readback
        self._lock = threading.RLock()
        self._targets: dict = {}
        self._jobs: dict = {}
        self._listeners: list[Callable[[dict], None]] = []
        self._polling = bool(polling)
        for item, (order, every) in POLLED.items():
            link.poller.add(f"SEM {item}", lambda s, i=item: self._read_items(s, (i,)), owner=self,
                            key=("sem-read", (item,)), what=f"SEM read {item}", enabled=lambda: self._polling,
                            order=order, every=every, cost_s=0.3)
        #: the chamber pressure is read in the background about every 5 s (the status bar's Vacuum light),
        #: the vacuum mode too while it is shown (*watch_vacuum*: the Advanced window); why the SEM does not
        #: report one (then not asked again in the background): {"VACD" / "VAC": text}
        self.watch_vacuum = False
        self.vacuum_errors: dict[str, str] = {}
        self._vacuum_answered: set = set()
        for item, watched in (("VACD", lambda: True), ("VAC", lambda: self.watch_vacuum)):
            link.poller.add(f"SEM {item}", lambda s, i=item: self._read_vacuum(s, (i,)), owner=self,
                            key=("sem-read", (item,)), what=f"SEM read {item}",
                            enabled=lambda i=item, w=watched: self._polling and w() and i not in self.vacuum_errors,
                            order=4, every=4, cost_s=0.3)
        if refresh_on_start:
            self.refresh()

    # ------------------------------------------------------------------ MicroscopeControl
    @property
    def connected(self) -> bool:
        return self.link.connected

    def add_listener(self, fn) -> None:
        if fn not in self._listeners:
            self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def snapshot(self) -> dict:
        with self._lock:
            return {k: v for k, v in self.state.items() if v is not None}

    def magnification(self) -> float | None:
        return self.state.get("mag")

    def working_distance_mm(self) -> float | None:
        """Working distance (mm) computed from the focus values at the accelerating voltage (≈µm
        resolution, see :mod:`~easyebl.microscope.s3000.focus_wd`); the SEM's own readback has whole mm."""
        return self.state.get("wd_mm")

    def focus_kv(self) -> float:
        """The accelerating voltage (kV) the focus and the WD belong to: HV's, or its setpoint while it
        is off (30 kV when not known)."""
        return focus_kv(self)

    def accelerating_voltage_kv(self) -> float | None:
        return self.state.get("hv_kv") if self.state.get("hv_on") else None

    @property
    def hv_setpoint_kv(self) -> float | None:
        return self.state.get("hv_setpoint_kv")

    # ------------------------------------------------------------------ cache
    def _update(self, changes: dict) -> None:
        now = time.time()
        with self._lock:
            if {"focus_coarse", "focus_fine", "hv_kv", "hv_setpoint_kv"} & changes.keys():
                new = {**self.state, **changes}
                c, f = new.get("focus_coarse"), new.get("focus_fine")
                if isinstance(c, int) and isinstance(f, int):
                    kv = new.get("hv_setpoint_kv") or new.get("hv_kv")  # (None: taken as 30 kV)
                    changes = dict(changes, wd_mm=round(wd_from_focus(c, f, kv), 4))
            diff = {k: v for k, v in changes.items() if self.state.get(k, object()) != v}
            self.state.update(changes)
            for k in changes:
                self.t_read[k] = now
        if diff:
            for fn in list(self._listeners):
                try:
                    fn(dict(diff))
                except Exception:  # noqa: BLE001 - a listener must not break the link
                    pass
            self.link.events.emit("sem", "", changes=diff)

    def _read_items(self, session, items) -> dict:
        out = {}
        for item in items:
            out.update(_parse(item, session.sem.read(item)))
        if "HV" in items:
            kv = out.get("hv_setpoint_kv")
            known = self.state.get("hv_setpoint_kv")
            if (kv is not None and kv != known) or (kv is None and known is None and out.get("hv_on") is False):
                # another voltage: the SEM has set its focus anew for it – read together, so that the WD
                # never mixes the focus of one voltage with another
                for item in ("FOCUS C", "FOCUS F"):
                    if item not in items:
                        out.update(_parse(item, session.sem.read(item)))
            if kv is None and known is None and out.get("hv_on") is False:
                self._setpoint_from_wd(session, out)
        self._update(out)
        return out

    def _read_vacuum(self, session, items=("VACD", "VAC")) -> dict:
        """``R VACD`` (the chamber pressure) and ``R VAC`` (the vacuum mode), by themselves: an SEM that
        refuses one (the manual: low-vacuum models only) keeps every other read working –
        :attr:`vacuum_errors` says why."""
        out = {}
        for item in items:
            try:
                out.update(_parse(item, session.sem.read(item)))
                self._vacuum_answered.add(item)
                self.vacuum_errors.pop(item, None)
            except CommandFailed as e:
                self.vacuum_errors[item] = f"not reported by this SEM ({e.reply.result}: {e.reply.result_meaning})"
                out[_KEYS[item]] = None
            except Exception as e:  # no answer: the link is lost
                if item not in self._vacuum_answered:  # never answered: do not lose it again for this read
                    self.vacuum_errors[item] = f"no answer – Read All asks again ({e})"
                raise
        self._update(out)
        return out

    @property
    def vacuum_good(self) -> bool | None:
        """The chamber is pumped for high vacuum: its pressure is below the gauge's range (``<1Pa``).  None:
        not known (not connected, not read yet, or not reported)."""
        p = self.state.get("pressure")
        return p.startswith("<") if p and self.connected else None

    def read_vacuum(self) -> concurrent.futures.Future:
        """Read the chamber pressure and the vacuum mode now (also after the SEM refused it before)."""
        return self.link.submit(self._read_vacuum, READ, "SEM read VAC", key=("sem-read", ("VAC", "now")))

    def _setpoint_from_wd(self, session, out: dict) -> None:
        """HV is off and its setpoint was never seen (``R HV`` says only OFF), but the focus depends on
        it: take the voltage that gives the SEM's own ``WD`` readback."""
        c, f = out.get("focus_coarse"), out.get("focus_fine")
        if not (isinstance(c, int) and isinstance(f, int)):
            return
        try:
            kv = kv_from_wd_readback(c, f, float(session.sem.read("WD")))
        except (C.ValidationError, ValueError):
            return
        if kv is not None:
            out["hv_setpoint_kv"] = kv

    def refresh(self, items=ALL_ITEMS, priority: int = READ) -> concurrent.futures.Future:
        """Read *items* (default: everything shown in the GUI)."""
        items = tuple(items)
        return self.link.submit(lambda s: self._read_items(s, items), priority, "SEM read " + ", ".join(items),
                                key=("sem-read", items))

    # ------------------------------------------------------------------ background read
    @property
    def polling(self) -> bool:
        return self._polling

    def set_polling(self, on: bool) -> None:
        """Background read of the SEM settings (see :mod:`~easyebl.microscope.poll`) on / off."""
        self._polling = bool(on)

    def hold_polling(self):
        """Context manager: no background reads (SEM or stage) while it is held, so a sequence of
        settings never waits behind one (e.g. auto focus: ≈ 0.25 s saved per step)."""
        return self.link.poller.held()

    def reconnected(self) -> None:
        """The SEM link was reconnected: read every setting again (nothing is resent)."""
        self.refresh()

    def close(self) -> None:
        self.link.poller.remove(self)

    # ------------------------------------------------------------------ coalesced settings
    def _set_latest(self, name: str, value, send: Callable, what: str) -> concurrent.futures.Future:
        """Queue *send(session, value)*; a newer value for *name* replaces one not yet sent."""
        with self._lock:
            self._targets[name] = value
            fut = self._jobs.get(name)
            if fut is not None and not fut.done():
                return fut

            def job(session):
                result = None
                while True:
                    with self._lock:
                        if name not in self._targets:
                            self._jobs.pop(name, None)
                            return result
                        v = self._targets.pop(name)
                    try:
                        result = send(session, v)
                    except BaseException:
                        with self._lock:
                            self._jobs.pop(name, None)
                            self._targets.pop(name, None)
                        raise

            fut = self.link.submit(job, SEM_SET, what)
            self._jobs[name] = fut
            return fut

    def pending(self, name: str) -> bool:
        """A setting of *name* ("hv", "mag", …) queued and not yet confirmed by the SEM."""
        with self._lock:
            fut = self._jobs.get(name)
            return name in self._targets or (fut is not None and not fut.done())

    def _target(self, name: str, state_key: str):
        with self._lock:
            return self._targets.get(name, self.state.get(state_key))

    def _command(self, text_fn, what: str) -> concurrent.futures.Future:
        return self.link.submit(lambda s: s.sem.command(text_fn()), SEM_SET, what)

    # magnification ------------------------------------------------------
    def set_magnification(self, mag) -> concurrent.futures.Future:
        m = C.parse_magnification(mag)  # refused before sending if not in the list

        def send(session, v):
            rb = session.sem.set_magnification(v)  # returns the R MAG readback (the SEM may limit it)
            self._update(_parse("MAG", rb))
            return self.state.get("mag")

        return self._set_latest("mag", m, send, "MAG (latest)")

    def step_magnification(self, steps: int) -> concurrent.futures.Future:
        cur = self._target("mag", "mag")
        if cur is None:
            raise NotAvailable("magnification (not read yet)")
        lst = MAGNIFICATIONS
        i = min(range(len(lst)), key=lambda k: abs(lst[k] - cur))
        return self.set_magnification(lst[max(0, min(len(lst) - 1, i + int(steps)))])

    # HV --------------------------------------------------------------------
    def set_hv(self, kv) -> concurrent.futures.Future:
        """Accelerating-voltage setpoint (0.30–9.99 kV in 0.01 kV, 10.0–30.0 kV in 0.1 kV steps).
        Does not switch HV on."""
        text = C.hv_setting(kv)

        def send(session, v):
            kv_ = float(v.split()[1])
            ch = self._send_hv(session, v, kv_)
            if self.state.get("hv_on"):
                ch["hv_kv"] = kv_
            self._update(ch)

        return self._set_latest("hv", text, send, text)

    @staticmethod
    def _send_hv(session, text: str, kv: float) -> dict:
        """Send the voltage setpoint and read the focus the SEM has set for it (the same WD)."""
        session.sem.command(text)
        ch = {"hv_setpoint_kv": kv}
        for item in ("FOCUS C", "FOCUS F"):
            ch.update(_parse(item, session.sem.read(item)))
        return ch

    #: the accelerating voltage HV ON starts at (when HV was off)
    DEFAULT_HV_KV = 30.0

    def hv_on(self, kv: float | None = DEFAULT_HV_KV) -> concurrent.futures.Future:
        """Switch HV on; from off, the setpoint is first set to *kv* (30 kV; None: keep the SEM's)."""
        def job(session):
            if kv is not None and not self.state.get("hv_on"):
                text = C.hv_setting(kv)
                self._update(self._send_hv(session, text, float(text.split()[1])))
            session.sem.hv_on()
            return self._read_items(session, ("HV", "EMI"))

        return self.link.submit(job, SEM_SET, "HV ON")

    def hv_off(self) -> concurrent.futures.Future:
        def job(session):
            session.sem.hv_off()
            return self._read_items(session, ("HV", "EMI"))

        return self.link.submit(job, SEM_SET, "HV OFF")

    # beam current, focus, stigmator, contrast ------------------------------------
    #: settings confirmed by a readback after the write (item read back)
    VERIFIED = {"focus_coarse": "FOCUS C", "focus_fine": "FOCUS F"}

    def _set_int(self, state_key: str, value: int, text_fn, what: str) -> concurrent.futures.Future:
        """Queue a raw integer setting.  Focus values are read back (one ``R FOCUS`` after the
        write, ≈ 0.25 s on the S-3000) and written once more if the SEM reports something else;
        the future resolves to the value read back."""
        lo, hi = _LIMITS[state_key]
        v = int(round(value))
        if not lo <= v <= hi:
            raise ValueError(f"{what} must be {lo}…{hi}")
        text = text_fn(v)  # validated by the command builder too
        item = self.VERIFIED.get(state_key)

        def send(session, t):
            n = int(t.rsplit(" ", 1)[1])
            if item is None:
                session.sem.command(t)
                self._update({state_key: n})
                return n
            got = None
            for _ in range(2):
                session.sem.command(t)
                got = _parse(item, session.sem.read(item)).get(state_key)
                if state_key == "focus_coarse" and got is not None and n < got <= focus_for_wd(60.0, self.focus_kv())[0]:
                    n = got  # the SEM holds the coarse focus at its lowest value, beyond WD 60
                if got == n:
                    break
            self._update({state_key: got if got is not None else n})
            if got is not None and got != n:
                raise RuntimeError(f"{item}: set {n}, the SEM reads back {got}")
            return got if got is not None else n

        return self._set_latest(state_key, text, send, text)

    def set_beam(self, stage: str, n: int) -> concurrent.futures.Future:
        """Beam current setting 1, coarse ("C") or fine ("F"), 0–99 (raw)."""
        key = "beam_coarse" if stage.upper() == "C" else "beam_fine"
        return self._set_int(key, n, lambda v: C.beam(1, stage, v), f"BEAM {stage}")

    def set_focus(self, stage: str, n: int) -> concurrent.futures.Future:
        key = "focus_coarse" if stage.upper() == "C" else "focus_fine"
        return self._set_int(key, n, lambda v: C.focus(stage, v), f"FOCUS {stage}")

    def focus(self, delta: float, coarse: bool = False) -> concurrent.futures.Future:
        stage, key = ("C", "focus_coarse") if coarse else ("F", "focus_fine")
        cur = self._target_int(key)
        lo, hi = _LIMITS[key]
        step = self.coarse_focus_step if coarse else self.focus_step
        return self.set_focus(stage, max(lo, min(hi, cur + int(round(delta * step)))))

    def _target_int(self, key: str) -> int:
        with self._lock:
            t = self._targets.get(key)
            cur = int(t.rsplit(" ", 1)[1]) if isinstance(t, str) else self.state.get(key)
        if cur is None or not isinstance(cur, int):
            raise NotAvailable(f"{key.replace('_', ' ')} (not read yet)")
        return cur

    #: writes of the same stigmator value after a wrong readback (see :meth:`set_stigmator`)
    STIG_RETRIES = 2

    def set_stigmator(self, axis: str, n: int) -> concurrent.futures.Future:
        """Stigmator X / Y, 0–4095 (raw; the SEM moves in steps of 16).

        The S-3000 misapplies a single write that changes the value by one step (±16): within
        ~0.3 s it moves to ±240 instead – the step lands on the coarse part (×256) and the fine
        part moves the other way – and stays there.  The same value written twice holds (seen
        stable for 3 s), so every value is written twice, read back, and written again if the SEM
        reports something else (values off the 16-step grid are rounded by the SEM: a readback
        within one step is accepted).  A change of more than one step from the value last read is
        applied correctly by a single write (measured 2026-11-25), so it is written once – one
        transaction (≈ 0.25 s) saved; the future resolves to the value read back."""
        axis = axis.upper()
        key = "stig_x" if axis == "X" else "stig_y"
        item = f"STG {axis}"
        lo, hi = _LIMITS[key]
        v = int(round(n))
        if not lo <= v <= hi:
            raise ValueError(f"{item} must be {lo}…{hi}")
        text = C.stigmator(axis, v)

        def send(session, t):
            want = int(t.rsplit(" ", 1)[1])
            for k in range(1 + self.STIG_RETRIES):
                cur = self.state.get(key)
                session.sem.command(t)
                if k > 0 or not isinstance(cur, int) or abs(want - cur) <= 16:
                    session.sem.command(t)  # a single one-step write drifts by ±240 (see above)
                got = _parse(item, session.sem.read(item)).get(key)
                if got is not None:
                    self._update({key: got})
                if got is None or abs(got - want) < 16:  # the SEM's stigmator step
                    break
            self._update({key: got if got is not None else want})
            return got if got is not None else want

        return self._set_latest(key, text, send, text)

    def stigmate(self, dx: float, dy: float) -> concurrent.futures.Future:
        fut = None
        for axis, d in (("X", dx), ("Y", dy)):
            if d:
                key = "stig_x" if axis == "X" else "stig_y"
                lo, hi = _LIMITS[key]
                fut = self.set_stigmator(axis, max(lo, min(hi, self._target_int(key) + int(round(d * self.stig_step)))))
        if fut is None:
            raise ValueError("no stigmator change")
        return fut

    def set_contrast(self, n: int) -> concurrent.futures.Future:
        return self._set_int("contrast", n, C.contrast, "CONT")

    def set_brightness(self, n: int) -> concurrent.futures.Future:
        return self._set_int("brightness", n, C.brightness, "BRT")

    # beam presets --------------------------------------------------------------
    @staticmethod
    def preset_limits(key: str) -> tuple[int, int]:
        return _LIMITS[key]

    def read_preset(self) -> concurrent.futures.Future:
        """Read the preset settings (beam 1, stigmator, contrast / brightness) fresh from the SEM.
        Resolves to ``{state key: value}`` (keys of :data:`PRESET_KEYS`)."""
        items = tuple(PRESET_KEYS.values())

        def job(session):
            got = self._read_items(session, items)
            missing = [k for k in PRESET_KEYS if not isinstance(got.get(k), int)]
            if missing:
                raise ValueError("unreadable: " + ", ".join(missing))
            return {k: got[k] for k in PRESET_KEYS}

        return self.link.submit(job, READ, "SEM read preset")

    def apply_preset(self, values: dict) -> concurrent.futures.Future:
        """Send a beam preset: BEAM C/F, STG X/Y, CONT, BRT.  Every value is checked before
        anything is sent; the future resolves once all six settings have gone out."""
        vals = {}
        for k in PRESET_KEYS:
            lo, hi = _LIMITS[k]
            v = values.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= round(v) <= hi:
                raise ValueError(f"preset {k.replace('_', ' ')} must be {lo}…{hi} (got {v!r})")
            vals[k] = int(round(v))
        futs = [self.set_beam("C", vals["beam_coarse"]), self.set_beam("F", vals["beam_fine"]),
                self.set_stigmator("X", vals["stig_x"]), self.set_stigmator("Y", vals["stig_y"]),
                self.set_contrast(vals["contrast"]), self.set_brightness(vals["brightness"])]

        def barrier(_session):  # queued after the six settings (same priority, FIFO): they are done
            for f in futs:
                if not f.cancelled() and f.exception(timeout=0) is not None:
                    raise f.exception()
            return vals

        return self.link.submit(barrier, SEM_SET, "beam preset")

    def set_working_distance(self, mm: float) -> concurrent.futures.Future:
        """Set the working distance (mm, any value in 4–60) through the focus: ``FOCUS C`` and
        ``FOCUS F`` from the focus table (s3000.focus_wd) at the accelerating voltage in force when it
        is sent, not the SEM's whole-mm ``WD n``; both are read back, so :meth:`working_distance_mm`
        follows."""
        mm = float(mm)
        lo, hi = 4.0, float(WD_RANGE_MM[1])  # the focus table's range
        if not lo <= mm <= hi:
            raise ValueError(f"working distance must be {lo:g}–{hi:g} mm (got {mm:g})")
        c, f = focus_for_wd(mm, self.focus_kv())
        with self._lock:  # a pending coarse / fine request is replaced by this WD
            self._targets["focus_coarse"] = C.focus("C", c)
            self._targets["focus_fine"] = C.focus("F", f)

        def send(session, value):
            mm_, texts = value
            with self._lock:  # ours are done with this WD (a later focus step starts from what is read back)
                for key, text in texts.items():
                    if self._targets.get(key) == text:
                        del self._targets[key]
            cc, ff = focus_for_wd(mm_, self.focus_kv())  # (an HV setting queued before it has been sent)
            session.sem.command(C.focus("C", cc))
            session.sem.command(C.focus("F", ff))
            self._update({"focus_coarse": cc, "focus_fine": ff})
            self._read_items(session, ("FOCUS C", "FOCUS F"))

        return self._set_latest("wd", (mm, {"focus_coarse": C.focus("C", c), "focus_fine": C.focus("F", f)}), send,
                                f"WD {mm:.3f} mm (FOCUS C {c}, F {f})")

    # scan, detector -----------------------------------------------------------------
    def set_rotation(self, degrees: int) -> concurrent.futures.Future:
        """The raster (scan) rotation, whole degrees 0–359 – it turns the external X / Y scan too; 0:
        ``ROTATION OFF``, else the angle and ``ROTATION ON``.  The newest value wins."""
        v = int(round(float(degrees))) % 360

        def send(session, n):
            if n == 0:
                session.sem.command(C.rotation_enabled(False))
            else:
                session.sem.command(C.rotation(n))
                session.sem.command(C.rotation_enabled(True))
            self._update({"rotation": n})
            return n

        return self._set_latest("rotation", v, send, f"ROTATION {v or 'OFF'}")

    def set_scan(self, mode: str) -> concurrent.futures.Future:
        text = C.scan(mode)

        def job(session):
            session.sem.command(text)
            self._update({"scan": mode})

        return self.link.submit(job, SEM_SET, text)

    def set_running(self, on: bool) -> concurrent.futures.Future:
        """``RUN ON`` / ``RUN OFF`` (freeze the SEM's own display; does not blank the beam)."""
        def job(session):
            session.sem.run() if on else session.sem.freeze()
            self._update({"running": bool(on)})

        return self.link.submit(job, SEM_SET, "RUN ON" if on else "RUN OFF")

    def set_detector(self, signal: str) -> concurrent.futures.Future:
        text = C.inputs("AF", signal)

        def job(session):
            session.sem.command(text)
            self._update(_parse("INPUTS AF", text.split()[-1]))

        return self.link.submit(job, SEM_SET, text)

    # automatic routines (long: they hold the port until the SEM answers) ---------
    def _auto(self, what: str, fn, reread=()) -> concurrent.futures.Future:
        def job(session):
            fn(session.sem)
            return self._read_items(session, reread) if reread else None

        return self.link.submit(job, SEM_SET, what)

    def auto_focus(self, coarse: bool = False) -> concurrent.futures.Future:
        return self._auto("AFC " + ("C" if coarse else "F"), lambda c: c.afc("C" if coarse else "F"),
                          ("FOCUS C", "FOCUS F"))

    def auto_stigma(self) -> concurrent.futures.Future:
        return self._auto("ASF ON", lambda c: c.asf(), ("STG X", "STG Y"))

    def auto_brightness_contrast(self) -> concurrent.futures.Future:
        return self._auto("ABC ON", lambda c: c.abc(), ("CONT", "BRT"))

    def alignment(self, kind: str) -> concurrent.futures.Future:
        if kind.lower() in ("gun", "beam"):
            return self._auto("AGA ON", lambda c: c.aga())  # automatic gun alignment
        raise NotAvailable(f"{kind} alignment")
