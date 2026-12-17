"""Beam current: the Keithley 486 driver (fake VISA), the global monitor, the Faraday cup centre and
the lithography's Measure beam current step / dose → dwell."""
import numpy as np
import pytest

import re

from easyebl.hal.picoammeter import (CMD_SETUP, CMD_STATUS, CMD_ZERO_CHECK_OFF, CMD_ZERO_CHECK_ON, CMD_ZERO_CORRECT,
                                     UNZERO_SETTLE_S, ZERO_CHECK_SETTLE_S, ZERO_CORRECT_S,
                                     BeamCurrentMonitor, Keithley486, PicoammeterError, SimulatedPicoammeter,
                                     create_picoammeter, format_current, parse_reading)
from easyebl.litho import dose as dosemod
from easyebl.litho.faraday import FaradayCupError, find_cup_centre
from easyebl.litho.fieldcal import Condition
from easyebl.litho.beamcal import BeamCalibration
from easyebl.litho.runner import ScheduleRunner, SimulatedHardware, params_for_dose
from easyebl.litho.schedule import (BeamCalibrationStep, BeamCurrentStep, Chip, ColumnSetting, Exposure, PatternLibrary, Schedule,
                                    ScheduleError, beam_current_for, plan)
from easyebl.litho.settings import FieldSize, StagePosition


# ====================================================================== Keithley 486
class FakeInstrument:
    def __init__(self, readings=("NDCI-1.2345E-10",)):
        self.written, self.readings, self.closed = [], list(readings), False
        self.state = {"C": "1", "Z": "1", "T": "1"}  # e.g. REL left on, one-shot on talk
        self.timeout = self.read_termination = self.write_termination = None

    def write(self, cmd):
        self.written.append(cmd)
        if cmd in ("C0X", "C1X", "C2X"):
            self.state["C"] = "0" if cmd == "C0X" else "1"  # C2: zero correct, zero check stays on
        for k, v in re.findall(r"([ZT])(\d)", cmd):
            self.state[k] = v

    def read(self):
        if self.written and self.written[-1] == CMD_STATUS:  # the status word, once (as the 486 answers)
            self.written.append("<status read>")
            s = self.state
            return f"486A0B0C{s['C']}G0H04J0K0M000N000P3R11S1T{s['T']}Y0Z{s['Z']}c0\r"
        return self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]

    def close(self):
        self.closed = True


class FakeRM:
    def __init__(self, inst=None, fail=None):
        self.inst, self.fail, self.opened = inst or FakeInstrument(), fail, []

    def open_resource(self, name):
        self.opened.append(name)
        if self.fail:
            raise OSError(self.fail)
        return self.inst


def test_reading_format():
    assert parse_reading("NDCI+1.2345E-09\r\n") == pytest.approx(1.2345e-9)
    assert parse_reading("NDCI-2.5E-12") == pytest.approx(-2.5e-12)
    assert parse_reading("+3.0E-11") == pytest.approx(3e-11)  # without a prefix (G1)
    with pytest.raises(PicoammeterError, match="overflow"):
        parse_reading("ODCI+0.0000E+00")
    with pytest.raises(PicoammeterError, match="unreadable"):
        parse_reading("garbage")
    with pytest.raises(PicoammeterError, match="unreadable"):
        parse_reading("486A0B0C0G0H04J0K0M000N000P3R11S1T1Y0Z1c0\r")  # a status word, not 486 A
    assert format_current(123.4e-12) == "123.4 pA" and format_current(-1.5e-9) == "1.5 nA"
    assert format_current(None) == "—" and format_current(2e-15) == "2 fA"


def test_486_zero_corrects_and_measures_on_connect():
    rm, slept = FakeRM(), []
    k = Keithley486("GPIB0::22::INSTR", resource_manager=rm, sleep=slept.append).open()
    # the parameters, zero check on, zero correct, zero check off, the status checked; nothing read
    # while zero check is on
    assert rm.opened == ["GPIB0::22::INSTR"]
    assert rm.inst.written == [CMD_SETUP, "C1X", "C2X", "C0X", "U0X", "<status read>"]
    assert CMD_ZERO_CHECK_ON == "C1X" and CMD_ZERO_CORRECT == "C2X" and CMD_ZERO_CHECK_OFF == "C0X"
    assert slept == [ZERO_CHECK_SETTLE_S, ZERO_CORRECT_S, UNZERO_SETTLE_S]
    # REL off (raw current), autorange, continuous conversions (a read never triggers: no overrun)
    assert "Z0" in CMD_SETUP and "R0" in CMD_SETUP and "T4" in CMD_SETUP and "T1" not in CMD_SETUP
    assert k.read_current_a() == pytest.approx(-1.2345e-10)
    k.close()
    assert rm.inst.closed
    with pytest.raises(PicoammeterError, match="not connected"):
        k.read_current_a()
    with pytest.raises(PicoammeterError, match="GPIB0::5"):
        Keithley486("GPIB0::5::INSTR", resource_manager=FakeRM(fail="no listener")).open()
    assert isinstance(create_picoammeter("keithley486", "GPIB0::3::INSTR"), Keithley486)
    assert create_picoammeter("none") is None and isinstance(create_picoammeter("sim"), SimulatedPicoammeter)


def test_486_zero_correction_not_taken_is_an_error():
    """A status word still in zero check, with REL on or one-shot on talk is refused on connect."""
    class Ignoring(FakeInstrument):
        def read(self):
            if self.written and self.written[-1] == CMD_STATUS:
                return "486A0B0C1G0H04J0K0M000N000P3R11S1T1Y0Z0c0\r"
            return super().read()

    rm = FakeRM(Ignoring())
    with pytest.raises(PicoammeterError, match="not measuring after the zero correction"):
        Keithley486(resource_manager=rm, sleep=lambda s: None).open()
    assert rm.inst.closed


def test_the_monitor_keeps_the_absolute_current():
    m = BeamCurrentMonitor(SimulatedPicoammeter(lambda: 150e-12, noise_a=0.0), interval_s=0.01)
    assert m.current_a is None
    m.start()
    try:
        assert m.connected and m.meter.zero_corrections == 1  # zero corrected when connected
        seen = []
        m.add_listener(seen.append)
        r = m.read()
        assert r.current_a == pytest.approx(150e-12) and seen and m.current_a == pytest.approx(150e-12)
        assert m.average(3, interval_s=0.0) == pytest.approx(150e-12)
    finally:
        m.close()
    assert not m.connected and m.read().current_a is None
    # an instrument that is not there: no reading, the error kept (retried by the thread)
    bad = BeamCurrentMonitor(Keithley486(resource_manager=FakeRM(fail="timeout")))
    bad._connect()
    assert not bad.connected and "timeout" in bad.error
    with pytest.raises(PicoammeterError, match="no beam current reading"):
        bad.average(1)
    # an overflow is no reading, the instrument stays connected
    ov = BeamCurrentMonitor(Keithley486(resource_manager=FakeRM(FakeInstrument(["ODCI+0E+00"])), sleep=lambda s: 0))
    ov._connect()
    r = ov.read()
    assert ov.connected and r.current_a is None and "overflow" in r.error and r.connected


def test_a_lost_486_is_closed_and_really_reopened():
    """A read failure closes the VISA session, so the next connect reopens it and zero corrects."""
    class Dying(FakeInstrument):
        dead = False

        def read(self):
            if self.dead:
                raise OSError("VI_ERROR_TMO")
            return super().read()

    rm = FakeRM(Dying())
    m = BeamCurrentMonitor(Keithley486(resource_manager=rm, sleep=lambda s: None))
    seen = []
    m.add_listener(seen.append)
    assert m._connect() and rm.opened == ["GPIB0::22::INSTR"]
    assert m.read().connected and seen[-1].current_a == pytest.approx(1.2345e-10)
    rm.inst.dead = True
    r = m.read()
    assert not m.connected and not r.connected and r.current_a is None and "VI_ERROR_TMO" in m.error
    assert rm.inst.closed and m.meter.inst is None and seen[-1] is r
    rm.inst.dead, rm.inst.written = False, []
    assert m._connect() and rm.opened == ["GPIB0::22::INSTR"] * 2
    assert rm.inst.written[:4] == [CMD_SETUP, "C1X", "C2X", "C0X"]  # the zero correction again


def test_reconnect_reopens_in_the_polling_thread():
    import threading
    import time

    meter = SimulatedPicoammeter(lambda: 50e-12, noise_a=0.0)
    m = BeamCurrentMonitor(meter, interval_s=10.0)  # a long wait: the reconnect must wake the thread
    seen, gate = [], threading.Event()
    m.add_listener(seen.append)
    m.start()
    try:
        assert m.connected and meter.zero_corrections == 1
        t0 = time.monotonic()
        m.reconnect()
        assert time.monotonic() - t0 < 0.5  # never blocks the caller
        deadline = time.monotonic() + 3.0
        while meter.zero_corrections < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        while not (seen and seen[-1].connected) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert meter.zero_corrections == 2 and m.connected and time.monotonic() - t0 < 3.0
        assert any(not r.connected and r.error == "reconnecting" for r in seen)
        assert seen[-1].connected and seen[-1].current_a == pytest.approx(50e-12)
    finally:
        m.close()
    assert not m.connected
    # never started: reconnect starts the polling thread and connects
    m2 = BeamCurrentMonitor(SimulatedPicoammeter(noise_a=0.0), interval_s=10.0)
    m2.add_listener(lambda r: r.connected and gate.set())
    m2.reconnect()
    try:
        assert gate.wait(3.0) and m2.connected
    finally:
        m2.close()
    # no picoammeter at all: the error, emitted
    none, got = BeamCurrentMonitor(None), []
    none.add_listener(got.append)
    none.reconnect()
    assert not none.connected and got and got[-1].error == "no picoammeter"


# ====================================================================== the cup's centre
def _cup_image(n=200, pix=0.25, centre=(3.0, -2.0), r=8.0, seed=0):
    rng = np.random.default_rng(seed)
    u = (np.arange(n) + 0.5) * pix - n * pix / 2
    x, y = np.meshgrid(u, -u)  # rows run down
    img = 1.0 + 0.1 * rng.standard_normal((n, n))
    img[np.hypot(x - centre[0], y - centre[1]) <= r] = 0.1
    return img, pix


def test_the_cup_centre():
    img, pix = _cup_image()
    assert find_cup_centre(img, pix) == pytest.approx((3.0, -2.0), abs=0.1)
    with pytest.raises(FaradayCupError, match="contrast|uniform"):
        find_cup_centre(np.ones((100, 100)) + 0.01 * np.random.default_rng(1).standard_normal((100, 100)), 0.5)
    edge, _ = _cup_image(centre=(23.0, 0.0))  # cut by the image edge
    with pytest.raises(FaradayCupError, match="edge"):
        find_cup_centre(edge, pix)
    tiny, _ = _cup_image(r=0.4)
    with pytest.raises(FaradayCupError):
        find_cup_centre(tiny, pix)


def test_the_cup_among_other_features():
    """The cup – the darkest feature, round – is found wherever it is, also with dark lines, a large dark
    square, bright particles and a brightness gradient in view."""
    rng = np.random.default_rng(3)
    n, pix = 256, 1.0
    u = (np.arange(n) + 0.5) * pix - n * pix / 2
    x, y = np.meshgrid(u, -u)
    for centre in ((30.0, -40.0), (-100.0, 100.0), (0.0, 0.0), (110.0, -10.0)):
        for grad in (0.0, 0.6):
            img = 1.0 + grad * x / (n * pix) + 0.1 * rng.standard_normal((n, n))
            img[(np.abs(y - 50) < 3) & (np.abs(x) < 100)] = 0.25  # a dark line
            img[(np.abs(x - 90) < 2) & (np.abs(y) < 120)] = 0.15  # a darker thin line
            img[(np.abs(x + 70) < 25) & (np.abs(y + 60) < 25)] = 0.2  # a dark square, larger than the cup
            img[np.hypot(x - 80, y - 80) < 6] = 2.0  # a bright particle
            img[np.hypot(x - centre[0], y - centre[1]) <= 10.0] = 0.05
            assert find_cup_centre(img, pix) == pytest.approx(centre, abs=0.3)
    # a small cup in a wide field (≈ 9 px across)
    img = 1.0 + 0.1 * rng.standard_normal((n, n))
    img[(np.abs(x + 70) < 25) & (np.abs(y + 60) < 25)] = 0.2
    img[np.hypot(x - 20, y - 30) <= 4.5] = 0.05
    assert find_cup_centre(img, pix) == pytest.approx((20.0, 30.0), abs=0.5)


def test_the_current_map_and_the_dwell_correction():
    from easyebl.litho import VectorScanCompiler, VectorScanSettings
    from easyebl.litho.compiler import ExposureRun
    from easyebl.litho.currentmap import CurrentMap

    g = np.linspace(-40, 40, 4)
    gx, gy = np.meshgrid(g, g)
    pts = np.column_stack([gx.ravel(), gy.ravel()])
    m = CurrentMap(pts, 1.0 + 0.001 * pts[:, 0], 250.0)  # linear in x: ±4 % at ±40 µm
    assert m.at([[20.0, 5.0], [-40.0, 40.0]]) == pytest.approx([1.02, 0.96])
    assert m.at([[100.0, 0.0]]) == pytest.approx([1.04])  # outside: the nearest point
    assert m.spread() == pytest.approx((-0.04, 0.04)) and m.describe() == "map -4.0 … +4.0 % (16 points)"
    assert CurrentMap.from_dict(m.to_dict()).at([[20.0, 5.0]]) == pytest.approx([1.02])
    # whole samples corrected by I_ref / I (the points kept); fewer than the minimum of 5 is accepted
    run = ExposureRun(np.array([[-40.0, 0.0], [0.0, 0.0], [40.0, 0.0], [10.0, 0.0]]), np.full(4, 50e-6))
    s = VectorScanSettings(rate=500e3)  # 50 µs: 25 samples
    plain = VectorScanCompiler(None, s).compile([run], check=False)
    job = VectorScanCompiler(None, s).compile([run], check=False, current_map=m)
    assert list(plain.samples[0]) == [25, 25, 25, 25]
    assert list(job.samples[0]) == [26, 25, 24, 25]  # 25 / 0.96 = 26.04, 25 / 1.04 = 24.04, 25 / 1.01 = 24.75
    np.testing.assert_array_equal(job.runs[0].points_um, run.points_um)
    few = VectorScanCompiler(None, s).compile([ExposureRun([[40.0, 0.0]], 10e-6)], check=False,
                                              current_map=CurrentMap(pts, np.full(16, 1.3)))
    assert list(few.samples[0]) == [4]  # 5 / 1.3 = 3.8: 4 samples, below the usual minimum


# ====================================================================== schedule and runner
@pytest.fixture
def frac_gds(tmp_path):
    """One field: a 20 µm square on layer 1 in a top cell."""
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    f1 = lib.new_cell("F1")
    f1.add(gdstk.rectangle((-10, -10), (10, 10), layer=1))
    top = lib.new_cell("TOP")
    top.add(gdstk.Reference(f1, (0, 0)))
    path = tmp_path / "one.gds"
    lib.write_gds(str(path))
    return str(path)


SIZES = [FieldSize("100 µm", 1000, 15.0)]
ORIGIN = (5000.0, 5000.0)
CUP = (2000.0, 1000.0)
POS = {"Calibration sample": StagePosition("Calibration sample", 1000.0, 1000.0, role="calibration"),
       "Faraday cup": StagePosition("Faraday cup", *CUP, role="faraday")}


def _nominal_fieldcal():
    from easyebl.litho.fieldcal import FieldCalResult
    from easyebl.litho.coords import S3000_AXES

    return FieldCalResult(S3000_AXES.matrix, Condition(1000.0, None, 15.0, "100 µm"), 100.0, (0.0, 0.0), 0.0, 9)


CAL = _nominal_fieldcal()  # an Exposure needs a field calibration (the nominal rotation)


def _schedule(gds, current=0.0, mode="centre"):
    from easyebl.litho.height import ChipHeight

    s = Schedule.from_ops([ColumnSetting(field_size="100 µm")],
                          chips=[Chip("A", ORIGIN, ChipHeight("constant", 15.0, z_um=15000.0))])
    s[1].mode = "stored"
    s[3].mode, s[3].current_pa = mode, current
    s.add(Exposure(chip="A", path=gds, field_placement="bbox", layers=[(1, 0)], dose_uC_cm2=300.0, step_nm=20.0))
    return s


def test_dose_to_dwell():
    # dwell = dose · step² / I: 300 µC/cm² · (0.02 µm)² / 100 pA = 12 µs
    assert dosemod.area_dwell_s(300.0, 0.02, 100e-12) == pytest.approx(12e-6)
    p = params_for_dose(300.0, 0.02, 100e-12)
    assert p.area_dwell() == pytest.approx(12e-6) and p.dot_dwell() == pytest.approx(12e-6)
    with pytest.raises(ScheduleError, match="0"):
        params_for_dose(300.0, 0.02, 0.0)


def test_which_current_applies():
    # two Field settings (steps 0–3 + chip A's two Exposures, steps 6–9 + chip B's Exposure)
    s = Schedule.from_ops([ColumnSetting(), BeamCalibrationStep(), BeamCurrentStep(current_pa=50.0)])
    s.add(Exposure(chip="A"), Exposure(chip="A"), ColumnSetting(preset="hi"),
          BeamCurrentStep(mode="typed", current_pa=80.0), Exposure(chip="B"))
    assert beam_current_for(s, 4) == beam_current_for(s, 5) == (50.0, True)  # measured: 50 pA the reference
    assert beam_current_for(s, 7) == (0.0, False)  # another Field setting: no current until its step
    assert beam_current_for(s, 10) == (80.0, False)  # Use typed value: its typed current
    s[3].mode = "typed"
    assert beam_current_for(s, 4) == (50.0, False)
    s[9].mode, s[9].current_pa = "centre", 0.0
    assert beam_current_for(s, 10) == (0.0, True)  # measured at run time, no reference typed


def test_plan_errors_without_a_current(frac_gds):
    lib = PatternLibrary()
    bc = [BeamCalibration(condition=Condition(1000.0, None, 15.0, "100 µm"))]
    s = _schedule(frac_gds, current=0.0, mode="typed")
    ps = plan(s, 1e5, library=lib, positions=POS, field_sizes=SIZES, calibration=CAL, beamcals=bc)
    assert any("no beam current" in e for e in ps[4].errors)
    s[3].current_pa = 120.0
    ps = plan(s, 1e5, library=lib, positions=POS, field_sizes=SIZES, calibration=CAL, beamcals=bc)
    assert not ps[4].errors and ps[4].current_pa == 120.0 and not ps[4].measured
    s[3].mode = "centre"  # measured: no error, also with 0 pA typed
    s[3].current_pa = 0.0
    ps = plan(s, 1e5, library=lib, positions=POS, field_sizes=SIZES, calibration=CAL, beamcals=bc)
    assert not ps[4].errors and ps[4].measured
    no_cup = {k: v for k, v in POS.items() if v.role != "faraday"}
    ps = plan(s, 1e5, library=lib, positions=no_cup, field_sizes=SIZES, calibration=CAL, beamcals=bc)
    assert any("Faraday cup" in e for e in ps[3].errors)


def test_measure_beam_current_then_expose(frac_gds):
    bc = [BeamCalibration(condition=Condition(1000.0, None, 15.0, "100 µm"))]
    hw = SimulatedHardware(start=ORIGIN, cup_at=((CUP[0] + 4.0, CUP[1] - 3.0), 6.0), beam_current_a=250e-12)
    events = []
    s = _schedule(frac_gds)
    r = ScheduleRunner(s, hw, library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES, calibration=CAL,
                       on_event=lambda k, d: events.append((k, d)))
    assert r.run() == "done", r.states
    # the stage at the cup's X / Y (Z not moved), one image, the beam parked at the cup's centre
    moves = [c for c in hw.calls if c[0] == "move"]
    assert ("move", CUP[0], CUP[1]) in moves
    i = hw.calls.index(("move", CUP[0], CUP[1]))
    assert all(len(c) == 3 for c in hw.calls[i:i + 1])
    assert hw.captures[0][0] == pytest.approx(100.0)  # the image: the full field by default
    (px, py), = hw.parked
    assert np.hypot(px + 4.0, py + 3.0) < 1.0  # the image's x is mirrored against the stage (S-3000 axes)
    assert r.current_pa == pytest.approx(250.0) and r.measured_pa == pytest.approx(250.0)
    assert any(k == "beam_current" and d["current_pa"] == pytest.approx(250.0) for k, d in events)
    # the dwell of the Exposure from the measured current
    assert hw.exposures and hw.exposures[0]["params"].area_dwell() == pytest.approx(300.0 * 1e-14 * 0.02 ** 2 / 250e-12)
    # the cup not found automatically: its centre clicked (the SEM window's pick), then measured there
    import easyebl.litho.faraday as faraday

    def not_found(image, pix):
        raise faraday.FaradayCupError("no hole found")

    real = faraday.find_cup_centre
    faraday.find_cup_centre = not_found
    try:
        hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 6.0), beam_current_a=250e-12)
        log = []
        r = ScheduleRunner(_schedule(frac_gds), hw, library=PatternLibrary(), positions=POS, beamcals=bc,
                           field_sizes=SIZES, calibration=CAL, on_event=lambda k, d: log.append(str(d)))
        assert r.run() == "done", r.states
        (req, _), = hw.measurements
        assert req.nominal_scs == CUP and "click the centre of its hole" in req.prompt
        assert r.measured_pa == pytest.approx(250.0) and any("not found automatically" in t for t in log)
        # the click cancelled: aborted, nothing written
        hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 6.0), beam_current_a=250e-12)
        hw.measure_marks = lambda reqs: None
        r = ScheduleRunner(_schedule(frac_gds), hw, library=PatternLibrary(), positions=POS, beamcals=bc,
                           field_sizes=SIZES, calibration=CAL)
        assert r.run() == "aborted" and r.states[3] == "aborted" and not hw.exposures
    finally:
        faraday.find_cup_centre = real
    # Map beam current: the cup moved to a 3 × 3 grid of the field (80 %), found in a full-field image at
    # each (one not found: clicked), the current read; the Exposure's dwell corrected by the map
    hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 3.0), beam_current_a=250e-12)
    hw.current_profile = lambda x, y: 1.0 + 0.001 * x  # ±4 % at ±40 µm
    calls = {"n": 0}

    def sometimes(image, pix):
        calls["n"] += 1
        if calls["n"] == 4:  # the third map point
            raise faraday.FaradayCupError("no hole found")
        return real(image, pix)

    faraday.find_cup_centre = sometimes
    try:
        s = _schedule(frac_gds)
        s[3].mode, s[3].map_n, s[3].map_extent = "map", (3, 3), 0.8
        events = []
        r = ScheduleRunner(s, hw, library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES,
                           calibration=CAL, on_event=lambda k, d: events.append((k, d)))
        assert r.run() == "done", (r.states, [d.get("text") or d.get("message") for k, d in events][-6:])
    finally:
        faraday.find_cup_centre = real
    m = r.measured_map
    assert m is not None and len(m.ratio) == 10  # the centre and 9 points
    assert len(hw.measurements) == 1 and "map point 3/9" in hw.measurements[0][0].prompt  # clicked
    assert sorted(np.round(m.points_um[1:, 0])) == pytest.approx([-40.0] * 3 + [0.0] * 3 + [40.0] * 3, abs=1.0)
    assert m.at([[40.0, 0.0]]) == pytest.approx([1.04], abs=0.005) and m.spread()[0] == pytest.approx(-0.04, abs=0.005)
    assert any(k == "beam_current_map" for k, d in events)
    # the 3 × 3 map's middle point is the cup at the field centre again: reported as the cup's current
    cup = [d for k, d in events if k == "cup_current"]
    assert len(cup) == 1 and cup[0]["where"] == "map centre" and cup[0]["current_pa"] > 0
    assert hw.exposures[0]["params"].current_map is m
    assert any(k == "step" and d["index"] == 3 and "map −4" in d["message"].replace("-", "−") for k, d in events)
    # the cup found is marked on the SEM image while the current is read (the centre and every map point)
    shows = [c for c in hw.calls if c[0] == "show_cup"]
    assert len([c for c in shows if c[1] is not None]) == 10 and shows[0][2] == "Faraday cup"
    assert shows[-1] == ("show_cup", None, "") and any(c[2] == "map 9/9" for c in shows)
    # Use saved map and measure at centre: the map saved for the field size corrects the Exposures (not
    # measured again)
    hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 3.0), beam_current_a=250e-12)
    s = _schedule(frac_gds, mode="saved_map")
    r = ScheduleRunner(s, hw, library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES,
                       calibration=CAL, current_maps={s.field_size: m})
    assert r.run() == "done", r.states
    assert len(hw.parked) == 1 and hw.exposures[0]["params"].current_map is m
    # none saved for the field size: the plan and the step say so
    hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 3.0))
    r = ScheduleRunner(s, hw, library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES,
                       calibration=CAL, current_maps={})
    assert r.run() == "failed" and r.states[3] == "failed" and not hw.exposures
    ps = plan(s, 1e5, library=PatternLibrary(), positions=POS, field_sizes=SIZES, calibration=CAL, beamcals=bc,
              current_maps={})
    assert any("no beam current map saved" in e for e in ps[3].errors)
    ps = plan(s, 1e5, library=PatternLibrary(), positions=POS, field_sizes=SIZES, calibration=CAL, beamcals=bc,
              current_maps={s.field_size: m})
    assert not ps[3].errors
    # no cup where the beam is parked: the step fails, nothing is written
    hw = SimulatedHardware(start=ORIGIN)
    r = ScheduleRunner(_schedule(frac_gds), hw, library=PatternLibrary(), positions=POS, beamcals=bc,
                       field_sizes=SIZES, calibration=CAL)
    assert r.run() == "failed" and r.states[3] == "failed" and not hw.exposures
    # Use typed value: the typed current; none: the Exposure fails
    hw = SimulatedHardware(start=ORIGIN)
    r = ScheduleRunner(_schedule(frac_gds, current=0.0, mode="typed"), hw, library=PatternLibrary(), positions=POS,
                       beamcals=bc, field_sizes=SIZES, calibration=CAL)
    assert r.run() == "failed" and r.states[3] == "done" and r.states[4] == "failed" and not hw.exposures
    # a run after the fixed steps uses the current measured last
    hw = SimulatedHardware(start=ORIGIN, start_z=15000.0)
    r = ScheduleRunner(_schedule(frac_gds), hw, library=PatternLibrary(), positions=POS, beamcals=bc,
                       field_sizes=SIZES, calibration=CAL)
    assert r.run(4) == "failed"  # nothing measured yet
    r = ScheduleRunner(_schedule(frac_gds), hw, library=PatternLibrary(), positions=POS, beamcals=bc,
                       field_sizes=SIZES, calibration=CAL, measured_pa=90.0)
    assert r.run(4) == "done" and r.current_pa == 90.0


def test_a_failed_measurement_falls_back_when_the_user_says(frac_gds):
    """Measure at centre fails (no cup): Retry / Use the typed value / Abort; the map fails: Retry / Use the
    centre current without a map / Abort.  No typed value: nothing to fall back to."""
    bc = [BeamCalibration(condition=Condition(1000.0, None, 15.0, "100 µm"))]
    kw = dict(library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES, calibration=CAL)
    hw = SimulatedHardware(start=ORIGIN)  # no cup: the centre is not found
    hw.error_answers = ["fallback"]
    r = ScheduleRunner(_schedule(frac_gds, current=120.0), hw, **kw)
    assert r.run() == "done" and r.current_pa == pytest.approx(120.0)
    assert hw.errors[0].choices == ("retry", "fallback", "abort")
    assert hw.errors[0].fallback == "Use the typed value (120 pA) and continue"
    assert hw.exposures[0]["params"].area_dwell() == pytest.approx(300.0 * 1e-14 * 0.02 ** 2 / 120e-12)
    # none typed: no fallback offered (Retry / Ignore / Abort of the step)
    hw = SimulatedHardware(start=ORIGIN)
    r = ScheduleRunner(_schedule(frac_gds, current=0.0), hw, **kw)
    assert r.run() == "failed" and "fallback" not in hw.errors[0].choices and not hw.exposures
    # the map fails: the centre's current, no map
    hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 3.0), beam_current_a=250e-12)
    hw.error_answers = ["fallback"]
    r = ScheduleRunner(_schedule(frac_gds, mode="map"), hw, **kw)

    def broken(*a):
        raise RuntimeError("the map failed")

    r._map_current = broken
    assert r.run() == "done" and r.current_pa == pytest.approx(250.0) and r.current_map is None
    assert hw.errors[0].fallback == "Use the centre current without a map and continue"
    assert hw.exposures[0]["params"].current_map is None


@pytest.mark.parametrize("answer", ["retry", "fallback", "abort"])
def test_a_failed_map_point_is_retried_alone(frac_gds, answer):
    """The stage fails at map point 5 of 9 and on the way back: Retry repeats that move only, the points measured
    are kept; the fallback goes on without a map."""
    bc = [BeamCalibration(condition=Condition(1000.0, None, 15.0, "100 µm"))]
    hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 3.0), beam_current_a=250e-12)
    hw.current_profile = lambda x, y: 1.0 + 0.001 * x
    s = _schedule(frac_gds)
    s[3].mode, s[3].map_n, s[3].map_extent = "map", (3, 3), 0.8
    real, failed, reads = hw.move_stage, [], []

    def move(x, y, z=None):
        n = len(reads)  # 1: the centre, then one per point
        if (n == 5 and not failed) or (n == 10 and len(failed) == 1):
            failed.append((x, y))
            raise RuntimeError("1.02 µm from the target")
        return real(x, y, z)

    read = hw.read_beam_current
    hw.move_stage = move
    hw.read_beam_current = lambda *a: (reads.append(a), read(*a))[1]
    hw.error_answers = [answer, "retry"]
    r = ScheduleRunner(s, hw, library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES, calibration=CAL)
    state = r.run()
    assert hw.errors[0].where == "map point 5/9" and hw.errors[0].choices == ("retry", "fallback", "abort")
    if answer == "retry":
        assert state == "done" and len(reads) == 10 and len(r.measured_map.ratio) == 10  # nothing read twice
        assert len(hw.errors) == 2 and hw.errors[1].where == "the stage back to the Faraday cup"
    elif answer == "fallback":
        assert state == "done" and len(reads) == 5 and r.current_map is None and hw.exposures
    else:
        assert state == "failed" and len(reads) == 5 and not hw.exposures


@pytest.mark.parametrize("found", [(30.0, -20.0), (-35.0, 35.0), (3.0, 0.0)])
def test_a_saved_map_is_scaled_to_the_current_where_the_cup_is(frac_gds, found):
    """The cup found anywhere in the field: the map equals the measured current there – the current used at every
    point is the beam's, also for a run from the Exposure later."""
    from easyebl.litho.currentmap import CurrentMap

    g = [(x, y) for x in (-40.0, 0.0, 40.0) for y in (-40.0, 0.0, 40.0)]
    ratio = lambda x, y: 1.0 + 0.01 * x - 0.004 * y  # noqa: E731
    m = CurrentMap(g, [ratio(*p) for p in g], 999.0, 100.0)
    bc = [BeamCalibration(condition=Condition(1000.0, None, 15.0, "100 µm"))]
    hw = SimulatedHardware(start=ORIGIN, cup_at=(CUP, 3.0), beam_current_a=250e-12)
    s = _schedule(frac_gds, mode="saved_map")
    events = []
    r = ScheduleRunner(s, hw, library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES, calibration=CAL,
                       current_maps={s.field_size: m}, on_event=lambda k, d: events.append((k, d)))
    r._find_cup = lambda *a: found
    hw.read_beam_current = lambda x, y, *a: 250e-12 * ratio(x, y)  # 250 pA at the 0 % point
    assert r.run() == "done", r.states
    assert r.current_pa == pytest.approx(250.0) and r.measured_pa == pytest.approx(250.0)
    assert r.current_pa * m.at([found])[0] == pytest.approx(250.0 * ratio(*found))  # the map at the cup: as measured
    assert hw.exposures[0]["params"].area_dwell() == pytest.approx(300.0 * 1e-14 * 0.02 ** 2 / 250e-12)
    assert hw.exposures[0]["params"].current_map is m
    assert [d["current_pa"] for k, d in events if k == "beam_current"] == [pytest.approx(250.0 * ratio(*found))]
    assert [d["current_pa"] for k, d in events if k == "beam_current_reference"] == [pytest.approx(250.0)]
    assert m.covers(*found) and not m.covers(60.0, 0.0)


def test_the_dose_is_right_with_a_saved_map_when_the_cup_has_shifted(frac_gds):
    """The map measured; later the cup is elsewhere (the last one: a corner with about half the current) and the saved
    map is used: the dose delivered (dwell × the beam's current there) is the same all over the field, and the one
    asked for.  Nothing mocked: the cup is found in the image, the current read there."""
    profile = lambda x, y: 1.0 + 0.0065 * x + 0.0065 * y  # noqa: E731 - 0.48 … 1.52 over ±40 µm
    bc = [BeamCalibration(condition=Condition(1000.0, None, 15.0, "100 µm"))]
    kw = dict(library=PatternLibrary(), positions=POS, beamcals=bc, field_sizes=SIZES, calibration=CAL)

    def run(mode, shift, pa, **more):
        hw = SimulatedHardware(start=ORIGIN, cup_at=((CUP[0] + shift[0], CUP[1] + shift[1]), 3.0),
                               beam_current_a=pa * 1e-12)
        hw.current_profile = profile
        s = _schedule(frac_gds)
        s[3].mode, s[3].map_n, s[3].map_extent = mode, (3, 3), 0.8
        found = []
        r = ScheduleRunner(s, hw, on_event=lambda k, d: found.append(d["centre_um"]) if k == "beam_current" else None,
                           **kw, **more)
        assert r.run() == "done", (r.states, hw.errors)
        return r, hw, found[0], s.field_size

    r, _, at0, size = run("map", (5.0, -4.0), 250.0)  # the cup not at the field's centre for the map either
    m = r.measured_map
    assert m.at([at0]) == pytest.approx([1.0]) and np.hypot(*at0) > 5.0
    pts = np.array([(x, y) for x in (-35.0, 0.0, 35.0) for y in (-35.0, 0.0, 35.0)])
    seen = []
    for shift in ((5.0, -4.0), (0.0, 0.0), (-20.0, 10.0), (35.0, 35.0), (-35.0, 35.0), (35.0, -35.0), (-35.0, -35.0)):
        r, hw, at, _ = run("saved_map", shift, 400.0, current_maps={size: m})  # another beam current by now
        p = hw.exposures[0]["params"]
        seen.append(profile(*at))
        n = 100_000  # (many samples: no rounding to speak of)
        dwell = p.area_dwell() * p.current_map.correct_samples(pts, np.full(len(pts), n)) / n
        dose = dwell * 400e-12 * np.array([profile(x, y) for x, y in pts]) / (p.area_step_um * 1e-4) ** 2  # C/cm²
        assert dose * 1e6 == pytest.approx(np.full(len(pts), 300.0), rel=0.02), (shift, at, dose * 1e6)
    assert min(seen) < 0.6 and max(seen) > 1.4  # the cup was in corners with little and with much current
