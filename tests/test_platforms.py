"""What a host cannot do is refused in one line, before anything is spawned or opened.

`core/platforms.py` holds the table: socketcan needs Linux; hci and ftdi are not validated on
Windows; serial and `uart console` need a POSIX tty or Windows (a COM port, the Windows console),
so only a host that is neither is refused them. These tests ask the table what each host gets, then
pretend to be another host (by replacing the two values the table reads, `os.name` and
`sys.platform`, inside `platforms` only) and check that every entry point refuses with that line:
`probe --backend ...`, `probe uart console`, the wizard's console, the launcher itself,
`probe-bridge --medium ...` and `run_console`. The last test runs on the real host and checks the
refusal the host really gets, in a subprocess: on the Windows CI job it is the real thing.
"""

import os
import subprocess
import sys
import types

import pytest

from espilon_probe import cli, wizard
from espilon_probe.backends import serial as launcher
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.core import console, platforms
from espilon_probe.core.errors import ProbeError

from _mock_bridge import serve_stream_mock

LINUX = ("posix", "linux")
MACOS = ("posix", "darwin")
WINDOWS = ("nt", "win32")
NEITHER = ("java", "java1.8")        # neither POSIX nor Windows (Jython's os.name): no tty, no console

UART_CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"],
             "shape": "stream", "meta": {}}


def _pretend(monkeypatch, host):
    os_name, platform = host
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name=os_name))
    monkeypatch.setattr(platforms, "sys", types.SimpleNamespace(platform=platform))


def _no_spawn(monkeypatch):
    """Any attempt to start or find a daemon fails the test: a refusal comes before all of it."""
    def boom(*a, **k):
        raise AssertionError("a daemon was spawned or looked up on a refused host")
    monkeypatch.setattr(launcher, "_spawn_daemon", boom)
    monkeypatch.setattr(launcher, "_connect_existing", boom)


# --- the table ------------------------------------------------------------------------------------

@pytest.mark.parametrize("host, refused", [
    (LINUX, []),
    (MACOS, ["socketcan", "hci"]),
    (WINDOWS, ["socketcan", "hci", "ftdi"]),
    (("posix", "freebsd14"), ["socketcan", "hci"]),
    (NEITHER, ["serial", "socketcan", "hci", "ftdi"]),
])
def test_each_host_refuses_exactly_what_it_lacks(host, refused):
    got = [n for n in cli._BACKENDS if platforms.backend_refusal(n, *host) is not None]
    assert got == refused


def test_virtual_is_never_refused():
    for host in (LINUX, MACOS, WINDOWS, NEITHER):
        assert platforms.backend_refusal("virtual", *host) is None


def test_the_refusals_name_the_facility_and_the_way_out():
    can = platforms.backend_refusal("socketcan", *MACOS)
    assert "needs Linux (SocketCAN" in can and "macOS" in can and "tcp://" in can
    ser = platforms.backend_refusal("serial", *NEITHER)
    assert "POSIX tty or a Windows COM port" in ser and "tcp://" in ser
    hci = platforms.backend_refusal("hci", *WINDOWS)
    assert "not been validated on Windows" in hci and "tcp://" in hci
    con = platforms.console_refusal(*NEITHER)
    assert "Windows console" in con and "uart send" in con and "uart read" in con
    for line in (can, ser, hci, con):
        assert "\n" not in line


@pytest.mark.parametrize("host, refused", [
    (LINUX, []),
    (MACOS, ["socketcan"]),
    (WINDOWS, ["socketcan"]),
    (NEITHER, ["serial", "socketcan"]),
])
def test_bridge_media_refused_per_host(host, refused):
    names = ["serial", "socketcan", "hci", "ftdi-spi", "ftdi"]
    assert [n for n in names if platforms.medium_refusal(n, *host) is not None] == refused


def test_console_refused_only_where_there_is_no_terminal_at_all():
    assert platforms.console_refusal(*LINUX) is None
    assert platforms.console_refusal(*MACOS) is None
    assert platforms.console_refusal(*WINDOWS) is None
    assert platforms.console_refusal(*NEITHER) is not None


# --- the entry points, on a pretended host ----------------------------------------------------------

@pytest.mark.parametrize("host, backend, target", [
    (MACOS, "socketcan", "vcan0"),
    (WINDOWS, "socketcan", "vcan0"),
    (WINDOWS, "hci", "my-lock"),
    (WINDOWS, "ftdi", None),
    (NEITHER, "serial", "x"),
])
def test_cli_refuses_a_backend_the_host_lacks_in_one_line(monkeypatch, capsys, probe_runtime,
                                                          host, backend, target):
    _pretend(monkeypatch, host)
    _no_spawn(monkeypatch)
    argv = ["--backend", backend] + (["--target", target] if target else []) + ["info"]
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert str(ei.value) == "probe: " + platforms.backend_refusal(backend)
    assert ei.value.code != 0 and ei.value.code != 2


def test_make_backend_refuses_too(monkeypatch, probe_runtime):
    """The wizard builds its backend through `_make_backend`: the same refusal holds there."""
    _pretend(monkeypatch, WINDOWS)
    _no_spawn(monkeypatch)
    with pytest.raises(ProbeError, match="backend 'hci' has not been validated on Windows"):
        cli._make_backend("hci", "my-lock")


def test_launcher_refuses_before_touching_any_file(monkeypatch, probe_runtime):
    """Defence in depth for a library caller that skips the CLI: the launcher itself refuses."""
    _pretend(monkeypatch, WINDOWS)
    _no_spawn(monkeypatch)
    with pytest.raises(ProbeError, match="not been validated on Windows"):
        launcher._ensure_bridge("ftdi-spi", "ftdi://ftdi:232h/1", None)
    assert not probe_runtime.exists()


def test_uart_console_refused_before_any_connection(monkeypatch):
    _pretend(monkeypatch, NEITHER)

    def boom(self):
        raise AssertionError("connected although the console cannot run here")
    monkeypatch.setattr(VirtualBackend, "open", boom)
    with pytest.raises(SystemExit) as ei:
        cli.main(["--target", "tcp://127.0.0.1:9", "uart", "console"])
    assert str(ei.value) == "probe: " + platforms.console_refusal()


def test_uart_send_still_runs_where_console_is_refused(monkeypatch, capfd):
    """The way out the refusal names works on the same host: send-then-read over tcp://."""
    _pretend(monkeypatch, NEITHER)
    srv, port, state = serve_stream_mock(UART_CAPS, {"fifo": bytearray(), "writes": []})
    try:
        rc = cli.main(["--target", f"tcp://127.0.0.1:{port}", "uart", "send", "help",
                       "-t", "0.5"])
    finally:
        srv.shutdown()
        srv.server_close()
    assert rc == 0
    assert b"".join(state["writes"]) == b"help\r"
    assert "help" in capfd.readouterr().out


def test_run_console_refuses_without_a_terminal(monkeypatch):
    _pretend(monkeypatch, NEITHER)

    class Channel:
        def __getattr__(self, name):
            raise AssertionError("the channel was touched although the console cannot run here")

    with pytest.raises(ProbeError, match="uart console needs a POSIX terminal or a Windows"):
        console.run_console(Channel())


def test_wizard_console_refused_without_a_terminal(monkeypatch):
    _pretend(monkeypatch, NEITHER)
    said = []

    class Backend:
        def stream_open(self, mode):
            raise AssertionError("the wizard attached a console on a host that cannot run it")

    w = wizard.Wizard.__new__(wizard.Wizard)
    w.stdin = w.stdout = None
    w.baud = None
    w.say = said.append
    w._teach = lambda argv: None
    w._base_argv = lambda choice, target: ["probe"]
    picks = iter(["console", wizard._BACK])
    monkeypatch.setattr(wizard, "choose", lambda *a, **k: next(picks))
    w._stream_actions(Backend(), None, None, "t")
    assert said == ["  " + platforms.console_refusal()]


@pytest.mark.parametrize("host, medium", [(MACOS, "socketcan"), (WINDOWS, "socketcan"),
                                          (NEITHER, "serial")])
def test_bridge_refuses_a_medium_the_host_lacks(monkeypatch, host, medium):
    _pretend(monkeypatch, host)
    with pytest.raises(SystemExit) as ei:
        bridge_cli.main(["--medium", medium, "--endpoint", "x"])
    assert str(ei.value.code) == "probe-bridge: " + platforms.medium_refusal(medium)


# --- the real host ----------------------------------------------------------------------------------

def _real_host():
    if os.name == "nt":
        return WINDOWS
    if sys.platform == "darwin":
        return MACOS
    return (os.name, sys.platform)


def test_the_real_host_refuses_what_the_table_says(tmp_path):
    """On this machine, every refused backend is one `probe:` line and exit 1 from the real
    entry point, and every other one is not refused by the table. On Linux the refused list is
    empty and the pretended-host tests above carry the check; the Windows and macOS CI jobs run
    the subprocesses for real."""
    host = _real_host()
    refused = [n for n in platforms.LAUNCHED_BACKENDS if platforms.backend_refusal(n) is not None]
    expected = {LINUX: [], MACOS: ["socketcan", "hci"], WINDOWS: ["socketcan", "hci", "ftdi"]}
    if host in expected:
        assert refused == expected[host]
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    env = {**os.environ, "PYTHONPATH": src, "ESPILON_PROBE_RUNTIME": str(tmp_path),
           "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    for name in refused:
        r = subprocess.run([sys.executable, "-m", "espilon_probe.cli", "--backend", name,
                            "--target", "x", "info"], capture_output=True, text=True, env=env,
                           timeout=60, stdin=subprocess.DEVNULL)
        assert r.returncode == 1, (name, r.stderr)
        assert r.stderr.strip() == "probe: " + platforms.backend_refusal(name), (name, r.stderr)
        assert "Traceback" not in r.stderr
    assert not os.listdir(tmp_path) or os.listdir(tmp_path) == ["xdg"]


# --- gates the re-review of cd3f90e found missing ----------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="POSIX device paths and symlinks")
def test_a_by_id_symlink_and_its_device_find_the_same_daemon(tmp_path):
    """/dev/serial/by-id/usb-... and /dev/ttyUSB0 are one device: one daemon, not two on a line."""
    device = tmp_path / "ttyUSB0"
    device.write_bytes(b"")
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    (by_id / "usb-FTDI_FT232R_USB_UART-if00-port0").symlink_to(device)
    link = str(by_id / "usb-FTDI_FT232R_USB_UART-if00-port0")
    assert platforms.serial_target(link) == platforms.serial_target(str(device)) == str(device)
    assert launcher._target_key("serial", platforms.serial_target(link)) == \
        launcher._target_key("serial", platforms.serial_target(str(device)))


def test_the_daemon_idle_lifetime_is_shorter_on_windows():
    """On Windows the daemon holds the COM port exclusively: it retires after 30 s, not 120."""
    assert launcher._default_idle_timeout("nt") == 30.0
    assert launcher._default_idle_timeout("posix") == 120.0
    assert launcher._DEFAULT_IDLE_TIMEOUT == launcher._default_idle_timeout(os.name)
