"""SPI protocol: verb set, capability gating, JEDEC-ID enumerate, dump artifact, xfer.

SPI master is a TRANSACTION protocol: it advertises only ["scan", "spi"], so
sniff/inject/replay are gated OUT (convention C1) and fail clean. `scan` is repurposed as
JEDEC-ID enumeration. `spi dump` writes a RAW BINARY flash image (the default artifact),
optionally with a transaction pcap under DLT_USER_PROBE_SPI (148).
"""

import os

import pytest

from espilon_probe import cli
from espilon_probe.core import wire
from espilon_probe.core.errors import ProbeError
from espilon_probe.core.frame import DLT_USER_PROBE_SPI, read_pcap

from _mock_bridge import serve_mock

SPI_CAPS = {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"],
            "shape": "transaction", "pcap_dlt": DLT_USER_PROBE_SPI,
            "meta": {"chip_selects": 1, "flash": {"size": 0x800000}}}


def _run(argv, port, capsys):
    os.environ["ESP_PROBE"] = f"tcp://127.0.0.1:{port}"
    cli.main(argv)
    return capsys.readouterr().out


def _spi_respond(flash):
    """A scripted NOR: JEDEC id + a backing byte array `flash` (bytes)."""
    def respond(msg):
        if msg.get("t") != wire.OP:
            return wire.error("unhandled")
        verb = msg.get("verb")
        a = msg.get("args", {})
        if verb == "spi.id":
            return {"t": wire.OP_RESULT, "result": {
                "jedec_id": 0xC22016, "manufacturer": "macronix",
                "capacity": "4MiB", "name": "MX25L3206E"}}
        if verb == "spi.read":
            addr, n = a["addr"], a["len"]
            chunk = flash[addr:addr + n]
            chunk = chunk + b"\xff" * (n - len(chunk))   # pad like a real read off-end
            return {"t": wire.OP_RESULT, "result": {"addr": addr, "data": chunk.hex()}}
        if verb == "spi.xfer":
            mosi = bytes.fromhex(a["mosi"])
            # echo back JEDEC for a 9F command, else zeros of the same length (full-duplex)
            if mosi[:1] == b"\x9f":
                miso = b"\x9f\xc2\x20\x16"[:len(mosi)].ljust(len(mosi), b"\x00")
            else:
                miso = b"\x00" * len(mosi)
            return {"t": wire.OP_RESULT, "result": {"miso": miso.hex()}}
        return wire.error(f"unhandled verb {verb}")

    return respond


def _spi_reg_respond(regs):
    """A scripted register file. A `spi.reg` WRITE returns the target's success shape
    `{"ok": True, "name": ...}`; a READ returns `{"name", "value"}` (no `ok`). A write to a
    read-only register name is rejected with `{"ok": False, ...}` so both paths are exercised.
    """
    def respond(msg):
        if msg.get("t") != wire.OP or msg.get("verb") != "spi.reg":
            return wire.error("unhandled")
        a = msg.get("args", {})
        name = a.get("name")
        if "value" not in a:                       # READ
            return {"t": wire.OP_RESULT, "result": {"name": name, "value": regs.get(name, "")}}
        if name == "locked":                       # WRITE rejected (read-only)
            return {"t": wire.OP_RESULT, "result": {"ok": False, "name": name,
                                                    "reason": "register is read-only"}}
        regs[name] = a["value"]                     # WRITE accepted
        return {"t": wire.OP_RESULT, "result": {"ok": True, "name": name}}

    return respond


def test_spi_reg_write_success_shape_is_not_rejected(capsys):
    # A WRSR step (`probe spi reg status --write 00`): the target returns
    # {"ok": True, "name": "status"} on a successful reg write. _report_write must render that as
    # success, NOT as "register write rejected". Regression guard for the gated-region unlock.
    srv, port = serve_mock(SPI_CAPS, _spi_reg_respond({"status": "3c"}))
    try:
        out = _run(["spi", "reg", "status", "--write", "00"], port, capsys)
        assert out.startswith("ok")
        assert "rejected" not in out
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_reg_write_genuine_reject_still_fails_loud(capsys):
    # A real reject ({"ok": False, ...}) must still exit nonzero with an honest one-line message,
    # not print a raw dict. The two paths must not be conflated.
    srv, port = serve_mock(SPI_CAPS, _spi_reg_respond({}))
    try:
        with pytest.raises(SystemExit) as ei:
            _run(["spi", "reg", "locked", "--write", "01"], port, capsys)
        assert "register write rejected" in str(ei.value)
        assert "read-only" in str(ei.value)
    finally:
        srv.shutdown()
        srv.server_close()


def test_capabilities_verb_set():
    assert "scan" in SPI_CAPS["verbs"] and "spi" in SPI_CAPS["verbs"]
    for gated in ("sniff", "inject", "replay"):
        assert gated not in SPI_CAPS["verbs"]


@pytest.mark.parametrize("gated", ["sniff", "inject", "replay"])
def test_gated_core_verbs_fail_clean(gated, capsys, tmp_path):
    srv, port = serve_mock(SPI_CAPS, _spi_respond(b""))
    try:
        if gated == "sniff":
            argv = ["sniff", "-w", str(tmp_path / "x.pcap"), "-c", "1"]
        elif gated == "inject":
            argv = ["inject", "--hex", "00"]
        else:
            argv = ["replay", "-r", str(tmp_path / "x.pcap")]
        with pytest.raises(SystemExit) as ei:
            _run(argv, port, capsys)
        assert f"'{gated}' is not supported on protocol 'spi'" in str(ei.value)
        assert "supported: scan, spi" in str(ei.value)
    finally:
        srv.shutdown()
        srv.server_close()


def test_scan_enumerates_jedec(capsys):
    srv, port = serve_mock(SPI_CAPS, _spi_respond(b""))
    try:
        out = _run(["scan"], port, capsys)
        assert "0xc22016" in out
        assert "MX25L3206E" in out
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_id(capsys):
    srv, port = serve_mock(SPI_CAPS, _spi_respond(b""))
    try:
        out = _run(["spi", "id"], port, capsys)
        assert "jedec=0xc22016" in out
        assert "macronix" in out
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_xfer_full_duplex(capsys):
    srv, port = serve_mock(SPI_CAPS, _spi_respond(b""))
    try:
        out = _run(["spi", "xfer", "--hex", "9f000000"], port, capsys)
        assert out.strip() == "9fc22016"
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_dump_writes_raw_binary(tmp_path, capsys):
    flash = bytes(range(64))
    srv, port = serve_mock(SPI_CAPS, _spi_respond(flash))
    try:
        out_bin = tmp_path / "flash.bin"
        out = _run(["spi", "dump", "--addr", "0", "--len", "64", "-w", str(out_bin)],
                   port, capsys)
        assert "dumped 64 byte(s)" in out
        assert out_bin.read_bytes() == flash
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_dump_optional_pcap_uses_dlt_148(tmp_path, capsys):
    flash = b"\xaa\xbb\xcc\xdd"
    srv, port = serve_mock(SPI_CAPS, _spi_respond(flash))
    try:
        out_bin = tmp_path / "flash.bin"
        out_pcap = tmp_path / "sess.pcap"
        _run(["spi", "dump", "--addr", "0", "--len", "4",
              "-w", str(out_bin), "--pcap", str(out_pcap)], port, capsys)
        dlt, recs = read_pcap(str(out_pcap))
        assert dlt == DLT_USER_PROBE_SPI == 148
        assert len(recs) == 1
        assert recs[0][0] == 2          # op byte == read
        assert recs[0].endswith(flash)
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_dump_length_ceiling_refused():
    from espilon_probe.protocols import spi

    class _B:
        def op(self, *a, **k):
            raise AssertionError("backend must not be called for an over-ceiling dump")

    with pytest.raises(ProbeError) as ei:
        spi.dump(_B(), spi.DUMP_MAX_BYTES + 1, "/tmp/should-not-write.bin")
    assert "exceeds the client ceiling" in str(ei.value)


def test_spi_read_over_ceiling_length_refused():
    # A single-shot `spi read --len` is not chunked, so an over-large len (e.g. 0x40000000 = 1 GiB)
    # would clock a gigabyte over USB. It is refused before it can reach the backend; a valid len
    # still round-trips. NEGATIVE test for the unbounded-read fix.
    from espilon_probe.protocols import spi

    class _B:
        def __init__(self):
            self.calls = []

        def op(self, verb, **k):
            self.calls.append((verb, k))
            return {"data": (b"\x00" * k["len"]).hex()}

    b = _B()
    with pytest.raises(ProbeError) as ei:
        spi.read(b, 0, spi.READ_MAX_BYTES + 1)
    assert "exceeds the single-read ceiling" in str(ei.value)
    assert b.calls == []                       # refused before ever reaching the backend
    # a valid length still works and reaches the backend
    res = spi.read(b, 0, 16)
    assert len(bytes.fromhex(res["data"])) == 16
    assert b.calls == [("spi.read", {"addr": 0, "len": 16, "cs": 0})]


def test_spi_dump_over_24bit_reach_refused_before_writing(tmp_path):
    # A dump range past the 24-bit address reach (0xFFFFFF) used to fail MID-LOOP at 16 MiB, leaving
    # a partial file. It must now refuse UP FRONT, before any file is opened, naming the 4-byte gap.
    # NEGATIVE test for the partial-file fix.
    from espilon_probe.protocols import spi

    class _B:
        def op(self, *a, **k):
            raise AssertionError("backend must not be called for an out-of-reach dump")

    out = tmp_path / "flash.bin"
    with pytest.raises(ProbeError) as ei:
        spi.dump(_B(), spi.DUMP_MAX_BYTES, str(out), addr=0)   # 32 MiB from 0 -> past the 16 MiB reach
    assert "4-byte addressing is not supported yet" in str(ei.value)
    assert not out.exists()                    # no partial file left on disk


def test_spi_read_non_positive_length_refused():
    # A single-shot `spi read --len` must be positive; a zero/negative length is refused before
    # it can reach the backend (matches the bound `spi dump` already enforces).
    from espilon_probe.protocols import spi

    class _B:
        def op(self, *a, **k):          # never reached: the count is checked first
            raise AssertionError("backend must not be called for a non-positive read")

    for bad in (0, -5):
        with pytest.raises(ProbeError) as ei:
            spi.read(_B(), 0, bad)
        assert "must be positive" in str(ei.value)


# --- malformed-backend-response robustness (Sprint 2 audit repros) ---

class _ScriptB:
    def __init__(self, result):
        self.result = result

    def op(self, verb, **k):
        return self.result


def test_scan_rows_null_result_is_clean_probe_error():
    from espilon_probe.protocols import spi
    with pytest.raises(ProbeError) as ei:
        spi.scan_rows(_ScriptB(None))          # explicit null result, not a missing key
    assert "null result" in str(ei.value)


def test_scan_rows_non_numeric_jedec_is_clean_probe_error():
    from espilon_probe.protocols import spi
    # A non-int, non-str jedec_id (a list) must refuse clean, not traceback in the formatter.
    with pytest.raises(ProbeError) as ei:
        spi.scan_rows(_ScriptB({"jedec_id": [1, 2, 3], "name": "x"}))
    assert "non-numeric jedec_id" in str(ei.value)


def test_cli_spi_id_null_result_exits_clean(capsys):
    def respond(msg):
        if msg.get("t") == wire.OP and msg.get("verb") == "spi.id":
            return {"t": wire.OP_RESULT, "result": None}
        return wire.error("unhandled")

    srv, port = serve_mock(SPI_CAPS, respond)
    try:
        with pytest.raises(SystemExit) as ei:
            _run(["spi", "id"], port, capsys)
        assert str(ei.value).startswith("probe:")
        assert "null result" in str(ei.value)
    finally:
        srv.shutdown()
        srv.server_close()


# --- what a player could not find out (lab "SPI NOR Flash Read-Lock Unlock", 2026-12-23) -----

def _wren_target(msg):
    a = msg.get("args", {})
    if a.get("value") is not None:
        return {"t": wire.OP_RESULT, "result": {"ok": False, "name": a["name"], "note": "WREN not set"}}
    return {"t": wire.OP_RESULT, "result": {"name": a.get("name"), "value": ""}}


def test_spi_reg_write_refused_gives_the_targets_note(capsys):
    srv, port = serve_mock(SPI_CAPS, _wren_target)
    try:
        with pytest.raises((ProbeError, SystemExit), match=r"register write rejected \(WREN not set\)$"):
            _run(["spi", "reg", "security", "--write", "00"], port, capsys)
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_reg_without_a_value_is_an_error_and_not_an_empty_register(capsys):
    srv, port = serve_mock(SPI_CAPS, _wren_target)
    try:
        with pytest.raises((ProbeError, SystemExit), match="no value for register 'foo'"):
            _run(["spi", "reg", "foo"], port, capsys)
    finally:
        srv.shutdown()
        srv.server_close()


def test_spi_reg_help_names_the_registers_and_the_write_enable(capsys):
    with pytest.raises(SystemExit):
        cli.main(["spi", "reg", "--help"])
    out = capsys.readouterr().out
    assert all(n in out for n in ("status2", "security", "wren")), out
