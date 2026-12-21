"""Standard pcap writer/reader. probe never dissects; it captures into a standard pcap so
the operator analyses with their own tools (tshark, wireshark, zbdsniff, crackle).

Classic pcap format (not pcapng): a 24-byte global header then per-packet records. The
linktype (DLT) is set per protocol, e.g. 256 = LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR for BLE,
195 = LINKTYPE_IEEE802_15_4_WITHFCS for Zigbee. Frames whose raw bytes are properly
layered for that DLT dissect cleanly; the pcap container itself is protocol-agnostic.
"""

from __future__ import annotations

import math
import os
import struct
import warnings

from .errors import ProbeError, UsageError
from .wire import Frame, MAX_MSG   # re-export the single Frame type; MAX_MSG is the caplen ceiling

_U32_MAX = 0xFFFFFFFF

# A per-record `caplen` larger than the wire ceiling cannot be a legitimate frame (nothing bigger
# ever crosses the wire), so a record claiming more is treated as a corrupt/truncated pcap and the
# read stops rather than allocating. See `read_pcap`.
_CAPLEN_CEIL = MAX_MSG

__all__ = [
    "Frame", "PcapWriter", "read_pcap", "read_pcap_for_replay", "can_id_order_vote",
    "CanIdOrderWarning", "CAN_ID_ORDERS",
    "DLT_USER_PROBE_SUBGHZ", "DLT_USER_PROBE_SPI", "DLT_USER_PROBE_JTAG",
    "DLT_USER_PROBE_ESP", "DLT_USER_PROBE_I2C",
]

# DLT_USER allocation registry (probe-wide). There is no standard pcap link type for JTAG,
# SPI, or our sub-GHz packet envelope, so we allocate from the libpcap LINKTYPE_USER range
# (147..162 = DLT_USER0..DLT_USER15). Recorded here so both wire sides and the docs never
# drift (see docs/design/protocol-conventions.md section 5). DLT_USER carries no globally-registered
# dissector, so stock tshark shows these as raw USERn bytes; the layered payload for each is
# documented in the matching protocol doc.
DLT_USER_PROBE_SUBGHZ = 147   # USER0: 8-byte sub-GHz pseudo-header + demod payload
DLT_USER_PROBE_SPI = 148      # USER1: SPI transaction record (optional pcap form)
DLT_USER_PROBE_JTAG = 149     # USER2: JTAG transaction record (optional pcap form)
DLT_USER_PROBE_ESP = 150      # USER3: ESP32 eFuse/secure-boot transaction record (optional)
DLT_USER_PROBE_I2C = 151      # USER4: I2C transaction record (optional pcap form)

# LINKTYPE_CAN_SOCKETCAN. On the probe wire a CAN frame is the SocketCAN `struct can_frame` as the
# kernel hands it, `can_id` little-endian; the pcap link type stores the same structure with
# `can_id` in network (big-endian) byte order. The pcap is only a container: PcapWriter writes the
# record in the link type's order and read_pcap gives the wire order back, so every caller sees
# wire bytes and every capture reads right in tshark. (Before 1.0.0rc1 the wire bytes were written
# unchanged: the identifiers of those captures are byte-swapped.)
LINKTYPE_CAN_SOCKETCAN = 227


# How the `can_id` of a link type 227 capture is read: "be", network order as the link type
# requires (what probe writes from 1.0.0rc1 on, and every other tool); "le", little-endian, what
# probe wrote before 1.0.0rc1.
CAN_ID_ORDERS = ("be", "le")
_CAN_EFF, _CAN_RTR, _CAN_ERR = 0x80000000, 0x40000000, 0x20000000


class CanIdOrderWarning(UserWarning):
    """A link type 227 capture holds identifiers no CAN frame can have, read in network order."""


def _ordinary_can_id(v: int) -> bool:
    """A data frame a bus commonly carries: no error or remote flag, and a standard identifier of
    at most 11 bits or an extended one."""
    return not v & (_CAN_ERR | _CAN_RTR) and bool(v & _CAN_EFF or (v & 0x1FFFFFFF) <= 0x7FF)


def _suspicious_can_id(v: int) -> bool:
    """Not an ordinary data frame, or an identifier whose low 16 bits are all zero while the rest
    is not: the print of an 11-bit identifier written little-endian and read in network order
    (0x080, CANopen SYNC, reads as 0x80000000)."""
    return not _ordinary_can_id(v) or (v & 0xFFFF == 0 and v != 0)


def can_id_order_vote(frame: bytes) -> str | None:
    """How a CAN frame of a link type 227 capture reads best, for the byte-order check of replay.

    `frame` is in wire order, as read_pcap returns it in network order (its first 4 bytes, read
    little-endian, are the `can_id` the capture holds read in network order). Returns "le" when the
    frame only makes sense read little-endian (the way probe 0.x wrote it): read in network order
    it is suspicious (`_suspicious_can_id`), read little-endian it is an ordinary data frame.
    Returns "be" for the reverse, and None when both readings are equal or equally sensible.

    Error frames and remote frames of a capture read in network order (`candump -e`, an RTR with
    stray data bytes) do not vote: they are legitimate in a real capture. Only a frame that reads,
    little-endian, as a plain 11-bit data frame votes "le" despite such flags: that is what 0x7e8
    or 0x7df written little-endian look like in network order (an error frame, a remote frame)."""
    if len(frame) < 8:
        return None
    be = struct.unpack("<I", bytes(frame[:4]))[0]
    le = struct.unpack(">I", bytes(frame[:4]))[0]
    if be == le:
        return None
    if be & (_CAN_ERR | _CAN_RTR) and not (_ordinary_can_id(le) and not le & _CAN_EFF):
        return None
    be_odd, le_odd = _suspicious_can_id(be), _suspicious_can_id(le)
    if be_odd and not le_odd:
        return "le"
    if le_odd and not be_odd:
        return "be"
    return None


def _order_votes(frames: list) -> tuple[int, int]:
    votes = [can_id_order_vote(f) for f in frames]
    return votes.count("le"), votes.count("be")


def _swap_can_id(linktype: int, raw: bytes) -> bytes:
    """Reverse the 4 `can_id` bytes of a link type 227 record (the conversion is its own
    inverse). A record too short to hold an id is left as is; decoding it refuses it later."""
    if linktype != LINKTYPE_CAN_SOCKETCAN or len(raw) < 4:
        return bytes(raw)
    return bytes(raw[3::-1]) + bytes(raw[4:])


_MAGIC_LE = 0xA1B2C3D4
# classic pcap magics -> byte order ("<" LE, ">" BE), microsecond and nanosecond variants
_MAGICS = {0xA1B2C3D4: "<", 0xD4C3B2A1: ">", 0xA1B23C4D: "<", 0x4D3CB2A1: ">"}
_GLOBAL = struct.Struct("<IHHiIII")   # magic, vmaj, vmin, thiszone, sigfigs, snaplen, dlt
_REC = struct.Struct("<IIII")         # ts_sec, ts_usec, caplen, origlen


def _pcap_ts(ts) -> tuple[int, int]:
    """Clamp any backend-supplied `ts` to a representable classic-pcap (u32 sec, u32 usec) pair.

    A pcap record timestamp is two unsigned 32-bit fields. Backend `ts` is attacker-influenced,
    so a value outside that range (a huge float, a negative, a non-finite `inf`/`nan`, or a
    non-numeric) must be clamped rather than allowed to raise `struct.error`. Out of range or
    non-finite collapses to epoch (0) or the u32 ceiling; this loses timestamp fidelity on a
    hostile frame, which is the conservative choice - the capture keeps going.
    """
    try:
        t = float(ts)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: a huge Python int (10**400) that cannot even convert to a float. A
        # non-numeric or unrepresentable ts collapses to epoch rather than escaping here.
        return 0, 0
    if math.isnan(t) or t < 0.0:
        return 0, 0
    if math.isinf(t):
        return _U32_MAX, 999_999
    sec = int(t)
    if sec > _U32_MAX:
        return _U32_MAX, 999_999
    usec = int(round((t - sec) * 1_000_000))
    if usec > 999_999:      # rounding at the second boundary
        sec = min(sec + 1, _U32_MAX)
        usec = 0
    return sec, usec


class PcapWriter:
    def __init__(self, path: str, linktype: int):
        self.linktype = linktype
        self._f = open(path, "wb")
        self._f.write(_GLOBAL.pack(_MAGIC_LE, 2, 4, 0, 0, 65535, linktype))

    def write(self, frame: Frame) -> None:
        # Defense in depth: a Frame reaches here from `Frame.from_msg` (already field-coerced) but
        # also from directly-constructed frames, so this clamps every value it packs to the
        # fixed-width pcap record range. A hostile `ts` (1e300, -1, inf, nan) or an oversized
        # capture length must never reach `_REC.pack` and raise `struct.error` mid-capture.
        raw = _swap_can_id(self.linktype,
                           frame.raw if isinstance(frame.raw, (bytes, bytearray)) else b"")
        sec, usec = _pcap_ts(frame.ts)
        caplen = min(len(raw), _U32_MAX)
        self._f.write(_REC.pack(sec, usec, caplen, caplen))
        self._f.write(bytes(raw[:caplen]))

    def close(self) -> None:
        if self._f:
            self._f.close()
            self._f = None

    def __enter__(self) -> "PcapWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def read_pcap(path: str, can_id_order: str = "be") -> tuple[int, list[bytes]]:
    """Return (linktype, [raw frame bytes]), the frames in wire order (a link type 227 record's
    network-order `can_id` is turned back into the wire's; `can_id_order="le"` reads a capture
    written little-endian, as probe did before 1.0.0rc1). Accepts little- or big-endian classic
    pcap. A 227 capture read in network order with frames that only make sense little-endian
    (`can_id_order_vote`) raises a `CanIdOrderWarning`.

    The per-record `caplen` is an attacker-declared 32-bit field. It is CLAMPED against a sane
    ceiling BEFORE the read: a record that declares more than the wire ceiling (`MAX_MSG`, no
    legitimate frame is larger) or more than the bytes physically left in the file is a truncated
    or corrupt pcap, so we stop cleanly - the same break as a short read - rather than let
    `f.read(caplen)` try to allocate gigabytes on a 44-byte file that claims `caplen=0xffffffff`.
    Malformed input therefore never allocates unbounded memory; a bad magic still raises a clean
    `ProbeError` that `main()` renders, never an uncaught `MemoryError` or traceback."""
    linktype, frames = _read_pcap(path, can_id_order)
    if linktype == LINKTYPE_CAN_SOCKETCAN and can_id_order == "be":
        bad, _ = _order_votes(frames)
        if bad:
            warnings.warn(_order_message(path, bad, len(frames)), CanIdOrderWarning, stacklevel=2)
    return linktype, frames


def _order_message(path: str, bad: int, total: int) -> str:
    return (f"{bad} of {total} CAN frame(s) in {path} only make sense with their identifier read "
            "little-endian, not in the network byte order of link type 227; a capture written by "
            "probe before 1.0.0rc1 stores them little-endian (read it with --can-id-order le)")


def _read_pcap(path: str, can_id_order: str = "be") -> tuple[int, list[bytes]]:
    if can_id_order not in CAN_ID_ORDERS:
        raise ValueError(f"can_id_order must be one of {CAN_ID_ORDERS}, not {can_id_order!r}")
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
        f.seek(0)
        hdr = f.read(_GLOBAL.size)
        if len(hdr) < _GLOBAL.size:
            return 0, []
        (magic,) = struct.unpack("<I", hdr[:4])
        endian = _MAGICS.get(magic)
        if endian is None:
            if magic == 0x0A0D0D0A:
                raise ProbeError(f"{path} is a pcapng file; probe reads classic pcap: write it "
                                 "with `tshark -F pcap -w` (or convert it with "
                                 "`editcap -F pcap in.pcapng out.pcap`)")
            raise ProbeError(f"not a pcap file (bad magic 0x{magic:08x})")
        g = struct.Struct(endian + "IHHiIII")
        rec = struct.Struct(endian + "IIII")
        (_, _, _, _, _, _, linktype) = g.unpack(hdr)
        frames: list[bytes] = []
        while True:
            ph = f.read(rec.size)
            if len(ph) < rec.size:
                break
            _sec, _usec, caplen, _orig = rec.unpack(ph)
            remaining = file_size - f.tell()
            if caplen > _CAPLEN_CEIL or caplen > remaining:
                # Over-ceiling or larger than the rest of the file: truncated/corrupt record.
                # Stop cleanly instead of attempting a huge allocation.
                break
            data = f.read(caplen)
            if len(data) < caplen:
                break
            frames.append(_swap_can_id(linktype, data) if can_id_order == "be" else data)
    return linktype, frames


def read_pcap_for_replay(path: str, expected_dlt: int | None,
                         can_id_order: str | None = None) -> list[bytes]:
    """Read a pcap for replay, validating its DLT against the active protocol (convention C4).

    `expected_dlt` is the active protocol's `PCAP_DLT`. Replaying a capture taken on a
    different link type (e.g. an 802.15.4 pcap onto a CAN bus) blasts cross-protocol bytes
    onto the wire, so this is refused with a `ProbeError`.

    This guard is conservative by design: it refuses unless the pcap's DLT is known to match.
    If the active protocol does not declare a DLT (`expected_dlt is None`) we cannot
    authoritatively decide the capture belongs here, so we refuse loud rather than guess.

    A CAN capture (227) is read in network byte order unless `can_id_order` says otherwise. When
    the order is not given and more of its frames read sensibly only little-endian than only in
    network order (`can_id_order_vote`; error and remote frames do not vote), the capture was
    almost certainly written little-endian (probe before 1.0.0rc1): sending it would put wrong
    identifiers on the bus, so it is refused with a `UsageError` naming `--can-id-order`. Fewer
    such frames than the other way is a warning only.
    """
    if expected_dlt is None:
        raise ProbeError(
            "cannot validate replay: the active protocol declares no pcap DLT, refusing to "
            "replay an unverifiable capture")
    dlt, frames = _read_pcap(path, can_id_order or "be")
    if dlt != expected_dlt:
        raise ProbeError(
            f"pcap link type {dlt} does not match the active protocol's link type "
            f"{expected_dlt}; refusing to replay a cross-protocol capture")
    if dlt == LINKTYPE_CAN_SOCKETCAN and can_id_order is None and frames:
        bad, good = _order_votes(frames)
        if bad > good:
            raise UsageError(
                f"refusing to replay {path}: {bad} of {len(frames)} CAN frame(s) only make sense "
                f"with their identifier read little-endian (against {good} in network byte order, "
                "the order of link type 227); it looks like a capture written little-endian by "
                "probe before 1.0.0rc1. Replay it with --can-id-order le (or --can-id-order be to "
                "send it as read)")
        if bad:
            warnings.warn(_order_message(path, bad, len(frames)), CanIdOrderWarning, stacklevel=2)
    return frames
