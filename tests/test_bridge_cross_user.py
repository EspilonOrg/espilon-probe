"""Another user of the machine cannot drive a bridge `probe` started for you.

The repro of the review, extended to its real setting: a second local account finds the loopback
port of my daemon the way an attacker does (/proc/net/tcp is world-readable and lists every
listening socket with its owner's uid), connects, and sends the HELLO every v1 client sends. It
must be refused with the token refusal, the line must not move (no byte reaches the device, the
line rate is not changed by its `config`), and my own next command must still work.

The boundary test needs root, to run a child as a second uid (`nobody`). CI runs this file
under sudo and fails on a skip (.github/workflows/ci.yml, job vcan). Without root it skips with
the reason, and the same attacker code runs as the same user instead, which proves the discovery
and the refusal but not the boundary. Linux only: /proc/net/tcp, a pty, termios.
"""

import json
import os
import socket
import subprocess
import sys
import threading

import pytest

from espilon_probe.backends.serial import SerialBackend
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import wire

from _host import HAS_PTY

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

# The frozen HELLO vectors (docs/reference/wire-protocol.md section 11), sent as raw bytes: what
# any v1 client, or an attacker copying one, puts on the wire.
HELLO_V1 = b'\x00\x00\x002{"t":"hello","version":1,"config":{"baud":115200}}'
HELLO_1_0 = (b'\x00\x00\x00Q{"t":"hello","version":1,"config":{"baud":115200},'
             b'"client":"espilon-probe/1.0.0"}')
GUESSED = wire.encode(wire.hello(config={"baud": 115200}, token="0" * 32))

# What the attacker writes to the device when it is ever served.
PAYLOAD = b"PWNED\r\n"

linux_pty = pytest.mark.skipif(
    not (HAS_PTY and os.path.exists("/proc/net/tcp")),
    reason="needs /proc/net/tcp and a pty (Linux)")


def _nobody():
    try:
        import pwd
        return pwd.getpwnam("nobody")
    except (ImportError, KeyError):
        return None


needs_root = pytest.mark.skipif(
    not (hasattr(os, "geteuid") and os.geteuid() == 0 and _nobody() is not None),
    reason="needs root to run a child as a second uid (nobody); CI runs this file under sudo")


def _listening_ports_of(uid: int) -> set[int]:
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


def _attack(victim_uid: int, port: int, announce: str) -> dict:
    """The other user. Returns what it could do, as plain data."""
    out = {"uid": os.getuid()}
    try:
        with open(announce, encoding="utf-8") as fh:
            out["announce"] = "read: " + fh.read()
    except OSError as e:
        out["announce"] = type(e).__name__
    found = _listening_ports_of(victim_uid)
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


def _as_other_user(fn, *args) -> dict:
    """Run `fn(*args)` (a function of this module) in a new process running as `nobody`; return
    its result. A new interpreter, not a fork: this test process runs bridge threads."""
    nobody = _nobody()
    here = os.path.dirname(os.path.abspath(__file__))
    code = ("import json, sys; sys.path[:0] = sys.argv[1:3]; import test_bridge_cross_user as t; "
            "print(json.dumps(getattr(t, sys.argv[3])(*json.loads(sys.argv[4]))))")
    r = subprocess.run([sys.executable, "-c", code, SRC, here, fn.__name__, json.dumps(args)],
                       user=nobody.pw_uid, group=nobody.pw_gid, extra_groups=[],
                       capture_output=True, text=True, timeout=60, cwd="/")
    if r.returncode != 0:
        return {"child_error": r.stderr[-400:]}
    return json.loads(r.stdout)


def _line_rate(fd: int):
    import termios
    attrs = termios.tcgetattr(fd)
    return attrs[4], attrs[5]


def _pending(fd: int) -> bytes:
    import select
    data = b""
    while select.select([fd], [], [], 0.5)[0]:
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        data += chunk
    return data


def _daemon(probe_runtime, path: str):
    """Start my daemon through the launcher, at 9600 baud (so a HELLO applying 115200 shows)."""
    b = SerialBackend(path, baud=9600)
    b.open()
    b.close()
    infos = list((probe_runtime / "espilon-probe").glob("*.json"))
    assert len(infos) == 1, infos
    return str(infos[0]), json.loads(infos[0].read_text(encoding="utf-8"))


def _refused(result: dict) -> None:
    assert "child_error" not in result, result
    assert result["port_found"], result
    assert result["replies"] == [[wire.error(wire.TOKEN_REFUSAL), True]] * 3, result


def _my_read_still_works(path: str, master: int) -> None:
    os.write(master, b"still mine\r\n")
    r = subprocess.run([sys.executable, "-c", "import sys; from espilon_probe.cli import main; "
                        "sys.exit(main(sys.argv[1:]))", "--backend", "serial", "--target", path,
                        "--baud", "9600", "uart", "read", "-t", "1"],
                       capture_output=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": SRC})
    assert r.returncode == 0 and b"still mine" in r.stdout, (r.returncode, r.stdout, r.stderr)


@linux_pty
@needs_root
def test_another_user_reaching_the_port_gets_nothing(probe_runtime):
    import termios
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        announce, info = _daemon(probe_runtime, path)
        _pending(master)
        assert _line_rate(master) == (termios.B9600, termios.B9600)
        result = _as_other_user(_attack, os.getuid(), info["port"], announce)
        assert result["uid"] == _nobody().pw_uid, result
        assert result["announce"] == "PermissionError", result
        _refused(result)
        assert _pending(master) == b""                                   # no byte reached the line
        assert _line_rate(master) == (termios.B9600, termios.B9600)      # its config never applied
        _my_read_still_works(path, master)
    finally:
        os.close(master)


class _Spy:
    shape = "stream"

    def __init__(self):
        self.calls = []

    def apply_config(self, config):
        self.calls.append("apply_config")

    def caps(self):
        return {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream",
                "meta": {}}


@linux_pty
@needs_root
def test_negative_proof_the_same_attacker_is_served_by_an_open_bridge(tmp_path):
    """Against a bridge that requires no token, the very same child is welcomed: the test above
    detects an open bridge, it does not pass for want of a connection."""
    srv = BridgeServer(_Spy(), "127.0.0.1", 0)
    port = srv.bind()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        result = _as_other_user(_attack, os.getuid(), port, str(tmp_path / "none.json"))
    finally:
        srv.close()
    assert result["port_found"], result
    assert result["replies"][0] == ["welcome"], result


@linux_pty
def test_same_user_attacker_code_without_the_announce_file_is_refused(probe_runtime):
    """The same attacker, run as this user (no root needed): it finds the port in /proc/net/tcp
    and is refused, the line does not move. This proves the discovery and the refusal; the
    boundary between two uids is the root test above."""
    import termios
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        announce, info = _daemon(probe_runtime, path)
        _pending(master)
        result = _attack(os.getuid(), info["port"], "/nonexistent/announce.json")
        _refused(result)
        assert _pending(master) == b""
        assert _line_rate(master) == (termios.B9600, termios.B9600)
        _my_read_still_works(path, master)
    finally:
        os.close(master)


@linux_pty
def test_negative_proof_same_user_attacker_drives_an_open_bridge(probe_runtime, monkeypatch):
    """With the daemon's check disabled (no token passed to its server), the same attacker is
    served and its payload reaches the line: the refusal above is the token's doing."""
    import termios
    from espilon_probe.backends import serial as launcher
    wrapper = probe_runtime.parent / "no_token_bridge.py"
    wrapper.write_text(
        "import sys\n"
        "from espilon_probe.bridges import cli\n"
        "real = cli.BridgeServer\n"
        "cli.BridgeServer = lambda *a, token=None, **k: real(*a, **k)\n"
        "raise SystemExit(cli.main(sys.argv[1:]))\n")
    real_popen = launcher.subprocess.Popen

    def popen(cmd, *a, **k):
        if cmd[1:3] == ["-m", "espilon_probe.bridges"]:
            cmd = [cmd[0], str(wrapper)] + cmd[3:]
        return real_popen(cmd, *a, **k)

    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        _, info = _daemon(probe_runtime, path)
        _pending(master)
        result = _attack(os.getuid(), info["port"], "/nonexistent/announce.json")
        assert result["port_found"] and result["replies"][0] == ["welcome"], result
        assert PAYLOAD in _pending(master)
        assert _line_rate(master) == (termios.B115200, termios.B115200)   # its config applied
    finally:
        os.close(master)
