"""socketcan medium unit tests that need no interface (the guards from the review).

After the FRAMED migration (docs/design/can-framed.md section 7) the PF_CAN I/O lives in the
bridge's CanMedium, not a direct client backend, so the not-open guards are asserted there.
"""

import pytest

from espilon_probe.bridges.media.socketcan import CanMedium
from espilon_probe.protocols import can


def test_methods_require_open():
    m = CanMedium("vcan0")            # not opened
    for call in (lambda: m.inject(can.encode_frame(0x1, b"")),
                 lambda: m.scan()):
        with pytest.raises(RuntimeError):
            call()


def test_take_frames_without_open_is_empty_not_hang():
    # take_frames is called by the server post-open; a not-open call returns [] at once rather than
    # busy-waiting to its deadline, so it can never wedge.
    import time
    m = CanMedium("vcan0")
    assert m.take_frames(1, time.monotonic() + 5.0) == []


def test_medium_advertises_packet_shape_and_dlt():
    caps = CanMedium("vcan0").caps()
    assert caps["shape"] == "packet"
    assert caps["protocol"] == "can"
    assert caps["pcap_dlt"] == can.PCAP_DLT
    assert "inject" in caps["verbs"] and "sniff" in caps["verbs"]


def test_decode_short_frame_raises_valueerror():
    with pytest.raises(ValueError):
        can.decode_frame(b"\x01\x02\x03")


def test_rx_fifo_is_bounded_and_counts_drops(monkeypatch):
    # The background reader appends frames independent of any client; flooding an un-drained FIFO
    # past its cap must NOT grow without bound. Drop-OLDEST keeps the newest cap frames and bumps an
    # observable counter (surfaced in caps meta), never a silent unbounded buffer.
    from espilon_probe.bridges.media import socketcan as sc
    monkeypatch.setattr(sc, "_FIFO_MAXLEN", 4)
    m = sc.CanMedium("vcan0")
    for i in range(10):
        m._push(bytes([i]))
    assert len(m._fifo) == 4                       # bounded at the cap, not 10
    assert list(m._fifo) == [bytes([i]) for i in range(6, 10)]   # newest 4 retained (drop-oldest)
    assert m._dropped == 6                         # the 6 oldest were dropped and counted
    assert m.caps()["meta"]["rx_dropped"] == 6     # and the loss is observable to a client


def _opened_with(frames):
    m = CanMedium("vcan0")
    m._sock = object()                # past the not-open guard; scan never touches the socket
    m._fifo.extend(frames)
    return m


def test_scan_leaves_every_frame_for_the_next_dump():
    # A `can send`, a `scan`, then a `can dump`: the answer the dump wants is still buffered. The
    # virtual CAN medium's scan only looks; the real one used to take the frames off the buffer.
    frames = [can.encode_frame(0x7E8, bytes([i])) for i in range(5)] + \
             [can.encode_frame(0x100, b"\x01")]
    m = _opened_with(frames)
    assert m.scan(seconds=0.05) == [{"id": "0x7e8"}, {"id": "0x100"}]
    assert list(m._fifo) == frames


def test_scan_count_stops_at_distinct_ids_and_still_takes_nothing():
    frames = [can.encode_frame(i, b"") for i in (0x10, 0x10, 0x20, 0x30)]
    m = _opened_with(frames)
    assert m.scan(seconds=5.0, count=2) == [{"id": "0x10"}, {"id": "0x20"}]
    assert list(m._fifo) == frames


def test_scan_sees_frames_that_arrive_during_its_window():
    import threading
    import time
    m = _opened_with([can.encode_frame(0x10, b"")])

    def late():
        time.sleep(0.1)
        m._push(can.encode_frame(0x20, b""))
    threading.Thread(target=late).start()
    assert m.scan(seconds=0.4) == [{"id": "0x10"}, {"id": "0x20"}]
    assert len(m._fifo) == 2


def test_take_frames_hands_over_the_time_each_frame_was_received():
    import time
    m = _opened_with([])
    m._push(can.encode_frame(0x7E8, b"\x04"), 1000.25)     # an answer buffered long ago
    m._push(can.encode_frame(0x100, b"\x01"), 1001.5)
    assert m.take_frames(None, time.monotonic()) == [
        (1000.25, can.encode_frame(0x7E8, b"\x04")), (1001.5, can.encode_frame(0x100, b"\x01"))]
    assert len(m._stamps) == 0


def test_the_receive_times_stay_in_step_with_a_full_buffer(monkeypatch):
    import collections
    import time
    m = _opened_with([])
    m._fifo = collections.deque(maxlen=3)
    m._stamps = collections.deque(maxlen=3)
    for i in range(5):
        m._push(bytes([i]), float(i))
    assert m.take_frames(None, time.monotonic()) == [(2.0, b"\x02"), (3.0, b"\x03"), (4.0, b"\x04")]


def test_scan_looks_at_each_frame_once_not_at_the_whole_buffer_every_pass(monkeypatch):
    # Copying and decoding a long buffer on every 5 ms pass cost a CPU: each frame is read once.
    import threading
    import time
    from espilon_probe.bridges.media import socketcan as sc
    m = _opened_with([])
    for i in range(20_000):
        m._push(can.encode_frame(0x100 + (i % 8), b"\x01"), 1.0)
    calls = [0]
    real = sc.can.decode_frame

    def counting(raw):
        calls[0] += 1
        return real(raw)
    monkeypatch.setattr(sc.can, "decode_frame", counting)

    def late():
        time.sleep(0.2)
        m._push(can.encode_frame(0x200, b""), 2.0)
    threading.Thread(target=late).start()
    rows = m.scan(seconds=0.6)
    assert len(rows) == 9
    assert calls[0] == 20_001, calls[0]               # every frame decoded once, no more
