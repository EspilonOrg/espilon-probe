"""No other socket can take a bridge's port while the bridge listens on it, on any host.

On POSIX, SO_REUSEADDR only lets a restarted bridge bind past connections still in TIME_WAIT. On
Windows the same option means something else: a second socket that sets it may bind the very port a
listener holds, and then receives the connections meant for it (a local process could stand in for
the bridge). There the listener sets SO_EXCLUSIVEADDRUSE instead, and SO_REUSEADDR not at all.
"""

import socket

import pytest

from espilon_probe.bridges import server as server_mod
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.demo import _DemoLockMedium


@pytest.fixture
def bridge():
    srv = BridgeServer(_DemoLockMedium(), "127.0.0.1", 0)
    port = srv.bind()
    yield port
    srv.close()


def test_a_second_socket_cannot_bind_the_listening_port(bridge):
    """Runs on every host; on the Windows CI job it is the check that SO_REUSEADDR was not set."""
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        thief.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            thief.bind(("127.0.0.1", bridge))
    finally:
        thief.close()


def test_where_exclusive_bind_exists_it_replaces_reuseaddr(monkeypatch):
    """Pretend the host has SO_EXCLUSIVEADDRUSE (Windows) and record the options bind() sets."""
    sentinel = 0x7FFF0004
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", sentinel, raising=False)
    seen = []
    real = socket.socket

    class Recording(real):
        def setsockopt(self, level, opt, value, *rest):
            seen.append((level, opt, value))
            if opt != sentinel:                     # the pretend option means nothing on this host
                super().setsockopt(level, opt, value, *rest)

    monkeypatch.setattr(server_mod.socket, "socket", Recording)
    srv = BridgeServer(_DemoLockMedium(), "127.0.0.1", 0)
    try:
        srv.bind()
    finally:
        srv.close()
    assert (socket.SOL_SOCKET, sentinel, 1) in seen
    assert all(opt != socket.SO_REUSEADDR for _, opt, _ in seen)


def test_without_exclusive_bind_reuseaddr_is_kept(monkeypatch):
    """POSIX: a restarted bridge must still bind past TIME_WAIT, so SO_REUSEADDR stays."""
    monkeypatch.delattr(socket, "SO_EXCLUSIVEADDRUSE", raising=False)
    seen = []
    real = socket.socket

    class Recording(real):
        def setsockopt(self, level, opt, value, *rest):
            seen.append((level, opt, value))
            super().setsockopt(level, opt, value, *rest)

    monkeypatch.setattr(server_mod.socket, "socket", Recording)
    srv = BridgeServer(_DemoLockMedium(), "127.0.0.1", 0)
    try:
        srv.bind()
    finally:
        srv.close()
    assert (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) in seen
