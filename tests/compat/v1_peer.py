"""A v1 target server for the compatibility tests, run in its OWN process.

It speaks the wire through `wire_v010.py`, a byte-for-byte copy of `core/wire.py` as released in
0.1.0 (md5 abffd65e, the copy every deployed target image carries), never through the client's
current `core/wire.py`. A codec change on the client side therefore meets the old codec on the
other end of a real socket, which is the only way such a break shows.

    python -I v1_peer.py --device radio|bus|console --log LOG [--kit DIR]

Without `--kit` it serves with a minimal built-in v1 server written against the vendored module.
With `--kit DIR` (a directory holding an external `espilon_probe_bridge` server package) it serves
with that package instead, its `from espilon_probe.core import wire` resolved to the vendored copy
through a throwaway shim package. Prints `PORT <n>` once listening, then serves until killed.
The devices are generic test doubles; every frame they accept and every message the built-in
server decodes is appended to LOG as one JSON line, so a test can assert what the old side read.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import socketserver
import struct
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WIRE_V010 = os.path.join(HERE, "wire_v010.py")

# 8-byte sub-GHz pseudo-header, restated here so the peer imports nothing from the client:
# u32 freq_hz | u8 modulation | u16 bitrate | u8 payload_len, little-endian.
_PHDR = struct.Struct("<IBHB")
SUBGHZ_DLT = 147
REFUSED_PAYLOAD = b"\xde\xad"


def _log(path, record):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def _radio_payload(raw: bytes) -> bytes:
    """The payload of a pseudo-header frame, or ValueError (the device refuses it)."""
    if len(raw) < _PHDR.size:
        raise ValueError("not a sub-GHz radio frame")
    _, _, _, plen = _PHDR.unpack(raw[:_PHDR.size])
    if len(raw) - _PHDR.size != plen:
        raise ValueError("not a sub-GHz radio frame")
    return raw[_PHDR.size:]


BEACON = _PHDR.pack(433_920_000, 1, 2000, 3) + b"\x8e\x8e\x88"

CAPS = {
    "radio": {"protocol": "subghz", "channels": [433920000], "shape": "packet",
              "verbs": ["scan", "sniff", "inject", "replay", "subghz"], "pcap_dlt": SUBGHZ_DLT,
              "meta": {}},
    "bus": {"protocol": "spi", "channels": [], "shape": "transaction",
            "verbs": ["scan", "sniff", "inject", "replay", "spi"], "pcap_dlt": 147, "meta": {}},
    "console": {"protocol": "uart", "channels": [], "shape": "stream",
                "verbs": ["scan", "sniff", "inject", "replay", "uart"], "pcap_dlt": 147,
                "meta": {}},
}


# --- built-in v1 server (vendored codec) ---------------------------------------------------------

def serve_builtin(device: str, log: str) -> int:
    spec = importlib.util.spec_from_file_location("wire_v010", WIRE_V010)
    wire = importlib.util.module_from_spec(spec)
    sys.modules["wire_v010"] = wire              # dataclasses resolve the module by name
    spec.loader.exec_module(wire)
    console_out = bytearray(b"boot> ")
    lock = threading.Lock()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            r, w = self.rfile, self.wfile
            try:
                hello = wire.decode(r)
            except Exception as e:                       # the old codec could not read the client
                _log(log, {"decode_error": str(e)})
                return
            _log(log, {"rx": hello})
            if not isinstance(hello, dict) or hello.get("t") != wire.HELLO:
                wire.send(w, wire.error("expected hello"))
                return
            wire.send(w, wire.welcome(CAPS[device]))
            while True:
                try:
                    msg = wire.decode(r)
                except Exception as e:
                    _log(log, {"decode_error": str(e)})
                    return
                if msg is None:
                    return
                _log(log, {"rx": msg})
                t = msg.get("t")
                if t == wire.STREAM_ATTACH and device == "console":
                    wire.send(w, wire.stream_ready())
                    self._pump()
                    return
                wire.send(w, self._reply(t, msg))

        def _reply(self, t, msg):
            if t == wire.SCAN:
                return {"t": wire.SCAN_RESULT, "items": [{"name": "remote", "freq": 433920000}]}
            if t == wire.OP and device == "bus" and msg.get("verb") == "spi.reg":
                return {"t": wire.OP_RESULT,
                        "result": {"ok": True, "name": (msg.get("args") or {}).get("name")}}
            if t == wire.INJECT and device == "radio":
                try:
                    payload = _radio_payload(bytes.fromhex(msg.get("frame", "")))
                except ValueError as e:
                    return wire.error(f"bad request: {e}")
                if payload == REFUSED_PAYLOAD:
                    return wire.error("bad request: refused by the test device")
                _log(log, {"accepted": msg.get("frame")})
                return {"t": wire.ACK}
            if t == wire.REPLAY and device == "radio":
                for hexf in msg.get("frames", []):
                    _log(log, {"accepted": hexf})
                return {"t": wire.REPLAYED, "count": len(msg.get("frames", []))}
            if t == wire.SNIFF and device == "radio":
                wire.send(self.wfile, wire.Frame(ts=1.0, channel=433920000, raw=BEACON,
                                                 protocol="subghz").to_msg())
                return {"t": wire.SNIFF_END, "count": 1}
            return wire.error(f"not supported by this lab: {t}")

        def _pump(self):
            import select
            conn = self.connection
            while True:
                with lock:
                    out, console_out[:] = bytes(console_out), b""
                if out:
                    conn.sendall(out)
                ready, _, _ = select.select([conn], [], [], 0.02)
                if not ready:
                    continue
                chunk = conn.recv(4096)
                if not chunk:
                    return
                with lock:
                    console_out.extend(b"echo:" + chunk)

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


# --- external server package (kit) on the vendored codec ----------------------------------------

def serve_kit(device: str, log: str, kit: str) -> int:
    shim = tempfile.mkdtemp(prefix="v1-shim-")
    core = os.path.join(shim, "espilon_probe", "core")
    os.makedirs(core)
    for pkg in (os.path.join(shim, "espilon_probe"), core):
        open(os.path.join(pkg, "__init__.py"), "w").close()
    with open(WIRE_V010, "rb") as src, open(os.path.join(core, "wire.py"), "wb") as dst:
        dst.write(src.read())
    sys.path[:0] = [shim, kit]
    from espilon_probe_bridge.device import Device, Frame          # noqa: E402
    from espilon_probe_bridge.server import BridgeServer          # noqa: E402

    class Radio(Device):
        protocol = "subghz"
        channels = [433920000]
        verbs = ["subghz"]
        pcap_dlt = SUBGHZ_DLT

        def advertisers(self):
            return [{"name": "remote", "freq": 433920000}]

        def feed(self):
            return iter([Frame(ts=1.0, channel=433920000, raw=BEACON, protocol="subghz")])

        def on_frame(self, frame):
            if _radio_payload(frame.raw) == REFUSED_PAYLOAD:
                raise ValueError("refused by the test device")
            _log(log, {"accepted": frame.raw.hex()})

    class Bus(Device):
        protocol = "spi"
        verbs = ["spi"]
        shape = "transaction"

        def advertisers(self):
            return []

        def on_op(self, verb, **kwargs):
            if verb == "spi.reg":
                return {"ok": True, "name": kwargs.get("name")}
            raise NotImplementedError(verb)

    class Console(Device):
        protocol = "uart"
        verbs = ["uart"]
        shape = "stream"

        def __init__(self):
            self.out = bytearray(b"boot> ")

        def advertisers(self):
            return []

        def on_client_config(self, config):
            super().on_client_config(config)
            _log(log, {"rx": {"t": "hello", "config": self.client_config}})

        def stream_read(self):
            data, self.out = bytes(self.out), bytearray()
            return data

        def stream_write(self, data):
            self.out += b"echo:" + data

    dev = {"radio": Radio, "bus": Bus, "console": Console}[device]()
    return BridgeServer(dev, "127.0.0.1", 0).start_background()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True, choices=sorted(CAPS))
    ap.add_argument("--log", required=True)
    ap.add_argument("--kit")
    a = ap.parse_args()
    port = serve_kit(a.device, a.log, a.kit) if a.kit else serve_builtin(a.device, a.log)
    print(f"PORT {port}", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())
