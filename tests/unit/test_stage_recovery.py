"""A stage read with no response: the relay is switched off and the read checked again (at once,
then every recover_wait_s), up to recover_checks checks before the link is uncertain."""
import time

import pytest

from easyebl.microscope import POLL, MicroscopeLink, SEMControl, StageControl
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


def _sent(link, start):
    return [t for t in link.session.simulator.received[start:]]


def _wait(cond, timeout=10.0):
    t = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < t, "timed out"
        time.sleep(0.02)


def test_a_lost_read_is_checked_again_at_once_after_the_relay_was_off(mic):
    link, sem, stage = mic
    sub = link.events.subscribe()
    n = len(link.session.simulator.received)
    link.session.simulator.faults.drop_stage_replies = 1
    pos = stage.refresh(("X",)).result(10)
    assert pos[0]["X"] is not None and link.state == "connected" and stage.recovering is None
    # one try, relay off, then the check – never two reads back to back
    assert _sent(link, n) == ["#STAGE ON", "#00R3", "#STAGE OFF", "#STAGE ON", "#00R3", "#STAGE OFF"]
    msgs = [e.message for e in sub.drain() if e.kind == "stage" and e.message]
    assert any("relay switched off" in m for m in msgs) and any("recovered" in m for m in msgs)


def test_a_failed_check_waits_with_the_sem_still_working_then_recovers(mic):
    link, sem, stage = mic
    link.session.simulator.faults.drop_stage_replies = 2  # the read and the first check
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    assert link.state == "connected"
    failed, left = stage.recovering
    assert failed == 1 and 0 < left <= 0.6
    assert "retrying (2/3)" in stage.recovery_text()
    with pytest.raises(StageRecovering):  # a move is refused meanwhile
        stage.move({"X": 100.0})
    with pytest.raises(StageRecovering):  # so is a read before the check is due
        stage.refresh(("X",)).result(10)
    assert link.submit(lambda s: s.sem.read("MAG"), POLL, "read").result(10)  # the SEM still answers
    t0 = stage.t_read["X"]
    _wait(lambda: stage.recovering is None)  # the check runs by itself after the wait
    _wait(lambda: stage.t_read["X"] != t0)
    assert link.state == "connected"
    stage.move({"X": stage.positions["X"] + 10.0}, approach=False).result(20)


def test_the_link_is_uncertain_after_the_last_check_fails(mic):
    link, sem, stage = mic
    link.session.simulator.faults.drop_stage_replies = 4  # the read and all three checks
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    _wait(lambda: link.state == "uncertain", timeout=15)
    assert stage.recovering is None and "3 checks" in link.session.stage.uncertain
    assert link.session.stage.retries == 0  # nothing was resent back to back
    link.resync()
    assert link.state == "connected"
    assert stage.refresh(("X",)).result(10)[0]["X"] is not None


def test_resync_forgets_a_recovery_in_progress(mic):
    link, sem, stage = mic
    stage.recover_wait_s = 30.0
    link.session.simulator.faults.drop_stage_replies = 2
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    assert stage.recovering is not None
    link.resync()
    assert stage.recovering is None
    assert stage.refresh(("X",)).result(10)[0]["X"] is not None


def test_the_poller_skips_the_stage_while_waiting(mic):
    link, sem, stage = mic
    stage.recover_wait_s = 30.0
    link.session.simulator.faults.drop_stage_replies = 2
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    task = link.poller.task("stage X/Y")
    assert not task.is_enabled()
    stage.clear_recovery()
    stage.set_polling(True)
    assert task.is_enabled()


def test_the_sem_not_answering_stage_off_is_a_failed_check_too(mic):
    """Seen on the S-3000: a stage read gets no reply, and the SEM – still relaying it – does not answer
    the #STAGE OFF after it either.  That is one failed check (the SEM's side resynchronised quietly,
    the next check after the wait), not the link uncertain at once; the check then recovers."""
    link, sem, stage = mic
    link.session.sem.timeouts.by_command["#STAGE"] = 0.3
    sub = link.events.subscribe()
    faults = link.session.simulator.faults
    faults.drop_stage_replies, faults.sem_silent_after_stage_drop = 1, 1
    n = len(link.session.simulator.received)
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    assert link.state == "connected" and link.session.sem.uncertain is None
    assert stage.recovering[0] == 1  # one failed check, the next one after the wait
    assert _sent(link, n) == ["#STAGE ON", "#00R3", "#STAGE OFF"]  # no check back to back
    assert link.submit(lambda s: s.sem.read("MAG"), POLL, "read").result(10)  # the SEM answers again
    msgs = [e.message for e in sub.drain() if e.kind == "stage" and e.message]
    assert any("SEM did not answer either" in m for m in msgs)
    _wait(lambda: stage.recovering is None)  # the check: #STAGE ON (afresh), the read, #STAGE OFF
    assert link.state == "connected" and _sent(link, n)[3:7] == ["R MAG", "#STAGE ON", "#00R3", "#STAGE OFF"]


def test_the_sem_silent_on_every_check_ends_uncertain(mic):
    """The stage and the SEM silent on the read and on every check: uncertain after the last check."""
    link, sem, stage = mic
    link.session.sem.timeouts.by_command["#STAGE"] = 0.3
    faults = link.session.simulator.faults
    faults.drop_stage_replies, faults.sem_silent_after_stage_drop = 3, 3
    with pytest.raises(StageRecovering):
        stage.refresh(("X",)).result(10)
    _wait(lambda: link.state == "uncertain", timeout=15)
    assert stage.recovering is None and "3 checks" in link.session.stage.uncertain


def test_the_sem_not_answering_an_answered_read_is_uncertain_at_once(mic):
    """The read answered but #STAGE OFF not: a real SEM problem – the usual handling (uncertain at once)."""
    link, sem, stage = mic
    link.session.sem.timeouts.by_command["#STAGE"] = 0.3
    link.session.simulator.faults.drop_next_reply = 0
    orig = link.session.sem.stage_control

    def off_silent(on):
        if not on:
            link.session.simulator.faults.drop_next_reply = 1
        return orig(on)

    link.session.sem.stage_control = off_silent
    with pytest.raises(Exception):
        stage.refresh(("X",)).result(10)
    assert link.state == "uncertain" and stage.recovering is None
