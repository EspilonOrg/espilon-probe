"""The handshake (connect + WELCOME) has its own total budget, distinct from the transaction budget.

A stopped target behind something that still accepts TCP (a container proxy, a half-dead daemon)
used to hold `probe info` for the full transaction budget (ESP_PROBE_TIMEOUT, 30 s by default)
before failing. The handshake now fails within HANDSHAKE_TIMEOUT (10 s) on its own, with a message
that says what to check, while ESP_PROBE_TIMEOUT keeps governing the verbs themselves.
"""

import socket
import threading
import time

import pytest

from espilon_probe import cli
from espilon_probe.backends import virtual
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core.errors import ProbeError


def _mute_server(dribble: bytes = b""):
    """Accept, read the HELLO, optionally dribble a few bytes, never send a full WELCOME."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    stop = threading.Event()
    conns = []

    def run():
        while not stop.is_set():
            try:
                s.settimeout(0.2)
                conn, _ = s.accept()
            except OSError:
                continue
            conns.append(conn)
            try:
                conn.recv(1024)
                for b in dribble:
                    conn.sendall(bytes([b]))
                    time.sleep(0.2)
            except OSError:
                pass

    threading.Thread(target=run, daemon=True).start()

    def close():
        stop.set()
        for c in conns:
            c.close()
        s.close()

    return s.getsockname()[1], close


def test_handshake_budget_is_ten_seconds_and_separate_from_the_txn_budget():
    assert virtual.HANDSHAKE_TIMEOUT == 10.0
    assert virtual.TXN_DEFAULT_TIMEOUT == 30.0


def test_silent_target_fails_within_the_handshake_budget(monkeypatch):
    monkeypatch.delenv("ESP_PROBE_TIMEOUT", raising=False)       # txn budget stays at 30 s
    monkeypatch.setattr(virtual, "HANDSHAKE_TIMEOUT", 1.0)
    port, close = _mute_server()
    try:
        b = VirtualBackend(f"tcp://127.0.0.1:{port}")
        start = time.monotonic()
        with pytest.raises(ProbeError) as ei:
            b.open()
        assert time.monotonic() - start < 3.0
        assert "did not answer the handshake within 1s" in str(ei.value)
        assert b._sock is None
    finally:
        close()


def test_dribbling_target_cannot_stretch_the_handshake(monkeypatch):
    monkeypatch.delenv("ESP_PROBE_TIMEOUT", raising=False)
    monkeypatch.setattr(virtual, "HANDSHAKE_TIMEOUT", 1.0)
    port, close = _mute_server(dribble=b"\x00\x00\x00\x40" + b"{" * 20)
    try:
        start = time.monotonic()
        with pytest.raises(ProbeError):
            VirtualBackend(f"tcp://127.0.0.1:{port}").open()
        assert time.monotonic() - start < 3.0
    finally:
        close()


def test_a_shorter_txn_budget_also_shortens_the_handshake(monkeypatch):
    monkeypatch.setenv("ESP_PROBE_TIMEOUT", "0.5")
    port, close = _mute_server()
    try:
        start = time.monotonic()
        with pytest.raises(ProbeError) as ei:
            VirtualBackend(f"tcp://127.0.0.1:{port}").open()
        assert time.monotonic() - start < 2.5
        assert "within 0.5s" in str(ei.value)
    finally:
        close()


def test_probe_info_on_a_silent_target_is_one_clean_line(monkeypatch, capsys):
    monkeypatch.delenv("ESP_PROBE_TIMEOUT", raising=False)
    monkeypatch.setattr(virtual, "HANDSHAKE_TIMEOUT", 1.0)
    port, close = _mute_server()
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        start = time.monotonic()
        with pytest.raises(SystemExit) as ei:
            cli.main(["info"])
        assert time.monotonic() - start < 3.0
        assert str(ei.value) == (
            "probe: target accepted the connection but did not answer the handshake within 1s: "
            "the bridge may be busy serving another session (one client at a time: is another "
            "probe command still running?), or it is not a probe target")
    finally:
        close()


def test_a_bridge_busy_with_another_session_is_named(monkeypatch):
    """One client at a time: a second command while a capture waits for its frames is told the
    bridge is busy, not that the target may be down."""
    import threading
    from espilon_probe.bridges.server import BridgeServer
    from espilon_probe.core import wire as w
    from espilon_probe.protocols import can as canp

    class Quiet:
        shape = "packet"

        def caps(self):
            return {"protocol": "can", "channels": [], "verbs": ["sniff", "inject"],
                    "shape": "packet", "pcap_dlt": canp.PCAP_DLT, "meta": {}}

        def apply_config(self, config):
            pass

        def inject(self, frame):
            pass

        def take_frames(self, count, deadline):
            time.sleep(max(0.0, deadline - time.monotonic()))
            return []

    srv = BridgeServer(Quiet(), "127.0.0.1", 0)
    port = srv.bind()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    holder = socket.create_connection(("127.0.0.1", port))
    try:
        r = holder.makefile("rb")
        holder.sendall(w.encode(w.hello()))
        assert w.decode(r)["t"] == w.WELCOME
        holder.sendall(w.encode({"t": w.SNIFF, "count": 1, "seconds": None, "channel": None}))
        monkeypatch.delenv("ESP_PROBE_TIMEOUT", raising=False)
        monkeypatch.setattr(virtual, "HANDSHAKE_TIMEOUT", 1.0)
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        with pytest.raises(SystemExit) as ei:
            cli.main(["info"])
        assert "busy serving another session" in str(ei.value), ei.value
    finally:
        holder.close()
        srv.close()
