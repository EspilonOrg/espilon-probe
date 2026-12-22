"""The accept loop ends only when it is asked to, and never spins.

The first wake-up for interrupt() on macOS (0c36883) waited with select.select([listener, wake]).
The review of fix/1.0.1-ci found two faults in it:

  - select() refuses a descriptor at or above FD_SETSIZE (1024) with ValueError, and the loop took
    any error of its wait for a stop: in a process that holds more than a thousand descriptors
    (an application that embeds the server, a test runner) serve_forever returned at once,
    without a word, and the next client met a handshake timeout. Now the wait is a selector and
    only interrupt() or close() end the loop; any other error of the wait or of accept() is
    raised, and probe-bridge says it in one line and exits 1.
  - the wake socket was never read, so one byte on it that interrupt() did not send (Windows
    emulates the pair over loopback TCP) left it ready for ever: a busy loop at 100 % CPU. Now it
    is drained, and an end whose other side is gone is dropped from the wait.

The loop's own iterations are counted through `liveness`, which it calls once per pass.
"""

import argparse
import errno
import os
import socket
import threading
import time

import pytest

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.bridges.server import BridgeServer

try:
    import resource
except ImportError:     # Windows
    resource = None


class _Medium:
    shape = "stream"

    def open(self):
        pass

    def close(self):
        pass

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


def _serving(server, **kw):
    out = {}

    def run():
        try:
            server.serve_forever(**kw)
        except BaseException as e:               # what the loop raised, for the test to read
            out["raised"] = e
        out["returned_at"] = time.monotonic()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


def _counting():
    passes = [0]

    def liveness():
        passes[0] += 1
        return True
    return passes, liveness


def _hold_fds_up_to(n):
    """Open the null device until a descriptor is at least `n`; return the ones opened."""
    held = []
    while True:
        fd = os.open(os.devnull, os.O_RDONLY)
        held.append(fd)
        if fd >= n:
            return held


_HIGH_FDS = pytest.mark.skipif(
    resource is None or resource.getrlimit(resource.RLIMIT_NOFILE)[1] < 1200,
    reason="needs a descriptor limit of at least 1200 (setrlimit, POSIX)")


@_HIGH_FDS
def test_a_listener_above_fd_setsize_serves():
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, 4096), hard))
    held = _hold_fds_up_to(1100)
    server = BridgeServer(_Medium())
    try:
        server.bind()
        assert server._srv.fileno() >= 1024              # beyond what select() takes
        t, out = _serving(server)
        time.sleep(0.3)
        assert t.is_alive(), out                         # 5145c3f: returned at once, nothing said
        b = VirtualBackend(f"tcp://127.0.0.1:{server._srv.getsockname()[1]}")
        b.open()
        assert b.capabilities().protocol == "uart"
        b.close()
        server.interrupt()
        t.join(2)
        assert not t.is_alive() and "raised" not in out, out
    finally:
        server.close()
        for fd in held:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


class _Listener:
    """The real listener, with accept() replaced: a stand-in for an error the host gives."""

    def __init__(self, real, accept):
        self._real, self.accept = real, accept

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_a_listener_that_cannot_accept_is_raised_not_taken_for_a_stop():
    server = BridgeServer(_Medium())
    server.bind()
    real = server._srv

    def emfile():
        real.accept()[0].close()
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
    server._srv = _Listener(real, emfile)
    t, out = _serving(server)
    try:
        socket.create_connection(real.getsockname(), timeout=5).close()
        t.join(3)
        assert not t.is_alive()
        assert isinstance(out.get("raised"), OSError), out
        assert out["raised"].errno == errno.EMFILE
    finally:
        server.close()
        real.close()


# What accept() may fail with for its one connection: a reset in the backlog (ECONNRESET is
# Windows' WSAECONNRESET), and the pending network errors Linux's accept(2) says to retry on.
_ONE_CONNECTION = [n for n in ("ECONNABORTED", "ECONNRESET", "EPROTO", "ENETDOWN", "ENOPROTOOPT",
                               "EHOSTDOWN", "ENONET", "EHOSTUNREACH", "EOPNOTSUPP", "ENETUNREACH")
                   if hasattr(errno, n)]


@pytest.mark.parametrize("name", _ONE_CONNECTION)
def test_an_accept_error_of_one_connection_does_not_end_the_loop(name):
    server = BridgeServer(_Medium())
    server.bind()
    real = server._srv
    failed = []
    code = getattr(errno, name)

    def once_aborted():
        if not failed:
            failed.append(1)
            real.accept()[0].close()
            raise OSError(code, os.strerror(code))
        return real.accept()
    server._srv = _Listener(real, once_aborted)
    t, out = _serving(server)
    try:
        socket.create_connection(real.getsockname(), timeout=5).close()
        b = VirtualBackend(f"tcp://127.0.0.1:{real.getsockname()[1]}")
        b.open()                                         # served after the aborted one
        b.close()
        assert failed and t.is_alive(), out
    finally:
        server.interrupt()
        t.join(2)
        server.close()
        real.close()


def test_a_close_before_serve_forever_returns_cleanly():
    server = BridgeServer(_Medium())
    server.bind()
    listener = server._srv
    server.close()
    server._srv = listener                               # closed, as a caller may still hold it
    server.serve_forever()                               # returns: 0d38f49 raised OSError EBADF


def test_a_close_racing_the_start_of_serve_forever_returns_cleanly():
    """close() in another thread while serve_forever sets up its wait: 0d38f49 raised ValueError
    from the selector's register() of fd -1 in most of these (the review's r6b, 354 of 400)."""
    raised = []
    for _ in range(200):
        server = BridgeServer(_Medium())
        server.bind()
        t, out = _serving(server)
        server.close()
        t.join(3)
        assert not t.is_alive()
        if "raised" in out:
            raised.append(repr(out["raised"]))
    assert raised == [], raised[:3]


def test_close_from_another_thread_ends_an_idle_loop_at_once():
    server = BridgeServer(_Medium())
    server.bind()
    t, out = _serving(server)
    time.sleep(0.1)                                      # inside its first wait
    t0 = time.monotonic()
    server.close()
    t.join(2)
    assert not t.is_alive() and "raised" not in out, out
    assert out["returned_at"] - t0 < 0.25


def test_a_stray_byte_on_the_wake_socket_does_not_spin_the_loop():
    server = BridgeServer(_Medium())
    server.bind()
    passes, liveness = _counting()
    t, out = _serving(server, liveness=liveness)
    try:
        time.sleep(0.2)
        server._waker.send(b"x")                         # readable, and no interrupt()
        before = passes[0]
        time.sleep(1.0)
        assert passes[0] - before <= 6, passes[0] - before   # 5145c3f: hundreds of thousands
        assert t.is_alive(), out
        server.interrupt()
        t.join(2)
        assert not t.is_alive()
    finally:
        server.close()


def test_a_wake_socket_whose_other_end_is_gone_does_not_spin_the_loop():
    server = BridgeServer(_Medium())
    server.bind()
    passes, liveness = _counting()
    t, out = _serving(server, liveness=liveness)
    try:
        time.sleep(0.2)
        server._waker.close()                            # reads as end of file for ever
        before = passes[0]
        time.sleep(1.0)
        assert passes[0] - before <= 6, passes[0] - before
        assert t.is_alive(), out
        server.interrupt()                               # the listener and _stopping still stop it
        t.join(2)
        assert not t.is_alive()
    finally:
        server.close()


def test_probe_bridge_says_a_failed_accept_loop_and_exits_1(monkeypatch, capsys):
    def no_more_fds(self, idle_timeout=None, liveness=None):
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
    monkeypatch.setattr(BridgeServer, "serve_forever", no_more_fds)
    args = argparse.Namespace(announce=None, allow_remote=False, listen="127.0.0.1:0",
                              idle_timeout=0)
    assert bridge_cli._serve(args, _Medium(), "127.0.0.1", 0) == 1
    err = capsys.readouterr().err
    assert ("probe-bridge: stopped accepting connections: [Errno %d] %s; exiting with status 1"
            % (errno.EMFILE, os.strerror(errno.EMFILE))) in err, err


def test_serve_raises_a_failed_accept_loop_after_the_mediums_close(monkeypatch):
    """What docs/server/write-a-target.md says of `serve()`: the OSError, and close() first."""
    from espilon_probe.bridges import serve

    def no_more_fds(self, idle_timeout=None, liveness=None):
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
    monkeypatch.setattr(BridgeServer, "serve_forever", no_more_fds)
    closed = []

    class Closing(_Medium):
        def close(self):
            closed.append(True)
    with pytest.raises(OSError) as e:
        serve(Closing(), on_ready=lambda port: None)
    assert e.value.errno == errno.EMFILE and closed == [True]
