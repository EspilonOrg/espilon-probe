"""A SIGTERM or a Ctrl-C that comes the moment a bridge announces itself still exits through its
clean-up: status 0 (130 for SIGINT), no traceback, the announce file removed.

The stop handler is armed before the announce file is written, and the keeper thread (which keeps
the lock and the announce file in place) starts just after. On 1.0.0rc6 a signal landing in that
window raised inside `Thread.start()`; the clean-up then joined a thread that never said it was
running, Python refused ("cannot join thread before it is started"), and the rest of the clean-up
was skipped: a traceback, exit 1, the announce file left naming a dead pid (4 runs in 60 on an idle
host, 41 in 60 under load; the rc6 review, 2.7). 1.0.0rc7 made the keeper say itself whether it
runs, under a lock that `stop()` takes too, so the clean-up no longer joins a thread that never
started. That closed half of it: `Thread.start()` waits on a `threading.Condition`, and a signal
whose handler raises between `Condition.wait()` releasing its lock and taking it back still ended
in `RuntimeError: release unlocked lock`, exit 1 (the rc7 review, 2.2; about one run in ten of the
load test below). Since 1.0.0rc8 the handler only takes note while the keeper starts, and raises
once it has started.

The tests: a signal sent just before or just after the keeper's start; a signal whose handler runs
right after `Condition.wait()` released its lock inside that start, the signal sent to the process
or to the line's reader thread (where the kernel delivers it when the main thread blocks it, which
is why blocking the signals around the start is not the fix); and the rc6 reviewer's repro, a
SIGTERM sent the moment the announce file appears, 50 times on a host whose every CPU is kept busy.
Every bridge runs on a pty, with the suite's own lock directory.
"""

import os
import signal
import subprocess
import sys
import time

import pytest

from _host import needs_posix_signals, needs_pty

pytestmark = [needs_pty, needs_posix_signals]

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

RUNS = 50

# A bridge whose keeper thread gets a signal sent to the bridge itself, either just before
# Thread.start() runs (the signal's handler then raises inside the keeper's start) or just after.
_SIGNAL_AT_KEEPER_START = '''
import os, signal, sys, threading
SIG, WHEN = getattr(signal, sys.argv[1]), sys.argv[2]
real_start = threading.Thread.start
def start(self):
    if self.name != "probe-bridge-keeper":
        return real_start(self)
    if WHEN == "before":
        os.kill(os.getpid(), SIG)
    real_start(self)
    if WHEN == "after":
        os.kill(os.getpid(), SIG)
threading.Thread.start = start
from espilon_probe.bridges.cli import main
raise SystemExit(main(sys.argv[3:]))
'''


# A bridge whose main thread gets the signal's handler run at the one point that broke 1.0.0rc7:
# inside the keeper's Thread.start(), right after Condition.wait() released its lock and before
# it takes it back. The signal goes to the process (`proc`) or to the serial line's reader thread
# (`reader`); the short sleep lets the reader take it, then the handler runs at the main thread's
# next bytecode, still in that window. "WINDOW REACHED" on stderr proves the point was reached.
_SIGNAL_INSIDE_CONDITION_WAIT = '''
import os, signal, sys, threading, time
SIG, TO = getattr(signal, sys.argv[1]), sys.argv[2]
real_start = threading.Thread.start
real_release_save = threading.Condition._release_save
armed = []
def release_save(self):
    saved = real_release_save(self)
    if armed and threading.current_thread() is threading.main_thread():
        armed.clear()
        sys.stderr.write("WINDOW REACHED\\n")
        sys.stderr.flush()
        if TO == "proc":
            os.kill(os.getpid(), SIG)
        else:
            reader = [t for t in threading.enumerate() if t.name == "serial-rx"][0]
            signal.pthread_kill(reader.ident, SIG)
        time.sleep(0.05)
    return saved
threading.Condition._release_save = release_save
def start(self):
    if self.name == "probe-bridge-keeper":
        armed.append(True)
    return real_start(self)
threading.Thread.start = start
from espilon_probe.bridges.cli import main
raise SystemExit(main(sys.argv[3:]))
'''


def _env():
    return {**os.environ, "PYTHONPATH": SRC + os.pathsep + os.environ.get("PYTHONPATH", "")}


def _sigint_default():
    """In the child: SIGINT at its default, as in a terminal (a suite run in the background inherits
    it ignored, and a bridge keeps ignoring an inherited SIG_IGN, as it should)."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def _bridge(head, endpoint, announce):
    return subprocess.Popen(head + ["--medium", "serial", "--endpoint", endpoint, "--announce",
                                    str(announce), "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_env(),
                            preexec_fn=_sigint_default)


def _end(proc, timeout=20):
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return None, err.decode(errors="replace")
    return proc.returncode, err.decode(errors="replace")


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("sig,status", [("SIGTERM", 0), ("SIGINT", 130)])
def test_a_signal_at_the_keeper_start_exits_through_the_clean_up(tmp_path, sig, status, when):
    wrapper = tmp_path / "signal_at_keeper_start.py"
    wrapper.write_text(_SIGNAL_AT_KEEPER_START)
    master, slave = os.openpty()
    announce = tmp_path / "a.json"
    try:
        proc = _bridge([sys.executable, str(wrapper), sig, when], os.ttyname(slave), announce)
        rc, err = _end(proc)
    finally:
        os.close(master)
        os.close(slave)
    assert "Traceback" not in err, err
    assert rc == status, (rc, err[-600:])
    assert not announce.exists(), "the clean-up was skipped: the announce file is left"


@pytest.mark.parametrize("to", ["proc", "reader"])
@pytest.mark.parametrize("sig,status", [("SIGTERM", 0), ("SIGINT", 130)])
def test_a_signal_inside_the_keepers_condition_wait_exits_through_the_clean_up(tmp_path, sig,
                                                                                status, to):
    wrapper = tmp_path / "signal_inside_condition_wait.py"
    wrapper.write_text(_SIGNAL_INSIDE_CONDITION_WAIT)
    master, slave = os.openpty()
    announce = tmp_path / "a.json"
    try:
        proc = _bridge([sys.executable, str(wrapper), sig, to], os.ttyname(slave), announce)
        rc, err = _end(proc)
    finally:
        os.close(master)
        os.close(slave)
    assert "WINDOW REACHED" in err, ("the wrapper never reached Condition.wait inside the "
                                     "keeper's start: this test checks nothing", err[-600:])
    assert "Traceback" not in err, err
    assert rc == status, (rc, err[-600:])
    assert not announce.exists(), "the clean-up was skipped: the announce file is left"


def _hogs():
    """One busy process per CPU, so the bridge's main thread is preempted at random points."""
    return [subprocess.Popen([sys.executable, "-c", "while True: pass"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(os.cpu_count() or 2)]


def test_a_sigterm_the_moment_the_announce_appears_under_load(tmp_path):
    hogs = _hogs()
    failures = []
    try:
        for i in range(RUNS):
            master, slave = os.openpty()
            announce = tmp_path / f"a{i}.json"
            try:
                proc = _bridge([sys.executable, "-m", "espilon_probe.bridges"], os.ttyname(slave),
                               announce)
                deadline = time.monotonic() + 30
                while not announce.exists() and proc.poll() is None \
                        and time.monotonic() < deadline:
                    time.sleep(0.001)
                if proc.poll() is None:
                    proc.send_signal(signal.SIGTERM)
                rc, err = _end(proc)
            finally:
                os.close(master)
                os.close(slave)
            left = announce.exists()
            if rc != 0 or left or "Traceback" in err:
                failures.append(f"run {i}: rc {rc}, announce left {left}, stderr {err[-400:]!r}")
            if left:
                announce.unlink()
    finally:
        for h in hogs:
            h.kill()
        for h in hogs:
            h.wait()
    assert not failures, (f"{len(failures)} of {RUNS} runs, the first ones:\n"
                          + "\n".join(failures[:3]))
