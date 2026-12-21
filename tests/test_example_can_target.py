"""espilon_probe.examples.can_target: the packet-shaped example target the docs capture to a pcap.

It must use the public API only, pass `wirecheck --strict`, and do what docs/getting-started/
first-target.md shows: a seconds-bounded sniff captures the bus, `can send 0x7df 02010c` gets the
OBD-II engine-speed answer on 0x7e8, and a frame that is not a whole CAN frame is refused.
"""

import ast
import os
import pathlib
import subprocess
import sys

import pytest

from espilon_probe import bridges, cli
from espilon_probe.bridges import wirecheck
from espilon_probe.core.frame import read_pcap
from espilon_probe.protocols import can

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
EXAMPLE = ROOT / "src" / "espilon_probe" / "examples" / "can_target.py"


def test_the_example_uses_the_public_api_only():
    for node in ast.walk(ast.parse(EXAMPLE.read_text())):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("espilon_probe"):
            if node.module == "espilon_probe.bridges":
                assert {a.name for a in node.names} <= set(bridges.__all__)
            else:
                assert node.module == "espilon_probe.protocols", node.module
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("espilon_probe") for a in node.names)


@pytest.fixture
def target():
    proc = subprocess.Popen([sys.executable, str(EXAMPLE), "--listen", "127.0.0.1:0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": str(SRC)})
    try:
        line = proc.stdout.readline().decode()
        assert line.startswith("PROBE_BRIDGE_LISTENING"), (line, proc.stderr.read1(4096))
        yield f"tcp://127.0.0.1:{int(line.split()[1])}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _ids(path):
    """The decoded frames of a capture, through probe's reader (wire order; the byte order of the
    file itself is tests/test_can_pcap_byte_order.py's business)."""
    dlt, frames = read_pcap(str(path))
    assert dlt == can.PCAP_DLT
    return [can.decode_frame(f) for f in frames]


def test_the_example_passes_wirecheck_strict(target, capsys):
    frame = can.encode_frame(0x123, bytes.fromhex("deadbeef")).hex()
    rc = wirecheck.main(["--strict", "--inject-hex", frame, target])
    out = capsys.readouterr().out
    assert rc == 0 and "0 failed, 0 warning(s), 0 skipped" in out, out


def _rc(*argv):
    """`probe <argv>` in process: (exit status, the message a string SystemExit carries), as the
    shell would see them (Python prints a string exit code on stderr and exits 1)."""
    try:
        return cli.main(list(argv)) or 0, ""
    except SystemExit as e:
        if isinstance(e.code, str):
            return 1, e.code
        return e.code or 0, ""


def test_the_documented_session(target, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ESP_PROBE", target)
    assert cli.main(["scan"]) == 0
    assert capsys.readouterr().out.split() == ["id", "0x100", "0xc0"]
    assert cli.main(["sniff", "-w", str(tmp_path / "bus.pcap"), "-t", "1"]) == 0
    ids = [cid for cid, _, _ in _ids(tmp_path / "bus.pcap")]
    assert ids.count(0x100) >= 5 and ids.count(0x0C0) >= 2, ids
    assert cli.main(["can", "send", "0x7df", "02010c"]) == 0
    assert cli.main(["can", "dump", "-w", str(tmp_path / "answer.pcap"), "-c", "20"]) == 0
    replies = [data for cid, data, _ in _ids(tmp_path / "answer.pcap") if cid == 0x7E8]
    assert replies == [bytes.fromhex("04410c0cb0")], replies        # 812 rpm * 4 = 0x0cb0
    capsys.readouterr()
    rc, msg = _rc("inject", "--hex", "00")
    err = msg or capsys.readouterr().err
    assert rc == 1
    assert err.startswith("probe: inject failed: CAN frame too short") and "Traceback" not in err


def test_an_old_little_endian_capture_is_refused_then_replayed_with_its_order(target, tmp_path,
                                                                             monkeypatch, capsys):
    # A `can dump` written by probe 0.x: the wire bytes as they are, can_id little-endian.
    import struct
    frame = can.encode_frame(0x7DF, bytes.fromhex("02010c"))
    old = tmp_path / "old.pcap"
    old.write_bytes(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 227)
                    + struct.pack("<IIII", 1, 0, 16, 16) + frame)
    monkeypatch.setenv("ESP_PROBE", target)
    rc, msg = _rc("replay", "-r", str(old))
    err = msg or capsys.readouterr().err
    assert rc == 2 and "--can-id-order le" in err, err
    assert _rc("replay", "-r", str(old), "--can-id-order", "le") == (0, "")
    assert _rc("can", "dump", "-w", str(tmp_path / "a.pcap"), "-c", "20")[0] == 0
    answers = [data for cid, data, _ in _ids(tmp_path / "a.pcap") if cid == 0x7E8]
    assert answers == [bytes.fromhex("04410c0cb0")], answers


def test_can_id_order_is_refused_off_can(tmp_path, monkeypatch, capsys):
    import threading
    from espilon_probe.bridges.server import BridgeServer

    class Zigbee:
        shape = "packet"

        def caps(self):
            return {"protocol": "zigbee", "channels": [11], "verbs": ["sniff", "replay"],
                    "shape": "packet", "pcap_dlt": 195, "meta": {}}

        def apply_config(self, config):
            pass

        def inject(self, frame):
            pass

        def take_frames(self, count, deadline):
            return []

    srv = BridgeServer(Zigbee(), "127.0.0.1", 0)
    port = srv.bind()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        (tmp_path / "x.pcap").write_bytes(b"")
        rc, msg = _rc("replay", "-r", str(tmp_path / "x.pcap"), "--can-id-order", "le")
        assert rc == 2 and "CAN captures only" in (msg or capsys.readouterr().err)
    finally:
        srv.close()
