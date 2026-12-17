"""Persistent microscope settings (port, polling, magnification calibration, beam presets) – JSON, no Qt.

Stored per user in ``%APPDATA%\\easyEBL\\microscope.json`` (Windows) or
``~/.config/easyebl/microscope.json``; ``EASYEBL_MICROSCOPE_SETTINGS`` overrides
the path.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import os

__all__ = ["MicroscopeSettings", "default_settings_path"]


def default_settings_path() -> str:
    env = os.environ.get("EASYEBL_MICROSCOPE_SETTINGS")
    if env:
        return env
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "easyEBL", "microscope.json")
    return os.path.join(os.path.expanduser("~"), ".config", "easyebl", "microscope.json")


@dataclass
class MicroscopeSettings:
    port: str = "COM4"
    sem_polling: bool = True  # background read of the SEM settings (easyebl.microscope.poll)
    stage_polling: bool = True  # background read of the stage positions
    #: the global field calibration: the field (µm) the full deflection range sweeps at ×1;
    #: the field at magnification M is this / M (easyebl.microscope.coupling.FieldScale)
    field_at_1x_um: float = 100_000.0
    #: the magnification used while the microscope does not report one (not connected)
    manual_magnification: float = 1000.0
    #: X / Y one-way approach (backlash clearing) distance, µm; 0: off (easyebl.microscope.stage)
    stage_backlash_um: float = 50.0
    #: Z one-way approach, the sample always arriving from below (Z going −), µm; 0: off
    stage_z_backlash_um: float = 50.0
    #: R one-way approach (backlash clearing), degrees; 0: off
    stage_r_backlash_deg: float = 1.0
    #: the periodic error of the X / Y drives (easyebl.microscope.correction, StageCorrection.to_dict; None: not
    #: measured), and the switch: used or not
    stage_correction: dict | None = None
    stage_correcting: bool = False
    #: a stage read with no answer (the stage may be in use): tries in all before the stage link is
    #: not connected, and the wait between them (s)
    stage_retry_tries: int = 3
    stage_retry_wait_s: float = 10.0
    #: the trackball speed sent to the stage controller (0 slow, 1 medium, 2 fast)
    stage_trackball_speed: int = 1
    #: the Column panel's Advanced rollout is open
    column_advanced: bool = False
    #: named beam presets: [{"name": ..., "beam_coarse": ..., "beam_fine": ..., "stig_x": ...,
    #: "stig_y": ..., "contrast": ..., "brightness": ...}, ...] (raw SEM settings)
    beam_presets: list = field(default_factory=list)
    path: str = field(default="", repr=False, compare=False)

    @classmethod
    def load(cls, path: str | None = None) -> "MicroscopeSettings":
        path = path or default_settings_path()
        s = cls()
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
            known = {f.name for f in fields(cls)} - {"path"}
            if "field_at_1x_um" not in d and d.get("field_mag_product_um"):  # the same constant, renamed
                d["field_at_1x_um"] = d["field_mag_product_um"]
            if "sem_polling" not in d and "sem_status_poll_s" in d:  # the old periodic poll (0: off)
                d["sem_polling"] = bool(d["sem_status_poll_s"])
            for k, v in d.items():
                if k in known:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
        s.path = path
        return s

    def save(self, path: str | None = None) -> str:
        path = path or self.path or default_settings_path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        d = asdict(self)
        d.pop("path", None)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
        os.replace(tmp, path)
        self.path = path
        return path
