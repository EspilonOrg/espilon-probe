"""The exit-code contract and the options that must not be inert, as the 1.0 review found them.

  - A usage error is exit 2 and is caught BEFORE any connection when it needs no target: a negative
    count, an infinite window, a bad word count, invalid hex, a zero baud, a frequency that is not
    finite or does not fit the pseudo-header, a verb the selected backend cannot serve (no adapter
    daemon is spawned for `--backend ftdi i2c`).
  - An option the target cannot honour is refused instead of sent into the void: `--cs` outside
    the advertised chip-selects, `--channel` outside the advertised channels, `--baud` on a
    protocol that is not a UART line. `scan -c` is held client-side too, for a target that ignores
    the SCAN count.
  - The FT232H medium sets the SPI clock on every connection: a `--spi-hz` does not stay on the
    persistent daemon for the next command.
  - Robustness: a frame file too large for one wire message is refused, a JSON number with
    thousands of digits is a malformed frame on both sides, a closed stdout ends the run silently,
    and a stale config naming an unshipped backend says where the name comes from.
"""

import json
import os
import socket
import struct
import subprocess
import sys

import pytest

from espilon_probe import cli
from espilon_probe.bridges.media import ftdi
from espilon_probe.core import wire

from _mock_bridge import serve_mock

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
SUBGHZ = {"protocol": "subghz", "channels": [433920000], "shape": "packet", "pcap_dlt": 147,
          "verbs": ["scan", "sniff", "inject", "replay"], "meta": {}}
BLE = {"protocol": "ble", "channels": [37, 38, 39], "shape": "packet", "pcap_dlt": 256,
       "verbs": ["scan", "sniff", "inject", "replay", "gatt"], "meta": {}}
SPI = {"protocol": "spi", "channels": [], "shape": "transaction", "verbs": ["scan", "spi"],
       "meta": {}}
JTAG = {"protocol": "jtag", "channels": [], "shape": "transaction", "verbs": ["scan", "jtag"],
        "meta": {}}


def _run(argv, caps, monkeypatch, reply=None):
    """Run the CLI against a recording mock. Returns (rc, messages the target received, hello)."""
    log: list = []
    captured: dict = {}

    def respond(msg):
        log.append(msg)
        if reply is not None:
            return reply(msg)
        if msg.get("t") == wire.SCAN:
            return {"t": wire.SCAN_RESULT, "items": [{"name": f"d{i}"} for i in range(5)]}
        if msg.get("t") == wire.OP:
            return {"t": wire.OP_RESULT, "result": {"jedec_id": 0xEF4017, "ok": True}}
        if msg.get("t") == wire.SNIFF:
            return {"t": wire.SNIFF_END, "count": 0}
        if msg.get("t") == wire.INJECT:
            return {"t": wire.ACK}
        return wire.error("unhandled")

    srv, port = serve_mock(caps, respond, captured=captured)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        try:
            rc = cli.main(argv) or 0
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    finally:
        srv.shutdown()
        srv.server_close()
    return rc, log, captured.get("hello")


# --- usage errors, before any connection ---------------------------------------------------------

@pytest.mark.parametrize("argv,caps", [
    (["sniff", "-w", "x.pcap", "-c", "-1"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-t", "inf"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-t", "nan"], SUBGHZ),
    (["scan", "-c", "0"], BLE),
    (["jtag", "read", "--addr", "0x100", "--words", "-1"], JTAG),
    (["jtag", "read", "--addr", "-4"], JTAG),
    (["spi", "read", "--addr", "0", "--len", "0"], SPI),
    (["spi", "write", "--addr", "0", "--hex", "zz"], SPI),
    (["inject", "--hex", "zz"], SUBGHZ),
    (["--baud", "0", "info"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-c", "1", "--freq", "5G"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-c", "1", "--freq", "nan"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-c", "1", "--freq", "inf"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-c", "1", "--freq", "1e30M"], SUBGHZ),
    (["sniff", "-w", "x.pcap", "-c", "1", "--rate", "0"], SUBGHZ),
])
def test_usage_errors_are_rc2_before_connecting(argv, caps, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    rc, log, hello = _run(argv, caps, monkeypatch)
    err = capsys.readouterr().err
    assert rc == 2, err
    assert hello is None and not log                      # no connection was opened
    assert err.startswith("probe: ") and err.count("\n") == 1 and "Traceback" not in err


@pytest.mark.usefixtures("linux_host")
def test_ftdi_backend_refuses_a_verb_it_cannot_serve_without_spawning(monkeypatch, capsys):
    import espilon_probe.backends.serial as launcher

    def no_spawn(*a, **k):
        raise AssertionError("an adapter daemon was spawned")
    monkeypatch.setattr(launcher, "_spawn_daemon", no_spawn)
    monkeypatch.setattr(subprocess, "Popen", no_spawn)
    with pytest.raises(SystemExit) as ei:
        cli.main(["--backend", "ftdi", "i2c", "scan"])
    assert ei.value.code == 2
    assert "backend 'ftdi' serves info, scan, spi only" in capsys.readouterr().err


def test_stale_config_backend_names_the_config_file(monkeypatch, capsys):
    from espilon_probe import config
    path = config.config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"backend": "openocd"}, fh)
    with pytest.raises(SystemExit) as ei:
        cli.main(["info"])
    err = capsys.readouterr().err
    assert ei.value.code == 2
    assert f"unknown backend 'openocd' from {path}" in err
    assert "probe use --clear" in err


@pytest.mark.parametrize("verb", ["use", "demo"])
def test_global_options_on_client_only_commands_are_refused(verb, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--target", "tcp://127.0.0.1:1", verb])
    assert ei.value.code == 2
    assert "do not apply" in capsys.readouterr().err


# --- options the target cannot honour ------------------------------------------------------------

def test_cs_outside_the_advertised_chip_selects_is_refused(monkeypatch, capsys):
    rc, log, _ = _run(["spi", "id", "--cs", "1"], SPI, monkeypatch)
    assert rc == 2 and not log
    assert "chip-selects: 0" in capsys.readouterr().err


def test_cs_inside_the_advertised_chip_selects_is_sent(monkeypatch):
    caps = dict(SPI, meta={"chip_selects": [0, 1]})
    rc, log, _ = _run(["spi", "id", "--cs", "1"], caps, monkeypatch)
    assert rc == 0 and log[-1]["args"]["cs"] == 1


def test_no_cs_keeps_cs0_on_the_wire(monkeypatch):
    rc, log, _ = _run(["spi", "id"], SPI, monkeypatch)
    assert rc == 0 and log[-1]["args"]["cs"] == 0


def test_channel_outside_the_advertised_ones_is_refused(monkeypatch, tmp_path, capsys):
    rc, log, _ = _run(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", "--channel", "11"],
                      BLE, monkeypatch)
    assert rc == 2 and not [m for m in log if m.get("t") == wire.SNIFF]
    assert "not advertised" in capsys.readouterr().err


def test_baud_on_a_non_uart_protocol_is_refused(monkeypatch, capsys):
    rc, log, _ = _run(["--baud", "9600", "scan"], BLE, monkeypatch)
    assert rc == 2 and not log
    assert "does not apply to protocol 'ble'" in capsys.readouterr().err


def test_scan_count_is_held_client_side(monkeypatch, capsys):
    rc, log, _ = _run(["scan", "-c", "2"], BLE, monkeypatch)      # the mock ignores count: 5 rows
    out = capsys.readouterr().out
    assert rc == 0 and log[-1]["count"] == 2
    assert "d1" in out and "d2" not in out


# --- the FT232H clock does not stick to the daemon -----------------------------------------------

class _Port:
    def __init__(self):
        self.freqs = []

    def set_frequency(self, hz):
        self.freqs.append(hz)


def test_spi_clock_resets_on_the_next_connection():
    m = ftdi.SpiFtdiMedium("ftdi://fake/1")
    m._ports[0] = port = _Port()
    m.apply_config({"baud": 115200, "spi_hz": 1000})      # probe --spi-hz 1k spi id
    m.apply_config({"baud": 115200})                      # the next, plain, probe spi dump
    assert m._freq is None
    assert port.freqs == [1000.0, ftdi.DEFAULT_SPI_HZ]
    assert m.caps()["meta"]["freq"] == ftdi.DEFAULT_SPI_HZ


# --- robustness ----------------------------------------------------------------------------------

def test_inject_frame_file_too_large_is_refused_before_connecting(monkeypatch, tmp_path, capsys):
    path = tmp_path / "big.bin"
    with open(path, "wb") as fh:
        fh.truncate(wire.MAX_MSG)
    rc, log, hello = _run(["inject", "-r", str(path)], BLE, monkeypatch)
    assert rc == 2 and hello is None                       # a usage error, before connecting
    assert "larger than one wire message" in capsys.readouterr().err


def test_huge_json_number_is_a_malformed_frame():
    import io
    body = ('{"t":"welcome","version":' + "9" * 5000 + "}").encode()
    with pytest.raises(wire.ProtocolError):
        wire.decode(io.BytesIO(struct.pack(">I", len(body)) + body))
    deep = ("[" * 100000 + "]" * 100000).encode()
    with pytest.raises(wire.ProtocolError):
        wire.decode(io.BytesIO(struct.pack(">I", len(deep)) + deep))


def test_client_meets_a_huge_number_cleanly(monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    import threading

    def serve():
        c, _ = srv.accept()
        c.recv(4096)
        body = ('{"t":"welcome","version":' + "9" * 5000 + "}").encode()
        c.sendall(struct.pack(">I", len(body)) + body)
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{srv.getsockname()[1]}")
    with pytest.raises(SystemExit) as ei:
        cli.main(["info"])
    srv.close()
    assert str(ei.value).startswith("probe: ") and "internal error" not in str(ei.value)


def test_public_bridge_survives_a_huge_number_and_keeps_serving():
    import threading
    from espilon_probe.backends.virtual import VirtualBackend
    from espilon_probe.bridges.server import BridgeServer

    class Medium:
        shape = "transaction"

        def apply_config(self, config):
            pass

        def caps(self):
            return {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"],
                    "shape": "transaction", "meta": {}}

    server = BridgeServer(Medium(), "127.0.0.1", 0)
    port = server.bind()
    threading.Thread(target=server.serve_forever, kwargs={"idle_timeout": 10},
                     daemon=True).start()
    try:
        s = socket.create_connection(("127.0.0.1", port))
        body = ('{"t":"hello","version":' + "9" * 5000 + "}").encode()
        s.sendall(struct.pack(">I", len(body)) + body)
        s.settimeout(5)
        # refused: one ERROR naming the codec fault (wire-protocol.md section 8), then the close
        r = s.makefile("rb")
        reply = wire.decode(r)
        assert reply["t"] == wire.ERROR and reply["msg"].startswith("bad frame: "), reply
        assert r.read() == b""
        s.close()
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:  # and the next client is served
            assert b.capabilities().protocol == "spi"
    finally:
        server.close()


def test_closed_stdout_is_silent():
    env = dict(os.environ, PYTHONPATH=_SRC)
    env.pop("PROBE_DEBUG", None)
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from espilon_probe.cli import main;"
                             " sys.exit(main())", "--help"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    proc.stdout.close()                                    # the reader is gone before any write
    err = proc.stderr.read().decode()
    proc.wait(timeout=30)
    assert err == ""
    assert proc.returncode == 1


# --- second review pass (609cdc8) ----------------------------------------------------------------

def test_scan_column_headers_are_rendered_safe_and_bounded(monkeypatch, capsys):
    long_key = "k" * 100_000
    rows = [{"n\x1b[2Jame": "a", long_key: "b", "addr": "x"}]
    rc, _, _ = _run(["scan"], BLE, monkeypatch,
                    reply=lambda m: {"t": wire.SCAN_RESULT, "items": rows})
    out = capsys.readouterr().out
    assert rc == 0
    assert "\x1b" not in out and "n\\x1b[2Jame" in out
    assert max(len(line) for line in out.splitlines()) < 1000


@pytest.mark.parametrize("banner", ["ESP-ROM:esp32\r\nboot: ok\r\n",
                                    "ESP-ROM:esp32\r\nboot: ok\r\n".encode().hex()])
def test_esp_reboot_banner_crlf_becomes_lf(banner, monkeypatch, capsys):
    caps = {"protocol": "esp", "channels": [], "shape": "transaction", "verbs": ["esp"],
            "meta": {}}
    rc, _, _ = _run(["esp", "reboot"], caps, monkeypatch,
                    reply=lambda m: {"t": wire.OP_RESULT, "result": {"banner": banner}})
    out = capsys.readouterr().out
    assert rc == 0
    assert out.startswith("ESP-ROM:esp32\nboot: ok\n")
    assert "\\x0d" not in out and "\r" not in out


@pytest.mark.skipif(not os.path.exists("/dev/zero"),
                    reason="needs /dev/zero, an endless file (POSIX)")
def test_inject_frame_from_an_endless_file_is_bounded(monkeypatch, capsys):
    import time
    start = time.monotonic()
    rc, log, hello = _run(["inject", "-r", "/dev/zero"], BLE, monkeypatch)
    assert rc == 2 and hello is None
    assert time.monotonic() - start < 10
    assert "larger than one wire message" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["uart", "read", "-t", "nan"], ["uart", "read", "-t", "-1"],
                                  ["uart", "read", "-t", "inf"],
                                  ["uart", "send", "hi", "-t", "inf"],
                                  ["uart", "send", "hi", "-t", "nan"]])
def test_uart_timeouts_are_validated_before_connecting(argv, monkeypatch, capsys):
    caps = {"protocol": "uart", "channels": [], "shape": "stream", "verbs": ["scan", "uart"],
            "meta": {}}
    rc, log, hello = _run(argv, caps, monkeypatch)
    err = capsys.readouterr().err
    assert rc == 2 and hello is None
    assert err.startswith("probe: -t/--timeout")


def test_uart_timeout_zero_stays_a_quick_poll():
    from espilon_probe.cli import _require_timeout
    assert _require_timeout(0.0, "-t/--timeout") == 0.0


def _subghz_pcap(tmp_path):
    from espilon_probe.core.frame import Frame, PcapWriter
    from espilon_probe.protocols import subghz
    path = tmp_path / "c.pcap"
    with PcapWriter(str(path), 147) as pw:
        pw.write(Frame(ts=0.0, channel=0, raw=subghz.encode_frame(b"\x01", "433.92M", "ook"),
                       direction="rx"))
    return str(path)


def _radio_reply(msg):
    t = msg.get("t")
    if t == wire.SNIFF:
        return {"t": wire.SNIFF_END, "count": 0}
    if t == wire.INJECT:
        return {"t": wire.ACK}
    if t == wire.REPLAY:
        return {"t": wire.REPLAYED, "count": 1}
    return wire.error("unhandled")


@pytest.mark.parametrize("argv", [
    ["sniff", "-w", "{tmp}/s.pcap", "-c", "1", "--freq", "868.3M"],
    ["inject", "--hex", "01", "--freq", "868.3M", "--mod", "ook"],
    ["replay", "-r", "{pcap}", "--freq", "868.3M"],
])
def test_freq_off_the_advertised_channels_warns_but_runs(argv, monkeypatch, tmp_path, capsys):
    pcap = _subghz_pcap(tmp_path)
    argv = [a.format(tmp=tmp_path, pcap=pcap) for a in argv]
    rc, log, _ = _run(argv, SUBGHZ, monkeypatch, reply=_radio_reply)
    err = capsys.readouterr().err
    assert rc == 0                              # a receiver may be tuned anywhere: no refusal
    assert [m for m in log if m.get("t") in (wire.SNIFF, wire.INJECT, wire.REPLAY)]
    assert "target advertises 433.92 MHz" in err


def test_freq_on_an_advertised_channel_is_silent(monkeypatch, tmp_path, capsys):
    rc, _, _ = _run(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", "--freq", "433.92M"],
                    SUBGHZ, monkeypatch, reply=_radio_reply)
    assert rc == 0 and "advertises" not in capsys.readouterr().err
