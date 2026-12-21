"""A character the output encoding cannot carry is escaped, never a crash.

On Windows, a redirected or piped stdout is encoded in the ANSI code page (cp1252 and the like),
not UTF-8: a BLE name with an arrow in it, or the U+FFFD that `uart read` puts in place of a byte
that is not UTF-8, used to raise UnicodeEncodeError and end the run with `probe: internal error`.
The CLI entry points now write such a character as a backslash escape (`\\u2192`), which keeps every
other character as it was. PYTHONIOENCODING=ascii makes the same narrow encoding on any host.
"""

import errno
import os
import subprocess
import sys

import pytest

from espilon_probe.core import wire

from _mock_bridge import serve_mock, serve_stream_mock

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
BLE_CAPS = {"protocol": "ble", "channels": [], "verbs": ["scan"], "meta": {}}
UART_CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"],
             "shape": "stream", "meta": {}}


def _probe(port, *argv, module="espilon_probe.cli"):
    env = {**os.environ, "PYTHONPATH": SRC, "PYTHONIOENCODING": "ascii",
           "ESP_PROBE": f"tcp://127.0.0.1:{port}"}
    return subprocess.run([sys.executable, "-m", module, *argv], capture_output=True,
                          env=env, timeout=60, stdin=subprocess.DEVNULL)


@pytest.fixture
def ble_target():
    def respond(msg):
        if msg.get("t") == wire.SCAN:
            return {"t": wire.SCAN_RESULT,
                    "items": [{"name": "Caf\u00e9 \u2192 lock", "addr": "AA:BB", "rssi": -40}]}
        return wire.error("unhandled")
    srv, port = serve_mock(BLE_CAPS, respond)
    yield port
    srv.shutdown()
    srv.server_close()


def test_a_name_the_encoding_cannot_carry_is_escaped(ble_target):
    r = _probe(ble_target, "scan")
    assert r.returncode == 0, r.stderr
    assert b"Caf\\xe9 \\u2192 lock" in r.stdout
    assert b"internal error" not in r.stderr


def test_uart_read_writes_the_device_bytes_as_they_came(tmp_path):
    """A byte that is not UTF-8 goes out as itself: a capture is the device's bytes, never an
    escape (`\\ufffd` text in a file) or a replacement character, even on a narrow stdout."""
    srv, port, _ = serve_stream_mock(UART_CAPS, {"fifo": bytearray(b"ok \xff \xc3\xa9\r\n"),
                                                 "writes": []})
    try:
        r = _probe(port, "uart", "read", "-t", "0.5")
    finally:
        srv.shutdown()
        srv.server_close()
    assert r.returncode == 0, r.stderr
    assert r.stdout == b"ok \xff \xc3\xa9\r\n"


def test_wirecheck_reports_a_name_it_cannot_encode():
    """wirecheck prints the protocol name the server announced; one it cannot encode used to end
    the check in a traceback after every verdict was reached."""
    caps = {"protocol": "bl\u00e9", "channels": [], "verbs": ["scan"], "meta": {}}
    srv, port = serve_mock(caps, lambda msg: {"t": wire.SCAN_RESULT, "items": []})
    try:
        r = _probe(port, f"tcp://127.0.0.1:{port}", module="espilon_probe.bridges.wirecheck")
    finally:
        srv.shutdown()
        srv.server_close()
    assert b"Traceback" not in r.stderr, r.stderr
    assert b"bl\\xe9" in r.stdout
    assert r.returncode in (0, 1), (r.returncode, r.stderr)


def test_uart_read_writes_line_ends_as_the_device_sent_them(monkeypatch):
    """`uart read` is the device's bytes as text. On Windows a text stdout turns every "\\n" into
    "\\r\\n", so a device's CRLF came out as CR CR LF in a capture. A stdout built with
    newline="\\r\\n" does the same translation on any host."""
    import io

    from espilon_probe import cli

    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="utf-8", newline="\r\n")
    monkeypatch.setattr(sys, "stdout", out)
    device = b"boot\r\nready\n> "
    srv, port, _ = serve_stream_mock(UART_CAPS, {"fifo": bytearray(device), "writes": []})
    try:
        rc = cli.main(["--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", "0.5"])
    finally:
        srv.shutdown()
        srv.server_close()
    out.flush()
    assert rc == 0
    assert raw.getvalue() == device


class _GoneStdout:
    """A stdout whose pipe reader left, as Windows reports it: OSError EINVAL on write/flush."""

    def write(self, s):
        raise OSError(errno.EINVAL, "Invalid argument")

    def flush(self):
        raise OSError(errno.EINVAL, "Invalid argument")

    def fileno(self):
        raise ValueError("no fd")


def test_a_closed_stdout_on_windows_is_silent_too(monkeypatch, capsys):
    """Windows reports a write to a pipe whose reader left as OSError EINVAL, not BrokenPipeError:
    `probe --help | more` quitting early must still end quietly with status 1."""
    from espilon_probe import cli
    monkeypatch.setattr(cli, "_on_windows", lambda: True)
    gone = _GoneStdout()
    try:
        monkeypatch.setattr(sys, "stdout", gone)
        with pytest.raises(SystemExit) as ei:
            cli.main(["--help"])
        assert sys.stdout is gone                       # the guard is taken off after the run
    finally:
        monkeypatch.undo()
    assert ei.value.code == 1
    assert capsys.readouterr().err == ""


def test_another_stdout_error_on_windows_is_not_a_closed_pipe(monkeypatch):
    """Only EINVAL is the closed pipe; a stdout that fails otherwise (a full disk, EACCES) is
    reported, never swallowed as a quiet exit 1."""
    from espilon_probe import cli

    class Full(_GoneStdout):
        def write(self, s):
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self):
            raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(cli, "_on_windows", lambda: True)
    try:
        monkeypatch.setattr(sys, "stdout", Full())
        with pytest.raises((SystemExit, OSError)) as ei:
            cli.main(["--help"])
    finally:
        monkeypatch.undo()
    assert getattr(ei.value, "code", None) != 1
    assert "No space left" in str(getattr(ei.value, "code", ei.value))


def test_an_einval_that_is_not_stdout_surfaces(monkeypatch, capsys):
    """The guard decides where stdout is written, not by the error's type: an EINVAL from inside a
    verb (a pcap on a share that went away) is reported, on Windows too."""
    from espilon_probe import cli

    class B:
        def open(self):
            pass

        def close(self):
            pass

        def capabilities(self):
            return type("C", (), {"protocol": "uart"})()

    def boom(args, backend):
        raise OSError(errno.EINVAL, "Invalid argument")
    monkeypatch.setattr(cli, "_dispatch", boom)
    monkeypatch.setattr(cli, "_make_backend", lambda *a, **k: B())
    monkeypatch.setattr(cli, "_on_windows", lambda: True)
    try:
        with pytest.raises(SystemExit) as ei:
            cli.main(["info"])
    finally:
        monkeypatch.undo()
    assert ei.value.code == "probe: [Errno 22] Invalid argument"


def test_posix_never_reads_einval_as_a_closed_stdout(monkeypatch):
    """Off Windows an EINVAL from a stdout write is an error like any other, never a quiet exit."""
    from espilon_probe import cli

    class B:
        def open(self):
            pass

        def close(self):
            pass

        def capabilities(self):
            return type("C", (), {"protocol": "uart"})()

    def prints(args, backend):
        print("hello")
        return 0
    monkeypatch.setattr(cli, "_dispatch", prints)
    monkeypatch.setattr(cli, "_make_backend", lambda *a, **k: B())
    monkeypatch.setattr(cli, "_on_windows", lambda: False)
    gone = _GoneStdout()
    try:
        monkeypatch.setattr(sys, "stdout", gone)
        with pytest.raises(SystemExit) as ei:
            cli.main(["info"])
    finally:
        monkeypatch.undo()
    assert ei.value.code != 1 and "Invalid argument" in str(ei.value.code)
    assert cli._stdout_gone(BrokenPipeError())


def test_one_socket_wait_never_exceeds_what_windows_accepts():
    """Windows refuses settimeout past INT_MAX milliseconds (OverflowError); a hostile or huge
    window must not reach it whole."""
    from espilon_probe.backends import virtual
    assert virtual._socket_wait(1e9) == virtual._MAX_SOCKET_WAIT
    assert virtual._socket_wait(2.5) == 2.5
    assert virtual._MAX_SOCKET_WAIT * 1000 < 2**31 - 1

    class Sock:
        def settimeout(self, t):
            self.t = t
    sock = Sock()
    b = virtual.VirtualBackend("tcp://127.0.0.1:9")
    import time
    b._deadline_reader(time.monotonic() + 1e9, sock=sock)()
    assert sock.t == virtual._MAX_SOCKET_WAIT
