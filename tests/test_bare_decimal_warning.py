"""A bare number is decimal, and probe now says so when it was probably meant as hex (1.1.2).

`can send 244 0100` sent ID 0xF4 and `spi read --addr 1000` read 0x3E8, silently: testers coming
from candump, i2cdetect or a datasheet type hex without its 0x. What a number means does not
change. One stderr line names the value in hex when the text reads like hex (cli._probably_hex has
the rule), never for a count, a length, a speed or a timeout, and stdout stays as it was.
"""

import pytest

from espilon_probe import cli, shell
from espilon_probe.core import wire
from espilon_probe.protocols import can

from _mock_bridge import serve_mock

CAN = {"protocol": "can", "shape": "packet", "verbs": ["scan", "sniff", "inject"],
       "channels": [], "meta": {}}
SPI = {"protocol": "spi", "shape": "transaction", "verbs": ["scan", "spi"], "channels": [],
       "meta": {}}
I2C = {"protocol": "i2c", "shape": "transaction", "verbs": ["scan", "i2c"], "channels": [],
       "meta": {}}
JTAG = {"protocol": "jtag", "shape": "transaction", "verbs": ["scan", "jtag"], "channels": [],
        "meta": {}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in ("ESP_PROBE", "ESP_PROBE_TARGET", "ESP_PROBE_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(shell, "START_WAIT", 0.0)


def _lab(caps, seen):
    def respond(msg):
        seen.append(msg)
        if msg.get("t") == wire.INJECT:
            return {"t": wire.ACK}
        verb = msg.get("verb", "")
        if verb.endswith(".read") or verb == "jtag.read":
            return {"t": wire.OP_RESULT, "result": {"data": "00", "words": [0]}}
        return {"t": wire.OP_RESULT, "result": {"ok": True}}
    return serve_mock(caps, respond)


def _run(caps, argv, monkeypatch, capsys):
    seen = []
    srv, port = _lab(caps, seen)
    try:
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        assert cli.main(argv) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    out, err = capsys.readouterr()
    return out, err, seen


# --- the rule -------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, kind", [
    ("244", "can_id"), ("10", "can_id"), ("7DF0", None), ("1000", "can_id"),   # CAN: hex by habit
    ("50", "i2c_addr"), ("10", "i2c_addr"), ("77", "i2c_addr"),               # i2cdetect's form
    ("1000", "addr"), ("100", "addr"), ("8000", "addr"), ("20000000", "addr"),
    ("40000004", "addr"), ("1234", "handle"), ("100", "handle"),
])
def test_text_that_reads_like_hex_is_flagged(text, kind):
    if kind is None:
        return                              # not a number at all: refused elsewhere, not flagged
    assert cli._probably_hex(text, kind) is True


@pytest.mark.parametrize("text, kind", [
    ("0", "can_id"), ("7", "can_id"), ("0x244", "can_id"), ("0X244", "can_id"),
    ("1FFFFFFF0", "can_id"), ("999999999", "can_id"),       # its hex reading is no CAN ID
    ("104", "i2c_addr"), ("80", "i2c_addr"), ("9", "i2c_addr"),  # 0x104, 0x80: no 7-bit address
    ("4096", "addr"), ("256", "addr"), ("1024", "addr"), ("12", "addr"), ("16", "addr"),
    ("256000", "addr"), ("123456789", "addr"), ("536870912", "addr"),
    ("17", "handle"), ("42", "handle"), ("65536", "handle"),
    ("+100", "addr"), (" 100", "addr"), ("1_000", "addr"), ("１０００", "addr"),
])
def test_text_that_reads_as_decimal_is_not_flagged(text, kind):
    assert cli._probably_hex(text, kind) is False


# --- what the commands say ----------------------------------------------------------------------

def test_can_send_244_still_sends_0xf4_and_says_so_once(monkeypatch, capsys):
    out, err, seen = _run(CAN, ["can", "send", "244", "0100"], monkeypatch, capsys)
    assert out == "sent\n"                                   # stdout as before, for scripts
    frame = bytes.fromhex([m for m in seen if m.get("t") == wire.INJECT][0]["frame"])
    assert can.decode_frame(frame)[0] == 0xF4                # the meaning did not change
    assert err == ("probe: warning: arbitration id 244 is decimal, 0x0f4; "
                   "for hex, write 0x244\n")


def test_can_send_with_0x_or_one_digit_says_nothing(monkeypatch, capsys):
    for argv in (["can", "send", "0x244", "0100"], ["can", "send", "7", "00"]):
        out, err, _ = _run(CAN, argv, monkeypatch, capsys)
        assert (out, err) == ("sent\n", "")


def test_spi_read_1000_warns_and_a_length_never_does(monkeypatch, capsys):
    out, err, seen = _run(SPI, ["spi", "read", "--addr", "1000", "--len", "1000"],
                          monkeypatch, capsys)
    op = [m for m in seen if m.get("t") == wire.OP][0]
    assert op["args"]["addr"] == 1000 and op["args"]["len"] == 1000
    assert err == "probe: warning: address 1000 is decimal, 0x000003e8; for hex, write 0x1000\n"


def test_spi_read_4096_is_taken_as_meant(monkeypatch, capsys):
    _, err, _ = _run(SPI, ["spi", "read", "--addr", "4096", "--len", "16"], monkeypatch, capsys)
    assert err == ""


def test_i2c_address_50_warns_104_does_not(monkeypatch, capsys):
    _, err, _ = _run(I2C, ["i2c", "read", "--addr", "50", "-n", "1"], monkeypatch, capsys)
    assert err == "probe: warning: slave address 50 is decimal, 0x32; for hex, write 0x50\n"
    _, err, _ = _run(I2C, ["i2c", "read", "--addr", "104", "-n", "1"], monkeypatch, capsys)
    assert err == ""


def test_jtag_read_prints_its_address_in_hex_and_warns(monkeypatch, capsys):
    out, err, _ = _run(JTAG, ["jtag", "read", "--addr", "20000000"], monkeypatch, capsys)
    assert out == "0x01312d00: 0x00000000\n"               # the line already showed it in hex
    assert err.startswith("probe: warning: address 20000000 is decimal, 0x01312d00;")


def test_the_warning_comes_before_a_usage_error_never(monkeypatch, capsys):
    """A command refused for its usage says only that: no warning on top."""
    monkeypatch.setenv("ESP_PROBE", "tcp://127.0.0.1:1")
    with pytest.raises(SystemExit) as e:
        cli.main(["spi", "read", "--addr", "1000", "--len", "0"])
    assert e.value.code == 2
    assert "warning" not in capsys.readouterr().err


def test_the_shell_warns_the_same(capsys):
    seen = []
    srv, port = _lab(CAN, seen)
    try:
        sh = shell.Shell({})
        sh.handle(f"export ESP_PROBE=tcp://127.0.0.1:{port}")
        capsys.readouterr()
        sh.handle("send 244 0100")
        out, err = capsys.readouterr()
        assert out == "sent\n"
        assert err == ("probe: warning: arbitration id 244 is decimal, 0x0f4; "
                       "for hex, write 0x244\n")
        sh.handle("send 0x244 0100")
        assert capsys.readouterr() == ("sent\n", "")
    finally:
        srv.shutdown()
        srv.server_close()
