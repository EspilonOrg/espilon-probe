"""Wire v1 backward compatibility, checked across a real process boundary.

The 1.0 client must keep working against every target deployed today. Those targets carry the
0.1.0 `core/wire.py` (md5 abffd65e), so the test pins that exact file as `compat/wire_v010.py` and
proves three things:

  1. frozen byte vectors: a v1 HELLO / WELCOME / SNIFF is still exactly the same bytes, and the old
     decoder reads every message the new client sends (the new fields are only additions);
  2. end to end, against `compat/v1_peer.py` running in ANOTHER process on the vendored codec: the
     real CLI drives info, scan, sniff with the new radio fields, inject (accepted and refused),
     replay with header overrides, a transaction write and a stream console. A codec change on the
     client side (say a little-endian length prefix) cannot hide here, because the other end of the
     socket never imports the client's `core/wire.py`;
  3. the same scenarios against an external v1 server package (the private lab kit), when
     PROBE_COMPAT_SERVER names one or more directories holding `espilon_probe_bridge` (os.pathsep
     separated). Parts 1 and 2 need nothing external and always run; only part 3 skips without it.
"""

import hashlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys

import pytest

from espilon_probe import cli
from espilon_probe.core import wire
from espilon_probe.core.frame import DLT_USER_PROBE_SUBGHZ, Frame, PcapWriter
from espilon_probe.protocols import subghz

from _host import minimal_env

COMPAT = pathlib.Path(__file__).resolve().parent / "compat"
WIRE_V010_MD5 = "abffd65e6c88680fd6e7a857da60eb79"

# Frozen v1 messages, produced by the 0.1.0 codec. Never regenerate these from the current code:
# they are the reference the current code is held to.
HELLO_V1 = b'\x00\x00\x002{"t":"hello","version":1,"config":{"baud":115200}}'
WELCOME_V1 = (b'\x00\x00\x00\x82{"t":"welcome","version":1,"capabilities":{"protocol":"spi",'
              b'"channels":[],"verbs":["scan","spi"],"shape":"transaction","meta":{}}}')
SNIFF_V1 = b'\x00\x00\x00:{"t":"sniff","count":1,"seconds":null,"channel":433920000}'


def _v010():
    spec = importlib.util.spec_from_file_location("wire_v010_ref", COMPAT / "wire_v010.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["wire_v010_ref"] = mod
    spec.loader.exec_module(mod)
    return mod


# --- 1. frozen vectors --------------------------------------------------------------------------

def test_vendored_codec_is_the_deployed_one():
    assert hashlib.md5((COMPAT / "wire_v010.py").read_bytes()).hexdigest() == WIRE_V010_MD5


def test_v1_messages_encode_to_the_frozen_bytes():
    assert wire.encode(wire.hello({"baud": 115200})) == HELLO_V1
    caps = {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"], "shape": "transaction",
            "meta": {}}
    assert wire.encode(wire.welcome(caps)) == WELCOME_V1
    assert wire.encode({"t": "sniff", "count": 1, "seconds": None, "channel": 433920000}) == SNIFF_V1


def test_frozen_v1_messages_decode():
    assert wire.decode(io.BytesIO(HELLO_V1)) == {"t": "hello", "version": 1,
                                                 "config": {"baud": 115200}}
    welcome = wire.decode(io.BytesIO(WELCOME_V1))
    assert welcome["t"] == "welcome" and welcome["capabilities"]["protocol"] == "spi"


def test_the_old_decoder_reads_every_new_message():
    old = _v010()
    new = [wire.hello({"baud": 115200}, client="espilon-probe/x"),
           wire.welcome({"protocol": "spi"}, server="probe-bridge/x"),
           {"t": "sniff", "count": 1, "seconds": None, "channel": 433920000,
            "radio": {"freq": 433920000, "mod": "ook", "rate": 2000}}]
    for msg in new:
        assert old.decode(io.BytesIO(wire.encode(msg))) == msg
    assert old.decode(io.BytesIO(wire.encode(new[0])))["config"] == {"baud": 115200}


# --- 2 and 3. end to end against a v1 peer in another process ------------------------------------

_KITS = [p for p in os.environ.get("PROBE_COMPAT_SERVER", "").split(os.pathsep) if p]
_PEERS = [pytest.param(None, id="v1-reference")] + [
    pytest.param(k, id=f"kit{i}") for i, k in enumerate(_KITS)]


@pytest.mark.skipif(not _KITS, reason="set PROBE_COMPAT_SERVER to also run every scenario below "
                                      "against an external v1 server package (the lab kit)")
def test_external_server_packages_are_exercised():
    for root in _KITS:
        assert (pathlib.Path(root) / "espilon_probe_bridge" / "server.py").is_file(), root


@pytest.fixture(params=_PEERS)
def peer(request, tmp_path, monkeypatch):
    procs = []

    def start(device):
        log = tmp_path / f"{device}.log"
        log.touch()
        cmd = [sys.executable, "-I", str(COMPAT / "v1_peer.py"), "--device", device,
               "--log", str(log)]
        if request.param:
            cmd += ["--kit", request.param]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=minimal_env())
        procs.append(proc)
        line = proc.stdout.readline()
        assert line.startswith("PORT "), f"peer did not start: {line!r} {proc.stderr.read()!r}"
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{int(line.split()[1])}")

        def seen():
            return [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
        return seen

    yield start
    for proc in procs:
        proc.kill()
        proc.wait()


def _rc(argv):
    try:
        return cli.main(argv) or 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1


def test_info_and_hello(peer, capsys):
    seen = peer("radio")
    assert _rc(["info"]) == 0
    assert "protocol: subghz" in capsys.readouterr().out
    hellos = [r["rx"] for r in seen() if r.get("rx", {}).get("t") == "hello"]
    if hellos and "version" in hellos[0]:                   # the reference peer logs the whole HELLO
        assert hellos[0]["config"] == {}                 # no rate asked, none sent
        assert hellos[0]["client"].startswith("espilon-probe/")
    assert not [r for r in seen() if "decode_error" in r]


def test_scan(peer, capsys):
    peer("radio")
    assert _rc(["scan"]) == 0
    assert "remote" in capsys.readouterr().out


def test_sniff_with_radio_fields(peer, tmp_path, capsys):
    peer("radio")
    assert _rc(["sniff", "-w", str(tmp_path / "s.pcap"), "-c", "1", "--freq", "433.92M",
                "--mod", "ook"]) == 0
    assert "captured 1 frame(s)" in capsys.readouterr().out


def test_inject_with_radio_params(peer, capsys):
    seen = peer("radio")
    assert _rc(["inject", "--hex", "8e8e88", "--freq", "433.92M", "--mod", "ook"]) == 0
    assert capsys.readouterr().out.strip() == "injected"
    sent = [bytes.fromhex(r["accepted"]) for r in seen() if "accepted" in r]
    assert subghz.decode_frame(sent[-1])["payload"] == b"\x8e\x8e\x88"


def test_inject_refused_by_the_target_is_rc1(peer, capsys):
    seen = peer("radio")
    assert _rc(["inject", "--hex", "dead", "--freq", "433.92M", "--mod", "ook"]) == 1
    assert "injected" not in capsys.readouterr().out
    assert not [r for r in seen() if "accepted" in r]


def test_replay_with_header_override(peer, tmp_path):
    seen = peer("radio")
    pcap = tmp_path / "c.pcap"
    with PcapWriter(str(pcap), DLT_USER_PROBE_SUBGHZ) as pw:
        pw.write(Frame(ts=0.0, channel=0, raw=subghz.encode_frame(b"\x42", "868.3M", "2fsk", 4800),
                       direction="rx", protocol="subghz"))
    assert _rc(["replay", "-r", str(pcap), "--freq", "433.92M", "--mod", "ook"]) == 0
    sent = subghz.decode_frame(bytes.fromhex([r for r in seen() if "accepted" in r][-1]["accepted"]))
    assert (sent["freq"], sent["mod"], sent["rate"]) == (433920000, "ook", 4800)


def test_transaction_write(peer, capsys):
    peer("bus")
    assert _rc(["spi", "reg", "status", "--write", "02"]) == 0
    assert capsys.readouterr().out == "ok name=status\n"


def test_unserved_op_is_rc1(peer):
    peer("bus")
    assert _rc(["spi", "id"]) == 1


def test_stream_console(peer, capfd):
    peer("console")
    assert _rc(["uart", "send", "help", "-t", "1"]) == 0
    assert "echo:help" in capfd.readouterr().out             # uart send writes raw bytes to fd 1
