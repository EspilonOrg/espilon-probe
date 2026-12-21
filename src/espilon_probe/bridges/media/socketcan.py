"""socketcan medium: real CAN over a Linux SocketCAN interface (vcan0, can0, slcan0...).

The packet-shape sibling of SerialMedium (docs/design/can-framed.md section 2). A raw PF_CAN
socket with a background reader thread that recv()s frames into a FIFO CONTINUOUSLY, independent of
any client connection - the exact role SerialMedium._read_loop plays for a stream. That is what lets
a device response injected BETWEEN a `probe can send` and a later `probe can dump` (two discrete
per-verb connections) survive to the next dump: the persistent bound socket + FIFO holds it across
the connections, the same hazard the serial daemon solves. Connectionless removes the "open a session
to a peer" step, NOT the "hold RX across the discrete per-verb connections" need.

Stdlib only (socket.AF_CAN/CAN_RAW); no third-party, no can-utils.

RECV_OWN_MSGS is left OFF (the SocketCAN default): a CAN_RAW socket does not receive its own injected
frames, so a `dump` after a `send` sees only the peer's reply, never the echo of the request. The
virtual CanFrameMedium matches this exactly (it queues responses only), which is what keeps virtual
and real frame-for-frame identical.
"""

from __future__ import annotations

import itertools
import socket
import threading
import time
from collections import deque

from ...protocols import can
from . import DropNote

FRAME_SIZE = can.FRAME_SIZE

# Cap on the un-drained RX FIFO. The background reader appends frames CONTINUOUSLY, independent of
# any client, so a persistent daemon on a busy bus that is never drained would grow the FIFO without
# bound (each SocketCAN frame is 16 bytes; 100k frames ~= 1.6 MiB). At the cap the OLDEST frame is
# dropped to admit the newest (drop-oldest: a sniff wants the most recent traffic, not stale frames)
# and a dropped-frame counter is bumped so the loss is observable, never silent.
_FIFO_MAXLEN = 100_000

# Default `scan` listen window when the client requests none. A CAN scan collects the distinct
# arbitration ids seen on the bus over this window; the operator can override it with `scan -t <secs>`
# (the same seconds plumbing as the BLE medium), e.g. a longer window to catch a slow-cycling ECU.
_SCAN_WINDOW = 2.0


class CanMedium:
    shape = "packet"

    def __init__(self, endpoint: str = "vcan0", bitrate: int | None = None):
        self.endpoint = endpoint
        self.bitrate = bitrate
        self._sock: socket.socket | None = None
        self._fifo: deque[bytes] = deque(maxlen=_FIFO_MAXLEN)
        # The wall-clock time each frame of the FIFO was received, kept in step with it (same
        # length, same order): take_frames hands the pair over, so a capture carries the time the
        # frame crossed the bus, not the time the capture asked for it.
        self._stamps: deque[float] = deque(maxlen=_FIFO_MAXLEN)
        self._received = 0           # frames ever pushed: scan reads only those it has not seen
        self._dropped = 0            # frames dropped-oldest at the FIFO cap (observable in caps/meta)
        self._drop_note = DropNote(
            f"can-rx: FIFO full ({_FIFO_MAXLEN} frames), dropping the oldest frames "
            "(dropped={total})",
            "can-rx: FIFO still full, {since} more frame(s) dropped since the last note "
            "(dropped={total})")
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._closed = threading.Event()

    def open(self) -> None:
        s = socket.socket(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        try:
            s.bind((self.endpoint,))
        except OSError as e:
            s.close()
            raise RuntimeError(f"cannot bind CAN interface {self.endpoint!r}: {e}")
        s.settimeout(0.1)
        self._sock = s
        self._reader = threading.Thread(target=self._read_loop, name="can-rx", daemon=True)
        self._reader.start()

    def apply_config(self, config: dict) -> None:
        """A link setting {"can_bitrate": N} is applied to a real controller by `ip link` before the
        socket is bound; on vcan (and once bound) it is a no-op here, recorded only for `info`. Never
        guessed at."""
        if isinstance(config, dict):
            br = config.get("can_bitrate")
            if isinstance(br, int) and br > 0:
                self.bitrate = br

    def _read_loop(self) -> None:
        while not self._closed.is_set():
            try:
                raw = self._sock.recv(FRAME_SIZE)
            except socket.timeout:
                continue
            except OSError:
                break               # socket closed / hard error: the line is gone
            if not raw:
                break
            self._push(raw, time.time())

    def _push(self, raw: bytes, stamp: float | None = None) -> None:
        """Append one frame to the RX FIFO, dropping the OLDEST at the cap and counting the loss.
        Split out from the reader so the drop-oldest bound is unit-testable without a live socket.
        The loss is said on stderr at a bounded rate, after the lock is released (DropNote)."""
        note = None
        with self._lock:
            if len(self._fifo) == self._fifo.maxlen:
                # deque(maxlen) would silently evict the oldest on append; count it first so the
                # drop is observable.
                self._dropped += 1
                note = self._drop_note.due(1, self._dropped)
            self._fifo.append(raw)
            self._stamps.append(time.time() if stamp is None else stamp)
            self._received += 1
        self._drop_note.say(note)

    def inject(self, frame: bytes) -> None:
        """Transmit one 16-byte SocketCAN struct verbatim (padded/truncated defensively)."""
        self._require_open().send(bytes(frame)[:FRAME_SIZE].ljust(FRAME_SIZE, b"\x00"))

    def take_frames(self, count: int | None, deadline: float) -> list[tuple[float, bytes]]:
        """Drain buffered frames + any that arrive before `deadline` (an absolute monotonic time),
        bounded by `count`, as (receive time, frame) pairs. Returns as soon as `count` frames are
        collected, so a `dump -c 1` after a `send` returns the moment its response is buffered."""
        if self._sock is None:
            return []
        out: list[tuple[float, bytes]] = []
        while True:
            with self._lock:
                while self._fifo and (count is None or len(out) < count):
                    raw = self._fifo.popleft()
                    stamp = self._stamps.popleft() if self._stamps else time.time()
                    out.append((stamp, raw))
            if count is not None and len(out) >= count:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.005, remaining))
        return out

    def scan(self, seconds: float | None = None, count: int | None = None) -> list[dict]:
        """Collect the distinct arbitration ids seen over a listen window. `seconds` overrides the
        default window (already coerced/clamped by the server). `count` stops the window early once
        that many DISTINCT ids were seen (the quantity a CAN id-scan lists, not a raw frame count).
        The scan only LOOKS at the buffer: every frame stays there for the next `sniff`/`dump`, as
        the virtual CAN medium's scan does (a `can send`, a `scan`, then a `can dump` still gets
        the answer)."""
        self._require_open()
        window = _SCAN_WINDOW if seconds is None else float(seconds)
        deadline = time.monotonic() + window
        seen: list[int] = []
        with self._lock:
            looked = self._received - len(self._fifo)   # frames pushed before the buffer's oldest
        while True:
            # Look only at the frames pushed since the last pass (nothing takes frames out during a
            # scan, one connection at a time), read from the newest end: no copy of the whole
            # buffer every pass, so a long buffer does not cost a CPU.
            with self._lock:
                new = min(self._received - looked, len(self._fifo))
                fresh = list(itertools.islice(reversed(self._fifo), new))[::-1]
                looked = self._received
            for raw in fresh:
                if count is not None and len(seen) >= count:
                    break
                try:
                    cid, _, _ = can.decode_frame(raw)
                except ValueError:
                    continue
                if cid not in seen:
                    seen.append(cid)
            if count is not None and len(seen) >= count:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.02, remaining))
        return [{"id": hex(i)} for i in seen]

    def caps(self) -> dict:
        # pcap_dlt is a TOP-LEVEL capability (the tunnel client reads it there to pick the capture
        # link type and to gate replay); it is also echoed into meta for `info`.
        with self._lock:
            dropped = self._dropped
        return {"protocol": "can", "channels": [],
                "verbs": ["scan", "sniff", "inject", "replay"], "shape": "packet",
                "pcap_dlt": can.PCAP_DLT,
                "meta": {"iface": self.endpoint, "pcap_dlt": can.PCAP_DLT,
                         "rx_dropped": dropped, "rx_fifo_max": _FIFO_MAXLEN}}

    def alive(self) -> bool:
        """False once the RX reader stopped because the socket died. The daemon uses this to retire
        when the medium goes away, mirroring SerialMedium.alive()."""
        return self._reader is not None and self._reader.is_alive()

    def close(self) -> None:
        self._closed.set()
        if self._reader is not None:
            self._reader.join(timeout=0.5)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None

    def _require_open(self) -> socket.socket:
        if self._sock is None:
            raise RuntimeError("socketcan medium not open (call open() first)")
        return self._sock
