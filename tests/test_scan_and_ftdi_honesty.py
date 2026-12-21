"""Gaps found by the hardware validation protocol (P6), under the same rule as the packet verbs:
every option has an effect or fails loud, and the real media never report silence as data.

  - `scan -t/-c/--band` on a transaction bus enumerate (jtag/spi/i2c) used to be dropped in silence:
    the enumerate is one fixed transaction, so the options are a usage error there.
  - `scan -c` on the socketcan medium was accepted and ignored: it now stops the listen window once
    that many distinct arbitration ids were seen.
  - the FT232H medium had a clock setting (`spi_hz` in HELLO.config) nothing could send: `--spi-hz`
    sends it, and is a usage error on a protocol that is not SPI.
  - an absent SPI chip reads as a floating (all ones) or grounded (all zeros) bus: the JEDEC id
    `0xffffff`/`0x000000` is an error, never a part number.
  - the medium is named `ftdi-spi`, the backend `ftdi`: `probe-bridge --medium ftdi` is an alias.
"""

import collections
import time

import pytest

from espilon_probe import cli
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.bridges.media import socketcan as sc
from espilon_probe.bridges.media.ftdi import SpiFtdiMedium
from espilon_probe.core import wire
from espilon_probe.protocols import can

from _mock_bridge import serve_mock

SPI_CAPS = {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"], "shape": "transaction",
            "meta": {}}


def _rc(fn):
    try:
        return fn() or 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1


def _spi_bridge(log):
    def respond(msg):
        log.append(msg)
        if msg.get("t") == wire.OP and msg.get("verb") == "spi.id":
            return {"t": wire.OP_RESULT, "result": {"jedec_id": 0xEF4017, "name": "W25Q64"}}
        return wire.error("unhandled")
    return respond


# --- scan options on a transaction enumerate ----------------------------------------------------

@pytest.mark.parametrize("extra", [["-t", "2"], ["-c", "1"], ["--band", "433"]])
def test_scan_options_on_a_bus_enumerate_are_a_usage_error(extra, monkeypatch, capsys):
    log: list[dict] = []
    srv, port = serve_mock(SPI_CAPS, _spi_bridge(log))
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        assert _rc(lambda: cli.main(["scan"] + extra)) == 2
    finally:
        srv.shutdown()
        srv.server_close()
    assert "does not apply" in capsys.readouterr().err
    assert not log                                          # nothing ran on the bus


def test_plain_scan_on_a_bus_enumerate_still_works(monkeypatch, capsys):
    log: list[dict] = []
    srv, port = serve_mock(SPI_CAPS, _spi_bridge(log))
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        assert _rc(lambda: cli.main(["scan"])) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    assert "W25Q64" in capsys.readouterr().out


# --- socketcan scan -c ---------------------------------------------------------------------------

def test_socketcan_scan_count_stops_on_distinct_ids():
    m = sc.CanMedium("vcan0")
    m._sock = object()                       # open enough for scan(); no real socket is touched
    m._fifo = collections.deque(can.encode_frame(cid, b"\x01") for cid in (0x100, 0x100, 0x200,
                                                                           0x300))
    start = time.monotonic()
    rows = m.scan(seconds=2.0, count=2)
    assert time.monotonic() - start < 1.0    # stopped early, did not sit out the 2 s window
    assert rows == [{"id": "0x100"}, {"id": "0x200"}]
    assert len(m._fifo) == 4                 # a scan only looks: every frame stays buffered


def test_socketcan_scan_without_count_keeps_the_whole_window():
    m = sc.CanMedium("vcan0")
    m._sock = object()
    m._fifo = collections.deque(can.encode_frame(cid, b"\x01") for cid in (0x100, 0x200, 0x300))
    start = time.monotonic()
    rows = m.scan(seconds=0.3)
    assert time.monotonic() - start >= 0.3
    assert [r["id"] for r in rows] == ["0x100", "0x200", "0x300"]


# --- --spi-hz -------------------------------------------------------------------------------------

def _fake_ftdi(monkeypatch, port):
    """Stand the virtual tunnel in for the ftdi launcher: same client code, no adapter needed."""
    from espilon_probe.backends.virtual import VirtualBackend

    class FakeFtdi(VirtualBackend):
        _transport_label = "ftdi"

    status = cli._BACKENDS["ftdi"][1]
    monkeypatch.setitem(cli._BACKENDS, "ftdi",
                        (lambda target, baud, verb: FakeFtdi(f"tcp://127.0.0.1:{port}"), status))


@pytest.mark.usefixtures("linux_host")
def test_spi_hz_travels_in_hello_config(monkeypatch):
    captured: dict = {}
    srv, port = serve_mock(SPI_CAPS, _spi_bridge([]), captured=captured)
    _fake_ftdi(monkeypatch, port)
    try:
        assert _rc(lambda: cli.main(["--backend", "ftdi", "--spi-hz", "1M", "spi", "id"])) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    assert captured["hello"]["config"] == {"spi_hz": 1_000_000}    # no line rate asked, none sent


def test_spi_hz_on_the_virtual_backend_is_refused_before_connecting(monkeypatch, capsys):
    log: list[dict] = []
    captured: dict = {}
    srv, port = serve_mock(SPI_CAPS, _spi_bridge(log), captured=captured)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        assert _rc(lambda: cli.main(["--spi-hz", "1M", "spi", "id"])) == 2
    finally:
        srv.shutdown()
        srv.server_close()
    assert "--backend ftdi only" in capsys.readouterr().err
    assert "hello" not in captured                      # no connection was made


def test_hello_config_is_unchanged_without_spi_hz(monkeypatch):
    captured: dict = {}
    srv, port = serve_mock(SPI_CAPS, _spi_bridge([]), captured=captured)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        cli.main(["spi", "id"])
    finally:
        srv.shutdown()
        srv.server_close()
    assert captured["hello"]["config"] == {}                       # nothing asked, nothing sent


@pytest.mark.parametrize("value", ["0", "-5", "fast", "1e99"])
def test_spi_hz_refuses_a_bad_value(value, monkeypatch):
    _fake_ftdi(monkeypatch, 1)                          # never reached: refused before connecting
    assert _rc(lambda: cli.main(["--backend", "ftdi", "--spi-hz", value, "spi", "id"])) == 2


def test_spi_hz_on_a_non_spi_protocol_is_a_usage_error(monkeypatch):
    caps = {"protocol": "can", "channels": [], "verbs": ["scan"], "shape": "packet",
            "pcap_dlt": 227, "meta": {}}
    log: list[dict] = []
    srv, port = serve_mock(caps, lambda m: log.append(m) or {"t": wire.SCAN_RESULT, "items": []})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        assert _rc(lambda: cli.main(["--spi-hz", "1M", "scan"])) == 2
    finally:
        srv.shutdown()
        srv.server_close()
    assert not log


# --- FT232H: absent chip, medium alias -------------------------------------------------------------

class _FakePort:
    def __init__(self, reply):
        self.reply = reply

    def exchange(self, out, readlen, start=True, stop=True):
        return self.reply[:readlen]


@pytest.mark.parametrize("reply", [b"\xff\xff\xff", b"\x00\x00\x00"])
def test_ftdi_absent_chip_is_an_error_not_a_jedec_id(reply):
    m = SpiFtdiMedium("ftdi://ftdi:232h/1")
    m._ctrl = object()
    m._ports[0] = _FakePort(reply)
    with pytest.raises(RuntimeError) as ei:
        m.op("spi.id", {})
    assert "no SPI chip answered" in str(ei.value)
    with pytest.raises(RuntimeError):
        m.scan()


def test_ftdi_real_jedec_id_still_reads():
    m = SpiFtdiMedium("ftdi://ftdi:232h/1")
    m._ctrl = object()
    m._ports[0] = _FakePort(b"\xef\x40\x17")
    assert m.op("spi.id", {})["jedec_id"] == 0xEF4017


def test_bridge_medium_ftdi_is_an_alias_of_ftdi_spi():
    assert isinstance(bridge_cli._make_medium("ftdi", "ftdi://ftdi:232h/1", 115200), SpiFtdiMedium)
    assert isinstance(bridge_cli._make_medium("ftdi-spi", "ftdi://ftdi:232h/1", 115200),
                      SpiFtdiMedium)
