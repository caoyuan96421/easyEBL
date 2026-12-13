"""Start of ``easyebl.exe``, the program without a console window (made by pip from ``pyproject.toml``).

There is no console to print to: everything printed goes to ``%APPDATA%\\easyEBL\\easyebl.log``, as does the
traceback of a crash, and an error that ends the program is shown in a message box.  (``python -m easyebl`` is
the same program in a console.)  Only the standard library is used here, so that a missing package is
reported too.
"""
from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path

__all__ = ["main", "log_path"]

#: a log larger than this is put aside (easyebl.log.old) at the next start
LOG_MAX_BYTES = 2_000_000


def log_path() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "easyEBL" / "easyebl.log"


def _open_log():
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, path.with_suffix(".log.old"))
    except OSError:  # none yet, or a running easyEBL has it open
        pass
    return open(path, "a", encoding="utf-8", errors="replace", buffering=1)  # (a second start only adds to it)


def _message(text: str) -> None:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "easyEBL", 0x10)  # an error box


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    log = _open_log()
    if sys.stdout is None or sys.stderr is None:  # no console
        sys.stdout = sys.stderr = log
    print(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} easyEBL start {' '.join(argv)}", file=log)
    import faulthandler

    faulthandler.enable(log)  # a crash inside a library leaves its traceback too
    try:
        from easyebl.app import main as run

        return int(run(argv) or 0)
    except SystemExit as e:  # wrong options (code 2), --help (0)
        if e.code:
            _message(f"easyEBL did not start (options: {' '.join(argv)}).\n\nDetails: {log_path()}")
        return e.code if isinstance(e.code, int) else int(bool(e.code))
    except BaseException as e:  # noqa: BLE001 - nobody else would see it
        traceback.print_exc(file=log)
        _message(f"easyEBL stopped with an error:\n\n{type(e).__name__}: {e}\n\nDetails: {log_path()}")
        return 1
