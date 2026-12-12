"""Garbage collection on the Qt main thread only (easyebl.gui.maingc)."""
import gc
import threading

import pytest
from PySide6 import QtCore

from easyebl.gui.maingc import MainThreadGC


class _Node:
    """Garbage only the collector frees; notes the thread it is freed on."""

    def __init__(self, out):
        self.me, self.out = self, out

    def __del__(self):
        self.out.append(threading.current_thread())


def _in_thread(fn):
    t = threading.Thread(target=fn)
    t.start()
    t.join(30)
    assert not t.is_alive()


def test_garbage_of_a_worker_is_collected_on_the_main_thread(qtbot):
    assert not gc.isenabled()  # (conftest: as in the program)
    freed, off_main = [], []

    def note(phase, info):
        if phase == "start" and threading.current_thread() is not threading.main_thread():
            off_main.append(threading.current_thread().name)

    def work():
        keep = [[] for _ in range(20000)]  # far past the threshold: Python would collect here
        for _ in range(100):
            _Node(freed)
        del keep

    gc.callbacks.append(note)
    try:
        _in_thread(work)
        assert not freed and not off_main
        more = [[] for _ in range(5000)]
        qtbot.waitUntil(lambda: len(freed) == 100, timeout=5000)
        del more
    finally:
        gc.callbacks.remove(note)
    assert set(freed) == {threading.main_thread()} and not off_main


def test_the_generations_and_stop(qapp, monkeypatch):
    g = MainThreadGC()
    g._timer.stop()
    done = []
    count = [0, 0, 0]
    monkeypatch.setattr(gc, "get_count", lambda: tuple(count))
    monkeypatch.setattr(gc, "get_threshold", lambda: (2000, 10, 10))
    monkeypatch.setattr(gc, "collect", lambda gen=2: done.append(gen))
    assert g.check() is None and not done
    count[:] = [2001, 0, 0]
    assert g.check() == 0
    count[:] = [2001, 11, 0]
    assert g.check() == 1
    count[:] = [2001, 11, 11]
    assert g.check() == 1  # a full one only every FULL_EVERY_S
    g._full_t -= g.FULL_EVERY_S
    assert g.check() == 2 and g.check() == 1
    monkeypatch.undo()
    g.stop()
    assert not gc.isenabled()  # it was off before this one


def test_it_is_set_up_on_the_main_thread_only(qapp):
    err = []

    def work():
        with pytest.raises(RuntimeError, match="main thread"):
            MainThreadGC()
        err.append(1)

    _in_thread(work)
    assert err and QtCore.QCoreApplication.instance() is qapp
