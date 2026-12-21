"""Two SIGTERMs close together never wedge a bridge nor cut its clean-up short.

systemd's stop sequence and an impatient `kill` send a second SIGTERM while the first one's
clean-up runs. On 1.0.0rc3 the second one, landing 0 to 3 ms after the first, raised inside the
clean-up: about one bridge in ten left its announce file behind (a registration naming a dead pid),
and about one in 250 raised inside the keeper's Event lock and hung for good, holding the device,
its lock and a listening socket nobody answered (the rc3 review, e5 / e5b / e9). The handler is now
one-shot: the first SIGTERM exits through the clean-up, every later one does nothing.

Every bridge here runs on a pty, with the suite's own lock directory (tests/conftest.py).
"""

import os
import random
import signal
import subprocess
import sys
import threading
import time

from espilon_probe.bridges import cli as bridge_cli

from _host import needs_posix_signals, needs_pty

pytestmark = [needs_pty, needs_posix_signals]

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

RUNS = 300              # the rc3 hang came about once in 250 runs; a cut clean-up once in ten
BATCH = 10              # bridges stopped at the same time, each on its own pty
GAP_MAX = 0.003         # the second SIGTERM comes 0 to 3 ms after the first


def _start(tmp_path, n):
    master, slave = os.openpty()
    endpoint = os.ttyname(slave)
    announce = tmp_path / f"a{n}.json"
    proc = subprocess.Popen(
        [sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial", "--endpoint",
         endpoint, "--announce", str(announce), "--idle-timeout", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": SRC + os.pathsep + os.environ.get("PYTHONPATH", "")})
    return proc, master, slave, endpoint, announce


def _ready(proc):
    line = proc.stdout.readline().decode()
    assert line.startswith(bridge_cli.READY_PREFIX), (line, proc.stderr.read().decode()[-400:]
                                                      if proc.poll() is not None else "")


def _double_term(proc, gap):
    try:
        os.kill(proc.pid, signal.SIGTERM)
        if gap:
            time.sleep(gap)
        os.kill(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


def _lock_is_free(endpoint):
    import fcntl                        # POSIX only, as every test of this file
    fd = os.open(bridge_cli._device_lock_path(endpoint), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def test_two_sigterms_0_to_3_ms_apart_never_hang_and_leave_nothing(tmp_path):
    rng = random.Random(0x5167)
    hung, left, locked, codes, tracebacks = [], [], [], {}, []
    for batch in range(RUNS // BATCH):
        started = [_start(tmp_path, batch * BATCH + i) for i in range(BATCH)]
        try:
            for proc, *_ in started:
                _ready(proc)
            # Each pair is fired from its own thread, so one bridge's gap does not wait on another.
            threads = [threading.Thread(target=_double_term,
                                        args=(proc, rng.choice((0.0, rng.uniform(0, GAP_MAX)))))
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
                if "Traceback" in err:
                    tracebacks.append(err[-600:])
                if announce.exists():
                    left.append(str(announce))
                    announce.unlink()
                if not _lock_is_free(endpoint):
                    locked.append(endpoint)
        finally:
            for proc, master, slave, *_ in started:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                proc.stderr.close()
                os.close(master)
                os.close(slave)
    assert not hung, f"{len(hung)} of {RUNS} bridges still alive 10 s after two SIGTERMs"
    assert not left, f"{len(left)} of {RUNS} bridges left their registration behind"
    assert not locked, f"{len(locked)} device locks still held after the bridge exited"
    assert not tracebacks, tracebacks[0]
    # Always 0: the spent handler stays until the process exits, so a second SIGTERM that lands
    # once the clean-up is over does nothing either (rc4 gave SIGTERM its default back there, and
    # 3 runs in 300 ended by the signal, -15).
    assert codes == {0: RUNS}, codes


_TERM_IN_CLEAN_UP = '''
import os, signal, sys
from espilon_probe.bridges import cli
real = cli._clean_up
def clean_up(*args):
    os.kill(os.getpid(), signal.SIGTERM)    # a first SIGTERM, as the clean-up starts
    real(*args)
cli._clean_up = clean_up
raise SystemExit(cli.main(sys.argv[1:]))
'''


def test_a_first_sigterm_during_a_natural_retirement_does_not_cut_the_clean_up(tmp_path):
    """The bridge retires on its own (idle timeout) and a SIGTERM lands as the clean-up starts:
    the handler is disarmed before the clean-up, so it runs to its end (the registration is
    removed, exit 0) instead of being cut short by a SystemExit raised inside it."""
    master, slave = os.openpty()
    wrapper = tmp_path / "term_in_clean_up.py"
    wrapper.write_text(_TERM_IN_CLEAN_UP)
    announce = tmp_path / "a.json"
    proc = subprocess.Popen([sys.executable, str(wrapper), "--medium", "serial", "--endpoint",
                             os.ttyname(slave), "--announce", str(announce), "--idle-timeout",
                             "0.5"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC + os.pathsep
                                 + os.environ.get("PYTHONPATH", "")})
    try:
        _ready(proc)
        rc = proc.wait(timeout=15)
        err = proc.stderr.read().decode(errors="replace")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        proc.stderr.close()
        os.close(master)
        os.close(slave)
    assert not announce.exists(), "the clean-up was cut short: the registration stayed"
    assert rc == 0 and "Traceback" not in err, (rc, err[-400:])
