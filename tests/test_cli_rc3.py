"""The client fixes of 1.0.0rc3, from the review of the rc2 fix lot and the docs review v5.

Placeholders in client messages as the docs write them (BRIDGE_HOST, PORT), the -t refusal that
named its own bound, a tcp:// target turned into a path under --backend serial, an empty --target
that reached the default device, the typed spelling of a serial target in the launcher's errors,
the console's type-ahead flush wired into `probe uart console`, and the lab hint's local hosts.

Each test was seen red against 1.0.0rc2's client (108b6ff) before its fix.
"""

import os
import types

import pytest

from espilon_probe import cli
from espilon_probe.backends import serial as launcher
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.core import platforms

from _host import needs_pty


def _usage(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    return capsys.readouterr().err.strip()


# --- placeholders a reader can paste: BRIDGE_HOST and PORT, never <host> -----------------------

def test_the_off_host_refusal_writes_the_docs_placeholders():
    msg = platforms.backend_refusal("socketcan", "nt", "win32")
    assert "probe --target tcp://BRIDGE_HOST:PORT ..." in msg, msg
    assert "<" not in msg and ">" not in msg


def test_probe_bridge_help_and_refusal_name_bridge_host(capsys):
    epilog = bridge_cli.build_parser().epilog
    assert "ssh -L 41000:127.0.0.1:41000 BRIDGE_HOST" in epilog and "<host>" not in epilog
    assert bridge_cli.main(["--medium", "serial", "--endpoint", "/dev/null",
                            "--listen", "192.0.2.1:0"]) == 2
    err = capsys.readouterr().err
    assert "(ssh -L 41000:127.0.0.1:41000 BRIDGE_HOST)" in err and "<host>" not in err, err


# --- -t: the value as typed --------------------------------------------------------------------

@pytest.mark.parametrize("typed, shown", [("604800.001", "604800.001"), ("1e10", "1e10"),
                                          ("-0.5", "-0.5"), ("1e400", "1e400")])
def test_a_wait_just_over_the_bound_is_shown_as_typed(capsys, typed, shown):
    err = _usage(["--target", "tcp://127.0.0.1:1", "uart", "read", "-t", typed], capsys)
    assert err == ("probe: -t/--timeout must be a number of seconds from 0 to 604800 "
                   f"(got {shown})"), err


@pytest.mark.parametrize("value", [0.0, -0.0, 604800.0])
def test_the_bounds_themselves_are_accepted(value):
    assert cli._require_timeout(value, "-t") == value


# --- an empty --target is a usage error, on every backend --------------------------------------

@pytest.mark.parametrize("backend", [[], ["--backend", "serial"], ["--backend", "virtual"]])
def test_an_empty_target_is_a_usage_error_not_the_default(capsys, monkeypatch, backend):
    monkeypatch.setenv("ESP_PROBE_TARGET", "tcp://127.0.0.1:1")      # what it used to fall to

    def spawned(*a, **k):
        raise AssertionError("an empty --target reached the launcher")
    monkeypatch.setattr(launcher, "_ensure_bridge", spawned)
    err = _usage([*backend, "--target", "", "info"], capsys)
    assert err.startswith("probe: --target is empty: name the device or the address"), err


# --- a network target under --backend serial ---------------------------------------------------

@pytest.mark.parametrize("verb", [["info"], ["release"]])
def test_a_tcp_target_under_the_serial_backend_is_refused_with_the_fix(capsys, verb, linux_host):
    err = _usage(["--backend", "serial", "--target", "tcp://127.0.0.1:5555", *verb], capsys)
    assert err == ("probe: 'tcp://127.0.0.1:5555' is a network address, not a serial device: "
                   "drop --backend serial (a tcp:// target needs no backend)"), err
    assert os.getcwd() not in err


def test_the_serial_target_rules_hold_on_windows_too():
    with pytest.raises(ValueError, match="is a network address"):
        platforms.serial_target("tcp://h:1", "nt")
    with pytest.raises(ValueError, match="the serial target is empty"):
        platforms.serial_target("", "nt")
    assert platforms.serial_target(None, "posix") == os.path.realpath("/dev/ttyUSB0")


# --- the target as typed in the launcher's messages --------------------------------------------

@needs_pty
def test_a_dangling_serial_link_is_named_as_typed(probe_runtime, tmp_path):
    typed = str(tmp_path / "by-id-usb-board")
    os.symlink("/dev/espilon-probe-test-no-such-tty", typed)
    b = launcher.SerialBackend(typed)
    assert b.endpoint == "/dev/espilon-probe-test-no-such-tty" and b.shown == typed
    with pytest.raises(RuntimeError) as ei:
        b.open()
    msg = str(ei.value)
    assert msg.endswith(f"(the serial bridge for {typed!r} exited, code 1)"), msg


def test_on_windows_a_port_is_named_by_its_one_spelling(monkeypatch):
    """COM names are case-blind spellings of one port: the messages use the canonical one, as the
    Windows validation transcript shows (`released the serial bridge for COM1`)."""
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    b = launcher.SerialBackend("com250")
    assert b.endpoint == "COM250" and b.shown == "COM250"


@needs_pty
def test_release_names_the_target_as_typed(probe_runtime, tmp_path, capsys):
    typed = str(tmp_path / "by-id-usb-board")
    os.symlink("/dev/espilon-probe-test-no-such-tty", typed)
    assert cli.main(["--backend", "serial", "--target", typed, "release"]) == 0
    assert capsys.readouterr().out.strip() == f"no serial bridge running for {typed}"


# --- the key of a socketcan or hci target is its name, wherever probe runs ---------------------

def test_a_non_serial_target_is_keyed_by_its_name_not_by_the_cwd(tmp_path, monkeypatch):
    keys = []
    for where in ("a", "b"):
        (tmp_path / where).mkdir()
        monkeypatch.chdir(tmp_path / where)
        keys.append((launcher._target_key("socketcan", "can0"),
                     launcher._target_key("hci", "AA:BB:CC:DD:EE:FF"),
                     launcher._canonical_endpoint("socketcan", "can0")))
    assert keys[0] == keys[1]
    assert keys[0][2] == "can0"


# --- probe uart console drops the shell's type-ahead, before it connects -----------------------

@needs_pty
def test_uart_console_flushes_the_terminal_before_it_connects(monkeypatch, capsys):
    """drop_type_ahead was tested on its own, never as called: a CLI that stopped calling it
    passed the whole suite."""
    from espilon_probe.backends.virtual import VirtualBackend
    from espilon_probe.core import console
    master, slave = os.openpty()
    order = []
    try:
        monkeypatch.setattr(cli.sys, "stdin", types.SimpleNamespace(fileno=lambda: slave,
                                                                   isatty=lambda: True))
        monkeypatch.setattr(console, "drop_type_ahead", lambda fd: order.append(("flush", fd)))

        def refused(self):
            order.append(("open", None))
            raise ConnectionRefusedError(111, "Connection refused")
        monkeypatch.setattr(VirtualBackend, "open", refused)
        with pytest.raises(SystemExit):
            cli.main(["--target", "tcp://127.0.0.1:1", "uart", "console"])
    finally:
        os.close(master)
        os.close(slave)
    assert order == [("flush", slave), ("open", None)], order


# --- the lab hint: a local name is not a lab ---------------------------------------------------

@pytest.mark.parametrize("target, remote", [
    ("tcp://127.0.0.1:1", False), ("tcp://localhost:1", False), ("tcp://LOCALHOST:1", False),
    ("tcp://board.localhost:1", False), ("tcp://[::1]:1", False), ("tcp://espilon.net:1", True),
    ("tcp://192.0.2.7:1", True)])
def test_the_lab_hint_is_for_remote_hosts_only(target, remote):
    from espilon_probe.backends.virtual import VirtualBackend
    assert cli._remote_tcp_target(VirtualBackend(target)) is remote


# --- the vcan conformance side leaves no temporary directory -----------------------------------

def test_the_vcan_side_removes_its_runtime_dir_and_restores_the_environment(monkeypatch):
    from conformance import vcan_adapter

    class Proc:
        def __init__(self, cmd, **kw):
            import io
            ready = (vcan_adapter._BRIDGE_READY_PREFIX if "espilon_probe.bridges" in cmd
                     else vcan_adapter.uds_responder.READY_PREFIX)
            self.stdout, self.stderr = io.StringIO(ready + " 1\n"), io.StringIO("")

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(vcan_adapter.subprocess, "Popen", Proc)
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", "/before")
    monkeypatch.delenv("ESPILON_PROBE_BRIDGE_IDLE", raising=False)
    side = vcan_adapter.VcanRealSide("vcan0")
    side.start()
    made = side._runtime
    assert os.path.isdir(made) and os.environ["ESPILON_PROBE_RUNTIME"] == made
    side.stop()
    assert not os.path.exists(made)
    assert os.environ["ESPILON_PROBE_RUNTIME"] == "/before"
    assert "ESPILON_PROBE_BRIDGE_IDLE" not in os.environ
