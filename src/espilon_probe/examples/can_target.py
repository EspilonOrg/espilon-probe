"""A toy CAN bus served on the probe wire: a packet target to capture, filter and answer.

Run it (it listens on 127.0.0.1:41001), then capture it with the ordinary client from another
terminal: `scan` lists the arbitration ids on the bus, `sniff` writes a standard pcap (link type
227, SocketCAN), `can send` asks for the engine speed (OBD-II), and the answer, on 0x7e8, is in
the `can dump` capture.

    python -m espilon_probe.examples.can_target
    export ESP_PROBE=tcp://127.0.0.1:41001
    probe info
    probe scan
    probe sniff -w bus.pcap -t 2
    probe can send 0x7df 02010c
    probe can dump -w answer.pcap -c 20

and read the capture with your own tools (`tshark -r bus.pcap`).

It is the packet-shaped sibling of espilon_probe.examples.toy_target: one class with the surface
`espilon_probe.bridges.Medium` describes for the "packet" shape (`inject`, `take_frames`), handed to
`espilon_probe.bridges.serve`. Nothing here is secret: no flag, no key, no state beyond this one
process.

The bus carries two nodes:

    0x100  a heartbeat, every 100 ms, a one-byte counter
    0x0c0  the engine, every 200 ms, the engine speed (rpm * 4, big-endian, two bytes)

and answers one OBD-II request: a single frame on 0x7df asking mode 01 PID 0c (`02 01 0c`)
gets the engine speed back on 0x7e8 (`04 41 0c <a> <b>`). Any other frame is accepted and ignored,
as a real bus does.
"""

from __future__ import annotations

import argparse
import collections
import ipaddress
import socket
import sys
import threading
import time

from espilon_probe.bridges import RemoteListenRefused, serve
from espilon_probe.protocols import can

HEARTBEAT, ENGINE, OBD_REQUEST, OBD_REPLY = 0x100, 0x0C0, 0x7DF, 0x7E8
RPM = 812                                   # idling
PENDING_MAX = 64                            # answers waiting to be read, at most


class ToyBus:
    """The medium: a packet-shaped CAN bus. Frames are 16-byte SocketCAN frames."""

    shape = "packet"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Answers to injected requests, sent first. Bounded, as a real controller's queue is: a
        # client flooding requests without reading loses the oldest answers, not the process.
        self._pending: collections.deque[bytes] = collections.deque(maxlen=PENDING_MAX)
        self._start = time.monotonic()
        self._next = {HEARTBEAT: 0.0, ENGINE: 0.0}
        self._count = 0

    def caps(self) -> dict:
        # pcap_dlt tells the client which link type to write; 227 is LINKTYPE_CAN_SOCKETCAN.
        return {"protocol": "can", "channels": [], "verbs": ["scan", "sniff", "inject", "replay"],
                "shape": "packet", "pcap_dlt": can.PCAP_DLT, "meta": {"bus": "toy"}}

    def apply_config(self, config: dict) -> None:
        pass                                # no line settings on a simulated bus

    def scan(self, seconds: float | None = None, count: int | None = None) -> list[dict]:
        # One row per arbitration id on the bus. The server has already validated `count`.
        ids = [HEARTBEAT, ENGINE]
        if count is not None:
            ids = ids[:count]
        return [{"id": hex(i)} for i in ids]

    def inject(self, frame: bytes) -> None:
        # Everything here comes off the network: decode_frame raises on anything that is not
        # one whole frame, and the server turns that into a clean error for the client.
        can_id, data, _ = can.decode_frame(bytes(frame))
        if can_id == OBD_REQUEST and data[:3] == b"\x02\x01\x0c":
            value = RPM * 4
            reply = can.encode_frame(OBD_REPLY, bytes([4, 0x41, 0x0C, value >> 8, value & 0xFF]))
            with self._lock:
                self._pending.append(reply)

    def take_frames(self, count: int | None, deadline: float) -> list[bytes]:
        # Return what the bus carried until `deadline`, or `count` frames, whichever comes first.
        # It sleeps in short steps and never past the deadline: the server waits on this call.
        out: list[bytes] = []
        while count is None or len(out) < count:
            if time.monotonic() >= deadline:
                break
            with self._lock:
                if self._pending:
                    out.append(self._pending.popleft())
                    continue
            now = time.monotonic() - self._start
            due = [i for i, t in self._next.items() if t <= now]
            for i in due:
                self._next[i] = now + (0.1 if i == HEARTBEAT else 0.2)
                if i == HEARTBEAT:
                    self._count = (self._count + 1) & 0xFF
                    out.append(can.encode_frame(HEARTBEAT, bytes([self._count])))
                else:
                    out.append(can.encode_frame(ENGINE, (RPM * 4).to_bytes(2, "big")))
                if count is not None and len(out) >= count:
                    return out
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.02, remaining))
        return out


def _listen(value: str) -> tuple[str, int]:
    """`host:port`, as probe-bridge takes it."""
    host, _, port = value.rpartition(":")
    if not host or not (port.isascii() and port.isdigit()) or int(port) > 65535:
        raise argparse.ArgumentTypeError(f"expected host:port, got {value!r}")
    return host, int(port)


def _is_loopback(host: str) -> bool:
    """True when every address `host` resolves to is a loopback one."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return all(ipaddress.ip_address(info[4][0].split("%")[0]).is_loopback for info in infos)


def _run(medium, name: str, host: str, port: int, allow_remote: bool) -> int:
    """Serve `medium` and turn every way it can stop into one line and an exit status, as
    probe-bridge does: 0 when stopped (SIGTERM), 1 when it cannot listen, 2 when the address is
    refused (remote without allow_remote, or IPv6), 130 on Ctrl-C."""
    bare = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        if ipaddress.ip_address(bare).version == 6:
            print(f"can_target: refusing --listen {host}:{port}: IPv6 is not supported yet; "
                  "listen on an IPv4 address (127.0.0.1)", file=sys.stderr)
            return 2
    except ValueError:
        pass                                # a name, not an address literal
    try:
        socket.getaddrinfo(host, port)
    except OSError as e:
        print(f"{name}: cannot resolve {host}: {e}", file=sys.stderr)
        return 1

    def ready(bound: int) -> None:
        # The warning goes out before the ready line: whoever waits for the line has the warning.
        if allow_remote and not _is_loopback(host):
            print(f"{name}: warning: listening on {host}:{bound} with no authentication "
                  "(--allow-remote): whoever reaches the port drives the target", file=sys.stderr,
                  flush=True)
        print(f"PROBE_BRIDGE_LISTENING {bound}", flush=True)

    # serve() refuses a non-loopback address unless allow_remote=True, because the wire has no
    # authentication. Outside a container, reach a remote target through a tunnel instead.
    try:
        serve(medium, host, port, allow_remote=allow_remote, on_ready=ready)
    except (RemoteListenRefused, ValueError) as e:
        print(f"{name}: refusing --listen {host}:{port}: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"{name}: cannot listen on {host}:{port}: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"{name}: interrupted", file=sys.stderr)
        return 130                          # 128 + SIGINT, as a shell reports Ctrl-C
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Serve a toy CAN bus on the probe wire.")
    ap.add_argument("--listen", type=_listen, default=("127.0.0.1", 41001), metavar="HOST:PORT",
                    help="listen address (default 127.0.0.1:41001; port 0 = any free port); a "
                         "non-loopback address is refused without --allow-remote")
    ap.add_argument("--allow-remote", action="store_true",
                    help="accept a --listen address that is not loopback, as in a container")
    args = ap.parse_args(argv)
    host, port = args.listen
    return _run(ToyBus(), "can_target", host, port, args.allow_remote)


if __name__ == "__main__":
    raise SystemExit(main())
