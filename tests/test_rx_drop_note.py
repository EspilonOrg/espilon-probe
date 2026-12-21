"""A full receive buffer is said on stderr at a bounded rate, and never under the medium's lock.

The rc5 review (2.1, MAJOR): once the 1 MiB buffer of a serial bridge nobody reads was full, every
read chunk printed `serial-rx: buffer full ... dropping oldest`: 177 lines a second at 115200 baud,
5324 journal lines in 30 s under systemd, about 15 million a day for a service in front of a
chatty board. And the print ran under the medium's lock, so a stderr that blocks (a pipe nobody
drains, a paused terminal, a slow journal) froze the reader and then the session's `peek()`.

Now the first drop is said at once, then at most one line per DROP_NOTE_INTERVAL with what was
dropped since, printed after the lock is released. The CAN FIFO had the same print under its lock
and says its drops the same way.
"""

import os
import subprocess
import sys
import threading
import time

from espilon_probe.bridges import media
from espilon_probe.bridges.media import serial as ser
from espilon_probe.bridges.media import socketcan as sc

from _host import needs_pty

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _serial(monkeypatch, cap=8):
    monkeypatch.setattr(ser, "_BUF_MAX", cap)
    m = ser.SerialMedium("/dev/null")
    clock = _Clock()
    m._drop_note._clock = clock
    return m, clock


def test_a_buffer_that_stays_full_is_said_once_then_once_per_interval(monkeypatch, capsys):
    m, clock = _serial(monkeypatch)
    m._append(b"12345678")                              # full, nothing dropped yet
    for _ in range(1000):                               # a chatty board: 1000 chunks, 4 B each
        m._append(b"abcd")
        clock.now += 0.005
    err = capsys.readouterr().err.splitlines()
    assert m._dropped == 4000
    # 5 s of drops: the first line, nothing more inside the 60 s interval
    assert err == ["serial-rx: buffer full (8 bytes), dropping the oldest bytes (dropped=4)"], err
    clock.now += media.DROP_NOTE_INTERVAL
    m._append(b"wxyz")
    err = capsys.readouterr().err.splitlines()
    assert err == ["serial-rx: buffer still full, 4000 more byte(s) dropped since the last note "
                   "(dropped=4004)"], err
    m._append(b"more")                                  # within the new interval: silent
    assert capsys.readouterr().err == ""


def test_no_line_at_all_while_nothing_is_dropped(monkeypatch, capsys):
    m, _ = _serial(monkeypatch, cap=1024)
    for _ in range(100):
        m._append(b"x")
    assert capsys.readouterr().err == ""
    assert m._dropped == 0


def test_the_note_is_printed_after_the_lock_is_released(monkeypatch):
    m, _ = _serial(monkeypatch)
    seen = []

    class Watching:
        def write(self, s):
            free = m._lock.acquire(blocking=False)
            if free:
                m._lock.release()
            seen.append(free)

        def flush(self):
            pass
    monkeypatch.setattr(sys, "stderr", Watching())
    m._append(b"0123456789")
    assert seen and all(seen), seen


def test_a_stderr_that_blocks_holds_the_reader_but_never_a_session(monkeypatch):
    """The review's v6_blocked_send, in process: the reader's note blocks on stderr; the session's
    peek() and consume() still answer at once."""
    m, _ = _serial(monkeypatch)
    release = threading.Event()

    class Blocking:
        def write(self, s):
            release.wait(10)

        def flush(self):
            pass
    monkeypatch.setattr(sys, "stderr", Blocking())
    reader = threading.Thread(target=m._append, args=(b"0123456789",), daemon=True)
    reader.start()
    time.sleep(0.2)                                     # the reader is inside the note now
    try:
        assert reader.is_alive()
        t0 = time.monotonic()
        assert m.peek() == b"23456789"
        m.consume(2)
        assert time.monotonic() - t0 < 0.5
    finally:
        release.set()
        reader.join(5)


def test_the_can_fifo_says_its_drops_the_same_way(monkeypatch, capsys):
    monkeypatch.setattr(sc, "_FIFO_MAXLEN", 4)
    m = sc.CanMedium("vcan0")                           # never opened: _push needs no socket
    clock = _Clock()
    m._drop_note._clock = clock
    for i in range(1000):
        m._push(bytes(16))
    err = capsys.readouterr().err.splitlines()
    assert m._dropped == 996
    assert len(err) == 1 and err[0].startswith("can-rx: FIFO full") \
        and err[0].endswith("(dropped=1)"), err
    clock.now += media.DROP_NOTE_INTERVAL
    m._push(bytes(16))
    assert capsys.readouterr().err.splitlines() == [
        "can-rx: FIFO still full, 996 more frame(s) dropped since the last note (dropped=997)"]


def test_the_can_note_is_printed_after_the_fifo_lock_is_released(monkeypatch):
    """The CAN half of the serial test above (rc6 review, mutant `cansaylock`): a stderr that blocks
    in the note must not hold the FIFO lock that take_frames() needs."""
    monkeypatch.setattr(sc, "_FIFO_MAXLEN", 4)
    m = sc.CanMedium("vcan0")                           # never opened: _push needs no socket
    seen = []

    class Watching:
        def write(self, s):
            free = m._lock.acquire(blocking=False)
            if free:
                m._lock.release()
            seen.append(free)

        def flush(self):
            pass
    monkeypatch.setattr(sys, "stderr", Watching())
    for _ in range(5):
        m._push(bytes(16))
    assert m._dropped == 1
    assert seen and all(seen), seen


@needs_pty
def test_a_bridge_nobody_reads_in_front_of_a_chatty_board_says_it_once(tmp_path):
    """The review's v7_logflood, shortened: 1.2 MiB fills the buffer, then 3 s at about 115200
    baud. rc5 printed about 177 lines a second here; now one line in all."""
    master, slave = os.openpty()
    path = os.ttyname(slave)
    errf = tmp_path / "err.txt"
    with open(errf, "wb") as err:
        proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium",
                                 "serial", "--endpoint", path, "--idle-timeout", "0"],
                                stdout=subprocess.PIPE, stderr=err,
                                env={**os.environ, "PYTHONPATH": SRC})
    try:
        assert proc.stdout.readline().startswith(b"PROBE_BRIDGE_LISTENING")
        for _ in range(300):
            os.write(master, b"F" * 4096)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 3:
            os.write(master, b"I (1234) app: tick tick tick tick tick tick tick tick tick tick\r\n")
            time.sleep(0.0055)
        time.sleep(0.3)
        lines = errf.read_bytes().splitlines()
    finally:
        proc.terminate()
        proc.communicate(timeout=10)
        os.close(master)
        os.close(slave)
    assert len(lines) == 1, lines[:5]
    assert lines[0].startswith(b"serial-rx: buffer full (1048576 bytes)"), lines
