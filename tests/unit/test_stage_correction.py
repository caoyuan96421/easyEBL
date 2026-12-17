"""The periodic error of the X / Y drives, corrected in the stage control."""
import numpy as np
import pytest

from easyebl.microscope import MicroscopeLink, StageBusy, StageControl
from easyebl.microscope.correction import AxisCorrection, StageCorrection, convert

#: as measured on the S-3000 (2026-12-16)
REAL = StageCorrection({"X": AxisCorrection(((1000.0, 4.24, 3.74), (500.0, -3.46, -0.28), (1000 / 3, -0.78, -0.18))),
                        "Y": AxisCorrection(((1000.0, 3.12, 1.12),))}, "2026-12-16", "test")


@pytest.fixture
def stage():
    link = MicroscopeLink.simulated(command_delay_s=0.01)
    s = StageControl(link, polling=False)
    s.refresh().result(10)
    yield s
    link.close()


def test_there_and_back():
    for a in "XY":
        c = REAL.axes[a]
        for v in np.random.default_rng(1).uniform(0, 80000, 300):
            assert c.true(c.encoder(v)) == pytest.approx(v, abs=1e-5)
            assert abs(c.error(v)) <= c.largest_um() + 0.05
            assert c.error(v + 7000.0) == pytest.approx(c.error(v), abs=1e-6)  # the same at every turn
    assert 7.0 < REAL.axes["X"].largest_um() < 10.0 and "X up to" in REAL.describe()
    again = StageCorrection.from_dict(REAL.to_dict())
    assert again == REAL and again.true("Z", 5.0) == 5.0 and not StageCorrection() and StageCorrection.from_dict(None) == StageCorrection()
    p = convert("X", 64000.0, None, REAL)
    assert p == REAL.true("X", 64000.0) and convert("X", p, REAL, None) == pytest.approx(64000.0, abs=1e-5)


def test_nonsense_is_refused():
    for waves in (((0.0, 1.0, 1.0),), ((1000.0, 60.0, 0.0),), ((10.0, 3.0, 0.0),), ((1000.0, float("nan"), 0.0),)):
        with pytest.raises(ValueError):
            AxisCorrection(waves)
    with pytest.raises(ValueError):
        StageCorrection({"Z": AxisCorrection()})


def test_moves_end_at_the_true_position(stage):
    assert stage.correction is None and not stage.correcting
    stage.set_correction(REAL)
    raw = dict(stage.positions)
    assert not stage.correcting and stage.positions == raw  # known, but not used until switched on
    stage.move({"X": 5400.0, "Y": 4300.0}).result(30)
    stage.move({"X": 5321.0, "Y": 4287.0}).result(30)
    assert stage.encoder["X"] == pytest.approx(5321.0, abs=1.0) and stage.positions["X"] == stage.encoder["X"]
    stage.set_correcting(True)
    assert stage.positions["X"] == pytest.approx(REAL.true("X", stage.encoder["X"])) != stage.encoder["X"]
    for x, y in ((5321.0, 4287.0), (6250.0, 4010.0), (4780.5, 5555.5)):
        pos = stage.move({"X": x, "Y": y}).result(30)
        assert (pos["X"], pos["Y"]) == pytest.approx((x, y), abs=1.0)  # true (the stage settles within 1 µm) …
        for a in "XY":  # … where the encoder reads this
            assert stage.encoder[a] == pytest.approx(REAL.encoder(a, pos[a]), abs=1e-4)
    z = stage.positions["Z"]
    pos = stage.move({"X": 250.0}, relative=True).result(30)
    assert pos["X"] == pytest.approx(5030.5, abs=2.0) and pos["Z"] == z
    sent = []
    move = stage.link.session.stage.move
    stage.link.session.stage.move = lambda p, **kw: (sent.append(dict(p)), move(p, **kw))[1]
    stage.move({"X": pos["X"] + 0.4}).result(30)  # within 1 µm of the true position: stays
    assert not sent
    stage.move({"X": 5500.0, "Y": 5000.0}).result(30)
    from easyebl.microscope.s3000 import to_pulses
    assert [p["X"] for p in sent] == [to_pulses("X", REAL.encoder("X", v)) for v in (5500.0 - stage.backlash_um, 5500.0)]
    stage.set_correcting(False)
    assert stage.positions["X"] == stage.encoder["X"]


def test_not_switched_while_the_stage_moves(stage):
    stage.set_correction(REAL)
    f = stage.move({"X": stage.positions["X"] + 900.0})
    with pytest.raises(StageBusy):
        stage.set_correcting(True)
    f.result(30)
    stage.set_correcting(True)


def test_the_settings_keep_it(tmp_path):
    from easyebl.microscope.bundle import open_bundle
    from easyebl.microscope.settings import MicroscopeSettings

    s = MicroscopeSettings(path=str(tmp_path / "m.json"), stage_correction=REAL.to_dict())
    s = MicroscopeSettings.load(s.save())
    b = open_bundle("sim", settings=s)
    try:
        assert b.stage.correction == REAL and not b.stage.correcting  # off unless switched on
    finally:
        b.close()
    s.stage_correcting = True
    b = open_bundle("sim", settings=s)
    try:
        assert b.stage.correcting
    finally:
        b.close()
    s.stage_correction = {"axes": {"X": [[0, 1, 1]]}}  # nonsense: not used, the program starts
    b = open_bundle("sim", settings=s)
    try:
        assert b.stage.correction is None and not b.stage.correcting
    finally:
        b.close()
