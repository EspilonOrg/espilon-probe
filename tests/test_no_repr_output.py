"""No Python repr on stdout, and no "injected" for an inject the target did not accept.

A successful write used to print `ok {'name': 'wren'}`: the extra result fields as a raw Python
dict. It now prints `ok` and the fields as sorted `key=value` pairs, every value through the same
control-byte escaping the scan table uses (the fields are target-supplied).

`inject` used to print "injected" for any reply that was not an ERROR frame. The only reply that
means "transmitted" is a bare ACK; an ACK that carries a refusal (`ok: false`, an `error` or a
`reason`), or a reply of another type, is a failure (exit 1).
"""

import pytest

from espilon_probe import cli
from espilon_probe.core import wire
from espilon_probe.core.errors import ProbeError

from _mock_bridge import serve_mock


def test_report_write_renders_sorted_key_values(capsys):
    cli._report_write({"ok": True, "name": "wren", "addr": 4096, "verified": False})
    assert capsys.readouterr().out == "ok addr=0x00001000 name=wren verified=false\n"


def test_report_write_plain_ok(capsys):
    cli._report_write({"ok": True})
    assert capsys.readouterr().out == "ok\n"


def test_report_write_containers_and_control_bytes(capsys):
    cli._report_write({"ok": True, "regs": {"a": 1}, "tags": ["x", "y"], "note": "a\nb\x1b[2J"})
    out = capsys.readouterr().out
    assert out == "ok note=a\\x0ab\\x1b[2J regs=a=1 tags=x, y\n"
    assert not set("{}'") & set(out)


SPI_CAPS = {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"], "shape": "transaction",
            "meta": {}}


def test_spi_reg_write_through_the_cli(monkeypatch, capsys):
    srv, port = serve_mock(SPI_CAPS, lambda m: {"t": wire.OP_RESULT,
                                                "result": {"ok": True, "name": "wren"}})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        cli.main(["spi", "reg", "status", "--write", "02"])
    finally:
        srv.shutdown()
        srv.server_close()
    assert capsys.readouterr().out == "ok name=wren\n"


CAN_CAPS = {"protocol": "can", "channels": [], "verbs": ["scan", "sniff", "inject", "replay"],
            "shape": "packet", "pcap_dlt": 227, "meta": {}}


def _inject(reply, monkeypatch):
    srv, port = serve_mock(CAN_CAPS, lambda m: reply)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        cli.main(["inject", "--hex", "000007df02010d"])
    finally:
        srv.shutdown()
        srv.server_close()


def test_bare_ack_prints_injected(monkeypatch, capsys):
    _inject({"t": wire.ACK}, monkeypatch)
    assert capsys.readouterr().out == "injected\n"


@pytest.mark.parametrize("reply,why", [
    ({"t": wire.ACK, "ok": False}, "refused"),
    ({"t": wire.ACK, "error": "radio busy"}, "radio busy"),
    ({"t": wire.ACK, "reason": "no carrier"}, "no carrier"),
    ({"t": wire.OP_RESULT, "result": {}}, "unexpected reply"),
])
def test_an_ack_that_signals_a_refusal_is_a_failure(reply, why, monkeypatch, capsys):
    with pytest.raises(SystemExit) as ei:
        _inject(reply, monkeypatch)
    assert why in str(ei.value)
    assert "injected" not in capsys.readouterr().out


def test_replay_rejects_a_reply_of_the_wrong_type(tmp_path, monkeypatch):
    from espilon_probe.core.frame import Frame, PcapWriter
    pcap = tmp_path / "c.pcap"
    with PcapWriter(str(pcap), 227) as pw:
        pw.write(Frame(ts=0.0, channel=0, raw=b"\x00\x00\x07\xdf\x02\x01", direction="tx"))
    srv, port = serve_mock(CAN_CAPS, lambda m: {"t": wire.ACK})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        with pytest.raises(SystemExit) as ei:
            cli.main(["replay", "-r", str(pcap)])
    finally:
        srv.shutdown()
        srv.server_close()
    assert "unexpected reply" in str(ei.value)


def test_backend_inject_raises_probe_error_directly(monkeypatch):
    from espilon_probe.backends.virtual import VirtualBackend
    srv, port = serve_mock(CAN_CAPS, lambda m: {"t": wire.ACK, "ok": False, "reason": "jammed"})
    try:
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
            with pytest.raises(ProbeError) as ei:
                b.inject(b"\x01")
        assert str(ei.value) == "inject refused by target (jammed)"
    finally:
        srv.shutdown()
        srv.server_close()
