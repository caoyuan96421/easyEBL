"""A field's compile reports its progress (the run's progress dialog) and can be stopped partway."""
import numpy as np
import pytest

from easyebl.core import FieldCalibration
from easyebl.litho import ExposureParameters, Pattern, VectorScanSettings, rectangle
from easyebl.litho import compiler as C
from easyebl.litho import fill
from easyebl.litho.writer import COMPILE_STAGES, LithoWriter


def _job():
    rng = np.random.default_rng(1)
    els = [rectangle(x, y, x + 1.0, y + 1.0) for x, y in rng.uniform(-30, 30, (400, 2))]
    p = ExposureParameters(beam_current_a=1e-10, area_step_um=0.05, sample_rate=2e6, min_samples=2)
    w = LithoWriter(None, FieldCalibration(), VectorScanSettings(rate=2e6, chunk_samples=4093))
    return w, Pattern(els), p


@pytest.mark.parametrize("parallel", [False, True])
def test_compile_progress_rises_through_the_stages_to_one(monkeypatch, parallel):
    monkeypatch.setattr(fill, "SPAN_CHUNK", 50)
    monkeypatch.setattr(C, "SUB_BLOCK_POINTS", 20_000)
    if parallel:
        monkeypatch.setattr(C, "PARALLEL_POINTS", 1000)
    w, pat, p = _job()
    seen = []
    job = w.compile(pat, p, check=False, progress=lambda f, text: seen.append((f, text)))
    fr = [f for f, _ in seen]
    assert fr == sorted(fr) and fr[0] == 0.0 and fr[-1] == 1.0
    assert [t for t, _ in COMPILE_STAGES] == list(dict.fromkeys(t for _, t in seen))  # each stage, in order
    assert len(seen) > 10  # the fill and the compile report as they go
    ref = w.compile(pat, p, check=False)  # the same job without it
    assert job.stats.total_samples == ref.stats.total_samples
    if parallel:
        assert job._shared is not None


@pytest.mark.parametrize("parallel", [False, True])
def test_a_progress_that_raises_stops_the_compile(monkeypatch, parallel):
    monkeypatch.setattr(C, "SUB_BLOCK_POINTS", 20_000)
    if parallel:
        monkeypatch.setattr(C, "PARALLEL_POINTS", 1000)
    w, pat, p = _job()

    class Stop(Exception):
        pass

    def progress(f, text):
        if text == "compiling samples" and f > 0.5:
            raise Stop()

    with pytest.raises(Stop):
        w.compile(pat, p, check=False, progress=progress)
