"""Windows set-up of a DP5: bind Microsoft's WinUSB driver to it and register its interface GUID.

Windows has no driver of its own for the DP5 (it shows as "?" in Device Manager), and choosing "WinUsb
Device" there by hand leaves out the device interface GUID, without which no program can open it.
:func:`find` tells, without administrator rights, whether a connected DP5 lacks either;
:func:`run_elevated` starts this file as administrator (Windows asks the user) to put it right.

No driver is installed: ``winusb.inf`` is part of Windows and signed by Microsoft.  Windows keeps the
set-up per USB port (the DP5 has no USB serial number), so another port may need it again.

By hand: ``python winsetup.py`` (shows the DP5 and sets it up if needed).  Standard library only, so that
the elevated part imports nothing else.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
import json
import os
import sys

HARDWARE_ID = r"USB\VID_10C4&PID_842A"
#: the one interface GUID Amptek's own programs (DPPMCA) look for; libusb takes any
AMPTEK_GUID = "{5A8ED6A1-7FC3-4b6a-A536-95DF35D03448}"
WINUSB_ID = r"USB\MS_COMP_WINUSB"                          # "WinUsb Device" in winusb.inf
USBDEVICE_CLASS = "{88BAE032-5A81-49F0-BC3D-A4FF138216D6}"  # its set-up class
TIMEOUT_S = 180.0


class SetupError(Exception):
    """The set-up failed; the text says at which step."""


class SetupDeclined(SetupError):
    """The user did not give the administrator permission."""


@dataclass(frozen=True)
class DP5Device:
    """A connected DP5 as Windows has it."""

    instance: str                  # e.g. USB\VID_10C4&PID_842A\6&120FF77A&0&2
    service: str = ""              # its driver ("" : none)
    guids: tuple[str, ...] = ()    # its registered interface GUIDs

    @property
    def has_winusb(self) -> bool:
        return self.service.upper() == "WINUSB"

    @property
    def ready(self) -> bool:
        return self.has_winusb and AMPTEK_GUID.upper() in (g.upper() for g in self.guids)

    @property
    def problem(self) -> str:
        if self.ready:
            return ""
        if not self.service:
            return "Windows has no driver for it"
        if not self.has_winusb:
            return f"it uses the driver '{self.service}' instead of WinUSB"
        return "its WinUSB interface GUID is missing" if not self.guids else "its WinUSB interface GUID is another one"


# ============================================================== look (no administrator rights)
def _present(instance: str) -> bool:
    cfg = ctypes.WinDLL("cfgmgr32")
    node = w.DWORD()
    return cfg.CM_Locate_DevNodeW(ctypes.byref(node), ctypes.c_wchar_p(instance), 0) == 0  # (0: connected ones only)


def _read(instance: str) -> DP5Device:
    import winreg

    path = "SYSTEM\\CurrentControlSet\\Enum\\" + instance
    service, guids = "", []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
        try:
            service = str(winreg.QueryValueEx(k, "Service")[0] or "")
        except OSError:
            pass
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path + "\\Device Parameters") as k:
            for name in ("DeviceInterfaceGUIDs", "DeviceInterfaceGUID"):
                try:
                    v = winreg.QueryValueEx(k, name)[0]
                except OSError:
                    continue
                guids += [v] if isinstance(v, str) else list(v or [])
    except OSError:
        pass
    return DP5Device(instance, service, tuple(g for g in guids if g))


def devices() -> list[DP5Device]:
    """The DP5s connected now (Windows; elsewhere none)."""
    if sys.platform != "win32":
        return []
    import winreg

    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Enum\\" + HARDWARE_ID) as k:
            names = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except OSError:
        return []  # never connected
    for n in names:
        inst = f"{HARDWARE_ID}\\{n}"
        try:
            if _present(inst):
                out.append(_read(inst))
        except OSError:
            continue
    return out


def find() -> DP5Device | None:
    """The first connected DP5 that needs the set-up, or None."""
    return next((d for d in devices() if not d.ready), None)


# ============================================================== start the elevated part
class _ExecInfo(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("fMask", w.ULONG), ("hwnd", w.HWND), ("lpVerb", w.LPCWSTR),
                ("lpFile", w.LPCWSTR), ("lpParameters", w.LPCWSTR), ("lpDirectory", w.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", w.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY), ("dwHotKey", w.DWORD), ("hIcon", w.HANDLE),
                ("hProcess", w.HANDLE)]


def _run_as_admin(exe: str, args: list[str], hwnd: int, timeout_s: float) -> int:
    """Run and wait; the exit code.  :class:`SetupDeclined` if the user says no."""
    import subprocess

    sh = ctypes.WinDLL("shell32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ole = ctypes.WinDLL("ole32")
    sh.ShellExecuteExW.argtypes = [ctypes.POINTER(_ExecInfo)]
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k32.CloseHandle.argtypes = [w.HANDLE]
    i = _ExecInfo(fMask=0x40 | 0x100, hwnd=hwnd or None, lpVerb="runas", lpFile=exe,  # keep the handle, no DDE wait
                  lpParameters=subprocess.list2cmdline(args), nShow=0)
    i.cbSize = ctypes.sizeof(i)
    com = ole.CoInitializeEx(None, 0x2 | 0x4) >= 0  # ShellExecuteEx wants it, also on a worker thread
    try:
        if not sh.ShellExecuteExW(ctypes.byref(i)):
            e = ctypes.get_last_error()
            if e == 1223:  # ERROR_CANCELLED
                raise SetupDeclined("the administrator permission was not given")
            raise SetupError(f"could not start the set-up: {ctypes.FormatError(e).strip()} ({e})")
        try:
            if k32.WaitForSingleObject(i.hProcess, int(timeout_s * 1000)):
                raise SetupError(f"the set-up did not finish within {timeout_s:.0f} s")
            code = w.DWORD()
            k32.GetExitCodeProcess(i.hProcess, ctypes.byref(code))
            return code.value
        finally:
            k32.CloseHandle(i.hProcess)
    finally:
        if com:
            ole.CoUninitialize()


def run_elevated(instance: str, hwnd: int = 0, timeout_s: float = TIMEOUT_S) -> str:
    """Set up the DP5 *instance* as administrator and wait for it.  Returns a note for the user ("" or that
    the DP5 must be unplugged and plugged in); raises :class:`SetupError`."""
    import shutil
    import tempfile

    exe = sys.executable
    quiet = os.path.join(os.path.dirname(exe), "pythonw.exe")  # no console window
    folder = tempfile.mkdtemp(prefix="easyebl-dp5-")
    result = os.path.join(folder, "result.json")
    try:
        # made here, so that it stays ours: in this private folder only a file's owner (and administrators) may
        # read it, and what the elevated part makes belongs to the administrators
        with open(result, "w", encoding="utf-8"):
            pass
        # -I: the elevated Python takes nothing from the folder or the environment it is started in
        code = _run_as_admin(quiet if os.path.exists(quiet) else exe,
                             ["-I", os.path.abspath(__file__), "--setup", instance, result], hwnd, timeout_s)
        try:
            with open(result, encoding="utf-8") as f:
                r = json.load(f)
        except (OSError, ValueError):
            if code == 0:  # main() returns 0 only after the DP5 was checked
                return ""
            raise SetupError(f"the set-up ended without a result (exit code {code})") from None
        if r.get("error"):
            raise SetupError(r["error"])
        return r.get("note", "")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ============================================================== the elevated part (SetupAPI)
class _GUID(ctypes.Structure):
    _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]


class _DevInfo(ctypes.Structure):  # SP_DEVINFO_DATA
    _fields_ = [("cbSize", w.DWORD), ("ClassGuid", _GUID), ("DevInst", w.DWORD), ("Reserved", ctypes.c_size_t)]


class _InstallParams(ctypes.Structure):  # SP_DEVINSTALL_PARAMS_W
    _fields_ = [("cbSize", w.DWORD), ("Flags", w.DWORD), ("FlagsEx", w.DWORD), ("hwndParent", w.HWND),
                ("InstallMsgHandler", ctypes.c_void_p), ("InstallMsgHandlerContext", ctypes.c_void_p),
                ("FileQueue", ctypes.c_void_p), ("ClassInstallReserved", ctypes.c_size_t), ("Reserved", w.DWORD),
                ("DriverPath", w.WCHAR * 260)]


class _DrvInfo(ctypes.Structure):  # SP_DRVINFO_DATA_V2_W
    _fields_ = [("cbSize", w.DWORD), ("DriverType", w.DWORD), ("Reserved", ctypes.c_size_t),
                ("Description", w.WCHAR * 256), ("MfgName", w.WCHAR * 256), ("ProviderName", w.WCHAR * 256),
                ("DriverDate", w.FILETIME), ("DriverVersion", ctypes.c_uint64)]


class _DrvDetail(ctypes.Structure):  # SP_DRVINFO_DETAIL_DATA_W
    _fields_ = [("cbSize", w.DWORD), ("InfDate", w.FILETIME), ("CompatIDsOffset", w.DWORD),
                ("CompatIDsLength", w.DWORD), ("Reserved", ctypes.c_size_t), ("SectionName", w.WCHAR * 256),
                ("InfFileName", w.WCHAR * 260), ("DrvDescription", w.WCHAR * 256), ("HardwareID", w.WCHAR * 1)]


class _PropChange(ctypes.Structure):  # SP_PROPCHANGE_PARAMS
    _fields_ = [("cbSize", w.DWORD), ("InstallFunction", w.DWORD), ("StateChange", w.DWORD), ("Scope", w.DWORD),
                ("HwProfile", w.DWORD)]


_CLASSDRIVER = 1              # SPDIT_CLASSDRIVER
_NEED_REBOOT = 0x80 | 0x100   # DI_NEEDRESTART | DI_NEEDREBOOT


class _Setup:
    """One device in a SetupAPI device information set."""

    def __init__(self, instance: str):
        P = ctypes.POINTER
        self.api = a = ctypes.WinDLL("setupapi", use_last_error=True)
        H, D = w.HANDLE, P(_DevInfo)
        for name, args in (
                ("SetupDiOpenDeviceInfoW", [H, w.LPCWSTR, w.HWND, w.DWORD, D]),
                ("SetupDiGetDeviceInstallParamsW", [H, D, P(_InstallParams)]),
                ("SetupDiSetDeviceInstallParamsW", [H, D, P(_InstallParams)]),
                ("SetupDiSetDeviceRegistryPropertyW", [H, D, w.DWORD, ctypes.c_void_p, w.DWORD]),
                ("SetupDiBuildDriverInfoList", [H, D, w.DWORD]),
                ("SetupDiEnumDriverInfoW", [H, D, w.DWORD, w.DWORD, P(_DrvInfo)]),
                ("SetupDiGetDriverInfoDetailW", [H, D, P(_DrvInfo), ctypes.c_void_p, w.DWORD, P(w.DWORD)]),
                ("SetupDiSetSelectedDriverW", [H, D, P(_DrvInfo)]),
                ("SetupDiSetClassInstallParamsW", [H, D, ctypes.c_void_p, w.DWORD]),
                ("SetupDiCallClassInstaller", [w.DWORD, H, D]),
                ("SetupDiDestroyDeviceInfoList", [H])):
            f = getattr(a, name)
            f.argtypes, f.restype = args, w.BOOL
        a.SetupDiCreateDeviceInfoList.argtypes = [ctypes.c_void_p, w.HWND]
        a.SetupDiCreateDeviceInfoList.restype = H
        a.SetupDiOpenDevRegKey.argtypes = [H, D, w.DWORD, w.DWORD, w.DWORD, w.DWORD]
        a.SetupDiOpenDevRegKey.restype = H
        a.SetupDiCreateDevRegKeyW.argtypes = [H, D, w.DWORD, w.DWORD, w.DWORD, ctypes.c_void_p, w.LPCWSTR]
        a.SetupDiCreateDevRegKeyW.restype = H
        self.bad = ctypes.c_void_p(-1).value
        self.set = a.SetupDiCreateDeviceInfoList(None, None)
        if self.set in (None, self.bad):
            self._fail("opening the device list")
        self.dev = _DevInfo(cbSize=ctypes.sizeof(_DevInfo))
        self._do("opening the DP5", "SetupDiOpenDeviceInfoW", instance, None, 0, ctypes.byref(self.dev), dev=False)

    def close(self) -> None:
        self.api.SetupDiDestroyDeviceInfoList(self.set)

    @staticmethod
    def _fail(step: str, code: int | None = None):
        code = ctypes.get_last_error() if code is None else code
        raise SetupError(f"{step} failed: {ctypes.FormatError(code).strip()} (0x{code & 0xFFFFFFFF:08X})")

    def _do(self, step: str, fn: str, *args, dev: bool = True) -> None:
        a = (self.set, ctypes.byref(self.dev), *args) if dev else (self.set, *args)
        if not getattr(self.api, fn)(*a):
            self._fail(step)

    def _params(self) -> _InstallParams:
        p = _InstallParams(cbSize=ctypes.sizeof(_InstallParams))
        self._do("reading the install parameters", "SetupDiGetDeviceInstallParamsW", ctypes.byref(p))
        return p

    # -------------------------------------------------------------------------- steps
    def set_class(self) -> None:
        """A DP5 without a driver has no set-up class, and the drivers to choose from are the class's."""
        buf = ctypes.create_unicode_buffer(USBDEVICE_CLASS)
        self._do("setting the device class", "SetupDiSetDeviceRegistryPropertyW", 0x8, buf, ctypes.sizeof(buf))

    def winusb_driver(self) -> _DrvInfo:
        """"WinUsb Device" of Windows' own winusb.inf (changes nothing)."""
        p = self._params()
        p.Flags |= 0x00010000    # DI_ENUMSINGLEINF: only the file in DriverPath
        p.FlagsEx |= 0x00000800  # DI_FLAGSEX_ALLOWEXCLUDEDDRVS
        p.DriverPath = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "INF", "winusb.inf")
        self._do("choosing winusb.inf", "SetupDiSetDeviceInstallParamsW", ctypes.byref(p))
        self._do("reading winusb.inf", "SetupDiBuildDriverInfoList", _CLASSDRIVER)
        i = 0
        while True:
            d = _DrvInfo(cbSize=ctypes.sizeof(_DrvInfo))
            if not self.api.SetupDiEnumDriverInfoW(self.set, ctypes.byref(self.dev), _CLASSDRIVER, i, ctypes.byref(d)):
                raise SetupError("'WinUsb Device' was not found in Windows' winusb.inf")
            if WINUSB_ID in self._driver_ids(d):
                return d
            i += 1

    def _driver_ids(self, d: _DrvInfo) -> list[str]:
        buf = ctypes.create_string_buffer(16384)
        detail = ctypes.cast(buf, ctypes.POINTER(_DrvDetail)).contents
        detail.cbSize = ctypes.sizeof(_DrvDetail)
        if not self.api.SetupDiGetDriverInfoDetailW(self.set, ctypes.byref(self.dev), ctypes.byref(d), buf, len(buf),
                                                    None):
            return []
        text = buf.raw[_DrvDetail.HardwareID.offset:].decode("utf-16-le", "replace")
        return [s.upper() for s in text.split("\0") if s]

    def bind(self) -> bool:
        """Bind WinUSB; True if Windows wants a restart for it."""
        d = self.winusb_driver()
        self._do("selecting WinUSB", "SetupDiSetSelectedDriverW", ctypes.byref(d))
        f = ctypes.WinDLL("newdev", use_last_error=True).DiInstallDevice
        f.argtypes = [w.HWND, w.HANDLE, ctypes.POINTER(_DevInfo), ctypes.POINTER(_DrvInfo), w.DWORD,
                      ctypes.POINTER(w.BOOL)]
        f.restype = w.BOOL
        reboot = w.BOOL(False)
        if not f(None, self.set, ctypes.byref(self.dev), ctypes.byref(d), 0, ctypes.byref(reboot)):
            self._fail("installing WinUSB for the DP5")
        return bool(reboot.value)

    def write_guid(self) -> None:
        import winreg

        args = (self.set, ctypes.byref(self.dev), 1, 0, 1)  # DICS_FLAG_GLOBAL, -, DIREG_DEV: "Device Parameters"
        key = self.api.SetupDiOpenDevRegKey(*args, winreg.KEY_READ | winreg.KEY_WRITE)
        if key in (None, self.bad):
            key = self.api.SetupDiCreateDevRegKeyW(*args, None, None)
            if key in (None, self.bad):
                self._fail("opening the DP5's registry key")
        try:
            winreg.SetValueEx(key, "DeviceInterfaceGUIDs", 0, winreg.REG_MULTI_SZ, [AMPTEK_GUID])
            try:
                winreg.DeleteValue(key, "DeviceInterfaceGUID")  # (another tool's: it must not win over ours)
            except FileNotFoundError:
                pass
        except OSError as e:
            raise SetupError(f"writing the interface GUID failed: {e}") from e
        finally:
            winreg.CloseKey(key)

    def restart(self) -> bool:
        """Restart the DP5's driver, which then registers the GUID; True if it could not be restarted now."""
        c = _PropChange(8, 0x12, 3, 1, 0)  # DIF_PROPERTYCHANGE: DICS_PROPCHANGE, global
        self._do("preparing the restart", "SetupDiSetClassInstallParamsW", ctypes.byref(c), ctypes.sizeof(c))
        if not self.api.SetupDiCallClassInstaller(0x12, self.set, ctypes.byref(self.dev)):
            self._fail("restarting the DP5")
        return bool(self._params().Flags & _NEED_REBOOT)


def setup(instance: str) -> str:
    """Bind, write the GUID, restart (as administrator).  Returns the note of :func:`run_elevated`."""
    if not instance.upper().startswith(HARDWARE_ID + "\\"):
        raise SetupError(f"not a DP5: {instance}")
    if not _present(instance):
        raise SetupError("the DP5 is not connected any more")
    s = _Setup(instance)
    try:
        again = False
        if not _read(instance).has_winusb:
            s.set_class()
            again = s.bind()
        s.write_guid()  # after the driver: installing it clears the device's parameters
        again = s.restart() or again
    finally:
        s.close()
    d = _read(instance)
    if not d.ready:
        raise SetupError(f"Windows reported no error, but {d.problem}")
    return "Unplug the DP5 and plug it in again to finish." if again else ""


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "--setup":  # started by run_elevated
        try:
            r = {"note": setup(argv[1])}
        except Exception as e:  # noqa: BLE001 - reported by the program that started this
            r = {"error": str(e) or type(e).__name__}
        with open(argv[2], "w", encoding="utf-8") as f:
            json.dump(r, f)
        return 1 if "error" in r else 0
    if argv:  # never set anything up on an option that is not understood
        print("usage: python winsetup.py   (no options: shows the DP5 and sets it up if needed)")
        return 2
    found = devices()
    if not found:
        print("No DP5 is connected (USB 10C4:842A).")
        return 1
    for d in found:
        print(f"{d.instance}: {d.problem or 'ready (WinUSB, GUID ' + AMPTEK_GUID + ')'}")
        if not d.ready:
            print("setting it up (Windows asks for administrator permission) …")
            try:
                print(run_elevated(d.instance) or "done")
            except SetupError as e:
                print(f"ERROR: {e}")
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
