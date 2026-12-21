"""sub-GHz radio options on the packet verbs: what each one puts on the wire, and where it refuses.

  - `replay --freq/--mod/--rate` rewrite the 8-byte pseudo-header of every frame before it is sent
    (docs/design/protocols/subghz.md: an explicit flag overrides the captured header). Nothing changes on
    the wire format: the frames are still DLT 147 frames, only their header fields differ.
  - `sniff --mod/--rate` travel in the optional SNIFF `radio` object; `channel` still carries the
    frequency in Hz for a server that predates `radio`.
  - `inject` on sub-GHz without `--freq` is accepted only when the bytes already are a full
    pseudo-header frame. Raw bytes with no radio header used to be "injected" and go nowhere.
  - Outside sub-GHz the radio options are a usage error (exit 2), not silently ignored.
"""

import pytest

from espilon_probe import cli
from espilon_probe.core import wire
from espilon_probe.core.errors import ProbeError
from espilon_probe.core.frame import DLT_USER_PROBE_SUBGHZ, Frame, PcapWriter
from espilon_probe.protocols import subghz

from _mock_bridge import serve_mock

SUBGHZ_CAPS = {"protocol": "subghz", "channels": [433920000, 868300000],
               "verbs": ["scan", "sniff", "inject", "replay", "subghz"], "shape": "packet",
               "pcap_dlt": DLT_USER_PROBE_SUBGHZ, "meta": {}}
CAN_CAPS = {"protocol": "can", "channels": [], "verbs": ["scan", "sniff", "inject", "replay"],
            "shape": "packet", "pcap_dlt": 227, "meta": {}}


def _bridge(caps, log):
    def respond(msg):
        log.append(msg)
        t = msg.get("t")
        if t == wire.INJECT:
            return {"t": wire.ACK}
        if t == wire.REPLAY:
            return {"t": wire.REPLAYED, "count": len(msg.get("frames") or [])}
        if t == wire.SNIFF:
            return {"t": wire.SNIFF_END, "count": 0}
        return wire.error("unhandled")
    return serve_mock(caps, respond)


def _main(argv, caps, monkeypatch):
    log: list[dict] = []
    srv, port = _bridge(caps, log)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        try:
            rc = cli.main(argv) or 0
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    finally:
        srv.shutdown()
        srv.server_close()
    return rc, log


def _sent(log, t):
    return [m for m in log if m.get("t") == t]


def _pcap(path, frames, dlt=DLT_USER_PROBE_SUBGHZ):
    with PcapWriter(str(path), dlt) as pw:
        for raw in frames:
            pw.write(Frame(ts=0.0, channel=0, raw=raw, direction="rx", protocol="subghz"))
    return str(path)


CAPTURED = [subghz.encode_frame(b"\x8e\x8e\x88", "433.92M", "ook", 2000),
            subghz.encode_frame(b"\x01\x02", "433.92M", "ook", 2000)]


# --- pure protocol helper -----------------------------------------------------------------------

def test_rewrite_header_overrides_only_what_is_given():
    raw = CAPTURED[0]
    assert subghz.rewrite_header(raw) == raw
    out = subghz.decode_frame(subghz.rewrite_header(raw, freq="868.3M"))
    assert out == {"freq": 868_300_000, "mod": "ook", "rate": 2000, "payload": b"\x8e\x8e\x88"}
    out = subghz.decode_frame(subghz.rewrite_header(raw, mod="2fsk", rate=4800))
    assert out == {"freq": 433_920_000, "mod": "2fsk", "rate": 4800, "payload": b"\x8e\x8e\x88"}


def test_rewrite_header_refuses_a_frame_it_cannot_read():
    # Never guess the radio params of a malformed capture: refuse, do not paste a header on it.
    with pytest.raises(ProbeError):
        subghz.rewrite_header(b"\x01\x02\x03", freq="868.3M")
    with pytest.raises(ProbeError):
        subghz.rewrite_header(CAPTURED[0], mod="am")


# --- replay -------------------------------------------------------------------------------------

def test_replay_without_overrides_sends_the_capture_as_is(tmp_path, monkeypatch):
    rc, log = _main(["replay", "-r", _pcap(tmp_path / "c.pcap", CAPTURED)], SUBGHZ_CAPS, monkeypatch)
    assert rc == 0
    assert _sent(log, wire.REPLAY)[-1]["frames"] == [f.hex() for f in CAPTURED]


def test_replay_freq_mod_rate_rewrite_every_frame(tmp_path, monkeypatch):
    rc, log = _main(["replay", "-r", _pcap(tmp_path / "c.pcap", CAPTURED),
                     "--freq", "868.3M", "--mod", "2fsk", "--rate", "4800"],
                    SUBGHZ_CAPS, monkeypatch)
    assert rc == 0
    sent = [subghz.decode_frame(bytes.fromhex(h)) for h in _sent(log, wire.REPLAY)[-1]["frames"]]
    assert [(s["freq"], s["mod"], s["rate"]) for s in sent] == [(868_300_000, "2fsk", 4800)] * 2
    assert [s["payload"] for s in sent] == [b"\x8e\x8e\x88", b"\x01\x02"]


def test_replay_override_refuses_a_frame_without_a_header(tmp_path, monkeypatch):
    pcap = _pcap(tmp_path / "bad.pcap", [CAPTURED[0], b"\x01\x02\x03"])
    rc, log = _main(["replay", "-r", pcap, "--freq", "868.3M"], SUBGHZ_CAPS, monkeypatch)
    assert rc == 1
    assert not _sent(log, wire.REPLAY)                    # nothing half-sent


@pytest.mark.parametrize("flag,value", [("--freq", "868.3M"), ("--mod", "ook"), ("--rate", "2000")])
def test_replay_radio_options_outside_subghz_are_a_usage_error(flag, value, tmp_path, monkeypatch,
                                                               capsys):
    pcap = _pcap(tmp_path / "can.pcap", [b"\x00\x00\x07\xdf\x02\x01"], dlt=227)
    rc, log = _main(["replay", "-r", pcap, flag, value], CAN_CAPS, monkeypatch)
    assert rc == 2
    assert "apply to subghz only" in capsys.readouterr().err
    assert not _sent(log, wire.REPLAY)


# --- sniff --------------------------------------------------------------------------------------

def test_sniff_sends_mod_and_rate_in_the_radio_field(tmp_path, monkeypatch):
    rc, log = _main(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1",
                     "--freq", "433.92M", "--mod", "OOK", "--rate", "2400"],
                    SUBGHZ_CAPS, monkeypatch)
    assert rc == 0
    sniff = _sent(log, wire.SNIFF)[-1]
    assert sniff["channel"] == 433_920_000           # an older server still reads the frequency
    assert sniff["radio"] == {"freq": 433_920_000, "mod": "ook", "rate": 2400}


def test_sniff_without_radio_options_keeps_the_historical_message(tmp_path, monkeypatch):
    rc, log = _main(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1"], SUBGHZ_CAPS, monkeypatch)
    assert rc == 0
    assert set(_sent(log, wire.SNIFF)[-1]) == {"t", "count", "seconds", "channel"}


def test_sniff_refuses_an_unknown_modulation(tmp_path, monkeypatch):
    rc, log = _main(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", "--mod", "am"],
                    SUBGHZ_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.SNIFF)


def test_sniff_freq_and_channel_together_is_a_usage_error(tmp_path, monkeypatch):
    rc, log = _main(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", "--freq", "433.92M",
                     "--channel", "868300000"], SUBGHZ_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.SNIFF)


@pytest.mark.parametrize("flag,value", [("--freq", "868.3M"), ("--mod", "ook"), ("--rate", "2000")])
def test_sniff_radio_options_outside_subghz_are_a_usage_error(flag, value, tmp_path, monkeypatch):
    rc, log = _main(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", flag, value],
                    CAN_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.SNIFF)


def test_channel_on_a_protocol_without_channels_is_a_usage_error(tmp_path, monkeypatch, capsys):
    rc, log = _main(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", "--channel", "11"],
                    CAN_CAPS, monkeypatch)
    assert rc == 2
    assert "advertises no channels" in capsys.readouterr().err
    rc, log = _main(["inject", "--hex", "0102", "--channel", "11"], CAN_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.INJECT)


# --- inject -------------------------------------------------------------------------------------

def test_inject_raw_bytes_without_radio_params_is_refused(monkeypatch, capsys):
    rc, log = _main(["inject", "--hex", "8e8e88"], SUBGHZ_CAPS, monkeypatch)
    assert rc == 2
    assert "needs --freq and --mod, or a full pseudo-header frame" in capsys.readouterr().err
    assert not _sent(log, wire.INJECT)


def test_inject_full_pseudo_header_frame_is_sent_verbatim(monkeypatch, capsys):
    rc, log = _main(["inject", "--hex", CAPTURED[0].hex()], SUBGHZ_CAPS, monkeypatch)
    assert rc == 0
    assert [m["frame"] for m in _sent(log, wire.INJECT)] == [CAPTURED[0].hex()]
    assert capsys.readouterr().out.strip() == "injected"


def test_inject_frame_file_without_header_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "f.bin"
    path.write_bytes(b"\x8e\x8e\x88")
    rc, log = _main(["inject", "-r", str(path)], SUBGHZ_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.INJECT)


@pytest.mark.parametrize("extra", [["--mod", "ook"], ["--rate", "2000"]])
def test_inject_mod_or_rate_without_freq_is_a_usage_error(extra, monkeypatch):
    rc, log = _main(["inject", "--hex", CAPTURED[0].hex()] + extra, SUBGHZ_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.INJECT)


def test_inject_with_freq_and_mod_builds_the_header(monkeypatch):
    rc, log = _main(["inject", "--hex", "8e8e88", "--freq", "433.92M", "--mod", "ook",
                     "--rate", "2400"], SUBGHZ_CAPS, monkeypatch)
    assert rc == 0
    inj = _sent(log, wire.INJECT)[-1]
    assert inj["channel"] == 433_920_000
    assert subghz.decode_frame(bytes.fromhex(inj["frame"])) == {
        "freq": 433_920_000, "mod": "ook", "rate": 2400, "payload": b"\x8e\x8e\x88"}


@pytest.mark.parametrize("flag,value", [("--freq", "868.3M"), ("--mod", "ook"), ("--rate", "2000")])
def test_inject_radio_options_outside_subghz_are_a_usage_error(flag, value, monkeypatch):
    rc, log = _main(["inject", "--hex", "0102", flag, value], CAN_CAPS, monkeypatch)
    assert rc == 2
    assert not _sent(log, wire.INJECT)
