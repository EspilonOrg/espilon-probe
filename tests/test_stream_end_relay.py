"""A bridge that goes away during a read is a cut, exit 1, whatever stands between it and a client.

The rc5 review (2.3, MAJOR): rc5 told a cut from the end of a stream by a TCP reset, and resets do
not cross `ssh -L`, socat or any L4 relay, which end the near side in order whatever the far side
did; a SIGKILLed bridge sends no reset either. So through the documented remote path a stopped
bridge, a killed one or a dropped tunnel ended `probe uart read` with exit 0 and silently
truncated output. The rule is back to the strict one (wire-protocol.md section 6.3): any end of
the stream the client did not make, before its read is over, is a cut, so an orderly close is
enough and every row of the review's table exits 1.

Each case runs the real CLI against a real probe-bridge on a pty whose "board" keeps talking, so
the read has its first byte before the bridge or the relay goes; directly and through
tests/_relay.py (an ssh -L-like forwarder in this process). Every bridge here uses the suite's
own lock directory (tests/conftest.py).
"""

import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from espilon_probe.bridges import cli as bridge_cli

from _host import needs_posix_signals, needs_pty
from _relay import Relay

pytestmark = [needs_pty, needs_posix_signals]

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
CUT = "probe: the connection closed after "


def _sigint_default():
    signal.signal(signal.SIGINT, signal.SIG_DFL)      # a run started in the background ignores it


@pytest.fixture
def board():
    """A pty whose device end prints a numbered line every 20 ms until the test ends."""
    master, slave = os.openpty()
    stop = threading.Event()

    def talk():
        i = 0
        while not stop.is_set():
            try:
                os.write(master, b"line %d\r\n" % i)
            except OSError:
                return
            i += 1
            time.sleep(0.02)
    t = threading.Thread(target=talk, daemon=True)
    t.start()
    yield os.ttyname(slave), master
    stop.set()
    t.join(2)
    os.close(master)
    os.close(slave)


def _bridge(path):
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", path, "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC}, preexec_fn=_sigint_default)
    line = proc.stdout.readline().decode()
    assert line.startswith(bridge_cli.READY_PREFIX), line
    return proc, int(line.split()[1])


def _reader(port, timeout="8"):
    """`probe uart read -t 8` in a child, its stdout non-blocking until the first bytes are seen."""
    import fcntl                        # POSIX only: imported here, the module collects on Windows
    proc = subprocess.Popen([sys.executable, "-c",
                             "from espilon_probe.cli import main; raise SystemExit(main())",
                             "--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", timeout],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC})
    flags = fcntl.fcntl(proc.stdout, fcntl.F_GETFL)
    fcntl.fcntl(proc.stdout, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    got = b""
    deadline = time.monotonic() + 10
    while b"line" not in got and time.monotonic() < deadline:
        try:
            got += os.read(proc.stdout.fileno(), 65536)
        except BlockingIOError:
            pass
        time.sleep(0.02)
    fcntl.fcntl(proc.stdout, fcntl.F_SETFL, flags)
    assert b"line" in got, "the read never got its first byte"
    return proc, got


def _finish(reader, got, since):
    out, err = reader.communicate(timeout=20)
    return reader.returncode, got + out, err.decode(), time.monotonic() - since


def _stop(*procs):
    for p in procs:
        if p is not None:
            if p.poll() is None:
                p.kill()
            p.communicate()


@pytest.mark.parametrize("via", ["direct", "relay"])
@pytest.mark.parametrize("how", ["sigterm", "sigint", "sigkill"])
def test_a_bridge_that_goes_away_after_the_first_byte_is_a_cut(board, how, via):
    path, _ = board
    bridge, port = _bridge(path)
    relay = Relay(port) if via == "relay" else None
    reader = None
    try:
        reader, got = _reader(relay.port if relay else port)
        time.sleep(0.2)                                 # well into the read
        t0 = time.monotonic()
        bridge.send_signal({"sigterm": signal.SIGTERM, "sigint": signal.SIGINT,
                            "sigkill": signal.SIGKILL}[how])
        rc, out, err, took = _finish(reader, got, t0)
    finally:
        _stop(reader, bridge)
        if relay is not None:
            relay.drop()
    assert rc == 1, (how, via, rc, err)
    assert out.startswith(b"line "), out[:80]            # what came is printed
    assert err.startswith(CUT) and err.count("\n") == 1, err
    assert "nothing received" not in err, err
    assert took < 3, took                                # at once, not at the end of -t 8


def test_the_relay_itself_dropping_after_the_first_byte_is_a_cut(board):
    """The ssh -L tunnel goes away (ssh killed, the path gone) while the bridge stays up."""
    path, _ = board
    bridge, port = _bridge(path)
    relay = Relay(port)
    reader = None
    try:
        reader, got = _reader(relay.port)
        time.sleep(0.2)
        t0 = time.monotonic()
        relay.drop()
        rc, out, err, took = _finish(reader, got, t0)
        assert bridge.poll() is None                    # the bridge only lost its client
    finally:
        _stop(reader, bridge)
        relay.drop()
    assert rc == 1, (rc, err)
    assert out.startswith(b"line ")
    assert err.startswith(CUT) and err.count("\n") == 1, err
    assert took < 3, took


def test_the_relay_carries_a_read_nobody_cuts_unchanged(board):
    """The control: through the same relay, a read that nothing cuts ends on its own, exit 0."""
    path, _ = board
    bridge, port = _bridge(path)
    relay = Relay(port)
    try:
        r = subprocess.run([sys.executable, "-c",
                            "from espilon_probe.cli import main; raise SystemExit(main())",
                            "--target", f"tcp://127.0.0.1:{relay.port}", "uart", "read", "-t", "1"],
                           capture_output=True, env={**os.environ, "PYTHONPATH": SRC}, timeout=20)
    finally:
        relay.drop()
        _stop(bridge)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith(b"line "), r.stdout[:80]
    assert r.stderr == b"", r.stderr
