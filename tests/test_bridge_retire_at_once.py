"""A bridge that lost its device lock leaves the line at once, writing or not, whatever its stderr.

The rc3 review found two ways an older bridge kept serving next to the one that took the line:

  - e3 / e3b: during a write session to a line that does not drain (a pty nobody reads, which is
    what CRTSCTS with CTS low or a USB adapter whose firmware stopped reading looks like), the
    bridge sat in `SerialMedium.write` waiting for room with no way out, its RX reader went on
    reading the line, and it kept the line for good (86 of 200 device lines stolen from the new
    bridge); at a 9600 baud drain it kept it 45.7 s. Now the pump reads `_stopping` before each
    write, the write waits on a pipe `interrupt()` writes to, and the reader stops at once.
  - e4: with its stderr on a pipe whose reader left, the keeper thread died on the print that
    says it retires, and the bridge never did. Now every print of the keeper is guarded and any
    error in a check counts as a lost lock.

The bridges are hand-run (no --announce), on a pty, with the suite's own lock directory
(tests/conftest.py). The race is made deterministic as in the review: the older bridge is stopped
(SIGSTOP), its lock file removed, the newcomer started, then the older one continued.
"""

import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.core import wire

from _host import needs_posix_signals, needs_pty

pytestmark = [needs_pty, needs_posix_signals]

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

# How long the older bridge may take to leave once it can see the newcomer's lock: one check (a
# quarter of a second) and the time to end its session and close. An absolute bound, so a slower
# check would fail it.
RETIRE_BOUND = 1.5


@pytest.fixture
def pty_line():
    master, slave = os.openpty()
    yield os.ttyname(slave), master, slave
    os.close(master)
    os.close(slave)


def _bridge(path, stderr=subprocess.PIPE):
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", path, "--listen", "127.0.0.1:0", "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=stderr,
                            env={**os.environ, "PYTHONPATH": SRC})
    line = proc.stdout.readline().decode()
    assert line.startswith(bridge_cli.READY_PREFIX), line
    return proc, int(line.split()[1])


def _session(port, mode, baud=115200):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    r, w = sock.makefile("rb"), sock.makefile("wb")
    wire.send(w, wire.hello(config={"baud": baud}))
    assert wire.recv(r).get("t") == wire.WELCOME
    wire.send(w, wire.stream_attach(mode))
    assert wire.recv(r).get("t") == wire.STREAM_READY
    return sock


def _take_over(path, older):
    """Stop `older`, remove its lock file, start the newcomer, continue `older`; return the
    newcomer, its port and the time `older` was continued."""
    os.kill(older.pid, signal.SIGSTOP)
    try:
        os.unlink(bridge_cli._device_lock_path(path))
        newer, port = _bridge(path)
    finally:
        os.kill(older.pid, signal.SIGCONT)
    return newer, port, time.monotonic()


def _exit_time(proc, since, limit=20.0):
    try:
        proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        return None
    return time.monotonic() - since


def _stop(*procs):
    for p in procs:
        if p is not None and p.poll() is None:
            p.kill()
        if p is not None:
            p.wait()
            for f in (p.stdout, p.stderr):
                if f is not None:
                    f.close()


def _pour(sock, total):
    def run():
        try:
            sock.sendall(b"Z" * total)
        except OSError:
            pass
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def test_a_bridge_writing_to_a_line_that_never_drains_leaves_it_when_it_loses_the_lock(pty_line):
    path, master, _ = pty_line
    older, port = _bridge(path)
    newer = None
    try:
        client = _session(port, "write")
        _pour(client, 4 << 20)                          # 4 MiB at a line nobody reads
        time.sleep(1.0)                                 # the write now waits for room
        newer, new_port, t0 = _take_over(path, older)
        took = _exit_time(older, t0)
        assert took is not None, "the older bridge kept a line that does not drain"
        assert took < RETIRE_BOUND, took
        # Not one device line goes to the older bridge's reader: the newcomer's client gets all.
        reader = _session(new_port, "read")
        for i in range(200):
            os.write(master, b"L%03d\n" % i)
        got, deadline = b"", time.monotonic() + 5
        reader.settimeout(0.5)
        while got.count(b"\n") < 200 and time.monotonic() < deadline:
            try:
                got += reader.recv(65536)
            except socket.timeout:
                pass
        missing = [i for i in range(200) if b"L%03d\n" % i not in got]
        assert not missing, f"{len(missing)} device lines did not reach the new bridge"
        reader.close()
        client.close()
    finally:
        _stop(older, newer)


def test_a_bridge_writing_to_a_slow_line_leaves_it_when_it_loses_the_lock(pty_line):
    """The review's e3b: the line drains at about 960 bytes a second (9600 baud) and a client
    pastes 256 KiB; the older bridge held the line next to the newcomer for 45.7 s."""
    path, master, _ = pty_line
    stop = threading.Event()

    def drain():
        while not stop.is_set():
            try:
                os.read(master, 96)
            except OSError:
                return
            time.sleep(0.1)
    threading.Thread(target=drain, daemon=True).start()
    older, port = _bridge(path)
    newer = None
    try:
        client = _session(port, "write", baud=9600)
        _pour(client, 256 << 10)
        time.sleep(1.0)
        newer, _, t0 = _take_over(path, older)
        took = _exit_time(older, t0)
        assert took is not None and took < RETIRE_BOUND, took
        client.close()
    finally:
        stop.set()
        _stop(older, newer)


def test_a_bridge_blocked_sending_to_a_client_that_stopped_reading_leaves_when_it_loses_the_lock(
        pty_line):
    """The rc5 review (2.4): a read client that stopped reading in front of a flooding device, so
    the pump waits in send(); then another bridge takes the line. rc5 shut the connection for
    reading only (to send no FIN before its reset), which does not wake a blocked send: the older
    bridge left after the rest of its 10 s write timeout. A full shutdown wakes it at once."""
    path, master, _ = pty_line
    os.set_blocking(master, False)                      # the flooder never blocks on a full pty
    stop = threading.Event()

    def flood():
        while not stop.is_set():
            try:
                os.write(master, b"F" * 1024)
            except BlockingIOError:
                time.sleep(0.01)
            except OSError:
                return
    older, port = _bridge(path)
    newer = None
    flooder = threading.Thread(target=flood, daemon=True)
    try:
        client = _session(port, "read")
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        flooder.start()
        time.sleep(2.0)                                 # nothing read: the pump's send blocks
        newer, _, t0 = _take_over(path, older)
        took = _exit_time(older, t0)
        assert took is not None and took < RETIRE_BOUND, took
        client.close()
    finally:
        stop.set()
        flooder.join(2)
        _stop(older, newer)


def test_a_bridge_whose_stderr_reader_left_still_leaves_the_line(pty_line):
    """The review's e4: `probe-bridge ... 2>&1 | grep -m1 LISTENING`, grep gone; the keeper's
    "retiring" line met a broken pipe and the thread died without retiring."""
    path, _, _ = pty_line
    older, port = _bridge(path)
    newer = None
    try:
        older.stderr.close()                            # the reader of the pipe is gone
        newer, _, t0 = _take_over(path, older)
        took = _exit_time(older, t0)
        assert took is not None, "the older bridge kept serving after its keeper met EPIPE"
        assert took < RETIRE_BOUND, took
    finally:
        _stop(older, newer)


# --- in process ----------------------------------------------------------------------------------

def _medium(path):
    from espilon_probe.bridges.media.serial import SerialMedium
    m = SerialMedium(path)
    m.open()
    return m


def test_interrupt_ends_a_write_waiting_on_a_line_that_never_drains(pty_line):
    path, _, _ = pty_line
    medium = _medium(path)
    errors, done = [], threading.Event()

    def write():
        try:
            medium.write(b"Z" * (1 << 20))
        except RuntimeError as e:
            errors.append(str(e))
        done.set()
    threading.Thread(target=write, daemon=True).start()
    try:
        assert not done.wait(0.6), "the write did not even wait: the line drained?"
        t0 = time.monotonic()
        medium.interrupt()
        assert done.wait(1.0), "interrupt() did not end the write"
        assert time.monotonic() - t0 < 0.2
        assert errors and "interrupted" in errors[0], errors
        with pytest.raises(RuntimeError):
            medium.write(b"more")                       # nothing more is written after it
    finally:
        medium.close()


def test_interrupt_stops_the_reader_before_its_next_byte(pty_line):
    path, master, _ = pty_line
    medium = _medium(path)
    try:
        os.write(master, b"before\n")
        deadline = time.monotonic() + 2
        while medium.peek() != b"before\n" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert medium.peek() == b"before\n"
        medium.interrupt()
        medium._reader.join(1.0)
        assert not medium._reader.is_alive()
        os.write(master, b"after\n")
        time.sleep(0.2)
        assert medium.peek() == b"before\n"             # the newcomer's bytes stay in the line
        assert medium.alive() is False
    finally:
        medium.close()


def test_server_interrupt_halts_the_medium_and_no_queued_byte_is_written_after_it():
    """The socket keeps delivering what the client sent after shutdown(): the pump reads
    `_stopping` before each write, so none of it reaches the medium."""
    from espilon_probe.bridges.server import BridgeServer

    class Medium:
        shape = "stream"

        def __init__(self):
            self.writes, self.halted = [], []
            self.first = threading.Event()

        def apply_config(self, config):
            pass

        def caps(self):
            return {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream",
                    "meta": {}}

        def peek(self):
            return b""

        def consume(self, n):
            pass

        def write(self, data):
            self.writes.append((time.monotonic(), len(data)))
            self.first.set()
            time.sleep(0.05)

        def interrupt(self):
            self.halted.append(time.monotonic())

    medium = Medium()
    server = BridgeServer(medium)
    port = server.bind()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    client = _session(port, "write")
    try:
        client.sendall(b"Q" * (256 << 10))
        assert medium.first.wait(5)
        server.interrupt()
        stopped = time.monotonic()
        t.join(2)
        assert not t.is_alive()
        assert medium.halted, "the medium was not told to stop"
        late = [w for w in medium.writes if w[0] > stopped]
        assert not late, f"{len(late)} writes reached the medium after interrupt()"
    finally:
        client.close()
        server.close()


def test_a_keeper_check_that_raises_retires_the_bridge(tmp_path, monkeypatch):
    """Any error in a check is a lost lock: the thread does not die with the bridge serving on."""
    keeper = bridge_cli._Rendezvous("/dev/null", None, None)
    monkeypatch.setattr(keeper, "ok", lambda: 1 / 0)
    lost = threading.Event()
    keeper.watch(lost.set)
    try:
        assert lost.wait(2.0)
        assert keeper.lost.is_set()
    finally:
        keeper.close()


def test_the_keeper_says_it_retires_even_into_a_broken_stderr(pty_line, tmp_path, monkeypatch):
    class Broken:
        def write(self, s):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")
    lock_dir = tmp_path / "locks"
    lock_dir.mkdir(mode=0o700)
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, str(lock_dir))
    keeper = bridge_cli._Rendezvous(path, None, fd, str(lock_dir))
    other = None
    try:
        os.unlink(bridge_cli._device_lock_path(path, str(lock_dir)))
        other = bridge_cli._hold_device_lock("serial", path, str(lock_dir))
        monkeypatch.setattr(sys, "stderr", Broken())
        assert keeper.ok() is False                     # not an exception out of the check
    finally:
        monkeypatch.undo()
        keeper.close()
        if other is not None:
            os.close(other)


def test_a_full_buffer_note_into_a_broken_stderr_does_not_end_the_reader(pty_line, monkeypatch):
    from espilon_probe.bridges.media import serial as serial_medium

    class Broken:
        def write(self, s):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            pass
    path, _, _ = pty_line
    medium = serial_medium.SerialMedium(path)
    monkeypatch.setattr(serial_medium, "_BUF_MAX", 4)
    monkeypatch.setattr(serial_medium.sys, "stderr", Broken())
    medium._append(b"0123456789")                       # past the cap: the note is printed
    assert medium.peek() == b"6789"


def test_bytes_read_in_the_pass_interrupt_lands_in_are_not_written(monkeypatch):
    """interrupt() lands between the pump's wait and its read: the client's bytes, still delivered
    by the socket after shutdown(), are read, and must not be written to the medium. The pump
    reads `_stopping` again right before the write, not only at the top of its loop."""
    import types
    from espilon_probe.bridges import server as server_mod

    class Medium:
        shape = "stream"
        writes = []

        def apply_config(self, config):
            pass

        def caps(self):
            return {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream",
                    "meta": {}}

        def peek(self):
            return b""

        def consume(self, n):
            pass

        def write(self, data):
            Medium.writes.append(data)

    server = server_mod.BridgeServer(Medium())
    port = server.bind()
    armed = threading.Event()
    real_select = server_mod.select.select

    def select(r, w, x, timeout=None):
        ready = real_select(r, w, x, timeout)
        if armed.is_set() and ready[0]:
            armed.clear()
            server.interrupt()                  # between the wait and the read
        return ready
    monkeypatch.setattr(server_mod, "select", types.SimpleNamespace(select=select))
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    client = _session(port, "write")
    try:
        armed.set()
        client.sendall(b"Q" * 100)
        t.join(5)
        assert not t.is_alive()
        assert not armed.is_set(), "the pump never saw the bytes"
        assert Medium.writes == [], Medium.writes
    finally:
        client.close()
        server.close()


# --- the close of a line no longer ours discards nothing (rc4 review 2.3) -----------------------

def _recording_tcflush(monkeypatch):
    import termios
    calls = []
    real = termios.tcflush

    def tcflush(fd, queue):
        calls.append(queue)
        return real(fd, queue)
    monkeypatch.setattr(termios, "tcflush", tcflush)
    return calls


@pytest.mark.parametrize("halted", [True, False])
def test_closing_the_line_never_flushes_the_ttys_output_queue(pty_line, monkeypatch, halted):
    """The output queue belongs to the tty, not to this fd: once another bridge has taken the line
    and opened it too, a TCOFLUSH here would discard what THAT bridge queued for the device. The
    kernel waits for the queue only on the last close, so the flush bought nothing in that case;
    whether it is the case cannot be known here, so the close never flushes, halted or not."""
    path, _, _ = pty_line
    calls = _recording_tcflush(monkeypatch)
    medium = _medium(path)
    if halted:
        medium.interrupt()
    medium.close()
    assert calls == [], calls


def test_another_openers_queued_output_survives_the_halted_close(pty_line):
    """What the decision protects, on a pty: B has the line open and has written to it, A (halted)
    closes; every byte B wrote is still read at the far end."""
    path, master, _ = pty_line
    older = _medium(path)
    newer = os.open(path, os.O_RDWR | os.O_NOCTTY)
    try:
        os.write(newer, b"queued by the new owner\n")
        older.interrupt()
        older.close()
        got = b""
        deadline = time.monotonic() + 2
        while b"\n" not in got and time.monotonic() < deadline:
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                got += os.read(master, 4096)
        assert got == b"queued by the new owner\n"
    finally:
        os.close(newer)


def test_open_and_close_leave_no_wake_pipe_behind(pty_line):
    """Each open makes the wake pipe interrupt() writes to; each close must close both of its ends
    (the serve API and the conformance harness open and close a medium many times in one
    process)."""
    path, _, _ = pty_line
    for _ in range(3):
        medium = _medium(path)
        ends = medium._wake
        assert ends is not None
        medium.close()
        assert medium._wake is None
        for fd in ends:
            with pytest.raises(OSError):
                os.fstat(fd)
