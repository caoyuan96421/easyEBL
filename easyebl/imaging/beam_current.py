"""The beam current at a point of the field: the beam parked there (not blanked), the picoammeter read.

Shared by the lithography (Measure / Map beam current) and Align Rotation in the SEM window.
"""
from __future__ import annotations

import time

import numpy as np

__all__ = ["read_current_at"]


def read_current_at(engine, handle, monitor, x_um: float, y_um: float, settle_s: float, samples: int,
                    status=None) -> float:
    """The beam parked (not blanked) at (*x_um*, *y_um*) of the field – the Faraday cup – with the SEM on
    external scan, *settle_s*, the mean of *samples* readings of *monitor* (a
    :class:`~easyebl.hal.picoammeter.BeamCurrentMonitor`); blanked again after.  The imaging *engine* is
    stopped first; *handle* (a DAQ handle) takes the lease.  *status(text)*: progress."""
    if monitor is None:
        raise RuntimeError("no picoammeter (Hardware → Hardware…: Picoammeter)")
    if not monitor.connected:
        raise RuntimeError(f"the picoammeter is not connected: {monitor.error or 'not connected'}")
    if handle is None:
        raise RuntimeError("no DAQ handle to park the beam with")
    engine.stop()
    engine.wait_idle(5.0)
    v = np.asarray(engine.calibration.um_to_volts(np.array([[float(x_um), float(y_um)]])), float)[0]
    with handle.exclusive("beam current (Faraday cup)", timeout=30.0, external_control=True):
        try:
            handle.park(float(v[0]), float(v[1]), blank=False)
            if status is not None:
                status(f"beam in the Faraday cup: reading the beam current ({int(samples)}×)")
            time.sleep(max(0.0, float(settle_s)))
            return monitor.average(int(samples))
        finally:
            handle.park()  # blanked, at the park position
