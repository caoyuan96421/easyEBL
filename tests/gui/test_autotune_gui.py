"""Auto focus / stigmation in the SEM window, and the compact microscope window (simulators)."""
import pytest

pytest.importorskip("PySide6")
pytestmark = pytest.mark.gui

from PySide6 import QtWidgets  # noqa: E402

from easyebl.app.backend import SystemBackend  # noqa: E402
from easyebl.app.config import SystemConfig  # noqa: E402


@pytest.fixture
def system(tmp_path):
    b = SystemBackend(SystemConfig(), eds_settings_path=str(tmp_path / "eds.json"), microscope_delay_s=0.01).start()
    b.microscope.sem.set_magnification(2000).result(10)
    b.microscope.sem.refresh().result(30)
    yield b
    b.close()


def test_sem_window_auto_focus_button_shows_progress_and_result(qtbot, system):
    from easyebl.imaging.sem.window import SEMWindow

    w = SEMWindow(system.engine, owns_engine=False, simulated=True, microscope_bundle=system.microscope)
    qtbot.addWidget(w)
    w.show()
    assert w.autotune is system.microscope.autotune  # the backend's, shared with lithography
    assert not hasattr(w, "column")
    # the searches themselves are verified on the instrument; here: the wiring of the progress events
    b = w._tune_dialog("Auto focus")
    w.tuneEvent.emit({"type": "progress", "text": "focus (auto): focus fine 2560 → 0.3"})
    w.tuneEvent.emit({"type": "done", "text": "focus (auto): done – sharper than before"})
    assert w.busy is None
    assert "focus (auto): done" in w.log.toPlainText()
    w.close()


def test_the_sharpness_plot_follows_the_search(qtbot, system):
    """One plot of the sharpness against FOCUS F, stigmator X and Y – also for a search started elsewhere (a
    schedule); A. F. / A. Stig stay free while a schedule waits for a focus by hand, locked while it runs."""
    from easyebl.imaging.sem.tune_dialog import SharpnessPlot
    from easyebl.imaging.sem.window import SEMWindow

    w = SEMWindow(system.engine, owns_engine=False, simulated=True, microscope_bundle=system.microscope)
    qtbot.addWidget(w)
    w.show()
    for mode, free in (("run", False), ("focus", True), ("", True)):
        w.set_run_lock(mode)
        assert w.a_af.isEnabled() is free and w.a_as.isEnabled() is free
        assert not (mode and w.a_aga.isEnabled())
    w.set_run_lock("run")
    sem = system.microscope.sem
    sem.set_magnification(500).result(5)  # (the simulated sample has detail at this scale)
    sem.set_hv(30).result(5)
    sem.set_focus("C", 10670).result(5)
    for k, v in (("X", 2448), ("Y", 1728)):
        sem.set_stigmator(k, v).result(5)
    sem.set_focus("F", 2450).result(5)
    kept = []
    real = w._end_busy
    w._end_busy = lambda ok=True: (kept.append((w.busy, w.busy.plot.grab().toImage())), real(ok))
    fut = system.microscope.autotune._submit(system.microscope.autotune.run_far)
    qtbot.waitUntil(lambda: w.busy is not None, timeout=10000)
    d = w.busy
    assert d.b_cancel.text() == "Focus by hand" and d.isModal()
    qtbot.waitUntil(lambda: bool(kept), timeout=60000)
    assert w.busy is None and kept[0][0] is d
    r = fut.result(1)
    assert r.ok, r.message
    samples, knobs = [], []  # a knob searched again: its curve starts anew, so the last X, Y and focus searches
    for s in reversed(r.samples):
        if not knobs or knobs[-1] != s[0]:
            knobs.append(s[0])
        if len(knobs) > 3:
            break
        samples.append(s)
    assert {k: set(v) for k, v in d.plot.points.items()} == {
        k: {float(x) for q, x, _ in samples if q == k} for k in ("focus_fine", "stig_x", "stig_y")}
    assert w.tools.widgetForAction(w.a_af).menu() is None  # one auto focus, no modes
    x0, x1, y0, y1 = d.plot.ranges()
    assert x0 < 1728 and x1 > 2448 and y0 == 0 and y1 > max(s for *_, s in samples)
    # the coarse focus is on the same curve (the tuner gives its place on the axis)
    p = SharpnessPlot()
    qtbot.addWidget(p)
    p.grab()  # (nothing measured yet)
    p.add("focus_coarse", 2098.1, 0.5)
    p.add("focus_fine", 2000, 0.4)
    assert p.points == {"focus_fine": {2098.1: 0.5, 2000.0: 0.4}}
    p.grab()
    import os

    if os.environ.get("TUNE_SHOT"):
        kept[0][1].save(os.environ["TUNE_SHOT"])
    w.set_run_lock("")
    w.close()


def test_sem_window_without_remote_control_disables_auto_buttons(qtbot):
    from easyebl.core import FieldCalibration
    from easyebl.hal import DAQConfig, DAQManager, SimulatedBackend
    from easyebl.imaging.engine import ImagingEngine
    from easyebl.imaging.sem.window import SEMWindow

    mgr = DAQManager(SimulatedBackend(DAQConfig())).open()
    eng = ImagingEngine(mgr, FieldCalibration(100, 10))
    w = SEMWindow(eng, simulated=True)  # a stub microscope: no remote control
    qtbot.addWidget(w)
    assert w.autotune is None and not w.a_af.isEnabled() and not w.a_as.isEnabled()
    assert w.auto_focus() is None
    w.close()


def test_microscope_window_has_no_sem_auto_focus_or_stigma_buttons(qtbot, system):
    from easyebl.microscope.gui import MicroscopeWindow

    b = system.microscope
    w = MicroscopeWindow(b.link, b.sem, b.stage, b.settings, owns_link=False)
    qtbot.addWidget(w)
    texts = [x.text() for x in w.findChildren(QtWidgets.QAbstractButton)]
    assert not any("Auto focus" in t or "Auto stigma" in t for t in texts)
    assert "AGA" in texts  # Auto Gun Alignment (its full name in the tooltip)
    assert w.b_stop.height() == w.b_stop.width() <= 40 and w.dro["X"].minimumWidth() <= 160  # compact stage panel
    w.close()


def test_advanced_settings_set_the_auto_focus_and_stigma_test_images(qtbot, system):
    from easyebl.imaging.sem.window import SEMWindow

    w = SEMWindow(system.engine, owns_engine=False, simulated=True, microscope_bundle=system.microscope)
    qtbot.addWidget(w)
    w.open_advanced()
    adv = w._adv
    sp_f, px_f, info_f = adv.tune["focus"]
    sp_s, px_s, _ = adv.tune["stig"]
    assert sp_f.currentData() == "Slow 1" and px_f.value() == 256 and sp_s.currentData() == "Slow 1"
    assert "s per image" in info_f.text()
    sp_f.setCurrentIndex(sp_f.findData("Fast 2"))
    px_s.setValue(384)
    adv.apply()
    o = w.autotune.options
    assert (o.focus_speed, o.focus_px, o.stig_speed, o.stig_px) == ("Fast 2", 256, "Slow 1", 384)
    adv.close()
    w.close()
