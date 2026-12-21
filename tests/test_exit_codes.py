"""Exit-code contract and the backend registry.

  0  success;
  1  the operation failed (target unreachable or refusing, timeout, unreadable file);
  2  usage error (argparse, unknown backend, an option that does not apply here).

Always one `probe: ...` line on stderr, never a traceback; PROBE_DEBUG=1 lets the traceback
through for support. `--backend` offers only the backends that ship; a planned one is an unknown
backend (exit 2), and an experimental one says so on stderr when it opens and in `probe info`.
"""

import os
import subprocess
import sys

import pytest

from espilon_probe import cli
from espilon_probe.backends.virtual import VirtualBackend

from _mock_bridge import GATT_CAPS, gatt_respond, serve_mock

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_UNSHIPPED = ("killerbee", "sdr", "openocd")


def _rc(fn):
    try:
        return fn() or 0
    except SystemExit as e:
        if e.code is None:
            return 0
        return e.code if isinstance(e.code, int) else 1


def _probe(*argv, env=None):
    """Run the real console entry point in a subprocess: the exit status is the one a shell sees."""
    e = dict(os.environ)
    e["PYTHONPATH"] = _SRC
    e.pop("PROBE_DEBUG", None)
    e.update(env or {})
    return subprocess.run([sys.executable, "-c", "import sys; from espilon_probe.cli import main; "
                           "sys.exit(main())", *argv], capture_output=True, text=True, env=e,
                          timeout=60)


# --- backend registry ---------------------------------------------------------------------------

def test_help_offers_only_shipped_backends():
    text = cli.build_parser().format_help()
    for name in _UNSHIPPED:
        assert name not in text
    for name in ("virtual", "serial", "socketcan", "hci", "ftdi"):
        assert name in text


@pytest.mark.parametrize("name", _UNSHIPPED + ("nosuch",))
def test_unknown_backend_flag_is_a_usage_error(name, capsys):
    assert _rc(lambda: cli.main(["--backend", name, "info"])) == 2
    assert capsys.readouterr().err.strip() == (
        f"probe: unknown backend '{name}' (available: virtual, serial, socketcan, hci, ftdi)")


def test_unknown_backend_from_the_environment_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setenv("ESP_PROBE_BACKEND", "openocd")
    assert _rc(lambda: cli.main(["info"])) == 2
    assert "unknown backend 'openocd'" in capsys.readouterr().err


def test_use_refuses_an_unshipped_backend():
    assert _rc(lambda: cli.main(["use", "killerbee"])) == 2


@pytest.mark.usefixtures("linux_host")
def test_experimental_backend_says_so(monkeypatch, capsys):
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))

    class FakeFtdi(VirtualBackend):
        _transport_label = "ftdi"

    factory, status = cli._BACKENDS["ftdi"]
    assert status == "experimental"
    monkeypatch.setitem(cli._BACKENDS, "ftdi",
                        (lambda target, baud, verb: FakeFtdi(f"tcp://127.0.0.1:{port}"), status))
    try:
        assert _rc(lambda: cli.main(["--backend", "ftdi", "info"])) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    cap = capsys.readouterr()
    assert ("probe: backend 'ftdi' is experimental, see "
            "https://probe.espilon.net/hardware/ftdi/") in cap.err
    assert cap.out.startswith("backend: ftdi (experimental)")


def test_stable_backend_prints_no_experimental_notice(monkeypatch, capsys):
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        assert _rc(lambda: cli.main(["info"])) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    cap = capsys.readouterr()
    assert "experimental" not in cap.err + cap.out


# --- exit codes through a real process ----------------------------------------------------------

def test_rc0_version():
    r = _probe("--version")
    assert r.returncode == 0 and r.stdout.startswith("espilon-probe ")


def test_rc2_argparse_error():
    r = _probe("sniff")                       # -w is required
    assert r.returncode == 2


def test_rc2_unknown_backend_one_line_no_traceback():
    r = _probe("--backend", "openocd", "info")
    assert r.returncode == 2
    assert r.stderr.strip().splitlines() == [
        "probe: unknown backend 'openocd' (available: virtual, serial, socketcan, hci, ftdi)"]


def test_rc1_unreachable_target():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                 # nothing listens there now
    r = _probe("info", env={"ESP_PROBE": f"tcp://127.0.0.1:{port}"})
    assert r.returncode == 1
    assert r.stderr.startswith("probe: ")
    assert "Traceback" not in r.stderr


def test_rc1_operation_refused_by_target(monkeypatch, capsys):
    srv, port = serve_mock(GATT_CAPS, lambda msg: {"t": "error", "msg": "no such handle"})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        assert _rc(lambda: cli.main(["gatt", "read", "0x0011"])) == 1
    finally:
        srv.shutdown()
        srv.server_close()


# --- no traceback, unless asked -----------------------------------------------------------------

class _Boom(Exception):
    pass


def _explode(*a, **k):
    raise _Boom("unexpected internal state")


def test_an_unexpected_exception_is_one_line_and_rc1(monkeypatch, capsys):
    monkeypatch.delenv("PROBE_DEBUG", raising=False)
    monkeypatch.setattr(cli, "_dispatch", _explode)
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        with pytest.raises(SystemExit) as ei:
            cli.main(["info"])
    finally:
        srv.shutdown()
        srv.server_close()
    assert str(ei.value) == "probe: internal error: unexpected internal state (set PROBE_DEBUG=1 " \
                            "for the traceback)"


def test_probe_debug_lets_the_traceback_through(monkeypatch):
    monkeypatch.setenv("PROBE_DEBUG", "1")
    monkeypatch.setattr(cli, "_dispatch", _explode)
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        with pytest.raises(_Boom):
            cli.main(["info"])
    finally:
        srv.shutdown()
        srv.server_close()
