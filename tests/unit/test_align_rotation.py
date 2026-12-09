"""Align Rotation (easyebl.imaging.align_rotation) on a simulated rig."""
import math

import numpy as np
import pytest

from easyebl.imaging.align_rotation import AlignCancelled, SimulatedRig, align_rotation

C, F = (60000.0, 25000.0), (62000.0, 31000.0)  # the Stage center, the Faraday cup as recorded


def _rot(deg):
    t = math.radians(deg)
    return np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])


def _rig(r_deg, r_sign=1, aligned=0.0, **kw):
    """R at *r_deg*; the cup is where recorded with R at *aligned*; the stage a little off the cup."""
    cup = np.asarray(C) + _rot(-r_sign * aligned) @ (np.asarray(F) - C)  # on the sample (as it lies at R = 0)
    now = np.asarray(C) + _rot(r_sign * r_deg) @ (cup - C)
    return SimulatedRig(tuple(cup), axis=C, stage_xy=now + np.array([3.0, -2.0]), r_deg=r_deg, r_sign=r_sign, **kw)


def _turns(rig):
    return [c[1] for c in rig.calls if c[0] == "rotate"]


@pytest.mark.parametrize("true_dir, guess, turned", [(1, 1, 2.0), (-1, 1, 2.0), (1, -1, -3.0), (-1, -1, 1.5)])
def test_turns_r_until_the_cup_is_where_recorded(true_dir, guess, turned):
    """The cup in view (not centred) after the sample turned by *turned*° about the Stage center: centred from
    an image, R turned back – the R direction tried both ways when the cup is not where the remembered one
    puts it."""
    rig = _rig(turned, true_dir)
    out = align_rotation(rig, F, C, r_direction=guess)
    assert out["r_direction"] == true_dir and out["arc_um"] < 100.0 and out["miss_um"] < 100.0
    assert abs(out["left_deg"]) < 0.01 and abs(out["radial_um"]) < 1.0  # (the simulated R lands exactly)
    assert out["turned_deg"] == pytest.approx(-true_dir * turned, abs=0.01)  # (in stage X / Y)
    assert abs(math.remainder(rig.r_deg, 360.0)) < 0.01 and np.hypot(*(rig.stage - F)) < 1.0
    assert len(_turns(rig)) == (1 if guess == true_dir else 2)


def test_reports_what_a_turn_cannot_fix():
    """The cup farther from the Stage center than recorded: turned to the right angle, the distance reported."""
    real = (62040.0, 31120.0)  # the cup itself sits 126 µm farther out
    rig = SimulatedRig(real, axis=C)
    out = align_rotation(rig, F, C)
    assert out["radial_um"] == pytest.approx(math.hypot(2040.0, 6120.0) - math.hypot(2000.0, 6000.0), abs=1.0)
    assert abs(out["left_deg"]) < 0.01
    # no cup in view, and not clicked: nothing turned
    rig = SimulatedRig(F, axis=C, stage_xy=(70000.0, 30000.0))
    with pytest.raises(AlignCancelled):
        align_rotation(rig, F, C)
    assert not _turns(rig)


def test_turns_across_zero_the_short_way():
    """R at 358.5°, aligned at 0.5°: one +2° turn across 0° (R is endless), done."""
    rig = _rig(358.5, aligned=0.5)
    out = align_rotation(rig, F, C)
    assert _turns(rig) == [pytest.approx(0.5, abs=0.003)]
    assert out["turned_deg"] == pytest.approx(2.0, abs=0.003) and abs(out["left_deg"]) < 0.01


def test_within_100_um_at_the_cup_is_enough():
    """The cup 0.8° off (88 µm at its 6.3 mm from the Stage center): no turn at all; 1° off (110 µm): one."""
    rig = _rig(0.8)
    out = align_rotation(rig, F, C)
    assert not _turns(rig) and "within 100 µm" in out["stopped"]
    assert out["arc_um"] == pytest.approx(math.radians(0.8) * math.hypot(2000.0, 6000.0), rel=0.01)
    assert out["miss_um"] < 100.0
    rig = _rig(1.0)
    out = align_rotation(rig, F, C)
    assert len(_turns(rig)) == 1 and out["miss_um"] < 1.0


def test_stops_when_a_turn_does_not_help():
    """R always lands 1.5° past its target (166 µm at the cup): the second turn is no better than the first –
    stopped there; landing 0.5° past (55 µm) is good enough after one turn."""
    rig = _rig(10.0, aligned=5.0, r_errors=[1.5] * 6, view_um=300.0)  # (in view: a field is ~500 µm)
    out = align_rotation(rig, F, C)
    assert len(_turns(rig)) == 2 and "closer" in out["stopped"]
    assert out["left_deg"] == pytest.approx(-1.5, abs=0.01)
    rig = _rig(10.0, aligned=5.0, r_errors=[0.5] * 6)
    out = align_rotation(rig, F, C)
    assert len(_turns(rig)) == 1 and "within 100 µm" in out["stopped"]


def test_without_a_picoammeter_the_wrong_way_is_found_by_the_image():
    """No picoammeter: the cups are not checked by their current – a wrong R direction still shows (the cup is
    not in the image where the turn should put it)."""
    rig = _rig(2.0, -1, current_a=None)
    out = align_rotation(rig, F, C, r_direction=1)
    assert out["r_direction"] == -1 and abs(out["left_deg"]) < 0.01 and len(_turns(rig)) == 2
