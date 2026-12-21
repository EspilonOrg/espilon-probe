"""A packet sniff served by probe-bridge delivers every frame its medium handed over, and ends.

`BridgeServer` takes a sniff window from its medium in `_PACKET_SNIFF_SLICE` slices and sends each
slice's frames at once; the client reads until the server's SNIFF_END (its own window plus a short
grace). The properties held here:

  - no frame the medium handed over is lost, whatever the window (not a multiple of the slice
    included) and with `count`; the next capture starts right after the last one;
  - `count` is exact: the medium is asked for what is still missing (`count - n`), and a medium
    that returns more is cut;
  - every slice ends inside the window; a medium that answers at once is asked once per slice,
    never in a tight loop;
  - `-c N` alone waits for N frames (60 s), not for a 2 s default;
  - a client that left ends the capture at the next slice; a client too slow to read ends it after
    the send grace; a medium failure ends it with ERROR and the client says the file is partial.
"""

import collections
import io
import socket
import struct
import threading
import time

import pytest

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import server as srv_mod
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import wire
from espilon_probe.core.errors import ProbeError
from espilon_probe.core.frame import read_pcap
from espilon_probe.protocols import can

CAPS = {"protocol": "can", "channels": [], "verbs": ["scan", "sniff", "inject", "replay"],
        "shape": "packet", "pcap_dlt": can.PCAP_DLT, "meta": {}}


class Fifo:
    """A bus FIFO fed by a talker every `period` seconds, frames numbered; it records every frame
    it hands over and every take_frames call (count asked, deadline, time of the call)."""

    shape = "packet"

    def __init__(self, period=0.002):
        self.q = collections.deque()
        self.lock = threading.Lock()
        self.seq = 0
        self.handed = []
        self.calls = []
        self.period = period
        self.running = True
        threading.Thread(target=self._talk, daemon=True).start()

    def _talk(self):
        while self.running:
            with self.lock:
                self.q.append(can.encode_frame(0x100, struct.pack(">I", self.seq)))
                self.seq += 1
            time.sleep(self.period)

    def caps(self):
        return dict(CAPS)

    def apply_config(self, config):
        pass

    def inject(self, frame):
        pass

    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        out = []
        while True:
            with self.lock:
                while self.q and (count is None or len(out) < count):
                    out.append(self.q.popleft())
            if (count is not None and len(out) >= count) or time.monotonic() >= deadline:
                break
            time.sleep(0.002)
        self.handed += [_seq(f) for f in out]
        return out


def _seq(frame):
    return struct.unpack(">I", can.decode_frame(frame)[1][:4])[0]


@pytest.fixture
def served():
    servers, media = [], []

    def start(medium):
        srv = BridgeServer(medium, "127.0.0.1", 0)
        port = srv.bind()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        media.append(medium)
        return port
    yield start
    for m in media:
        m.running = False
    for srv in servers:
        srv.close()


def _captured(path):
    dlt, frames = read_pcap(str(path))
    assert dlt == can.PCAP_DLT
    return [_seq(f) for f in frames]


@pytest.mark.parametrize("kw", [{"seconds": 0.3}, {"seconds": 0.35}, {"seconds": 1.0},
                                {"count": 7}, {"count": 250, "seconds": 5.0}])
def test_no_frame_the_medium_handed_over_is_lost(served, tmp_path, kw):
    medium = Fifo()
    port = served(medium)
    time.sleep(0.1)                                   # a backlog is waiting in the FIFO
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        before = len(medium.handed)
        n = b.sniff(str(tmp_path / "a.pcap"), **kw)
        got = _captured(tmp_path / "a.pcap")
        handed = medium.handed[before:]
        assert got == handed, (len(got), len(handed))      # exactly, in order, none dropped
        assert n == len(got) and got == list(range(got[0], got[0] + len(got)))
        if "count" in kw:
            assert n == kw["count"]
        # the next capture starts right after: nothing was taken off the bus in between and lost
        b.sniff(str(tmp_path / "b.pcap"), count=1)
        assert _captured(tmp_path / "b.pcap") == [got[-1] + 1]


def test_a_seconds_bounded_sniff_ends_on_time(served, tmp_path):
    port = served(Fifo())
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        start = time.monotonic()
        b.sniff(str(tmp_path / "a.pcap"), seconds=1.0)
        assert time.monotonic() - start < 1.0 + srv_mod._PACKET_SNIFF_SLICE + 0.5


class Generous(Fifo):
    """Returns twice what it is asked for (a medium bug the server must cut)."""

    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        return [can.encode_frame(0x100, struct.pack(">I", i)) for i in range(2 * (count or 4))]


def test_a_medium_that_returns_more_than_asked_is_cut_to_count(served, tmp_path):
    port = served(Generous())
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        assert b.sniff(str(tmp_path / "a.pcap"), count=5, seconds=2.0) == 5
    assert len(_captured(tmp_path / "a.pcap")) == 5


class Trickle(Fifo):
    """Returns 3 frames per call whatever it is asked, and records the count it was asked for."""

    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        k = 3 if count is None else min(3, count)
        out = [can.encode_frame(0x100, struct.pack(">I", self.seq + i)) for i in range(k)]
        self.seq += k
        return out


def test_each_call_asks_for_what_is_still_missing(served, tmp_path):
    medium = Trickle()
    medium.running = False
    port = served(medium)
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        assert b.sniff(str(tmp_path / "a.pcap"), count=10, seconds=5.0) == 10
    assert [c for c, _, _ in medium.calls] == [10, 7, 4, 1]


def _sniff_direct(medium, msg, conn=None):
    server = BridgeServer(medium, host="127.0.0.1", port=0)
    sent = []

    class _W:
        def write(self, data):
            sent.append(data)

        def flush(self):
            pass
    server._packet_sniff(_W(), msg, conn)
    return sent


@pytest.mark.parametrize("window", [0.35, 0.5])
def test_every_slice_ends_inside_the_window(window):
    medium = Fifo()
    _sniff_direct(medium, {"t": wire.SNIFF, "count": None, "seconds": window})
    medium.running = False
    first_call = medium.calls[0][2]
    # The server computed its deadline before the first call: deadline <= first_call + window.
    assert len(medium.calls) >= 3
    assert all(d <= first_call + window for _, d, _ in medium.calls), \
        [round(d - first_call, 3) for _, d, _ in medium.calls]


class Instant(Fifo):
    """Answers at once with nothing (or a recording handed over whole): must not be spun on."""

    def __init__(self, frames=()):
        super().__init__()
        self.running = False
        self.frames = list(frames)

    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        return list(self.frames)


@pytest.mark.parametrize("frames", [[], [can.encode_frame(0x100, b"\x01")]])
def test_a_medium_that_answers_at_once_is_asked_once_per_slice(frames):
    medium = Instant(frames)
    _sniff_direct(medium, {"t": wire.SNIFF, "count": None, "seconds": 0.5})
    slices = 0.5 / srv_mod._PACKET_SNIFF_SLICE
    assert len(medium.calls) <= slices + 2, len(medium.calls)


def test_count_alone_waits_for_its_frames_not_for_a_two_second_default():
    assert srv_mod._sniff_window({"count": 3}) == srv_mod._PACKET_SNIFF_COUNT_WINDOW == 60.0
    assert srv_mod._sniff_window({"count": None, "seconds": None}) == srv_mod._PACKET_SNIFF_WINDOW
    assert srv_mod._sniff_window({"seconds": True}) == srv_mod._PACKET_SNIFF_WINDOW
    assert srv_mod._sniff_window({"seconds": 1e9}) == srv_mod._PACKET_SNIFF_MAX
    assert srv_mod._sniff_window({"count": True}) == srv_mod._PACKET_SNIFF_WINDOW


def test_count_alone_gets_frames_that_come_after_two_seconds(served, tmp_path):
    medium = Fifo(period=0.9)                          # one frame every 0.9 s
    port = served(medium)
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        start = time.monotonic()
        assert b.sniff(str(tmp_path / "a.pcap"), count=4) == 4
        assert time.monotonic() - start > 2.0          # it did not stop at the old 2 s default


def test_a_client_that_left_ends_the_capture_at_the_next_slice():
    a, b = socket.socketpair()
    medium = Instant()
    b.close()                                          # the client is gone
    start = time.monotonic()
    _sniff_direct(medium, {"t": wire.SNIFF, "count": None, "seconds": 20}, conn=a)
    a.close()
    assert time.monotonic() - start < 1.0
    assert len(medium.calls) <= 1


def test_a_client_that_sends_something_is_not_taken_for_gone():
    a, b = socket.socketpair()
    b.sendall(b"x")                                    # pending bytes, not an end of file
    medium = Instant()
    start = time.monotonic()
    _sniff_direct(medium, {"t": wire.SNIFF, "count": None, "seconds": 0.3}, conn=a)
    assert time.monotonic() - start >= 0.3
    assert a.recv(1) == b"x"                           # left where it was
    a.close()
    b.close()


class Backlog(Instant):
    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        if len(self.calls) == 1:
            return [can.encode_frame(0x100, b"\xaa" * 8)] * 5000
        return []


def test_a_peer_too_slow_to_read_ends_the_capture_after_the_send_grace(monkeypatch):
    monkeypatch.setattr(srv_mod, "_PACKET_SNIFF_SEND_GRACE", 0.3)
    server = BridgeServer(Backlog(), host="127.0.0.1", port=0)
    sent = []

    class _SlowW:
        def write(self, data):
            time.sleep(0.01)                           # 10 ms a frame: 50 s for the backlog
            sent.append(data)

        def flush(self):
            pass
    start = time.monotonic()
    server._packet_sniff(_SlowW(), {"t": wire.SNIFF, "count": None, "seconds": 0.2})
    took = time.monotonic() - start
    assert took < 0.2 + 0.3 + 0.5, took
    assert wire.decode(io.BytesIO(sent[-1]))["t"] == wire.SNIFF_END
    assert len(sent) < 5000


class FailsLater(Fifo):
    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        if len(self.calls) > 2:
            raise OSError("bus off")
        return [can.encode_frame(0x100, struct.pack(">I", len(self.calls)))]


def test_a_medium_failure_mid_capture_ends_it_with_error_and_a_partial_file(served, tmp_path):
    medium = FailsLater()
    medium.running = False
    port = served(medium)
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        with pytest.raises(ProbeError, match=r"capture ended early, .*a\.pcap holds the 2 frame"):
            b.sniff(str(tmp_path / "a.pcap"), seconds=2.0)
    assert len(_captured(tmp_path / "a.pcap")) == 2


def test_frames_carry_the_capture_time(served, tmp_path):
    port = served(Fifo())
    before = time.time()
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        b.sniff(str(tmp_path / "a.pcap"), count=3, seconds=2.0)
    data = (tmp_path / "a.pcap").read_bytes()
    sec, usec = struct.unpack("<II", data[24:32])
    assert before - 1 <= sec + usec / 1e6 <= time.time() + 1


def test_the_server_itself_cuts_a_medium_that_returns_more_than_count():
    sent = _sniff_direct(Generous(), {"t": wire.SNIFF, "count": 5, "seconds": 2.0})
    kinds = [wire.decode(io.BytesIO(m))["t"] for m in sent]
    assert kinds == [wire.FRAME] * 5 + [wire.SNIFF_END], kinds


def _one_frame_server(ts):
    """A server that answers a sniff with one frame stamped `ts`, then SNIFF_END."""
    import socketserver

    class _H(socketserver.StreamRequestHandler):
        def handle(self):
            wire.decode(self.rfile)
            wire.send(self.wfile, wire.welcome(dict(CAPS)))
            while wire.decode(self.rfile) is not None:
                wire.send(self.wfile, {"t": wire.FRAME, "ts": ts, "channel": 0, "direction": "rx",
                                       "protocol": "", "raw": can.encode_frame(0x1, b"").hex(),
                                       "meta": {}})
                wire.send(self.wfile, {"t": wire.SNIFF_END, "count": 1})

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.mark.parametrize("ts,expect_now", [(0.0, True), (1234567.5, False)])
def test_an_unstamped_frame_gets_the_receive_time_a_stamped_one_keeps_its_own(tmp_path, ts,
                                                                              expect_now):
    srv = _one_frame_server(ts)
    try:
        before = time.time()
        with VirtualBackend(f"tcp://127.0.0.1:{srv.server_address[1]}") as b:
            assert b.sniff(str(tmp_path / "a.pcap"), count=1, seconds=2.0) == 1
    finally:
        srv.shutdown()
        srv.server_close()
    sec, usec = struct.unpack("<II", (tmp_path / "a.pcap").read_bytes()[24:32])
    got = sec + usec / 1e6
    if expect_now:
        assert before - 1 <= got <= time.time() + 1, got
    else:
        assert got == ts


class Stamped(Instant):
    """Hands frames over with the time it received them, as the socketcan medium does."""

    def take_frames(self, count, deadline):
        self.calls.append((count, deadline, time.monotonic()))
        if len(self.calls) == 1:
            return [(1000.25, can.encode_frame(0x7E8, b"\x04")),
                    (1001.5, can.encode_frame(0x100, b"\x01"))]
        return []


def test_a_frame_handed_over_with_its_time_keeps_it(served, tmp_path):
    port = served(Stamped())
    with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
        assert b.sniff(str(tmp_path / "a.pcap"), count=2, seconds=2.0) == 2
    data = (tmp_path / "a.pcap").read_bytes()
    first = struct.unpack("<II", data[24:32])
    second = struct.unpack("<II", data[24 + 16 + 16:24 + 16 + 16 + 8])
    assert first == (1000, 250000) and second == (1001, 500000)


@pytest.mark.parametrize("item", [(True, b"\x01"), (float("nan"), b"\x01"), (-1.0, b"\x01"),
                                  (1.0, "01"), (1.0, b"\x01", 2), [1.0, b"\x01"]])
def test_a_malformed_time_pair_refuses_the_capture(item):
    sent = _sniff_direct(Instant([item]), {"t": wire.SNIFF, "count": 1, "seconds": 0.5})
    (reply,) = [wire.decode(io.BytesIO(m)) for m in sent]
    assert reply["t"] == wire.ERROR and "(time, bytes) pair" in reply["msg"], reply


@pytest.mark.parametrize("verb", [["sniff"], ["can", "dump"]])
def test_a_count_that_is_not_reached_is_a_warning(served, tmp_path, monkeypatch, capsys, verb):
    from espilon_probe import cli
    port = served(Instant())
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    assert cli.main([*verb, "-w", str(tmp_path / "a.pcap"), "-c", "3", "-t", "0.3"]) in (0, None)
    err = capsys.readouterr().err
    assert "probe: warning: captured 0 of the 3 frame(s) asked for" in err, err


def test_a_count_that_is_reached_says_nothing(served, tmp_path, monkeypatch, capsys):
    from espilon_probe import cli
    port = served(Fifo())
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    cli.main(["sniff", "-w", str(tmp_path / "a.pcap"), "-c", "3", "-t", "2"])
    assert "warning" not in capsys.readouterr().err
