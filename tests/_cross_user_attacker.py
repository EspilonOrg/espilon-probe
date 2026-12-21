"""The other user of tests/test_bridge_cross_user.py: finds my bridge's port and tries to drive it.

A module of its own, importing the standard library and `espilon_probe` only, so that a child run
as a second uid (`nobody`) can import it from a copy the test makes in a directory that uid can
read: the checkout itself may sit under a home it cannot enter (the hosted runners keep it under a
0750 home), and pytest may sit in a virtualenv it cannot read either.
"""

from __future__ import annotations

import os
import socket

from espilon_probe.core import wire

# The frozen HELLO vectors (docs/reference/wire-protocol.md section 11), sent as raw bytes: what
# any v1 client, or an attacker copying one, puts on the wire.
HELLO_V1 = b'\x00\x00\x002{"t":"hello","version":1,"config":{"baud":115200}}'
HELLO_1_0 = (b'\x00\x00\x00Q{"t":"hello","version":1,"config":{"baud":115200},'
             b'"client":"espilon-probe/1.0.0"}')
GUESSED = wire.encode(wire.hello(config={"baud": 115200}, token="0" * 32))

# What the attacker writes to the device when it is ever served.
PAYLOAD = b"PWNED\r\n"


def listening_ports_of(uid: int) -> set[int]:
    """Every IPv4 TCP port in LISTEN state on 127.0.0.1 or 0.0.0.0 owned by `uid`, read from
    /proc/net/tcp the way any local account can."""
    ports = set()
    with open("/proc/net/tcp", encoding="ascii") as fh:
        next(fh)
        for line in fh:
            cols = line.split()
            local, state, owner = cols[1], cols[3], int(cols[7])
            ip_hex, port_hex = local.split(":")
            if state == "0A" and owner == uid and ip_hex in ("0100007F", "00000000"):
                ports.add(int(port_hex, 16))
    return ports


def attack(victim_uid: int, port: int, announce: str) -> dict:
    """The other user. Returns what it could do, as plain data."""
    out = {"uid": os.getuid()}
    try:
        with open(announce, encoding="utf-8") as fh:
            out["announce"] = "read: " + fh.read()
    except OSError as e:
        out["announce"] = type(e).__name__
    found = listening_ports_of(victim_uid)
    out["port_found"] = port in found       # the test cannot pass by failing to find the port
    out["replies"] = []
    for raw in (HELLO_V1, HELLO_1_0, GUESSED):
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        r = s.makefile("rb")
        try:
            s.sendall(raw)
            m = wire.decode(r)
            if m is not None and m.get("t") == wire.WELCOME:
                # Served: drive the line, as the review's repro did.
                s.sendall(wire.encode(wire.stream_attach("write")))
                wire.decode(r)
                s.sendall(PAYLOAD)
                out["replies"].append(["welcome"])
                continue
            closed = wire.decode(r) is None
            out["replies"].append([m, closed])
        except (OSError, wire.ProtocolError) as e:
            out["replies"].append(["fault", str(e)])
        finally:
            r.close()
            s.close()
    return out
