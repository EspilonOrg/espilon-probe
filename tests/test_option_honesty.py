"""Option honesty over the WHOLE command surface: every option has an effect, or is refused (exit 2).

The rule (probe 1.0): an option a command accepts either changes what reaches the target (the wire
messages, HELLO included, and the raw stream bytes), what is written locally (files, the `probe use`
config) or what is printed; or the command refuses it as a usage error, exit status 2. Parsing an
option and dropping it is the defect this file catches (`replay --freq` once was), and so is an
option that makes the command fail with status 1: a crash is not a refusal.

The walk is driven by the real parser: every leaf command `build_parser()` declares must be listed
in LEAVES (or in EXEMPT, with the reason and the test that covers it), and every option of every
leaf, plus every global option, must have a sample value here. A leaf or an option added later
without one fails this file and is named, so nothing new can dodge the check.

Each option is run against a recording target that answers every verb plausibly, on each protocol
the leaf meets, and compared with the leaf's baseline run on the same target:
  - exit 2                                  -> refused, honest;
  - exit 0 and anything observed differs    -> effect, honest;
  - the exit status declared for that sample -> honest: the status change IS the effect (only
                                               `uart send --expect`, whose job is the exit status);
  - anything else (same and exit 0, or exit 1) fails.
Two options are the default spelled out (`spi reg --read`, `i2c reg --read`): for them the test
asserts the run is identical to the baseline instead.
"""

import argparse
import json
import os
import select
import socket
import struct
import threading
import time

import pytest

from espilon_probe import cli
from espilon_probe.core.frame import DLT_USER_PROBE_SUBGHZ, Frame, PcapWriter
from espilon_probe.protocols import can, subghz

_CORE = ["scan", "sniff", "inject", "replay"]
_BANDS = [{"name": "433", "lo": 433050000, "hi": 434790000, "default": 433920000}]

PROTOCOLS = {
    "subghz": {"protocol": "subghz", "channels": [433920000, 868300000], "shape": "packet",
               "verbs": _CORE + ["subghz"], "pcap_dlt": DLT_USER_PROBE_SUBGHZ,
               "meta": {"bands": _BANDS}},
    "ble": {"protocol": "ble", "channels": [37, 38, 39], "verbs": _CORE + ["gatt"],
            "shape": "packet", "pcap_dlt": 256, "meta": {}},
    "can": {"protocol": "can", "channels": [], "verbs": list(_CORE), "shape": "packet",
            "pcap_dlt": 227, "meta": {}},
    "uart": {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream",
             "meta": {}},
    "jtag": {"protocol": "jtag", "channels": [], "verbs": ["scan", "jtag"],
             "shape": "transaction", "meta": {}},
    "spi": {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"], "shape": "transaction",
            "meta": {"chip_selects": [0, 1]}},
    "i2c": {"protocol": "i2c", "channels": [], "verbs": ["scan", "i2c"], "shape": "transaction",
            "meta": {}},
    "esp": {"protocol": "esp", "channels": [], "verbs": ["esp"], "shape": "transaction",
            "meta": {}},
}
OTHER_CAPS = {"protocol": "can", "channels": [], "verbs": list(_CORE), "shape": "packet",
              "pcap_dlt": 227, "meta": {}}


# --- a recording target that answers everything ----------------------------------------------------

def _op_result(verb: str, a: dict) -> dict:
    n = a.get("len") or a.get("n") or 1
    if verb == "gatt.enum":
        return {"characteristics": [{"handle": 0x11, "uuid": "fff1", "props": "read"},
                                    {"handle": 0x14, "uuid": "fff2", "props": "write"}]}
    if verb == "gatt.read":
        return {"value": "4f4b"}
    if verb == "jtag.scan_chain":
        return {"taps": [{"index": 0, "idcode": 0x4BA00477, "irlen": 4, "name": "cpu"}]}
    if verb == "jtag.idcode":
        return {"idcode": 0x4BA00477, "name": "cpu"}
    if verb == "jtag.halt":
        return {"state": "halted", "pc": 0x100}
    if verb == "jtag.resume":
        return {"state": "running"}
    if verb == "jtag.read":
        return {"words": [7] * int(a.get("words", 1))}
    if verb == "jtag.reg":
        return {"name": a["name"], "value": 1} if "name" in a else {"regs": {"pc": 1, "sp": 2}}
    if verb == "spi.id":
        return {"jedec_id": 0xEF4017, "name": "W25Q64"}
    if verb in ("spi.read", "i2c.read"):
        return {"data": "41" * int(n)}
    if verb in ("spi.reg", "i2c.reg"):
        return {"ok": True} if "value" in a else {"name": a.get("name"), "value": "00"}
    if verb == "spi.xfer":
        return {"miso": "ff" * (len(a.get("mosi", "")) // 2)}
    if verb == "i2c.scan":
        return {"devices": [{"addr": 0x50, "ack": True, "size": 256}]}
    if verb == "esp.summary":
        return {"efuses": [], "blocks": []}
    if verb == "esp.read_flash":
        return {"region": a.get("region"), "data": "41"}
    if verb == "esp.reboot":
        return {"banner": "boot\n"}
    if verb == "subghz.demod":
        return {"modulation": "ook", "bitrate": 2000}
    if verb == "subghz.bands":
        return {"bands": _BANDS}
    return {"ok": True}


class Target:
    """One recording v1 target: HELLO and every request are logged, a stream connection answers
    each write after a short delay (so a read window that is too short visibly misses it)."""

    DELAY = 0.6

    def __init__(self, caps):
        self.caps = caps
        self.log: list = []
        self._srv = socket.socket()
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self._srv.settimeout(0.05)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._stop.set()
        self._srv.close()

    def _accept(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _send(conn, msg):
        body = json.dumps(msg).encode()
        conn.sendall(struct.pack(">I", len(body)) + body)

    @staticmethod
    def _recv(f):
        head = f.read(4)
        if len(head) < 4:
            return None
        return json.loads(f.read(struct.unpack(">I", head)[0]))

    def _serve(self, conn):
        conn.settimeout(10)
        f = conn.makefile("rb")
        try:
            while True:
                m = self._recv(f)
                if m is None:
                    return
                self.log.append(m)
                t = m.get("t")
                if t == "hello":
                    self._send(conn, {"t": "welcome", "version": 1, "capabilities": self.caps})
                elif t == "stream_attach":
                    self._send(conn, {"t": "stream_ready"})
                    self._pump(conn)
                    return
                elif t == "scan":
                    self._send(conn, {"t": "scan_result", "items": [
                        {"name": "a", "freq": 433920000}, {"name": "b", "freq": 868300000},
                        {"name": "c", "freq": 915000000}]})
                elif t == "op":
                    self._send(conn, {"t": "op_result",
                                      "result": _op_result(m["verb"], m.get("args") or {})})
                elif t == "inject":
                    self._send(conn, {"t": "ack"})
                elif t == "replay":
                    self._send(conn, {"t": "replayed", "count": len(m.get("frames") or [])})
                elif t == "sniff":
                    self._send(conn, {"t": "frame", "ts": 1.0, "channel": 0, "raw": "0102",
                                      "direction": "rx", "protocol": "x", "meta": {}})
                    self._send(conn, {"t": "sniff_end", "count": 1})
                else:
                    self._send(conn, {"t": "error", "msg": "unhandled"})
        except (OSError, ValueError):
            return
        finally:
            conn.close()

    def _pump(self, conn):
        start = time.monotonic()
        banner_sent = False
        pending: list = []
        conn.setblocking(False)
        while not self._stop.is_set():
            now = time.monotonic()
            if not banner_sent and now - start >= self.DELAY:
                conn.sendall(b"boot> ")
                banner_sent = True
            for item in list(pending):
                if now >= item[0]:
                    conn.sendall(b"echo:" + item[1])
                    pending.remove(item)
            ready, _, _ = select.select([conn], [], [], 0.02)
            if ready:
                try:
                    chunk = conn.recv(4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    return
                self.log.append({"stream": chunk.hex()})
                pending.append((now + self.DELAY, chunk))


# --- the surface -----------------------------------------------------------------------------------

def _frame(proto, variant):
    payload = bytes([0xA0 + variant, 0x55, variant])
    if proto == "subghz":
        return subghz.encode_frame(payload, "433.92M", "ook", 2000)
    if proto == "can":
        # A whole SocketCAN frame: options that read its structure (--can-id-order) need one.
        return can.encode_frame(0x100 + variant, payload)
    return payload


def _pcap(path, proto, variant):
    with PcapWriter(str(path), PROTOCOLS[proto]["pcap_dlt"]) as pw:
        pw.write(Frame(ts=0.0, channel=0, raw=_frame(proto, variant), direction="tx"))
    return str(path)


# leaf path -> (protocols it runs on, baseline argv builder(proto, tmp) after the leaf words)
LEAVES = {
    ("info",): (["uart", "spi"], lambda p, t: []),
    ("scan",): (["ble", "subghz", "spi"], lambda p, t: []),
    ("sniff",): (["subghz", "ble", "can"], lambda p, t: ["-w", str(t / "base.pcap"), "-c", "1"]),
    ("inject",): (["subghz", "ble", "can"], lambda p, t: ["--hex", _frame(p, 1).hex()]),
    ("replay",): (["subghz", "ble", "can"], lambda p, t: ["-r", _pcap(t / "in.pcap", p, 1)]),
    ("use",): ([None], lambda p, t: ["--target", "tcp://127.0.0.1:1"]),
    ("gatt", "enum"): (["ble"], lambda p, t: []),
    ("gatt", "read"): (["ble"], lambda p, t: ["0x0011"]),
    ("gatt", "write"): (["ble"], lambda p, t: ["0x0014", "01"]),
    ("can", "send"): (["can"], lambda p, t: ["0x7df", "0201"]),
    ("can", "dump"): (["can"], lambda p, t: ["-w", str(t / "base.pcap"), "-c", "1"]),
    ("uart", "write"): (["uart"], lambda p, t: ["hi"]),
    ("uart", "read"): (["uart"], lambda p, t: []),
    ("uart", "send"): (["uart"], lambda p, t: ["hi"]),
    ("jtag", "scan-chain"): (["jtag"], lambda p, t: []),
    ("jtag", "idcode"): (["jtag"], lambda p, t: []),
    ("jtag", "halt"): (["jtag"], lambda p, t: []),
    ("jtag", "resume"): (["jtag"], lambda p, t: []),
    ("jtag", "read"): (["jtag"], lambda p, t: ["--addr", "0x100"]),
    ("jtag", "write"): (["jtag"], lambda p, t: ["--addr", "0x100", "--word", "1"]),
    ("jtag", "reg"): (["jtag"], lambda p, t: []),
    ("jtag", "dump"): (["jtag"], lambda p, t: ["--addr", "0x100", "--len", "8", "-w",
                                               str(t / "base.bin")]),
    ("spi", "id"): (["spi"], lambda p, t: []),
    ("spi", "read"): (["spi"], lambda p, t: ["--addr", "0", "--len", "4"]),
    ("spi", "write"): (["spi"], lambda p, t: ["--addr", "0", "--hex", "01"]),
    ("spi", "reg"): (["spi"], lambda p, t: ["status"]),
    ("spi", "xfer"): (["spi"], lambda p, t: ["--hex", "9f"]),
    ("spi", "dump"): (["spi"], lambda p, t: ["--len", "8", "-w", str(t / "base.bin")]),
    ("i2c", "scan"): (["i2c"], lambda p, t: []),
    ("i2c", "read"): (["i2c"], lambda p, t: ["--addr", "0x50", "-n", "4"]),
    ("i2c", "write"): (["i2c"], lambda p, t: ["--addr", "0x50", "--hex", "01"]),
    ("i2c", "reg"): (["i2c"], lambda p, t: ["config"]),
    ("i2c", "dump"): (["i2c"], lambda p, t: ["--addr", "0x50", "--size", "8", "-w",
                                             str(t / "base.bin")]),
    ("esp", "summary"): (["esp"], lambda p, t: []),
    ("esp", "burn-key"): (["esp"], lambda p, t: ["key0", "xts_aes_128", "--data", "00" * 32]),
    ("esp", "burn-efuse"): (["esp"], lambda p, t: ["SECURE_BOOT_EN", "1"]),
    ("esp", "read-protect"): (["esp"], lambda p, t: ["key0"]),
    ("esp", "write-flash"): (["esp"], lambda p, t: ["app", "00"]),
    ("esp", "read-flash"): (["esp"], lambda p, t: ["app"]),
    ("esp", "reboot"): (["esp"], lambda p, t: []),
    ("subghz", "demod"): (["subghz"], lambda p, t: []),
    ("subghz", "bands"): (["subghz"], lambda p, t: []),
}

# Leaves this harness cannot drive, each with why and where its options are proven instead.
EXEMPT = {
    ("wizard",): "interactive menu, needs a terminal; it declares no option",
    ("shell",): "a prompt, needs a terminal; it declares no option; tests/test_shell.py",
    ("demo",): "runs its own bundled target; it declares no option",
    ("release",): "stops a local bridge, declares no option; tests/test_release.py",
    ("uart", "console"): "needs an interactive terminal; tests/test_console.py drives --local-echo, "
                         "--eol and --replay-buffer through a pty and asserts each one's effect",
}

# The default spelled out: the run must be identical to the baseline.
DEFAULT_SPELLING = {(("spi", "reg"), "read"), (("i2c", "reg"), "read")}

_FLAG = "FLAG"
_SAMPLES = {
    "count": "2", "seconds": "0.5", "band": "433", "freq": "868.3M", "mod": "2fsk",
    "rate": "4000", "cs": "1", "tap": "1", "addr": "0x200", "words": "2", "word": "2",
    "len": "16", "size": "16", "eol": "lf", "timeout": "0", "data": "11" * 32, "reg": "0x10",
    "no_response": _FLAG, "no_read": _FLAG, "encrypt": _FLAG, "read": _FLAG,
    "backend": "fake", "baud": "9600", "spi_hz": "1M",
    "use_target": "tcp://127.0.0.1:2", "use_baud": "9600", "use_scan_secs": "3",
    "use_show": _FLAG, "use_clear": _FLAG, "can_id_order": "le",
}
# Samples whose whole point is the exit status.
_EXPECTED_RC = {"expect": 1}


def _sample(leaf, dest, proto, tmp, other_port):
    """argv tokens for one option, differing from the baseline. None means the harness does not
    know the option: the test then fails and names it."""
    caps = PROTOCOLS.get(proto) or {}
    if dest == "channel":
        chans = caps.get("channels") or [11]
        return str(chans[-1])
    if dest == "target":
        return f"tcp://127.0.0.1:{other_port}"
    if dest == "pcap":
        return str(tmp / "session.pcap")
    if dest == "expect":
        return "nomatch"
    if dest == "name" and leaf == ("jtag", "reg"):
        return "pc"
    if dest == "write":
        return "02" if leaf in (("spi", "reg"), ("i2c", "reg")) else str(tmp / "other.out")
    if dest == "hex":
        return _frame(proto, 2).hex() if leaf == ("inject",) else "02"
    if dest == "read" and leaf == ("inject",):
        path = tmp / "frame.bin"
        path.write_bytes(_frame(proto, 3))
        return str(path)
    if dest == "read" and leaf == ("replay",):
        return _pcap(tmp / "other.pcap", proto, 4)
    if dest == "read" and leaf == ("subghz", "demod"):
        return _pcap(tmp / "cap.pcap", "subghz", 5)
    if dest == "data_file":
        path = tmp / "content.bin"
        path.write_bytes(b"\x22" * 32)          # not the baseline's bytes
        return str(path)
    return _SAMPLES.get(dest)


# --- the walk ----------------------------------------------------------------------------------------

def _subparsers(parser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _leaf_parsers():
    out = {}

    def walk(parser, path):
        subs = _subparsers(parser)
        if not subs:
            out[path] = parser
        for name, sub in subs.items():
            walk(sub, path + (name,))
    for name, sub in _subparsers(cli.build_parser()).items():
        walk(sub, (name,))
    return out


def _options(parser):
    peers: dict = {}
    for group in parser._mutually_exclusive_groups:
        dests = {a.dest for a in group._group_actions}
        for d in dests:
            peers[d] = dests - {d}
    return [(a, peers.get(a.dest, set())) for a in parser._actions
            if a.option_strings and not isinstance(a, (argparse._HelpAction,
                                                       argparse._VersionAction))]


def _cases():
    for path, parser in _leaf_parsers().items():
        if path in EXEMPT:
            continue
        protos = LEAVES.get(path, ([None],))[0]
        opts = [(a, False) for a, _ in _options(parser)]
        if path == ("info",):
            opts += [(a, True) for a, _ in _options(cli.build_parser())]
        for action, is_global in opts:
            for proto in protos:
                yield pytest.param(path, action.dest, is_global, proto,
                                   id=f"{' '.join(path)}-{action.option_strings[-1]}-{proto}")


def _observe(argv, target, tmp, capfd, cfg_dir):
    del target.log[:]
    before = set(os.listdir(tmp))
    try:
        rc = cli.main(argv) or 0
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    out = capfd.readouterr().out                     # fd level: `uart send` writes to fd 1
    produced = []
    for name in sorted(set(os.listdir(tmp)) - before):
        path = tmp / name
        produced.append((name, path.read_bytes()))
        path.unlink()
    cfg = cfg_dir / "probe" / "config.json"
    stored = cfg.read_text() if cfg.exists() else None
    if cfg.exists():
        cfg.unlink()
    return rc, (list(target.log), produced, out, stored)


def _strip_peers(argv, parser, peers):
    """An exclusive option replaces its peer instead of colliding with it in argparse."""
    for peer in peers:
        peer_action = next(a for a, _ in _options(parser) if a.dest == peer)
        for opt in peer_action.option_strings:
            if opt in argv:
                i = argv.index(opt)
                del argv[i:i + (1 if peer_action.nargs == 0 else 2)]
    return argv


@pytest.mark.parametrize("path,dest,is_global,proto", list(_cases()))
def test_every_option_has_an_effect_or_is_refused(path, dest, is_global, proto, tmp_path, capfd,
                                                  monkeypatch):
    assert path in LEAVES, f"leaf `probe {' '.join(path)}` is not in LEAVES nor EXEMPT: add it"
    cfg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_dir))
    work = tmp_path / "w"
    work.mkdir()
    target = Target(PROTOCOLS.get(proto) or PROTOCOLS["ble"])
    other = Target(OTHER_CAPS)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{target.port}")
    from espilon_probe.backends.virtual import VirtualBackend

    class Fake(VirtualBackend):
        _transport_label = "fake"
    monkeypatch.setitem(cli._BACKENDS, "fake",
                        (lambda t, baud, verb: Fake(t, baud=baud), "stable"))
    try:
        base = list(path) + LEAVES[path][1](proto, work)
        rc0, obs0 = _observe(base, target, work, capfd, cfg_dir)
        assert rc0 == 0, f"baseline `probe {' '.join(base)}` failed on {proto}: nothing proven"

        value = _sample(path, dest, proto, work, other.port)
        assert value is not None, (
            f"option {dest!r} of `probe {' '.join(path)}` has no sample value in this harness: "
            "add one so its effect (or its refusal) is checked")
        tokens = [] if value == _FLAG else [value]
        parser = cli.build_parser() if is_global else _leaf_parsers()[path]
        action, peers = next((a, p) for a, p in _options(parser) if a.dest == dest)
        argv = _strip_peers(list(base), parser, peers)
        opt = action.option_strings[-1]
        argv = ([opt] + tokens + argv) if is_global else (argv + [opt] + tokens)
        rc, obs = _observe(argv, target, work, capfd, cfg_dir)
    finally:
        target.close()
        other.close()

    where = f"`probe {' '.join(argv)}` on {proto}"
    if (path, dest) in DEFAULT_SPELLING:
        assert rc == 0 and obs == obs0, f"{where} should be the default spelled out"
        return
    if rc == 2:
        return                                             # refused as a usage error: honest
    expected = _EXPECTED_RC.get(dest)
    if expected is not None and rc == expected:
        return                                  # the exit status is this option's effect (rc0 == 0)
    assert rc == 0, f"{where} exited {rc}: an option must work or be refused (exit 2), not fail"
    assert obs != obs0, (f"{where} exited 0 but nothing changed (wire, files, output, config): "
                         "the option is silently swallowed")


def test_every_leaf_is_walked_or_exempt():
    leaves = set(_leaf_parsers())
    assert len(leaves) == 47
    assert leaves == set(LEAVES) | set(EXEMPT)


def test_harness_discovers_options_from_the_parser():
    found = {(p, a.dest) for p, parser in _leaf_parsers().items() for a, _ in _options(parser)}
    for expected in [(("sniff",), "rate"), (("replay",), "freq"), (("scan",), "count"),
                     (("spi", "id"), "cs"), (("uart", "send"), "expect")]:
        assert expected in found
    assert {a.dest for a, _ in _options(cli.build_parser())} >= {"backend", "target", "baud",
                                                                  "spi_hz"}
