"""Microscope HAL (Hitachi S-3000 over RS-232) on the simulator: the SEM's and the stage's links, SEM and stage modules."""
import concurrent.futures
import math
import threading
import time

import pytest

from easyebl.core import FieldCalibration
from easyebl.microscope import (MAGNIFICATIONS, POLL, SEM_SET, MicroscopeLink, NotAvailable, SEMControl, StageBusy,
                                StageControl, StubMicroscope)
from easyebl.microscope.coupling import FieldScale
from easyebl.microscope.s3000 import MotionError


@pytest.fixture
def mic():
    # no late X / Y correction here (the moves end on target): test_move_waits_until_* models it
    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=0.0)
    sem = SEMControl(link, polling=False)
    stage = StageControl(link, polling=False)
    sem.refresh().result(10)
    stage.refresh().result(10)
    yield link, sem, stage
    link.close()


def _block(link, seconds, priority=POLL):
    """Occupy the port for a while (a slow transaction in progress)."""
    started = threading.Event()

    def fn(_s):
        started.set()
        time.sleep(seconds)

    f = link.submit(fn, priority, "busy")
    assert started.wait(5)
    return f


def test_readbacks_and_settings(mic):
    link, sem, stage = mic
    assert sem.magnification() == 1000 and sem.accelerating_voltage_kv() == 20.0
    assert sem.working_distance_mm() == pytest.approx(15, abs=0.01) and sem.connected
    sem.set_magnification("2.5k").result(10)
    assert sem.magnification() == 2500 and link.session.simulator.sem["MAG"] == "2.5k"
    sem.set_hv(15).result(10)
    assert sem.accelerating_voltage_kv() == 15.0
    sem.hv_off().result(10)
    assert sem.accelerating_voltage_kv() is None and sem.state["hv_on"] is False
    sem.set_beam("C", 42).result(10)
    sem.set_focus("F", 1000).result(10)
    sem.stigmate(1, -1).result(10)
    assert sem.state["beam_coarse"] == 42 and sem.state["focus_fine"] == 1000
    assert sem.state["stig_x"] == 2048 + sem.stig_step and sem.state["stig_y"] == 2048 - sem.stig_step
    with pytest.raises(ValueError):
        sem.set_magnification(1234)  # not in the instrument's list: refused before sending
    with pytest.raises(ValueError):
        sem.set_beam("C", 100)
    snap = sem.snapshot()
    assert snap["mag"] == 2500 and "hv_setpoint_kv" in snap


def test_hv_on_from_off_starts_at_30_kv(mic):
    link, sem, _stage = mic
    sem.hv_off().result(10)
    sem.hv_on().result(10)  # was off: 30 kV (the setpoint was 20 kV)
    assert sem.accelerating_voltage_kv() == 30.0 and sem.state["hv_setpoint_kv"] == 30.0
    sem.set_hv(15).result(10)
    sem.hv_on().result(10)  # already on: the voltage stays
    assert sem.accelerating_voltage_kv() == 15.0
    sem.hv_off().result(10)
    sem.hv_on(kv=None).result(10)  # keep the SEM's setpoint
    assert sem.accelerating_voltage_kv() == 15.0


def test_wd_from_focus_table():
    """WD is the objective focus read through the S-3000's table (measured 2026-11-23)."""
    from easyebl.microscope.s3000.focus_wd import (FINE_WEIGHT, WD_TABLE, effective_focus, focus_for_wd,
                                                   wd_from_focus)

    for wd, (c, f) in WD_TABLE.items():  # WD n -> its own table focus
        assert wd_from_focus(c, f) == pytest.approx(wd, abs=1e-6)
    # the SEM's readback steps (bisected on the instrument, fine 2048) fall at n + 0.5
    for c_step, n in ((15654, 4), (12100, 10), (10543, 15), (9509, 20), (8194, 30), (7375, 40), (6424, 59)):
        assert wd_from_focus(c_step + 0.5, 2048) == pytest.approx(n + 0.5, abs=0.01)
    # fine focus: 1 count = FINE_WEIGHT coarse counts; the 15 -> 16 step moves with it
    assert effective_focus(10000, 2048 + 100) == pytest.approx(10000 + 100 * FINE_WEIGHT)
    assert wd_from_focus(10711, 0) == pytest.approx(15.5, abs=0.01)
    assert wd_from_focus(10377, 4095) == pytest.approx(15.5, abs=0.01)
    # monotone, held to the SEM's 3-60 mm, and invertible
    w = [wd_from_focus(c, 2048) for c in range(5174, 16384, 97)]
    assert all(b <= a for a, b in zip(w, w[1:])) and min(w) >= 3 and max(w) <= 60
    for wd in (4.0, 7.3, 11.137, 15.0, 33.3, 59.9):
        c, f = focus_for_wd(wd)
        assert 0 <= f <= 4095 and wd_from_focus(c, f) == pytest.approx(wd, abs=0.002)


#: (FOCUS C, FOCUS F) the S-3000 set for WD n at voltages that are not in the table (2026-12-13)
FOCUS_OTHER_KV = {
    16.5: {4: (11840, 2049), 20: (7027, 2049), 60: (4675, 2047)},
    15.5: {4: (11465, 2047), 20: (6802, 2052), 60: (4524, 2044)},
    14.0: {4: (10898, 2051), 10: (8288, 2049), 20: (6448, 2043), 35: (5214, 2052), 60: (4278, 2043)},
    8.0: {4: (8155, 2047), 10: (6183, 2042), 20: (4789, 2043), 35: (3852, 2047), 60: (3138, 2051)},
    4.0: {4: (5688, 2047), 10: (4285, 2049), 20: (3295, 2052), 35: (2630, 2051), 60: (2123, 2050)},
    1.2: {4: (3021, 2042), 10: (2244, 2049), 20: (1698, 2044), 35: (1330, 2053), 60: (1051, 2047)},
}


def test_wd_follows_the_accelerating_voltage():
    """The focus for a WD goes with √V* (and a measured correction at 15 kV and below)."""
    from easyebl.microscope.s3000 import focus_kv_data, focus_wd as fw

    for wd, (c, f) in fw.WD_TABLE.items():  # 30 kV: the table itself, as without a voltage
        assert fw.wd_from_focus(c, f, 30) == fw.wd_from_focus(c, f) == pytest.approx(wd, abs=1e-6)
        assert fw.focus_for_wd(wd, 30.0) == fw.focus_for_wd(wd)
    rows = {kv: dict(zip(focus_kv_data.WDS, row)) for kv, row in focus_kv_data.MEASURED.items()}
    for kv, row in {**rows, **FOCUS_OTHER_KV}.items():
        for wd, (c, f) in row.items():  # within 2 counts (the 30 kV table's own repeatability), 0.3 % of the WD
            assert fw.effective_focus(*fw.focus_for_wd(wd, kv)) == pytest.approx(fw.effective_focus(c, f), abs=2.1)
            assert fw.wd_from_focus(c, f, kv) == pytest.approx(wd, rel=0.002), (kv, wd)
    for kv in (0.3, 0.5, 4.2, 15.0, 15.1, 22.0, 29.9):  # invertible, falling, above the lowest coarse focus
        w = [fw.wd_from_focus(*fw.focus_for_wd(x, kv), kv) for x in (4.0, 7.3, 15.0, 33.3, 59.9)]
        assert w == pytest.approx([4.0, 7.3, 15.0, 33.3, 59.9], abs=0.03)
        assert fw.coarse_min(kv) < fw.focus_for_wd(60, kv)[0]
    assert fw.coarse_min(30) == fw.COARSE_MIN
    assert fw.counts_per_mm(15, 5) == pytest.approx(0.41 * fw.counts_per_mm(15, 30), rel=0.02)
    # HV off, the setpoint unknown: from the SEM's whole-mm WD readback (this one: 20 kV)
    assert fw.kv_from_wd_readback(7241, 2053, 24) == 20.0
    assert fw.kv_from_wd_readback(*fw.WD_TABLE[24], 24) == 30.0


def test_a_new_voltage_keeps_the_wd(mic):
    """The SEM sets its focus anew for another voltage; the WD stays, set and read at the voltage in force."""
    from easyebl.microscope.s3000.focus_wd import focus_for_wd

    link, sem, stage = mic
    sim = link.session.simulator
    sem.set_working_distance(11.25).result(10)
    seen = []
    sem.add_listener(lambda ch: seen.append(ch["wd_mm"]) if "wd_mm" in ch else None)
    for kv in (30, 5, 1.5, 20):
        sem.set_hv(kv).result(10)
        assert sem.focus_kv() == kv and sem.state["focus_coarse"] == int(sim.sem["FOCUS C"])
        assert abs(sem.state["focus_coarse"] - focus_for_wd(11.25, kv)[0]) <= 1
        assert sem.working_distance_mm() == pytest.approx(11.25, abs=0.01)
    sim.set_kv("10.0")  # on the SEM's own panel: seen with the next HV read, focus and voltage together
    sem.refresh(("HV",)).result(10)
    assert sem.focus_kv() == 10 and sem.working_distance_mm() == pytest.approx(11.25, abs=0.01)
    assert seen == [] or all(abs(w - 11.25) < 0.01 for w in seen)  # never a WD of mixed voltages
    # a WD queued behind a voltage: set for the new one; a focus step then starts from what was read back
    busy = _block(link, 0.2)
    sem.set_hv(3)
    sem.set_working_distance(20).result(10)
    busy.result(10)
    assert (sem.state["focus_coarse"], sem.state["focus_fine"]) == focus_for_wd(20, 3)
    assert sim.wd_mm() == pytest.approx(20, abs=0.01)
    sem.set_hv(25).result(10)
    c = sem.state["focus_coarse"]
    sem.focus(1, coarse=True).result(10)
    assert sem.state["focus_coarse"] == c + sem.coarse_focus_step
    # low voltage: coarse values far below the 30 kV minimum are valid
    sem.set_hv(2).result(10)
    assert sem.set_focus("C", 1500).result(10) == 1500 and 50 < sem.working_distance_mm() < 60


def test_hv_off_uses_the_setpoint():
    """HV off: the focus belongs to the setpoint – unknown at the start, taken from the SEM's own WD."""
    link = MicroscopeLink.simulated(command_delay_s=0.0)
    try:
        sim = link.session.simulator
        sim.sem["HV_ON"] = False
        sem = SEMControl(link, polling=False, refresh_on_start=False)
        sem.refresh().result(10)
        assert sem.state["hv_on"] is False and sem.accelerating_voltage_kv() is None
        assert sem.focus_kv() == 20.0 and sem.working_distance_mm() == pytest.approx(15, abs=0.01)
        n = len(sim.received)
        sem.refresh().result(10)
        assert "R WD" not in sim.received[n:]  # once is enough
        sem.hv_on().result(10)  # 30 kV
        assert sem.focus_kv() == 30.0 and sem.working_distance_mm() == pytest.approx(15, abs=0.01)
        sem.hv_off().result(10)
        assert sem.focus_kv() == 30.0 and sem.working_distance_mm() == pytest.approx(15, abs=0.01)
    finally:
        link.close()


def test_sem_computes_wd_from_the_focus(mic):
    link, sem, stage = mic
    sim = link.session.simulator
    from easyebl.microscope.s3000.focus_wd import focus_for_wd

    sem.set_hv(30).result(10)
    n0 = len(sim.received)
    sem.set_working_distance(22.0).result(10)  # through the focus: FOCUS C and F of the table
    assert sim.sem["FOCUS C"] == "9262" and sem.state["focus_coarse"] == 9262
    assert sem.working_distance_mm() == pytest.approx(22, abs=0.01)
    sem.set_working_distance(15.437).result(10)  # any value, not whole mm
    c, f = focus_for_wd(15.437)
    assert (sem.state["focus_coarse"], sem.state["focus_fine"]) == (c, f)
    assert sem.working_distance_mm() == pytest.approx(15.437, abs=0.002)
    sent = sim.received[n0:]
    assert not any(ln.startswith("WD") or ln == "R WD" for ln in sent)  # never WD n, never R WD
    assert f"FOCUS C {c}" in sent and f"FOCUS F {f}" in sent
    with pytest.raises(ValueError):
        sem.set_working_distance(2.0)
    sem.set_focus("C", 9262).result(10)
    sem.set_focus("F", 2048 + 1000).result(10)  # fine focus: a fraction of a mm
    assert 21.4 < sem.working_distance_mm() < 21.6
    sem.set_focus("C", 100).result(10)  # the SEM holds the coarse focus at its minimum
    assert sem.state["focus_coarse"] == 5174 and sem.working_distance_mm() == 60.0
    sem.refresh().result(10)
    assert "wd_readback_mm" not in sem.state and "R WD" not in sim.received  # WD is never read
    assert "SEM WD" not in {t.name for t in link.poller.tasks()}


def test_sem_settings_go_before_polling(mic):
    link, sem, stage = mic
    busy = _block(link, 0.3)
    polls = [link.submit(lambda s: s.sem.read("MAG"), POLL, f"poll {i}") for i in range(4)]
    stage.refresh(priority=POLL)
    sem.set_contrast(1000).result(10)
    for p in polls:
        p.result(10)
    busy.result(5)
    order = [w for _, w in link.executed]
    i_busy, i_set = order.index("busy"), order.index("CONT 1000")
    assert i_set == i_busy + 1  # the setting jumped every queued poll
    assert all(order.index(f"poll {i}") > i_set for i in range(4))


def test_repeated_settings_coalesce(mic):
    link, sem, stage = mic
    busy = _block(link, 0.3, priority=SEM_SET)
    futs = [sem.step_magnification(+1) for _ in range(6)]
    futs[-1].result(10)
    busy.result(5)
    sent = [t for t in link.session.simulator.received if t.startswith("MAG")]
    assert len(sent) == 1  # six wheel steps, one transaction with the final value
    assert sem.magnification() == MAGNIFICATIONS[MAGNIFICATIONS.index(1000) + 6]


def test_poller_reads_a_fixed_round_with_every_nth_and_replacing_tasks():
    """MAG → FOCUS C → FOCUS F → [HV every 2nd round] → X/Y, and Z/T in place of X/Y once its period passed."""
    link = MicroscopeLink.simulated(command_delay_s=0.0)
    seen = []
    try:
        poller = link.poller
        with poller.held():
            for name, kw in (("mag", dict(order=0)), ("fc", dict(order=1)), ("ff", dict(order=2)),
                             ("hv", dict(order=3, every=2)), ("xy", dict(order=10)),
                             ("zt", dict(replaces="xy", period_s=0.25))):
                poller.add(name, lambda s, n=name: (seen.append(n), time.sleep(0.01)), **kw)
            assert [t.name for t in poller.round_tasks(0)] == ["mag", "fc", "ff", "hv", "xy"]
            assert [t.name for t in poller.round_tasks(1)] == ["mag", "fc", "ff", "xy"]
        t0 = time.monotonic()
        while seen.count("zt") < 3 and time.monotonic() - t0 < 10:
            time.sleep(0.02)
    finally:
        link.close()
    # rounds: the place of the stage read alternates X/Y and Z/T as their period allows
    rounds, cur = [], []
    for n in seen:
        if n == "mag" and cur:
            rounds.append(cur)
            cur = []
        cur.append(n)
    rounds = rounds[1:]  # the round the loop was in when the tasks were added
    assert all(r[:3] == ["mag", "fc", "ff"] and r[-1] in ("xy", "zt") for r in rounds)
    with_hv = [("hv" in r) for r in rounds]
    assert all(a != b for a, b in zip(with_hv, with_hv[1:]))  # HV every second round
    assert seen.count("xy") > seen.count("zt") >= 3  # Z/T: once per period, in place of X/Y
    assert not any(r.count("xy") + r.count("zt") > 1 for r in rounds)


def test_poller_schedule_on_the_simulator():
    """The SEM's port: MAG, the focus and HV in the background; the stage's own port: X/Y, Z/T and R
    back to back.  The two pollers run side by side."""
    link = MicroscopeLink.simulated(command_delay_s=0.01)
    try:
        sem = SEMControl(link, refresh_on_start=False)
        stage = StageControl(link)
        poller, sp = link.poller, link.stage_link.poller
        assert poller is not sp
        assert {t.name for t in poller.tasks()} == {"SEM MAG", "SEM FOCUS C", "SEM FOCUS F", "SEM HV", "SEM VACD", "SEM VAC"}
        assert not poller.task("SEM VAC").is_enabled()  # only while the Advanced window shows it
        assert [t.name for t in sp.round_tasks(0)] == ["stage X/Y", "stage Z/T", "stage R"]
        assert poller.task("SEM HV").every == 2
        tasks = [t for t in poller.tasks() if t.name != "SEM VAC"] + sp.tasks()
        t0 = time.monotonic()
        while (any(t.reads < 2 for t in tasks) and time.monotonic() - t0 < 60):
            time.sleep(0.1)
        assert all(t.reads >= 2 for t in tasks)
        assert all(t.cost > 0 and t.period for t in tasks)  # measured, not the guesses
        assert poller.task("SEM MAG").reads > poller.task("SEM HV").reads
        reads = [(p, w) for p, w in link.executed if w.startswith("SEM read")]
        assert reads and all(p == POLL for p, _ in reads)
        assert not any(w.startswith("stage") for _, w in link.executed)  # nothing of the stage on the SEM's port
        sreads = [(p, w) for p, w in link.stage_link.executed if w.startswith("stage read")]
        assert sreads and all(p == POLL for p, _ in sreads)
        assert sem.magnification() is not None and stage.positions["X"] == pytest.approx(0x17077D / 25.6)
        assert stage.positions["R"] is not None and stage.poll_period_s() is not None
        # Read All: everything but the focus (polled anyway)
        from easyebl.microscope.sem import ON_DEMAND_ITEMS

        assert "FOCUS C" not in ON_DEMAND_ITEMS and {"HV", "STG X", "CONT", "SCAN"} <= set(ON_DEMAND_ITEMS)
        # a setting waits for one read at most
        last = link.executed[-1]  # the log keeps the last 200: find the place by identity
        sem.set_magnification(2000).result(10)
        log = list(link.executed)
        k = next(i for i in range(len(log) - 1, -1, -1) if log[i] is last)
        assert [p for p, _ in log[k + 1:]].index(SEM_SET) <= 1
        # switched off: no more reads of that module
        sem.set_polling(False)
        stage.set_polling(False)
        time.sleep(1.0)  # the read in progress finishes
        n, ns = poller.reads, sp.reads
        time.sleep(1.0)
        assert poller.reads == n and sp.reads == ns
        stage.set_polling(True)
        t0 = time.monotonic()
        while sp.reads < ns + 3 and time.monotonic() - t0 < 10:
            time.sleep(0.05)
        assert sp.reads >= ns + 3 and poller.reads == n
    finally:
        link.close()


def test_old_settings_keep_the_sem_read_switch(tmp_path):
    import json
    from easyebl.microscope.settings import MicroscopeSettings
    f = tmp_path / "m.json"
    f.write_text(json.dumps({"port": "COM9", "stage_poll_s": 30.0, "sem_status_poll_s": 10.0}))
    s = MicroscopeSettings.load(str(f))
    assert s.port == "COM9" and s.sem_polling is True and s.stage_polling is True
    f.write_text(json.dumps({"sem_status_poll_s": 0}))
    assert MicroscopeSettings.load(str(f)).sem_polling is False


def test_stage_moves_relative_and_absolute(mic):
    link, sem, stage = mic
    x0, y0 = stage.positions["X"], stage.positions["Y"]
    pos = stage.move({"X": 250.0}, relative=True).result(30)
    assert pos["X"] == pytest.approx(x0 + 250.0, abs=0.05) and pos["Y"] == pytest.approx(y0, abs=0.05)
    pos = stage.move({"X": 50000.0, "Y": 30000.0}).result(60)
    assert pos["X"] == pytest.approx(50000.0, abs=0.05) and pos["Y"] == pytest.approx(30000.0, abs=0.05)
    pos = stage.move({"T": 2.0}, relative=True).result(30)
    assert pos["T"] == pytest.approx(2.0 + 0x62 / 3528, abs=1e-3)
    assert link.session.simulator.sem["STAGE"] == "OFF"  # the SEM PC has the stage again after each move
    with pytest.raises(ValueError):
        stage.move({"Q": 1})
    with pytest.raises(ValueError):
        stage.move({"X": 0.0}, relative=True)
    with pytest.raises(ValueError, match="below the stage zero"):
        stage.move({"X": -1e9}, relative=True).result(30)


def test_xy_moves_end_with_a_one_way_approach(mic):
    """X / Y end travelling in + by the backlash distance: a move in − overshoots and comes back."""
    link, sem, stage = mic
    assert stage.backlash_um == 50.0
    sent = []
    orig = link.session.stage.move

    def spy(pulses, **kw):  # the legs, in µm, as sent to the controllers
        from easyebl.microscope.s3000 import from_pulses
        sent.append({a: from_pulses(a, p) for a, p in pulses.items()})
        return orig(pulses, **kw)

    link.session.stage.move = spy
    x0, y0 = stage.positions["X"], stage.positions["Y"]
    pos = stage.move({"X": x0 + 200.0}).result(30)  # + by more than 50: one move
    assert sent == [{"X": x0 + 200.0}] and pos["X"] == pytest.approx(x0 + 200.0, abs=0.05)
    sent.clear()
    pos = stage.move({"X": -150.0, "Y": 10.0}, relative=True).result(60)  # − in X, + by only 10 in Y
    assert sent == [{"X": x0 + 50.0 - 50.0, "Y": y0 + 10.0 - 50.0}, {"X": x0 + 50.0, "Y": y0 + 10.0}]
    assert pos["X"] == pytest.approx(x0 + 50.0, abs=0.05) and pos["Y"] == pytest.approx(y0 + 10.0, abs=0.05)
    sent.clear()
    x1 = stage.positions["X"]
    stage.move({"X": -100.0}, relative=True, approach=False).result(30)
    assert sent == [{"X": pytest.approx(x1 - 100.0, abs=0.05)}]


def _legs(link):
    from easyebl.microscope.s3000 import from_pulses

    sent, orig = [], link.session.stage.move

    def spy(pulses, **kw):
        sent.append({a: round(from_pulses(a, p)) for a, p in pulses.items()})
        return orig(pulses, **kw)

    link.session.stage.move = spy
    return sent


def test_z_moves_end_going_up(mic):
    """Z ends travelling in − (the sample up) by the approach: down, or up by less, it first goes below the target – never
    above it."""
    link, sem, stage = mic
    assert stage.z_backlash_um == 50.0
    stage.backlash_um = stage.r_backlash_deg = 0.0
    stage.move({"Z": 27000.0, "T": 0.0}, approach=False).result(30)
    sent = _legs(link)

    def legs(targets, **kw):
        sent.clear()
        pos = stage.move(targets, **kw).result(60)
        assert all(pos[a] == pytest.approx(v, abs=0.5) for a, v in targets.items() if not kw.get("relative"))
        return list(sent)

    assert legs({"Z": 26000.0}) == [{"Z": 26000}]  # up by more: direct
    assert legs({"Z": 26500.0}) == [{"Z": 26550}, {"Z": 26500}]  # down
    assert legs({"Z": 26480.0}) == [{"Z": 26530}, {"Z": 26480}]  # up by too little
    assert legs({"Z": 20.0}, relative=True) == [{"Z": 26550}, {"Z": 26500}]
    assert legs({"Z": 26500.4}) == []  # there already
    assert legs({"Z": 26500.0, "T": 2.0}) == [{"Z": 26500, "T": 2}]  # only T has to move: Z does not dip
    assert legs({"Z": 26600.0}, approach=False) == [{"Z": 26600}]
    x = round(stage.positions["X"])
    stage.backlash_um = 50.0
    assert legs({"X": x + 10.0, "Z": 26700.0}) == [{"X": x - 40, "Z": 26750}, {"X": x + 10, "Z": 26700}]  # together
    assert legs({"X": x + 500.0}) == [{"X": x + 500}]  # Z not commanded: stays
    # Exchange Position's order is kept, with the approach within Z's own step
    y = round(stage.positions["Y"])
    out = legs({"X": x + 900.0, "Y": y + 0.0, "Z": 27000.0}, clear_z=True)
    assert out[:2] == [{"Z": 27050}, {"Z": 27000}] and all("Z" not in s for s in out[2:])
    stage.z_backlash_um = 0.0  # off
    assert legs({"Z": 27100.0}) == [{"Z": 27100}]


def test_a_move_clear_of_the_lens(mic):
    """clear_z: T, with Z when the sample goes down (a larger Z), then X, Y, R, then Z when it goes up."""
    link, sem, stage = mic
    stage.backlash_um = stage.z_backlash_um = stage.r_backlash_deg = 0.0
    to = {"X": 10000.0, "Y": 25000.0, "Z": 27000.0, "T": 0.0, "R": 0.0}
    for z, order in ((26000.0, [{"Z", "T"}, {"X", "Y", "R"}]), (28000.0, [{"T"}, {"X", "Y", "R"}, {"Z"}])):
        stage.move({"X": 12000.0, "Y": 24000.0, "Z": z, "T": 2.0, "R": 5.0}).result(60)
        sent = _legs(link)
        pos = stage.move(to, clear_z=True).result(60)
        assert [set(s) for s in sent] == order
        assert all(pos[a] == pytest.approx(v, abs=0.05) for a, v in to.items() if a != "R")
        assert abs(math.remainder(pos["R"], 360.0)) < 0.02 and not stage.busy
    with pytest.raises(ValueError, match="absolute"):
        stage.move({"X": 1.0}, relative=True, clear_z=True)
    sent = _legs(link)
    with pytest.raises(ValueError, match="below the stage zero"):  # before anything moves
        stage.move(dict(to, Z=30000.0, Y=-5.0), clear_z=True).result(30)
    assert not sent


def test_a_stop_ends_a_move_clear_of_the_lens(mic):
    link, sem, stage = mic
    stage.move({"X": 12000.0, "Y": 24000.0, "Z": 5000.0}).result(60)
    sent = _legs(link)
    fut = stage.move({"X": 10000.0, "Y": 25000.0, "Z": 27000.0, "T": 0.0, "R": 0.0}, clear_z=True)
    deadline = time.time() + 10
    while not stage.moving and time.time() < deadline:
        time.sleep(0.01)
    with pytest.raises(StageBusy):
        stage.move({"X": 1.0})
    stage.stop().result(10)
    with pytest.raises((MotionError, concurrent.futures.CancelledError)):
        fut.result(30)
    assert len(sent) == 1 and "X" not in sent[0] and not stage.busy  # X, Y, R never started
    assert stage.positions["X"] == pytest.approx(12000.0, abs=1.0)


def test_the_motors_can_stay_on_after_a_move(mic):
    """Every move ends with S2 (motors free) – not with free=False; free_motors() sends it then."""
    link, sem, stage = mic
    sent, real = [], link.session.stage.motor_free
    link.session.stage.motor_free = lambda u, **kw: (sent.append(u), real(u, **kw))[1]
    s2 = lambda: len(sent)  # noqa: E731
    n = s2()
    stage.move({"X": 50.0}, relative=True).result(30)
    assert s2() == n + 1
    stage.move({"X": 50.0}, relative=True, free=False).result(30)
    assert s2() == n + 1
    assert stage.held == {0}
    stage.free_motors()
    assert s2() == n + 2 and not stage.held
    # there already, but the motors are off: moved all the same, so they are on; then left alone
    moves, orig = [], link.session.stage.move
    link.session.stage.move = lambda p, **kw: (moves.append(p), orig(p, **kw))[1]
    at = {a: stage.positions[a] for a in ("X", "Y")}
    stage.move(at).result(30)
    assert not moves
    pos = stage.move(at, free=False).result(30)
    assert moves and stage.held == {0} and all(abs(pos[a] - v) <= 1.0 for a, v in at.items())
    moves.clear()
    stage.move(at, free=False).result(30)
    assert not moves and stage.held == {0} and s2() == n + 2
    stage.move({"X": 100.0}, relative=True).result(30)  # an ordinary move releases them
    assert s2() == n + 3 and not stage.held


def test_a_held_move_that_fails_releases_the_motors_and_its_retry_holds(mic, monkeypatch):
    link, sem, stage = mic
    sent, real = [], link.session.stage.motor_free
    link.session.stage.motor_free = lambda u, **kw: (sent.append(u), real(u, **kw))[1]
    settle = stage._settle

    def fail(*a):
        monkeypatch.setattr(stage, "_settle", settle)
        raise MotionError("did not settle")

    monkeypatch.setattr(stage, "_settle", fail)
    fut = stage.move({"X": 60.0}, relative=True, free=False)
    with pytest.raises(MotionError):
        fut.result(30)
    assert sent == [0] and not stage.held
    stage.retry(fut).result(30)
    assert sent == [0] and stage.held == {0}


def test_a_move_of_less_than_1_um_is_skipped(mic):
    """X and Y both within 1 µm of their targets: not moved (no motion at all when nothing is left); one
    of them farther: both are told to move.  Z (another controller) is judged by itself."""
    link, sem, stage = mic
    sent = []
    orig = link.session.stage.move

    def spy(pulses, **kw):
        sent.append(sorted(pulses))
        return orig(pulses, **kw)

    link.session.stage.move = spy
    sim = link.session.simulator
    x0, y0, z0 = (stage.positions[a] for a in ("X", "Y", "Z"))
    sub = link.events.subscribe()
    pos = stage.move({"X": x0 + 0.6, "Y": y0 - 0.4, "Z": z0 + 0.9}).result(30)  # all within 1 µm
    assert sent == [] and pos["X"] == pytest.approx(x0, abs=0.05) and not stage.busy
    events = [ev.message for ev in sub.drain() if ev.kind == "stage"]
    assert any("less than 1 µm: not moved" in t for t in events), events
    assert sim.sem["STAGE"] == "OFF"  # (the position read needed the relay; the SEM PC has it again)
    pos = stage.move({"X": x0 + 0.5, "Y": y0 + 200.0, "Z": z0 + 0.9}).result(30)  # Y moves: X too
    assert len(sent) == 2 and all(a == ["X", "Y"] for a in sent[-1:]) and not any("Z" in a for a in sent)
    assert pos["Y"] == pytest.approx(y0 + 200.0, abs=0.05) and pos["X"] == pytest.approx(x0 + 0.5, abs=0.05)
    assert pos["Z"] == pytest.approx(z0, abs=0.05)
    x0 = pos["X"]
    sent.clear()
    stage.move({"X": 1.5}, relative=True).result(30)  # 1.5 µm: moved
    assert sent and stage.positions["X"] == pytest.approx(x0 + 1.5, abs=0.05)


def _settling_mic(error_um=3.0, settle_s=1.5, **stage_kw):
    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=error_um, settle_time_s=settle_s)
    stage = StageControl(link, polling=False, **stage_kw)
    stage.refresh().result(10)
    return link, stage


def test_move_waits_until_xy_read_within_the_tolerance_of_the_setpoint():
    """The controllers report STOPPED 3 µm short; the move waits for the encoder correction."""
    link, stage = _settling_mic()
    try:
        assert stage.settle_tol["X"] == 1.0 and stage.settle_tol["Z"] == 1.0 and stage.settle_tol["R"] == 0.01
        x0 = stage.positions["X"]
        offs = []
        fut = stage.move({"X": x0 + 200.0})
        t0 = time.monotonic()
        while not fut.done() and time.monotonic() - t0 < 30:
            if stage.settling:
                offs.append(stage.settling["X"])
            time.sleep(0.02)
        pos = fut.result(1)
        assert time.monotonic() - t0 > 0.7  # STOPPED came almost at once; the correction took ~1 s
        assert offs and min(offs) < -1.0  # it was seen short of the target meanwhile
        assert abs(pos["X"] - (x0 + 200.0)) <= 1.0 and stage.settling is None
        # the backlash pre-leg does not wait: a move in − has the same single settling phase at the end
        pos = stage.move({"X": x0 + 100.0}).result(30)
        assert abs(pos["X"] - (x0 + 100.0)) <= 1.0
    finally:
        link.close()


def test_a_move_reads_once_before_and_not_while_moving(mic):
    """Every move: one read of the commanded controllers, the motion (STOPPED from the controller,
    no position reads meanwhile), then the positions – settled at once here: one read."""
    link, _, stage = mic
    st = link.session.stage
    reads = []
    orig = st.read_both

    def spy(u, *a, **kw):
        reads.append(u)
        return orig(u, *a, **kw)

    st.read_both = spy
    x0 = stage.positions["X"]
    stage.move({"X": x0 + 300.0}).result(30)  # + : no approach leg
    assert reads == [0, 0]  # before, and once after STOPPED
    reads.clear()
    z0 = stage.positions["Z"]
    stage.move({"Z": z0 + 50.0}).result(30)
    assert reads == [2, 2]  # Z: one reading after STOPPED, nothing more


def test_move_fails_when_xy_do_not_settle_in_time():
    link, stage = _settling_mic(error_um=5.0, settle_s=20.0, settle_timeout_s=0.8)
    try:
        with pytest.raises(MotionError, match="did not settle"):
            stage.move({"Y": stage.positions["Y"] + 100.0}).result(30)
        assert not stage.busy and stage.settling is None
    finally:
        link.close()


def test_stop_ends_the_settling_wait():
    link, stage = _settling_mic(error_um=5.0, settle_s=20.0)
    try:
        fut = stage.move({"X": stage.positions["X"] + 100.0})
        t0 = time.monotonic()
        while not stage.settling and time.monotonic() - t0 < 10:
            time.sleep(0.02)
        assert stage.settling
        stage.stop()
        with pytest.raises(concurrent.futures.CancelledError):
            fut.result(10)
        assert time.monotonic() - t0 < 5 and not stage.busy
    finally:
        link.close()


def test_r_off_the_setpoint_fails_at_once():
    """R does not correct: a lasting error (lost steps) fails without waiting out the timeout."""
    link, stage = _settling_mic(error_um=0.0, settle_timeout_s=30.0)
    try:
        sim = link.session.stage_simulator
        stage.move({"R": 1.0}, relative=True).result(30)  # on target: fine
        sim.options.final_error_pulses[(1, 0)] = 1000  # R: well over 0.01°
        t0 = time.monotonic()
        with pytest.raises(MotionError, match="did not reach the setpoint: R"):
            stage.move({"R": 1.0}, relative=True).result(30)
        assert time.monotonic() - t0 < 5
    finally:
        link.close()


def test_z_and_t_wait_to_settle():
    """Z / T report STOPPED short of the target (observed: Z 17–25 µm) and close in later, like
    X / Y: the move waits for them instead of failing on the first read."""
    link, stage = _settling_mic(error_um=20.0, settle_s=1.5)
    try:
        z0 = stage.positions["Z"]
        pos = stage.move({"Z": z0 + 300.0, "T": 1.0}).result(30)
        assert abs(pos["Z"] - (z0 + 300.0)) <= 1.0 and abs(pos["T"] - 1.0) <= 0.01
        assert stage.settling is None
    finally:
        link.close()


@pytest.mark.parametrize("delay", [0.0, 0.03, 0.4])
def test_stop_halts_at_any_moment(mic, delay):
    link, sem, stage = mic
    x0 = stage.positions["X"]
    m = stage.move({"X": 20000.0}, relative=True)  # ~10 s at the simulated speed
    time.sleep(delay)
    stage.stop().result(5)
    with pytest.raises((MotionError, concurrent.futures.CancelledError)):
        m.result(15)
    stage.refresh(["X"]).result(10)
    assert stage.positions["X"] - x0 < 2000.0
    assert not stage.moving


def test_a_lost_reply_leaves_the_link_not_connected_until_reconnect(mic):
    link, sem, stage = mic
    link.session.sem.timeouts.default = 0.3
    link.session.simulator.faults.drop_next_reply = 1
    with pytest.raises(Exception):
        sem.set_contrast(500).result(10)
    assert link.state == "disconnected"
    from easyebl.microscope.link import NotConnected

    with pytest.raises(NotConnected):  # refused until reconnected
        sem.set_contrast(600).result(10)
    assert link.reconnect().result(10) is True
    assert link.state == "connected"
    sem.set_contrast(700).result(10)
    assert sem.state["contrast"] == 700


def test_a_link_failure_saves_the_raw_log_and_the_jobs(mic, tmp_path):
    """Uncertain: the raw port log and the recent jobs go to a file (after the wait for late replies);
    an info event names it.  Only on the change to not connected, not for each refused request."""
    link, sem, stage = mic
    link.log_dir, link.log_delay_s = str(tmp_path), 0.0
    sub = link.events.subscribe()
    link.session.sem.timeouts.default = 0.3
    link.session.simulator.faults.drop_next_reply = 1
    with pytest.raises(Exception):
        sem.set_contrast(500).result(10)
    with pytest.raises(Exception):  # refused while not connected: no second file
        sem.set_contrast(600).result(10)
    deadline = time.monotonic() + 5
    while not link.saved_logs and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.2)
    files = list(tmp_path.glob("link_*.log"))
    assert len(files) == 1 and link.saved_logs == [str(files[0])]
    text = files[0].read_text(encoding="utf-8")
    assert "microscope link disconnected" in text and "ConnectionUncertain" in text
    assert "# jobs" in text and "-> ok" in text  # the earlier refreshes
    assert "TX   CONT 500<CR>" in text and "no complete reply" in text  # the raw line that got no reply
    infos = [e for e in sub.drain() if e.kind == "info" and "link log saved" in e.message]
    assert infos and infos[0].data["path"] == str(files[0])


def test_a_simulated_link_writes_no_failure_log():
    link = MicroscopeLink.simulated(command_delay_s=0.0)
    try:
        assert link.log_dir == "" and link._save_failure_log("test") is None
    finally:
        link.close()


def test_a_failed_read_is_tried_again_up_to_three_times(mic):
    """A read with no reply (or a garbled one) is sent again – the link stays connected; three failed
    tries in a row make it not connected."""
    link, sem, stage = mic
    s = link.session
    s.sem.timeouts.default = 0.3
    s.sem.retry_quiet_s = s.stage.retry_quiet_s = 0.05
    s.simulator.faults.drop_next_reply = 2  # two lost replies: the third try gets it
    assert link.submit(lambda ss: ss.sem.read("MAG"), POLL, "read").result(10)
    assert link.state == "connected" and s.sem.retries == 1
    s.simulator.faults.garble_next_echo = 1  # a garbled echo: tried again
    assert link.submit(lambda ss: ss.sem.read("MAG"), POLL, "read").result(10)
    assert link.state == "connected" and s.sem.retries == 2
    s.stage.query_timeout = 0.3
    s.stage_simulator.faults.drop_next_reply = 1  # a stage query (not a recoverable one) too
    assert link.stage_link.submit(lambda ss: ss.stage.read_position("X"), POLL, "read X").result(10) is not None
    assert link.stage_link.state == "connected" and s.stage.retries == 1
    s.simulator.faults.drop_next_reply = 3  # three in a row: not connected
    with pytest.raises(Exception):
        link.submit(lambda ss: ss.sem.read("MAG"), POLL, "read").result(10)
    assert link.state == "disconnected" and "3 tries" in link.error
    link.reconnect().result(10)
    assert link.state == "connected"


def test_stub_microscope():
    s = StubMicroscope()
    assert s.magnification() is None and not s.connected
    with pytest.raises(NotAvailable):
        s.step_magnification(1)


class _Target:
    def __init__(self, field):
        self.calibration = FieldCalibration(field, 5.0)

    def set_calibration(self, cal):
        self.calibration = cal


def test_global_field_calibration_follows_the_magnification(mic, tmp_path):
    from easyebl.microscope.settings import MicroscopeSettings

    link, sem, stage = mic
    eng, eds = _Target(100.0), _Target(80.0)
    f = FieldScale(sem, [eng, eds])  # in memory: K keeps the present field at the current ×1k
    assert f.k_um == pytest.approx(100.0 * 1000) and f.from_microscope
    assert eds.calibration.field_size_um == pytest.approx(100.0)  # every target on K / magnification
    sem.set_magnification(2000).result(10)
    assert eng.calibration.field_size_um == pytest.approx(50.0)
    assert eds.calibration.field_size_um == pytest.approx(50.0)
    assert f.um_per_volt() == pytest.approx(50.0 / 10.0)  # ±5 V full scale
    # calibrated with a line: measured 10 µm, really 12 µm -> K × 1.2, at every magnification
    assert f.calibrate(10.0, 12.0) == pytest.approx(1.2)
    assert f.k_um == pytest.approx(120000.0) and eng.calibration.field_size_um == pytest.approx(60.0)
    sem.set_magnification(500).result(10)
    assert eng.calibration.field_size_um == pytest.approx(240.0)
    with pytest.raises(ValueError):
        f.calibrate(0.0, 1.0)
    f.close()
    # with settings: K and the manual magnification persist; no microscope -> the manual magnification
    st = MicroscopeSettings(path=str(tmp_path / "m.json"))
    st.field_at_1x_um = 50000.0
    g = FieldScale(None, [eng], st)
    assert not g.from_microscope and g.magnification == 1000 and eng.calibration.field_size_um == pytest.approx(50.0)
    g.set_manual_magnification(250)
    assert eng.calibration.field_size_um == pytest.approx(200.0)
    g.set_k(80000.0)
    again = MicroscopeSettings.load(st.path)
    assert again.field_at_1x_um == 80000.0 and again.manual_magnification == 250
    g.close()


def test_beam_presets(mic, tmp_path):
    from easyebl.microscope import PRESET_KEYS
    from easyebl.microscope.settings import MicroscopeSettings

    link, sem, stage = mic
    sim = link.session.simulator
    sim.sem.update({"BEAM C": "33", "BEAM F": "44", "STG X": "2100", "STG Y": "1990", "CONT": "1500", "BRT": "1700"})
    got = sem.read_preset().result(10)  # read fresh from the SEM, not from the cache
    assert got == {"beam_coarse": 33, "beam_fine": 44, "stig_x": 2100, "stig_y": 1990,
                   "contrast": 1500, "brightness": 1700}
    preset = {"name": "low current", "beam_coarse": 60, "beam_fine": 10, "stig_x": 2000, "stig_y": 2050,
              "contrast": 1800, "brightness": 1900}
    n0 = len(sim.received)
    assert sem.apply_preset(preset).result(10)["beam_coarse"] == 60
    sent = [c for c in sim.received[n0:] if not c.startswith("R ")]  # (the stigmator is read back)
    # more than one stigmator step from the value read: written once (a single one-step write
    # drifts on the S-3000, those are written twice)
    assert sent == ["BEAM C 60", "BEAM F 10", "STG X 2000", "STG Y 2050", "CONT 1800", "BRT 1900"]
    assert {k: sem.state[k] for k in PRESET_KEYS} == {k: preset[k] for k in PRESET_KEYS}
    # a bad or incomplete preset is refused before anything is sent
    n0 = len(sim.received)
    with pytest.raises(ValueError):
        sem.apply_preset({**preset, "contrast": 5000})
    with pytest.raises(ValueError):
        sem.apply_preset({"beam_coarse": 10})
    assert len(sim.received) == n0
    # stored with the microscope settings
    s = MicroscopeSettings(path=str(tmp_path / "m.json"))
    s.beam_presets.append(preset)
    s.save()
    assert MicroscopeSettings.load(str(tmp_path / "m.json")).beam_presets == [preset]


def test_focus_is_confirmed_by_readback_and_stigmator_written_once_for_large_steps(mic):
    """One write + one readback per setting; the stigmator is written twice only for a one-step
    change (the S-3000 misapplies a single one-step write, measured 2026-11-25)."""
    link, sem, _stage = mic
    sim = link.session.simulator
    n0 = len(sim.received)
    assert sem.set_focus("F", 1500).result(10) == 1500
    assert sim.received[n0:] == ["FOCUS F 1500", "R FOCUS F"]
    n0 = len(sim.received)
    assert sem.set_focus("C", 10000).result(10) == 10000
    assert sim.received[n0:] == ["FOCUS C 10000", "R FOCUS C"]
    n0 = len(sim.received)
    assert sem.set_stigmator("X", 2048 + 256).result(10) == 2048 + 256
    assert sim.received[n0:] == ["STG X 2304", "R STG X"]
    n0 = len(sim.received)
    sem.set_stigmator("X", 2304 + 16).result(10)
    assert sim.received[n0:] == ["STG X 2320", "STG X 2320", "R STG X"]


def test_a_focus_readback_that_disagrees_is_written_again_then_reported(mic, monkeypatch):
    link, sem, _stage = mic
    real = link.session.sem.read
    monkeypatch.setattr(link.session.sem, "read", lambda item: "1234" if item == "FOCUS F" else real(item))
    with pytest.raises(RuntimeError, match="reads back 1234"):
        sem.set_focus("F", 1600).result(10)
    assert sem.state["focus_fine"] == 1234  # what the SEM says


def test_holding_the_poller_stops_background_reads():
    link = MicroscopeLink.simulated(command_delay_s=0.01)
    try:
        sem = SEMControl(link, polling=True)
        time.sleep(0.3)
        with sem.hold_polling():
            time.sleep(0.1)  # a read in progress ends
            n = link.poller.reads
            time.sleep(0.4)
            assert link.poller.reads == n and link.poller.is_held
        time.sleep(0.4)
        assert link.poller.reads > n and not link.poller.is_held
    finally:
        link.close()


def test_r_reads_360_as_0_when_a_move_settles():
    """R turns all the way round: a move to 0° that reads 360° (or 359.999°) has arrived."""
    from easyebl.microscope.stage import _offset

    assert _offset("R", 360.0, 0.0) == pytest.approx(0.0)
    assert _offset("R", 359.999, 0.0) == pytest.approx(-0.001)
    assert _offset("R", 0.002, 359.999) == pytest.approx(0.003)
    assert _offset("R", 190.0, 0.0) == pytest.approx(-170.0)
    assert _offset("T", 360.0, 0.0) == 360.0 and _offset("X", 10.0, 4.0) == 6.0


def test_scan_rotation(mic):
    """The SEM's raster rotation: read with Read All (not polled), 0 = ROTATION OFF, else the angle then ON."""
    from easyebl.microscope.sem import ALL_ITEMS, ON_DEMAND_ITEMS, POLLED

    link, sem, stage = mic
    sim = link.session.simulator
    assert "ROTATION" in ALL_ITEMS and "ROTATION" in ON_DEMAND_ITEMS and "ROTATION" not in POLLED
    assert sem.state["rotation"] == 0  # read at start: off
    n = len(sim.received)
    assert sem.set_rotation(30).result(10) == 30
    assert sim.received[n:] == ["ROTATION 30", "ROTATION ON"] and sem.state["rotation"] == 30
    sem.state["rotation"] = None
    sem.refresh(("ROTATION",)).result(10)
    assert sem.state["rotation"] == 30
    n = len(sim.received)
    sem.set_rotation(360).result(10)  # whole turns: off
    assert sim.received[n:] == ["ROTATION OFF"] and sem.state["rotation"] == 0
    sem.refresh(("ROTATION",)).result(10)
    assert sem.state["rotation"] == 0


def test_r_is_endless(mic):
    """R *to* any value, modulo 360, the nearest way – across 0° too – always ending turning + by r_backlash_deg; *by*
    exactly that much.  The controller keeps its coordinate within 0 … 360° itself: each leg starts from what it reads."""
    from easyebl.microscope.s3000 import from_pulses

    link, sem, stage = mic
    assert stage.r_backlash_deg == 1.0
    sent, c2 = [], []
    st = link.session.stage
    orig = st.move

    def spy(pulses, **kw):
        sent.append({a: round(from_pulses(a, p), 2) for a, p in pulses.items()})
        return orig(pulses, **kw)

    def coord():
        return round(from_pulses("R", stage.pulses["R"]), 1)

    stage.move({"R": 20.0}).result(60)
    st.move = spy
    st.set_coordinate = lambda *a, **kw: c2.append(a)
    pos = stage.move({"R": 25.0}).result(60)  # + by 5: one leg
    assert sent == [{"R": 25.0}] and pos["R"] == pytest.approx(25.0, abs=0.02)
    sent.clear()
    stage.move({"R": 24.5}).result(60)  # down: to 23.5, then up
    assert sent == [{"R": 23.5}, {"R": 24.5}]
    sent.clear()
    stage.move({"R": 24.8}).result(60)  # up by less than 1°: still from below
    assert sent == [{"R": 23.8}, {"R": 24.8}]
    sent.clear()
    pos = stage.move({"R": 0.4}).result(60)  # from below 0°: −0.6°, where it reads 359.4°; then on by 1°
    assert sent == [{"R": -0.6}, {"R": 360.4}] and coord() == 0.4 and pos["R"] == pytest.approx(0.4, abs=0.02)
    sent.clear()
    pos = stage.move({"R": 359.0}).result(60)  # the nearest way: down through 0
    assert sent == [{"R": -2.0}, {"R": 359.0}] and coord() == 359.0
    assert pos["R"] == pytest.approx(359.0, abs=0.02) and stage.positions["R"] == pytest.approx(359.0, abs=0.02)
    sent.clear()
    pos = stage.move({"R": 1.0}).result(60)  # +2° back up through 0
    assert sent == [{"R": 361.0}] and coord() == 1.0 and pos["R"] == pytest.approx(1.0, abs=0.02)
    sent.clear()
    pos = stage.move({"R": -5.0}, relative=True).result(60)  # relative: by what it says
    assert sent == [{"R": -5.0}, {"R": 356.0}] and pos["R"] == pytest.approx(356.0, abs=0.02)
    for t in (200.0, 100.0, 10.0):
        stage.move({"R": t}).result(60)
        assert coord() == t
    sent.clear()
    stage.move({"R": 300.0}).result(60)
    assert sent == [{"R": -61.0}, {"R": 300.0}] and coord() == 300.0
    sent.clear()
    stage.move({"R": -360.0}, relative=True).result(60)  # a whole turn down, the last degree up
    assert sent == [{"R": -61.0}, {"R": 300.0}] and coord() == 300.0
    stage.r_backlash_deg = 0.0  # off: directly
    for t, rel, want, shown in ((350.0, False, 350.0, 350.0), (1082.0, False, 362.0, 2.0),  # to: any value, modulo 360
                                (-725.0, False, -5.0, 355.0), (350.0, True, 705.0, 345.0),  # by: exactly that much
                                (360.0, True, 705.0, 345.0), (720.0, True, 1065.0, 345.0)):
        sent.clear()
        pos = stage.move({"R": t}, relative=rel).result(60)
        assert sent == [{"R": want}] and pos["R"] == pytest.approx(shown, abs=0.02)
    assert not c2  # never renamed
    with pytest.raises(ValueError, match="too far at once"):
        stage.move({"R": 5000.0}, relative=True).result(60)


def test_r_takes_the_nearest_way():
    """The coordinate read on the S-3000 was 355.66°: every move across 0° turned nearly a full round back."""
    from easyebl.microscope.stage import r_target

    for cur in (355.66, 359.992, 0.0, 180.5):
        for target in (0.0, 1.0, 5.0, 90.0, 200.0, 359.0, -1000.0, 4321.0):
            t = r_target(cur, target)
            assert abs(t - cur) <= 180.0 and (t - target) / 360.0 == pytest.approx(round((t - target) / 360.0), abs=1e-9)
    assert r_target(355.66, 1.0) == pytest.approx(361.0)


def test_the_simulated_stage_never_jumps_away_from_a_near_target():
    """A tiny move (an axis held where it reads while the other moves) starts no 1 µm error."""
    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=1.0, settle_time_s=60.0)
    try:
        sim, key = link.session.stage_simulator, (0, 0)
        ax = sim.axes[key]
        for travel, short in ((3, 3), (-3, -3), (0, 0), (2560, 26), (-2560, -26)):  # (1 µm: 26 pulses)
            with sim._lock:
                ax.settle_end = 0.0
                ax.position = ax.start_pos = 10000
                ax.target, ax.moving = 10000 + travel, True
                sim._finish_move(key)
                assert ax.position == 10000 + travel  # where it ends
                assert abs(sim._pos_now(key) - (10000 + travel - short)) <= 1  # where it reports stopped
    finally:
        link.close()
