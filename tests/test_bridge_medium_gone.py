"""When the medium dies (an adapter unplugged, a pty hung up), the stream ends and the bridge exits.

The rc5 review (2.1 and 2.3) and the docs review v8 (MINEUR 1): the pump never asked the medium
whether it was still there. A `uart read -t 8` on an adapter unplugged mid-read waited the whole 8
seconds and said `nothing received ... (slow link: add -t 16 ...)`, exit 0; the console showed
nothing until Ctrl-]. And the bridge itself then exited 0 without a word, so the systemd unit
(`Restart=on-failure`) never brought it back once the device returned.

Now the pump ends the stream once `alive()` turns False, after sending what the line had already
given: the client reports the cut (exit 1, wire-protocol.md section 6.3). And probe-bridge exits 1
with one line naming the device, which `Restart=on-failure` restarts. A bridge that retires for
another reason (idle, a lost lock, SIGTERM) keeps exit 0.

The "device" is a pty whose master the test closes: the same EOF/EIO the reader gets from an
unplugged USB adapter. Every bridge uses the suite's own lock directory (tests/conftest.py).
"""

import os
import subprocess
import sys
import threading
import time

import pytest

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core.errors import ConnectionClosed

from _host import needs_posix_signals, needs_pty, tty_attrs_as_set

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
CAPS = {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream", "meta": {}}
CUT = "probe: the connection closed after "


# --- the pump, in process -------------------------------------------------------------------------

class _DyingLine:
    """A stream medium that gave some output and then died (its reader stopped)."""
    shape = "stream"

    def __init__(self):
        self.buf = bytearray()
        self.dead = threading.Event()

    def caps(self):
        return dict(CAPS)

    def apply_config(self, config):
        pass

    def peek(self):
        return bytes(self.buf)

    def consume(self, n):
        del self.buf[:n]

    def write(self, data):
        pass

    def alive(self):
        return not self.dead.is_set()


def test_the_pump_ends_the_stream_when_the_medium_dies_after_sending_what_it_had():
    line = _DyingLine()
    server = BridgeServer(line)
    port = server.bind()
    th = threading.Thread(target=server.serve_forever, kwargs={"liveness": line.alive},
                          daemon=True)
    th.start()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    try:
        ch = b.stream_open("read")

        def die():
            time.sleep(0.3)
            line.buf += b"last words\r\n"           # what the reader got just before it stopped
            line.dead.set()
        threading.Thread(target=die, daemon=True).start()
        t0 = time.monotonic()
        with pytest.raises(ConnectionClosed) as e:
            ch.drain(8.0)
        assert time.monotonic() - t0 < 2.0             # at once, not at the end of the 8 s
        assert e.value.received == b"last words\r\n"
        th.join(3)
        assert not th.is_alive()                       # and the server stops serving
    finally:
        b.close()
        server.close()


class _DiesRightAfterThePeek(_DyingLine):
    """The race the pump's order is for: the reader appends its last bytes and stops between the
    pump's peek and its look at `alive()`."""

    def __init__(self):
        super().__init__()
        self.buf += b"first;"
        self.armed = True

    def peek(self):
        data = bytes(self.buf)
        if data and self.armed:
            self.armed = False
            self.buf += b"last"                         # the reader's last chunk...
            self.dead.set()                             # ...then it stops
        return data


def test_bytes_the_reader_adds_after_the_peek_are_sent_before_the_stream_ends():
    """`alive()` is read before the peek, not after the send (rc6 review, mutant `pumpgonelate`): a
    medium seen alive before a peek gets one more pass, which sends what came during it."""
    line = _DiesRightAfterThePeek()
    server = BridgeServer(line)
    port = server.bind()
    th = threading.Thread(target=server.serve_forever, kwargs={"liveness": line.alive},
                          daemon=True)
    th.start()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    try:
        ch = b.stream_open("read")
        with pytest.raises(ConnectionClosed) as e:
            ch.drain(8.0)
        assert e.value.received == b"first;last"
        th.join(3)
        assert not th.is_alive()
    finally:
        b.close()
        server.close()


# --- probe-bridge on a pty, through the real CLI --------------------------------------------------

def _bridge(path):
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", path, "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC})
    line = proc.stdout.readline().decode()
    assert line.startswith(bridge_cli.READY_PREFIX), line
    return proc, int(line.split()[1])


def _read(port, timeout):
    return subprocess.Popen([sys.executable, "-c",
                             "from espilon_probe.cli import main; raise SystemExit(main())",
                             "--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", timeout],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC})


def _the_bridge_said_its_device_went_away(bridge, path):
    """The bridge exits 1 with exactly one stderr line naming the device."""
    assert bridge.wait(timeout=10) == 1
    err = bridge.stderr.read().decode()
    assert err.count("\n") == 1, err
    assert err.startswith(f"probe-bridge: {path} went away"), err
    assert "Traceback" not in err


class _Pty:
    def __init__(self):
        self.master, self.slave = os.openpty()
        self.path = os.ttyname(self.slave)

    def hang_up(self):
        if self.master is not None:
            os.close(self.master)
            self.master = None

    def close(self):
        self.hang_up()
        os.close(self.slave)


@needs_pty
@needs_posix_signals
def test_a_read_waiting_for_its_first_byte_on_a_line_that_dies_is_a_cut_at_once():
    pty = _Pty()
    bridge = reader = None
    try:
        bridge, port = _bridge(pty.path)
        reader = _read(port, "8")
        time.sleep(1.0)                                 # attached, waiting for the first byte
        t0 = time.monotonic()
        pty.hang_up()
        out, err = reader.communicate(timeout=20)
        took = time.monotonic() - t0
        err = err.decode()
        assert reader.returncode == 1, (reader.returncode, err)
        assert out == b""
        assert err.startswith(CUT) and err.count("\n") == 1, err
        assert "nothing received" not in err and "slow link" not in err, err
        assert took < 3, took
        _the_bridge_said_its_device_went_away(bridge, pty.path)
    finally:
        for p in (reader, bridge):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait()
        pty.close()


@needs_pty
@needs_posix_signals
def test_a_read_under_way_on_a_line_that_dies_prints_what_came_then_the_cut():
    pty = _Pty()
    bridge = reader = None
    stop = threading.Event()

    def talk():
        i = 0
        while not stop.is_set():
            try:
                os.write(pty.master, b"line %d\r\n" % i)
            except (OSError, TypeError):
                return
            i += 1
            time.sleep(0.02)
    import fcntl                        # POSIX only: imported here, the module collects on Windows
    try:
        bridge, port = _bridge(pty.path)
        talker = threading.Thread(target=talk, daemon=True)
        talker.start()
        reader = _read(port, "8")
        flags = fcntl.fcntl(reader.stdout, fcntl.F_GETFL)
        fcntl.fcntl(reader.stdout, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        got = b""
        deadline = time.monotonic() + 10
        while b"line" not in got and time.monotonic() < deadline:
            try:
                got += os.read(reader.stdout.fileno(), 65536)
            except BlockingIOError:
                pass
            time.sleep(0.02)
        fcntl.fcntl(reader.stdout, fcntl.F_SETFL, flags)
        assert b"line" in got
        stop.set()
        talker.join(2)
        pty.hang_up()                                   # the board's last line, then nothing
        out, err = reader.communicate(timeout=20)
        err = err.decode()
        assert reader.returncode == 1, (reader.returncode, err)
        assert (got + out).startswith(b"line 0\r\n")
        assert err.startswith(CUT) and err.count("\n") == 1, err
        _the_bridge_said_its_device_went_away(bridge, pty.path)
    finally:
        stop.set()
        for p in (reader, bridge):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait()
        pty.close()


@needs_pty
@needs_posix_signals
def test_an_idle_service_whose_device_goes_away_exits_1_with_one_line():
    """No client: the systemd case. Exit 1 is what Restart=on-failure acts on."""
    pty = _Pty()
    bridge = None
    try:
        bridge, _ = _bridge(pty.path)
        time.sleep(0.3)
        t0 = time.monotonic()
        pty.hang_up()
        _the_bridge_said_its_device_went_away(bridge, pty.path)
        assert time.monotonic() - t0 < 3
    finally:
        if bridge is not None and bridge.poll() is None:
            bridge.kill()
            bridge.wait()
        pty.close()


@needs_pty
@needs_posix_signals
def test_an_idle_retirement_is_still_exit_0_and_silent():
    pty = _Pty()
    try:
        r = subprocess.run([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                            "--endpoint", pty.path, "--idle-timeout", "0.5"],
                           capture_output=True, env={**os.environ, "PYTHONPATH": SRC}, timeout=20)
    finally:
        pty.close()
    assert r.returncode == 0, r.stderr
    assert r.stderr == b""


@needs_pty
def test_a_console_on_a_line_that_dies_says_connection_closed_and_exits_1():
    """The console, through a real BridgeServer over the serial medium of a pty that hangs up."""
    import termios

    from espilon_probe.bridges.media.serial import SerialMedium
    from espilon_probe.core import console

    dev = _Pty()
    medium = SerialMedium(dev.path)
    medium.open()
    server = BridgeServer(medium)
    port = server.bind()
    th = threading.Thread(target=server.serve_forever, kwargs={"liveness": medium.alive},
                          daemon=True)
    th.start()
    term_master, term_slave = os.openpty()
    r_out, w_out = os.pipe()
    r_err, w_err = os.pipe()
    err = os.fdopen(w_err, "w")
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    code = None
    hung = threading.Timer(0.8, dev.hang_up)
    # A safety net so a regression detaches (code 0, red) instead of hanging the suite: Ctrl-]
    # typed after 6 s. Cancelled and joined before term_master is closed, so it can never write
    # into a recycled fd.
    detach = threading.Timer(6.0, lambda: os.write(term_master, bytes((console.ESCAPE,))))
    detach.start()
    try:
        saved = termios.tcgetattr(term_slave)
        channel = b.stream_open("duplex")
        hung.start()
        t0 = time.monotonic()
        code = console.run_console(channel, stdin_fd=term_slave, stdout_fd=w_out, stderr=err)
        took = time.monotonic() - t0
        assert tty_attrs_as_set(termios.tcgetattr(term_slave)) == tty_attrs_as_set(saved)
    finally:
        for timer in (hung, detach):
            timer.cancel()
            timer.join()
        err.close()
        os.close(w_out)
        said = os.read(r_err, 65536).decode()
        os.close(r_err)
        os.close(r_out)
        b.close()
        server.interrupt()
        th.join(3)
        server.close()
        medium.close()
        dev.close()
        os.close(term_master)
        os.close(term_slave)
    assert code == 1, said
    assert "[probe] connection closed" in said, said
    assert took < 3, took


def test_the_cut_line_names_the_causes_a_reader_meets():
    """The line a cut prints is the user's only hint: it names an unplug and a killed bridge, the
    two causes the strict rule now reports, besides a stop, a takeover and the network."""
    said = str(ConnectionClosed(1.25))
    assert said.startswith("the connection closed after 1.2s, before the read was over: ")
    for cause in ("stopped or killed", "unplugged", "another bridge", "network"):
        assert cause in said, (cause, said)
