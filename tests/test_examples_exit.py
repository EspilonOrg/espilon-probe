"""The two example targets stop the way probe-bridge does: one line and an exit status.

Each one refuses a remote address without --allow-remote (exit 2, nothing listens), warns on stderr
when it does listen beyond loopback, and exits 1 with one line on a busy port, an address that does
not resolve, or Ctrl-C, never with a traceback. Run as separate processes, as a user runs them.
"""

import importlib.util
import os
import pathlib
import select
import signal
import socket
import subprocess
import sys
import time

import pytest

from _host import needs_posix_signals, needs_select_on_pipes

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
EXAMPLES = {name: ROOT / "src" / "espilon_probe" / "examples" / f"{name}.py"
            for name in ("toy_target", "can_target")}
ENV = {**os.environ, "PYTHONPATH": str(SRC)}


_STARTED = []


def _kill_all():
    """Kill and reap every example process started so far."""
    while _STARTED:
        proc = _STARTED.pop()
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()


@pytest.fixture(autouse=True)
def _kill_what_we_started():
    """Every example process a test starts is killed when the test ends, passed, failed or timed
    out: none is left listening (on 0.0.0.0 in some tests)."""
    yield
    _kill_all()


def _default_sigint() -> None:
    """In the child, before exec: SIGINT back to its default. A background job of a shell starts
    with SIGINT ignored (POSIX), Python keeps an inherited SIG_IGN, and the example would then
    ignore the Ctrl-C a test sends it: the suite run as `make check &` failed every Ctrl-C test."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def _start(name, *args):
    extra = {"preexec_fn": _default_sigint} if os.name == "posix" else {}
    proc = subprocess.Popen([sys.executable, str(EXAMPLES[name]), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=ENV, **extra)
    _STARTED.append(proc)
    return proc


@pytest.mark.parametrize("name", EXAMPLES)
def test_a_remote_address_is_refused_without_allow_remote(name):
    proc = _start(name, "--listen", "0.0.0.0:0")
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == 2 and out == b"", (out, err)
    assert b"not a loopback address" in err and b"Traceback" not in err


@pytest.mark.parametrize("name", EXAMPLES)
@needs_select_on_pipes
@needs_posix_signals
def test_listening_beyond_loopback_warns(name):
    proc = _start(name, "--listen", "0.0.0.0:0", "--allow-remote")
    line = proc.stdout.readline().decode()
    assert line.startswith("PROBE_BRIDGE_LISTENING"), line
    # The warning is written before the ready line, so it is already there once the line is read
    # (it used to follow it, and a SIGTERM sent on the line could beat it: a flaky run).
    assert select.select([proc.stderr], [], [], 0)[0], "no warning by the time the target is ready"
    proc.send_signal(signal.SIGTERM)
    _, err = proc.communicate(timeout=30)
    assert b"warning: listening on 0.0.0.0" in err and b"no authentication" in err, err


@pytest.mark.parametrize("name", EXAMPLES)
@needs_posix_signals
def test_loopback_does_not_warn(name):
    proc = _start(name, "--listen", "127.0.0.1:0")
    assert proc.stdout.readline().startswith(b"PROBE_BRIDGE_LISTENING")
    proc.send_signal(signal.SIGTERM)
    _, err = proc.communicate(timeout=30)
    assert proc.returncode == 0 and b"warning" not in err, err


@pytest.mark.parametrize("name", EXAMPLES)
def test_a_busy_port_is_one_line_and_exit_1(name):
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        proc = _start(name, "--listen", f"127.0.0.1:{port}")
        _, err = proc.communicate(timeout=30)
    finally:
        holder.close()
    assert proc.returncode == 1, err
    assert err.decode().startswith(f"{name}: cannot listen on 127.0.0.1:{port}:"), err
    assert b"Traceback" not in err


@pytest.mark.parametrize("name", EXAMPLES)
def test_an_address_that_does_not_resolve_is_one_line_and_exit_1(name):
    proc = _start(name, "--listen", "no-such-host.invalid:0", "--allow-remote")
    _, err = proc.communicate(timeout=60)
    assert proc.returncode == 1 and err.decode().startswith(f"{name}: cannot resolve"), err
    assert b"Traceback" not in err


@pytest.mark.parametrize("name", EXAMPLES)
@needs_posix_signals
def test_ctrl_c_is_one_line_and_exit_130(name):
    proc = _start(name, "--listen", "127.0.0.1:0")
    assert proc.stdout.readline().startswith(b"PROBE_BRIDGE_LISTENING")
    proc.send_signal(signal.SIGINT)
    _, err = proc.communicate(timeout=30)
    assert proc.returncode == 130 and err.decode().strip() == f"{name}: interrupted", err


@pytest.mark.parametrize("name", EXAMPLES)
@pytest.mark.parametrize("listen", ["[::1]:0", "::1:0", "[::]:41000"])
def test_an_ipv6_address_is_refused_like_probe_bridge(name, listen):
    proc = _start(name, "--listen", listen, "--allow-remote")
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == 2 and out == b"", (out, err)
    assert b"IPv6 is not supported" in err and b"Traceback" not in err, err


def test_the_teardown_kills_what_a_failing_test_left_running():
    proc = _start("toy_target", "--listen", "127.0.0.1:0")
    assert proc.stdout.readline().startswith(b"PROBE_BRIDGE_LISTENING")
    _kill_all()                                       # what the fixture runs after any test
    assert proc.poll() is not None and _STARTED == []
