"""The device lock while a session is in progress, and the bridges that are not probe's own.

The rc2 review found the lock checked only between two sessions: with the lock file and the
announce file removed while a console was open (a temp-dir cleaner and a runtime-dir wipe), the
next command started a second bridge, which set its rate under the first for the rest of that
session. And a bridge run by hand or by the systemd unit took no lock at all, so a `probe --backend
serial` on the same device started a second bridge on it.

Now every serial bridge locks its device, and checks its lock and its announce file every
KEEP_INTERVAL seconds on a thread of its own, during a session too: a removed file is put back at
the next check, so a newcomer is refused; a newcomer that took the lock in between wins it, and the
older bridge ends its session and exits.

Every bridge here runs on a pty, with the suite's own lock directory (tests/conftest.py).
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from espilon_probe.backends import serial as launcher
from espilon_probe.backends.serial import SerialBackend
from espilon_probe.bridges import cli as bridge_cli

from _host import HAS_PTY, needs_pty

if HAS_PTY:
    import termios

pytestmark = needs_pty

# The keeper's check period (a constant of the bridge; 0.5 s, the old idle tick, where it has none).
_TICK = getattr(bridge_cli, "KEEP_INTERVAL", 0.5)

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


@pytest.fixture
def pty_line(tmp_path):
    master, slave = os.openpty()
    path = os.ttyname(slave)
    yield path, master, slave
    os.close(master)
    os.close(slave)


def _info_path(path):
    return os.path.join(launcher._runtime_dir(), f"{launcher._target_key('serial', path)}.json")


def _pid_of(path):
    with open(_info_path(path), encoding="utf-8") as fh:
        return json.load(fh)["pid"]


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _gone(pid):
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return True
    except ChildProcessError:
        pass
    return not launcher._pid_alive(pid)


def test_a_removed_lock_and_announce_file_are_put_back_during_a_session(probe_runtime, pty_line,
                                                                       monkeypatch, tmp_path):
    """The review's r1_overlap: daemon A serves a session (a console left open), the lock file
    and the announce file are removed, then a second command comes from a session that does not
    see A's registration (a cron job: another runtime directory). Its daemon must be refused, the
    line keep A's rate, and A stay alive and serving; the same command from A's own session finds
    A again through its announce file, put back."""
    path, master, slave = pty_line
    a = SerialBackend(path, baud=115200)
    a.open()                                        # A's session stays open
    try:
        pid_a = _pid_of(path)
        lock = bridge_cli._device_lock_path(path)
        os.unlink(lock)
        os.unlink(_info_path(path))
        # Put back at the next check, while the session is still open.
        assert _wait(lambda: os.path.exists(lock) and os.path.exists(_info_path(path)),
                     timeout=4 * _TICK + 1.0)
        assert _pid_of(path) == pid_a
        monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(tmp_path / "cron"))
        with pytest.raises(RuntimeError, match=f"already served by another probe bridge "
                                               f"\\(pid {pid_a}"):
            SerialBackend(path, baud=9600).open()
        monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(probe_runtime))
        assert termios.tcgetattr(slave)[5] == termios.B115200      # A's rate, never 9600
        assert launcher._pid_alive(pid_a)
        os.write(master, b"still A\n")
    finally:
        a.close()
    again = SerialBackend(path, baud=115200)
    again.open()                                    # the next command finds A
    try:
        assert _pid_of(path) == pid_a
        assert again.stream_read(1.0) == b"still A\n"
    finally:
        again.close()
    assert launcher.release_bridge("serial", path) is True


def test_a_newcomer_that_won_the_lock_mid_session_ends_the_older_bridge(probe_runtime, pty_line):
    """The lock file is removed during A's session and someone takes it before A's next check
    (here this test, standing for a second bridge). A must see it at that check, end the session
    it serves (its client sees the connection close) and exit, so the line is never shared for
    longer than about one check."""
    path, _, _ = pty_line
    a = SerialBackend(path, baud=115200)
    a.open()
    pid_a = _pid_of(path)
    newcomer = None
    try:
        os.unlink(bridge_cli._device_lock_path(path))
        newcomer = bridge_cli._hold_device_lock("serial", path)
        t0 = time.monotonic()
        assert _wait(lambda: _gone(pid_a), timeout=5.0), "A kept the line"
        took = time.monotonic() - t0
        assert took < _TICK + 1.0, took
        a._sock.settimeout(2.0)
        # The session was ended, not left hanging: the client reads its end at once (an end it did
        # not make, so a cut, wire-protocol.md section 6.3), in order, with nothing discarded.
        assert a._sock.recv(1) == b""
        assert not os.path.exists(_info_path(path))   # A retired its announce file
    finally:
        a.close()
        if newcomer is not None:
            os.close(newcomer)
        if launcher._pid_alive(pid_a):
            os.kill(pid_a, signal.SIGTERM)


def _hand_run_bridge(path, baud):
    """`probe-bridge --medium serial --endpoint PATH` as a person or the systemd unit runs it: no
    --announce, so no token, no registration, nothing `probe` would find."""
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", path, "--listen", "127.0.0.1:0", "--baud", str(baud),
                             "--idle-timeout", "20"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONPATH": SRC})
    line = proc.stdout.readline()
    assert line.startswith(bridge_cli.READY_PREFIX), (line, proc.stderr.read())
    return proc, int(line.split()[1])


def test_a_hand_run_bridge_locks_its_device_against_probe(probe_runtime, pty_line):
    """The review's r9_handrun: a bridge started by hand serves the device; `probe --backend
    serial` on the same device used to start a second one that re-rated the line under it."""
    path, _, slave = pty_line
    proc, _ = _hand_run_bridge(path, 115200)
    try:
        assert termios.tcgetattr(slave)[5] == termios.B115200
        with pytest.raises(RuntimeError) as ei:
            SerialBackend(path, baud=9600).open()
        msg = str(ei.value)
        assert (f"already served by a probe-bridge started by hand or as a service (pid "
                f"{proc.pid}, for {path!r})") in msg, msg
        assert "tcp://127.0.0.1:PORT" in msg and f"stop pid {proc.pid}" in msg, msg
        assert termios.tcgetattr(slave)[5] == termios.B115200
    finally:
        proc.terminate()
        proc.communicate(timeout=10)


def test_a_hand_run_bridge_keeps_its_lock_while_it_runs(pty_line):
    """The keeper runs for a bridge without an announce file too: its lock file, removed, is put
    back, so a second hand-run bridge on the same device is refused."""
    path, _, _ = pty_line
    first, _ = _hand_run_bridge(path, 115200)
    try:
        lock = bridge_cli._device_lock_path(path)
        os.unlink(lock)
        assert _wait(lambda: os.path.exists(lock), timeout=4 * _TICK + 1.0)
        second = subprocess.run([sys.executable, "-m", "espilon_probe.bridges", "--medium",
                                 "serial", "--endpoint", path, "--listen", "127.0.0.1:0"],
                                capture_output=True, text=True, timeout=20,
                                env={**os.environ, "PYTHONPATH": SRC})
        assert second.returncode == 1
        assert f"(pid {first.pid}, for {path!r})" in second.stderr, second.stderr
    finally:
        first.terminate()
        first.communicate(timeout=10)


def test_a_hand_run_bridge_serves_a_client_while_it_holds_the_lock(pty_line):
    """The lock changes nothing for the bridge's own clients."""
    path, master, _ = pty_line
    proc, port = _hand_run_bridge(path, 115200)
    try:
        from espilon_probe.backends.virtual import VirtualBackend
        os.write(master, b"hello\n")
        time.sleep(0.2)
        b = VirtualBackend(f"tcp://127.0.0.1:{port}")
        b.open()
        try:
            assert b.stream_read(1.0) == b"hello\n"
        finally:
            b.close()
    finally:
        proc.terminate()
        proc.communicate(timeout=10)


# --- the keeper, unit by unit --------------------------------------------------------------------

@pytest.fixture
def lock_dir(tmp_path):
    d = tmp_path / "locks"
    d.mkdir(mode=0o700)
    return str(d)


def test_the_keeper_resolves_the_device_once(tmp_path, lock_dir):
    """The review's r11_repoint: a udev re-point of the symlink a bridge was started on moved the
    lock to the other device on the next check, leaving the served tty unlocked."""
    m1, s1 = os.openpty()
    m2, s2 = os.openpty()
    p1, p2 = os.ttyname(s1), os.ttyname(s2)
    alias = tmp_path / "by-id-board"
    os.symlink(p1, alias)
    fd = bridge_cli._hold_device_lock("serial", str(alias), lock_dir)
    keeper = bridge_cli._Rendezvous(str(alias), None, fd, lock_dir)
    try:
        os.unlink(alias)
        os.symlink(p2, alias)                       # udev re-points the name
        assert keeper.ok()
        with pytest.raises(bridge_cli.DeviceBusy):
            bridge_cli._hold_device_lock("serial", p1, lock_dir)    # the served tty stays locked
        os.close(bridge_cli._hold_device_lock("serial", p2, lock_dir))   # the other one is free
    finally:
        keeper.close()
        for x in (m1, s1, m2, s2):
            os.close(x)


def test_the_keeper_closes_the_lock_it_replaced(pty_line, lock_dir):
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir)
    keeper = bridge_cli._Rendezvous(path, None, fd, lock_dir)
    try:
        os.unlink(bridge_cli._device_lock_path(path, lock_dir))
        assert keeper.ok()
        assert keeper.lock_fd != fd
        with pytest.raises(OSError):
            os.fstat(fd)                            # the old descriptor is not leaked
    finally:
        keeper.close()


def test_the_keeper_compares_the_device_and_the_inode(pty_line, lock_dir, monkeypatch):
    """A file on another file system can carry the same inode number: that is not our lock."""
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir)
    try:
        real = os.fstat(fd)
        fake = os.stat_result((real.st_mode, real.st_ino, real.st_dev + 1, *tuple(real)[3:]))
        lock = bridge_cli._device_lock_path(path, lock_dir)
        monkeypatch.setattr(bridge_cli.os, "lstat", lambda p, *a, **k: fake)
        assert bridge_cli._same_file(lock, fd) is False
        monkeypatch.setattr(bridge_cli.os, "lstat", lambda p, *a, **k: real)
        assert bridge_cli._same_file(lock, fd) is True
    finally:
        os.close(fd)


def test_the_announce_file_is_not_written_back_into_a_directory_others_can_enter(tmp_path,
                                                                                  capsys):
    """The announce file carries the session token: written back only into a private directory."""
    folder = tmp_path / "rt"
    folder.mkdir()
    os.chmod(folder, 0o755)
    keeper = bridge_cli._Rendezvous("/dev/null", str(folder / "a.json"), None)
    keeper.port, keeper.token = 41000, "t" * 32
    assert keeper.ok()
    assert not (folder / "a.json").exists()
    assert "cannot write the announce file again" in capsys.readouterr().err


def test_a_failing_announce_write_is_said_once_not_four_times_a_second(tmp_path, capsys):
    """The review's r8_spam: the same line on every check, into the bridge's stderr file."""
    folder = tmp_path / "rt"
    folder.write_text("a file where the directory was")
    keeper = bridge_cli._Rendezvous("/dev/null", str(folder / "a.json"), None)
    keeper.port, keeper.token = 41000, "t" * 32
    for _ in range(20):
        assert keeper.ok()
    err = capsys.readouterr().err
    assert err.count("cannot write the announce file again") == 1, err
    folder.unlink()
    assert keeper.ok()                              # written back once possible again
    assert json.loads((folder / "a.json").read_text())["port"] == 41000
    folder.joinpath("a.json").unlink()
    os.chmod(folder, 0o755)
    assert keeper.ok()                              # a new failure is said again
    assert capsys.readouterr().err.count("cannot write the announce file again") == 1


def test_the_keeper_runs_during_a_session_on_its_own_thread(pty_line, lock_dir):
    """watch() checks on a timer, not from the accept loop: nothing else calls ok() here."""
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir)
    keeper = bridge_cli._Rendezvous(path, None, fd, lock_dir)
    lost = []
    keeper.watch(lambda: lost.append(time.monotonic()))
    try:
        os.unlink(bridge_cli._device_lock_path(path, lock_dir))
        other = bridge_cli._hold_device_lock("serial", path, lock_dir)
        t0 = time.monotonic()
        try:
            assert _wait(lambda: bool(lost), timeout=2.0)
            assert lost[0] - t0 < _TICK + 0.5
            assert keeper.lost.is_set()
        finally:
            os.close(other)
    finally:
        keeper.close()


def test_interrupt_ends_the_session_in_progress_and_the_loop():
    """BridgeServer.interrupt from another thread: the connection being served is shut down and
    serve_forever returns, even mid-session."""
    import threading
    from espilon_probe.bridges.server import BridgeServer

    class Medium:
        shape = "stream"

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
            pass

    server = BridgeServer(Medium())
    port = server.bind()
    done = threading.Event()
    t = threading.Thread(target=lambda: (server.serve_forever(), done.set()), daemon=True)
    t.start()
    from espilon_probe.backends.virtual import VirtualBackend
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    try:
        ch = b.stream_open("read")
        time.sleep(0.2)                             # the pump is running
        t0 = time.monotonic()
        server.interrupt()
        assert done.wait(2.0)
        assert time.monotonic() - t0 < 1.0
        ch._sock.settimeout(2.0)
        assert ch.recv() == b""
    finally:
        b.close()
        server.close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).recv(1)


# --- pinned in absolute terms, and the clean-up order (the rc3 review's surviving mutants) -------

def test_a_removed_lock_is_put_back_by_the_next_check_four_times_a_second(pty_line, lock_dir):
    """The docs say the lock is checked four times a second, and a removed lock is put back at the
    next check. Two claims, pinned apart, in absolute terms (not derived from KEEP_INTERVAL: a
    check every 2 s would stretch every bound computed from the constant).

    The test used to bound the wait for each of five removals at 0.35 s. That bound held a check
    interval of 0.25 s plus 0.1 s for everything else, and on a loaded VM one Event.wait(0.25)
    sleeps longer than that: 0.44 s, in 3 of the 8 jobs of two ci-macos runs. One late wake-up is
    the host scheduler's, not the keeper's cadence, so it is not what a bound may fail on.

    - Put back by the next check: every removal is repaired, and every check leaves the lock in
      place (but for a removal made while it ran), so the first check after a removal is the one
      that puts it back. No timing in it.
    - Four times a second: the MEDIAN interval between two checks, over about 3 s, under 0.35 s.
      A late wake-up moves one interval, not the median; a keeper on a 0.5 s cadence (or 2 s)
      moves every one, and fails.
    - A ceiling: no removal waits more than 1.5 s, six checks. A wedged keeper fails it."""
    assert bridge_cli.KEEP_INTERVAL <= 0.25
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir)
    keeper = bridge_cli._Rendezvous(path, None, fd, lock_dir)
    lock = bridge_cli._device_lock_path(path, lock_dir)
    checks = []                     # (start, end, the lock is there after the check)
    removed = []                    # when the test removed it
    real_ok = keeper.ok

    def recording_ok():
        t = time.monotonic()
        kept = real_ok()
        checks.append((t, os.path.exists(lock), time.monotonic()))
        return kept
    keeper.ok = recording_ok
    keeper.watch(lambda: None)
    waits = []
    try:
        t_end = time.monotonic() + 3.0
        for delay in (0.02, 0.09, 0.16, 0.23, 0.05, 0.13, 0.2):
            time.sleep(delay)
            removed.append(time.monotonic())
            os.unlink(lock)
            t0 = time.monotonic()
            assert _wait(lambda: os.path.exists(lock), timeout=3.0)
            waits.append(time.monotonic() - t0)
        while time.monotonic() < t_end:
            time.sleep(0.05)
    finally:
        keeper.close()
    # Every check leaves the lock in place, unless the test removed it while the check ran.
    for start, there, end in checks:
        assert there or any(start <= r <= end for r in removed), (start, end, removed)
    gaps = sorted(b[0] - a[0] for a, b in zip(checks, checks[1:]))
    assert len(gaps) >= 6, gaps
    assert gaps[len(gaps) // 2] < 0.35, gaps                       # the cadence
    assert max(waits) < 1.5, waits                                 # the ceiling


def test_stop_waits_for_the_check_in_progress(lock_dir, monkeypatch):
    """stop() joins the keeper: close() must not close the lock fd while a check is using it."""
    import threading
    keeper = bridge_cli._Rendezvous("/dev/null", None, None)
    inside, release, finished = threading.Event(), threading.Event(), []

    def slow_ok():
        inside.set()
        release.wait(5)
        finished.append(time.monotonic())
        return True
    monkeypatch.setattr(keeper, "ok", slow_ok)
    keeper.watch(lambda: None)
    assert inside.wait(2)
    stopped = []
    t = threading.Thread(target=lambda: (keeper.stop(), stopped.append(time.monotonic())))
    t.start()
    time.sleep(0.2)
    assert not stopped, "stop() returned while a check was still running"
    release.set()
    t.join(5)
    assert stopped and finished and finished[0] <= stopped[0]


def test_close_twice_closes_the_lock_once(pty_line, lock_dir):
    """A second close() (the clean-up's, then main()'s) does nothing: closing the fd number again
    could close a file opened since under the same number."""
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir)
    keeper = bridge_cli._Rendezvous(path, None, fd, lock_dir)
    keeper.close()
    reused = os.open(os.devnull, os.O_RDONLY)
    try:
        keeper.lock_fd = reused                      # what a careless second close would close
        keeper.close()
        os.fstat(reused)                             # still open
    finally:
        os.close(reused)


def test_the_clean_up_stops_the_keeper_before_it_retires_the_announce_file(tmp_path):
    """Nothing is re-announced once the clean-up has begun: a keeper still running after the file
    is retired would write back a registration naming a pid about to exit."""
    order = []

    class Keeper:
        def stop(self):
            order.append("keeper.stop")

        def close(self):
            order.append("keeper.close")

    class Closes:
        def __init__(self, name):
            self.name = name

        def close(self):
            order.append(f"{self.name}.close")
    announce = tmp_path / "a.json"
    announce.write_text(json.dumps({"port": 1, "pid": os.getpid()}))
    real_retire = bridge_cli._retire_announce

    def retire(path):
        order.append("retire")
        real_retire(path)
    bridge_cli._retire_announce, saved = retire, bridge_cli._retire_announce
    try:
        bridge_cli._clean_up(Closes("server"), Closes("medium"), Keeper(), str(announce), None)
    finally:
        bridge_cli._retire_announce = saved
    assert order == ["keeper.stop", "server.close", "medium.close", "retire", "keeper.close"], order
    assert not announce.exists()


def test_the_same_announce_failure_after_a_recovery_is_said_again(tmp_path, capsys, monkeypatch):
    """Said once per failure, not once per process: fail, recover, fail the same way again."""
    keeper = bridge_cli._Rendezvous("/dev/null", str(tmp_path / "rt" / "a.json"), None)
    keeper.port, keeper.token = 41000, "t" * 32
    failing = {"on": True}
    real = bridge_cli._write_announce

    def write(path, port, token):
        if failing["on"]:
            raise OSError(28, "No space left on device")
        real(path, port, token)
    monkeypatch.setattr(bridge_cli, "_write_announce", write)
    for state in (True, True, False, True, True):
        failing["on"] = state
        assert keeper.ok()
        if not state:
            (tmp_path / "rt" / "a.json").unlink()   # written; removed again, so it is rewritten
    assert capsys.readouterr().err.count("No space left on device") == 2


def test_a_lock_file_holding_json_that_is_not_an_object_still_words_a_refusal(pty_line, lock_dir):
    """The holder's words are read only to word the refusal: a JSON list there (a file written by
    something else) must give the generic refusal, not an AttributeError traceback."""
    import fcntl
    path, _, _ = pty_line
    lock = bridge_cli._device_lock_path(path, lock_dir)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(fd, b'[1, "x"]')
        with pytest.raises(bridge_cli.DeviceBusy) as ei:
            bridge_cli._hold_device_lock("serial", path, lock_dir)
        assert "already served by another probe bridge" in str(ei.value)
    finally:
        os.close(fd)


def test_an_interrupt_between_two_sessions_stops_the_idle_loop_at_once():
    """interrupt() shuts the listening socket too: an idle loop returns at once, not at the end of
    its half-second accept wait."""
    import threading
    from espilon_probe.bridges.server import BridgeServer
    server = BridgeServer(_StreamMedium())
    server.bind()
    done = threading.Event()
    t = threading.Thread(target=lambda: (server.serve_forever(), done.set()), daemon=True)
    t.start()
    try:
        time.sleep(0.1)                              # inside its first accept wait
        t0 = time.monotonic()
        server.interrupt()
        assert done.wait(2.0)
        assert time.monotonic() - t0 < 0.25
    finally:
        server.close()


def test_an_interrupt_stops_the_idle_loop_at_once_where_a_listener_cannot_be_shut_down():
    """macOS refuses shutdown() on a listening socket (ENOTCONN) and leaves an accept wait asleep:
    the 1.0.0 ci-macos run measured 0.33 s for the test above, the end of the accept wait. Here
    the listener refuses it on every host, as there, and the loop must still return at once."""
    import errno
    import threading
    from espilon_probe.bridges.server import BridgeServer
    server = BridgeServer(_StreamMedium())
    server.bind()
    real = server._srv

    class NoShutdown:
        def __getattr__(self, name):
            return getattr(real, name)

        def shutdown(self, how):
            raise OSError(errno.ENOTCONN, os.strerror(errno.ENOTCONN))
    server._srv = NoShutdown()
    done = threading.Event()
    t = threading.Thread(target=lambda: (server.serve_forever(), done.set()), daemon=True)
    t.start()
    try:
        time.sleep(0.1)                              # inside its first accept wait
        t0 = time.monotonic()
        server.interrupt()
        assert done.wait(2.0)
        assert time.monotonic() - t0 < 0.25
    finally:
        server.close()
        real.close()


def test_a_connection_accepted_as_interrupt_runs_is_closed_unserved():
    """The accept/interrupt race: interrupt() lands after accept() returned and before the
    connection is published, so it cannot shut that connection down. serve_forever must see it
    and close the connection without serving a byte of it."""
    import threading
    from espilon_probe.bridges.server import BridgeServer
    server = BridgeServer(_StreamMedium())
    port = server.bind()
    real = server._srv

    class InterruptOnAccept:
        def __getattr__(self, name):
            return getattr(real, name)

        def accept(self):
            pair = real.accept()
            server.interrupt()                       # before serve_forever publishes it
            return pair
    server._srv = InterruptOnAccept()
    done = threading.Event()
    t = threading.Thread(target=lambda: (server.serve_forever(), done.set()), daemon=True)
    t.start()
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        w, r = sock.makefile("wb"), sock.makefile("rb")
        from espilon_probe.core import wire
        wire.send(w, wire.hello())
        sock.settimeout(3.0)
        try:
            first = r.read(1)
        except ConnectionResetError:
            first = b""                              # closed with our HELLO unread: a reset
        assert first == b"", "a connection accepted after interrupt() was served"
        assert done.wait(2.0)
    finally:
        sock.close()
        real.close()


class _StreamMedium:
    shape = "stream"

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
        pass
