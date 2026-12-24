"""How a stream ends, as wire-protocol.md section 6.3 says, through the real CLI.

The docs review v6 (MINEUR 2): a `uart read -t 6` running when another bridge took the device, or
when the bridge or the network went away, ended after about a second with `nothing received
within 6.0s` and exit status 0, a silence of the board that never happened, and a success for a
script. rc4 made every end of the stream during a read an error; the rc4 review (2.4) found that
against the specification, which lets a server close a stream ("until either side closes"): a
replay target or a one-shot service that sends what it has and closes made `uart read` exit 1.

rc5 then made an orderly close after the first byte the end of the read and asked a server to
reset a stream it did not finish; the rc5 review (2.3) measured that rule silent through `ssh -L`,
socat or any relay (a reset reaches the client as an orderly close) and for a SIGKILLed bridge.

The rule now (wire-protocol.md section 6.3): only the client ends a stream. Any end it did not
make, orderly or a reset, before its read is over, is the connection cut: what came, then
`probe: the connection closed after N.Ns ...`, exit 1. A server that ends streams in order on
purpose (a replay target, a one-shot service) says so in its welcome, `capabilities.stream_end:
"close"`; for that server alone an orderly close after the read's first byte ends the read, exit
0. Absent, or any other value, the rule is strict. The relay cases are in
tests/test_stream_end_relay.py.

Every bridge here runs on a pty, with the suite's own lock directory (tests/conftest.py).
"""

import os
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time

import pytest

from espilon_probe import cli
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.core import wire

from _host import needs_posix_signals, needs_pty

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
CAPS = {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream", "meta": {}}


# What each client socket of this process has pulled into user space, for a bridge that resets
# only once its client has read everything it sent: {client (host, port): [bytes read, bytes to
# wait for or None, Event]}. Fed by the recv/recv_into of every socket of the process (the client
# runs in process), see _count_client_reads.
_READS: dict = {}
_READS_LOCK = threading.Lock()


def _note_read(sock, n):
    try:
        key = sock.getsockname()
    except OSError:
        return
    with _READS_LOCK:
        entry = _READS.get(key)
        if entry is not None:
            entry[0] += n
            if entry[1] is not None and entry[0] >= entry[1]:
                entry[2].set()


@pytest.fixture(autouse=True)
def _count_client_reads(monkeypatch):
    real_recv, real_recv_into = socket.socket.recv, socket.socket.recv_into

    def recv(self, *a, **kw):
        data = real_recv(self, *a, **kw)
        _note_read(self, len(data))
        return data

    def recv_into(self, *a, **kw):
        n = real_recv_into(self, *a, **kw)
        _note_read(self, n)
        return n
    monkeypatch.setattr(socket.socket, "recv", recv)
    monkeypatch.setattr(socket.socket, "recv_into", recv_into)
    yield
    with _READS_LOCK:
        _READS.clear()


class _Counted:
    """A writer that counts what goes through it."""

    def __init__(self, f):
        self.f, self.n = f, 0

    def write(self, b):
        self.n += len(b)
        return self.f.write(b)

    def flush(self):
        self.f.flush()


# `after` for a reset that comes once the client has read every byte sent before it.
ONCE_READ = "once read"


def _closing_bridge(payload: bytes, after, reset: bool = False, caps: dict = CAPS,
                    command: bytes = b""):
    """A stream bridge that welcomes with `caps`, sends `payload` once attached (with `command`,
    once it has read that line from the client, as a board answers it: a socket closed with
    bytes it has not read is reset, not ended in order, on Windows and Linux alike), waits, then
    ends the stream: in order (FIN), or with a reset (RST: SO_LINGER 0 and a close that sends
    nothing first). It waits `after` seconds, or with `after=ONCE_READ` until the client has pulled into
    user space every byte the bridge sent (a reset discards what the receiver has not read yet,
    and these tests are about the bytes the client did receive); `srv.read_seen` then says whether
    that happened within 10 s, and the reset comes anyway."""
    class Srv(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
        read_seen = None

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            out = _Counted(self.wfile)
            seen = None
            if after == ONCE_READ:
                seen = [0, None, threading.Event()]
                with _READS_LOCK:
                    _READS[self.client_address] = seen
            if not wire.decode(self.rfile):
                return
            wire.send(out, wire.welcome(caps))
            msg = wire.decode(self.rfile)
            if not msg or msg.get("t") != wire.STREAM_ATTACH:
                return
            wire.send(out, wire.stream_ready())
            # Sent at once (no Nagle wait for the ACK of stream_ready): a reset discards what is
            # still in the send queue, and the test is about bytes the client did receive.
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            heard, deadline = b"", time.monotonic() + 10
            while command and not heard.endswith(command) and time.monotonic() < deadline:
                more = self.rfile.read1(4096)
                if not more:
                    return
                heard += more
            if payload:
                self.connection.sendall(payload)
            if seen is not None:
                with _READS_LOCK:
                    seen[1] = out.n + len(payload)
                    if seen[0] >= seen[1]:
                        seen[2].set()
                srv.read_seen = seen[2].wait(10)
            else:
                time.sleep(after)
            if reset:
                _reset_now(self.connection, self.wfile)
    srv = Srv(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _reset_now(sock, wfile):
    """Close `sock` with a reset and nothing before it: socketserver would shut it down for writing
    (an orderly end) before closing it, so the fd is closed here, the socket object detached."""
    wfile.flush()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                    struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
    socket.socket(fileno=sock.detach()).close()


def _run(argv, capsysbinary):
    """`probe ARGV` in process: (exit status, stdout bytes, stderr text), the way the console
    script exits (a SystemExit with a message is printed to stderr, status 1)."""
    try:
        rc = cli.main(argv)
        said = ""
    except SystemExit as e:
        rc, said = (1, f"{e.code}\n") if isinstance(e.code, str) else (e.code, "")
    out, err = capsysbinary.readouterr()
    return rc, out, err.decode() + said


# A first byte is awaited up to -t; after it, the read is over once the line is quiet for 0.1 s. So
# each bridge ends the stream 0.3 s in with nothing sent, or soon after a first part: at once for an
# orderly close, and for a reset once the client has read the part (ONCE_READ). A reset discards
# what the receiver has not read yet (Windows drops it at once: the rc7 Windows run printed nothing
# once in 2283 tests), and these tests are about the bytes the client did receive. 1.0.0rc7 waited
# a fixed 0.05 s instead, which a stall of the test process longer than that would have beaten;
# the reset now follows the client's read by however long the bridge's thread takes to wake,
# under the 0.1 s idle gap that ends the read.
RESET_AFTER = ONCE_READ


@pytest.mark.parametrize("payload, after, reset", [
    (b"", 0.3, False),                  # an orderly close before the first byte
    (b"", 0.3, True),                   # a reset before the first byte
    (b"boot> partial", RESET_AFTER, True),     # a reset after a first part
    (b"boot> partial", 0.0, False),     # an orderly close after a first part: still a cut
])
def test_uart_read_says_the_connection_closed_not_nothing_received(capsysbinary, payload, after,
                                                                   reset):
    srv, port = _closing_bridge(payload, after, reset)
    try:
        t0 = time.monotonic()
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", "6"],
                            capsysbinary)
        took = time.monotonic() - t0
    finally:
        srv.shutdown()
        srv.server_close()
    assert srv.read_seen is (True if after == ONCE_READ else None), \
        "the bridge reset on its timeout, the client never read"
    assert rc == 1, (rc, err)
    assert out == payload                               # what came before the close is printed
    assert "sent nothing" not in err, err
    assert err.startswith("probe: the connection closed after 0."), err
    assert err.count("\n") == 1, err                       # one line
    assert "before the read was over: the bridge or the target went away" in err, err
    assert took < 3, took                               # not the 6 s the user asked for


CLOSES = {**CAPS, "stream_end": "close"}


def test_an_orderly_close_after_the_first_byte_ends_the_read_on_a_server_that_says_so(
        capsysbinary):
    """A server that sends what it has and closes, and says in its welcome that it does: the read
    is over, with everything it sent, exit 0, and nothing on stderr."""
    srv, port = _closing_bridge(b"replayed: 3 frames\n", 0.0, caps=CLOSES)
    try:
        t0 = time.monotonic()
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", "6"],
                            capsysbinary)
        took = time.monotonic() - t0
    finally:
        srv.shutdown()
        srv.server_close()
    assert (rc, out, err) == (0, b"replayed: 3 frames\n", ""), (rc, out, err)
    assert took < 3, took


def test_uart_send_prints_the_answer_so_far_then_says_the_connection_closed(capsysbinary):
    srv, port = _closing_bridge(b"half an ans", RESET_AFTER, reset=True, command=b"status\r")
    try:
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "send", "status",
                             "--expect", "answer", "-t", "6"], capsysbinary)
    finally:
        srv.shutdown()
        srv.server_close()
    assert srv.read_seen is True, "the bridge reset on its timeout, the client never read"
    assert rc == 1, (rc, err)
    assert out == b"half an ans"
    assert "sent no reply" not in err and "not found in the response" not in err, err
    assert err.startswith("probe: the connection closed after "), err


@pytest.mark.parametrize("value", [None, "client", "Close", "close ", True, 1, ["close"],
                                   {"close": True}])
def test_a_server_that_does_not_say_close_exactly_is_held_to_the_strict_rule(capsysbinary, value):
    """Absent, or anything but the string "close": an orderly close after the first byte is a cut.
    A value the client cannot read authoritatively never loosens the rule."""
    caps = dict(CAPS) if value is None else {**CAPS, "stream_end": value}
    srv, port = _closing_bridge(b"replayed: 3 frames\n", 0.0, caps=caps)
    try:
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", "6"],
                            capsysbinary)
    finally:
        srv.shutdown()
        srv.server_close()
    assert rc == 1, (value, rc, err)
    assert out == b"replayed: 3 frames\n"
    assert err.startswith("probe: the connection closed after "), err


@pytest.mark.parametrize("payload, after, reset", [
    (b"", 0.3, False),                  # an orderly close before the first byte
    (b"boot> partial", RESET_AFTER, True),     # a reset after a first part
])
def test_a_server_that_says_close_still_cuts_before_the_first_byte_or_by_a_reset(
        capsysbinary, payload, after, reset):
    srv, port = _closing_bridge(payload, after, reset, caps=CLOSES)
    try:
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", "6"],
                            capsysbinary)
    finally:
        srv.shutdown()
        srv.server_close()
    assert srv.read_seen is (True if after == ONCE_READ else None), \
        "the bridge reset on its timeout, the client never read"
    assert rc == 1, (rc, err)
    assert out == payload
    assert err.startswith("probe: the connection closed after "), err


def test_uart_send_to_a_strict_server_that_answers_and_closes_prints_the_answer_then_the_cut(
        capsysbinary):
    srv, port = _closing_bridge(b"ok: led on\r\n", 0.0, command=b"led on\r")
    try:
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "send", "led on",
                             "--expect", "ok", "-t", "6"], capsysbinary)
    finally:
        srv.shutdown()
        srv.server_close()
    assert rc == 1, (rc, out, err)
    assert out == b"ok: led on\r\n"
    assert err.startswith("probe: the connection closed after "), err


def test_uart_send_to_a_server_that_answers_and_closes_is_judged_on_the_answer(capsysbinary):
    srv, port = _closing_bridge(b"ok: led on\r\n", 0.0, caps=CLOSES, command=b"led on\r")
    try:
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "send", "led on",
                             "--expect", "ok", "-t", "6"], capsysbinary)
    finally:
        srv.shutdown()
        srv.server_close()
    assert (rc, out, err) == (0, b"ok: led on\r\n", ""), (rc, out, err)


def test_a_quiet_line_is_still_nothing_received_and_exit_0(capsysbinary):
    """The other side of the line: a bridge that keeps the connection open and says nothing."""
    srv, port = _closing_bridge(b"", 5.0)
    try:
        rc, out, err = _run(["--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t", "0.3"],
                            capsysbinary)
    finally:
        srv.shutdown()
        srv.server_close()
    assert rc == 0 and out == b"", (rc, out, err)
    assert err.startswith("probe: the device sent nothing within 0.3s"), err


@needs_pty
@needs_posix_signals
def test_a_read_on_a_bridge_that_lost_its_device_says_the_connection_closed(tmp_path):
    """The review's steal.py, through the real CLI: a `uart read -t 6` on a hand-run bridge; the
    bridge is stopped, its lock removed, another bridge takes the device, the first continues and
    ends the session it served."""
    master, slave = os.openpty()
    path = os.ttyname(slave)
    env = {**os.environ, "PYTHONPATH": SRC}
    older = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                              "--endpoint", path, "--idle-timeout", "0"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    newer = reader = None
    try:
        line = older.stdout.readline().decode()
        assert line.startswith(bridge_cli.READY_PREFIX), line
        port = int(line.split()[1])
        reader = subprocess.Popen([sys.executable, "-c",
                                   "from espilon_probe.cli import main; raise SystemExit(main())",
                                   "--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t",
                                   "6"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        time.sleep(1.5)                                 # the client is up, its read under way
        os.kill(older.pid, signal.SIGSTOP)
        try:
            os.unlink(bridge_cli._device_lock_path(path))
            newer = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium",
                                      "serial", "--endpoint", path, "--idle-timeout", "0"],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            assert newer.stdout.readline().decode().startswith(bridge_cli.READY_PREFIX)
        finally:
            os.kill(older.pid, signal.SIGCONT)
        out, err = reader.communicate(timeout=20)
        err = err.decode()
        assert reader.returncode == 1, (reader.returncode, err)
        assert err.startswith("probe: the connection closed after "), err
        assert "sent nothing" not in err, err
        # The older bridge retired because another one serves the line: not a device gone, so
        # status 0 and no "went away" line (that one is for a medium that died).
        assert older.wait(timeout=10) == 0
        assert b"went away" not in older.stderr.read()
    finally:
        for p in (reader, older, newer):
            if p is not None:
                if p.poll() is None:
                    p.kill()
                p.communicate()
        os.close(master)
        os.close(slave)



# --- probe-bridge ends a stream it did not finish in order, and loses nothing it sent ---------

class _ChattyLine:
    """A stream medium with output waiting, so the client's read has its first byte."""
    shape = "stream"

    def __init__(self, data=b"boot> ready\n"):
        self.buf = bytearray(data)
        self.consumed = 0

    def caps(self):
        return dict(CAPS)

    def apply_config(self, config):
        pass

    def peek(self):
        return bytes(self.buf)

    def consume(self, n):
        del self.buf[:n]
        self.consumed += n

    def write(self, data):
        pass


def _attached_reader(port, expect=b"ready"):
    """A client socket attached in read mode, its first bytes read."""
    from espilon_probe.backends.virtual import VirtualBackend
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    ch = b.stream_open("read")
    got = ch.take_backlog()
    deadline = time.monotonic() + 3
    while expect not in got and time.monotonic() < deadline:
        got += ch._sock.recv(4096)
    assert expect in got, got
    return b, ch, got


def _rest(sock, limit=5.0):
    """Everything the client socket still delivers, and how it ended: 'eof' or 'reset'."""
    sock.settimeout(limit)
    got = bytearray()
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                return bytes(got), "eof"
            got += chunk
    except ConnectionResetError:
        return bytes(got), "reset"


def _serving(medium):
    from espilon_probe.bridges.server import BridgeServer
    server = BridgeServer(medium)
    port = server.bind()
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    return server, port, th


def test_a_bridge_that_is_interrupted_ends_the_stream_it_serves_at_once():
    server, port, th = _serving(_ChattyLine())
    b = None
    try:
        b, ch, _ = _attached_reader(port)
        time.sleep(0.1)
        t0 = time.monotonic()
        server.interrupt()                  # what a lost device lock does
        _, how = _rest(ch._sock)
        assert how == "eof"                 # an orderly end: the strict client reads it as a cut
        assert time.monotonic() - t0 < 1.0
    finally:
        server.interrupt()
        th.join(3)
        server.close()
        if b is not None:
            b.close()


def test_every_byte_the_bridge_took_from_the_line_reaches_the_client_when_it_ends_the_stream():
    """rc5 ended such a stream with a reset (SO_LINGER 0), which discards what is still in the
    socket's send queue: bytes already taken off the line's buffer (`consume`) never reached the
    client (the rc5 review, section 3). An orderly end delivers them all, then the end of file."""
    pattern = bytes(range(256)) * 32768                     # 8 MiB: more than the socket queues
    line = _ChattyLine(b"ready" + pattern)
    server, port, th = _serving(line)
    b = None
    try:
        b, ch, got = _attached_reader(port)
        time.sleep(0.5)                     # the client reads nothing: the send queues fill up
        # On Linux the socket queues hold far less than 8 MiB, so bytes are left on the line and
        # the bridge ends the stream with a full send queue: the case a reset used to discard.
        # Windows loopback took all 8 MiB in the rc6 run; the checks below still hold there, the
        # full-queue case is then not built.
        assert line.buf or os.name == "nt", "the line drained; the test needs bytes left behind"
        server.interrupt()
        th.join(3)
        rest, how = _rest(ch._sock)
        got += rest
    finally:
        server.interrupt()
        server.close()
        if b is not None:
            b.close()
    assert how == "eof"
    assert len(got) == line.consumed, (len(got), line.consumed)
    assert got == (b"ready" + pattern)[:len(got)]


@needs_pty
@needs_posix_signals
def test_a_read_on_a_bridge_stopped_by_sigterm_says_the_connection_closed(tmp_path):
    """The board has talked (the read has its first byte), then the bridge is stopped: a cut, not
    the end of the stream, so exit 1 after what came."""
    master, slave = os.openpty()
    path = os.ttyname(slave)
    env = {**os.environ, "PYTHONPATH": SRC}
    bridge = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                               "--endpoint", path, "--idle-timeout", "0"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    reader = None
    try:
        line = bridge.stdout.readline().decode()
        assert line.startswith(bridge_cli.READY_PREFIX), line
        port = int(line.split()[1])
        reader = subprocess.Popen([sys.executable, "-c",
                                   "from espilon_probe.cli import main; raise SystemExit(main())",
                                   "--target", f"tcp://127.0.0.1:{port}", "uart", "read", "-t",
                                   "6"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        time.sleep(1.0)                                 # the client is attached
        stop = time.monotonic() + 0.6
        while time.monotonic() < stop:                  # a board that keeps talking
            os.write(master, b"tick\n")
            time.sleep(0.03)
        bridge.send_signal(signal.SIGTERM)
        out, err = reader.communicate(timeout=20)
        err = err.decode()
        assert out.startswith(b"tick\n"), out
        assert reader.returncode == 1, (reader.returncode, err)
        assert err.startswith("probe: the connection closed after "), err
        assert bridge.wait(timeout=10) == 0
    finally:
        for p in (reader, bridge):
            if p is not None:
                if p.poll() is None:
                    p.kill()
                p.communicate()
        os.close(master)
        os.close(slave)


def test_uart_send_whose_command_meets_a_reset_prints_what_came_then_the_cut(monkeypatch):
    """The server reset the connection before the command went out: the send fails. What it had
    sent is still read, then the cut is the error, never an OSError of the socket."""
    from espilon_probe.core.errors import ConnectionClosed
    from espilon_probe.protocols import uart

    class Channel:
        opened = time.monotonic()

        def send(self, data):
            raise ConnectionResetError(104, "Connection reset by peer")

        def drain(self, timeout):
            return b"boot> "

    class Backend:
        def stream_open(self, mode):
            return Channel()
    with pytest.raises(ConnectionClosed) as e:
        uart.send(Backend(), b"status\r")
    assert e.value.received == b"boot> "
