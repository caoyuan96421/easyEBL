"""The S-3000 simulator, tuned to behave like the instrument at the link level.

Two vendored :class:`~easyebl.microscope.s3000.SimulatedInstrument` s: the SEM on one port and
the stage controller on a framed port of its own (:class:`~easyebl.microscope.s3000.FramedStagePort`),
as wired on the S-3000.  Here they also get the instrument's *response time* (a delay before every
reply – the real SEM needs 0.25–1 s, the stage controller 0.13–0.19 s), the late X / Y / Z / T
correction (the stage reports "stopped" about 1 µm short and closes in over a second), and a
plausible starting state: HV on at 20 kV, ×1k, WD 15 mm, the stage near the positions read on the
instrument.
"""
from __future__ import annotations

import time

from .s3000 import FramedStagePort, Session, SimOptions, SimulatedInstrument

__all__ = ["SlowSimulatedInstrument", "simulated_session", "SIM_START_PULSES"]

#: stage start positions (pulses) – the ones read on the S-3000 (X 17077D, Y 0E8EB7, R 0A2819, Z 051BEB, T 000062)
SIM_START_PULSES = {(0, 0): 0x17077D, (0, 1): 0x0E8EB7, (1, 0): 0x0A2819, (2, 0): 0x051BEB, (2, 1): 0x000062}


class SlowSimulatedInstrument(SimulatedInstrument):
    """Simulator whose stage lines are delayed like the SEM lines (``options.command_delay``)."""

    def _handle(self, line: str) -> None:
        if line.startswith("#") and len(line) >= 5 and line[1:3].isdigit() and self.options.command_delay:
            time.sleep(self.options.command_delay)
        super()._handle(line)


def simulated_session(command_delay_s: float = 0.25, stage_speed_pulses_s: float = 25.6 * 2000,
                      hv_on: bool = True, hv_kv: str = "20.0", mag: str = "1k",
                      settle_error_um: float = 1.0, settle_time_s: float = 1.0,
                      stage_delay_s: float | None = None) -> Session:
    """A :class:`Session` on the simulator, with realistic timing and state: the SEM on one port,
    the stage controller on a framed port of its own (as on the S-3000 since 2026-12-10), answering
    after *stage_delay_s* (default: the SEM's delay, at most 0.15 s – observed 0.13–0.19 s)."""
    if stage_delay_s is None:
        stage_delay_s = min(float(command_delay_s), 0.15)
    sim = SlowSimulatedInstrument(SimOptions(command_delay=float(command_delay_s), stage_speed=stage_speed_pulses_s,
                                             auto_delay=max(0.3, 4 * command_delay_s)))
    sim.set_kv(hv_kv)  # (the focus for WD 15 mm at this voltage)
    sim.sem["HV_ON"] = bool(hv_on)
    sim.sem["HV"] = hv_kv if hv_on else "OFF"
    sim.sem["MAG"] = mag
    sim.sem["EMI"] = "12" if hv_on else "0"
    stage = SlowSimulatedInstrument(SimOptions(command_delay=float(stage_delay_s), stage_speed=stage_speed_pulses_s,
                                               settle_error_pulses=int(round(settle_error_um * 25.6)),
                                               settle_time_s=float(settle_time_s), stage_enabled=True))
    for key, p in SIM_START_PULSES.items():
        stage.axes[key].position = p
    s = Session.from_transports(sim, FramedStagePort(stage))
    s.simulator, s.stage_simulator = sim, stage
    return s
