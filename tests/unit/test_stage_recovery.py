"""The stage controller on its own port: framed lines, a read with no answer tried again after a wait
(the stage may be in use), the start-up settings, the trackball speed, polling during a move."""
import concurrent.futures
import time

import pytest

from easyebl.microscope import MAGNIFICATIONS, MicroscopeLink, SEMControl, StageBusy, StageControl
from easyebl.microscope.s3000 import FramedLineChannel, FramedStagePort, MotionError, SimOptions, SimulatedInstrument
from easyebl.microscope.stage import StageRecovering


@pytest.fixture
def mic():
    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=0.0)
    sem = SEMControl(link, polling=False)
    stage = StageControl(link, polling=False)
    sem.refresh().result(10)
    stage.refresh().result(10)
    link.session.stage.query_timeout = 0.3
    stage.recover_wait_s = 0.6
    yield link, sem, stage
    link.close()


def _wait(cond, timeout=10.0):
    t = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < t, "timed out"
        time.sleep(0.02)


# ---------------------------------------------------------------- framing
class _Loop:
    """A transport that records what is written and lets the test feed what comes back."""

    def __init__(self):
        self.out, self._in = [], []

    def write(self, data):
        self.out.append(data)

    def read(self, timeout):
        time.sleep(min(timeout, 0.01))
        return self._in.pop(0) if self._in else b""

    def feed(self, data):
        self._in.append(data)

    def close(self):
        pass


def test_the_frame_letters_and_late_answers():
    t = _Loop()
    ch = FramedLineChannel(t)
    got = []
    ch.add_handler(lambda text, raw: got.append(text) or True)
    try:
        ch.send_line("#00R3")
        assert t.out[-1] == b"*0D001AA--00R3\r"
        ch.send_line("20R3")  # with or without the '#'
        assert t.out[-1] == b"*0D001AB--20R3\r"
        t.feed(b"\x01\x1a*0C010AB--2Q0932100000881\r")  # junk before the frame: ignored
        t.feed(b"*0D010AK--200\r")  # the controller's own line: passed on
        t.feed(b"*0C010AB--2Q0932100000881\r")  # B answered already: late
        t.feed(b"00R3\r")  # no frame: dropped
        _wait(lambda: ch.late_replies == 1 and len(ch.unclaimed) == 1)
        assert got == ["2Q0932100000881", "200"]
        for _ in range(24):
            ch.send_line("00R1")
        assert t.out[-1] == b"*0D001AZ--00R1\r"
        ch.send_line("00R1")  # after Z: A again
        assert t.out[-1] == b"*0D001AA--00R1\r"
        ch.send_line("10R1")
        ch.drop_outstanding()  # given up: its answer is late
        t.feed(b"*0C010AB--1P0001BC\r")
        _wait(lambda: ch.late_replies == 2)
        assert got[-1] == "200"
    finally:
        ch.close()


def test_a_halt_during_a_read_keeps_both_answers():
    """S0 may go out while a read waits: both letters are outstanding, each answer is passed on."""
    t = _Loop()
    ch = FramedLineChannel(t)
    got = []
    ch.add_handler(lambda text, raw: got.append(text) or True)
    try:
        ch.send_line("00R3")  # A
        ch.send_line("00S0")  # B
        t.feed(b"*0C010AA--0Q17077D0E8EB71\r*0C010AB--0E0\r")
        _wait(lambda: len(got) == 2)
        assert ch.late_replies == 0
    finally:
        ch.close()


def test_the_simulated_port_is_framed_like_the_controller():
    port = FramedStagePort(SimulatedInstrument(SimOptions(stage_enabled=True)))
    port.write(b"00R3\r")  # no frame: no answer
    assert port.read(0.2) == b""
    port.write(b"*0D001AQ--00R0\r")
    out = b""
    t0 = time.monotonic()
    while out.count(b"\r") < 2 and time.monotonic() - t0 < 2:
        out += port.read(0.1)
    assert out == b"*0D010AA--00A\r*0C010AQ--0E0\r"
    port.close()


def test_the_sem_port_carries_no_stage_lines(mic):
    """The stage lines go to the stage's port, framed; the SEM's sees no #STAGE and no stage line."""
    link, sem, stage = mic
    stage.move({"X": 300.0}, relative=True).result(30)
    stage.refresh().result(10)
    assert not [ln for ln in link.session.simulator.received if ln.startswith("#")]
    lines = [e.data.decode() for e in link.session.stage_channel.log_entries() if e.direction == "TX"]
    assert lines and all(ln.startswith("*0D001A") and ln[8:10] == "--" for ln in lines)
    c0 = max(i for i, ln in enumerate(lines) if ln.endswith("--00C0\r"))
    assert any(ln.endswith("--00S2\r") for ln in lines[c0:])  # S2 after the move


# ---------------------------------------------------------------- start-up settings, trackball
def test_start_up_settings_are_sent_when_the_stage_starts():
    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=0.0)
    try:
        stage = StageControl(link, polling=False, trackball_speed=2)
        assert stage.started.result(10) is True
        from easyebl.microscope.s3000 import to_pulses

        lim = to_pulses("R", 720.0)
        sent = [ln.lstrip("#") for ln in link.session.stage_simulator.received]  # (the port unframes them)
        assert sent[:9] == ["10O2 1", f"10I2 {lim:06X}", f"10I3 {(1 << 24) - lim:06X}",
                            "21I2 033AE0", "21I3 FFF91C",  # T: 60°, −0.5° (as tried on the stage)
                            "21I1 003720 000064",  # T: 4°/s, 1 s ramp (faster: overcurrent)
                            "00I0 FF0008", "01I0 FF0008", "00O1 2"]  # fast: gain 8 (the SEM PC's 4, doubled)
        assert link.session.stage_simulator.trackball_speed[0] == 2
        stage.set_trackball_speed(0).result(10)
        assert link.session.stage_simulator.received[-3:] == ["#00I0 FF0004", "#01I0 FF0004", "#00O1 0"]
        assert stage.trackball_speed == 0
        with pytest.raises(ValueError):
            stage.set_trackball_speed(3)
    finally:
        link.close()


def test_r_soft_limits_are_opened_at_start():
    """The SEM PC left R's lower soft limit at about 32°: a turn down below it is refused (E1); the
    start-up settings open R's limits to ±720°."""
    from easyebl.microscope.s3000 import to_pulses

    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=0.0)
    try:
        sim = link.session.stage_simulator
        sim.r_limits[1] = to_pulses("R", 32.0)
        stage = StageControl(link, polling=False)
        assert stage.started.result(10) is True
        assert sim.r_limits == [to_pulses("R", 720.0), to_pulses("R", -720.0)]
        stage.move({"R": 40.0}).result(60)
        assert stage.move({"R": 10.0}).result(60)["R"] == pytest.approx(10.0, abs=0.02)
        sim.r_limits[1] = to_pulses("R", 32.0)  # (someone set it back): refused again
        with pytest.raises(Exception, match="E1"):
            stage.move({"R": 40.0}).result(60) and stage.move({"R": 10.0}).result(60)
    finally:
        link.close()


def test_t_soft_limits_are_set_at_start():
    """The controller kept T's lower soft limit above 18°: T could not tilt down (E1).  The start-up
    settings set T's limits to −0.5° … 60°; T is signed (−0.25° reads back negative)."""
    from easyebl.microscope.s3000 import to_pulses
    from easyebl.microscope.stage import T_SOFT_LIMITS_DEG

    assert T_SOFT_LIMITS_DEG == (-0.5, 60.0)
    link = MicroscopeLink.simulated(command_delay_s=0.01, settle_error_um=0.0)
    try:
        sim = link.session.stage_simulator
        sim.t_limits[1] = to_pulses("T", 20.0)
        stage = StageControl(link, polling=False)
        assert stage.started.result(10) is True
        assert sim.t_limits == [to_pulses("T", 60.0), to_pulses("T", -0.5)]
        stage.move({"T": 25.0}).result(60)
        assert stage.move({"T": 5.0}).result(60)["T"] == pytest.approx(5.0, abs=0.02)
        assert stage.move({"T": -0.25}).result(60)["T"] == pytest.approx(-0.25, abs=0.02)
        assert stage.pulses["T"] < 0
        for bad in (-0.6, 60.5):  # outside the limits: refused before anything moves
            with pytest.raises(ValueError, match="soft limits"):
                stage.move({"T": bad}).result(60)
        with pytest.raises(ValueError, match="soft limits"):
            stage.move({"T": -1.0}, relative=True).result(60)
        assert stage.move({"T": 0.0}).result(60)["T"] == pytest.approx(0.0, abs=0.02)
    finally:
        link.close()


# ---------------------------------------------------------------- no answer: try again later
def test_a_read_with_no_answer_is_tried_again_after_the_wait(mic):
    link, sem, stage = mic
    sub = link.events.subscribe()
    sim = link.session.stage_simulator
    sim.faults.drop_stage_replies = 999  # silent: the dummy reads are not answered either
    with pytest.raises(StageRecovering, match="(?i)trying again in 0.6 s"):
        stage.refresh(("X",)).result(10)
    sim.faults.drop_stage_replies = 0
    assert stage.recovering is not None and link.stage_link.state == "connected"
    with pytest.raises(StageRecovering):  # moves and reads refused meanwhile
        stage.move({"X": 10.0}, relative=True)
    assert sem.set_contrast(345).result(10) == 345  # the SEM is not touched
    _wait(lambda: stage.recovering is None)  # the next try (by itself) was answered
    assert any("answering again" in e.message for e in sub.drain())
    assert link.stage_link.state == "connected"


def test_the_stage_link_is_not_connected_after_the_last_try(mic):
    link, sem, stage = mic
    link.session.stage_simulator.faults.drop_stage_replies = 999
    with pytest.raises(StageRecovering):
        stage.refresh(("Z",)).result(10)
    _wait(lambda: link.stage_link.state == "disconnected")
    assert "3 tries" in link.stage_link.error and stage.recovering is None
    assert link.state == "connected"  # the SEM's link is not affected
    link.session.stage_simulator.faults.drop_stage_replies = 0
    link.stage_link.reconnect().result(10)
    assert link.stage_link.state == "connected"
    stage.refresh().result(10)


def test_reconnect_forgets_a_retry_in_progress(mic):
    link, sem, stage = mic
    stage.recover_wait_s = 30.0
    link.session.stage_simulator.faults.drop_stage_replies = 999
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    link.session.stage_simulator.faults.drop_stage_replies = 0
    link.stage_link.reconnect().result(10)
    assert stage.recovering is None
    stage.refresh(("X",)).result(10)


def test_the_poller_skips_the_stage_while_waiting(mic):
    link, sem, stage = mic
    stage.recover_wait_s = 30.0
    link.session.stage_simulator.faults.drop_stage_replies = 999
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    stage.set_polling(True)
    n = len(link.session.stage_simulator.received)
    time.sleep(0.5)
    assert len(link.session.stage_simulator.received) == n


# ---------------------------------------------------------------- an answer held back, or lost
def test_answers_one_line_behind_are_brought_out_by_dummy_reads(mic):
    """As on 2026-12-16 after a move's end: every answer comes only with the next line.  Reads, moves and a
    reconnect go on without an error, no command is sent twice; in step again, no dummy reads are sent."""
    link, sem, stage = mic
    st, sim, port = link.session.stage, link.session.stage_simulator, link.session.stage_channel._transport
    st.ack_timeout = 0.3
    sub = link.events.subscribe()
    port.hold_back = True
    x0 = stage.refresh(("X",)).result(10)[0]["X"]
    assert st.behind
    n = len(sim.received)
    assert stage.move({"X": x0 + 300.0, "Z": 5000.0}).result(60)["X"] == pytest.approx(x0 + 300.0, abs=1.0)
    moves = [ln for ln in sim.received[n:] if "M0" in ln]
    assert len(moves) == len(set(moves))  # each leg's targets once
    st.behind, n = False, len(sim.received)
    assert link.stage_link.reconnect().result(10) is True
    assert sim.received[n:n + 2] == ["#10R1", "#10R1"] and st.behind  # in step before the start-up settings
    assert stage.started.result(20) is True
    stage.refresh().result(20)
    assert link.stage_link.state == "connected" and stage.recovering is None
    assert not [e for e in sub.drain() if e.kind == "error"]
    port.hold_back = False
    for _ in range(3):
        stage.refresh().result(10)
    n = len(sim.received)
    stage.refresh(("X",)).result(10)
    assert not st.behind and len(sim.received) == n + 1


def test_one_lost_answer_is_read_again_at_once(mic):
    link, sem, stage = mic
    link.session.stage_simulator.faults.drop_stage_replies = 1
    assert stage.refresh(("X",)).result(10)[0]["X"] is not None
    assert stage.recovering is None and link.stage_link.state == "connected"


def test_a_lost_acknowledgement_is_never_sent_again(mic):
    """The controller answers the dummy read but not the command: reported, the command is not repeated."""
    from easyebl.microscope.s3000 import ConnectionUncertain

    link, sem, stage = mic
    link.session.stage.ack_timeout = 0.3
    sim = link.session.stage_simulator
    n = len(sim.received)
    sim.faults.drop_stage_replies = 1
    with pytest.raises(ConnectionUncertain):
        link.session.stage.set_limit_mode("R", 1)
    assert [ln for ln in sim.received[n:] if "O2" in ln] == ["#10O2 1"]


# ---------------------------------------------------------------- polling during a move
def test_the_sem_and_the_stage_keep_polling_during_a_move(mic):
    """During a move: the stage's positions come live, the SEM's reads and settings go on, a second
    move is refused; STOP halts it, then S2."""
    link, sem, stage = mic
    stage.set_polling(True)
    sem.set_polling(True)
    x0 = stage.positions["X"]
    m = stage.move({"X": 4000.0}, relative=True)
    _wait(lambda: stage.moving)
    with pytest.raises(StageBusy):
        stage.move({"Y": 10.0}, relative=True)
    seen = set()
    n_sem = link.poller.reads
    f = sem.set_magnification(MAGNIFICATIONS[5])
    while not m.done():
        if stage.moving:
            seen.add(round(stage.positions["X"]))
        time.sleep(0.02)
    pos = m.result(1)
    assert f.done() and f.exception() is None
    assert len(seen) >= 3 and any(x0 + 100 < x < x0 + 3900 for x in seen)  # read while it moved
    assert link.poller.reads > n_sem  # the SEM's reads went on
    assert pos["X"] == pytest.approx(x0 + 4000.0, abs=1.0) and not stage.busy
    # STOP during a move: halted, then S2
    sim = link.session.stage_simulator
    m = stage.move({"X": 20000.0}, relative=True)
    _wait(lambda: stage.moving)
    n0 = len(sim.received)
    assert stage.stop().result(10) is True
    with pytest.raises((MotionError, concurrent.futures.CancelledError)):
        m.result(30)
    lines = sim.received[n0:]
    assert any("S0" in ln for ln in lines) and any("S2" in ln for ln in lines) and not stage.busy


def test_stop_goes_out_while_the_sem_is_busy(mic):
    link, sem, stage = mic
    m = stage.move({"X": 20000.0}, relative=True)
    _wait(lambda: stage.moving)
    slow = link.submit(lambda s: time.sleep(2.0), 0, "a slow SEM job")
    t = time.monotonic()
    stage.stop().result(5)
    assert time.monotonic() - t < 1.0 and not slow.done()
    with pytest.raises((MotionError, concurrent.futures.CancelledError)):
        m.result(15)
    slow.result(10)


# ---------------------------------------------------------------- not connected / reconnect
def test_a_port_that_cannot_be_opened_starts_not_connected_and_reconnects():
    """A port missing at start: the link exists, not connected (requests refused); Reconnect opens it
    in the same channel (here the second try of the opener succeeds)."""
    from easyebl.microscope.link import NotConnected
    from easyebl.microscope.s3000 import Session, TransportError

    tries = []

    def opener():
        tries.append(1)
        if len(tries) == 1:
            raise TransportError("could not open port 'COM99'")
        return FramedStagePort(SimulatedInstrument(SimOptions(stage_enabled=True)))

    sem_sim = SimulatedInstrument(SimOptions())
    s = Session.from_transports(sem_sim, None, stage_opener=opener)
    try:
        s.stage_channel.open()
    except TransportError:
        pass
    link = MicroscopeLink(s, "sim")
    link.stage_link = MicroscopeLink(s, "COM99", role="stage", events=link.events)
    try:
        assert link.state == "connected" and link.stage_link.state == "disconnected"
        assert "COM99" in link.stage_link.error
        stage = StageControl(link, polling=False)
        with pytest.raises(NotConnected):
            stage.started.result(10)
        assert link.stage_link.reconnect().result(10) is True and link.stage_link.state == "connected"
        _wait(lambda: stage.positions["X"] is not None)  # reconnected(): start-up settings, then the reads
        assert stage.started.result(10) is True
    finally:
        link.close()


def test_reconnect_any_time_reads_everything_again(mic):
    link, sem, stage = mic
    sim = link.session.simulator
    sim.sem["CONT"] = "1234"  # changed while easyEBL was not looking
    assert link.reconnect().result(10) is True
    _wait(lambda: sem.state.get("contrast") == 1234)
    n = len(link.session.stage_simulator.received)
    assert link.stage_link.reconnect().result(10) is True
    _wait(lambda: any("O2 1" in ln for ln in link.session.stage_simulator.received[n:]))
