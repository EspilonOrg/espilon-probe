"""BridgeServer against the v1 reference, one hostile peer or faulty medium at a time.

Every case here ends the same way: the peer gets an ERROR (or a close) that says what happened, and
the daemon accepts and serves the NEXT client. A medium is author code, so a medium that raises, or
returns something JSON cannot carry, must not end `serve_forever`; and a peer that never reads must
not hold a single-serving daemon forever.
"""

import socket
import struct
import threading
import time

import pytest

from conformance.virtual_can_bridge import CanFrameMedium
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import wire
from espilon_probe.demo import _DemoLockMedium


@pytest.fixture
def serve():
    started = []

    def start(medium, **attrs):
        srv = BridgeServer(medium, "127.0.0.1", 0)
        for k, v in attrs.items():
            setattr(srv, k, v)
        port = srv.bind()
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        started.append(srv)
        return port, th

    yield start
    for srv in started:
        srv.close()


def _talk(port, *msgs, hello=None, timeout=5):
    """HELLO (or `hello` raw), then each message; return every reply, then 'EOF' if closed."""
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    r = s.makefile("rb")
    out = []
    try:
        s.sendall(hello if hello is not None else wire.encode(wire.hello()))
        out.append(wire.decode(r))
        for m in msgs:
            s.sendall(m if isinstance(m, bytes) else wire.encode(m))
            out.append(wire.decode(r))
    finally:
        s.close()
    return out


def _still_serving(port):
    reply = _talk(port)[0]
    assert reply and reply["t"] == wire.WELCOME, reply


# --- a faulty medium is an ERROR, never the end of the daemon --------------------------------------

class _Bytesy(_DemoLockMedium):
    def op(self, verb, args):
        return {"value": b"\x01\x02"}                 # an author's slip: bytes, not hex


class _Huge(_DemoLockMedium):
    def op(self, verb, args):
        return {"value": "00" * (5 * 1024 * 1024)}    # 10 MB of hex, over MAX_MSG once framed


class _BadConfig(_DemoLockMedium):
    def apply_config(self, config):
        int(config.get("baud", 0))                    # a hostile config value raises ValueError


class _BadCaps(_DemoLockMedium):
    def caps(self):
        raise RuntimeError("caps exploded")


def test_a_result_json_cannot_carry_is_an_error(serve):
    port, th = serve(_Bytesy())
    reply = _talk(port, {"t": wire.OP, "verb": "gatt.read", "args": {"handle": 3}})[1]
    assert reply["t"] == wire.ERROR and "cannot be sent" in reply["msg"], reply
    assert th.is_alive()
    _still_serving(port)


def test_a_result_over_max_msg_is_named_as_such(serve):
    port, th = serve(_Huge())
    reply = _talk(port, {"t": wire.OP, "verb": "gatt.read", "args": {"handle": 3}})[1]
    assert reply["t"] == wire.ERROR and "too large to send" in reply["msg"], reply
    assert "bad frame" not in reply["msg"]          # the peer sent nothing wrong
    _still_serving(port)


def test_a_raising_apply_config_is_an_error(serve):
    port, th = serve(_BadConfig())
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(wire.encode(wire.hello(config={"baud": "x"})))
    r = s.makefile("rb")
    reply = wire.decode(r)
    assert reply["t"] == wire.ERROR and "config" in reply["msg"], reply
    assert r.read() == b""
    s.close()
    assert th.is_alive()


def test_raising_caps_is_an_error(serve):
    port, th = serve(_BadCaps())
    reply = _talk(port)[0]
    assert reply["t"] == wire.ERROR and "caps exploded" in reply["msg"], reply
    assert th.is_alive()


# --- a peer that never reads cannot hold the daemon -------------------------------------------------

def test_a_peer_that_never_reads_is_dropped_and_the_next_client_served(serve, monkeypatch):
    """The daemon's write to a peer that never reads gives up after `_write_timeout`, and the
    connection is really closed then: a buffered writer left to the garbage collector would flush
    (and block) a second time before the next client could be served."""
    # The bound tells one write timeout (the fix) from two (the old re-flush by the garbage
    # collector): about write_timeout against 2 * write_timeout, with room for a loaded host.
    # It is measured from the server's side, from the moment its write to the silent peer began:
    # the moment the peer's own sends stall comes earlier on a host where the server falls behind
    # (it still has requests to answer before it blocks), and the 1.0.0 CI run lost that race.
    write_timeout = 4.0
    gave_up = []                                    # (when the write began, what it raised)
    real_send = BridgeServer._send

    def send(self, w, msg):
        began = time.monotonic()
        try:
            return real_send(self, w, msg)
        except OSError as e:
            gave_up.append((began, e))
            raise

    monkeypatch.setattr(BridgeServer, "_send", send)
    port, th = serve(_DemoLockMedium(), _write_timeout=write_timeout)
    a = socket.create_connection(("127.0.0.1", port))
    a.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    a.sendall(wire.encode(wire.hello()))
    junk = wire.encode({"t": "x" * 2000})           # each answered by an ERROR it never reads
    stop = threading.Event()

    def flood():
        # Whole frames only (a blocking sendall), for as long as the server reads them: it stops
        # when the server drops the connection (a reset, or a broken pipe).
        try:
            while not stop.is_set():
                a.sendall(junk)
        except OSError:
            pass

    sender = threading.Thread(target=flood, daemon=True)
    sender.start()
    try:
        # The next client waits as long as it takes: what is bounded is the time from the write
        # that blocked to its welcome, not the time the server needs to come to that write.
        reply = _talk(port, timeout=8 * write_timeout)[0]
        served = time.monotonic()
        assert reply and reply["t"] == wire.WELCOME, reply
        assert len(gave_up) == 1 and isinstance(gave_up[0][1], socket.timeout), gave_up
        took = served - gave_up[0][0]
        assert took < write_timeout + 2.5, (
            f"the next client was served {took:.1f}s after the write to the silent peer began")
    finally:
        stop.set()
        try:
            a.shutdown(socket.SHUT_RDWR)            # wakes the sender if it is still blocked
        except OSError:
            pass
        sender.join(10)
        a.close()


def test_a_hostile_type_is_not_echoed_whole(serve):
    port, _ = serve(_DemoLockMedium())
    reply = _talk(port, {"t": "\x1b[2J" + "x" * 5000})[1]
    assert reply["t"] == wire.ERROR
    assert len(reply["msg"]) <= 200 and "\x1b" not in reply["msg"], reply


# --- the HELLO version ------------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["true", "false", "1.0", "0", "-1", "null", '"1"', "2", "1e0"])
def test_a_version_this_server_does_not_speak_is_refused(serve, raw):
    port, _ = serve(_DemoLockMedium())
    body = ('{"t":"hello","config":{},"version":' + raw + "}").encode()
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(struct.pack(">I", len(body)) + body)
    r = s.makefile("rb")
    reply = wire.decode(r)
    assert reply["t"] == wire.ERROR, (raw, reply)
    assert r.read() == b""
    s.close()


def test_an_absent_version_is_v1(serve):
    port, _ = serve(_DemoLockMedium())
    body = b'{"t":"hello","config":{}}'
    assert _talk(port, hello=struct.pack(">I", len(body)) + body)[0]["t"] == wire.WELCOME


# --- relay verbs on a packet medium -----------------------------------------------------------------

class _Recorder(CanFrameMedium):
    def __init__(self, fail_inject=False):
        super().__init__()
        self.sent = []
        self.fail_inject = fail_inject

    def inject(self, frame):
        if self.fail_inject:
            raise RuntimeError("interface went away")
        self.sent.append(bytes(frame))


def test_a_replay_with_a_bad_frame_sends_nothing(serve):
    medium = _Recorder()
    port, _ = serve(medium)
    reply = _talk(port, {"t": wire.REPLAY, "frames": ["0102", "zz", "0304"]})[1]
    assert reply["t"] == wire.ERROR
    assert medium.sent == [], "a frame went out before the replay was refused"


@pytest.mark.parametrize("frames", [{}, "0102", None, 3])
def test_replay_frames_that_are_not_a_list_are_refused(serve, frames):
    port, _ = serve(_Recorder())
    msg = {"t": wire.REPLAY}
    if frames is not None:
        msg["frames"] = frames
    reply = _talk(port, msg)[1]
    assert reply["t"] == wire.ERROR, (frames, reply)


def test_an_inject_the_medium_fails_is_never_acked(serve):
    port, th = serve(_Recorder(fail_inject=True))
    reply = _talk(port, {"t": wire.INJECT, "frame": "01", "channel": None})[1]
    assert reply["t"] == wire.ERROR and "inject failed" in reply["msg"], reply
    reply = _talk(port, {"t": wire.REPLAY, "frames": ["01"]})[1]
    assert reply["t"] == wire.ERROR, reply
    assert th.is_alive()


# --- the op_console shape (wire-protocol.md section 6.1) ---------------------------------------------

class _EspConsole:
    shape = "op_console"

    def __init__(self):
        self.out = bytearray(b"ESP-ROM boot\r\n")
        self.written = []

    def apply_config(self, config):
        pass

    def caps(self):
        return {"protocol": "esp", "channels": [], "verbs": ["scan", "esp", "uart"],
                "shape": "op_console", "meta": {}}

    def scan(self, seconds=None, count=None):
        return [{"chip": "esp32"}]

    def op(self, verb, args):
        return {"efuse": {}}

    def peek(self):
        return bytes(self.out)

    def consume(self, n):
        del self.out[:n]

    def write(self, data):
        self.written.append(data)


def test_op_console_serves_op_scan_and_a_read_only_console(serve):
    medium = _EspConsole()
    port, _ = serve(medium)
    replies = _talk(port, {"t": wire.OP, "verb": "esp.summary", "args": {}},
                    {"t": wire.SCAN}, {"t": wire.SNIFF, "count": 1, "seconds": 1, "channel": None})
    assert [m["t"] for m in replies] == [wire.WELCOME, wire.OP_RESULT, wire.SCAN_RESULT,
                                         wire.ERROR]
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(wire.encode(wire.hello()))
    r = s.makefile("rb")
    wire.decode(r)
    s.sendall(wire.encode(wire.stream_attach("duplex")))
    assert wire.decode(r)["t"] == wire.STREAM_READY
    got = b""
    while b"boot" not in got:
        got += r.read1(4096)
    s.sendall(b"reset\r\n")                          # read-only: dropped, never written
    time.sleep(0.2)
    s.close()
    assert b"ESP-ROM boot" in got
    assert medium.written == []


# --- hci without a target announces only what it serves ---------------------------------------------

def test_hci_without_a_target_announces_scan_only(monkeypatch):
    import sys
    import types
    from espilon_probe.bridges.media import hci
    monkeypatch.setitem(sys.modules, "bleak", types.ModuleType("bleak"))
    assert hci.HciMedium("").caps()["verbs"] == ["scan"]
    assert hci.HciMedium("AA:BB:CC:DD:EE:FF").caps()["verbs"] == ["scan", "gatt"]



class _OneFrame(CanFrameMedium):
    def take_frames(self, count, deadline):
        return [b"\x01" * 16]


@pytest.mark.parametrize("channel", ["x", True, 1.5, None])
def test_a_frame_channel_is_always_an_integer(serve, channel):
    port, _ = serve(_OneFrame())
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    r = s.makefile("rb")
    s.sendall(wire.encode(wire.hello()))
    wire.decode(r)
    s.sendall(wire.encode({"t": wire.SNIFF, "count": 1, "seconds": 1, "channel": channel}))
    frame = wire.decode(r)
    s.close()
    assert frame["t"] == wire.FRAME and frame["channel"] == 0, frame


@pytest.mark.parametrize("target", ["tcp://127.0.0.1:\u0668\u0660", "tcp://127.0.0.1:+80",
                                    "tcp://127.0.0.1: 80", "tcp://127.0.0.1:8_0"])
def test_the_client_takes_a_port_in_ascii_digits_only(target):
    from espilon_probe.backends.virtual import VirtualBackend
    with pytest.raises(RuntimeError, match="port"):
        VirtualBackend(target)._endpoint()


@pytest.mark.parametrize("listen", ["127.0.0.1:\u0668\u0660", "127.0.0.1:+0", "127.0.0.1:0_0"])
def test_probe_bridge_takes_a_listen_port_in_ascii_digits_only(listen):
    from espilon_probe.bridges import cli as bridge_cli
    with pytest.raises(SystemExit, match="port"):
        bridge_cli._parse_listen(listen)
