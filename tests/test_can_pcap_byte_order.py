"""CAN captures follow LINKTYPE_CAN_SOCKETCAN (227): can_id in network byte order, real times.

On the probe wire a CAN frame is the SocketCAN `struct can_frame` as the kernel hands it, with
`can_id` little-endian. The pcap link type 227 stores the same structure with `can_id` in network
(big-endian) byte order, so tshark and Wireshark read the right identifier. Before 1.0.0rc1 probe
wrote the wire bytes unchanged, so every identifier in a capture was byte-swapped (0x0c0 read as
0xc0000000), and replaying a conformant capture sent a wrong identifier. The decoder below follows
the link-type specification and shares no code with probe; when tshark is installed it is asked
too.
"""

import shutil
import struct
import subprocess
import time

import pytest

from espilon_probe.core.frame import PcapWriter, read_pcap, read_pcap_for_replay
from espilon_probe.core.wire import Frame
from espilon_probe.protocols import can

CAN_EFF_FLAG = 0x80000000


def spec_records(path):
    """Decode a classic pcap of link type 227 by the specification: [(ts, can_id, data)]."""
    data = open(path, "rb").read()
    magic, _, _, _, _, _, linktype = struct.unpack("<IHHiIII", data[:24])
    assert magic == 0xA1B2C3D4 and linktype == 227
    out, i = [], 24
    while i < len(data):
        sec, usec, caplen, _ = struct.unpack("<IIII", data[i:i + 16])
        rec = data[i + 16:i + 16 + caplen]
        i += 16 + caplen
        can_id = struct.unpack(">I", rec[:4])[0]           # network byte order, per LINKTYPE 227
        length = rec[4]
        out.append((sec + usec / 1e6, can_id, rec[8:8 + length]))
    return out


def test_a_capture_carries_identifiers_in_network_order_and_real_times(tmp_path):
    path = tmp_path / "bus.pcap"
    before = time.time()
    with PcapWriter(str(path), can.PCAP_DLT) as pw:
        pw.write(Frame(ts=before, channel=0, raw=can.encode_frame(0x0C0, b"\x0c\xb0")))
        pw.write(Frame(ts=before, channel=0, raw=can.encode_frame(0x18DB33F1, b"\x02\x01")))
    recs = spec_records(path)
    assert [(cid, d) for _, cid, d in recs] == [(0x0C0, b"\x0c\xb0"),
                                               (0x18DB33F1 | CAN_EFF_FLAG, b"\x02\x01")]
    assert all(abs(ts - before) < 1 for ts, _, _ in recs)


def test_probe_reads_its_own_capture_back_in_wire_order(tmp_path):
    path = tmp_path / "bus.pcap"
    raw = can.encode_frame(0x7E8, bytes.fromhex("04410c0cb0"))
    with PcapWriter(str(path), can.PCAP_DLT) as pw:
        pw.write(Frame(ts=1.0, channel=0, raw=raw))
    assert read_pcap(str(path)) == (227, [raw])
    assert can.decode_frame(read_pcap_for_replay(str(path), 227)[0])[0] == 0x7E8


def test_a_conformant_reference_capture_replays_the_right_identifier(tmp_path):
    # A 227 record written by another tool: can_id 0x7df big-endian, length 3, data 02 01 0c.
    record = struct.pack(">I", 0x7DF) + bytes([3, 0, 0, 0]) + bytes.fromhex("02010c") + bytes(5)
    path = tmp_path / "ref.pcap"
    path.write_bytes(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 227)
                     + struct.pack("<IIII", 1, 0, len(record), len(record)) + record)
    (frame,) = read_pcap_for_replay(str(path), 227)
    can_id, data, extended = can.decode_frame(frame)
    assert (can_id, data, extended) == (0x7DF, bytes.fromhex("02010c"), False)


def test_other_link_types_are_written_unchanged(tmp_path):
    path = tmp_path / "z.pcap"
    with PcapWriter(str(path), 195) as pw:
        pw.write(Frame(ts=1.0, channel=11, raw=b"\x41\x88\x01\x02"))
    assert read_pcap(str(path)) == (195, [b"\x41\x88\x01\x02"])


@pytest.mark.skipif(shutil.which("tshark") is None, reason="tshark not installed")
def test_tshark_reads_the_identifier(tmp_path):
    path = tmp_path / "bus.pcap"
    with PcapWriter(str(path), can.PCAP_DLT) as pw:
        pw.write(Frame(ts=time.time(), channel=0, raw=can.encode_frame(0x0C0, b"\x0c\xb0")))
    out = subprocess.run(["tshark", "-r", str(path), "-Y", "can.id == 0x0c0", "-T", "fields",
                          "-e", "can.id"], capture_output=True, text=True, timeout=60).stdout
    assert out.split() == ["0x000000c0"] or out.split() == ["0x0c0"] or out.split() == ["192"], out


# --- captures written little-endian, as probe did before 1.0.0rc1 ---------------------------------

import warnings                                                     # noqa: E402

from espilon_probe.core.errors import UsageError                    # noqa: E402
from espilon_probe.core.frame import (CanIdOrderWarning, can_id_order_vote,  # noqa: E402
                                      read_pcap_for_replay as _rfr)


def _raw_pcap(path, frames):
    """A 227 capture holding `frames` byte for byte, no conversion: what 0.x wrote."""
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 227)
    for f in frames:
        out += struct.pack("<IIII", 1, 0, len(f), len(f)) + f
    path.write_bytes(out)
    return path


OLD = [can.encode_frame(0x100, b"\x01"), can.encode_frame(0x7DF, bytes.fromhex("02010c")),
       can.encode_frame(0x7E8, bytes.fromhex("04410c0cb0"))]


def _flip(f):
    """The frame as a 0.x capture holds it, read back in network order."""
    return f[3::-1] + f[4:]


def test_each_frame_votes_for_the_order_it_makes_sense_in():
    vote = can_id_order_vote
    # Network order, as written from 1.0.0rc1: ordinary frames read in the right order.
    assert vote(can.encode_frame(0x7FF, b"\x01")) == "be"
    assert vote(can.encode_frame(0x18DB33F1, b"\x01")) == "be"                 # extended
    # Little-endian, as 0.x wrote them, read in network order:
    assert vote(_flip(can.encode_frame(0x100, b"\x01"))) == "le"     # standard id 0x10000
    assert vote(_flip(can.encode_frame(0x7E8, b"\x04"))) == "le"     # reads as an error frame
    assert vote(_flip(can.encode_frame(0x7DF, b"\x02\x01\x0c"))) == "le"  # remote + data
    assert vote(_flip(can.encode_frame(0x0A8, b"\x01"))) == "le"     # error flag alone
    assert vote(_flip(can.encode_frame(0x080, b""))) == "le"          # CANopen SYNC: id 0 extended
    # Equal both ways: no vote.
    assert vote(can.encode_frame(0x000, b"\x01\x00")) is None       # CANopen NMT


CANOPEN = ([can.encode_frame(0x080, b"")]                                    # SYNC
           + [can.encode_frame(0x080 + node, b"\x00\x81\x10\x00") for node in (1, 5, 31)]  # EMCY
           + [can.encode_frame(0x09F, b"\x00")])


def test_an_old_canopen_capture_is_refused(tmp_path):
    # SYNC 0x080 and EMCY 0x081..0x09F, written little-endian, read in network order as extended
    # frames with an identifier whose low 16 bits are zero: no impossible flag, still caught.
    path = _raw_pcap(tmp_path / "canopen.pcap", CANOPEN)
    with pytest.raises(UsageError, match=r"5 of 5 CAN frame\(s\).*--can-id-order le"):
        _rfr(str(path), 227)
    assert [can.decode_frame(f)[0] for f in _rfr(str(path), 227, "le")] == \
        [0x080, 0x081, 0x085, 0x09F, 0x09F]


def test_a_capture_full_of_error_and_remote_frames_is_not_refused(tmp_path):
    # candump -e: error frames, plus remote frames carrying stray bytes, and a few data frames,
    # written in network order: legitimate, so replayed without a refusal or a warning.
    error = [can.encode_frame(0x20000004 & 0x1FFFFFFF, bytes(8)) for _ in range(6)]
    error = [struct.pack("<I", 0x20000004 | (n << 4)) + e[4:] for n, e in enumerate(error)]
    remote = [struct.pack("<I", 0x40000000 | 0x123) + bytes([8, 0, 0, 0]) + b"\xaa" * 8,
              struct.pack("<I", 0x40000000 | 0x081) + bytes([2, 0, 0, 0]) + b"\x01\x02" + bytes(6)]
    data = [can.encode_frame(0x123, b"\x01"), can.encode_frame(0x456, b"\x02")]
    path = tmp_path / "errors.pcap"
    with PcapWriter(str(path), 227) as pw:
        for f in error + remote + data:
            pw.write(Frame(ts=1.0, channel=0, raw=f))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert len(_rfr(str(path), 227)) == 10
        read_pcap(str(path))


def test_reading_an_old_capture_warns(tmp_path):
    path = _raw_pcap(tmp_path / "old.pcap", OLD)
    with pytest.warns(CanIdOrderWarning, match=r"3 of 3 CAN frame\(s\).*--can-id-order le"):
        read_pcap(str(path))


def test_replaying_an_old_capture_is_refused_and_le_reads_it(tmp_path):
    path = _raw_pcap(tmp_path / "old.pcap", OLD)
    with pytest.raises(UsageError, match=r"--can-id-order le"):
        _rfr(str(path), 227)
    assert [can.decode_frame(f)[0] for f in _rfr(str(path), 227, "le")] == [0x100, 0x7DF, 0x7E8]
    assert len(_rfr(str(path), 227, "be")) == 3          # forced: sent as read, no refusal


def test_a_conformant_capture_reads_without_a_warning(tmp_path):
    path = tmp_path / "new.pcap"
    with PcapWriter(str(path), 227) as pw:
        for f in OLD:
            pw.write(Frame(ts=1.0, channel=0, raw=f))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert read_pcap(str(path))[1] == OLD
        assert _rfr(str(path), 227) == OLD


def test_a_minority_of_odd_frames_is_a_warning_not_a_refusal(tmp_path):
    good = [can.encode_frame(0x100, b"\x01")[3::-1] + can.encode_frame(0x100, b"\x01")[4:]] * 3
    path = _raw_pcap(tmp_path / "mixed.pcap", good + [OLD[0]])   # 3 network-order + 1 old
    with pytest.warns(CanIdOrderWarning, match="1 of 4"):
        assert len(_rfr(str(path), 227)) == 4


def test_a_pcapng_file_is_named_as_such(tmp_path):
    path = tmp_path / "x.pcapng"
    path.write_bytes(struct.pack("<II", 0x0A0D0D0A, 28) + bytes(20))
    from espilon_probe.core.errors import ProbeError
    with pytest.raises(ProbeError, match=r"pcapng file.*tshark -F pcap"):
        read_pcap(str(path))
