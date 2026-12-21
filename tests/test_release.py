"""`probe release`: stop the local bridge holding a target, so another tool can open the port.

On Windows a COM port opens exclusively: while the persistent daemon holds it, esptool or the
Arduino IDE cannot flash the board until its idle timeout. `probe --backend serial --target X
release` stops it now. Only a daemon known to be ours is signalled: alive, ours, and answering as a
probe-bridge on the port it registered; a reused pid behind a dead daemon's file is never killed.
"""

import glob
import json
import os
import socket
import time

import pytest

from espilon_probe import cli
from espilon_probe.backends import serial as launcher
from espilon_probe.backends.serial import SerialBackend

from _host import needs_pty


@needs_pty
def test_release_stops_the_daemon_and_frees_the_line(probe_runtime, capsys):
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        b = SerialBackend(path)
        b.open()
        b.close()
        infos = glob.glob(str(probe_runtime / "espilon-probe" / "*.json"))
        assert len(infos) == 1
        registration = json.load(open(infos[0], encoding="utf-8"))
        pid = registration["pid"]
        # A daemon of 1.0.0 requires its token: release must send it, or it could not stop it.
        assert len(registration["token"]) == 32
        assert cli.main(["--backend", "serial", "--target", path, "release"]) == 0
        assert capsys.readouterr().out.strip() == f"released the serial bridge for {path}"
        assert not launcher._pid_alive(pid)
        assert not os.path.exists(infos[0])
        assert cli.main(["--backend", "serial", "--target", path, "release"]) == 0
        assert capsys.readouterr().out.strip() == f"no serial bridge running for {path}"
    finally:
        os.close(master)


def test_a_registration_that_is_not_a_probe_bridge_is_never_signalled(probe_runtime, monkeypatch):
    """A live pid of ours (this very test) behind a port that is not a probe-bridge: release
    removes the registration and signals nothing."""
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen(1)
    killed = []
    monkeypatch.setattr(launcher.os, "kill",
                        lambda pid, sig: killed.append((pid, sig)) if sig else None)
    try:
        key = launcher._target_key("serial", "/dev/null-test")
        info = os.path.join(launcher._runtime_dir(), f"{key}.json")
        with open(info, "w", encoding="utf-8") as fh:
            json.dump({"port": other.getsockname()[1], "pid": os.getpid()}, fh)
        assert launcher.release_bridge("serial", "/dev/null-test", timeout=1) is False
        assert killed == [] and not os.path.exists(info)
    finally:
        other.close()


def test_release_needs_a_hardware_backend(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--target", "tcp://127.0.0.1:9", "release"])
    assert ei.value.code == 2
    assert "stops the local bridge of a hardware backend" in capsys.readouterr().err


@pytest.mark.usefixtures("linux_host")
def test_release_is_a_verb_ftdi_takes(probe_runtime, capsys):
    assert cli.main(["--backend", "ftdi", "release"]) == 0
    assert "no ftdi bridge running" in capsys.readouterr().out


# --- whose daemon, and is it busy (the re-review of cd3f90e) -----------------------------------------

def _hold(port, token):
    """A client in the middle of a command: handshake done, connection kept open."""
    from espilon_probe.core import wire
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(wire.encode(wire.hello(token=token)))
    assert wire.decode(s.makefile("rb"))["t"] == wire.WELCOME
    return s


@needs_pty
def test_a_busy_daemon_is_left_running_with_its_registration(probe_runtime, monkeypatch):
    """The review's repro: a `uart read -t 25` holds the daemon. release used to take the silent
    handshake for "no bridge", delete the live registration, and the next command spawned a
    second daemon on the same line."""
    from espilon_probe.core.errors import ProbeError
    monkeypatch.setattr(launcher, "_RELEASE_ANSWER_TIMEOUT", 1.0)
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        b = SerialBackend(path)
        b.open()
        b.close()
        info = glob.glob(str(probe_runtime / "espilon-probe" / "*.json"))[0]
        reg = json.load(open(info, encoding="utf-8"))
        holder = _hold(reg["port"], reg["token"])
        try:
            with pytest.raises(ProbeError, match=r"is busy: another probe command is using it"):
                launcher.release_bridge("serial", path, timeout=2)
            assert os.path.exists(info) and launcher._pid_alive(reg["pid"])
        finally:
            holder.close()
        assert launcher.release_bridge("serial", path, timeout=5) is True
        assert not launcher._pid_alive(reg["pid"]) and not os.path.exists(info)
    finally:
        os.close(master)


def _bystander(*marker):
    import subprocess
    import sys
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *marker])


def test_a_reused_pid_in_front_of_another_bridge_is_never_signalled(probe_runtime):
    """The review's repro: the daemon died hard, its pid went to an unrelated process of ours (the
    user's editor), its port to another live probe-bridge. Pid and port each look right; the
    process is not our bridge, so nothing is signalled."""
    import threading
    from espilon_probe.bridges.server import BridgeServer
    from espilon_probe.demo import _DemoLockMedium
    srv = BridgeServer(_DemoLockMedium(), "127.0.0.1", 0)
    port = srv.bind()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    editor = _bystander("editor")
    try:
        info = os.path.join(launcher._runtime_dir(),
                            f"{launcher._target_key('serial', '/nonexistent/ttyFAKE1')}.json")
        with open(info, "w", encoding="utf-8") as fh:
            json.dump({"port": port, "pid": editor.pid}, fh)
        assert launcher.release_bridge("serial", "/nonexistent/ttyFAKE1", timeout=1) is False
        time.sleep(0.2)
        assert editor.poll() is None, "an unrelated process was signalled"
        assert not os.path.exists(info)
    finally:
        editor.kill()
        editor.wait()
        srv.close()


@needs_pty
def test_a_command_line_this_host_cannot_read_stops_nothing(probe_runtime, monkeypatch):
    from espilon_probe.core.errors import ProbeError
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        b = SerialBackend(path)
        b.open()
        b.close()
        info = glob.glob(str(probe_runtime / "espilon-probe" / "*.json"))[0]
        pid = json.load(open(info, encoding="utf-8"))["pid"]
        with monkeypatch.context() as m:
            m.setattr(launcher, "_process_argv", lambda pid: None)
            with pytest.raises(ProbeError, match="cannot tell whether pid .* nothing was stopped"):
                launcher.release_bridge("serial", path, timeout=1)
        assert launcher._pid_alive(pid) and os.path.exists(info)
    finally:
        os.close(master)


def test_the_command_line_of_a_real_process_is_read_back():
    """Linux /proc, macOS KERN_PROCARGS2, Windows NtQueryInformationProcess: one real process."""
    p = _bystander("probe-marker", "two words", "--announce", "C:\\a b\\c.json")
    try:
        deadline = time.monotonic() + 10
        argv = launcher._process_argv(p.pid)
        while (argv is None or "probe-marker" not in argv) and time.monotonic() < deadline:
            time.sleep(0.05)                             # the child may not have exec'd yet
            argv = launcher._process_argv(p.pid)
        assert argv is not None and argv[-4:] == ["probe-marker", "two words", "--announce",
                                                  "C:\\a b\\c.json"], argv
    finally:
        p.kill()
        p.wait()


def test_the_bridge_is_named_by_module_medium_endpoint_and_announce_file():
    argv = ["/usr/bin/python3", "-m", "espilon_probe.bridges", "--medium", "serial", "--endpoint",
            "/dev/ttyUSB0", "--listen", "127.0.0.1:0", "--baud", "115200", "--announce",
            "/run/user/1000/espilon-probe/k.json", "--idle-timeout", "120.0"]
    ok = ("serial", "/dev/ttyUSB0", "/run/user/1000/espilon-probe/k.json")
    assert launcher._argv_is_bridge(argv, *ok)
    for bad in (("socketcan",) + ok[1:], (ok[0], "/dev/ttyUSB1", ok[2]), ok[:2] + ("/x.json",)):
        assert not launcher._argv_is_bridge(argv, *bad), bad
    assert not launcher._argv_is_bridge(["vim", "--medium", "serial", "--endpoint", "/dev/ttyUSB0",
                                         "--announce", ok[2]], *ok)
    assert not launcher._argv_is_bridge(["python3", "-m", "espilon_probe.bridges"] + argv[3:-4],
                                        *ok)               # no --announce: a hand-run bridge


def test_a_procargs2_buffer_is_parsed_and_a_malformed_one_refused():
    import sys
    argc = (3).to_bytes(4, sys.byteorder)
    good = argc + b"/usr/bin/python3\0\0\0\0python3\0-m\0espilon_probe.bridges\0ENV=1\0"
    assert launcher._parse_procargs2(good) == ["python3", "-m", "espilon_probe.bridges"]
    for bad in (b"", b"\0\0", argc + b"/usr/bin/python3", argc + b"x\0a\0b\0c",
                (0).to_bytes(4, sys.byteorder) + b"x\0", None):
        assert launcher._parse_procargs2(bad) is None, bad
