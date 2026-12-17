"""A DP5 that Windows is not set up for: finding it, and the elevated set-up's steps (nothing real is touched)."""
import json

import pytest

from easyebl.hal.dp5 import winsetup as ws
from easyebl.hal.mca import DP5PulseProcessor, MCAError

INST = ws.HARDWARE_ID + r"\6&1&0&2"
OTHER = "{00000000-1111-2222-3333-444444444444}"


@pytest.mark.parametrize("service, guids, problem", [
    ("", (), "no driver"), ("libusbK", (ws.AMPTEK_GUID,), "'libusbK'"), ("WINUSB", (), "GUID is missing"),
    ("WINUSB", (OTHER,), "another one"), ("WinUSB", (ws.AMPTEK_GUID.lower(),), "")])
def test_what_is_wrong(service, guids, problem):
    d = ws.DP5Device(INST, service, guids)
    assert d.ready == (not problem) and problem in d.problem


def test_the_guid_is_amptek_s():
    assert ws.AMPTEK_GUID == "{5A8ED6A1-7FC3-4b6a-A536-95DF35D03448}"


def _closed(monkeypatch, found):
    class Dev:
        is_open = False

        def open(self):
            raise OSError("no access")

        def close(self):
            pass

    monkeypatch.setattr(DP5PulseProcessor, "_make_device", lambda self: Dev())
    monkeypatch.setattr(ws, "find", found)
    return DP5PulseProcessor()


def test_a_failed_open_says_that_the_dp5_needs_the_set_up(monkeypatch):
    dev = ws.DP5Device(INST)
    p = _closed(monkeypatch, lambda: dev)
    with pytest.raises(MCAError, match="not set up in Windows: Windows has no driver"):
        p.open()
    assert p.needs_setup is dev


def test_a_dp5_set_up_keeps_the_error_of_open(monkeypatch):
    def broken():
        raise OSError("registry")

    for found in (lambda: None, broken):
        p = _closed(monkeypatch, found)
        with pytest.raises(MCAError, match="no access"):
            p.open()
        assert p.needs_setup is None


@pytest.mark.parametrize("service, calls", [
    ("", ["class", "bind", "guid", "restart", "close"]), ("WINUSB", ["guid", "restart", "close"])])
def test_the_steps(monkeypatch, service, calls):
    done, state = [], {"d": ws.DP5Device(INST, service)}

    class Fake:
        def __init__(self, instance):
            assert instance == INST

        set_class = lambda self: done.append("class")  # noqa: E731
        bind = lambda self: done.append("bind") or False  # noqa: E731
        write_guid = lambda self: done.append("guid")  # noqa: E731
        close = lambda self: done.append("close")  # noqa: E731

        def restart(self):
            done.append("restart")
            state["d"] = ws.DP5Device(INST, "WINUSB", (ws.AMPTEK_GUID,))
            return False

    monkeypatch.setattr(ws, "_present", lambda i: True)
    monkeypatch.setattr(ws, "_read", lambda i: state["d"])
    monkeypatch.setattr(ws, "_Setup", Fake)
    assert ws.setup(INST) == "" and done == calls


def test_only_a_connected_dp5_is_set_up(monkeypatch):
    monkeypatch.setattr(ws, "_Setup", lambda i: pytest.fail("touched"))
    monkeypatch.setattr(ws, "_present", lambda i: False)
    for inst, msg in ((r"USB\VID_1234&PID_5678\1", "not a DP5"), (INST, "not connected")):
        with pytest.raises(ws.SetupError, match=msg):
            ws.setup(inst)


def test_the_result_comes_back(monkeypatch):
    answer, code = {}, [1]

    def run(exe, args, hwnd, timeout_s):
        with open(args[4], encoding="utf-8") as f:  # made by us beforehand (its owner may read it)
            assert f.read() == ""
        assert args[0] == "-I" and args[2:4] == ["--setup", INST]
        if answer:
            with open(args[4], "w", encoding="utf-8") as f:
                json.dump(answer, f)
        return code[0]

    monkeypatch.setattr(ws, "_run_as_admin", run)
    with pytest.raises(ws.SetupError, match="without a result"):
        ws.run_elevated(INST)
    answer["error"] = "installing WinUSB failed"
    with pytest.raises(ws.SetupError, match="installing WinUSB failed"):
        ws.run_elevated(INST)
    answer.clear()
    answer["note"] = "Unplug"
    assert ws.run_elevated(INST) == "Unplug"
    answer.clear()
    code[0] = 0  # no answer, but it reported success
    assert ws.run_elevated(INST) == ""


def test_an_unknown_option_changes_nothing(monkeypatch, capsys):
    monkeypatch.setattr(ws, "devices", lambda: [ws.DP5Device(INST)])
    monkeypatch.setattr(ws, "run_elevated", lambda *a, **k: pytest.fail("set up"))
    assert ws.main(["--help"]) == 2 and "usage" in capsys.readouterr().out
