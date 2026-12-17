"""Are markers predicted where they are?  The whole chain on a simulated microscope whose beam is scaled, sheared,
distorted and turned against the stage, and whose chip is turned on the stage: beam calibration (the grid's image), field
calibration (images at stage shifts), Global Align in one field, then the Local markers of fields far from it.  The
runner only knows what it measured; the truth is the simulator's."""
import math

import numpy as np
import pytest

from easyebl.litho.beamcal import BeamCalConfig
from easyebl.litho.coords import S3000_AXES, stage_rotation
from easyebl.litho.fieldcal import Condition, FieldCalConfig, FieldCalResult, measure_field_calibration
from easyebl.litho.height import ChipHeight
from easyebl.litho.runner import ScheduleRunner, SimulatedHardware
from easyebl.litho.schedule import Chip, ColumnSetting, Exposure, Schedule
from easyebl.litho.settings import FieldSize, StagePosition

ORIGIN = (6000.0, 6000.0)
SAMPLE, CUP = StagePosition("cal", 1000.0, 1000.0, role="calibration"), StagePosition("cup", 1500.0, 1500.0, role="faraday")
TEXTURE = StagePosition("tex", 9000.0, 9000.0)
POS = {p.name: p for p in (SAMPLE, CUP, TEXTURE)}
FAR = [(0.0, 0.0), (3000.0, 0.0), (3000.0, -2000.0), (-3000.0, 2500.0)]  # the fields' centres on the chip
MARK = 35.0  # the markers' distance from a field's centre, x and y

#: hidden beams, in a field of 100 µm: L (scale, shear), third-order distortion (1/µm²: 1e-6 → 0.35 µm at the
#: corner), rotation against the stage (mrad)
BEAMS = {
    "ideal": (np.eye(2), None, 0.0),
    "rotated": (np.eye(2), None, 60.0),
    "scaled": (np.diag([0.96, 0.88]), None, 25.0),
    "sheared": (np.array([[1.0, -0.03], [0.0, 1.0]]), None, 25.0),
    "everything": (np.array([[0.96, -0.02], [0.0, 0.88]]), (3e-6, 1.5e-6, -1e-6, 5e-7, 0, 0, 0, 0), 25.0),
    "everything, turned the other way": (np.array([[1.05, 0.025], [0.0, 0.93]]), (-2e-6, 1e-6, 0, 0, 1e-6, 0, 0, 0), -40.0),
}


def _rot(mrad):
    c, s = math.cos(mrad * 1e-3), math.sin(mrad * 1e-3)
    return np.array([[c, -s], [s, c]])


@pytest.fixture(scope="module")
def far_fields(tmp_path_factory):
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    f = lib.new_cell("F")
    f.add(gdstk.rectangle((-5, -5), (5, 5), layer=1))
    top = lib.new_cell("TOP")
    for x, y in FAR:
        top.add(gdstk.Reference(f, (x, y)))
    path = str(tmp_path_factory.mktemp("gds") / "far.gds")
    lib.write_gds(path)
    return path


def _microscope(beam):
    linear, cubic, mrad = BEAMS[beam]
    # the chip: turned by −20 mrad on the stage about its origin
    return SimulatedHardware(_rot(20.0), stage_to_beam=_rot(mrad) @ S3000_AXES.matrix, beam_linear=linear,
                             beam_cubic=cubic, pivot=ORIGIN, start=(5000.0, 5000.0), grid_at=((1000.0, 1000.0), 100.0))


def _calibrate(hw, image_fraction=1.0):
    """(field size, beam calibration, field calibration) measured on *hw* as the program does."""
    fs = FieldSize("f", 1000, 15.0, 0, BeamCalConfig(pixels=2000, max_rms_um=0.5, image_fraction=image_fraction),
                   FieldCalConfig(position="tex", settle_s=0.0, image_px=512))
    s = Schedule.from_ops([ColumnSetting(field_size="f")])
    log = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=[fs], on_event=lambda k, d: log.append(d.get("text", "")))
    assert r.run_beam_calibration() == "done", log[-5:]
    bc = r.beamcals[-1]
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=[fs], beamcals=[bc],
                       on_event=lambda k, d: log.append(d.get("text", "")))
    assert r.run_field_calibration(fs.fieldcal_config) == "done", log[-5:]
    return fs, bc, r.calibration


def _misses(hw, path, fs, bc, fc, markers):
    """How far (µm) each far field's Local marker was from its prediction, after a Global Align on *markers* of
    the first field; and the runner."""
    s = Schedule.from_ops([ColumnSetting(field_size="f"), Exposure(
        chip="A", path=path, layers=[1], field_placement="bbox", dose_uC_cm2=1.0, step_nm=200.0, global_align=True,
        global_markers=markers, local_align=True, local_markers=[(x + MARK, y - MARK) for x, y in FAR[1:]])],
        chips=[Chip("A", ORIGIN, height=ChipHeight("constant", 15.0, z_um=15000.0))])
    s[1].mode, s[3].mode, s[3].current_pa = "stored", "typed", 200.0
    log = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=[fs], beamcals=[bc], calibration=fc,
                       on_event=lambda k, d: log.append(d.get("text", "")))
    hw.measurements.clear()
    assert r.run(4) == "done", log[-6:]
    local = [(q, m) for q, m in hw.measurements if "local" in q.label]
    assert len(local) == len(FAR) - 1
    return [float(np.hypot(*(np.ravel(bc.to_bcs(m)) - np.ravel(bc.to_bcs(q.predicted_xcs))))) for q, m in local], r


X_MARKERS = [(-MARK, MARK), (MARK, MARK)]
DIAGONAL = [(-MARK, MARK), (MARK, -MARK)]


@pytest.mark.parametrize("beam", list(BEAMS))
def test_markers_of_far_fields_are_predicted(far_fields, beam):
    """Everything measured, nothing known: fields 3 – 4 mm (30 – 40 fields) away are predicted within 1 µm,
    whatever the beam."""
    hw = _microscope(beam)
    fs, bc, fc = _calibrate(hw)
    linear, _, mrad = BEAMS[beam]
    assert fc.rotation_mrad(S3000_AXES) == pytest.approx(mrad, abs=0.15)
    d = fc.diagnostics(S3000_AXES)  # every fault of the beam is taken out of the images: only a rotation is left
    assert abs(d["shear_mrad"]) < 0.3 and (d["scale_x"], d["scale_y"]) == pytest.approx((1.0, 1.0), abs=1e-3)
    assert (bc.sx, bc.sy, bc.shear) == pytest.approx((linear[0, 0], linear[1, 1], linear[0, 1]), abs=1e-3)
    for markers in (X_MARKERS, DIAGONAL):
        miss, _ = _misses(hw, far_fields, fs, bc, fc, markers)
        print(beam, np.round(miss, 2))
        assert max(miss) < 1.0, (beam, miss)


def test_a_beam_calibration_of_the_middle_of_the_field(far_fields):
    """The grid sample smaller than the field: the middle 80 % imaged.  The markers are predicted as well, and the field's
    edge – extrapolated – is right too."""
    hw = _microscope("everything")
    fs, bc, fc = _calibrate(hw, 0.8)
    assert hw.captures[0][0] == pytest.approx(80.0) and bc.field_um == pytest.approx(80.0)
    miss, _ = _misses(hw, far_fields, fs, bc, fc, DIAGONAL)
    edge = np.array([[-50, -50], [50, -50], [50, 50], [-50, 50], [0, 50], [50, 0]], float)
    off = np.hypot(*(np.atleast_2d(bc.to_bcs(edge)) - hw.beam.to_bcs(edge)).T)
    print("miss", np.round(miss, 3), "edge of the field", np.round(off, 4))
    assert max(miss) < 1.0 and off.max() < 0.1


def test_a_local_markers_offset_stays_with_its_field(far_fields):
    """The stage ends 10 µm from where it says in the Global Align field: every later field is off by that, each seen by its
    own Local marker.  Not carried over to the next field: the offset also depends on where the marker is in its field
    (S-3000, 2026-12-16: carried, the predictions were no better)."""
    hw = _microscope("rotated")
    fs, bc, fc = _calibrate(hw)
    real, slip = hw.move_stage, np.array([8.0, -6.0])
    first = []

    def move(x, y, z=None):
        out = real(x, y, z)
        if abs(x - ORIGIN[0]) < 50 and abs(y - ORIGIN[1]) < 50:  # the Global Align field
            first.append(1)
            hw.stage = hw.stage + slip
        return out

    hw.move_stage = move
    miss, r = _misses(hw, far_fields, fs, bc, fc, X_MARKERS)
    print("miss", np.round(miss, 2))
    assert first and miss == pytest.approx([10.0] * 3, abs=0.5)


def test_the_live_boxes_are_where_the_beam_is():
    """The order of the maps, XCS → L → distortion → B⁻¹ → + stage: every point of the field (the green box) and of a
    scan (the red one) drawn where the simulated beam really is on the stage."""
    from easyebl.litho.module.view import _beam_square, _beam_to_stage

    for beam in BEAMS:
        hw = _microscope(beam)
        _, bc, fc = _calibrate(hw)
        hw.move_stage(5000.0, 7000.0)
        binv = np.linalg.inv(stage_rotation(fc.stage_to_beam, S3000_AXES))

        def true(xcs):
            return hw.beam.to_bcs(xcs) @ np.linalg.inv(hw.B).T + hw.stage

        u = np.linspace(-45.0, 45.0, 7)
        xcs = np.array(np.meshgrid(u, u)).reshape(2, -1).T
        off = np.hypot(*(_beam_to_stage(xcs, hw.stage, binv, bc) - true(xcs)).T)
        assert off.max() < 0.06, (beam, off.max())
        sq = np.array([[-50, -50], [50, -50], [50, 50], [-50, 50], [-50, -50]], float)
        assert np.abs(_beam_square(hw.stage, 50.0, binv, bc) - true(sq)).max() < 0.1, beam


def test_a_wrong_beam_calibration_does_not_turn_the_prediction(far_fields):
    """As on the S-3000 at ×40 (2026-12-16): the beam calibration in force has a wrong shear (a poor fit).  The field
    calibration measured through it still gives the rotation of the scan's X, so with Global markers side by side far
    fields are predicted; the nearest rotation, used before, is off by half the shear error × the distance."""
    from dataclasses import replace

    hw = _microscope("scaled")
    fs, bc, _ = _calibrate(hw)
    wrong = replace(bc, shear=bc.shear - 0.015)
    cond = Condition(1000.0, None, 15.0, "f")
    fc = measure_field_calibration(hw, fs.fieldcal_config, (TEXTURE.x, TEXTURE.y), cond, axes=S3000_AXES, beamcal=wrong)
    assert fc.rotation_mrad(S3000_AXES) == pytest.approx(25.0, abs=0.15)
    new, _ = _misses(hw, far_fields, fs, wrong, fc, X_MARKERS)
    u, _, v = np.linalg.svd(fc.stage_to_beam)
    old, _ = _misses(hw, far_fields, fs, wrong, FieldCalResult(u @ v, cond, 100.0, (0, 0), 0.0, 9), X_MARKERS)
    print("new", new, "old", old)
    assert max(new) < 5.0 and max(old) > 25.0  # (the markers' own offsets in their fields still go through it)
