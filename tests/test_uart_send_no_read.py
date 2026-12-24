"""`uart send --no-read` leaves the device's answer to the next `uart read` (probe 1.1.2).

Before 1.1.2, `--no-read` attached the stream in duplex mode, as a reading `uart send` does. The
bridge then feeds device RX to that connection: a device that answers before the client has closed
it (a fast echo, a prompt) had its answer sent to a socket nobody reads, and the bridge consumed it
(bridges/server.py `_pump_loop`, peek then consume). The next `uart read` printed nothing. The
loss was the client's: a "write" attach is the mode made for this, the bridge keeps the device's
output in its FIFO for the next read.

These tests run the real BridgeServer with a medium that answers at once, and hold the client's
connection open a moment after the send (a slow machine, a process that takes time to exit), so
the race the hardware run S04 happened to win is lost every time before the fix.
"""

import threading
import time

from espilon_probe import cli
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges.server import BridgeServer


class _AnsweringLine:
    """A stream medium whose device answers every write at once, and records each attach mode."""
    shape = "stream"

    def __init__(self):
        self._lock = threading.Lock()
        self.fifo = bytearray()
        self.writes = []
        self.answered = threading.Event()

    def apply_config(self, config):
        pass

    def caps(self):
        return {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream",
                "meta": {}}

    def peek(self):
        with self._lock:
            return bytes(self.fifo)

    def consume(self, n):
        with self._lock:
            del self.fifo[:n]

    def write(self, data):
        with self._lock:
            self.writes.append(bytes(data))
            self.fifo += b"answer to " + bytes(data).strip() + b"\r\nboot> "
        self.answered.set()


def _serving(medium):
    server = BridgeServer(medium)
    port = server.bind()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port, t


def _stop(server, t):
    server.interrupt()
    t.join(5)
    server.close()


def _slow_close(monkeypatch, medium):
    """Hold the connection open after the send until the device has answered, plus the time the
    bridge needs to hand the answer to the socket: what a loaded machine does anyway."""
    real_close = VirtualBackend.close

    def close(self):
        if self._stream:
            medium.answered.wait(2)
            time.sleep(0.3)
        real_close(self)

    monkeypatch.setattr(VirtualBackend, "close", close)


def test_no_read_then_read_shows_the_answer(monkeypatch, capsys):
    medium = _AnsweringLine()
    server, port, t = _serving(medium)
    try:
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        _slow_close(monkeypatch, medium)
        assert cli.main(["uart", "send", "help", "--no-read"]) == 0
        out = capsys.readouterr()
        assert out.out == "" and out.err == ""
        assert medium.writes == [b"help\r"]
        monkeypatch.undo()
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        assert cli.main(["uart", "read", "-t", "1"]) == 0
        assert capsys.readouterr().out.startswith("answer to help\r\nboot> ")
    finally:
        _stop(server, t)


def test_no_read_attaches_for_writing_only():
    """The cause, pinned on the wire: a send that reads nothing asks the bridge not to feed it."""
    from espilon_probe.protocols import uart
    modes = []
    medium = _AnsweringLine()
    server, port, t = _serving(medium)
    real = VirtualBackend._attach_stream

    def spy(self, mode):
        modes.append(mode)
        return real(self, mode)

    try:
        VirtualBackend._attach_stream = spy
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
            assert uart.send(b, b"x\r", read=False) == b""
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
            assert uart.send(b, b"y\r", timeout=1.0).startswith(b"answer to x")
    finally:
        VirtualBackend._attach_stream = real
        _stop(server, t)
    assert modes == ["write", "duplex"]
