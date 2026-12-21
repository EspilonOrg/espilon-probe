"""Ctrl-C (SIGINT) stops a bridge the way SIGTERM does: one line, exit 130, the clean-up whole.

The rc4 review (2.2): the one-shot SIGTERM handler of rc4 left SIGINT, the signal a person sends,
with Python's default. Every Ctrl-C on a bridge run by hand printed a twenty-line KeyboardInterrupt
traceback and exited -2; two SIGINTs a few milliseconds apart left the announce file behind in
192 runs of 200 and wedged one bridge for good inside its clean-up, the rc3 deadlock through the
other signal. SIGINT now goes through the same one-shot handler: the first SIGTERM or SIGINT
exits through the clean-up, every later one of either does nothing.

The same review (2.1): 3 runs in 300 of a double SIGTERM ended by the signal (-15), the second
SIGTERM landing after the clean-up had given SIGTERM its default handler back. Leaving the spent
Python handler in place is not enough (measured: 1 in 300 still -15, 4 in 300 -2): the interpreter
puts SIG_DFL back for every signal with a Python handler as it shuts down. The command now ignores
both signals once its clean-up is over, until the process exits; an in-process caller of `_serve`
still gets its own handlers back.

Every bridge here runs on a pty, with the suite's own lock directory (tests/conftest.py).
"""

import argparse
import os
import random
import signal
import subprocess
import sys
import threading
import time

import pytest

from espilon_probe.bridges import cli as bridge_cli

from _host import needs_posix_signals, needs_pty

pytestmark = [needs_pty, needs_posix_signals]

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

RUNS = 300
BATCH = 10
GAP_MAX = 0.003         # the second signal comes 0 to 3 ms after the first


def _sigint_default() -> None:
    """In the child, before exec: SIGINT back to its default (a background job of a shell starts
    with it ignored, and a bridge keeps ignoring an inherited SIG_IGN, as it should)."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def _sigint_ignored() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _start(tmp_path, n, preexec=_sigint_default):
    master, slave = os.openpty()
    endpoint = os.ttyname(slave)
    announce = tmp_path / f"a{n}.json"
    proc = subprocess.Popen(
        [sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial", "--endpoint",
         endpoint, "--announce", str(announce), "--idle-timeout", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=preexec,
        env={**os.environ, "PYTHONPATH": SRC + os.pathsep + os.environ.get("PYTHONPATH", "")})
    return proc, master, slave, endpoint, announce


def _ready(proc):
    line = proc.stdout.readline().decode()
    assert line.startswith(bridge_cli.READY_PREFIX), (line, proc.stderr.read().decode()[-400:]
                                                      if proc.poll() is not None else "")


def _end(started):
    for proc, master, slave, *_ in started:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        proc.stderr.close()
        os.close(master)
        os.close(slave)


def _lock_is_free(endpoint):
    import fcntl
    fd = os.open(bridge_cli._device_lock_path(endpoint), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def test_ctrl_c_says_interrupted_in_one_line_and_exits_130(tmp_path):
    started = [_start(tmp_path, 0)]
    proc, _, _, endpoint, announce = started[0]
    try:
        _ready(proc)
        assert announce.exists()
        proc.send_signal(signal.SIGINT)
        rc = proc.wait(timeout=10)
        err = proc.stderr.read().decode(errors="replace")
    finally:
        _end(started)
    assert rc == bridge_cli.INTERRUPTED == 130, (rc, err)
    assert err == "probe-bridge: interrupted\n", err
    assert not announce.exists(), "the clean-up did not run"
    assert _lock_is_free(endpoint)


def _double(proc, first, second, gap):
    try:
        os.kill(proc.pid, first)
        if gap:
            time.sleep(gap)
        os.kill(proc.pid, second)
    except ProcessLookupError:
        pass


def _hammer(tmp_path, runs, pick):
    """`runs` bridges, BATCH at a time, each sent the two signals `pick(rng)` returns 0 to 3 ms
    apart. Returns what was found wrong and the exit statuses."""
    rng = random.Random(0x5161)
    hung, left, locked, codes, tracebacks = [], [], [], {}, []
    for batch in range(runs // BATCH):
        started = [_start(tmp_path, batch * BATCH + i) for i in range(BATCH)]
        try:
            for proc, *_ in started:
                _ready(proc)
            threads = [threading.Thread(target=_double, args=(
                proc, *pick(rng), rng.choice((0.0, rng.uniform(0, GAP_MAX)))))
                for proc, *_ in started]
            time.sleep(rng.uniform(0, 0.05))
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            for proc, master, slave, endpoint, announce in started:
                try:
                    rc = proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    hung.append(proc.pid)
                    continue
                codes[rc] = codes.get(rc, 0) + 1
                err = proc.stderr.read().decode(errors="replace")
                if "Traceback" in err or err.count("\n") > 1:
                    tracebacks.append(err[-600:])
                if announce.exists():
                    left.append(str(announce))
                    announce.unlink()
                if not _lock_is_free(endpoint):
                    locked.append(endpoint)
        finally:
            _end(started)
    assert not hung, f"{len(hung)} of {runs} bridges still alive 10 s after two signals"
    assert not left, f"{len(left)} of {runs} bridges left their registration behind"
    assert not locked, f"{len(locked)} device locks still held after the bridge exited"
    assert not tracebacks, tracebacks[0]
    return codes


def test_two_sigints_0_to_3_ms_apart_never_hang_and_leave_nothing(tmp_path):
    codes = _hammer(tmp_path, RUNS, lambda rng: (signal.SIGINT, signal.SIGINT))
    assert codes == {130: RUNS}, codes


def test_a_sigint_and_a_sigterm_together_stop_the_bridge_once(tmp_path):
    """One of the two decides the status (130 or 0), the other does nothing. Which one is not the
    order they were sent in: two different signals pending at once run their handlers in signal
    number order, SIGINT first."""
    codes = _hammer(tmp_path, 60, lambda rng: rng.choice(((signal.SIGINT, signal.SIGTERM),
                                                          (signal.SIGTERM, signal.SIGINT))))
    assert set(codes) <= {0, 130} and sum(codes.values()) == 60, codes


def test_a_bridge_started_with_sigint_ignored_keeps_ignoring_it(tmp_path):
    """`probe-bridge ... &` in a script, or under nohup: SIGINT is ignored, and stays so."""
    started = [_start(tmp_path, 0, preexec=_sigint_ignored)]
    proc, _, _, _, announce = started[0]
    try:
        _ready(proc)
        proc.send_signal(signal.SIGINT)
        time.sleep(0.5)
        assert proc.poll() is None, "an ignored SIGINT stopped the bridge"
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
    finally:
        _end(started)
    assert not announce.exists()


# --- the handlers after the bridge is done --------------------------------------------------------

class _QuietLine:
    """The least a stream medium needs to be served: nothing comes, everything is taken."""
    shape = "stream"

    def open(self):
        pass

    def close(self):
        pass

    def caps(self):
        return {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream",
                "meta": {}}

    def apply_config(self, config):
        pass

    def peek(self):
        return b""

    def consume(self, n):
        pass

    def write(self, data):
        pass


def _args(**kw):
    base = dict(announce=None, allow_remote=False, listen="127.0.0.1:0", idle_timeout=0.2)
    base.update(kw)
    return argparse.Namespace(**base)


def _sentinel_handlers():
    """Install two recognisable handlers for SIGTERM and SIGINT; return them and the originals."""
    def term(signum, frame):
        pass

    def intr(signum, frame):
        pass
    originals = (signal.signal(signal.SIGTERM, term), signal.signal(signal.SIGINT, intr))
    return (term, intr), originals


def test_an_in_process_caller_of_serve_gets_its_handlers_back():
    (term, intr), originals = _sentinel_handlers()
    try:
        assert bridge_cli._serve(_args(), _QuietLine(), "127.0.0.1", 0) == 0
        assert signal.getsignal(signal.SIGTERM) is term
        assert signal.getsignal(signal.SIGINT) is intr
    finally:
        signal.signal(signal.SIGTERM, originals[0])
        signal.signal(signal.SIGINT, originals[1])


def test_the_command_ignores_both_signals_once_its_clean_up_is_over(capsys):
    """main() is the process's entry point and returns only to exit: given back, the default
    SIGTERM would end a bridge a late second SIGTERM reaches by the signal (-15) instead of with
    its status, the review's 3 in 300."""
    master, slave = os.openpty()
    (term, intr), originals = _sentinel_handlers()
    try:
        assert bridge_cli.main(["--medium", "serial", "--endpoint", os.ttyname(slave),
                                "--idle-timeout", "0.2"]) == 0
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, originals[0])
        signal.signal(signal.SIGINT, originals[1])
        os.close(master)
        os.close(slave)


def test_a_keyboard_interrupt_before_the_handler_is_one_line_and_130(monkeypatch, capsys):
    """A Ctrl-C while the line opens, before the handler is in place, is a KeyboardInterrupt."""
    def interrupted(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(bridge_cli, "_make_medium", interrupted)
    try:
        rc = bridge_cli.main(["--medium", "serial", "--endpoint", "/dev/null"])
    except KeyboardInterrupt:
        # Caught here: escaping, it would abort the whole pytest session (the rc5 review's nokbi
        # mutant stopped the run at "18 passed" with no FAILED line), not fail this one test.
        pytest.fail("a KeyboardInterrupt escaped main()")
    assert rc == 130
    assert capsys.readouterr().err == "probe-bridge: interrupted\n"


def test_the_handler_is_one_shot_across_both_signals():
    handler, disarm, _ = bridge_cli._stop_once()
    with pytest.raises(SystemExit) as e:
        handler(signal.SIGINT, None)
    assert e.value.code == 130
    assert handler(signal.SIGTERM, None) is None
    assert handler(signal.SIGINT, None) is None
    handler, disarm, _ = bridge_cli._stop_once()
    with pytest.raises(SystemExit) as e:
        handler(signal.SIGTERM, None)
    assert e.value.code == 0
    handler, disarm, _ = bridge_cli._stop_once()
    disarm()
    assert handler(signal.SIGINT, None) is None


def test_a_signal_while_deferred_raises_once_the_body_has_run():
    for signum, status in ((signal.SIGTERM, 0), (signal.SIGINT, 130)):
        handler, disarm, deferred = bridge_cli._stop_once()
        ran = []
        with pytest.raises(SystemExit) as e:
            with deferred():
                assert handler(signum, None) is None     # noted, not raised
                assert handler(signal.SIGTERM, None) is None
                ran.append(True)
        assert ran == [True]
        assert e.value.code == status                    # the first one noted
        assert handler(signum, None) is None             # still one-shot afterwards
    handler, disarm, deferred = bridge_cli._stop_once()
    with deferred():
        pass                                             # nothing noted: nothing raised
    with pytest.raises(SystemExit):
        handler(signal.SIGTERM, None)                    # and armed as before
