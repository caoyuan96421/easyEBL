"""Hitachi S-3000 remote control (RS-232): SEM column + five-axis stage HAL.

The SEM text protocol and the stage controller each have a serial port (the stage's: 4800 baud,
framed – docs/s3000/stage_controller_link.md).  A :class:`MicroscopeLink` owns each and executes
its requests one at a time in priority order (settings first, background polling last); the two
never wait for each other.  Two HAL modules:

* :class:`SEMControl` – magnification, HV, beam, focus, stigmation, contrast …
  (implements :class:`MicroscopeControl`, the interface imaging and EDS use), on the SEM's link;
* :class:`StageControl` – stage positions (polled all the time, also during moves), moves, stop,
  on the stage's link (``link.stage_link``).

Quick start (simulator)::

    from easyebl.microscope import open_microscope
    link, sem, stage = open_microscope("sim")
    sem.set_magnification(2000).result()
    stage.move({"X": 100}, relative=True).result()
    link.close()

The driver (:mod:`easyebl.microscope.s3000`) is vendored from
hitachi_s3000_control_lib.
"""
from .control import MicroscopeControl, NotAvailable, StubMicroscope
from .link import POLL, READ, SEM_SET, STAGE_CMD, MicroscopeLink
from .sem import MAGNIFICATIONS, PRESET_KEYS, SEMControl
from .poll import Poller
from .stage import AXES, StageBusy, StageControl

__all__ = ["MicroscopeControl", "NotAvailable", "StubMicroscope", "MicroscopeLink", "SEMControl", "StageControl", "StageBusy",
           "AXES", "Poller", "MAGNIFICATIONS", "PRESET_KEYS", "SEM_SET", "STAGE_CMD", "READ", "POLL",
           "open_microscope"]


def open_microscope(port: str, command_delay_s: float = 0.25, sem_polling: bool = True,
                    stage_polling: bool = True, stage_port: str | None = None, trackball_speed: int = 1,
                    **session_kw):
    """(link, SEMControl, StageControl): the SEM on *port* (e.g. ``"COM4"``) and the stage controller
    on *stage_port* (e.g. ``"COM7"``), or both simulated (*port* ``"sim"``).  *link* is the SEM's
    link; the stage's is ``link.stage_link`` (closed with it).  Without a *stage_port* the
    StageControl is None."""
    if str(port).lower() in ("sim", "simulator"):
        link = MicroscopeLink.simulated(command_delay_s=command_delay_s)
    else:
        sp = stage_port if stage_port and str(stage_port).lower() not in ("none", "off") else None
        link = MicroscopeLink.open(port, stage_port=sp, **session_kw)
    sem = SEMControl(link, polling=sem_polling)
    stage = (StageControl(link, polling=stage_polling, trackball_speed=trackball_speed)
             if link.stage_link is not None else None)
    return link, sem, stage
