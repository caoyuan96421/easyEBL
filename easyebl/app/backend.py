"""The easyEBL backend: every hardware connection, opened once per process (no Qt).

* the scan DAQ (:class:`~easyebl.hal.DAQManager`) and the SEM imaging engine on it;
* the EDS pulse processor and :class:`~easyebl.eds.EDSController` (same DAQ);
* the microscope's serial port (:class:`~easyebl.microscope.bundle.MicroscopeBundle`),
  with the imaging / EDS field following the SEM magnification.

The subsystem windows only borrow these objects: closing a window never
closes hardware, and the backend keeps running until :meth:`SystemBackend.close`.
A component that cannot be opened (DP5 unplugged, port in use …) is reported
by :meth:`SystemBackend.status`; the others work without it.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import threading

from .config import SystemConfig

__all__ = ["SystemBackend", "ComponentStatus", "COMPONENTS", "couple_sim_stage", "SIM_STAGE_TO_BEAM"]

#: the simulators' hidden stage → beam map (what a field calibration should find): stage X against
#: the image's x as on the S-3000, the beam axes turned 0.35° against the stage and the global field
#: calibration 0.6 % off
SIM_STAGE_TO_BEAM = ((-1.006 * 0.99998134, -1.006 * 0.00610863), (-1.006 * 0.00610863, 1.006 * 0.99998134))


def sim_vibration() -> tuple:
    """The simulated SEM's vibration, to try SEM → Tool → Analyze vibration pattern: ``EASYEBL_SIM_VIBRATION``,
    e.g. ``60:0.05, 23:0.02`` (Hz:µm zero to peak); default none."""
    out = []
    for part in os.environ.get("EASYEBL_SIM_VIBRATION", "").split(","):
        f, _, a = part.partition(":")
        try:
            out.append((float(f), float(a)))
        except ValueError:
            continue
    return tuple(out)


def couple_sim_stage(sim_backend, stage, stage_to_beam=SIM_STAGE_TO_BEAM, period_um: float = 120.0) -> None:
    """Make the simulated SEM image follow the simulated stage: moving the stage by ``d`` moves the
    sample by ``−B·d`` in the field (relative to where the stage was first read; the demo sample
    repeats every *period_um*, so there is always something to see)."""
    import numpy as np

    b = np.asarray(stage_to_beam, float)
    ref: dict = {}

    def offset():
        x, y = stage.positions.get("X"), stage.positions.get("Y")
        if x is None or y is None:
            return (0.0, 0.0)
        if not ref:
            ref["s"] = np.array([x, y], float)
        o = b @ (np.array([x, y], float) - ref["s"])
        return (float(o[0]), float(o[1]))

    sim_backend.params.stage_offset = offset
    sim_backend.params.sample_period_um = float(period_um)


#: component key -> display name
COMPONENTS = {"daq": "Scan DAQ", "eds": "EDS pulse processor", "microscope": "SEM", "stage": "Stage",
              "picoammeter": "Picoammeter"}


@dataclass(frozen=True)
class ComponentStatus:
    #: "ok" (hardware connected), "sim" (simulator running), "waiting" (not there yet / reconnecting),
    #: "warn" (connected, needs attention), "error" (could not be opened), "off" (not configured)
    state: str
    text: str

    @property
    def usable(self) -> bool:
        return self.state in ("ok", "sim", "waiting", "warn")


class SystemBackend:
    def __init__(self, config: SystemConfig, eds_settings_path: str | None = None, microscope_settings=None,
                 microscope_delay_s: float = 0.25):
        self.config = config
        self._eds_settings_path = eds_settings_path
        self._mic_settings = microscope_settings
        self._mic_delay = microscope_delay_s
        self.manager = self.engine = None
        self.mca = self.eds = self.eds_settings = None
        self.microscope = None  # MicroscopeBundle (a stub bundle when not configured)
        #: the global beam current (:class:`~easyebl.hal.picoammeter.BeamCurrentMonitor`), None: not used
        self.beam_current = None
        self.errors: dict[str, str] = {}
        self.started = False
        self._lock = threading.RLock()
        self._auto_stop = threading.Event()
        self._auto_thread: threading.Thread | None = None
        self._auto_busy: set = set()  # devices with an automatic reconnect in progress

    # ------------------------------------------------------------------ start / stop
    def start(self, progress=None) -> "SystemBackend":
        """Open everything the configuration names; failures are recorded per component.
        *progress*: called with a line of text before each component (and after a failure) – the
        splash screen shows it."""
        with self._lock:
            if self.started:
                return self
            self.started = True
            for key, name, text, fn in self.start_steps():
                if text and progress is not None:
                    progress(text)
                fn()
                if key in self.errors and progress is not None:
                    progress(f"{name}: failed – {self.errors[key]}")
            self._auto_stop.clear()
            self._auto_thread = threading.Thread(target=self._auto_reconnect, name="easyebl-auto-reconnect",
                                                 daemon=True)
            self._auto_thread.start()
            return self

    #: a device that is not connected is tried again this often (s) – the DAQ and the picoammeter
    #: retry by themselves (their own threads)
    AUTO_RECONNECT_S = 3.0

    def _auto_down(self) -> list[str]:
        """The devices this loop reconnects that are not connected now (SEM, stage, EDS)."""
        out = []
        b = self.microscope
        if b is not None and b.link is not None:
            if b.link.state == "disconnected":
                out.append("microscope")
            if b.link.stage_link is not None and b.link.stage_link.state == "disconnected" \
                    and not (b.stage is not None and b.stage.busy):
                out.append("stage")
        if self.eds is not None and not self.eds.connected and not self.eds.busy:
            out.append("eds")
        return out

    def _auto_reconnect(self) -> None:
        """Every :data:`AUTO_RECONNECT_S`: reconnect what is not connected, quietly (one try each at a
        time; the light and the messages say when it is back)."""
        while not self._auto_stop.wait(self.AUTO_RECONNECT_S):
            for key in self._auto_down():
                if key in self._auto_busy:
                    continue
                try:
                    fut = self.reconnect(key)
                except Exception:  # noqa: BLE001 - refused (busy) or gone: the next round tries again
                    continue
                self._auto_busy.add(key)
                fut.add_done_callback(lambda _f, key=key: self._auto_busy.discard(key))

    def start_steps(self) -> list:
        """[(component key, name, progress text, open function)] in the order :meth:`start` opens
        them (no text: nothing configured to open)."""
        c = self.config
        daq = "simulated" if c.daq.simulated else c.daq.device
        mca = {"dp5": "DP5", "mock": "simulated"}.get(c.eds.mca)
        port = c.microscope.port
        sp = c.microscope.stage_port
        mic = None if port == "none" else ("simulated" if port == "sim" else
                                           port + (f", stage {sp}" if sp and sp.lower() != "none" and sp != port else ""))
        pico = {"keithley486": f"Keithley 486, {c.picoammeter.resource}", "sim": "simulated"}.get(c.picoammeter.kind)
        return [("daq", "DAQ", f"Opening the DAQ ({daq})…", self._open_daq),
                ("eds", "EDS", f"Opening the EDS ({mca})…" if mca else "", self._open_eds),
                ("microscope", "Microscope", f"Connecting to the microscope ({mic})…" if mic else "",
                 self._open_microscope),
                ("picoammeter", "Picoammeter", f"Opening the picoammeter ({pico})…" if pico else "",
                 self._open_picoammeter)]

    def _fail(self, key: str, e: BaseException) -> None:
        self.errors[key] = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__

    def _open_daq(self) -> None:
        from ..core.calibration import FieldCalibration
        from ..hal import DAQManager, SimParams, SimulatedBackend, create_backend
        from ..imaging.engine import EngineOptions, ImagingEngine

        c = self.config.daq
        try:
            cfg = self.config.daq_config()  # preset / file with the Wiring tab's channels applied
            # the field itself is set by the global field calibration (FieldScale) once the microscope is open
            cal = FieldCalibration(100.0, cfg.full_scale_v, invert_x=bool(c.invert_x),
                                   invert_y=bool(c.invert_y), swap_xy=bool(c.swap_xy))
            if c.simulated:
                be = SimulatedBackend(cfg, SimParams(field_size_um=100.0, v_full_scale=cfg.full_scale_v,
                                                     realtime=True, noise_sigma=0.05,
                                                     vibration=sim_vibration()))
            else:
                be = create_backend(c.backend, cfg)
            # a missing / unplugged device is not fatal: the HAL connects as soon as it appears
            self.manager = DAQManager(be).open(allow_missing=True)
            rate = c.rate if c.rate else (500e3 if c.simulated else None)  # the simulator is lighter at 500 kS/s
            opts = EngineOptions(rate=rate, latency_s=max(0.005, float(c.latency_ms) / 1e3))
            self.engine = ImagingEngine(self.manager, cal, options=opts)
        except Exception as e:  # noqa: BLE001 - reported in the menu
            self._fail("daq", e)
            if self.manager is not None:
                self.manager.close()
            self.manager = self.engine = None

    def _open_eds(self) -> None:
        kind = self.config.eds.mca
        if kind == "none" or self.manager is None:
            if kind != "none":
                self.errors["eds"] = "needs the scan DAQ"
            return
        from ..eds.controller import EDSController, EDSOptions
        from ..eds.settings import EDSSettings
        from ..hal.mca import create_pulse_processor

        try:
            self.eds_settings = EDSSettings.load(self._eds_settings_path)
            self.mca = create_pulse_processor(kind)  # opened below (and by Reconnect), always the same object
            s = self.eds_settings
            self.eds = EDSController(self.manager, self.mca, self.engine.calibration, s.energy_calibration,
                                     s.beam_kv, s.takeoff_deg,
                                     options=EDSOptions(external_control=self.config.eds.external_control,
                                                        video_channel=self._eds_video()),
                                     owner="eds")
        except Exception as e:  # noqa: BLE001 - the handle could not even be made (settings / config)
            self._fail("eds", e)
            self.mca = self.eds = None
            return
        try:
            self.eds.reconnect()
        except Exception as e:  # noqa: BLE001 - not connected: Reconnect (Hardware menu) any time
            self._fail("eds", e)

    def dp5_to_set_up(self):
        """The connected DP5 that cannot be opened because Windows is not set up for it
        (:class:`~easyebl.hal.dp5.winsetup.DP5Device`), or None."""
        if self.eds is None or self.eds.connected:
            return None
        return getattr(self.mca, "needs_setup", None)

    def _eds_video(self) -> str | None:
        """The SE input of EDS (Wiring tab), if the open DAQ has it."""
        ch = self.config.eds_video_channel
        return ch if ch in self.manager.config.ai_channels else None

    def _open_microscope(self) -> None:
        from ..microscope.bundle import MicroscopeBundle, open_bundle

        m = self.config.microscope
        try:
            self.microscope = open_bundle(m.port, m.baudrate, self._mic_settings, command_delay_s=self._mic_delay,
                                          stage_port=m.stage_port)
        except Exception as e:  # noqa: BLE001
            self._fail("microscope", e)
            self.microscope = MicroscopeBundle(settings=self._mic_settings)
            return
        down = [k for k in (self.microscope.link.links() if self.microscope.link is not None else [])
                if not k.connected]
        if down:  # (the splash screen says so; the links stay, not connected: Reconnect any time)
            self.errors["microscope"] = "; ".join(f"{k.port}: not connected – {k.error}" for k in down)
        targets = [t for t in (self.engine, self.eds) if t is not None]
        sim_be = self.manager.backend if self.manager is not None and self.config.daq.simulated else None
        if targets:  # also without a microscope: then the manual magnification is used
            self.microscope.tie_field(targets, sim_backend=sim_be, persist=not self.config.daq.simulated)
        if sim_be is not None and self.microscope.stage is not None and self.microscope.link.simulated:
            couple_sim_stage(sim_be, self.microscope.stage)
            from ..microscope.sim_optics import couple_sim_optics

            couple_sim_optics(sim_be, self.microscope.link)  # the image blurs with focus / stigmator
        if self.engine is not None and self.microscope.link is not None:
            from ..imaging.autotune import AutoTuner

            # auto focus / stigmation: shared by the SEM window, lithography and scripts
            self.microscope.autotune = AutoTuner(self.engine, self.microscope.sem)

    def _open_picoammeter(self) -> None:
        """The beam current monitor; it connects (with the 486's zero correction) in its thread
        when the instrument is not there yet."""
        from ..hal.picoammeter import BeamCurrentMonitor, create_picoammeter

        p = self.config.picoammeter
        try:
            meter = create_picoammeter(p.kind, p.resource, source=self._sim_beam_current)
        except Exception as e:  # noqa: BLE001
            self._fail("picoammeter", e)
            return
        if meter is not None:
            self.beam_current = BeamCurrentMonitor(meter).start()

    def _sim_beam_current(self) -> float:
        """The simulator's beam current while the beam is not blanked (A)."""
        mgr = self.manager
        if mgr is None or not self.config.daq.simulated:
            return 0.0
        try:
            if mgr.beam_state.blank:
                return 0.0
            return float(mgr.backend.params.beam_current_a)
        except Exception:  # noqa: BLE001
            return 0.0

    def close(self, release_blanker: bool = False) -> None:
        """Stop and disconnect everything (the end of the easyEBL session).  *release_blanker*
        (shutting down): the beam is left on for the SEM – blanker released – instead of blanked."""
        self._auto_stop.set()
        t, self._auto_thread = self._auto_thread, None
        if t is not None and t is not threading.current_thread():
            t.join(5.0)
        with self._lock:
            if self.beam_current is not None:
                self.beam_current.close()
                self.beam_current = None
            if self.microscope is not None:
                self.microscope.close()
            for obj in (self.eds, self.engine, self.mca, self.manager):
                if obj is not None:
                    try:
                        if obj is self.manager and release_blanker:
                            obj.close(release_blanker=True)
                        else:
                            obj.close()
                    except Exception:  # noqa: BLE001 - closing as much as possible
                        pass
            self.manager = self.engine = self.mca = self.eds = None
            self.started = False

    # ------------------------------------------------------------------ reconnect (in place)
    #: the devices Reconnect knows, in the Hardware menu's order
    RECONNECTABLE = ("daq", "eds", "microscope", "stage", "picoammeter")

    def reconnect(self, key: str):
        """Close device *key* and open it again inside the same handle (the windows keep theirs) – any
        time.  Returns a Future (resolving True when connected again) or raises ``RuntimeError`` with
        the reason when it can't (not configured, or busy: a stream / lease on the DAQ, an acquisition
        on the EDS, a stage move)."""
        import concurrent.futures

        def in_thread(fn, name):
            fut: concurrent.futures.Future = concurrent.futures.Future()

            def run():
                try:
                    ok = bool(fn())
                except BaseException as e:  # noqa: BLE001
                    fut.set_exception(e)
                    return
                if ok:
                    self.errors.pop(name, None)  # (the reason it was not connected at start)
                fut.set_result(ok)

            threading.Thread(target=run, name=f"easyebl-reconnect-{name}", daemon=True).start()
            return fut

        if key == "daq":
            if self.manager is None:
                raise RuntimeError(f"the DAQ could not be set up: {self.errors.get('daq', 'not configured')} "
                                   "(Hardware → Configure…)")
            if getattr(self.manager, "busy", False):
                raise RuntimeError(f"the DAQ is busy ({self.manager.busy_reason}): stop it first")
            return in_thread(lambda: self.manager.reopen(timeout=5.0), "daq")
        if key == "eds":
            if self.eds is None:
                raise RuntimeError(f"EDS: {self.errors.get('eds', 'not configured')}")
            if getattr(self.eds, "busy", False):
                raise RuntimeError("an EDS acquisition is running: stop it first")
            return in_thread(lambda: self.eds.reconnect(), "eds")
        if key in ("microscope", "stage"):
            b = self.microscope
            link = None if b is None or b.link is None else (b.link if key == "microscope" else b.link.stage_link)
            if link is None:
                raise RuntimeError(("the SEM" if key == "microscope" else "the stage") + " is not configured "
                                   "(Hardware → Configure…)")
            if key == "stage" and b.stage is not None and b.stage.busy:
                raise RuntimeError("the stage is moving: wait for it (or STOP) first")
            return link.reconnect()
        if key == "picoammeter":
            if self.beam_current is None:
                raise RuntimeError(f"picoammeter: {self.errors.get('picoammeter', 'not configured')}")
            self.beam_current.reconnect()
            fut = concurrent.futures.Future()
            fut.set_result(True)  # (it connects in its own thread; the light follows)
            return fut
        raise KeyError(key)

    # ------------------------------------------------------------------ status
    @property
    def busy(self) -> list[str]:
        """What is running now (asked before a shutdown or restart)."""
        out = []
        if self.engine is not None and self.engine.is_scanning:
            out.append("SEM scanning")
        if self.eds is not None and self.eds.busy:
            out.append("EDS acquisition")
        st = self.microscope.stage if self.microscope is not None else None
        if st is not None and st.moving:
            out.append("stage moving")
        return out

    def status(self) -> dict[str, ComponentStatus]:
        return {"daq": self._daq_status(), "eds": self._eds_status(), "microscope": self._mic_status(),
                "stage": self._stage_status(),
                "picoammeter": self._pico_status()}

    def _pico_status(self) -> ComponentStatus:
        kind = self.config.picoammeter.kind
        if kind == "none":
            return ComponentStatus("off", "not used")
        m = self.beam_current
        if m is None:
            return ComponentStatus("error", self.errors.get("picoammeter", "not started"))
        if not m.connected:
            return ComponentStatus("error", f"{m.description}: not connected – {m.error or 'not found'} "
                                            "(tries again by itself; Reconnect: Hardware menu)")
        if kind == "sim":
            return ComponentStatus("sim", "simulated beam current")
        return ComponentStatus("ok", f"{m.description} connected")

    def _daq_status(self) -> ComponentStatus:
        c = self.config.daq
        if self.manager is None:
            return ComponentStatus("error", self.errors.get("daq", "not started"))
        if c.simulated:
            return ComponentStatus("sim", "simulator")
        name = f"NI {c.device}"
        if self.manager.connected:
            return ComponentStatus("ok", f"{name} connected")
        why = self.manager.lost_reason or "device not found"
        return ComponentStatus("error", f"{name}: not connected – {why} (tries again by itself; Reconnect: "
                                        "Hardware menu)")

    def _eds_status(self) -> ComponentStatus:
        kind = self.config.eds.mca
        if kind == "none":
            return ComponentStatus("off", "not used")
        if self.eds is None:
            return ComponentStatus("error", self.errors.get("eds", "not started"))
        if not self.eds.connected:
            why = getattr(self.mca, "last_error", "") or self.errors.get("eds", "")
            return ComponentStatus("error", "DP5: not connected" + (f" – {why}" if why else "")
                                   + " – Reconnect (Hardware menu)")
        idle = self.eds.idle_state
        if idle.startswith("error"):
            return ComponentStatus("warn", f"DP5: {idle}")
        if kind == "mock":
            return ComponentStatus("sim", "DP5 mock device")
        sn = ""
        try:
            sn = str(self.mca.info().get("serial", "") or "")
        except Exception:  # noqa: BLE001
            pass
        return ComponentStatus("ok", "DP5 connected" + (f" (S/N {sn})" if sn else ""))

    def _mic_status(self) -> ComponentStatus:
        """The SEM's port (the light *SEM*)."""
        port = self.config.microscope.port
        if port.lower() == "none":
            return ComponentStatus("off", "not used")
        b = self.microscope
        if b is None or not b.connected:
            return ComponentStatus("error", self.errors.get("microscope", "not started"))
        return self._link_status(b.link, "SEM", "S-3000 simulator", f"S-3000 on {port}")

    def _stage_status(self) -> ComponentStatus:
        """The stage controller's own port (the light *Stage*)."""
        c = self.config.microscope
        if c.port.lower() == "none" or (c.port.lower() != "sim" and (c.stage_port or "none").lower() == "none"):
            return ComponentStatus("off", "not used")
        b = self.microscope
        if b is None or not b.connected:
            return ComponentStatus("error", self.errors.get("microscope", "not started"))
        if b.link.stage_link is None:
            return ComponentStatus("error", "not connected")
        k = b.link.stage_link
        return self._link_status(k, "stage", "stage simulator", f"stage controller on {k.port}")

    @staticmethod
    def _link_status(k, what: str, sim_text: str, ok_text: str) -> ComponentStatus:
        if k.state == "connected":
            return ComponentStatus("sim", sim_text) if k.simulated else ComponentStatus("ok", ok_text)
        return ComponentStatus("error", f"{what} ({k.port}): not connected" + (f" – {k.error}" if k.error else "")
                               + " – Reconnect (Hardware menu)")
