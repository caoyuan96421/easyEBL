"""Python's cyclic garbage collection on the Qt main thread only.

Python runs it on whichever thread happens to allocate.  On a worker (a link, a run, an analysis)
it can then delete a QObject left over from a closed window: Qt holds its signal lock there and
PySide asks for the GIL, while the main thread holds the GIL and waits for that lock – easyEBL
froze for good (seen in native stacks, PySide6 6.12 on Python 3.14).

:func:`install` switches the automatic collection off and collects from a timer of the main thread
by the same thresholds.  Plain reference counting is not affected, and neither are other processes.
While the main thread is busy (no event loop running) garbage waits.
"""
from __future__ import annotations

import gc
import threading
import time

from PySide6 import QtCore

__all__ = ["MainThreadGC", "install"]


class MainThreadGC(QtCore.QObject):
    """Collects on the main thread every :data:`PERIOD_MS` when a threshold is passed."""

    PERIOD_MS = 100
    #: a full collection at most this often (s): it stops every Python thread while it runs
    FULL_EVERY_S = 30.0

    def __init__(self, parent: QtCore.QObject | None = None):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("the garbage collection is set up from the main thread")
        super().__init__(parent)
        self._was_enabled = gc.isenabled()
        self._full_t = time.monotonic()
        gc.disable()
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(self.PERIOD_MS)

    def check(self) -> int | None:
        """Collect the oldest generation that is due; returns it (None: nothing to do)."""
        count, limit = gc.get_count(), gc.get_threshold()
        if limit[0] <= 0 or count[0] <= limit[0]:
            return None
        now = time.monotonic()
        if count[2] > limit[2] and now - self._full_t >= self.FULL_EVERY_S:
            gen = 2
            self._full_t = now
        else:
            gen = 1 if count[1] > limit[1] else 0
        gc.collect(gen)
        return gen

    def stop(self) -> None:
        """Collect what is left, here, and give the automatic collection back."""
        self._timer.stop()
        gc.collect()
        if self._was_enabled:
            gc.enable()


def install(app: QtCore.QCoreApplication) -> MainThreadGC:
    """Collect on the main thread only, as long as *app* lives (call once, before other threads start)."""
    return MainThreadGC(app)
