"""A toy BLE door lock served on the probe wire: the target `probe demo` drives, as a script.

Run it (it listens on 127.0.0.1:41000), then drive it with the ordinary client from another
terminal: read the door ("locked"), turn the key (write 01 to 0x0002), read it again ("open").

    python -m espilon_probe.examples.toy_target
    export ESP_PROBE=tcp://127.0.0.1:41000
    probe info
    probe scan
    probe gatt enum
    probe gatt read 0x0003
    probe gatt write 0x0002 01
    probe gatt read 0x0003

In a container, where the published port must reach it, listen on every interface explicitly:

    python -m espilon_probe.examples.toy_target --listen 0.0.0.0:41000 --allow-remote

and check that it speaks the wire protocol correctly:

    python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:41000 --strict

It is the smallest complete target: one class with the surface `espilon_probe.bridges.Medium`
describes, handed to `espilon_probe.bridges.serve`. It uses the public API only, so it is the
starting point for writing your own (copy it, change the model). Nothing here is secret: no flag,
no key worth finding, no state beyond this one process.

The lock has three GATT characteristics:

    0x0001  model  read         "demo-door-lock"
    0x0002  key    write        01 opens the door, anything else locks it
    0x0003  door   read         "locked" or "open"
"""

from __future__ import annotations

import argparse
import ipaddress
import socket
import sys

from espilon_probe.bridges import RemoteListenRefused, serve

# ATT error codes (Bluetooth Core, Vol 3, Part F, 3.4.1.1) a real peripheral returns. The client
# prints them by name.
ATT_READ_NOT_PERMITTED = 0x02
ATT_WRITE_NOT_PERMITTED = 0x03
ATT_ATTRIBUTE_NOT_FOUND = 0x0A


def as_handle(value) -> int:
    """A GATT handle off the wire: an int, or a string in a base Python reads (`"0x0003"`).

    Everything an `op` receives comes from the network, so it is checked here, and anything that is
    not clearly a handle is refused by raising. The server turns the exception into one wire
    `error` for that client and keeps serving."""
    if isinstance(value, bool):                 # True is an int in Python; it is not a handle
        raise ValueError("gatt handle is not a number")
    if isinstance(value, str):
        try:
            value = int(value, 0)
        except ValueError:
            raise ValueError("gatt handle is not a number") from None
    if not isinstance(value, int) or not 0 <= value <= 0xFFFF:
        raise ValueError("gatt handle is not a 16-bit number")
    return value


def as_value(value) -> bytes:
    """A written value off the wire: a hex string, as `probe gatt write` sends it."""
    if not isinstance(value, str):
        raise ValueError("gatt.write value is not a hex string")
    try:
        return bytes.fromhex(value)
    except ValueError:
        raise ValueError("gatt.write value is not valid hex") from None


class ToyLock:
    """The medium: a transaction-shaped BLE peripheral.

    A "transaction" medium answers each client verb with one `op(verb, args)` call; `serve` needs
    `shape`, `caps`, `apply_config` and `op` (plus `scan` because "scan" is announced)."""

    shape = "transaction"

    MODEL = 0x0001
    KEY = 0x0002
    DOOR = 0x0003

    def __init__(self) -> None:
        self.unlocked = False

    def caps(self) -> dict:
        # The capabilities `probe info` shows. Announce only the verbs you serve: the client lets
        # a command through on this list, and wirecheck exercises every verb on it.
        return {"protocol": "ble", "channels": [], "verbs": ["scan", "gatt"],
                "shape": "transaction", "meta": {"peripheral": "demo-door-lock"}}

    def apply_config(self, config: dict) -> None:
        # The client's link settings (`baud`, ...). A simulated BLE link has none to apply.
        pass

    def scan(self, seconds: float | None = None, count: int | None = None) -> list[dict]:
        # One row per device in range; the client prints the keys as columns.
        return [{"name": "demo-door-lock", "addr": "00:DE:00:00:00:01", "rssi": -40}]

    def op(self, verb: str, args: dict) -> dict:
        # `probe gatt enum|read|write` arrive as the verbs gatt.enum, gatt.read and gatt.write.
        if verb == "gatt.enum":
            return {"characteristics": [
                {"handle": self.MODEL, "uuid": "demo-0001-model", "props": "R"},
                {"handle": self.KEY, "uuid": "demo-0002-key", "props": "W"},
                {"handle": self.DOOR, "uuid": "demo-0003-door", "props": "R"},
            ]}
        if verb == "gatt.read":
            handle = as_handle(args.get("handle"))
            if handle == self.MODEL:
                return {"value": b"demo-door-lock".hex()}
            if handle == self.DOOR:
                return {"value": (b"open" if self.unlocked else b"locked").hex()}
            if handle == self.KEY:
                # A refusal the protocol defines is a RESULT, not an exception: the client shows
                # "read not permitted", exactly as against a real lock.
                return {"error": ATT_READ_NOT_PERMITTED}
            return {"error": ATT_ATTRIBUTE_NOT_FOUND}
        if verb == "gatt.write":
            handle = as_handle(args.get("handle"))
            value = as_value(args.get("value", ""))
            if handle == self.KEY:
                self.unlocked = value == b"\x01"
                return {"ok": True}
            return {"error": ATT_WRITE_NOT_PERMITTED}
        # An op this target does not know: raise, the client gets a clean error.
        raise ValueError("unsupported op")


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
            print(f"toy_target: refusing --listen {host}:{port}: IPv6 is not supported yet; "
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
    ap = argparse.ArgumentParser(description="Serve the toy BLE door lock on the probe wire.")
    ap.add_argument("--listen", type=_listen, default=("127.0.0.1", 41000), metavar="HOST:PORT",
                    help="listen address (default 127.0.0.1:41000; port 0 = any free port); a "
                         "non-loopback address is refused without --allow-remote")
    ap.add_argument("--allow-remote", action="store_true",
                    help="accept a --listen address that is not loopback, as in a container "
                         "(0.0.0.0). The wire has no authentication: publish the port on the "
                         "host's loopback only")
    args = ap.parse_args(argv)
    host, port = args.listen
    # serve() refuses a non-loopback address unless allow_remote=True, because the wire has no
    # authentication. Outside a container, reach a remote target through a tunnel instead.
    return _run(ToyLock(), "toy_target", host, port, args.allow_remote)


if __name__ == "__main__":
    raise SystemExit(main())
