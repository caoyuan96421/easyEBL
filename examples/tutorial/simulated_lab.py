"""The tutorial's simulated lab: easyEBL on simulators, with a sample holder worth practising on.

    python examples/tutorial/simulated_lab.py                # the program, ready for docs/tutorial
    python examples/tutorial/simulated_lab.py --plain        # a chip without markers (Example 1)
    python examples/tutorial/simulated_lab.py --gds my.gds   # markers taken from another design

Nothing here talks to an instrument: every device is easyEBL's own simulator, and the settings are
kept in a folder of their own (``--folder``, default ``~/easyEBL-tutorial``), never in
``%APPDATA%\\easyEBL``.

What is on the simulated holder (stage coordinates, µm):

* a **calibration chip** with a 1 µm square grid and some dust, its surface 0.34 mm higher in WD than
  the sample: at the start of a run the grid is out of focus, and slightly astigmatic;
* a **Faraday cup**: a round hole; the picoammeter reads the beam current only in it;
* the **sample chip**: alignment markers (the squares of the design's marker layer) under resist,
  placed a few µm and a few mrad away from where the schedule expects them.

**The SEM's knobs** – focus, stigmator, magnification, contrast, brightness – are a floating panel like the
S-3000N's manual controller (:mod:`sem_panel`; *Tutorial → SEM manual controller*).  The image brightness
follows the beam current, the contrast and the brightness, as on the instrument.

The beam current follows the condenser (beam coarse 50: about 300 pA, 77: about 5 nA).  What is
written is kept as a dose map in chip coordinates (:attr:`Lab.written`), and :meth:`Lab.develop`
(*Tutorial → Develop the chip*) turns it into a developed pattern with a *simple* proximity model – an illustration, not a
calibrated resist simulation.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

DEFAULT_GDS = HERE / "Chip_prime_contact_test_small.gds"
MARKER_LAYER = 1

Z_CAL = 27000.0  # the 500 µm field size's Z (1000 × its nominal WD)
FIELD_1X_UM = 125_000.0  # the field at ×1: 500 µm at ×250
CAL_XY = (74000.0, 25600.0)
CUP_XY = (73850.0, 31450.0)
CUP_RADIUS = 60.0
CHIP_XY = (56000.0, 25600.0)  # where the schedules expect the chip's centre …
CHIP_OFFSET = (6.4, -4.7)  # … and how far from there it really is (µm)
CHIP_ROTATION_MRAD = 4.0
CHIP_HALF = 5600.0  # half the chip's side
BEAM_ROTATION_DEG = 0.35  # the beam's axes against the stage's
WD_GRID, WD_CHIP, WD_CUP = 27.420, 27.080, 27.300  # in focus at Z_CAL (mm)
CHIP_TILT = (4e-6, -3e-6)  # mm of WD per µm along the chip's x, y
BEST_STIG = (2210, 1905)
CONVERGENCE = 5e-3  # rad: the blur is this × the defocus
PRESETS = (dict(name="300 pA", beam_coarse=50, beam_fine=0, stig_x=2150, stig_y=1960, contrast=2324, brightness=1717),
           dict(name="5 nA", beam_coarse=77, beam_fine=0, stig_x=2150, stig_y=1960, contrast=1685, brightness=1558))


def beam_current_a(coarse: float, fine: float) -> float:
    """The simulated beam current (A): 303 pA at coarse 50, ×e every 9.6 counts."""
    return 303e-12 * math.exp((coarse + fine / 100.0 - 50.0) / 9.6)


def design_markers(gds: Path, layer: int = MARKER_LAYER) -> list:
    """The marker squares of *gds*: (x0, y0, x1, y1) of the squares that touch another one by a corner."""
    import gdstk

    boxes = []
    for p in gdstk.read_gds(str(gds)).top_level()[0].get_polygons():
        if p.layer == layer and len(p.points) == 4:
            (a, b), (c, d) = p.bounding_box()
            if abs((c - a) - (d - b)) < 1e-3 and abs(p.area() - (c - a) * (d - b)) < 1e-3:
                boxes.append(tuple(round(float(v), 3) for v in (a, b, c, d)))
    corners: dict = {}
    for k, (a, b, c, d) in enumerate(boxes):
        for pt in ((a, b), (a, d), (c, b), (c, d)):
            corners.setdefault(pt, set()).add(k)
    keep = {k for s in corners.values() if len(s) > 1 for k in s}
    return [boxes[k] for k in sorted(keep)]


class DoseGrid:
    """Charge per pixel in chip coordinates (row 0 at the lowest y)."""

    def __init__(self, half_um: float, pixel_um: float, centre=(0.0, 0.0)):
        self.half, self.pixel, self.centre = float(half_um), float(pixel_um), tuple(map(float, centre))
        self.n = int(round(2 * half_um / pixel_um))
        self.charge = np.zeros((self.n, self.n), np.float32)

    def add(self, x, y, q) -> None:
        c = np.floor((x - self.centre[0] + self.half) / self.pixel).astype(np.int64)
        r = np.floor((y - self.centre[1] + self.half) / self.pixel).astype(np.int64)
        ok = (c >= 0) & (c < self.n) & (r >= 0) & (r < self.n)
        if not ok.any():
            return
        c, r = c[ok], r[ok]
        r0, r1, c0, c1 = r.min(), r.max() + 1, c.min(), c.max() + 1
        w = np.broadcast_to(np.asarray(q, float), ok.shape)[ok]
        h = np.bincount((r - r0) * (c1 - c0) + (c - c0), weights=w, minlength=(r1 - r0) * (c1 - c0))
        self.charge[r0:r1, c0:c1] += h.reshape(r1 - r0, c1 - c0)

    def dose(self) -> np.ndarray:
        """µC/cm²."""
        return self.charge / (self.pixel * 1e-4) ** 2 * 1e6


class Lab:
    """The sample holder under the simulated beam: a sample model, the optics and the dose record."""

    def __init__(self, gds: Path | None = None):
        c, s = math.cos(math.radians(BEAM_ROTATION_DEG)), math.sin(math.radians(BEAM_ROTATION_DEG))
        self.b = np.array([[-c, -s], [-s, c]])  # stage → beam (the S-3000's X runs against the image's)
        self.b_inv = np.linalg.inv(self.b)
        a = CHIP_ROTATION_MRAD * 1e-3
        turn = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        self.g = turn @ np.diag([-1.0, 1.0])  # chip → stage
        self.g_inv = np.linalg.inv(self.g)
        self.chip0 = np.add(CHIP_XY, CHIP_OFFSET)
        self.markers = design_markers(gds) if gds and Path(gds).is_file() else []
        self.written = {"fine": DoseGrid(270.0, 0.1), "wide": DoseGrid(1300.0, 1.0),
                        "corner": DoseGrid(270.0, 0.5, (5085.0, 5085.0))}
        self.developed = []  # [(DoseGrid, image 0 … 1)] after develop(), the finest last
        self.instrument = self.stage_sim = self.backend = None
        rng = np.random.default_rng(7)
        self.dust = {  # x, y (µm from the place's centre), radius, brightness
            "grid": np.column_stack([rng.uniform(-260, 260, (70, 2)), rng.uniform(0.5, 2.6, 70), rng.uniform(.1, .25, 70)]),
            "chip": np.column_stack([rng.uniform(-700, 700, (110, 2)), rng.uniform(0.4, 1.8, 110), rng.uniform(.1, .3, 110)]),
            "cup": np.column_stack([rng.uniform(-260, 260, (60, 2)), rng.uniform(1, 5, 60), rng.uniform(.1, .3, 60)])}
        self.dust["grid"][0] = (3.1, 2.2, 0.7, 0.35)  # something to focus on near the middle
        self.dust["chip"][0] = (4.0, -3.0, 1.3, 0.3)  # the same on the sample chip
        self._tile = None

    # ------------------------------------------------------------ the instrument's state
    def stage_um(self) -> np.ndarray:
        from easyebl.microscope.s3000.stage import XY_PULSES_PER_UM

        return np.array([self.stage_sim._pos_now((0, 0)), self.stage_sim._pos_now((0, 1))], float) / XY_PULSES_PER_UM

    def stage_z_um(self) -> float:
        from easyebl.microscope.s3000.stage import Z_PULSES_PER_UM

        return self.stage_sim._pos_now((2, 0)) / Z_PULSES_PER_UM

    def _sem(self, key: str, default: float) -> float:
        try:
            return float(self.instrument.sem.get(key, default))
        except (TypeError, ValueError):
            return default

    def current_a(self) -> float:
        return beam_current_a(self._sem("BEAM C", 50), self._sem("BEAM F", 0))

    def best_wd(self, place: str, ccs=(0.0, 0.0)) -> float:
        """The WD in focus on *place* with the stage where it is now (mm)."""
        wd = {"grid": WD_GRID, "cup": WD_CUP, "chip": WD_CHIP}[place]
        if place == "chip":
            wd += CHIP_TILT[0] * float(ccs[0]) + CHIP_TILT[1] * float(ccs[1])
        return wd + (self.stage_z_um() - Z_CAL) / 1000.0

    def blur(self, best_wd_mm: float) -> tuple:
        """(σ along the astigmatism's axis, σ across it (µm), the axis' angle)."""
        from easyebl.microscope.s3000.focus_wd import wd_from_focus

        dz = (wd_from_focus(self._sem("FOCUS C", 10670), self._sem("FOCUS F", 2048), self._sem("HV_SET", 30.0))
              - best_wd_mm) * 1000.0
        ex, ey = self._sem("STG X", 2048) - BEST_STIG[0], self._sem("STG Y", 2048) - BEST_STIG[1]
        a = math.hypot(ex, ey) * 0.5
        s0 = 0.03
        return (math.hypot(s0, CONVERGENCE * (dz - a)), math.hypot(s0, CONVERGENCE * (dz + a)),
                0.5 * math.atan2(ey, ex))

    # ------------------------------------------------------------ the sample
    def intensity(self, x_um, y_um) -> np.ndarray:
        """SampleModel: the yield under beam positions (µm from the axis, true lengths)."""
        stage = self.stage_um()
        u = np.stack([np.ravel(x_um), np.ravel(y_um)])
        s = self.b_inv @ u + stage[:, None]
        if np.hypot(*(stage - CAL_XY)) < 3000:
            out = self._grid(s - np.asarray(CAL_XY)[:, None])
        elif np.hypot(*(stage - CUP_XY)) < 2500:
            out = self._cup(s - np.asarray(CUP_XY)[:, None])
        else:
            out = self._chip(self.g_inv @ (s - self.chip0[:, None]))
        gain = self.current_a() / 303e-12 * math.exp((self._sem("CONT", 2324) - 2324) / 227.0)
        return (out * gain + (self._sem("BRT", 1717) - 1717) / 1500.0).reshape(np.shape(x_um))

    @staticmethod
    def _add_dust(out, p, dust, blur) -> None:
        """Round specks with sharp edges, blurred by the beam (its mean width)."""
        from scipy.special import erf

        s2 = blur[0] * blur[1] + 0.03 ** 2
        reach = dust[:, 2:3] + 5.0 * math.sqrt(s2)
        near = (dust[:, :2] + reach > p.min(axis=1)).all(1) & (dust[:, :2] - reach < p.max(axis=1)).all(1)
        for (x, y, r, h), m in zip(dust[near], reach[near, 0]):
            k = np.flatnonzero((np.abs(p[0] - x) < m) & (np.abs(p[1] - y) < m))
            if not len(k):
                continue
            d2 = (p[0][k] - x) ** 2 + (p[1][k] - y) ** 2
            if s2 > 0.25 * r * r:  # blurred beyond its own size: a Gaussian of the same total
                v = 0.5 * r * r + s2
                out[k] += h * (0.5 * r * r / v) * np.exp(-d2 / (2 * v))
            else:
                out[k] += 0.5 * h * (1.0 - erf((np.sqrt(d2) - r) / math.sqrt(2 * s2)))

    def _grid(self, p) -> np.ndarray:
        """Bright lines 0.25 µm wide on a 1 µm pitch, the chip turned 1.3° on the holder."""
        blur = self.blur(self.best_wd("grid"))
        key = tuple(round(v, 3) for v in blur)
        n = 128
        if self._tile is None or self._tile[0] != key:
            t = (np.arange(n) + 0.5) / n - 0.5
            line = np.abs(t) < 0.125
            f = np.fft.fft2((line[:, None] | line[None, :]).astype(float))  # [x, y]
            k = np.fft.fftfreq(n, 1 / n)
            kx, ky = k[:, None], k[None, :]
            ang = blur[2]
            a, b = kx * math.cos(ang) + ky * math.sin(ang), -kx * math.sin(ang) + ky * math.cos(ang)
            f *= np.exp(-2 * math.pi ** 2 * ((blur[0] * a) ** 2 + (blur[1] * b) ** 2))
            self._tile = (key, np.fft.ifft2(f).real.astype(np.float32))
        c, sn = math.cos(math.radians(1.3)), math.sin(math.radians(1.3))
        gx, gy = c * p[0] + sn * p[1], -sn * p[0] + c * p[1]
        i = np.floor((gx - np.floor(gx)) * n).astype(np.int64) % n
        j = np.floor((gy - np.floor(gy)) * n).astype(np.int64) % n
        out = 0.2 + 0.4 * self._tile[1][(i + n // 2) % n, (j + n // 2) % n]
        self._add_dust(out, p, self.dust["grid"], blur)
        return out

    def _cup(self, p) -> np.ndarray:
        from scipy.special import erf

        blur = self.blur(self.best_wd("cup"))
        s = math.sqrt(blur[0] * blur[1]) + 0.3
        r = np.hypot(p[0], p[1])
        out = 0.04 + 0.28 * (1 + erf((r - CUP_RADIUS) / (math.sqrt(2) * s)))
        out += 0.12 * np.exp(-((r - CUP_RADIUS - 3) / 4) ** 2)  # the bright rim
        edge = r > CUP_RADIUS + 6
        dust = np.zeros_like(r)
        self._add_dust(dust, p, self.dust["cup"], blur)
        return out + dust * edge

    def _chip(self, c) -> np.ndarray:
        from scipy.special import erf

        mid = c.mean(axis=1)
        blur = self.blur(self.best_wd("chip", mid))
        ca, sa = math.cos(blur[2]) ** 2, math.sin(blur[2]) ** 2
        sx = math.sqrt(2) * math.hypot(math.sqrt(blur[0] ** 2 * ca + blur[1] ** 2 * sa), 0.05)
        sy = math.sqrt(2) * math.hypot(math.sqrt(blur[0] ** 2 * sa + blur[1] ** 2 * ca), 0.05)
        out = np.full(c.shape[1], 0.22)
        lo, hi = c.min(axis=1), c.max(axis=1)
        m = 4 * max(sx, sy)
        for x0, y0, x1, y1 in self.markers:  # metal under the resist
            if x1 + m < lo[0] or x0 - m > hi[0] or y1 + m < lo[1] or y0 - m > hi[1]:
                continue
            out += 0.42 * 0.25 * (erf((c[0] - x0) / sx) - erf((c[0] - x1) / sx)) * (erf((c[1] - y0) / sy) - erf((c[1] - y1) / sy))
        cleared = None
        for g, img in self.developed:
            i = np.floor((c[1] - g.centre[1] + g.half) / g.pixel).astype(np.int64)
            j = np.floor((c[0] - g.centre[0] + g.half) / g.pixel).astype(np.int64)
            ok = (i >= 0) & (i < g.n) & (j >= 0) & (j < g.n)
            if ok.any():
                cleared = np.zeros_like(out) if cleared is None else cleared
                cleared[ok] = img[i[ok], j[ok]]  # (a finer map replaces a coarser one)
        if cleared is not None:
            out += 0.25 * cleared
        self._add_dust(out, c, self.dust["chip"], blur)
        out[(np.abs(c) > CHIP_HALF).any(axis=0)] = 0.08
        return out

    # ------------------------------------------------------------ the dose record
    def deposit(self, x_um, y_um, charge_c) -> None:
        """DoseMap: charge at beam positions, kept in the chip's own coordinates."""
        stage = self.stage_um()
        if np.hypot(*(stage - self.chip0)) > 8000:
            return
        u = np.stack([np.ravel(x_um), np.ravel(y_um)])
        c = self.g_inv @ (self.b_inv @ u + (stage - self.chip0)[:, None])
        for g in self.written.values():
            g.add(c[0], c[1], charge_c)

    def scan_position(self, ccs) -> np.ndarray:
        """Where the chip point *ccs* is in the SEM image now (µm from the image's axis)."""
        u = self.b @ (self.chip0 + self.g @ np.asarray(ccs, float) - self.stage_um())
        um_per_v = self.backend.params.field_size_um / (2 * self.backend.params.v_full_scale)
        v = u / um_per_v
        if np.max(np.abs(v)) > 1.5 * self.backend.params.v_full_scale:
            return u  # far outside the field: about there
        for _ in range(12):
            v = v - (self.backend.volts_to_true_um(v[None])[0] - u) / um_per_v
        return v * um_per_v

    def reset(self) -> None:
        for g in self.written.values():
            g.charge[:] = 0.0
        self.developed = []

    def develop(self, which: str = "fine", clearing_uC_cm2: float = 150.0, beta_um: float = 5.0,
                eta: float = 0.6, show: bool = True) -> np.ndarray:
        """The resist removed (0 … 1) from the dose written: the dose spread by a narrow forward and a
        wide backscattered Gaussian (*beta_um*, *eta*), then cleared above *clearing_uC_cm2*."""
        from scipy import ndimage

        g = self.written[which]
        d = g.dose()
        e = (ndimage.gaussian_filter(d, 0.15 / g.pixel) + eta * ndimage.gaussian_filter(d, beta_um / g.pixel)) / (1 + eta)
        img = np.clip((e / clearing_uC_cm2 - 0.92) / 0.16, 0.0, 1.0).astype(np.float32)
        if show:
            self.developed = [(k, v) for k, v in self.developed if k is not g] + [(g, img)]
        return img

    def develop_all(self) -> None:
        """Every dose map developed, the finest on top."""
        self.developed = []
        for k in ("wide", "corner", "fine"):
            self.develop(k)

    # ------------------------------------------------------------ into the program
    def attach(self, backend) -> "Lab":
        """Put the holder under the simulated beam of a started :class:`SystemBackend`."""
        from easyebl.core.transforms import AffineTransform

        be = backend.manager.backend
        session = backend.microscope.link.session
        self.backend, self.instrument, self.stage_sim = be, session.simulator, session.stage_simulator
        be.sample, be.dose = self, self
        p = be.params
        p.stage_offset, p.sample_period_um, p.beam_blur = None, 0.0, None  # the holder does all three
        p.distortion = AffineTransform.from_params(rotation_rad=0.0, sx=1.0035, sy=0.9972, shear=0.0041)
        straight = type(be).volts_to_true_um

        p.lag_tau_s, p.video_delay_s = 1e-6, 0.5e-6

        def bent(v, be=be):
            """A little third-order distortion – 0.35 µm at the corner of a 500 µm field – and a ripple of
            some 10 nm no calibration removes."""
            q = straight(be, v)
            h = be.params.field_size_um / 2.0
            k = h / 250.0
            ripple = 0.012 * k * np.sin(q[..., ::-1] * (2 * math.pi / (0.37 * h)) + 0.7)
            return q * (1.0 + 1.0e-3 * k * (np.sum(q * q, axis=-1, keepdims=True) / (2 * h * h))) + ripple

        be.volts_to_true_um = bent
        return self


# ---------------------------------------------------------------------- the program on the lab
def isolate(folder: Path) -> Path:
    """Every settings file of this process in *folder* (call before easyEBL is started)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for var, name in (("EASYEBL_SYSTEM_CONFIG", "system.json"), ("EASYEBL_LITHO_SETTINGS", "litho.json"),
                      ("EASYEBL_MICROSCOPE_SETTINGS", "microscope.json"), ("EASYEBL_EDS_SETTINGS", "eds.json"),
                      ("EASYEBL_LINK_LOG_DIR", "linklogs")):
        os.environ[var] = str(folder / name)
    return folder


def first_settings(folder: Path) -> None:
    """The settings an instrument in use has already: field size, stage positions, field calibration, beam
    delay, beam presets (written once; what you change is kept)."""
    from easyebl.litho.fieldcal import Condition, FieldCalResult
    from easyebl.litho.settings import FieldSize, LithoSettings
    from easyebl.microscope.settings import MicroscopeSettings

    if not (folder / "litho.json").exists():
        st = LithoSettings.load(str(folder / "litho.json"))
        st.set_field_sizes([FieldSize("500 µm", 250, 27.0)])
        st.set_position(st.calibration.name, *CAL_XY)
        st.set_position(st.faraday.name, *CUP_XY)
        cond = Condition(250, None, 27.0, "500 µm")
        st.fieldcals["500 µm"] = FieldCalResult(Lab().b, cond, 500.0, CAL_XY, 0.05, 9, typed=True)
        # Calibration → Beam delay…, measured on this simulator
        st.beam_delay_measured = {"x_us": 0.77, "y_us": 0.77, "detector_us": 1.0, "sample_us": 0.5}
        st.save(str(folder / "litho.json"))
    if not (folder / "microscope.json").exists():
        ms = MicroscopeSettings.load()
        ms.beam_presets = [dict(p) for p in PRESETS]
        ms.save()


def start_app(folder: Path, gds: Path | None = None, confirm=None, delay_s: float = 0.05):
    """The running program on the lab: (EasyEBLApp, Lab).  A QApplication must exist."""
    from easyebl.app import backend as app_backend
    from easyebl.app.config import SystemConfig
    from easyebl.app.gui import EasyEBLApp

    folder = isolate(folder)
    first_settings(folder)
    lab = Lab(gds)

    def picoammeter(self) -> float:
        """The current reaches the meter only while the beam is in the cup."""
        mgr = self.manager
        if mgr is None or lab.instrument is None:
            return 0.0
        i = lab.current_a()
        mgr.backend.params.beam_current_a = i
        if mgr.beam_state.blank:
            return 0.0
        x, y, _ = mgr.backend.static_xyb
        u = mgr.backend.volts_to_true_um(np.array([[x, y]]))[0]
        s = lab.b_inv @ u + lab.stage_um() - CUP_XY
        return i if math.hypot(*s) < CUP_RADIUS else 0.02 * i

    from easyebl.litho.module.hardware import BackendHardware

    app_backend.SystemBackend._sim_beam_current = picoammeter
    BackendHardware.SIMULATED_RATE = 2e6  # exposures at the USB-6363's rate
    cfg = SystemConfig.simulators()
    cfg.path = str(folder / "system.json")
    cfg.daq.rate = 2e6  # as the USB-6363
    app = EasyEBLApp(cfg, persistent=False, eds_settings_path=str(folder / "eds.json"), microscope_delay_s=delay_s,
                     confirm=confirm, layout_path=str(folder / "mainwindow.ini"))
    app.start()
    lab.attach(app.backend)
    mic = app.backend.microscope
    mic.field_scale.set_k(FIELD_1X_UM)
    sim, stage = lab.instrument, lab.stage_sim
    from easyebl.microscope.s3000.stage import XY_PULSES_PER_UM, Z_PULSES_PER_UM

    for key, um, per in (((0, 0), CHIP_XY[0], XY_PULSES_PER_UM), ((0, 1), CHIP_XY[1], XY_PULSES_PER_UM),
                         ((2, 0), Z_CAL, Z_PULSES_PER_UM)):
        stage.axes[key].position = int(round(um * per))
    mic.sem.set_hv(30).result(30)
    mic.sem.set_magnification(250).result(30)
    mic.sem.apply_preset(PRESETS[0]).result(30)
    mic.sem.set_working_distance(27.0).result(30)
    mic.stage.refresh(("X", "Y", "Z")).result(30)
    lab.app = app
    return app, lab


def add_menu(app, lab: Lab):
    """The *Tutorial* menu: the SEM's knobs, develop the chip (its SEM image then shows the pattern), or
    take a new one."""
    from sem_panel import SEMPanel

    m = app.main.menuBar().addMenu("&Tutorial")
    app.knobs = SEMPanel(lab.instrument, app.main)
    m.addAction("SEM manual controller (the knobs)", lambda: (app.knobs.show(), app.knobs.raise_()))
    m.addAction("Develop the chip", lambda: (lab.develop_all(), app.main.notify(
        "Tutorial: the chip is developed – go to it in the SEM tab; cleared resist is bright")))
    m.addAction("New chip (forget what was written)", lambda: (lab.reset(), app.main.notify(
        "Tutorial: a new chip with fresh resist")))
    return m


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gds", type=Path, default=DEFAULT_GDS, help="the design whose markers are on the sample chip")
    ap.add_argument("--plain", action="store_true", help="a sample chip without markers")
    ap.add_argument("--folder", type=Path, default=Path.home() / "easyEBL-tutorial", help="where the settings are kept")
    args = ap.parse_args(argv)
    isolate(args.folder)
    from PySide6 import QtWidgets

    qapp = QtWidgets.QApplication(sys.argv[:1])
    qapp.setApplicationName("easyEBL tutorial")
    from easyebl.imaging.sem.window import apply_dark_theme

    apply_dark_theme(qapp)
    if not args.plain and not args.gds.is_file():
        print(f"{args.gds}: not found – the sample chip has no markers (give the design with --gds)")
    app, lab = start_app(args.folder, None if args.plain else args.gds)
    app.main.setWindowTitle("easyEBL – tutorial (simulated instrument)")
    add_menu(app, lab)
    app.knobs.show()
    return qapp.exec()


if __name__ == "__main__":
    raise SystemExit(main())
