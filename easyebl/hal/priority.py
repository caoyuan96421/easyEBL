"""The thread feeding a long hardware-timed stream ahead of the GUI and the other threads.

:func:`feeding_thread` raises the calling thread's OS priority (Windows: THREAD_PRIORITY_HIGHEST) and
shortens Python's GIL switch interval (the feeding thread gets the interpreter within ~1 ms of asking)
for the duration of the block, then restores both.  A long call that holds the GIL in another thread
(e.g. Qt painting a large plot) still cannot be cut short – the output buffer covers that.
"""
from __future__ import annotations

import contextlib
import sys

__all__ = ["feeding_thread", "thread_priority", "set_thread_priority", "THREAD_PRIORITY_HIGHEST"]

THREAD_PRIORITY_HIGHEST = 2
GIL_SWITCH_S = 0.001


_K32 = None


def _k32():
    """kernel32 with the thread calls typed (a HANDLE is 64 bits: untyped, ctypes would cut it to an int);
    its own instance, so nobody else's prototypes change."""
    global _K32
    if sys.platform != "win32":
        return None
    if _K32 is None:
        try:
            import ctypes
            from ctypes import wintypes

            k = ctypes.WinDLL("kernel32")
            k.GetCurrentThread.restype = wintypes.HANDLE
            k.GetCurrentThread.argtypes = []
            k.GetThreadPriority.restype = ctypes.c_int
            k.GetThreadPriority.argtypes = [wintypes.HANDLE]
            k.SetThreadPriority.restype = wintypes.BOOL
            k.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
            _K32 = k
        except Exception:  # noqa: BLE001
            return None
    return _K32


def thread_priority() -> int | None:
    """The calling thread's OS priority (Windows; None elsewhere)."""
    k = _k32()
    return None if k is None else int(k.GetThreadPriority(k.GetCurrentThread()))


def set_thread_priority(priority: int = THREAD_PRIORITY_HIGHEST) -> bool:
    """Set the calling thread's OS priority (Windows); True when it took."""
    k = _k32()
    if k is None:
        return False
    try:
        return bool(k.SetThreadPriority(k.GetCurrentThread(), int(priority)))
    except Exception:  # noqa: BLE001
        return False


@contextlib.contextmanager
def feeding_thread(priority: int = THREAD_PRIORITY_HIGHEST, gil_switch_s: float = GIL_SWITCH_S):
    k32 = _k32()
    old_pri = None
    if k32 is not None:
        try:
            h = k32.GetCurrentThread()
            old_pri = int(k32.GetThreadPriority(h))
            if old_pri == 0x7FFFFFFF or not k32.SetThreadPriority(h, int(priority)):  # (an error)
                old_pri = None
        except Exception:  # noqa: BLE001 - not allowed / no such call: normal priority
            old_pri = None
    old_gil = sys.getswitchinterval()
    if gil_switch_s and old_gil > gil_switch_s:
        sys.setswitchinterval(gil_switch_s)
    try:
        yield
    finally:
        if gil_switch_s and old_gil > gil_switch_s and sys.getswitchinterval() == gil_switch_s:
            sys.setswitchinterval(old_gil)  # (unless someone else changed it meanwhile)
        if k32 is not None and old_pri is not None:
            try:
                k32.SetThreadPriority(k32.GetCurrentThread(), old_pri)
            except Exception:  # noqa: BLE001
                pass
