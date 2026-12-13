"""Install, repair or update easyEBL in its folder (run by ``install.bat``).  Only what is missing is done:

1. Python: 3.10 or newer, 64-bit;
2. ``.venv``: made when there is none, made anew (the old one kept as ``.venv-old``) when its Python does not run;
3. the packages of ``requirements.txt`` that are missing or too old;
4. easyEBL itself with ``easyebl.exe`` (``pip install -e .``: the program runs from this folder);
5. the Desktop shortcut.

Not installed here: the hardware's drivers (NI-DAQmx, NI-488.2 / NI-VISA, WinUSB for the DP5 – README.md).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
PYTHON = VENV / "Scripts" / "python.exe"
EXE = VENV / "Scripts" / "easyebl.exe"
ICON = VENV / "easyebl.ico"
MIN_PYTHON = (3, 10)

#: run by the venv's Python: the lines of requirements.txt that are not met
MISSING = r"""
import importlib.metadata as m, sys
from pip._vendor.packaging.requirements import Requirement
for line in open("requirements.txt", encoding="utf-8"):
    line = line.split("#")[0].strip()
    if line:
        r = Requirement(line)
        try:
            ok = r.specifier.contains(m.version(r.name), prereleases=True)
        except m.PackageNotFoundError:
            ok = False
        if not ok:
            print(line)
"""
#: … is easyEBL installed from this folder, this version, with its GUI program?
INSTALLED = r"""
import importlib.metadata as m, json, pathlib, sys, re
want = re.search(r'^version = "(.+)"', open("pyproject.toml", encoding="utf-8").read(), re.M).group(1)
for d in m.distributions(name="easyebl"):
    url = json.loads(d.read_text("direct_url.json") or "{}")
    here = pathlib.Path.cwd().as_uri().lower()
    if (d.version == want and url.get("url", "").lower() == here and url.get("dir_info", {}).get("editable")
            and any(e.group == "gui_scripts" and e.name == "easyebl" for e in d.entry_points)):
        sys.exit(0)
sys.exit(1)
"""
#: … the program's own icon as an .ico file (argument: the file)
MAKE_ICON = r"""
import os, struct, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6 import QtCore, QtWidgets
from easyebl.app.gui import ICON_SIZES, make_icon
app = QtWidgets.QApplication([])
icon, pngs = make_icon(), []
for n in ICON_SIZES:
    b = QtCore.QBuffer()
    b.open(QtCore.QIODevice.WriteOnly)
    icon.pixmap(n, n).save(b, "PNG")
    pngs.append(bytes(b.data()))
head, pos = struct.pack("<HHH", 0, 1, len(pngs)), 6 + 16 * len(pngs)
for n, d in zip(ICON_SIZES, pngs):
    head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(d), pos)
    pos += len(d)
open(sys.argv[1], "wb").write(head + b"".join(pngs))
"""
SHORTCUT = r"""
$ErrorActionPreference = 'Stop'
$d = $env:EBL_DESKTOP; if (-not $d) { $d = [Environment]::GetFolderPath('Desktop') }
$l = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'easyEBL.lnk'))
$l.TargetPath = $env:EBL_EXE; $l.Arguments = ''; $l.WorkingDirectory = [Environment]::GetFolderPath('MyDocuments')
$l.IconLocation = $env:EBL_ICON + ',0'
$l.Description = 'easyEBL: SEM imaging, EDS and e-beam lithography'
$l.Save()
"""


class Failed(Exception):
    pass


def say(text: str) -> None:
    print(text, flush=True)  # (in order with what pip prints)


def run(*args, what: str, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run([str(a) for a in args], cwd=ROOT, **kw)
    if r.returncode:
        raise Failed(f"{what} failed" + (f": {r.stderr.strip()[-800:]}" if r.stderr else " (see the messages above)"))
    return r


def venv_works() -> bool:
    if not PYTHON.exists():
        return False
    code = f"import sys, pip; sys.exit(0 if sys.version_info >= {MIN_PYTHON} else 1)"
    try:
        return subprocess.run([str(PYTHON), "-c", code], capture_output=True).returncode == 0
    except OSError:
        return False


def main() -> int:
    if sys.platform != "win32":
        raise Failed("this installer is for Windows; elsewhere follow 'Install' in README.md")
    if sys.version_info < MIN_PYTHON or sys.maxsize < 2**32:
        raise Failed(f"easyEBL needs 64-bit Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer; this is {sys.version}")
    say(f"easyEBL folder: {ROOT}\nPython {sys.version.split()[0]}: OK")

    if venv_works():
        say(".venv: OK")
    else:
        if VENV.exists():
            old = ROOT / ".venv-old"
            if old.exists():
                raise Failed(f"{VENV} does not work, and {old} exists already: delete one of them")
            say(".venv does not work: kept as .venv-old")
            VENV.rename(old)
        say("making .venv …")
        run(sys.executable, "-m", "venv", VENV, what="making .venv")

    missing = run(PYTHON, "-c", MISSING, what="checking the packages", capture_output=True, text=True).stdout.split("\n")
    missing = [m for m in missing if m.strip()]
    if missing:
        say("installing the missing packages (needs the internet): " + ", ".join(missing))
        run(PYTHON, "-m", "pip", "install", "--disable-pip-version-check", *missing, what="installing the packages")
    else:
        say("packages: OK")

    if EXE.exists() and subprocess.run([str(PYTHON), "-c", INSTALLED], cwd=ROOT).returncode == 0:
        say("easyebl.exe: OK")
    else:
        say("installing easyEBL …")
        run(PYTHON, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-deps", "-e", ".",
            what="installing easyEBL (close easyEBL if it is running)")
    run(PYTHON, "-c", MAKE_ICON, ICON, what="making the icon", capture_output=True, text=True)
    env = dict(os.environ, EBL_EXE=str(EXE), EBL_ICON=str(ICON))
    run("powershell", "-NoProfile", "-Command", SHORTCUT, what="making the Desktop shortcut", env=env,
        capture_output=True, text=True)
    say("Desktop shortcut: OK\n\neasyEBL is ready: start it with the easyEBL shortcut on the Desktop.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Failed as e:
        say(f"\nERROR: {e}")
        raise SystemExit(1) from None
