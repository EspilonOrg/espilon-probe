"""Every leaf command against a hostile target: no raw control byte and no Python repr on the
terminal.

A remote target controls every field it sends. The client renders all of it through one safe
rendering (core.render.safe_text): control bytes escaped, containers as `k=v` / `a, b`, booleans as
true/false. This walks every leaf `build_parser()` declares and answers each request with values
built to break a naive renderer: escape sequences, bells, newlines that would forge a line, nested
dicts and lists, an ERROR whose message is itself a dict. Every field name the CLI reads is
collected from the source, so a field added later is covered without editing this file. Whatever
the command does with that (success or a clean failure), stdout and stderr must stay clean.

`uart read` / `uart send` are byte-faithful by contract (a raw console, like screen or picocom):
their stdout carries the device bytes untouched, so only their stderr is checked. `uart console`,
`wizard` and `demo` do not talk to the target given here (terminal-only, or their own bundled one).
"""

import argparse
import json
import pathlib
import re
import socket
import struct
import threading

import pytest

from espilon_probe import cli

ROOT = pathlib.Path(__file__).resolve().parent.parent / "src" / "espilon_probe"
EVIL = "evil\x1b[31m\x07\r\nforged\x9b\u2028forged\u202eright\u200b\ufeff"
EVIL_DICT = {"k\x1b]0;x\x07": ["v\x1b[2J", {"deep": EVIL}], "flag": True}

_FIELDS = sorted(set(re.findall(r"""\.get\(\s*["']([a-z_]+)["']""",
                                "\n".join(p.read_text() for p in [ROOT / "cli.py"] +
                                          sorted((ROOT / "protocols").glob("*.py"))))))

PROTO_OF = {"gatt": "ble", "can": "can", "uart": "uart", "jtag": "jtag", "spi": "spi",
            "i2c": "i2c", "esp": "esp", "subghz": "subghz"}
CORE = ["scan", "sniff", "inject", "replay"]

LEAF_ARGS = {
    ("sniff",): ["-w", "{tmp}/s.pcap", "-c", "2"], ("inject",): ["--hex", "0102"],
    ("replay",): ["-r", "{tmp}/in.pcap"], ("gatt", "read"): ["0x0011"],
    ("gatt", "write"): ["0x0014", "01"], ("can", "send"): ["0x7df", "0201"],
    ("can", "dump"): ["-w", "{tmp}/c.pcap", "-c", "2"], ("uart", "write"): ["hi"],
    ("uart", "send"): ["hi", "-t", "0"], ("uart", "read"): ["-t", "0"],
    ("jtag", "read"): ["--addr", "0x100"], ("jtag", "write"): ["--addr", "0x100", "--word", "1"],
    ("jtag", "dump"): ["--addr", "0", "--len", "8", "-w", "{tmp}/j.bin"],
    ("spi", "read"): ["--addr", "0", "--len", "4"], ("spi", "write"): ["--addr", "0", "--hex", "01"],
    ("spi", "reg"): ["status"], ("spi", "xfer"): ["--hex", "9f"],
    ("spi", "dump"): ["--len", "8", "-w", "{tmp}/s.bin"],
    ("i2c", "read"): ["--addr", "0x50", "-n", "4"], ("i2c", "write"): ["--addr", "0x50", "--hex", "01"],
    ("i2c", "reg"): ["config"], ("i2c", "dump"): ["--addr", "0x50", "--size", "8", "-w", "{tmp}/i.bin"],
    ("esp", "burn-key"): ["key0", "xts_aes_128", "--data", "00" * 32],
    ("esp", "burn-efuse"): ["SECURE_BOOT_EN", "1"], ("esp", "read-protect"): ["key0"],
    ("esp", "write-flash"): ["app", "00"], ("esp", "read-flash"): ["app"],
    ("use",): ["--show"],
}
NOT_A_TARGET = {("wizard",), ("shell",), ("demo",), ("uart", "console")}
RAW_STDOUT = {("uart", "read"), ("uart", "send")}


def _caps(path):
    proto = PROTO_OF.get(path[0], "subghz")
    return {"protocol": proto, "channels": [433920000, EVIL], "shape":
            "stream" if proto == "uart" else "packet", "pcap_dlt": 147,
            "verbs": CORE + [path[0]] + ["gatt", "jtag", "spi", "i2c", "esp", "subghz", "uart"],
            "meta": {"bands": [{"name": "433", "lo": 1, "hi": 2, "default": EVIL}]}}


def _value(variant):
    return {"str": EVIL, "dict": EVIL_DICT, "list": [EVIL_DICT, EVIL, True]}[variant]


def _hostile(caps, variant):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.05)
    stop = threading.Event()

    def send(c, m):
        b = json.dumps(m).encode()
        c.sendall(struct.pack(">I", len(b)) + b)

    def serve(c):
        f = c.makefile("rb")
        try:
            while True:
                head = f.read(4)
                if len(head) < 4:
                    return
                m = json.loads(f.read(struct.unpack(">I", head)[0]))
                t = m.get("t")
                if t == "hello":
                    send(c, {"t": "welcome", "version": 1, "capabilities": caps, "server": EVIL})
                elif variant == "error":
                    send(c, {"t": "error", "msg": EVIL_DICT})
                elif t == "stream_attach":
                    send(c, {"t": "stream_ready"})
                    c.sendall(EVIL.encode())
                    return
                elif t == "scan":
                    send(c, {"t": "scan_result", "items": [{k: _value(variant) for k in _FIELDS}]})
                elif t == "op":
                    send(c, {"t": "op_result", "result": {k: _value(variant) for k in _FIELDS}})
                elif t == "sniff":
                    send(c, {"t": "frame", "ts": EVIL, "channel": EVIL, "raw": EVIL, "meta": EVIL})
                    send(c, {"t": "sniff_end", "count": EVIL})
                else:
                    send(c, {"t": "ack", "ok": False, "reason": _value(variant),
                             "count": _value(variant)})
        except (OSError, ValueError):
            return
        finally:
            c.close()

    def accept():
        while not stop.is_set():
            try:
                c, _ = srv.accept()
            except OSError:
                continue
            threading.Thread(target=serve, args=(c,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()

    def close():
        stop.set()
        srv.close()
    return srv.getsockname()[1], close


def _leaves():
    def subs(p):
        for a in p._actions:
            if isinstance(a, argparse._SubParsersAction):
                return a.choices
        return {}
    out = []

    def walk(p, path):
        s = subs(p)
        if not s:
            out.append(path)
        for name, sp in s.items():
            walk(sp, path + (name,))
    for name, sp in subs(cli.build_parser()).items():
        walk(sp, (name,))
    return out


# Everything but \t and \n of the controls, the line and paragraph separators, the bidi
# controls, the zero-width characters and the BOM.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f\u2028\u2029\u200b-\u200f"
                      r"\u202a-\u202e\u2066-\u2069\ufeff]")
_REPR = re.compile(r"""\{'|\['|': |\bTrue\b|\bFalse\b|\bNone\b""")


def test_the_walk_covers_all_47_leaves():
    assert len(_leaves()) == 47                    # 45, `probe release` and `probe shell`
    assert len(_FIELDS) > 40                       # the field harvest is not vacuous


@pytest.mark.parametrize("variant", ["str", "dict", "list", "error"])
@pytest.mark.parametrize("path", [p for p in _leaves() if p not in NOT_A_TARGET],
                         ids=lambda p: "-".join(p))
def test_no_raw_control_byte_and_no_repr_reaches_the_terminal(path, variant, tmp_path, capfd,
                                                              monkeypatch):
    from espilon_probe.core.frame import Frame, PcapWriter
    with PcapWriter(str(tmp_path / "in.pcap"), 147) as pw:
        pw.write(Frame(ts=0.0, channel=0, raw=b"\x01", direction="tx"))
    port, close = _hostile(_caps(path), variant)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    monkeypatch.delenv("PROBE_DEBUG", raising=False)
    argv = list(path) + [a.format(tmp=tmp_path) for a in LEAF_ARGS.get(path, [])]
    try:
        try:
            cli.main(argv)
        except SystemExit as e:
            if isinstance(e.code, str):
                print(e.code, file=__import__("sys").stderr)    # what the interpreter would print
    finally:
        close()
    cap = capfd.readouterr()
    streams = [("stderr", cap.err)] + ([] if path in RAW_STDOUT else [("stdout", cap.out)])
    for name, text in streams:
        assert not _CONTROL.search(text), f"raw control byte on {name}: {text!r}"
        assert not _REPR.search(text), f"Python repr on {name}: {text!r}"


@pytest.mark.parametrize("path", [("scan",)], ids=["scan"])
def test_hostile_row_keys_become_safe_bounded_column_headers(path, capfd, monkeypatch):
    # The scan table's column names are the row KEYS: as target-supplied as the values.
    from _mock_bridge import serve_mock
    rows = [{"n\x1b[2Jame": EVIL, "k" * 100_000: 1, "{'a': 1}": True, "addr": "x"}]
    srv, port = serve_mock(_caps(path), lambda m: {"t": "scan_result", "items": rows})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        cli.main(list(path))
    finally:
        srv.shutdown()
        srv.server_close()
    out = capfd.readouterr().out
    assert not _CONTROL.search(out), out[:300]
    assert max(len(line) for line in out.splitlines()) < 2000
