"""The bridge sends what it has at once: Nagle is off on every connection it serves.

The first macOS runs of the suite (1.0.0, ci-macos run 50942487605) ended `probe uart read`
early, exit 0 and the rest of the output unread, on a board that talks every 20 ms: so a bridge
stopped, killed or cut off by its relay during the read was never reported as a cut
(tests/test_stream_end_relay.py, tests/test_uart_connection_closed.py), and an answer in two
chunks 30 ms apart lost its second (tests/test_cli_rc2_polish.py). The pump hands the device's
bytes to the socket in small chunks as they come; with Nagle on, a chunk waits for the client to
acknowledge the one before, and a client that only reads acknowledges late (100 to 200 ms on
macOS, 200 ms from Windows or across a network, about 40 ms on Linux loopback). Pauses over the
client's 0.1 s idle gap then appear in a stream that has none, and the read takes the first for
the end of the output.

The pause cannot be shown on Linux loopback, which acknowledges within the gap: these tests pin
the cause instead, the option on the bridge's side of the connection, red before the fix
(`server._send_at_once`). Portable: no pty, no signal.
"""

import socket
import threading
import time

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges.server import BridgeServer


class _Medium:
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


def _serving():
    server = BridgeServer(_Medium())
    port = server.bind()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port, t


def _nodelay(sock) -> int:
    return sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)


def test_an_attached_stream_is_served_without_nagle():
    server, port, t = _serving()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    try:
        b.open()
        channel = b.stream_open("read")              # STREAM_READY came: the pump is running
        conn = server._conn
        assert conn is not None
        assert _nodelay(conn) != 0
        assert channel.drain(0) == b""
    finally:
        b.close()
        server.interrupt()
        t.join(5)
        server.close()


def test_the_framed_phase_is_served_without_nagle_too():
    """Set at accept, before HELLO: a framed reply is one send, a stream needs no second call."""
    server, port, t = _serving()
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        # Accepted, no HELLO sent. `_conn` is set just before the option: wait for both.
        deadline, conn = time.monotonic() + 5, None
        while time.monotonic() < deadline and not (conn is not None and _nodelay(conn)):
            time.sleep(0.01)
            conn = server._conn
        assert conn is not None
        assert _nodelay(conn) != 0
    finally:
        s.close()
        server.interrupt()
        t.join(5)
        server.close()


def test_the_client_sends_without_nagle_too():
    """The console's keys, from the client's side of the same connection (the review's nit)."""
    server, port, t = _serving()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    try:
        b.open()
        assert _nodelay(b._sock) != 0
    finally:
        b.close()
        server.interrupt()
        t.join(5)
        server.close()
