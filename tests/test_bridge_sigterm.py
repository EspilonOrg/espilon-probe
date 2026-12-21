"""A `probe-bridge` stopped by SIGTERM exits cleanly: its `--announce` file is removed.

`--announce` promises "removed on exit", and the auto-spawned daemon of `--backend serial` uses that
same file as its rendezvous. SIGTERM is how a daemon is normally stopped (`kill`, systemd, the test
teardown), and Python's default for it ends the process without running `finally`, so the file used
to stay behind: a stale rendezvous naming a dead PID and a port anyone may now hold. Both paths are
covered: a `probe-bridge` started by hand, and the daemon the client spawns itself.
"""

import glob
import json
import os
import re
try:
    import pty
except ImportError:          # no pty off POSIX: the tests that need one are marked
    pty = None
import signal
import subprocess
import sys
import time

from espilon_probe.backends.serial import SerialBackend
from espilon_probe.bridges.cli import READY_PREFIX

from _host import needs_posix_signals, needs_pty

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


def _wait(pred, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def _pty():
    master, slave = pty.openpty()
    return master, slave, os.ttyname(slave)


@needs_pty
@needs_posix_signals
def test_sigterm_removes_the_announce_file(tmp_path):
    master, slave, endpoint = _pty()
    announce = tmp_path / "run" / "x.json"
    announce.parent.mkdir()
    env = {**os.environ, "PYTHONPATH": SRC}
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", endpoint, "--announce", str(announce),
                             "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        assert _wait(announce.exists), proc.stderr.read1(4096) if proc.poll() is not None else ""
        info = json.loads(announce.read_text())
        assert info["pid"] == proc.pid
        assert re.fullmatch(r"[0-9a-f]{32}", info["token"]), info   # the session token, 128 bits
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
        os.close(slave)
    assert not announce.exists(), "SIGTERM left the --announce file behind"
    assert rc == 0, rc                                  # a normal exit, not death by signal


@needs_pty
@needs_posix_signals
def test_sigterm_removes_the_auto_spawned_daemon_rendezvous(probe_runtime):
    master, slave, endpoint = _pty()
    try:
        b = SerialBackend(endpoint)
        b.open()
        b.close()
        infos = glob.glob(str(probe_runtime / "espilon-probe" / "*.json"))
        assert len(infos) == 1, infos
        pid = json.loads(open(infos[0], encoding="utf-8").read())["pid"]
        os.kill(pid, signal.SIGTERM)
        _, status = os.waitpid(pid, 0)                  # the daemon is our child: reap it
        assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status
        assert not os.path.exists(infos[0]), "SIGTERM left the daemon rendezvous behind"
    finally:
        os.close(master)
        os.close(slave)


_SLOW_CLOSE = '''
import sys, time
from espilon_probe.bridges.media import serial as m
orig = m.SerialMedium.close
def slow(self):
    time.sleep(1.5)        # as hci's disconnect wait can
    orig(self)
m.SerialMedium.close = slow
from espilon_probe.bridges.cli import main
raise SystemExit(main(sys.argv[1:]))
'''


def _spawn(cmd_head, endpoint, announce):
    env = {**os.environ, "PYTHONPATH": SRC}
    return subprocess.Popen(cmd_head + ["--medium", "serial", "--endpoint", endpoint,
                                        "--announce", str(announce), "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


@needs_pty
@needs_posix_signals
def test_a_second_sigterm_during_cleanup_does_not_skip_it(tmp_path):
    master, slave, endpoint = _pty()
    wrapper = tmp_path / "slow_close.py"
    wrapper.write_text(_SLOW_CLOSE)
    announce = tmp_path / "double.json"
    proc = _spawn([sys.executable, str(wrapper)], endpoint, announce)
    try:
        # Serving (the ready line comes after the announce and the keeper's start), so the first
        # SIGTERM tests the clean-up, not the start: a signal at the announce is
        # tests/test_bridge_start_race.py.
        line = proc.stdout.readline().decode()
        assert line.startswith(READY_PREFIX), (line, proc.stderr.read().decode()[-400:]
                                               if proc.poll() is not None else "")
        assert announce.exists()
        proc.send_signal(signal.SIGTERM)
        time.sleep(0.4)                              # inside the slow medium close
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
        os.close(slave)
    assert not announce.exists(), "a second SIGTERM cut the cleanup short"
    assert rc == 0, (rc, proc.stderr.read().decode()[-400:])


@needs_pty
@needs_posix_signals
def test_an_announce_file_now_owned_by_another_daemon_is_left_alone(tmp_path):
    """The file is a rendezvous: once another daemon has published itself there, removing it on
    the way out would hide a live daemon and let a launcher spawn a second one."""
    master, slave, endpoint = _pty()
    announce = tmp_path / "own.json"
    proc = _spawn([sys.executable, "-m", "espilon_probe.bridges"], endpoint, announce)
    try:
        assert _wait(announce.exists)
        other = {"port": 1, "pid": os.getpid()}
        announce.write_text(json.dumps(other))       # "daemon B" took the rendezvous over
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
        os.close(slave)
    assert announce.exists() and json.loads(announce.read_text()) == other
