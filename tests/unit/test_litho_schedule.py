"""Lithography module: coordinate maps, chips / exposures, marker assignment, plan, runner, field
sizes, the calibration sample (Z_cal), chip heights as WD2, field and beam calibration,
settings, demo files."""
import json
import math

import numpy as np
import pytest

from easyebl.litho.beamcal import BeamCalConfig, BeamCalibration
from easyebl.litho.coords import (S3000_AXES, ChipTransform, FieldMap, StageAxes, check_field, fit_chip,
                                  linear_params, stage_rotation)
from easyebl.litho.fieldcal import (Condition, FieldCalConfig, FieldCalError, FieldCalResult, fit_stage_to_beam,
                                    measure_field_calibration, phase_correlation, shift_pattern)
from easyebl.litho.geometry import Pattern, rectangle
from easyebl.litho.height import ChipHeight, fit_plane, z_problem
from easyebl.litho.runner import ScheduleRunner, SimulatedHardware, StageError
from easyebl.litho.schedule import (FIXED_STEPS, FieldCalibrationStep, FieldSetting, BeamCalibrationStep, BeamCurrentStep, Chip, ColumnSetting, Exposure, PatternLibrary,
                                    Schedule, ScheduleError, assign_markers, dose_readout, exposure_fields,
                                    FIELD0_NAME, find_beamcal, plan)
from easyebl.litho.settings import FieldSize, LithoSettings, StagePosition

CAL = FieldCalConfig(settle_s=0.0)
ORIGIN = (5000.0, 5000.0)
#: the tests' field sizes: ×1000 → 100 µm on the simulator (100 mm at ×1), ×2000 → 50 µm
SIZES = [FieldSize("100 µm", 1000, 15.0), FieldSize("50 µm", 2000, 15.0)]
#: the calibration sample (Z_cal: 15000 µm – the simulator's Z – from the field sizes' nominal 15 mm)
CALS = StagePosition("Calibration sample", 1000.0, 1000.0, role="calibration")
Z_CAL = 15000.0
#: the Faraday cup: the stage is parked there when a run finishes
CUP = StagePosition("Faraday cup", 3000.0, 1000.0, role="faraday")
POS = {CALS.name: CALS, CUP.name: CUP}
N_FIXED = len(FIXED_STEPS)  # Column setting, Beam calibration, Field calibration, Measure beam current: the first steps


def _schedule(*ops, fs="100 µm", current_pa=100.0, measure=False, **kw) -> Schedule:
    """A schedule at field size *fs* (its first Column setting) with the Measure beam current step
    skipped at the beam current *current_pa* (*measure*: not skipped)."""
    ops = list(ops)
    if not ops or not isinstance(ops[0], ColumnSetting):
        ops.insert(0, ColumnSetting())
    ops[0].field_size = fs
    s = Schedule.from_ops(ops, **kw)
    s[3].mode, s[3].current_pa = ("centre" if measure else "typed"), current_pa
    _focused(s)
    return s


def _focused(s: Schedule) -> Schedule:
    """Every chip of *s* without a focus: in focus at WD 15 mm at Z_cal (the simulator's)."""
    for c in s.chips:
        if c.height.mode == "constant" and c.height.wd_mm is None:
            c.height = ChipHeight("constant", 15.0, z_um=Z_CAL)
    return s


def _beam_cfg(cfg: BeamCalConfig, sizes=None) -> None:
    """How every field size of *sizes* (None: SIZES) measures its beam calibration (set back after the test)."""
    for f in SIZES if sizes is None else sizes:
        f.beamcal_config = cfg


@pytest.fixture(autouse=True)
def _default_beam_configs():
    yield
    for f in SIZES:
        f.beamcal_config = BeamCalConfig()


def _calibrated(bc=None, mag=1000, b=None, fs="100 µm", **extra) -> dict:
    """Runner keywords for a run after the fixed steps (``run(N_FIXED)``): the field sizes, the calibration
    sample, a beam calibration (default the identity: the nominal beam) and the field size's field
    calibration (default the nominal rotation)."""
    bc = bc or BeamCalibration(condition=Condition(float(mag), None, 15.0, fs))
    cal = FieldCalResult(S3000_AXES.matrix if b is None else b, Condition(float(mag), None, 15.0, fs), 100_000.0 / mag,
                         (0.0, 0.0), 0.0, 9, beamcal_id=bc.id)
    out = dict(beamcals=[bc], calibration=cal, positions=dict(POS), field_sizes=SIZES)
    out.update(extra)
    return out


def _runnable(s: Schedule, bc=None) -> dict:
    """Make the fixed steps of *s* runnable on the simulator (a stored beam calibration *bc*, no focus
    prompt); returns the runner keywords."""
    s[1].mode = "stored"
    fs = next(f for f in SIZES if f.name == s.field_size)
    bc = bc or BeamCalibration(condition=Condition(float(fs.magnification), None, 15.0, fs.name))
    cal = FieldCalResult(S3000_AXES.matrix, Condition(float(fs.magnification), None, 15.0, fs.name),
                         100_000.0 / fs.magnification, (0.0, 0.0), 0.0, 9, beamcal_id=bc.id)
    return dict(positions=POS, beamcals=[bc], field_sizes=SIZES, calibration=cal)


def _rot(deg, s=1.0):
    t = math.radians(deg)
    return s * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])


@pytest.fixture
def frac_gds(tmp_path):
    """TOP places F1 at (0, 0) and F2 (cell origin at its lower left) twice, at x = 100 and 200."""
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    f1 = lib.new_cell("F1")
    f1.add(gdstk.rectangle((-40, -40), (40, 40), layer=1))
    f1.add(gdstk.rectangle((10, 10), (20, 20), layer=2))
    f2 = lib.new_cell("F2")
    f2.add(gdstk.rectangle((0, 0), (40, 80), layer=1))
    top = lib.new_cell("TOP")
    top.add(gdstk.Reference(f1, (0, 0)))
    top.add(gdstk.Reference(f2, (100, -40), columns=2, rows=1, spacing=(100, 0)))
    path = tmp_path / "frac.gds"
    lib.write_gds(str(path))
    return str(path)


@pytest.fixture
def demo(tmp_path):
    from easyebl.litho.demo import make_demo_files

    return make_demo_files(str(tmp_path / "demo"))


# ====================================================================== coordinate maps
def test_chip_transform_and_global_fit():
    g = ChipTransform.nominal(ORIGIN, S3000_AXES)
    assert np.allclose(g.to_scs([10.0, 20.0]), [4990.0, 5020.0])  # X mirrored
    assert np.allclose(g.to_ccs(g.to_scs([[3.0, 4.0]])), [[3.0, 4.0]]) and not g.measured
    # 2 markers: rotation + scale + shift on top of the stage mirror
    true = ChipTransform(_rot(0.3, 1.002) @ S3000_AXES.matrix, (5003.0, 4998.0))
    ccs = np.array([[-45.0, -45.0], [45.0, 45.0]])
    t, res = fit_chip(ccs, true.to_scs(ccs), S3000_AXES)
    assert np.allclose(t.linear, true.linear) and np.allclose(t.offset, true.offset) and t.measured
    assert t.rms_um is None and np.allclose(res, 0, atol=1e-9)
    p = linear_params(t.correction(S3000_AXES))
    assert p["rotation_mrad"] == pytest.approx(math.radians(0.3) * 1e3) and p["scale"] == pytest.approx(1.002)
    # 4 markers: affine (stretch, shear) and a residual
    true = ChipTransform(np.array([[-1.001, 0.002], [0.0005, 0.998]]), (10.0, 20.0))
    ccs = np.array([[-40.0, -40.0], [40.0, -40.0], [40.0, 40.0], [-40.0, 40.0]])
    t, _ = fit_chip(ccs, true.to_scs(ccs), S3000_AXES)
    assert np.allclose(t.linear, true.linear) and t.rms_um == pytest.approx(0.0, abs=1e-9)
    assert ChipTransform.from_dict(t.to_dict()).to_dict() == t.to_dict()
    with pytest.raises(ValueError):
        fit_chip([[0, 0]], [[0, 0]], S3000_AXES)
    with pytest.raises(ValueError):
        fit_chip([[0, 0], [0, 0]], [[0, 0], [1, 1]], S3000_AXES)


def test_stage_rotation_drops_scale_and_shear():
    b = np.diag([1.006, 0.994]) @ _rot(0.4) @ S3000_AXES.matrix  # (the beam calibration's) scale and stretch go, the rotation stays
    r = stage_rotation(b, S3000_AXES)
    assert np.allclose(r @ S3000_AXES.matrix @ (r @ S3000_AXES.matrix).T, np.eye(2))  # a pure rotation
    assert linear_params(r @ S3000_AXES.matrix)["rotation_mrad"] == pytest.approx(math.radians(0.4) * 1e3, abs=2e-3)
    assert np.allclose(stage_rotation(S3000_AXES.matrix, S3000_AXES), S3000_AXES.matrix)


def test_field_map_chain_and_beam_calibration():
    g = ChipTransform.nominal(ORIGIN, S3000_AXES)
    b = S3000_AXES.matrix
    fm = FieldMap.make(g, (100.0, 0.0), stage=(4900.0, 5000.0), b=b)
    assert fm.is_identity()  # nominal everything, stage at the field centre: FCS = BCS = XCS
    fm = FieldMap.make(g, (100.0, 0.0), stage=(4900.5, 5000.0), b=b, delta=(0.0, 0.25))
    assert np.allclose(fm.to_bcs([0.0, 0.0]), b @ [-0.5, 0.25])  # the stage read back 0.5 µm off, δ in SCS
    bc = BeamCalibration(sx=1.01, sy=0.99, shear=0.002, k=1e-6)
    fm = FieldMap(np.eye(2), (0.0, 0.0), bc)
    x = np.array([[30.0, -20.0], [0.0, 0.0]])
    assert np.allclose(bc.to_bcs(fm.apply(x)), x, atol=1e-3)
    pat = Pattern([rectangle(-45, -45, 45, 45)])
    assert check_field(pat, FieldMap(), 100.0).ok
    short = FieldMap(np.eye(2), (0.0, 0.0), BeamCalibration(sy=0.88))  # the beam reaches less far in y
    assert not check_field(pat, short, 100.0).ok and check_field(pat, fm, 100.0).ok


# ====================================================================== schedule model
def test_exposure_fields_centres_and_offset(frac_gds):
    lib = PatternLibrary()
    e = Exposure(chip="c", path=frac_gds, field_placement="bbox", offset=(1000.0, 0.0))
    f = exposure_fields(e, lib)
    assert [x.cell for x in f] == ["F1", "F2", "F2"]
    assert [x.centre_gds for x in f] == [(0.0, 0.0), (120.0, 0.0), (220.0, 0.0)]  # bounding-box centres
    assert f[1].centre_ccs == (1120.0, 0.0)
    pat = lib.get(f[1].spec(e))  # FCS: centred on the field centre
    assert pat.bbox == pytest.approx((-20.0, -40.0, 20.0, 40.0))
    e.field_placement = "centre"
    f = exposure_fields(e, lib)
    assert [x.centre_gds for x in f] == [(0.0, 0.0), (100.0, -40.0), (200.0, -40.0)]  # the cells' origins
    assert lib.get(f[1].spec(e)).bbox == pytest.approx((0.0, 0.0, 40.0, 80.0))
    e.layers = [(2, 0)]
    assert [x.cell for x in exposure_fields(e, lib)] == ["F1"]  # only F1 has layer 2
    a = Exposure(chip="c", global_align=True, global_markers=[(10.0, 10.0), (30.0, 30.0)])
    (only,) = exposure_fields(a, lib)
    assert a.alignment_only and only.centre_ccs == (20.0, 20.0)


def test_the_field_is_centred_on_the_whole_cell(tmp_path):
    """BEAMER export: the field's centre is where the cell is placed + the middle of its bounding box, with all
    its layers whatever is written; turned with a turned cell; also where the cell's shapes start off its origin."""
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    f1 = lib.new_cell("Field_0001")
    f1.add(gdstk.rectangle((0, 40), (500, 460), layer=1), gdstk.rectangle((443, 443), (457, 457), layer=2))
    part = lib.new_cell("Field_0002")  # partly filled: empty up to its shapes
    part.add(gdstk.rectangle((1410, 2250), (2060, 3000), layer=2))
    top = lib.new_cell("Field_Root")
    top.add(gdstk.Reference(f1, (-250, -250)), gdstk.Reference(f1, (1000, 0), rotation=math.pi / 2),
            gdstk.Reference(part, (1940, -4000)))
    path = str(tmp_path / "beamer.gds")
    lib.write_gds(path)
    e = Exposure(chip="C", path=path, offset=(10.0, 0.0))
    assert e.field_placement == "lower_left"
    for layers in (None, [2]):  # (layer 2 alone: the same centres)
        e.layers = layers
        assert np.allclose([x.centre_ccs for x in exposure_fields(e)], [(10.0, 0.0), (760.0, 250.0), (3685.0, -1375.0)])
    e.field_placement = "bbox"  # … the bounding box of layer 2
    assert np.allclose(exposure_fields(e)[0].centre_ccs, (210.0, 200.0))
    with pytest.raises(ScheduleError, match="placement"):
        Exposure(field_placement="corner")
    # the markers around the chip's centre are in that field: aligned and written at one stage position
    e = Exposure(chip="C", path=path, global_align=True, global_markers=[(-200, -200), (200, -200), (-200, 200)])
    top.remove(*top.references[1:])
    lib.remove(part)  # (else a top-level cell of its own)
    lib.write_gds(path)
    s = _schedule(e, fs="500 µm", chips=[Chip("C", ORIGIN, ChipHeight("constant", 15.0, z_um=Z_CAL))])
    hw = SimulatedHardware(_rot(-1.0), pivot=ORIGIN, start=ORIGIN, magnification=180)  # the view: 556 µm
    kw = _calibrated(mag=180, fs="500 µm")
    kw["field_sizes"] = [FieldSize("500 µm", 180, 15.0)]
    r = ScheduleRunner(s, hw, **kw)
    assert r.run(N_FIXED) == "done" and len(hw.exposures) == 1
    assert [c[1:3] for c in hw.calls if c[0] == "move"] == [ORIGIN, (CUP.x, CUP.y)]  # the field, then parked
    p = plan(s, 100_000.0, S3000_AXES, field_sizes=kw["field_sizes"])[N_FIXED]
    assert p.fields[0].target == pytest.approx(ORIGIN)
    # files: the choice kept; one from before it: the checkbox it had
    d = e.to_dict()
    assert Exposure.from_dict(d).field_placement == "lower_left" and "cell_origin" not in d
    del d["field_placement"]
    assert Exposure.from_dict(dict(d, cell_origin=False)).field_placement == "bbox"
    assert Exposure.from_dict(dict(d, cell_origin=True)).field_placement == "centre"


def test_marker_assignment(frac_gds):
    lib = PatternLibrary()
    e = Exposure(chip="c", path=frac_gds, field_placement="bbox", global_align=True, global_markers=[(110.0, -30.0), (130.0, 30.0)],
                 local_align=True, local_markers=[(-40.0, 40.0), (115.0, 0.0), (240.0, 0.0), (500.0, 0.0),
                                                  (210.0, 5.0)])
    f = exposure_fields(e, lib)
    a = assign_markers(f, e, 100.0)
    assert a.global_field == 1 and a.order == [1, 0, 2]  # the Global Align field first
    assert a.local == {0: (-40.0, 40.0), 2: (210.0, 5.0)}  # nearest wins, the global field takes none
    assert a.marker_field == [0, None, None, None, 2]
    w = "\n".join(a.warnings)
    assert "only in the Global Align field" in w and "(500, 0) is in no field" in w
    assert "(240, 0) is not used: its field(s) F2 #3 have another" in w
    # in no field's field of view, but within one field size: a dummy Field 0 (last), aligned first,
    # then every field in cell-name order
    e.global_markers = [(55.0, -10.0), (65.0, 10.0)]
    a = assign_markers(f, e, 100.0)
    assert a.field0 and a.global_field == 3 and len(a.fields) == 4 and not a.errors
    f0 = a.fields[3]
    assert f0.name == FIELD0_NAME and f0.centre_ccs == (60.0, 0.0) and not f0.path
    assert a.order == [3, 0, 1, 2] and 3 not in a.local
    # wider than a field: an error (the step cannot run)
    e.global_markers = [(0.0, 0.0), (120.0, 0.0)]
    a = assign_markers(f, e, 100.0)
    assert a.global_field is None and a.errors and "do not fit in one field" in a.errors[0]
    e.global_markers = [(0.0, 0.0)]
    assert any("2–4 markers" in x for x in assign_markers(f, e, 100.0).warnings)
    e2 = Exposure(chip="c", path=frac_gds, field_placement="bbox", local_align=True, local_markers=[(0.0, 0.0)])
    a = assign_markers(f, e2, 100.0)
    assert a.global_field is None and any("2 field(s) without a Local marker" in x for x in a.warnings)


# ====================================================================== stage, field calibration
def test_one_way_approach_plan():
    from types import SimpleNamespace

    from easyebl.microscope.stage import StageControl

    st = SimpleNamespace(backlash_um=50.0, r_backlash_deg=0.0, z_backlash_um=0.0)
    plan_ = lambda t, c: StageControl.approach_plan(st, t, c)  # noqa: E731
    assert plan_({"X": 300.0}, {"X": 100.0}) == [{"X": 300.0}]
    assert plan_({"X": 300.0}, {"X": 280.0}) == [{"X": 250.0}, {"X": 300.0}]
    assert plan_({"X": 20.0}, {"X": 300.0}) == [{"X": 0.0}, {"X": 20.0}]
    assert plan_({"Z": 10.0}, {"Z": 300.0}) == [{"Z": 10.0}]
    # X and Y both: always the same diagonal last leg, wherever they come from
    for cur in ({"X": 100.0, "Y": 100.0}, {"X": 100.0, "Y": 900.0}, {"X": 900.0, "Y": 400.0}, {"X": None, "Y": None}):
        assert plan_({"X": 300.0, "Y": 400.0}, cur) == [{"X": 250.0, "Y": 350.0}, {"X": 300.0, "Y": 400.0}]
    assert plan_({"X": 300.0, "Y": 400.0}, {"X": 250.0, "Y": 350.0}) == [{"X": 300.0, "Y": 400.0}]  # there already


def test_phase_correlation_and_fit():
    from scipy import ndimage

    big = ndimage.gaussian_filter(np.random.default_rng(0).standard_normal((600, 600)), 3)

    def crop(dx, dy):
        return ndimage.shift(big, (dy, dx), order=3, mode="wrap")[172:428, 172:428]

    a = crop(0, 0)
    for dx, dy in ((3.3, -2.6), (-80.4, 30.7), (0.25, 0.0)):
        sx, sy, q = phase_correlation(a, crop(dx, dy), guess=(dx, dy))
        assert (sx, sy) == pytest.approx((dx, dy), abs=0.06) and q > 0.1
    with pytest.raises(FieldCalError):
        phase_correlation(a, a, guess=(250, 0))
    b = _rot(0.5, 1.01)
    ds = shift_pattern("grid", 30.0)
    bb, drift, res = fit_stage_to_beam(ds, -ds @ b.T + (0.2, -0.1))
    assert np.allclose(bb, b) and np.allclose(drift, (0.2, -0.1)) and np.allclose(res, 0, atol=1e-12)


def test_simulated_sem_follows_the_stage():
    from types import SimpleNamespace

    from easyebl.app.backend import couple_sim_stage
    from easyebl.hal import SimulatedBackend

    be = SimulatedBackend()
    stage = SimpleNamespace(positions={"X": 1000.0, "Y": 2000.0})
    couple_sim_stage(be, stage, stage_to_beam=np.eye(2))
    x = np.array([5.0, -3.0])
    y = np.array([2.0, 7.0])
    before = be._sample_at(x, y)
    stage.positions = {"X": 1010.0, "Y": 2000.0}
    assert np.allclose(be._sample_at(x - 10.0, y), before)


def test_field_calibration_on_noisy_low_contrast_images():
    """De-noise + flatten + partial whitening: a map is found where pure phase correlation fails."""
    from easyebl.litho.fieldcal import WEAK_MATCH_PSR

    b = _rot(0.5) @ S3000_AXES.matrix
    old = FieldCalConfig(settle_s=0.0, denoise_px=0.0, background_fraction=0.0, whitening=1.0,
                         max_residual_px=1e9)
    for contrast, noise in ((0.1, 0.3), (0.05, 0.5)):  # signal-to-noise 0.33 and 0.1
        for seed in range(3):
            hw = SimulatedHardware(stage_to_beam=b, start=(1000.0, 1000.0), image_contrast=contrast, image_noise=noise,
                                   seed=seed)
            cfg = FieldCalConfig(settle_s=0.0, max_residual_px=3.0)  # noisy: more scatter
            res = measure_field_calibration(hw, cfg, (1000.0, 1000.0), Condition(1000, None), axes=S3000_AXES)
            assert np.abs(res.stage_to_beam - b).max() < 0.012, (contrast, seed, res.stage_to_beam)
            assert res.problem is None and min(res.quality) > WEAK_MATCH_PSR
    hw = SimulatedHardware(stage_to_beam=b, start=(1000.0, 1000.0), image_contrast=0.1, image_noise=0.3)
    res = measure_field_calibration(hw, old, (1000.0, 1000.0), Condition(1000, None), axes=S3000_AXES)
    assert np.abs(res.stage_to_beam - b).max() > 0.1  # the old matcher on the same images
    # clean images stay as precise as before
    hw = SimulatedHardware(stage_to_beam=b, start=(1000.0, 1000.0))
    res = measure_field_calibration(hw, CAL, (1000.0, 1000.0), Condition(1000, None), axes=S3000_AXES)
    assert np.abs(res.stage_to_beam - b).max() < 3e-4 and res.rejected == []


def test_robust_fit_drops_a_bad_match():
    from easyebl.litho.fieldcal import fit_robust, prefilter

    b = _rot(0.3, 1.002)
    ds = shift_pattern("grid", 30.0)
    meas = -ds @ b.T + np.random.default_rng(0).normal(0, 0.005, ds.shape)
    meas[4] += (3.0, -2.0)  # one image matched the wrong feature
    bb, drift, res, dropped = fit_robust(ds, meas)
    assert dropped == [4] and np.allclose(bb, b, atol=2e-3) and np.hypot(*res[4]) > 3.0
    bb, _, _, dropped = fit_robust(ds, -ds @ b.T)
    assert dropped == [] and np.allclose(bb, b)
    img = np.random.default_rng(1).normal(size=(64, 64)) + np.linspace(0, 50, 64)[None, :]  # a strong gradient
    flat = prefilter(img, 1.0, 8.0)
    slope = lambda a: abs(np.polyfit(np.arange(64), a.mean(0), 1)[0])  # noqa: E731
    assert slope(flat) < 0.1 * slope(img)  # the gradient is (nearly) gone


def test_schedule_chips_roundtrip_and_errors(tmp_path, frac_gds):
    s = _schedule(name="t")
    c = s.add_chip(origin=ORIGIN)
    assert c.name == "Chip 1" and s.unique_chip_name() == "Chip 2"
    with pytest.raises(ScheduleError):
        s.add_chip("Chip 1")
    s.add(Exposure(chip="Chip 1", path=frac_gds, field_placement="bbox", layers=[(1, 0)], offset=(5.0, -5.0), global_align=True,
                   global_markers=[(-10.0, -10.0), (10.0, 10.0)], local_align=True, local_markers=[(120.0, 0.0)],
                   align_tolerance_um=0.2))
    s.rename_chip("Chip 1", "A")
    assert s.exposures[0].chip == "A" and s.chip("A").origin == ORIGIN
    s.shift_chip("A", 10.0, -5.0)
    assert s.chip("A").origin == (5010.0, 4995.0)
    p = s.save(str(tmp_path / "sub" / "x.ebls.json"))
    t = Schedule.load(p)
    assert t.to_dict() == s.to_dict() and t.exposures[0].path == s.exposures[0].path
    assert t.exposures[0].layers == [(1, 0)] and t.chips == s.chips and t.exposures[0].align_tolerance_um == 0.2
    assert t.field_size == "100 µm" and t.to_dict()["version"] == 7
    d = s.to_dict()
    for v in (2, 5):  # only the current version is read
        d["version"] = v
        with pytest.raises(ScheduleError, match=f"version {v}"):
            Schedule.from_dict(d)
    with pytest.raises(ScheduleError):
        Schedule.from_dict({"format": "other"})
    with pytest.raises(ScheduleError, match="tolerance"):
        Exposure(align_tolerance_um=0.0)
    # the writing order: per Exposure, Serpentine by default (files without one: too); older names mapped
    assert Exposure().order == "serpentine"
    e = Exposure(order="dose")
    assert Exposure.from_dict(e.to_dict()).order == "dose"
    d = e.to_dict()
    del d["order"]
    assert Exposure.from_dict(d).order == "serpentine" and Exposure(order="kind").order == "size"
    with pytest.raises(ScheduleError, match="order"):
        Exposure(order="random")
    # dwell = dose · step² / I: 300 µC/cm² at 20 nm and 100 pA → 12 µs
    assert "dwell 12 µs/point at 100 pA" in dose_readout(300.0, 20.0, 100.0)
    assert "0 pA" in dose_readout(300.0, 20.0, 0.0) and "measured" in dose_readout(300.0, 20.0, 0.0, measured=True)
    with pytest.raises(ScheduleError, match="dose"):
        Exposure(dose_uC_cm2=0.0)


def test_field_sizes_and_the_magnification():
    from easyebl.litho.schedule import MAGNIFICATIONS, nearest_magnification
    from easyebl.litho.settings import DEFAULT_FIELD_SIZES

    assert [f.describe() for f in DEFAULT_FIELD_SIZES()] == ["100 µm: ×1200, WD 7 mm", "250 µm: ×500, WD 11 mm",
                                                             "500 µm: ×250, WD 24 mm"]
    assert all(f.magnification in MAGNIFICATIONS for f in DEFAULT_FIELD_SIZES())
    for bad in (dict(name="", magnification=100, wd_mm=10), dict(name="x", magnification=0, wd_mm=10),
                dict(name="x", magnification=100, wd_mm=3.0)):
        with pytest.raises(ValueError):
            FieldSize(**bad)
    assert 900 in MAGNIFICATIONS and nearest_magnification(920) == 900 and nearest_magnification(1050) == 1000
    bad = _schedule(fs="odd")
    sizes = SIZES + [FieldSize("odd", 920, 15.0)]
    assert any("not a magnification the SEM accepts (nearest: ×900)" in w
               for w in plan(bad, 100_000.0, field_sizes=sizes)[0].warnings)
    assert any("no field size named 'nope'" in w for w in plan(_schedule(fs="nope"), 1e5, field_sizes=SIZES)[0].warnings)
    assert any("no field size chosen" in w for w in plan(_schedule(fs=""), 1e5, field_sizes=SIZES)[0].warnings)
    assert Schedule().field_size == "500 µm"  # a new Field setting's
    r = ScheduleRunner(bad, SimulatedHardware(), positions=POS, field_sizes=sizes)
    assert r.run() == "failed" and r.states[0] == "failed"
    # the first Column setting: the field size's magnification (a whole number); a WD within 2 mm of the
    # nominal is kept, else set to it (the focus by hand is the Beam calibration's, on the calibration sample)
    hw = SimulatedHardware(wd_mm=13.5)
    assert ScheduleRunner(_schedule(fs="50 µm"), hw, positions=POS, field_sizes=SIZES).run(stop=1) == "done"
    assert hw.calls[:3] == [("prepare",), ("mag", 2000), ("move", 3000.0, 1000.0, 15000.0)]  # then parked: the cup
    assert type(hw.calls[1][1]) is int
    hw = SimulatedHardware(wd_mm=12.5)  # 2.5 mm from the nominal 15 mm: set to it
    assert ScheduleRunner(_schedule(fs="50 µm"), hw, positions=POS, field_sizes=SIZES).run(stop=1) == "done"
    assert hw.calls[:3] == [("prepare",), ("mag", 2000), ("wd", 15.0)]


def test_plan_fields_targets_and_warnings(frac_gds):
    s = _schedule(chips=[Chip("A", ORIGIN)])
    s.add(Exposure(chip="A", path=frac_gds, field_placement="bbox"),
          Exposure(chip="A", path=frac_gds, field_placement="bbox", offset=(0.0, 0.0), global_align=True,
                   global_markers=[(-30.0, -30.0), (30.0, 30.0)]))
    ps = plan(s, 100_000.0, S3000_AXES, library=PatternLibrary(), field_sizes=SIZES)
    p = ps[4]
    assert [f.target for f in p.fields] == [(5000.0, 5000.0), (4880.0, 5000.0), (4780.0, 5000.0)]  # X mirrored
    assert all(f.fov_check.ok for f in p.fields) and not p.calibrated
    # no field / beam calibration (NaN): an error – the Exposure cannot run
    assert any(e.startswith("no field calibration for field size 100 µm") for e in p.errors)
    assert not any("no beam calibration" in e for e in p.errors)  # the schedule's Beam calibration step measures it
    s1 = Schedule.from_dict(s.to_dict())
    s1.fields[0].beamcal.enabled = False  # the Field setting's Beam calibration skipped
    p1 = plan(s1, 100_000.0, S3000_AXES, library=PatternLibrary(), field_sizes=SIZES)
    assert any(e.startswith("no beam calibration for 100 µm") for e in p1[4].errors)
    assert all(f.wd == 15.0 for f in p.fields)
    s1.chips[0].height = ChipHeight("constant")  # no focus set: a warning
    p1 = plan(s1, 100_000.0, S3000_AXES, library=PatternLibrary(), field_sizes=SIZES)
    assert any("chip A: no focus (WD) set" in w for w in p1[4].warnings)
    assert any("no calibration sample" in w for w in ps[0].warnings)
    assert ps[5].fields[0].is_global and ps[5].fields[0].name.startswith("F1")
    # the 50 µm field (×2000): F2 (40 × 80) does not fit
    s.field_size = "50 µm"
    p = plan(s, 100_000.0, S3000_AXES, library=PatternLibrary(), field_sizes=SIZES)[4]
    assert any("pattern outside the field of view" in w for w in p.warnings)
    # a measured chip map moves the targets
    g = ChipTransform(_rot(0.5) @ S3000_AXES.matrix, (5010.0, 4990.0), measured=True)
    s.field_size = "100 µm"
    p = plan(s, 100_000.0, S3000_AXES, library=PatternLibrary(), chips={"A": g}, field_sizes=SIZES)[4]
    assert np.allclose(p.fields[1].target, g.to_scs([120.0, 0.0]))
    # the field size's field calibration applies (at any WD), with its beam calibration
    kw = _calibrated()
    ps = plan(s, 100_000.0, S3000_AXES, library=PatternLibrary(), start=N_FIXED, calibration=kw["calibration"],
              beamcals=kw["beamcals"], positions=POS, field_sizes=SIZES)
    assert ps[4].calibrated and ps[4].beamcal is kw["beamcals"][0] and not ps[0].warnings
    # no field size is "selected" anywhere: only the schedule's counts
    ps = plan(s, 100_000.0, positions=POS, field_sizes=SIZES)
    assert not any("Microscope window" in w or "selected" in w for w in ps[0].warnings)


def test_plan_calibrations_by_field_size(frac_gds):
    # three Field settings: 100 µm, 100 µm with another beam preset, 50 µm – each with a chip
    s = _focused(_schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), ColumnSetting(preset="other", field_size="100 µm"),
                           Exposure(chip="B", path=frac_gds, field_placement="bbox"), ColumnSetting(field_size="50 µm"),
                           Exposure(chip="C", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)]))
    assert [len(f.chips) for f in s.fields] == [1, 1, 1] and [type(o) for o in s].count(ColumnSetting) == 3
    assert s.field_of(7).field_size == "100 µm" and s.field_of("C").field_size == "50 µm"
    assert s.run_start(6) == 5 and s.run_start(9) == 9
    bc = BeamCalibration(sx=1.001, condition=Condition(1000, None, 15.0, "100 µm"))
    cal = _calibrated(bc)["calibration"]
    ps = plan(s, 1e5, S3000_AXES, library=PatternLibrary(), beamcals=[bc], positions=POS,
              calibrations={"100 µm": cal}, field_sizes=SIZES)
    assert ps[4].calibrated and ps[4].beamcal is bc and ps[4].field_um == 100.0
    assert ps[9].calibrated and ps[9].beamcal is bc  # another beam preset: the same calibrations (per field size)
    assert ps[14].field_um == 50.0 and not ps[14].calibrated  # 50 µm: its own field size, not calibrated
    assert any(e.startswith("no field calibration for field size 50 µm") for e in ps[14].errors)
    assert find_beamcal([bc], Condition(1000, "anything", 12.0, "100 µm")) is bc  # any preset, any WD
    assert find_beamcal([bc], Condition(1000, None, 15.0, "other size")) is None
    old = BeamCalibration(condition=Condition(1000, None, 15.0))  # stored without a field size (an older file)
    assert find_beamcal([old], Condition(1000, None, 15.0, "100 µm")) is None
    assert find_beamcal([old, bc], Condition(1000, None, 15.0)) is bc
    assert find_beamcal([bc], Condition(2000, None, 15.0)) is None
    assert cal.valid_for(Condition(1000, "x", 9.0, "100 µm")) and not cal.valid_for(Condition(1000, None, 15.0, "x"))
    # no WD1: a chip's WD2 far from the nominal WD, or recorded at another Z, is no warning in the plan (the
    # Height dialog warns about the Z when it is recorded)
    s.chips[0].height = ChipHeight("map", points=[(0, 0, 15.2), (100, 0, 17.1), (0, 100, 15.0)], z_um=14000.0)
    ws = plan(s, 1e5, positions=POS, field_sizes=SIZES)[3].warnings
    assert not any("WD1" in w or "WD2" in w or "calibration sample's Z" in w for w in ws)


@pytest.mark.parametrize("modes, cal, samples, lag", [
    (("calibrated", "calibrated"), True, 5, 7.303), (("off", "off"), True, 0, 0.0),
    (("typed", "typed"), True, 6, 4.0), (("calibrated", "calibrated"), False, 0, 0.0)])
def test_a_run_uses_the_delay_corrections_of_the_schedule_settings(demo, modes, cal, samples, lag):
    hw = SimulatedHardware(_rot(0.25, 1.0005), **DEMO_HW, **TRUE_BEAM)
    lags, logs = [], []
    hw.set_image_lag = lags.append
    hw.output_rate = lambda: 2e6
    c = _calibrated(None, mag=500, fs="250 µm")
    c["field_sizes"] = None
    s = Schedule.load(demo["schedule"])
    st = s.settings
    st.beam_delay, st.image_lag = modes
    st.beam_delay_us, st.image_lag_us = 2.9, 4.0  # (typed)
    measured = {"x_us": 2.53, "y_us": 2.55, "detector_us": 5.263, "sample_us": 0.5, "time": 0.0} if cal else None
    r = ScheduleRunner(s, hw, measured_pa=100.0, delay_cal=measured, **c,
                       on_event=lambda k, d: logs.append(d["text"]) if k == "log" else None)
    assert r.run(N_FIXED) == "done"
    assert {e["settings"].delay_samples for e in hw.exposures} == {samples}
    assert lags[0] == pytest.approx(lag) and lags[-1] is None and len(lags) == 2  # set back after the run
    assert any("never calibrated" in t for t in logs) == (not cal)


def _demo_run(demo, hw, bc=None, local=True, **kw):
    """The demo Exposure run after the fixed steps, with the beam calibration *bc* (None: nominal beam)."""
    s = Schedule.load(demo["schedule"])
    e = s[N_FIXED]
    e.local_align = local
    lib = PatternLibrary()
    cal = _calibrated(bc, mag=500, fs="250 µm")
    cal["field_sizes"] = None  # the defaults: "250 µm" is ×500
    r = ScheduleRunner(s, hw, library=lib, measured_pa=100.0, **cal, **kw)  # a current measured before
    state = r.run(N_FIXED)
    flds = exposure_fields(e, lib)
    order = assign_markers(flds, e, hw.field_um()).order
    nom = s.chips[0].nominal(hw.axes)
    errs = [hw.placement_error(e, flds[k].centre_ccs, nom) for e, k in zip(hw.exposures, order)]
    return state, r, errs


TRUE_BEAM = dict(beam_linear=[[1.003, 0.001], [0.0, 0.998]], beam_k=2e-7)


TRUE_BC = BeamCalibration(sx=1.003, sy=0.998, shear=0.001, k=2e-7, condition=Condition(500.0, None, 15.0, "250 µm"))


DEMO_HW = dict(pivot=ORIGIN, start=ORIGIN, magnification=500)


def test_runner_global_and_local_align_land_exactly_with_the_beam_calibration(demo):
    hw = SimulatedHardware(_rot(0.25, 1.0005), **DEMO_HW, **TRUE_BEAM)
    state, r, errs = _demo_run(demo, hw, TRUE_BC, local=False)
    assert state == "done" and len(errs) == 9 and max(errs) < 2e-3  # the one-step inverse: ≈ nm
    g = r.chips["Demo chip"]
    assert g.measured and linear_params(g.correction(S3000_AXES))["rotation_mrad"] == pytest.approx(
        -math.radians(0.25) * 1e3, abs=1e-3)  # the sample turned in the beam frame: −θ in the mirrored stage frame
    assert len(hw.measurements) == 4  # the two Global Align markers, twice (confirmed)
    # without the beam calibration the beam's scale / shear / pincushion is written as it is
    hw = SimulatedHardware(_rot(0.25, 1.0005), **DEMO_HW, **TRUE_BEAM)
    _, _, errs = _demo_run(demo, hw, None, local=False)
    assert max(errs) > 0.3
    # Local markers absorb stage errors (the stage goes 0.3 µm off, reading back right)
    hw = SimulatedHardware(_rot(0.25), stage_noise_um=0.3, seed=3, **DEMO_HW, **TRUE_BEAM)
    state, _, errs = _demo_run(demo, hw, TRUE_BC, local=True)
    assert state == "done" and max(errs[1:]) < 2e-3 and len(hw.measurements) == 4 + 8
    hw = SimulatedHardware(_rot(0.25), stage_noise_um=0.3, seed=3, **DEMO_HW, **TRUE_BEAM)
    _, _, errs = _demo_run(demo, hw, TRUE_BC, local=False)
    assert max(errs) > 0.1


def test_global_align_holds_for_later_exposures_of_the_chip(demo):
    from easyebl.litho.demo import MARK

    gds = Schedule.load(demo["schedule"]).exposures[0].path
    chip = Chip("C", ORIGIN)
    s = _schedule(Exposure(chip="C", global_align=True, global_markers=[(-MARK, -MARK), (MARK, MARK)]),
                  Exposure(chip="C", path=gds, field_placement="bbox", layers=[1]), fs="250 µm", chips=[chip])
    hw = SimulatedHardware(_rot(0.3), **DEMO_HW)
    events = []
    kw = _calibrated(mag=500, fs="250 µm")
    kw["field_sizes"] = None
    r = ScheduleRunner(s, hw, on_event=lambda k, d: events.append((k, d)), **kw)
    assert r.run(N_FIXED) == "done" and r.states == ["pending"] * 4 + ["done"] * 2 and len(hw.exposures) == 9
    lib = PatternLibrary()
    flds = exposure_fields(s[4], lib)
    errs = [hw.placement_error(e, f.centre_ccs, chip.nominal(hw.axes)) for e, f in zip(hw.exposures, flds)]
    assert max(errs) < 1e-6
    assert [d["chip"] for k, d in events if k == "alignment"] == ["C"]
    fields = [d for k, d in events if k == "field"]
    assert fields[0]["state"] == "running" and fields[-1]["state"] == "done" and fields[-1]["n"] == 9


def test_global_align_is_confirmed_by_a_second_pass(demo):
    """1 → 2 → 1 → 2: the passes must agree within the tolerance, else repeat (one more pass, compared
    with the last – nothing starts over) / continue / abort."""
    from easyebl.litho.demo import MARK

    s = _schedule(Exposure(chip="C", global_align=True, global_markers=[(-MARK, -MARK), (MARK, MARK)],
                           align_tolerance_um=0.5), fs="250 µm", chips=[Chip("C", ORIGIN)])

    def run(noise, answers=(), seed=0):
        hw = SimulatedHardware(_rot(0.3), mark_noise_um=noise, seed=seed, **DEMO_HW)
        hw.alignment_answers = list(answers)
        kw = _calibrated(mag=500, fs="250 µm")
        kw["field_sizes"] = None
        log = []
        r = ScheduleRunner(s, hw, on_event=lambda k, d: log.append(d.get("text", "")), **kw)
        return r.run(N_FIXED), hw, r, log

    state, hw, r, log = run(0.0)
    assert state == "done" and len(hw.measurements) == 4 and not any(c[0] == "align" for c in hw.calls)
    assert [m[0].label.endswith("(pass 2)") for m in hw.measurements] == [False, False, True, True]
    assert any("Global Align confirmed" in t for t in log)
    # the passes disagree (2 µm noise): asked; Abort
    state, hw, r, log = run(2.0, ["abort"])
    assert state == "aborted" and sum(c[0] == "align" for c in hw.calls) == 1 and "differ by up to" in [
        c for c in hw.calls if c[0] == "align"][0][1]
    # Repeat, then Continue anyway (an override): one more pass (3 in all, not 4), compared with pass 2; the
    # mean of the last two passes used
    state, hw, r, log = run(2.0, ["repeat", "continue"])
    asked = [c[1] for c in hw.calls if c[0] == "align"]
    assert state == "done" and len(hw.measurements) == 6 and len(asked) == 2
    assert "passes 1 and 2" in asked[0] and "Repeat: one more pass" in asked[0] and "passes 2 and 3" in asked[1]
    assert [m[0].label.endswith("(pass 3)") for m in hw.measurements] == [False] * 4 + [True] * 2
    assert any("continued anyway (override)" in t for t in log) and r.chips["C"].measured
    # the stage moved while the question waited: the markers do not hold any more
    hw = SimulatedHardware(_rot(0.3), mark_noise_um=2.0, **DEMO_HW)

    def moved(_text):
        hw.readback = hw.readback + 5.0
        return "continue"

    hw.ask_alignment = moved
    kw = _calibrated(mag=500, fs="250 µm")
    kw["field_sizes"] = None
    assert ScheduleRunner(s, hw, **kw).run(N_FIXED) == "failed"
    assert "the stage was moved during Global Align" in hw.errors[0].error
    # the default hardware answer (ask: No → abort)
    from easyebl.litho.runner import LithoHardware

    assert LithoHardware().ask_alignment("x") == "abort"


def test_runner_out_of_field_abort_errors_and_stage_check(frac_gds):
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), fs="50 µm", chips=[Chip("A", ORIGIN)])
    e = s[N_FIXED]

    def runner(hw, **kw):  # after the fixed steps, calibrated (nominal) at the field size
        return ScheduleRunner(s, hw, **_calibrated(mag=2000, fs="50 µm"), **kw)

    hw = SimulatedHardware(start=ORIGIN, magnification=2000)
    hw.answer = True  # skip
    assert runner(hw).run(N_FIXED) == "done" and not hw.exposures and sum(c[0] == "ask" for c in hw.calls) == 3
    s.settings.on_out_of_field = "abort"  # (50 µm field)
    assert runner(SimulatedHardware(start=ORIGIN, magnification=2000)).run(N_FIXED) == "aborted"
    s.field_size = "100 µm"
    s.settings.on_out_of_field = "ask"

    def runner(hw, **kw):  # noqa: F811
        return ScheduleRunner(s, hw, **_calibrated(), **kw)

    r = runner(SimulatedHardware(start=ORIGIN, stall_um=(2.0, 0.5)))
    assert r.run(N_FIXED) == "failed" and r.states[N_FIXED] == "failed"
    assert runner(SimulatedHardware(start=ORIGIN, stall_um=(2.0, 0.5)), stage_tolerance_um=3.0).run(N_FIXED) == "done"
    with pytest.raises(StageError):
        ScheduleRunner(s, SimulatedHardware(stall_um=(1.5, 0.0))).move_stage(0.0, 0.0)  # tolerance 1 µm per axis
    h, s.chips[0].height = s.chips[0].height, ChipHeight("constant")  # no focus set on the chip
    r = runner(SimulatedHardware(start=ORIGIN))
    assert r.run(N_FIXED) == "failed" and r.states[N_FIXED] == "failed"
    s.chips[0].height = h
    e.global_align, e.global_markers = True, [(0.0, 0.0), (120.0, 0.0)]  # not in one field
    assert runner(SimulatedHardware(start=ORIGIN)).run(N_FIXED) == "failed"
    e.global_align = False
    r = runner(SimulatedHardware(start=ORIGIN))
    r.abort()
    assert r.run(N_FIXED) == "aborted"


def test_field_calibration_and_its_condition():
    b = _rot(0.5) @ S3000_AXES.matrix
    hw = SimulatedHardware(stage_to_beam=b, start=(1000.0, 1000.0))
    cond = Condition(1000, None, 15.0, "100 µm")
    res = measure_field_calibration(hw, CAL, (1000.0, 1000.0), cond, axes=S3000_AXES)
    assert np.allclose(res.stage_to_beam, b, atol=1e-3) and res.beamcal_id is None
    assert hw.stage_position() == (1000.0, 1000.0)
    # used at any WD, beam preset and beam calibration of the field size
    assert res.valid_for(Condition(1000, None, 12.0, "100 µm")) and res.valid_for(Condition(1000, "x", 15.0))
    assert res.valid_for(cond, TRUE_BC)
    assert not res.valid_for(Condition(2000, None, 15.0)) and not res.valid_for(Condition(1000, None, 15, "50 µm"))
    t = FieldCalResult.from_dict(json.loads(json.dumps(res.to_dict())))  # kept in the settings
    assert np.allclose(t.stage_to_beam, res.stage_to_beam) and t.condition == cond and t.shifts == res.shifts
    assert t.describe(S3000_AXES) == res.describe(S3000_AXES)
    # a wrong mirror setting is still measured, and reported
    logs = []
    res = measure_field_calibration(hw, CAL, (1000.0, 1000.0), cond, axes=StageAxes(), log=logs.append)
    assert res.mirror_mismatch(StageAxes()) and res.suggested_axes() == S3000_AXES
    assert any("Hardware → Configure" in t for t in logs)


def test_field_calibration_through_the_beam_calibration():
    """With the beam's scale error in the images, the field calibration measures ≈ 1 through the beam
    calibration (the stage is the length reference) and the rotation either way."""
    b = _rot(0.35) @ S3000_AXES.matrix
    beam = dict(beam_linear=[[1.006, 0.0], [0.0, 1.006]])
    hw = SimulatedHardware(stage_to_beam=b, start=(1000.0, 1000.0), **beam)
    bc = BeamCalibration(sx=1.006, sy=1.006, condition=Condition(1000.0, None, 15.0))
    res = measure_field_calibration(hw, CAL, (1000.0, 1000.0), bc.condition, axes=S3000_AXES, beamcal=bc)
    p = linear_params(res.correction(S3000_AXES))
    assert p["scale"] == pytest.approx(1.0, abs=5e-4) and res.valid_for(bc.condition, bc)
    res2 = measure_field_calibration(hw, CAL, (1000.0, 1000.0), bc.condition, axes=S3000_AXES)
    assert linear_params(res2.correction(S3000_AXES))["scale"] == pytest.approx(1 / 1.006, abs=1e-3)
    assert np.allclose(stage_rotation(res.stage_to_beam, S3000_AXES), b, atol=3e-4)


def test_the_rotation_used_is_the_scans_x_direction():
    """A shear or scale error of the beam calibration does not turn the field calibration's rotation, and the
    rotation shown is the one used (2026-12-16: 20.7 mrad shown, 13.6 used, 22 by the markers)."""
    m = S3000_AXES.matrix
    true = _rot(math.degrees(0.022)) @ m  # stage → beam; the images show xcs = L⁻¹·true·Δs
    right = BeamCalibration(sx=0.96, sy=0.92)
    for wrong in (BeamCalibration(sx=0.96, sy=0.92, shear=-0.015), BeamCalibration(sx=0.93, sy=0.88, shear=0.02)):
        b = wrong.L @ np.linalg.inv(right.L) @ true  # measured through a wrong L
        res = FieldCalResult(b, Condition(40.0), 3500.0, (0.0, 0.0), 0.0, 9)
        assert np.allclose(stage_rotation(b, S3000_AXES), true, atol=1e-9)
        assert res.rotation_mrad(S3000_AXES) == pytest.approx(22.0)
        assert res.diagnostics(S3000_AXES)["rotation_mrad"] == pytest.approx(22.0) and "rot +22.00" in res.describe(S3000_AXES)
        typed = res.with_rotation(5.0, S3000_AXES)  # typed over a measured one: exactly that is used
        assert typed.typed and np.allclose(stage_rotation(typed.stage_to_beam, S3000_AXES), _rot(math.degrees(0.005)) @ m)


def test_the_field_calibration_outside_a_schedule():
    """Measured at a stage position, focused there at the field size's nominal WD (Z moved), at the schedule's field
    size (its × and Z set first), reviewed: Discard, a refused one not used / used anyway."""
    tex = StagePosition("tex", 3000.0, 3000.0)
    pos = dict(POS, tex=tex)
    cfg = FieldCalConfig(position="tex", settle_s=0.0)
    s = Schedule.from_ops([ColumnSetting(field_size="100 µm")])
    b = _rot(0.5) @ S3000_AXES.matrix
    seen, events = [], []
    hw = SimulatedHardware(stage_to_beam=b, wd_mm=14.0)
    hw.focus_model = (Z_CAL, 14.8)  # the sample there in focus at 14.8 mm at Z_cal
    r = ScheduleRunner(s, hw, positions=pos, field_sizes=SIZES, on_event=lambda k, d: events.append((k, d)),
                       review=lambda res: seen.append(res) or True)
    assert r.run_field_calibration(cfg) == "done" and r.calibration is seen[0]
    moves = [c for c in hw.calls if c[0] == "move"]
    assert moves[0] == ("move", 3000.0, 3000.0, 15000.0) and moves[1][3] == pytest.approx(15200.0)  # Z_cal; in focus
    assert r.calibration.condition.wd_mm == pytest.approx(15.0)  # the nominal WD
    assert moves[-2:] == [("move", 3000.0, 3000.0, 15000.0), ("move", CUP.x, CUP.y, 15000.0)]  # back, then parked
    assert [c for c in hw.calls if c[0] == "wd"][-1] == ("wd", 15.0)
    assert r.position_focus["tex"]["wd_mm"] == pytest.approx(15.0) and r.grid_focus is None
    assert np.allclose(stage_rotation(r.calibration.stage_to_beam, S3000_AXES), b, atol=1e-3)
    assert r.calibration.condition.field_size == "100 µm"
    assert [k for k, _ in events].count("calibration_image") == 9 and events[-1][0] == "finished"
    # at another magnification and Z: the field size's set first
    hw = SimulatedHardware(stage_to_beam=b, magnification=2000, start_z=14000.0)
    r = ScheduleRunner(s, hw, positions=pos, field_sizes=SIZES, review=lambda res: True)
    assert r.run_field_calibration(cfg) == "done"
    assert hw.calls[1] == ("mag", 1000) and ("move", 3000.0, 3000.0, 15000.0) in hw.calls
    # Discard
    r = ScheduleRunner(s, SimulatedHardware(stage_to_beam=b), positions=pos, field_sizes=SIZES,
                       review=lambda res: False)
    assert r.run_field_calibration(cfg) == "aborted" and r.calibration is None
    # refused (noise): not overridden / Use anyway
    hw = SimulatedHardware()
    hw.capture_image = lambda w, px, frames=1, **kw: (np.random.default_rng(len(hw.calls)).normal(size=(px, px)),
                                                (w / px, w / px))
    for answer, state in ((False, "failed"), (True, "done")):
        seen = []
        r = ScheduleRunner(s, hw, positions=pos, field_sizes=SIZES, review=lambda res: seen.append(res) or answer)
        assert r.run_field_calibration(cfg) == state and len(seen) == 1 and seen[0].problem
        assert (r.calibration is seen[0]) is answer


def _cup_run(stored=None, cup_um=(4.0, -3.0), radius=12.0, wd=15.3, answer=None, settings=None, **hw_kw):
    """The four steps of a schedule whose Field calibration is measured at the Faraday cup, its hole *cup_um* from the
    recorded position, the chip in focus at *wd*: (runner, hardware, state, log, the X, Y and Z of each focus)."""
    b = _rot(1.5) @ S3000_AXES.matrix
    hw = SimulatedHardware(stage_to_beam=b, cup_at=((CUP.x + cup_um[0], CUP.y + cup_um[1]), radius), **hw_kw)
    hw.focus_model = (Z_CAL, 15.1)
    s = _schedule(chips=[Chip("A", ORIGIN, height=ChipHeight("constant", wd, z_um=Z_CAL))])
    s.add(Exposure(chip="A", path="x.gds"))
    s[1].mode, s[2].mode = "stored", "measure"
    spots, log = [], []
    for name in ("focus_far", "focus_near", "ask_focus"):
        def spied(*a, real=getattr(hw, name)):
            spots.append((*hw.stage, hw.z))
            return real(*a)
        setattr(hw, name, spied)
    if answer is not None:
        hw.error_answers = list(answer)
    cfg = FieldCalConfig(position=CUP.name, settle_s=0.0, **(settings or {}))
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=[FieldSize("100 µm", 1000, 15.0, fieldcal_config=cfg)],
                       beamcals=[BeamCalibration(condition=Condition(1000.0, None, 15.3, "100 µm"))],
                       calibrations={} if stored is None else {"100 µm": stored},
                       on_event=lambda k, d: log.append(d["text"]) if k == "log" else None)
    return r, hw, r.run(stop=3), log, spots


@pytest.mark.parametrize("cup_um", [(4.0, -3.0), (0.0, 0.0), (-15.0, 10.0), (35.0, 0.0)])
def test_the_field_calibration_focuses_beside_the_faraday_cups_hole(cup_um):
    """The Field calibration step at the cup: the hole found in a full-field image, focused beside it at the chips'
    WD (Z moved), measured with the hole at the field's centre; Z back at Z_cal."""
    r, hw, state, log, spots = _cup_run(cup_um=cup_um)
    assert state == "done", log
    cup = np.array([CUP.x + cup_um[0], CUP.y + cup_um[1]])
    half = 100_000.0 / 10_000 / math.sqrt(2)  # the view at ×10,000: half its diagonal
    assert len(spots) >= 2 and min(np.hypot(x - cup[0], y - cup[1]) for x, y, _ in spots) > 12.0 + half
    assert spots[0][2] == Z_CAL and spots[-1][2] == pytest.approx(Z_CAL + 200.0, abs=3.0)
    moved = len({(round(x, 3), round(y, 3)) for x, y, _ in spots}) == 1 and np.hypot(spots[0][0] - CUP.x, spots[0][1] - CUP.y)
    assert bool(moved) is (cup_um != (35.0, 0.0))  # already clear of it: the stage stays at the position
    res = r.calibration
    assert np.allclose(res.position, cup, atol=1.0) and res.condition.wd_mm == pytest.approx(15.3, abs=0.003)
    assert res.rotation_mrad(S3000_AXES) == pytest.approx(math.radians(1.5) * 1e3, abs=2.0)
    assert hw.stage_z() == Z_CAL and hw.wd == 15.3 and hw.mag == 1000
    assert r.position_focus[CUP.name]["wd_mm"] == pytest.approx(15.3, abs=0.003) and r.grid_focus is None


def test_a_hole_that_stays_in_view_is_focused_by_hand():
    """A hole the stage cannot get clear of (here the stage moves nothing): said, and every focus by hand."""
    hw = SimulatedHardware(cup_at=((CUP.x, CUP.y), 12.0), start=(CUP.x, CUP.y))
    hw.focus_model = (Z_CAL, 15.0)
    real = hw.capture_image

    def capture(*a, **kw):
        at, hw.stage = hw.stage, np.array([CUP.x, CUP.y])
        try:
            return real(*a, **kw)
        finally:
            hw.stage = at

    hw.capture_image = capture
    s = _schedule()
    s[1].mode, s[2].mode = "off", "measure"
    size = FieldSize("100 µm", 1000, 15.0, fieldcal_config=FieldCalConfig(position=CUP.name, settle_s=0.0))
    ScheduleRunner(s, hw, positions=POS, field_sizes=[size]).run(stop=3)
    assert hw.prompts and "still shows some of it" in hw.prompts[0] and not any(c[0].startswith("auto") for c in hw.calls)


def test_the_field_calibration_steps_modes():
    """Off: no rotation, this run only; Use stored: nothing done; a failed Measure: the stored one, or Retry / Abort
    only when there is none."""
    cond = Condition(1000.0, None, 15.0, "100 µm")
    stored = FieldCalResult.typed_rotation(20.0, S3000_AXES, cond)
    s = _schedule()
    s[1].mode = "off"
    cals = {"100 µm": stored}
    for mode, mrad in (("stored", 20.0), ("off", 0.0)):
        s[2].mode = mode
        hw = SimulatedHardware()
        r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, calibrations=cals)
        assert r.run(stop=3) == "done" and hw.images == 0 and cals == {"100 µm": stored}
        assert r.calibration.rotation_mrad(S3000_AXES) == pytest.approx(mrad, abs=1e-9)
    # a failure (the image's fit refused): the stored one used, Z back at Z_cal
    bad = {"max_residual_px": 1e-9}
    r, hw, state, log, _ = _cup_run(stored, answer=["fallback"], settings=bad, stage_noise_um=0.3)
    assert state == "done" and r.calibration is stored and hw.stage_z() == Z_CAL
    assert hw.errors[0].choices == ("retry", "fallback", "abort") and "stored" in hw.errors[0].fallback
    assert any("WARNING the stored field calibration was measured at WD 15.000 mm, 0.300 mm" in t for t in log)
    r, hw, state, log, _ = _cup_run(None, settings=bad, stage_noise_um=0.3)
    assert state == "failed" and r.calibration is None and hw.errors[0].choices == ("retry", "abort")


def test_the_field_calibration_step_in_files_and_the_plan(frac_gds):
    """An older schedule's Field setting uses the stored one; the program's new one measures.  The plan: a measured
    or switched off field calibration needs none stored, a Measure needs its position."""
    assert Schedule()[2].mode == "stored" and FieldSetting.new().fieldcal.mode == "measure"
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    d = s.to_dict()
    del d["fields"][0]["field_calibration"]
    assert Schedule.from_dict(d)[2].mode == "stored"
    s[2].mode, s[2].auto_focus = "measure", False
    t = Schedule.from_dict(s.to_dict())
    assert t == s and t[2].mode == "measure" and t[2].auto_focus is False
    with pytest.raises(ScheduleError, match="mode"):
        FieldCalibrationStep(mode="typed")

    def errors(position, start=0):
        sizes = [FieldSize("100 µm", 1000, 15.0, fieldcal_config=FieldCalConfig(position=position))]
        ps = plan(s, 1e5, S3000_AXES, library=PatternLibrary(), positions=POS, field_sizes=sizes, start=start,
                  calibrations={})
        return ps[2].errors, [e for e in ps[4].errors if "field calibration" in e]

    assert errors(CUP.name) == ([], [])
    assert "no stage position chosen" in errors("")[0][0]
    assert errors(CUP.name, start=4)[1]  # from the Exposure: nothing measures it
    s[2].mode = "off"
    assert errors("") == ([], []) and errors("", start=4)[1] == []
    s[2].mode = "stored"
    assert errors("")[0] == [] and errors("")[1]


# ====================================================================== beam calibration
def test_beam_calibration_on_the_calibration_sample():
    """The Beam calibration step: on the calibration sample at Z_cal, focused there."""
    hw = SimulatedHardware(grid_at=((2000.0, 2000.0), 50.0), start_z=8100.0, wd_mm=14.0, **TRUE_BEAM)
    s = _schedule()
    sizes = [FieldSize("100 µm", 1000, 8.0)]  # Z_cal 8000 µm, nominal WD 8 mm
    _beam_cfg(BeamCalConfig(pixels=1000), sizes)
    cal = {"Calibration sample": StagePosition("Calibration sample", 2000.0, 2000.0, role="calibration")}
    events, seen = [], []
    r = ScheduleRunner(s, hw, positions=cal, field_sizes=sizes, on_event=lambda k, d: events.append((k, d)),
                       review_beam=lambda res: seen.append(res) or True)
    assert r.run(stop=2) == "done"
    bc = [d["result"] for k, d in events if k == "beamcal"][0]
    assert bc is seen[0] and bc.condition == Condition(1000.0, None, 8.0, "100 µm")
    assert bc.position == (2000.0, 2000.0, 8000.0)
    # step 1: the field size's ×, its Z (X / Y stay), the WD (14 mm: more than 2 mm from the nominal 8 mm);
    # then the calibration sample, auto focus and stigmation at ×10k
    assert hw.calls[:7] == [("prepare",), ("move", 0.0, 0.0, 8000.0), ("wd", 8.0),
                            ("move", 2000.0, 2000.0, 8000.0), ("mag", 10000), ("autofocus far", 10000),
                            ("mag", 1000)]  # (at ×1000 already: the magnification stays)
    assert bc.sx == pytest.approx(1.003, abs=2e-5) and bc.sy == pytest.approx(0.998, abs=2e-5)
    assert bc.shear == pytest.approx(0.001, abs=5e-5) and bc.k == pytest.approx(2e-7, rel=0.05)
    assert [k for k, _ in events if k.startswith("beamcal") and k != "beamcal_progress"] ==         ["beamcal_start", "beamcal_image", "beamcal"]
    fit = [d for k, d in events if k == "beamcal_progress"]  # the grid fit's progress, to 1
    assert fit and [d["fraction"] for d in fit] == sorted(d["fraction"] for d in fit) and fit[-1]["fraction"] == 1.0
    assert r.beamcals == [bc] and r.beamcal(Condition(1000.0, "p", 9.0, "100 µm")) is bc
    # Use stored: the stored one, nothing done at the sample (no move, no focus, no image)
    s[1].mode = "stored"
    hw.calls.clear()
    images = hw.images
    r = ScheduleRunner(s, hw, positions=cal, field_sizes=sizes, beamcals=[bc])
    assert r.run(stop=2) == "done" and r.beamcals == [bc]
    assert not [c for c in hw.calls if "focus" in c[0]] and ("move", 2000.0, 2000.0, 8000.0) not in hw.calls
    assert hw.images == images
    # Off: the identity in force (not stored), nothing done at the sample
    s[1].mode = "off"
    hw.calls.clear()
    r = ScheduleRunner(s, hw, positions=cal, field_sizes=sizes, beamcals=[bc])
    assert r.run(stop=2) == "done" and len(r.beamcals) == 1 and r.beamcals[0].is_identity
    assert not [c for c in hw.calls if "focus" in c[0] or c[0] == "move"] and hw.images == images
    s[1].mode = "measure"
    # Discard; and a refused fit (no grid there) is shown, then fails
    r = ScheduleRunner(s, hw, positions=cal, field_sizes=sizes, review_beam=lambda res: False)
    assert r.run(stop=2) == "aborted" and r.beamcals == []
    seen = []
    nogrid = {"c": StagePosition("c", 9000.0, 9000.0, role="calibration")}
    _beam_cfg(BeamCalConfig(pixels=600), sizes)
    r = ScheduleRunner(s, hw, positions=nogrid, field_sizes=sizes, review_beam=lambda res: seen.append(res))
    assert r.run(stop=2) == "failed" and (not seen or seen[0].problem) and r.beamcals == []  # (no fit: nothing to use)
    # a fit refused by the rms limit: Discard fails the step, Use anyway uses it
    _beam_cfg(BeamCalConfig(pixels=1000, max_rms_um=1e-9), sizes)
    for answer, state in ((False, "failed"), (True, "done")):
        seen = []
        r = ScheduleRunner(s, hw, positions=cal, field_sizes=sizes, review_beam=lambda res: seen.append(res) or answer)
        assert r.run(stop=2) == state and len(seen) == 1 and seen[0].problem
        assert r.beamcals == (seen if answer else [])
    # no calibration sample: the Beam calibration step fails
    log = []
    r = ScheduleRunner(s, hw, positions={}, field_sizes=sizes, on_event=lambda k, d: log.append(str(d)))
    assert r.run(stop=2) == "failed" and any("no calibration sample" in m for m in log), log


def _height_schedule(wds, mode="constant", auto=False):
    """Column setting, Beam calibration (1000 px) and an Exposure of chip A whose height is *wds*
    (constant: one WD2; map: WD2x at three points), recorded at Z_cal."""
    if mode == "constant":
        h = ChipHeight("constant", wd_mm=wds[0], z_um=Z_CAL)
    else:
        h = ChipHeight("map", points=[(0, 0, wds[0]), (100, 0, wds[1]), (0, 100, wds[2])], z_um=Z_CAL)
    s = _schedule(Exposure(chip="A", path="x.gds", field_placement="bbox"), chips=[Chip("A", ORIGIN, height=h)])
    _beam_cfg(BeamCalConfig(pixels=1000, auto_focus=not auto))  # (the schedule's overrides it)
    s[1].auto_focus = auto
    return s


def test_the_focuses_are_automatic_and_by_hand_when_that_fails():
    """Use autofocus and auto stigmation (on by default): the first focus from far, with the stigmation; the ones
    at the chips' WD by auto focus only – by hand, with the reason, when it fails; the next one automatic again."""
    assert BeamCalConfig().auto_focus and BeamCalConfig.from_dict({"speed": "Slow 1"}).auto_focus
    assert BeamCalConfig().speed == "Fast 2"

    def run(answers=(), **kw):
        s = _height_schedule([15.3], auto=True)
        hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
        hw.focus_model = (15000.0, 15.0)
        hw.focus_gain = 1.1
        hw.auto_answers = list(answers)
        log = []
        r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, **kw,
                           on_event=lambda k, d: log.append(d["text"]) if k == "log" else None)
        assert r.run(stop=2) == "done", log
        assert {c[1] for c in hw.calls if "focus" in c[0]} == {10000} and hw.mag == 1000
        return hw, [c[0] for c in hw.calls if "focus" in c[0]], log, r

    hw, how, log, r = run()
    assert how[0] == "autofocus far" and set(how[1:]) == {"autofocus"} and len(how) >= 3 and not hw.prompts
    assert r.grid_focus["wd_mm"] == pytest.approx(15.3, abs=0.002)
    assert hw.references and set(hw.references) == {1.0}  # the later ones compare with the first one's sharpness
    for bad in ("focus: no peak near FOCUS F 2048", RuntimeError("no microscope")):
        hw, how, log, _ = run([bad])  # the first
        assert how[:3] == ["autofocus far", "focus", "autofocus"] and len(hw.prompts) == 1
        assert hw.references[:2] == [None, 1.0]  # by hand: the next auto focus is the reference
        assert hw.prompts[0].startswith("Auto focus / stigmation failed: ") and str(bad) in hw.prompts[0]
        assert any("WARNING auto focus / stigmation failed" in t for t in log)
        hw, how, log, _ = run([None, bad])  # a later one
        assert how[:4] == ["autofocus far", "autofocus", "focus", "autofocus"] and len(hw.prompts) == 1
        assert hw.prompts[0].startswith("Auto focus failed: ") and str(bad) in hw.prompts[0]
        assert any("WARNING auto focus failed" in t for t in log)


@pytest.mark.parametrize("which", ["focus_far", "focus_near"])
def test_abort_during_the_auto_focus_ends_the_run(which):
    s = _height_schedule([15.3], auto=True)
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.focus_model = (15000.0, 15.0)
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES)
    real = getattr(hw, which)
    setattr(hw, which, lambda *a: (r.abort(), real(*a))[1])
    assert r.run(stop=2) == "aborted" and not hw.prompts and hw.mag == 1000


def test_the_beam_is_calibrated_at_the_chips_wd():
    # the mean of WD2x; the sample comes into focus 1.1 × faster with Z than nominal: a second try
    s = _height_schedule([15.25, 15.30, 15.35], mode="map")
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.focus_model = (15000.0, 15.02)  # in focus at WD 15.02 at Z_cal (WD0)
    hw.focus_gain = 1.1
    events = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: events.append((k, d)))
    assert r.target_wd() == pytest.approx(15.30)
    tol = r.focus_tolerance_mm()
    assert tol == pytest.approx(4 * hw.fine_step_mm)  # the fine-step floor beats DoF / 4
    assert r.run(stop=2) == "done", [d for k, d in events if k == "log"][-3:]
    focus = [c for c in hw.calls if c[0] == "focus"]
    assert len(focus) >= 3  # WD0 on the grid, then tries until within the tolerance
    zs = [c[3] for c in hw.calls if c[0] == "move" and len(c) == 4]
    assert zs[0] == 15000.0 and zs[1] == pytest.approx(15280.0) and zs[-1] == 15000.0  # Z' = Z_cal + (T − WD0)
    bc = [d["result"] for k, d in events if k == "beamcal"][0]
    assert abs(bc.condition.wd_mm - 15.30) < tol  # calibrated in focus at the chips' WD
    assert bc.position[2] == pytest.approx(15000.0 + 280.0 / 1.1 * 1.0, abs=2.0)
    back = [k for k, c in enumerate(hw.calls) if c[0] == "move" and len(c) == 4][-2]  # the last is the park
    assert hw.calls[back][3] == 15000.0 and hw.calls[back + 1] == ("wd", 15.3)  # back at Z_cal, the focus at T
    assert hw.captures == [(100.0, 1000, "Fast 2")]  # the grid image: full field, at the step's scan speed
    # one WD2 within the tolerance of the grid's focus: calibrated at Z_cal, no second focus on the grid
    s = _height_schedule([15.0011])
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.focus_model = (15000.0, 15.0)
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES).run(stop=2) == "done"
    assert len([c for c in hw.calls if c[0] == "focus"]) == 1  # the grid
    # no chip height: at Z_cal
    s = _height_schedule([15.3])
    s.chips[0].height = ChipHeight()
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES)
    assert r.target_wd() is None and r.run(stop=2) == "done"
    assert not [c for c in hw.calls if c[0] == "move" and len(c) == 4 and c[3] != 15000.0]
    # a disabled Exposure does not count
    s = _height_schedule([15.3])
    s[4].enabled = False
    assert ScheduleRunner(s, SimulatedHardware(), positions=POS, field_sizes=SIZES).target_wd() is None


def test_the_focus_by_hand_starts_at_the_last_wd_on_the_sample():
    """The WD noted on the calibration sample is set before the stage goes there (allowing for another Z);
    each focus by hand in the run is noted in its place."""
    s = _height_schedule([15.0])
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    noted = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, grid_focus={"wd_mm": 15.6, "z_um": Z_CAL - 300.0},
                       on_event=lambda k, d: noted.append(d["focus"]) if k == "grid_focus" else None)
    hw.focus_model = (Z_CAL, 15.0)  # in focus at the chip's WD: one prompt
    assert r.run(stop=2) == "done"
    calls = hw.calls
    i = calls.index(("wd", 15.9))  # 15.6 mm at 300 µm below Z_cal
    assert i < calls.index(("move", CALS.x, CALS.y, Z_CAL)) < next(k for k, c in enumerate(calls) if c[0] == "focus")
    assert noted == [{"wd_mm": 15.0, "z_um": Z_CAL}] and r.grid_focus == noted[0]
    # nothing known: the focus stays
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.refocus_wd = 15.0
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES).run(stop=2) == "done"
    assert not [c for c in hw.calls[: [c[0] for c in hw.calls].index("focus")] if c[0] == "wd"]


@pytest.mark.parametrize("auto", [False, True])
def test_the_wd_search_asks_when_it_does_not_converge(auto):
    """Not within the tries: the next focus is by hand, saying so; it goes on from there."""
    s = _height_schedule([15.3], auto=auto)
    SIZES[0].beamcal_config.focus_iterations = 4  # (the same of every size)
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.focus_model = (15000.0, 15.0)
    hw.focus_gain = 0.0  # the focus does not follow Z (wrong sample / stage)
    log = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: log.append(str(d)))
    ask = hw.ask_focus

    def ask_focus(text):
        if "did not reach" in text:
            hw.focus_gain = 1.0  # the user finds what was wrong
        return ask(text)

    hw.ask_focus = ask_focus
    assert r.run(stop=2) == "done", log[-3:]
    assert "The focus did not reach the chips' WD 15.3000 mm within 4 tries" in [p for p in hw.prompts if "did not" in p][0]
    how = [c[0] for c in hw.calls if "focus" in c[0]]
    assert how[:6] == (["autofocus far"] + ["autofocus"] * 4 if auto else ["focus"] * 5) + ["focus"]
    # never: the Z it has moved ends it (here at the schedule's largest Z move)
    s.settings.max_z_change_um = 1000.0
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.focus_model, hw.focus_gain = (15000.0, 15.0), 0.0
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: log.append(str(d)))
    assert r.run(stop=2) == "failed" and any("does the focus follow the stage Z" in t for t in log)
    # the tolerance: DoF / 4 when larger than 4 fine steps
    hw.dof_mm = 0.02
    assert r.focus_tolerance_mm() == pytest.approx(0.005)
    hw.fine_step_mm = None
    hw.dof_mm = None
    assert r.focus_tolerance_mm() == pytest.approx(0.002)


def test_the_focus_confirmed_by_hand_and_the_z_must_stay():
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    s = _schedule()
    _beam_cfg(BeamCalConfig(pixels=1000))
    s[1].auto_focus = False
    hw.refocus_wd = 15.21  # "the user" focuses at 15.21 mm
    events = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: events.append((k, d)))
    assert r.run(stop=2) == "done"
    assert not any(k == "wd1" for k, _ in events)  # no WD1: the focus is just where the user left it
    bc = [d["result"] for k, d in events if k == "beamcal"][0]
    assert bc.condition.wd_mm == pytest.approx(15.21)
    # the user nudged Z while focusing: Z moved back, a notice, the focus asked again – then calibrated
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0))
    real = hw.ask_focus
    prompts = []

    def nudged(text):
        prompts.append(text)
        if len(prompts) == 1:
            hw.z += 30.0
        return real(text)

    hw.ask_focus = nudged
    events = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: events.append((k, d)))
    assert r.run(stop=2) == "done" and hw.images == 1 and hw.stage_z() == pytest.approx(Z_CAL)
    assert len(prompts) == 2 and "focus is discarded" in prompts[1] and "focus is discarded" not in prompts[0]
    notes = [d["text"] for k, d in events if k == "notice"]
    assert len(notes) == 1 and "moved it back to 15000.0 µm" in notes[0]
    # Z off before the focus: moved to Z_cal first, a notice
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0))
    events = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: events.append((k, d)))
    hw.z = Z_CAL + 40.0
    assert r._first_focus(1, SIZES[0].beamcal_config) > 0  # (the focus step on its own)
    notes = [d["text"] for k, d in events if k == "notice"]
    assert hw.stage_z() == pytest.approx(Z_CAL) and len(notes) == 1 and "before the focus" in notes[0]
    # Z moving at every focus (drifting): the step fails after Z_NUDGE_TRIES prompts
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0))
    real = hw.ask_focus

    def moved(text):
        hw.z += 30.0
        return real(text)

    hw.ask_focus = moved
    log = []
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: log.append(str(d)))
    assert r.run(stop=2) == "failed" and hw.images == 0 and any(
        "changed during the focus 3 times in a row" in t for t in log)
    # Abort at the prompt: back to the step's magnification
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0))
    hw.focus_answer = False
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES)
    assert r.run() == "aborted" and r.states[1] == "aborted" and hw.images == 0 and hw.mag == 1000


def test_a_beam_calibration_outside_a_schedule():
    """From Field sizes…: as a schedule's step, with the field size's settings, as if the chips were in focus at
    its nominal WD; parked at the Faraday cup; a failure asks without offering the identity."""
    _beam_cfg(BeamCalConfig(pixels=1000))
    fs = next(f for f in SIZES if f.name == "100 µm")
    hw = SimulatedHardware(grid_at=((1000.0, 1000.0), 50.0), **TRUE_BEAM)
    hw.focus_model = (15000.0, 15.2)  # the grid in focus at WD 15.2 at Z_cal, not at the nominal 15
    events = []
    s = Schedule.from_ops([ColumnSetting(field_size="100 µm")])
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES, on_event=lambda k, d: events.append((k, d)))
    assert r.target_wd() is None and r.run_beam_calibration() == "done", events[-3:]
    assert r.target_wd() == fs.wd_mm == 15.0
    bc = [d["result"] for k, d in events if k == "beamcal"][0]
    assert bc.condition.field_size == "100 µm" and abs(bc.condition.wd_mm - 15.0) < r.focus_tolerance_mm()
    assert bc.position[2] == pytest.approx(14800.0, abs=3.0) and hw.captures == [(100.0, 1000, "Fast 2")]
    log = "\n".join(d["text"] for k, d in events if k == "log")
    assert "field size's nominal WD 15.0000 mm" in log and "chips' WD" not in log
    assert events[-1][1]["message"] == "beam calibration finished"
    assert hw.calls[-1][:3] == ("move", CUP.x, CUP.y)
    hw = SimulatedHardware()  # no grid: nothing to fall back to
    hw.error_answers = ["abort"]
    r = ScheduleRunner(s, hw, positions=POS, field_sizes=SIZES)
    assert r.run_beam_calibration() == "failed" and "fallback" not in hw.errors[0].choices and r.beamcals == []


# ====================================================================== settings, demo
def test_settings_positions_field_sizes_and_calibrations(tmp_path):
    s = LithoSettings(path=str(tmp_path / "l.json"))
    assert [(p.name, p.role) for p in s.stage_positions] == [("Calibration sample", "calibration"),
                                                             ("Faraday cup", "faraday"), ("Stage center", "centre")]
    for name in ("Faraday cup", "Stage center"):
        with pytest.raises(ValueError, match="always kept"):
            s.delete_position(name)
    assert s.stage_centre == (60000.0, 25000.0) and s.r_direction == 1
    s.set_position("Stage center", 61000.0, 24000.0)
    s.r_direction = -1
    assert s.cup_current_pa is None and s.cup_current_time is None
    s.set_cup_current(205.5, when=1_700_000_000.0)  # the Beam monitor's "Last measured at Faraday cup"
    t = LithoSettings.load(s.save())
    assert t.stage_centre == (61000.0, 24000.0) and t.r_direction == -1
    assert t.cup_current_pa == 205.5 and t.cup_current_time == 1_700_000_000.0
    s.set_position("Stage center", 60000.0, 25000.0)
    # no field size is selected: Z_cal is a field size's (1000 × its nominal WD), given where it is used
    assert not hasattr(s, "field_size") and s.z_cal("250 µm") == 11000.0 and s.z_cal("nope") is None
    s.set_position("Calibration sample", 100.0, 200.0)  # X, Y only: no Z is kept
    assert (s.calibration.x, s.calibration.y) == (100.0, 200.0)
    assert not hasattr(s.calibration, "dz") and not hasattr(s.calibration, "note")
    s.set_position("Faraday cup", 500.0, 600.0)
    assert (s.faraday.x, s.faraday.y) == (500.0, 600.0)
    # the user's own: Custom1, Custom2, …; renamed (not to a taken name, never the fixed ones), deleted
    assert s.custom_name() == "Custom1"
    s.add_position(s.custom_name(), 1.0, 2.0)
    assert s.custom_name() == "Custom2"
    s.rename_position("Custom1", " grid ")
    assert s.positions()["grid"].x == 1.0 and s.custom_name() == "Custom1"
    with pytest.raises(ValueError, match="exists already"):
        s.add_position("grid", 0, 0)
    with pytest.raises(ValueError, match="keeps its name"):
        s.rename_position("Faraday cup", "cup")
    s.add_position("other", 0, 0)
    with pytest.raises(ValueError, match="exists already"):
        s.rename_position("other", "grid")
    s.delete_position("other")
    s.delete_position("grid")
    with pytest.raises(ValueError, match="same name"):
        s.set_field_sizes([FieldSize("a", 100, 10), FieldSize("a", 200, 10)])
    res = FieldCalResult(S3000_AXES.matrix, Condition(500, None, 11.0, "250 µm"), 200.0, (0.0, 0.0), 0.01, 9)
    s.fieldcals["250 µm"] = res
    s.set_beamcal(BeamCalibration(sx=1.001, condition=Condition(500.0, None, 11.0, "250 µm")))
    s.set_beamcal(BeamCalibration(sx=1.002, condition=Condition(500.0, None, 11.4, "250 µm")))  # replaces
    s.set_beamcal(BeamCalibration(sx=1.003, condition=Condition(1200.0, None, 7.0, "100 µm")))
    s.save()
    t = LithoSettings.load(s.path)
    assert t.stage_positions == s.stage_positions and t.field_sizes == s.field_sizes
    assert np.allclose(t.fieldcal("250 µm").stage_to_beam, res.stage_to_beam) and t.fieldcal("100 µm") is None
    assert [b.sx for b in t.beamcals] == [1.002, 1.003]
    assert t.forget_beamcal(Condition(1200.0, None, None, "100 µm")) and len(t.beamcals) == 1
    # nothing about a selected field size, Z_cal or WD1 is saved; an older file's "field_size" is ignored
    t = LithoSettings.load(s.path)
    d = t.to_dict()
    assert not {"field_size", "wd1", "wd1_session"} & set(d)
    assert all(set(p) == {"name", "x", "y", "role"} for p in d["stage_positions"])
    # the exchange position: all five axes, in no list of positions
    default = {"X": 10000.0, "Y": 25000.0, "Z": 27000.0, "T": 0.0, "R": 0.0}
    assert t.exchange_position == default and not any("xchange" in n for n in t.positions())
    t.set_exchange_position(dict(default, Z=30000.0, R=-5.0, T=-0.5))
    t.save(str(tmp_path / "x.json"))
    assert (LithoSettings.load(str(tmp_path / "x.json")).exchange_position
            == dict(default, Z=30000.0, R=-5.0, T=-0.5))
    for bad in ({"X": 1.0}, dict(default, Y=-1.0), dict(default, Z=float("nan")),
                dict(default, T=-0.6), dict(default, T=60.5)):  # T: within its soft limits
        with pytest.raises((ValueError, KeyError)):
            t.set_exchange_position(bad)
        with open(tmp_path / "x.json", "w", encoding="utf-8") as fh:
            json.dump({"exchange_position": bad}, fh)
        assert LithoSettings.load(str(tmp_path / "x.json")).exchange_position == default
    d["field_size"] = "250 µm"
    with open(s.path, "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    assert not hasattr(LithoSettings.load(s.path), "field_size")
    from easyebl.litho.schedule import calibration_problem

    assert calibration_problem(t.calibration) is None and calibration_problem(None) == "no calibration sample"
    # a "Calibration sample" by name becomes the fixed one
    with open(s.path, "w", encoding="utf-8") as fh:
        json.dump({"stage_positions": [{"name": "old", "x": 1.0, "y": 2.0, "h": 8.0},
                                       {"name": "Calibration sample", "x": 5.0, "y": 6.0, "h": 3.0}]}, fh)
    t = LithoSettings.load(s.path)
    assert [p.name for p in t.stage_positions] == ["Calibration sample", "Faraday cup", "Stage center", "old"]
    assert t.positions()["old"].x == 1.0 and t.calibration.x == 5.0
    assert [f.name for f in t.field_sizes] == ["100 µm", "250 µm", "500 µm"]
    # one instance per file: the Lithography and the Microscope windows share it
    assert LithoSettings.shared(s.path) is LithoSettings.shared(str(tmp_path / "." / "l.json"))


def test_demo_files(demo):
    s = Schedule.load(demo["schedule"])
    assert [o.TYPE for o in s] == ["column", "beam_calibration", "field_calibration", "beam_current", "exposure"]
    assert s.chips[0].origin == ORIGIN and s.field_size == "250 µm"
    ps = plan(s, 100_000.0, S3000_AXES, library=PatternLibrary())
    p = ps[4]
    assert len(p.fields) == 9 and p.fields[0].is_global and sum(f.local_marker is not None for f in p.fields) == 8
    assert all(f.fov_check.ok for f in p.fields)
    d = Schedule.load(demo["dummy"])
    kw = _calibrated(mag=500, fs="250 µm")
    kw["field_sizes"] = None
    hw = SimulatedHardware(**DEMO_HW)
    assert ScheduleRunner(d, hw, **kw).run(N_FIXED) == "done" and len(hw.exposures) == 9
    # the whole schedule: the field size (×500, Z_cal 11000 µm; the WD 15 mm is more than 2 mm from the nominal
    # 11 mm: set to it), a stored beam calibration (nothing done at the sample); parked at the Faraday cup
    hw = SimulatedHardware(**DEMO_HW)
    d[1].mode = "stored"
    r = ScheduleRunner(d, hw, positions=POS, beamcals=[TRUE_BC],
                       calibration=_calibrated(mag=500, fs="250 µm")["calibration"])
    assert r.run() == "done" and len(hw.exposures) == 9
    assert r.states == ["done"] * len(d)  # the Beam current step's typed 100 pA
    assert hw.calls[0] == ("prepare",) and hw.calls[1] == ("move", 5000.0, 5000.0, 11000.0)  # at ×500 already
    assert hw.calls[2] == ("wd", 11.0)
    assert ("move", 1000.0, 1000.0, 11000.0) not in hw.calls and ("focus", 10000) not in hw.calls  # (not the sample)
    assert hw.calls[-1] == ("move", 3000.0, 1000.0, 11000.0)  # parked at the Faraday cup, Z_cal; the focus stays


def test_heights_and_the_plane_fit():
    (a, b, c), rms = fit_plane([(0, 0, 100), (100, 0, 110), (0, 100, 90), (100, 100, 100)])
    assert (a, b, c) == pytest.approx((100.0, 0.1, -0.1)) and rms == pytest.approx(0.0, abs=1e-9)
    with pytest.raises(ValueError, match="at least 3"):
        fit_plane([(0, 0, 1), (1, 0, 1)])
    with pytest.raises(ValueError, match="one line"):
        fit_plane([(0, 0, 1), (1, 1, 2), (2, 2, 3)])
    const = ChipHeight()  # Single height, no focus set yet (there is no "keep the focus")
    assert const.mode == "constant" and not const.ready and "no focus (WD) set" in const.problem()
    assert const.wd_at((0, 0)) is None and const.describe() == "no focus (WD) set"
    assert ChipHeight("constant", 0.0) == const  # 0: not set
    assert "outside 4–60 mm" in ChipHeight("constant", 2.0).problem()
    const.wd_mm, const.z_um = 11.25, 11000.0
    assert const.ready and const.wd_at((1e4, -1e4)) == 11.25 and const.tilt_mrad() is None
    assert const.problem(11000.5, check_z=True) is None  # within 1 µm
    assert "not at the field size's Z" in const.problem(11010.0, check_z=True)
    assert "the schedule has no field size" in const.problem(None, check_z=True)
    assert "WD 11.250 mm at Z 11000" in const.describe()
    m = ChipHeight("map", points=[(0, 0, 11.0), (1000, 0, 11.01), (0, 1000, 10.99)], z_um=11000.0)
    assert m.ready and m.wd_at((1200.0, 0.0)) == pytest.approx(11.012)
    assert m.tilt_mrad() == pytest.approx(math.hypot(10.0, 10.0))  # 10 µm of WD over 1 mm in x and in y
    assert ChipHeight.from_dict(m.to_dict()) == m and "3 pts" in m.describe() and m.wds() == [11.0, 11.01, 10.99]
    assert "at least 3" in ChipHeight("map", points=[(0, 0, 1)]).problem()
    for bad in ("tilted", "none"):
        with pytest.raises(ValueError):
            ChipHeight(bad)
    assert ChipHeight.from_dict({"mode": "none"}) == ChipHeight()
    chip = Chip("A", ORIGIN, height=m)
    assert chip.wd_at((0.0, 0.0)) == pytest.approx(11.0) and Chip("B").wd_at((0, 0)) is None
    assert Chip.from_dict(chip.to_dict()) == chip
    assert z_problem(5.0, None) and z_problem(None, 5.0) and z_problem(5.0, 5.9) is None


def test_the_fixed_first_steps(tmp_path):
    s = Schedule()
    assert [type(o) for o in s] == list(FIXED_STEPS) and s.field_size == "500 µm" and len(s.fields) == 1
    s.add(Exposure(chip="A"), Exposure(chip="B"))
    assert [s.is_fixed(i) for i in range(6)] == [True, True, True, True, False, False]
    assert [c.name for c in s.fields[0].chips] == ["A", "B"] and s.field_of(5) is s.fields[0]
    off = Schedule.from_ops([ColumnSetting(enabled=False), BeamCalibrationStep(enabled=False),
                             BeamCurrentStep(enabled=False)])
    # the steps are always on (Beam setting: set_beam; the beam steps: their modes)
    assert off[0].enabled and off[1].enabled and off[3].enabled
    assert s[1].mode == "measure" and s[3].mode == "centre"  # measured by default
    assert s[3].current_pa == 100.0  # the reference
    assert s[3].view_um is None and Schedule.from_dict(s.to_dict())[3].view_um is None  # the full field
    s.field_size = "250 µm"
    s[1].mode, s[3].mode, s[3].view_um = "off", "typed", 30.0
    t = Schedule.from_dict(s.to_dict())
    assert t.field_size == "250 µm" and [o.TYPE for o in t] == [o.TYPE for o in s]
    assert t[1].mode == "off" and t[3].mode == "typed" and t[3].view_um == 30.0
    with pytest.raises(ScheduleError, match="mode"):
        BeamCalibrationStep(mode="reuse")
    with pytest.raises(ScheduleError, match="mode"):
        BeamCurrentStep(mode="skip")
    # how it is measured is the field size's: not in a schedule, an older file's ignored
    d = s.to_dict()
    old = d["fields"][0]["beam_calibration"]
    assert set(old) == {"type", "label", "enabled", "mode", "auto_focus"}
    old["config"] = {"pixels": 3000, "pitch_um": 10.0}
    t = Schedule.from_dict(d)
    assert t[1].mode == "off" and not hasattr(t[1], "config") and t.to_dict() == s.to_dict()
    s[1].auto_focus = False  # the schedule's own
    assert Schedule.from_dict(s.to_dict())[1].auto_focus is False
    del old["auto_focus"]
    old["config"]["auto_focus"] = False  # (an older file had it there)
    assert Schedule.from_dict(d)[1].auto_focus is False


def test_each_field_size_has_its_calibration_settings(tmp_path):
    import json

    s = LithoSettings(path=str(tmp_path / "l.json"))
    a, b = s.field_sizes[:2]
    assert a.beamcal_config == BeamCalConfig() and a.beamcal_config is not b.beamcal_config
    a.beamcal_config.pitch_um, a.beamcal_config.max_rms_um = 10.0, 5.0
    b.fieldcal_config.position = "Faraday cup"
    t = LithoSettings.load(s.save())
    assert t.field_sizes == s.field_sizes and t.field_sizes[0].beamcal_config.pitch_um == 10.0
    assert t.field_sizes[0].fieldcal_config.position == "" and t.field_sizes[1].fieldcal_config.position == "Faraday cup"
    # an older file: one field calibration setting for all, which every field size starts with
    with open(s.path, encoding="utf-8") as fh:
        d = json.load(fh)
    assert "fieldcal_config" not in d
    for f in d["field_sizes"]:
        del f["beamcal_config"], f["fieldcal_config"]
    d["fieldcal_config"] = {"position": "tex", "step_fraction": 0.15}
    with open(s.path, "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    t = LithoSettings.load(s.path)
    assert [f.fieldcal_config.position for f in t.field_sizes] == ["tex"] * 3
    assert t.field_sizes[0].fieldcal_config is not t.field_sizes[1].fieldcal_config
    assert t.field_sizes[0].beamcal_config == BeamCalConfig()


def test_the_focus_follows_each_chip_and_z_stays(frac_gds):
    m = ChipHeight("map", points=[(0, 0, 15.1), (100, 0, 15.11), (0, 100, 15.09)], z_um=15000.0)
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN, height=m)])
    ps = plan(s, 100_000.0, S3000_AXES, library=PatternLibrary(), positions=POS, field_sizes=SIZES)
    assert [f.wd for f in ps[4].fields] == pytest.approx([15.1, 15.112, 15.122])
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done" and len(hw.exposures) == 3
    moves = [c for c in hw.calls if c[0] == "move"]
    assert all(len(c) == 3 for c in moves[:-1])  # X, Y only: Z stays (the last one parks at the calibration sample)
    assert [c[1] for c in hw.calls if c[0] == "wd"][:3] == pytest.approx([15.1, 15.112, 15.122])
    assert hw.z == 15000.0
    # constant: one WD
    s.chips[0].height = ChipHeight("constant", wd_mm=15.3, z_um=15000.0)
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done"
    assert {c[1] for c in hw.calls if c[0] == "wd"} == {15.3}  # the chip's (parked: the focus stays)
    # refused before the stage moves: not recorded
    s.chips[0].height = ChipHeight("constant")
    hw = SimulatedHardware(start=ORIGIN)
    log = []
    r = ScheduleRunner(s, hw, **_calibrated(), on_event=lambda k, d: log.append(str(d.get("message", ""))))
    assert r.run(N_FIXED) == "failed" and not hw.exposures
    assert not any(c[0] == "move" for c in hw.calls) and any("no focus (WD) set" in t for t in log), log
    # recorded at another Z than Z_cal: no check at run time (the Height dialog warned when it was recorded)
    s.chips[0].height = ChipHeight("constant", wd_mm=15.3, z_um=15100.0)
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done" and hw.exposures
    # the stage not at the field size's Z: moved there first (X / Y stay), then written
    s.chips[0].height = ChipHeight("constant", wd_mm=15.3, z_um=15000.0)
    hw = SimulatedHardware(start=ORIGIN, start_z=15200.0)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done" and hw.exposures
    assert [c for c in hw.calls if c[0] == "move"][0] == ("move", ORIGIN[0], ORIGIN[1], 15000.0)
    # a WD off the scale (the plane far out): refused at that field
    s.chips[0].height = ChipHeight("map", points=[(0, 0, 15.0), (1, 0, 25.0), (0, 1, 15.0)], z_um=15000.0)
    r = ScheduleRunner(s, SimulatedHardware(start=ORIGIN), **_calibrated())
    assert r.run(N_FIXED) == "failed"


def test_the_field_size_and_run_from_k(frac_gds):
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    s.chips[0].height = ChipHeight("constant", 15.2, z_um=Z_CAL)  # (not the nominal 15 mm)
    log = []

    def on(kind, d):
        log.append(str(d.get("message", d.get("text", ""))))

    # no field size is selected anywhere: the run sets the schedule's
    assert ScheduleRunner(s, SimulatedHardware(start=ORIGIN), **_calibrated(), on_event=on).run(N_FIXED) == "done"
    # run from k: a beam calibration needed (refused before anything moves) …
    log.clear()
    hw = SimulatedHardware(start=ORIGIN)
    r = ScheduleRunner(s, hw, **dict(_calibrated(), beamcals=[]), on_event=on)
    assert r.run(N_FIXED) == "failed" and not hw.exposures and hw.calls == [("prepare",), ("error", -1, "")]
    assert any("no beam calibration" in t for t in log), log
    # … the column set to the field size: its ×, its Z (X / Y stay); the WD kept within 2 mm of the nominal
    hw = SimulatedHardware(start=ORIGIN, magnification=2000, start_z=14000.0, wd_mm=13.0)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done" and hw.exposures
    assert hw.calls[1:3] == [("mag", 1000), ("move", ORIGIN[0], ORIGIN[1], 15000.0)]
    assert ("wd", 15.0) not in hw.calls and not any(c[0] == "focus" for c in hw.calls)  # (15.2: the chip's)
    hw = SimulatedHardware(start=ORIGIN, wd_mm=17.5)  # 2.5 mm off: set to the nominal
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done"
    assert hw.calls[1] == ("wd", 15.0)
    # no field calibration of the field size (NaN): the Exposure fails, nothing is written
    log.clear()
    kw = _calibrated()
    kw["calibration"] = None
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **kw, on_event=on).run(N_FIXED) == "failed" and not hw.exposures
    assert any("no field calibration" in t for t in log)
    # a start within the fixed steps runs from the first step
    hw = SimulatedHardware(start=ORIGIN, wd_mm=13.0)
    r = ScheduleRunner(s, hw, **_runnable(s))
    assert r.run(1) == "done" and ("focus", 10000) not in hw.calls  # the stored beam calibration: no focus
    assert r.states == ["done"] * 5
    # a second Field setting (the same field size, another beam; its Beam calibration skipped: the stored one)
    s.add(ColumnSetting(preset="default", field_size="100 µm"), BeamCalibrationStep(mode="stored"),
          BeamCurrentStep(mode="typed", current_pa=50.0), Exposure(chip="B", path=frac_gds, field_placement="bbox"))
    _focused(s)
    hw = SimulatedHardware(start=ORIGIN)
    r = ScheduleRunner(s, hw, **_calibrated())
    assert r.run(N_FIXED) == "done" and ("preset", "default") in hw.calls and r.current_pa == 50.0, r.states
    assert r.states[N_FIXED + 2] == "done" and [c for c in hw.calls if c[0] == "mag"] == []
    # its Beam setting off: the beam kept
    s.fields[1].column.set_beam = False
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done" and not any(c[0] == "preset" for c in hw.calls)


def test_a_run_starts_with_the_sem_running_and_parks_only_when_done(frac_gds):
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done"
    assert hw.calls[0] == ("prepare",) and hw.calls[-1] == ("move", 3000.0, 1000.0, 15000.0)  # at the Faraday cup
    hw = SimulatedHardware(start=ORIGIN)  # no Faraday cup recorded: the stage stays
    kw = _calibrated()
    kw["positions"] = {CALS.name: CALS}
    logs = []
    r = ScheduleRunner(s, hw, on_event=lambda kind, d: logs.append(d.get("text", "")) if kind == "log" else None,
                       **kw)
    assert r.run(N_FIXED) == "done" and not any(c[0] == "move" and c[1:3] == (3000.0, 1000.0) for c in hw.calls)
    assert any("Faraday cup's position" in m for m in logs)
    s.chips[0].height = ChipHeight("constant")  # no focus set: fails (the user aborts), the stage stays
    hw = SimulatedHardware(start=ORIGIN)
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "failed"
    assert hw.calls == [("prepare",), ("error", N_FIXED, "")]


def _frac_run(frac_gds, **hw_kw):
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    hw = SimulatedHardware(start=ORIGIN, **hw_kw)
    logs = []
    r = ScheduleRunner(s, hw, on_event=lambda kind, d: logs.append(d.get("text", d.get("message", "")))
                       if kind in ("log", "step") else None, **_calibrated())
    return s, hw, r, logs  # the log lines and the steps' messages


def test_an_error_in_a_field_asks_and_retries_only_that_field(frac_gds):
    """An error in a field: the user decides.  Retry repeats only that field (the others are not written
    twice); Ignore leaves it and goes on; Abort fails the run."""
    _, hw, r, _ = _frac_run(frac_gds)
    assert r.run(N_FIXED) == "done"
    n = len(hw.exposures)
    assert n >= 2
    _, hw, r, logs = _frac_run(frac_gds)
    hw.fail["move"] = [None, StageError("the stage did not reach the target")]  # the 2nd field's move
    hw.error_answers = ["retry"]
    assert r.run(N_FIXED) == "done" and r.states[N_FIXED] == "done"
    assert len(hw.exposures) == n  # every field once
    (e,) = hw.errors
    assert e.index == N_FIXED and e.where.startswith("field ") and f"(2/{n})" in e.where and not e.written
    assert e.choices == ("retry", "ignore", "abort") and "StageError" in e.error and e.link is None
    assert any("ERROR StageError" in m and "waiting for you" in m for m in logs)
    # Ignore: that field is left, the run goes on
    _, hw, r, logs = _frac_run(frac_gds)
    hw.fail["move"] = [None, StageError("stuck")]
    hw.error_answers = ["ignore"]
    assert r.run(N_FIXED) == "done" and len(hw.exposures) == n - 1 and len(r.ignored) == 1
    assert any("1 failed (ignored)" in m for m in logs) and any("1 error(s) ignored" in m for m in logs)
    # Abort (the default answer): failed, as before
    _, hw, r, _ = _frac_run(frac_gds)
    hw.fail["move"] = [None, StageError("stuck")]
    assert r.run(N_FIXED) == "failed" and r.states[N_FIXED] == "failed" and len(hw.exposures) == 1


def test_an_error_after_the_writing_began_says_so(frac_gds):
    _, hw, r, _ = _frac_run(frac_gds)
    assert r.run(N_FIXED) == "done"
    n = len(hw.exposures)
    _, hw, r, _ = _frac_run(frac_gds)
    hw.fail["expose_after"] = [RuntimeError("the DAQ stopped")]
    hw.error_answers = ["retry"]
    assert r.run(N_FIXED) == "done"
    assert hw.errors[0].written and "MAY BE ALREADY WRITTEN" in hw.errors[0].text()
    assert len(hw.exposures) == n + 1  # the field written again, as asked
    _, hw, r, _ = _frac_run(frac_gds)
    hw.fail["expose"] = [RuntimeError("the DAQ is busy")]  # refused before writing: nothing written
    hw.error_answers = ["retry"]
    assert r.run(N_FIXED) == "done" and not hw.errors[0].written and len(hw.exposures) == n


def test_a_step_error_retry_after_a_fix_or_ignore(frac_gds):
    s, hw, r, _ = _frac_run(frac_gds)
    h, s.chips[0].height = s.chips[0].height, ChipHeight("constant")  # no focus set on the chip

    def fix(report):
        s.chips[0].height = h  # the user fixes it, then Retry
        return "retry"

    hw.error_answers = [fix]
    assert r.run(N_FIXED) == "done" and len(hw.errors) == 1 and hw.exposures
    s.chips[0].height = ChipHeight("constant")
    _, hw2, _, _ = _frac_run(frac_gds)
    hw2.error_answers = ["ignore"]
    r2 = ScheduleRunner(s, hw2, **_calibrated())
    assert r2.run(N_FIXED) == "done" and r2.states[N_FIXED] == "failed" and not hw2.exposures
    assert len(r2.ignored) == 1
    s.chips[0].height = h


def test_an_uncertain_link_pauses_the_run_and_retry_resyncs(frac_gds):
    """The link went uncertain (a stage reply timed out): caught before the run / the next step or
    field, Retry resynchronises (again when it fails), Abort stops."""
    _, hw, r, logs = _frac_run(frac_gds)
    hw.link_state = "uncertain (no response to '#00R3' within 2 s)"
    hw.resync_fails = 1
    hw.error_answers = ["retry", "retry"]
    assert r.run(N_FIXED) == "done" and hw.exposures
    assert [c for c in hw.calls if c[0] == "resync"] == [("resync",), ("resync",)]
    e = hw.errors[0]
    assert e.index == -1 and e.choices == ("retry", "abort") and e.link.startswith("uncertain")
    assert "Retry reconnects the link" in e.text()
    assert any("could not be reconnected" in m for m in logs) and any("reconnected: stage at" in m for m in logs)

    class _Stalls(SimulatedHardware):  # the link goes uncertain at the 2nd field's move
        moves = 0

        def move_stage(self, x, y, z=None):
            self.moves += 1
            if self.moves == 2:
                self.link_state = "uncertain (no response to '#00R3')"
                raise RuntimeError("ConnectionUncertain: no response to '#00R3'")
            super().move_stage(x, y, z)

    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    hw = _Stalls(start=ORIGIN)
    hw.error_answers = ["retry"]
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done"
    assert hw.errors[0].link and ("resync",) in hw.calls
    hw = _Stalls(start=ORIGIN)  # abort
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "failed"


def test_the_park_at_the_faraday_cup_asks_retry_or_ignore(frac_gds):
    _, hw, r, _ = _frac_run(frac_gds)
    assert r.run(N_FIXED) == "done"
    moves = sum(c[0] == "move" for c in hw.calls)
    _, hw, r, logs = _frac_run(frac_gds)
    hw.fail["move"] = [None] * (moves - 1) + [StageError("stuck")]
    hw.error_answers = ["abort"]  # not offered: taken as Ignore
    assert r.run(N_FIXED) == "done" and hw.errors[-1].choices == ("retry", "ignore")
    assert any("not parked at the Faraday cup" in m for m in logs)
    _, hw, r, _ = _frac_run(frac_gds)
    hw.fail["move"] = [None] * (moves - 1) + [StageError("stuck")]
    hw.error_answers = ["retry"]
    assert r.run(N_FIXED) == "done" and hw.calls[-1] == ("move", 3000.0, 1000.0, 15000.0)


def test_abort_while_an_error_waits(frac_gds):
    _, hw, r, _ = _frac_run(frac_gds)
    hw.fail["move"] = [StageError("stuck")]

    def abort(report):
        r.abort()  # the run's Abort while the question is open
        return "retry"

    hw.error_answers = [abort]
    assert r.run(N_FIXED) == "failed" and not hw.exposures


def test_global_align_in_a_dummy_field_0(demo):
    """The Global Align markers in no field (but within one field size): Field 0 is aligned first,
    nothing written there, then every field in cell-name order; markers wider than a field: the
    Exposure cannot run."""
    gds = Schedule.load(demo["schedule"]).exposures[0].path
    chip = Chip("C", ORIGIN)
    e = Exposure(chip="C", path=gds, field_placement="bbox", layers=[1], global_align=True, global_markers=[(-200.0, -200.0), (-160.0, -160.0)])
    s = _schedule(e, fs="250 µm", chips=[chip])
    hw = SimulatedHardware(_rot(0.3), **DEMO_HW)
    events = []
    kw = _calibrated(mag=500, fs="250 µm")
    kw["field_sizes"] = None
    r = ScheduleRunner(s, hw, on_event=lambda k, d: events.append((k, d)), **kw)
    assert r.run(N_FIXED) == "done" and len(hw.exposures) == 9
    names = [d["name"] for k, d in events if k == "field" and d["state"] == "running"]
    assert names[0] == FIELD0_NAME and names[1:] == sorted(names[1:]) and len(names) == 10
    e.global_markers = [(-200.0, -200.0), (200.0, 200.0)]  # wider than a field: cannot run
    log = []
    r = ScheduleRunner(s, SimulatedHardware(_rot(0.3), **DEMO_HW), on_event=lambda k, d: log.append(d.get("text", "")),
                       **kw)
    assert r.run(N_FIXED) == "failed" and any("do not fit in one field" in t for t in log)


def test_local_markers_cover_as_many_fields_as_possible(frac_gds):
    """Nearest-centre alone would give F1 both markers; the assignment covers both fields."""
    lib = PatternLibrary()
    e = Exposure(chip="c", path=frac_gds, field_placement="bbox", local_align=True, local_markers=[(50.0, 0.0), (10.0, 0.0)])
    f = exposure_fields(e, lib)
    a = assign_markers(f, e, 200.0)  # ±100 µm: (50, 0) is in F1 and F2 #2, (10, 0) only in F1
    assert a.marker_field == [1, 0] and a.local == {0: (10.0, 0.0), 1: (50.0, 0.0)}
    assert any("1 field(s) without a Local marker: F2 #3" in w for w in a.warnings)
    # several ways to cover the same fields: the nearest centres
    e.local_markers = [(20.0, 0.0), (5.0, 0.0), (130.0, 0.0)]
    a = assign_markers(f, e, 200.0)
    assert a.local[0] == (5.0, 0.0) and a.marker_field[0] in (1, 2) and a.marker_field[2] in (1, 2)


def test_exposure_points_and_beam_time():
    from easyebl.litho.geometry import Dot, Polygon, Polyline
    from easyebl.litho.schedule import exposure_points, format_duration

    pat = Pattern([rectangle(0, 0, 1.0, 1.0), Polygon(np.array([[0, 0], [2, 0], [2, 1], [0, 1]], float),
                                                      dose_factor=0.5),
                   Polyline(np.array([[0, 0], [0.4, 0]], float)), Dot(1.0, 1.0, dose_factor=2.0)])
    # 1 µm² / (0.02 µm)² = 2500 points; 2 µm² × 0.5 = 2500; 0.4 µm / 0.02 = 20; a dot × 2
    assert exposure_points(pat, 0.02) == pytest.approx(2500 + 2500 + 20 + 2)
    assert format_duration(0.0012) == "1.2 ms" and format_duration(3.4) == "3.4 s"
    assert format_duration(320) == "5 min 20 s" and format_duration(7500) == "2 h 05 min"


def test_clip_pattern_cuts_polygons_and_lines_at_a_box():
    from easyebl.litho.geometry import Dot, Polygon, Polyline, clip_pattern

    u = Polygon(np.array([[0, 0], [10, 0], [10, 10], [8, 10], [8, 2], [2, 2], [2, 10], [0, 10]], float))  # a U
    line = Polyline(np.array([[-5, 1], [5, 1], [5, 20], [6, 20], [6, 1]], float))
    pat, cut = clip_pattern(Pattern([u, rectangle(1, 1, 2, 2), Dot(20, 0), Dot(1, 1), line]), (-1, -1, 5, 5))
    assert cut == 3 and [e.kind for e in pat] == ["area", "area", "dot", "line"]
    assert pat[0].area == pytest.approx(5 * 2 + 2 * 3)  # the U's bottom bar and its left leg up to y = 5
    assert pat[1].area == pytest.approx(1.0)  # inside: as it is
    assert np.allclose(pat[3].points, [[-1, 1], [5, 1], [5, 5]])  # cut where it leaves; the part outside dropped


def test_exposure_array(frac_gds):
    from easyebl.litho.coords import FieldMap
    from easyebl.litho.schedule import CLIP_MARGIN_UM, exposure_fields, field_pattern

    lib = PatternLibrary()
    e = Exposure(chip="A", path=frac_gds, field_placement="bbox", layers=[1], array=True, array_n=(3, 2), array_pitch=(30.0, -20.0),
                 array_dose_step=0.25)
    cps = e.array_copies()
    assert [c[:2] for c in cps] == [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)]  # X fastest
    assert cps[4][2:] == (30.0, -20.0, 2.0) and e.array_dose_factors() == (1.0, 2.25)  # 1 + 4 × 0.25
    e.array_centered = True
    assert e.array_copies()[0][2:4] == (-30.0, 10.0)
    e.array_centered = False
    assert "array 3×2" in e.title()
    back = Exposure.from_dict(e.to_dict())
    assert (back.array, back.array_n, back.array_pitch, back.array_dose_step, back.array_same_field) == (
        True, (3, 2), (30.0, -20.0), 0.25, True)
    with pytest.raises(ScheduleError, match="below 0"):
        Exposure(chip="A", path=frac_gds, field_placement="bbox", array=True, array_n=(3, 1), array_dose_step=-0.6)

    # in the same field: every field holds the copies, cut at the field's edge
    plain = exposure_fields(Exposure(chip="A", path=frac_gds, field_placement="bbox", layers=[1]), lib)
    flds = exposure_fields(e, lib)
    assert [f.name for f in flds] == [f.name for f in plain] and all(f.clip for f in flds)
    f1 = flds[[f.name for f in flds].index("F1 #1")]  # an 80 µm square at the field's centre
    whole = lib.get(f1.spec(e))
    assert len(whole) == 6 and sorted(el.dose_factor for el in whole) == [1.0, 1.25, 1.5, 1.75, 2.0, 2.25]
    pat = field_pattern(f1, e, lib, None, 100.0)
    h = 50.0 - CLIP_MARGIN_UM
    assert np.abs(np.vstack([el.points for el in pat])).max() <= h + 1e-9
    # x: [-40, 40], [-10, 70] → [-10, h], [20, 100] → [20, h]; y: [-40, 40], [-60, 20] → [-h, 20]
    assert sum(el.area for el in pat) == pytest.approx((80 + h + 10 + h - 20) * (80 + 20 + h))
    assert pat[0].area == pytest.approx(6400.0) and pat[0].dose_factor == 1.0  # copy (0, 0) whole
    # cut in the beam's frame: a rotated field map still keeps every vertex inside
    a = np.deg2rad(10.0)
    fm = FieldMap(np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]), np.zeros(2))
    assert not check_field(lib.get(f1.spec(e)), fm, 100.0).ok
    assert check_field(field_pattern(f1, e, lib, fm, 100.0), fm, 100.0).ok

    # every copy a field of its own: shifted centres, the copy's dose factor, nothing cut
    e.array_same_field = False
    flds = exposure_fields(e, lib)
    assert len(flds) == 6 * len(plain) and not any(f.clip for f in flds)
    names = [f.name for f in flds]
    k = names.index("F1 #1 [1,1]")
    c0 = plain[[f.name for f in plain].index("F1 #1")].centre_ccs
    assert flds[k].centre_ccs == pytest.approx((c0[0] + 30.0, c0[1] - 20.0))
    p = field_pattern(flds[k], e, lib, None, 100.0)
    assert len(p) == 1 and p[0].dose_factor == 2.0 and p[0].area == pytest.approx(6400.0)
    assert np.allclose(p[0].bbox, (-40, -40, 40, 40))  # in its own field: as the original


# ---------------------------------------------------------------- output rate
class _RateHardware(SimulatedHardware):
    def output_rate(self):
        return 2e6

    def max_output_rate(self):
        return 2e6


def test_exposures_stream_at_the_daq_output_rate(demo):
    hw = _RateHardware(_rot(0.25), **DEMO_HW, **TRUE_BEAM)
    logs = []
    state, _, _ = _demo_run(demo, hw, TRUE_BC, local=False,
                            on_event=lambda k, d: logs.append(d.get("text", "")) if k == "log" else None)
    assert state == "done" and hw.exposures
    assert {rec["settings"].rate for rec in hw.exposures} == {2e6}
    assert any("streaming at 2 MS/s (0.5 µs / sample)" in m for m in logs)


def test_the_schedule_rate_overrides_the_daq_rate_within_its_limit(demo, monkeypatch):
    from easyebl.litho.compiler import scan_settings

    assert scan_settings({}, 2e6, 2e6).rate == 2e6
    assert scan_settings({"rate": 500e3}, 2e6, 2e6).rate == 500e3
    assert scan_settings({}, None, None).rate == 500e3  # no DAQ: the compiler's default
    with pytest.raises(ValueError, match="above the DAQ's output limit 2 MS/s"):
        scan_settings({"rate": 4e6}, 2e6, 2e6)
    load = Schedule.load
    monkeypatch.setattr(Schedule, "load", lambda p: (lambda s: (s.vector_settings.update(rate=4e6), s)[1])(load(p)))
    hw = _RateHardware(_rot(0.25), **DEMO_HW, **TRUE_BEAM)
    state, r, _ = _demo_run(demo, hw, TRUE_BC, local=False)
    assert state == "failed" and not hw.exposures  # refused before anything is written


def test_backend_hardware_output_rate():
    from types import SimpleNamespace

    from easyebl.hal.config import DAQConfig
    from easyebl.hal.simulated import SimulatedBackend
    from easyebl.litho.module.hardware import BackendHardware

    cfg = DAQConfig.usb6363()
    hw = BackendHardware.__new__(BackendHardware)
    hw.manager = SimpleNamespace(config=cfg, backend=object())
    assert hw.max_output_rate() == pytest.approx(2e6) and hw.output_rate() == pytest.approx(2e6)
    hw.manager = SimpleNamespace(config=cfg, backend=SimulatedBackend(cfg))
    assert hw.output_rate() == pytest.approx(500e3) and hw.max_output_rate() == pytest.approx(2e6)
    hw.manager = None
    assert hw.output_rate() is None


def test_a_field_size_sets_the_scan_rotation():
    """A field size's scan rotation (whole degrees; 0: off) is set with its magnification when its Field setting
    runs – only when the SEM's differs."""
    fs = FieldSize("r", 1000, 15.0, 30)
    assert fs.describe() == "r: ×1000, WD 15 mm, rotation 30°" and FieldSize.from_dict(fs.to_dict()) == fs
    assert FieldSize.from_dict({"name": "x", "magnification": 1000, "wd_mm": 15.0}).rotation_deg == 0
    assert SIZES[0].describe() == "100 µm: ×1000, WD 15 mm"
    assert FieldSize("n", 1000, 15.0, -5).describe().endswith("rotation -5°")  # negative: sent as 355°
    for bad in (-181, 360, 1.5):
        with pytest.raises(ValueError):
            FieldSize("r", 1000, 15.0, bad)
    sizes = [fs] + SIZES
    s = _schedule(fs="r")
    hw = SimulatedHardware()
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=sizes).run(stop=1) == "done"
    assert ("rotation", 30) in hw.calls and hw.rotation == 30
    hw.calls.clear()
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=sizes).run(stop=1) == "done"
    assert not any(c[0] == "rotation" for c in hw.calls)  # already there
    s.field_size = "100 µm"  # rotation 0: off
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=sizes).run(stop=1) == "done"
    assert ("rotation", 0) in hw.calls and hw.rotation == 0
    sizes[0] = FieldSize("r", 1000, 15.0, -5)
    s.field_size = "r"
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=sizes).run(stop=1) == "done" and hw.rotation == 355
    hw.calls.clear()
    assert ScheduleRunner(s, hw, positions=POS, field_sizes=sizes).run(stop=1) == "done"
    assert not any(c[0] == "rotation" for c in hw.calls)  # 355 read back is −5


def test_runner_reports_its_calculations_and_abort_stops_a_compile(frac_gds):
    """Reading the GDS, preparing and compiling each field: "busy" events (the progress dialog), each
    closed by "idle"; Abort during a compile stops it before anything is written."""
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    events = []
    hw = SimulatedHardware(start=ORIGIN)
    hw.compile_jobs = True
    r = ScheduleRunner(s, hw, on_event=lambda k, d: events.append((k, d)), **_calibrated())
    assert r.run(N_FIXED) == "done" and hw.exposures
    busy = [(k, d) for k, d in events if k in ("busy", "idle")]
    texts = [d["text"] for k, d in busy if k == "busy"]
    assert texts[0] == f"Reading {frac_gds.replace(chr(92), '/').rsplit('/', 1)[-1]}"
    assert any(t.startswith("Preparing field ") for t in texts)
    comp = [d for k, d in busy if k == "busy" and d["text"].startswith("Compiling field ")]
    assert comp and comp[0]["text"].endswith(" shapes") and "(1/" in comp[0]["text"]
    assert {d["detail"] for d in comp} >= {""} and all(0.0 <= d["fraction"] < 1.0 for d in comp)
    assert busy[-1][0] == "idle" and sum(k == "idle" for k, _ in busy) >= len(hw.exposures) + 1
    # Abort while a field compiles: the run stops, the field not written
    hw2 = SimulatedHardware(start=ORIGIN)
    hw2.compile_jobs = True

    def on_event(kind, data):
        if kind == "busy" and data.get("detail") == "filling areas":
            r2.abort()

    r2 = ScheduleRunner(s, hw2, on_event=on_event, **_calibrated())
    assert r2.run(N_FIXED) == "aborted" and not hw2.exposures


def test_an_exposure_moves_the_stage_to_the_field_sizes_z_with_a_notice(frac_gds):
    """The stage Z off the field size's Z when an Exposure starts: moved there (X / Y stay), a notice
    for the user, and the Exposure written – not an error."""
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    hw = SimulatedHardware(start=ORIGIN)
    events = []

    def on(kind, d):
        events.append((kind, d))
        if kind == "step" and d["index"] == N_FIXED and d["state"] == "running":
            hw.z += 120.0  # (someone moved Z after the column was set)

    r = ScheduleRunner(s, hw, on_event=on, **_calibrated())
    assert r.run(N_FIXED) == "done" and hw.exposures
    notes = [d for k, d in events if k == "notice"]
    assert len(notes) == 1 and notes[0]["title"] == "Stage Z" and f"{Z_CAL + 120:.1f}" in notes[0]["text"]
    assert hw.stage_z() == pytest.approx(Z_CAL)
    zmoves = [c for c in hw.calls if c[0] == "move" and len(c) > 3 and c[3] == pytest.approx(Z_CAL)]
    assert zmoves and zmoves[0][1:3] == pytest.approx(tuple(ORIGIN), abs=1.0)  # (the last: parked at the cup)


def test_a_failed_beam_calibration_may_fall_back_to_off(frac_gds):
    """Measure fails (no grid at the calibration sample): Retry / Use Off (identity) / Abort; Use Off goes
    on with the identity (this run only), Abort fails the run."""
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    s[1].mode = "measure"
    _beam_cfg(BeamCalConfig(pixels=600))
    stored = BeamCalibration(sx=1.01, condition=Condition(1000.0, None, 15.0, "100 µm"))
    hw = SimulatedHardware(start=ORIGIN)  # no grid there: the fit fails
    hw.error_answers = ["fallback"]
    r = ScheduleRunner(s, hw, **_calibrated(bc=stored))
    assert r.run() == "done" and hw.exposures
    rep = hw.errors[0]
    assert rep.choices == ("retry", "fallback", "abort") and rep.fallback == "Use Off (identity) and continue"
    assert r.states[1] == "done" and r.beamcal(Condition(1000.0, None, 15.0, "100 µm")).is_identity
    hw = SimulatedHardware(start=ORIGIN)
    hw.error_answers = ["abort"]
    assert ScheduleRunner(s, hw, **_calibrated(bc=stored)).run() == "failed" and not hw.exposures


def test_use_stored_without_one_stops_the_run_before_it_starts(frac_gds):
    s = _schedule(Exposure(chip="A", path=frac_gds, field_placement="bbox"), chips=[Chip("A", ORIGIN)])
    s[1].mode = "stored"
    kw = _calibrated()
    ps = plan(s, 1e5, positions=POS, field_sizes=SIZES, calibration=kw["calibration"], beamcals=[])
    assert any("no beam calibration stored for field size 100 µm" in e for e in ps[1].errors)
    ps = plan(s, 1e5, positions=POS, field_sizes=SIZES, calibration=kw["calibration"], beamcals=kw["beamcals"])
    assert not ps[1].errors and ps[1].beamcal is kw["beamcals"][0]
    s[1].mode = "off"  # the identity in force: the Exposure is planned with it, nothing stored needed
    ps = plan(s, 1e5, positions=POS, field_sizes=SIZES, calibration=kw["calibration"], beamcals=[])
    assert not ps[1].errors and ps[1].beamcal.is_identity and not ps[N_FIXED].errors


def test_global_align_predicts_each_marker_from_the_ones_before(demo):
    """The first pass one marker at a time: after one the shift, after two the rotation and scale, after
    three the full affine – each prediction closer; the confirmation pass from the whole first pass."""
    from easyebl.litho.demo import MARK

    marks = [(-MARK, -MARK), (MARK, MARK), (MARK, -MARK), (-MARK, MARK)]
    s = _schedule(Exposure(chip="C", global_align=True, global_markers=marks), fs="250 µm",
                  chips=[Chip("C", ORIGIN)])
    sample = np.array([[1.002, 0.003], [0.0, 0.998]]) @ _rot(0.4)  # rotated, scaled, sheared …
    # … about a point 2.5 mm away: the chip also off by ≈ 17 µm
    hw = SimulatedHardware(sample, **{**DEMO_HW, "pivot": (ORIGIN[0] - 2000.0, ORIGIN[1] - 1500.0)})
    kw = _calibrated(mag=500, fs="250 µm")
    kw["field_sizes"] = None
    log = []
    r = ScheduleRunner(s, hw, on_event=lambda k, d: log.append(d.get("text", "")), **kw)
    assert r.run(N_FIXED) == "done" and len(hw.measurements) == 8  # 4 markers, twice
    off = [float(np.hypot(*(np.asarray(m) - req.predicted_xcs))) for req, m in hw.measurements]
    first, confirm = off[:4], off[4:]
    assert first[0] > 10.0  # the nominal map: well off
    assert first[1] < 0.05 * first[0] and first[2] < first[1] and first[3] < 1e-6, first  # each closer (3: the
    # shear is left – 2 markers fit rotation and uniform scale)
    assert max(confirm) < 1e-6
    assert sum("Global Align, global marker" in t for t in log) == 4  # a line per marker of the first pass
    g = r.chips["C"]
    np.testing.assert_allclose(g.to_scs(np.array(marks)), hw.true_position(Chip("C", ORIGIN).nominal(hw.axes)
                                                                             .to_scs(np.array(marks))), atol=1e-6)


# ====================================================================== the magnification kept
class _MagHardware(SimulatedHardware):
    """Notes the magnification the markers and fields were done at."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.marked, self.written = [], []

    def measure_marks(self, requests):
        self.marked.append(self.mag)
        return super().measure_marks(requests)

    def expose(self, *a):
        rec = super().expose(*a)
        self.written.append(self.mag)
        return rec


def _mag_run(demo, mode="stored", current="typed", on_step=None):
    """The demo schedule (×500) from its first step, the beam calibration *mode* (nothing measured);
    *on_step(hw, i)*: what "the user" does when step *i* is done."""
    s = Schedule.load(demo["schedule"])
    kw = _calibrated(mag=500, fs="250 µm")
    kw["field_sizes"] = None  # the defaults: "250 µm" is ×500
    s[1].mode, s[3].mode, s[3].current_pa = mode, current, 100.0
    hw = _MagHardware(**{**DEMO_HW, "magnification": 1000}, cup_at=((CUP.x, CUP.y), 5.0))
    logs = []

    def event(kind, d):
        if kind == "log":
            logs.append(d["text"])
        elif kind == "step" and d.get("state") == "done" and on_step is not None:
            on_step(hw, d["index"])

    return hw, ScheduleRunner(s, hw, on_event=event, **kw), logs


@pytest.mark.parametrize("mode", ["stored", "off"])
@pytest.mark.parametrize("after", [0, 1, 2])
def test_a_magnification_changed_between_the_steps_is_set_back(demo, mode, after):
    """Nothing measured for the beam calibration or the current: the markers and the fields are still at the
    field size's magnification."""
    hw, r, logs = _mag_run(demo, mode, on_step=lambda hw, i: setattr(hw, "mag", 800.0) if i == after else None)
    assert r.run() == "done", logs
    assert set(hw.marked) == set(hw.written) == {500.0}
    assert r.field == pytest.approx(200.0)
    assert [t for t in logs if "WARNING the magnification was ×800, not ×500" in t]


def test_an_untouched_magnification_is_set_once(demo):
    hw, r, logs = _mag_run(demo)
    assert r.run() == "done", logs
    assert [c for c in hw.calls if c[0] == "mag"] == [("mag", 500)] and not [t for t in logs if "WARNING the mag" in t]


def test_a_magnification_changed_while_marking_marks_again(demo):
    hw, r, logs = _mag_run(demo)
    real = hw.measure_marks

    def marks(reqs):
        got = real(reqs)
        if len(hw.marked) == 1:
            hw.mag = 2000.0  # zoomed to see the marker better
            got = [(x + 5, y) for x, y in got]
        return got

    hw.measure_marks = marks
    assert r.run() == "done", logs
    assert set(hw.marked) == set(hw.written) == {500.0}
    assert sum("mark again" in t for t in logs) == 1
    assert not any("pass 3" in t for t in logs)  # the wrong marks were not used


def test_a_magnification_changed_while_compiling_is_set_back_before_the_beam_writes(demo):
    hw, r, logs = _mag_run(demo)
    hw.compile_jobs = True
    real = type(hw).expose
    n = []

    def expose(pattern, params, transform, settings):
        check = hw.before_stream

        def before():
            hw.mag = 800.0  # turned during the compile
            check()
            n.append(hw.mag)

        hw.before_stream = before
        return real(hw, pattern, params, transform, settings)

    hw.expose = expose
    assert r.run() == "done", logs
    assert n and set(n) == {500.0} and set(hw.written) == {500.0}
    assert hw.before_stream is None


def test_a_magnification_the_sem_does_not_take_stops_the_run(demo):
    hw, r, logs = _mag_run(demo)
    hw.set_magnification = lambda mag: hw.field_um()  # (the SEM stays at ×1000)
    assert r.run() in ("failed", "aborted")
    assert not hw.written and any("reads ×1000 after setting ×500" in e.error for e in hw.errors)


def test_a_beam_calibration_is_refused_when_the_magnification_changed_during_it(demo):
    hw, r, logs = _mag_run(demo, "measure")
    r.fs_name = "250 µm"
    r._set_magnification("test")
    hw.mag = 800.0
    with pytest.raises(ScheduleError, match="changed to ×800 during the beam calibration"):
        r._magnification_kept("test", "the beam calibration")
    assert hw.mag == 500


def test_the_magnification_is_asked_of_the_sem_not_taken_from_the_last_reading():
    """The background reading may be seconds old (or off): the run's check reads the SEM."""
    from concurrent.futures import Future
    from types import SimpleNamespace

    from easyebl.litho.module.hardware import BackendHardware

    class Sem:
        shown, real = 500, 800

        def magnification(self):
            return self.shown

        def refresh(self, items):
            assert items == ("MAG",)
            self.shown = self.real
            f = Future()
            f.set_result({})
            return f

    applied = []
    hw = BackendHardware.__new__(BackendHardware)
    hw.bundle = SimpleNamespace(sem=Sem(), connected=True, field_scale=SimpleNamespace(apply=lambda: applied.append(1)))
    assert hw.magnification() == 500 and hw.read_magnification() == 800 and applied


def test_the_beam_monitor_is_cleared_as_each_field_is_written(demo):
    """Just before each field's write (after its stage move and markers) the beam monitor is cleared; a field
    with nothing to write (alignment only) leaves it."""
    hw, r, logs = _mag_run(demo)
    real = type(hw).expose

    def expose(pattern, params, transform, settings):
        hw.calls.append(("expose",))
        return real(hw, pattern, params, transform, settings)

    hw.expose = expose
    assert r.run() == "done", logs
    seq = [c[0] for c in hw.calls if c[0] in ("clear_monitor", "expose", "align")]
    writes = [c for c in seq if c == "expose"]
    assert writes and [c for c in seq if c != "align"] == ["clear_monitor", "expose"] * len(writes)


class _Point:
    start, info = 1000, {}

    def describe(self):
        return "stopped after 1 s of 4 s (25 % of the field)"


def _dry(point):
    from easyebl.hal import StreamUnderflowError

    e = StreamUnderflowError("output underflow")
    e.resume_point = point
    return e


def test_an_exposure_is_resumed_from_the_break_point(frac_gds):
    _, hw, r, _ = _frac_run(frac_gds)
    assert r.run(N_FIXED) == "done"
    n = len(hw.exposures)
    # Resume, dry again, Resume: no field written twice
    _, hw, r, logs = _frac_run(frac_gds)
    p, q = _Point(), _Point()
    hw.fail["expose_after"] = [None, _dry(p)]
    hw.fail["resume"] = [_dry(q)]
    hw.error_answers = ["resume", "resume"]
    assert r.run(N_FIXED) == "done" and len(hw.exposures) == n
    assert [c[1] for c in hw.calls if c[0] == "resume"] == [p, q]
    assert hw.errors[0].choices == ("resume", "retry", "ignore", "abort")
    assert "25 % of the field" in hw.errors[0].text() and "Resume goes on from there" in hw.errors[0].text()
    assert any("resumed at" in m for m in logs) and not r.ignored
    # the other answers, asked once only
    for ans, state, k in (("retry", "done", n + 1), ("ignore", "done", n), ("abort", "failed", 2)):
        _, hw, r, _ = _frac_run(frac_gds)
        hw.fail["expose_after"] = [None, _dry(p)]
        hw.error_answers = [ans]
        assert r.run(N_FIXED) == state and len(hw.exposures) == k and len(hw.errors) == 1
        assert not any(c[0] == "resume" for c in hw.calls)


def test_an_exposure_is_not_resumed_after_the_stage_moved(frac_gds):
    _, hw, r, _ = _frac_run(frac_gds)
    hw.fail["expose_after"] = [_dry(_Point())]

    def moved(_report):
        hw.readback = hw.readback + 5.0
        return "resume"

    hw.error_answers = [moved, "abort"]
    assert r.run(N_FIXED) == "failed"
    assert "not resumed" in hw.errors[1].error and hw.errors[1].written
    assert not any(c[0] == "resume" for c in hw.calls)


#: the sample turned by 0.3° about a point 3 mm away: the chip is ≈ 16 µm off, more than the patterns' 10 µm of room
OFF_CHIP = dict(pivot=(ORIGIN[0] + 3000.0, ORIGIN[1]), start=ORIGIN, magnification=1000)


def _off_run(op, answers, **kw):
    s = _schedule(op, chips=[Chip("A", ORIGIN)])
    hw = SimulatedHardware(_rot(0.3), **{**OFF_CHIP, **kw})
    hw.field_answers = list(answers)
    ev = []
    r = ScheduleRunner(s, hw, on_event=lambda k, d: ev.append((k, d)), **_calibrated())
    return r.run(N_FIXED), hw, r, ev, s


def _landed(hw, op, path):
    nominal = Chip("A", ORIGIN).nominal(S3000_AXES)
    by = {tuple(np.round(f.centre_ccs, 3)): f for f in exposure_fields(op, None)} if path else {}
    return [min(hw.placement_error(rec, c, nominal) for c in by) for rec in hw.exposures]


def test_a_global_align_offset_out_of_the_field_is_taken_up_by_the_stage(frac_gds):
    """Retry: the stage moves by the offset, the markers are aligned again in full (two passes), from the
    alignment before; the pattern is then written where it belongs."""
    op = Exposure(chip="A", path=frac_gds, field_placement="bbox", layers=[1], global_align=True,
                  global_markers=[(-30, -30), (30, 30)])
    state, hw, r, ev, _ = _off_run(op, ["retry"])
    assert state == "done" and len(hw.exposures) == 3, [d for k, d in ev if k == "log"]
    (ask,) = [c for c in hw.calls if c[0] == "out_of_field"]
    assert ask[2] and "outside the field" in ask[1] and "aligned again" in ask[1]
    labels = [m[0].label for m in hw.measurements]
    assert len(labels) == 8 and labels[:4] == labels[4:]  # two markers × two passes, twice
    # the second time they are where they are predicted
    for req, got in hw.measurements[4:]:
        assert np.allclose(req.predicted_xcs, got, atol=1e-3)
    assert max(_landed(hw, op, frac_gds)) < 1e-2
    assert abs(hw.exposures[0]["transform"].shift).max() < 1e-3  # no beam shift left
    pts = [d["points"] for k, d in ev if k == "out_of_field"]
    assert len(pts) == 2 and pts[1] is None and 1 <= len(pts[0]) <= 4
    assert np.allclose(np.abs(pts[0]), 40.0)  # the corners of F1, in chip coordinates


def test_a_local_marker_offset_out_of_the_field_is_taken_up_too(frac_gds):
    """Every field with a Local marker: asked, moved and aligned again by itself."""
    op = Exposure(chip="A", path=frac_gds, field_placement="bbox", layers=[1], local_align=True,
                  local_markers=[(0, 0), (120, 0), (220, 0)])
    state, hw, r, ev, _ = _off_run(op, ["retry", "retry", "retry"])
    assert state == "done" and len(hw.exposures) == 3 and len(hw.measurements) == 6
    for req, got in hw.measurements[1::2]:
        assert np.allclose(req.predicted_xcs, got, atol=1e-3)
    assert all(abs(e["transform"].shift).max() < 1e-3 for e in hw.exposures)
    # Skip, then Abort
    state, hw, r, ev, _ = _off_run(op, ["skip", "abort"])
    assert state == "aborted" and not hw.exposures
    assert [d["points"] is None for k, d in ev if k == "out_of_field"] == [False, False]  # the dots stay


def test_no_retry_for_a_pattern_too_large_for_the_field(frac_gds):
    op = Exposure(chip="A", path=frac_gds, field_placement="bbox", layers=[1])
    s = _schedule(op, fs="50 µm", chips=[Chip("A", ORIGIN)])
    hw = SimulatedHardware(start=ORIGIN, magnification=2000)
    hw.field_answers = ["retry"]  # not offered: taken as Abort
    assert ScheduleRunner(s, hw, **_calibrated(mag=2000, fs="50 µm")).run(N_FIXED) == "aborted"
    (ask,) = [c for c in hw.calls if c[0] == "out_of_field"]
    assert not ask[2] and "too large for the field" in ask[1] and "15.00 µm outside" in ask[1]


def test_a_pattern_off_the_field_centre_is_centred_by_retry(tmp_path):
    """No offset to take up (the cell's origin as centre): the stage goes to the middle of the pattern."""
    gdstk = pytest.importorskip("gdstk")
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    lib.new_cell("F").add(gdstk.rectangle((0, -20), (60, 20), layer=1))
    path = str(tmp_path / "off.gds")
    lib.write_gds(path)
    op = Exposure(chip="A", path=path, field_placement="centre")
    s = _schedule(op, chips=[Chip("A", ORIGIN)])
    hw = SimulatedHardware(start=ORIGIN, magnification=1000)
    hw.field_answers = ["retry"]
    assert ScheduleRunner(s, hw, **_calibrated()).run(N_FIXED) == "done"
    (ask,) = [c for c in hw.calls if c[0] == "out_of_field"]
    assert "relies on the stage's accuracy" in ask[1] and "20.0 µm to spare" in ask[1]
    assert hw.placement_error(hw.exposures[0], (0.0, 0.0), Chip("A", ORIGIN).nominal(S3000_AXES)) < 1e-6


def test_the_second_marker_keeps_the_stretch_and_shear_held():
    """fit_chip(base=): two markers on top of a known linear part give it back exactly."""
    from easyebl.litho.coords import fit_chip

    lin = np.array([[0.965, -0.03], [0.02, -1.035]])
    c = np.array([[0.0, 0.0], [500.0, 800.0]])
    g, _ = fit_chip(c, c @ lin.T + 7.0, S3000_AXES, base=lin)
    assert np.allclose(g.linear, lin) and np.allclose(g.offset, 7.0)


@pytest.mark.parametrize("how", ["done", "retry", "abort", "ignore"])
def test_the_stage_is_held_from_a_fields_move_until_it_is_written_or_given_up(frac_gds, how):
    """The motors on before the move to each field's centre, off only after its exposure – an error that waits for the
    user keeps them on, Retry too; every other end releases them."""
    _, hw, r, _ = _frac_run(frac_gds)
    during = []
    real_move, real_expose, real_ask = hw.move_stage, hw.expose, hw.ask_error
    hw.move_stage = lambda *a: (during.append(("move", hw.stage_held)), real_move(*a))[1]
    hw.expose = lambda *a, **k: (during.append(("expose", hw.stage_held)), real_expose(*a, **k))[1]
    hw.ask_error = lambda rep: (during.append(("ask", hw.stage_held)), real_ask(rep))[1]
    if how != "done":
        hw.fail["expose"] = [RuntimeError("DAQ busy")]
        hw.error_answers = [how]
    state = r.run(N_FIXED)
    assert state == ("failed" if how == "abort" else "done"), (state, r.states)
    assert all(held for what, held in during if what in ("expose", "ask"))
    assert ("ask", True) in during or how == "done"
    ons = [on for on, _ in hw.holds]
    assert ons and ons == [True, False] * (len(ons) // 2) and not hw.stage_held  # on, off, on, off …
    first = next(k for k, (what, _) in enumerate(during) if what == "expose")
    assert during[first - 1] == ("move", True)  # the move to the field's centre
    moves = [c for c in hw.calls[hw.holds[0][1]:hw.holds[1][1]] if c[0] == "move"]
    assert len(moves) == (2 if how == "retry" else 1)  # in one field: one hold over both


@pytest.mark.parametrize("on", [True, False])
def test_the_stage_correction_is_switched_for_the_run(frac_gds, on):
    """Before anything moves, and back as it was at the end – whatever the end."""
    _, hw, r, _ = _frac_run(frac_gds)
    old = r.schedule.to_dict()
    del old["settings"]["periodic_correction"]
    assert r.schedule.settings.periodic_correction is True and Schedule.from_dict(old).settings.periodic_correction is True
    r.schedule.settings.periodic_correction = on
    assert Schedule.from_dict(r.schedule.to_dict()).settings.periodic_correction is on
    hw.calls.clear()
    hw.corrected.clear()
    hw.fail["move"] = [RuntimeError("no")]
    assert r.run(N_FIXED) == "failed"
    first = next(k for k, c in enumerate(hw.calls) if c[0] == "move")
    assert [c for c, _ in hw.corrected] == [on, None] and hw.corrected[0][1] <= first
