"""The bridge sends what it has at once: Nagle is off on every stream it serves.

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

Only the stream. The framed phase keeps Nagle: with it off from HELLO on, a peer that floods
requests and never reads was dropped at the control-read deadline instead of the write timeout on
Linux 6.8 (CI run 51104929891, tests/test_bridge_server_contract.py), the server stalled waiting
to read behind hundreds of single-segment replies.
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


def _until(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not cond():
        time.sleep(0.01)
    return cond()


def test_an_attached_stream_is_served_without_nagle():
    server, port, t = _serving()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    try:
        b.open()
        channel = b.stream_open("read")              # STREAM_READY came: the pump starts
        conn = server._conn
        assert conn is not None
        # The pump sets it as it starts, just after STREAM_READY went: wait for it.
        assert _until(lambda: _nodelay(conn) != 0)
        assert _nodelay(b._sock) != 0                # the client's side of the stream too
        assert channel.drain(0) == b""
    finally:
        b.close()
        server.interrupt()
        t.join(5)
        server.close()


def test_the_framed_phase_keeps_nagle_on_both_sides():
    """Request and reply, no idle gap: Nagle stays, so that a peer that never reads fills by bytes
    and the server's write gives up at the write timeout (see the module docstring)."""
    server, port, t = _serving()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    try:
        b.open()                                     # HELLO and WELCOME, framed
        conn = server._conn
        assert conn is not None
        assert _nodelay(conn) == 0
        assert _nodelay(b._sock) == 0
    finally:
        b.close()
        server.interrupt()
        t.join(5)
        server.close()
