"""The easyEBL program: one entry point for every subsystem.

    easyebl                  # the instrument configuration saved in Hardware → Configure…
    easyebl --sim            # this session on simulators only (nothing saved)
    easyebl --open litho     # bring these forward: sem, eds, microscope, litho
    python -m easyebl        # the same

Starting it opens the main window - SEM, EDS and Lithography tabs, the microscope
on the left, the active subsystem's settings on the right, data at the bottom.  It
runs in the foreground: closing the window shuts easyEBL down and disconnects the
hardware (it asks first).  A second start only brings the running program's window
forward.

* :mod:`.config`  – :class:`SystemConfig` (``%APPDATA%\\easyEBL\\system.json``)
* :mod:`.backend` – :class:`SystemBackend`: DAQ + imaging engine, DP5 + EDS controller, microscope port
* :mod:`.gui`     – :class:`EasyEBLApp`: the backend and the main window; the hardware dialog
"""
from __future__ import annotations

import argparse
import getpass
import sys

from .backend import ComponentStatus, SystemBackend
from .config import SystemConfig

__all__ = ["SystemConfig", "SystemBackend", "ComponentStatus", "main", "instance_name"]

SUBSYSTEM_KEYS = ("sem", "eds", "microscope", "litho")


def instance_name() -> str:
    """Local-socket name of the running easyEBL of this user."""
    user = "".join(c for c in getpass.getuser() if c.isalnum()) or "user"
    return f"easyebl-{user}"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="easyebl", description="easyEBL – SEM imaging, EDS, microscope control "
                                                            "and e-beam lithography")
    p.add_argument("--sim", action="store_true",
                   help="use simulators for every device in this session (the saved configuration is kept)")
    p.add_argument("--config", default=None, help="hardware configuration JSON (default: per-user file)")
    p.add_argument("--open", default="", metavar="LIST",
                   help="open these subsystems at start, comma separated: " + ", ".join(SUBSYSTEM_KEYS))
    return p


def _send_to_running(name: str, message: str) -> bool:
    from PySide6 import QtNetwork

    s = QtNetwork.QLocalSocket()
    s.connectToServer(name)
    if not s.waitForConnected(500):
        return False
    s.write((message + "\n").encode("utf-8"))
    s.flush()
    s.waitForBytesWritten(1000)
    s.waitForReadyRead(3000)  # the running program answers "ok" once it has the message
    s.disconnectFromServer()
    return True


def _listen(name: str, app_obj):
    from PySide6 import QtCore, QtNetwork

    QtNetwork.QLocalServer.removeServer(name)  # a stale socket left by a crash
    server = QtNetwork.QLocalServer(app_obj)
    server.listen(name)

    def on_conn():
        while server.hasPendingConnections():
            c = server.nextPendingConnection()
            buf = bytearray()

            def read(c=c, buf=buf):
                buf.extend(bytes(c.readAll()))
                while b"\n" in buf:
                    line, _, rest = bytes(buf).partition(b"\n")
                    buf[:] = rest
                    c.write(b"ok\n")
                    c.flush()
                    # handled after this slot: a dialog opened by the command must not block the reply
                    QtCore.QTimer.singleShot(0, lambda t=line.decode("utf-8", "replace"): app_obj.handle_command(t))

            def done(c=c, buf=buf):
                read()
                if buf:
                    app_obj.handle_command(bytes(buf).decode("utf-8", "replace"))
                    buf.clear()
                c.deleteLater()

            c.readyRead.connect(read)
            c.disconnected.connect(done)
            read()  # what arrived before the signals were connected

    server.newConnection.connect(on_conn)
    return server


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    args = _parser().parse_args(argv)
    opens = [k.strip() for k in args.open.split(",") if k.strip()]
    bad = [k for k in opens if k not in SUBSYSTEM_KEYS]
    if bad:
        _parser().error(f"unknown subsystem(s): {', '.join(bad)}")

    from PySide6 import QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("easyEBL")
    name = instance_name()
    # one easyEBL per user: the DAQ, the DP5 and the serial port can be opened by one process only
    if _send_to_running(name, "open " + ",".join(opens) if opens else "show"):
        print("easyEBL is already running – its window was brought to the front.")
        return 0

    from ..gui.maingc import install as collect_on_main_thread

    collect_on_main_thread(app)  # (never on a worker: a QObject deleted there can freeze the program)
    from ..imaging.sem.window import apply_dark_theme
    from .gui import EasyEBLApp

    apply_dark_theme(app)
    # the font: the system's application font, its size included
    from ..gui.splash import Splash

    splash = Splash()  # the logo and each step of the start, until the main window shows
    splash.show()
    splash.step("Reading the configuration…")
    config = SystemConfig.load(args.config)
    if args.sim:
        config = config.as_simulated()
    import os

    from .config import default_config_path

    layout = os.path.join(os.path.dirname(args.config or default_config_path()), "mainwindow.ini")
    splash.step("Loading the settings…")
    ui = EasyEBLApp(config, persistent=not args.sim, layout_path=layout)
    server = _listen(name, ui)
    ui.start(progress=splash.step)
    splash.finish(ui.main)
    for k in opens:
        ui.open(k)
    try:
        return app.exec()
    finally:
        server.close()
        if not ui.closing:
            ui.shutdown(ask=False)
