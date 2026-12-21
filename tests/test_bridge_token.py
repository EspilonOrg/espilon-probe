"""A bridge `probe` starts for one user serves only that user: the session token (`hello.token`).

The launcher's daemon (`probe-bridge --announce`) makes up a token, writes it only into its 0600
announce file, and refuses every HELLO that does not carry it, before it reads the version, applies
`config` or asks the medium anything. Every other server (a lab, a third-party target, `serve()`, a
hand-run bridge) requires none, and the client sends a token only to the daemon whose announce file
gave it, so their HELLO stays byte for byte what it was.

Each guard here has its negative proof next to it: with the check disabled, the same peer is
welcomed (tests/test_bridge_cross_user.py does the same across two real uids).
"""

import glob
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time

import pytest

from espilon_probe import cli
from espilon_probe.backends import serial as launcher
from espilon_probe.backends import virtual
from espilon_probe.backends.serial import SerialBackend
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.bridges import server as server_mod
from espilon_probe.bridges import wirecheck
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import wire
from espilon_probe.core.errors import ProbeError

from _host import needs_pty

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

# The frozen HELLO vectors of docs/reference/wire-protocol.md section 11 (tests/test_wire_compat.py
# and tests/test_wire_doc_complete.py hold them to the document and to the 0.1.0 codec).
HELLO_V1 = b'\x00\x00\x002{"t":"hello","version":1,"config":{"baud":115200}}'
HELLO_1_0 = (b'\x00\x00\x00Q{"t":"hello","version":1,"config":{"baud":115200},'
             b'"client":"espilon-probe/1.0.0"}')

TOKEN = "0123456789abcdef" * 2


class _Spy:
    """A transaction medium that records every call the server makes on it."""

    shape = "transaction"

    def __init__(self):
        self.calls = []

    def apply_config(self, config):
        self.calls.append(("apply_config", dict(config)))

    def caps(self):
        self.calls.append(("caps",))
        return {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"],
                "shape": "transaction", "meta": {}}

    def scan(self, **kwargs):
        self.calls.append(("scan",))
        return []

    def op(self, verb, args):
        self.calls.append(("op", verb))
        return {"jedec_id": "ef4018"}

    def open(self):
        pass

    def close(self):
        pass


@pytest.fixture
def serve():
    started = []

    def start(medium, token=None):
        srv = BridgeServer(medium, "127.0.0.1", 0, token=token)
        port = srv.bind()
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        started.append(srv)
        return port, th

    yield start
    for srv in started:
        srv.close()


def _exchange(port, raw: bytes, timeout=5.0):
    """Send `raw` on a fresh connection; return (every message received until the close, closed)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    r = s.makefile("rb")
    out = []
    try:
        s.sendall(raw)
        while True:
            try:
                m = wire.decode(r)
            except (socket.timeout, ConnectionResetError):
                return out, False
            if m is None:
                return out, True
            out.append(m)
            if m.get("t") == wire.WELCOME:
                return out, False           # served: the server waits for a request now
    finally:
        r.close()
        s.close()


def _hello_bytes(**fields) -> bytes:
    msg = wire.hello(config={"baud": 115200}, client="espilon-probe/1.0.0")
    msg.update(fields)
    return wire.encode(msg)


# --- the server -------------------------------------------------------------------------------------

REFUSED = [
    ("absent", HELLO_1_0),
    ("the v1 vector", HELLO_V1),
    ("wrong", _hello_bytes(token=TOKEN[:-1] + "0")),
    ("null", _hello_bytes(token=None)),
    ("an integer", _hello_bytes(token=42)),
    ("a list", _hello_bytes(token=[TOKEN])),
    ("non-ASCII", _hello_bytes(token="\u00e9" * 32)),
    ("129 characters", _hello_bytes(token="a" * 129)),
    ("empty", _hello_bytes(token="")),
]


@pytest.mark.parametrize("label,raw", REFUSED, ids=[label for label, _ in REFUSED])
def test_a_hello_without_the_token_is_refused_before_anything_runs(serve, label, raw):
    spy = _Spy()
    port, th = serve(spy, token=TOKEN)
    replies, closed = _exchange(port, raw)
    assert replies == [wire.error(wire.TOKEN_REFUSAL)], (label, replies)
    assert closed, label
    assert spy.calls == [], (label, spy.calls)          # no apply_config, no caps, no medium call
    assert th.is_alive()


def test_negative_proof_with_the_check_disabled_the_same_peers_are_served(serve, monkeypatch):
    """The refusal above is the token check's doing: with `_token_ok` always True, every one of
    those HELLOs is welcomed and the medium configured. (So that test can fail.)"""
    monkeypatch.setattr(server_mod, "_token_ok", lambda value, expected: True)
    spy = _Spy()
    port, _ = serve(spy, token=TOKEN)
    for label, raw in REFUSED:
        replies, _ = _exchange(port, raw)
        assert replies and replies[0]["t"] == wire.WELCOME, (label, replies)
    assert ("caps",) in spy.calls


def test_the_right_token_is_served_as_before(serve):
    spy = _Spy()
    port, _ = serve(spy, token=TOKEN)
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.token = TOKEN
    b.open()
    try:
        assert b.capabilities().protocol == "spi"
        assert b.op("spi.id", cs=0) == {"jedec_id": "ef4018"}
    finally:
        b.close()
    assert spy.calls[:2] == [("apply_config", {}), ("caps",)]


def test_the_token_is_checked_before_the_version(serve):
    port, _ = serve(_Spy(), token=TOKEN)
    replies, closed = _exchange(port, _hello_bytes(version=2))
    assert replies == [wire.error(wire.TOKEN_REFUSAL)] and closed, replies
    # With its token, the same version-2 HELLO reaches the version check.
    replies, closed = _exchange(port, _hello_bytes(version=2, token=TOKEN))
    assert replies[0]["t"] == wire.ERROR and "unsupported wire protocol version" in replies[0]["msg"]


def test_fifty_refusals_do_not_wedge_the_daemon(serve):
    port, th = serve(_Spy(), token=TOKEN)
    for _ in range(50):
        replies, closed = _exchange(port, HELLO_1_0)
        assert replies == [wire.error(wire.TOKEN_REFUSAL)] and closed
    replies, _ = _exchange(port, _hello_bytes(token=TOKEN))
    assert replies[0]["t"] == wire.WELCOME
    assert th.is_alive()


def test_the_refusal_never_carries_the_expected_token(serve):
    port, _ = serve(_Spy(), token=TOKEN)
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        s.sendall(HELLO_1_0)
        data = b""
        while chunk := s.recv(4096):
            data += chunk
    finally:
        s.close()
    assert TOKEN.encode() not in data and data.endswith(json.dumps(
        wire.error(wire.TOKEN_REFUSAL), separators=(",", ":")).encode())


def test_a_server_without_a_token_ignores_a_stray_one_and_serves_the_vectors(serve):
    spy = _Spy()
    port, _ = serve(spy)
    for raw in (HELLO_V1, HELLO_1_0, _hello_bytes(token="whatever"), _hello_bytes(token=42)):
        replies, _ = _exchange(port, raw)
        assert replies and replies[0]["t"] == wire.WELCOME, replies


@pytest.mark.parametrize("bad", ["", 42, "\u00e9t\u00e9", "a" * 129, b"abc"])
def test_the_server_refuses_a_malformed_token_of_its_own(bad):
    with pytest.raises(ValueError, match="bridge token"):
        BridgeServer(_Spy(), token=bad)


def test_the_longest_token_is_accepted():
    BridgeServer(_Spy(), token="a" * wire.TOKEN_MAX)


# --- probe-bridge --announce, run in-process on a stand-in medium (every platform) ------------------

@pytest.fixture
def announced(tmp_path, monkeypatch):
    """`probe-bridge --announce` (bridges/cli.main, the real code path) on a spy medium, in a
    thread. Returns (announce path, spy, port)."""
    spy = _Spy()
    monkeypatch.setattr(bridge_cli, "_make_medium", lambda *a, **k: spy)
    path = tmp_path / "run" / "bridge.json"
    path.parent.mkdir(mode=0o700)
    th = threading.Thread(target=bridge_cli.main, daemon=True,
                          args=(["--medium", "serial", "--endpoint", "spy", "--announce", str(path),
                                 "--idle-timeout", "3"],))
    th.start()
    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    info = json.loads(path.read_text(encoding="utf-8"))
    yield path, spy, info["port"]
    th.join(timeout=10)


def test_same_user_without_the_announce_file_is_refused(announced):
    """The mechanism, on every platform: a client that did not read the announce file (raw
    HELLO_1_0 to the port) is refused and the medium is never touched. One that read it is served.
    tests/test_bridge_cross_user.py proves the boundary across two uids."""
    path, spy, port = announced
    replies, closed = _exchange(port, HELLO_1_0)
    assert replies == [wire.error(wire.TOKEN_REFUSAL)] and closed
    assert spy.calls == []
    token = json.loads(path.read_text(encoding="utf-8"))["token"]
    assert re.fullmatch(r"[0-9a-f]{32}", token)
    replies, _ = _exchange(port, _hello_bytes(token=token))
    assert replies[0]["t"] == wire.WELCOME


def test_wirecheck_needs_the_announce_file_of_a_token_bridge(announced, capsys):
    path, _, port = announced
    assert wirecheck.main([f"tcp://127.0.0.1:{port}"]) == 2
    err = capsys.readouterr().err
    assert "no verdict" in err and "--announce" in err, err
    assert wirecheck.main([f"tcp://127.0.0.1:{port}", "--announce", str(path)]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^PASS +token +", out, flags=re.M), out
    assert re.search(r"^PASS +version-refusal +", out, flags=re.M), out   # the version path, still


def test_wirecheck_fails_a_server_that_ignores_its_token(serve, tmp_path, capsys):
    """Negative proof of the `token` check: an announce file with a token, in front of a server
    that checks none."""
    port, _ = serve(_Spy())
    path = tmp_path / "planted.json"
    path.write_text(json.dumps({"port": port, "pid": os.getpid(), "token": TOKEN}))
    assert wirecheck.main([f"tcp://127.0.0.1:{port}", "--announce", str(path)]) == 1
    out = capsys.readouterr().out
    assert re.search(r"^FAIL +token +HELLO without a token answered WELCOME: the server ignores "
                     r"its token", out, flags=re.M), out


def test_wirecheck_without_announce_prints_no_token_line_for_an_ordinary_server(serve, capsys):
    port, _ = serve(_Spy())
    assert wirecheck.main([f"tcp://127.0.0.1:{port}"]) == 0
    assert not re.search(r"^\w+ +token ", capsys.readouterr().out, flags=re.M)


@pytest.mark.parametrize("content,why", [
    ("{", "is not JSON"),
    ('{"port": 1, "pid": 2}', "holds no token"),
    ('{"port": 1, "pid": 2, "token": 42}', "the token is not"),
    ('{"port": 1, "pid": 2, "token": ""}', "the token is not"),
    ('[1, 2]', "holds no token"),
])
def test_wirecheck_refuses_an_unreadable_announce_file(tmp_path, capsys, content, why):
    path = tmp_path / "a.json"
    path.write_text(content)
    assert wirecheck.main(["tcp://127.0.0.1:9", "--announce", str(path)]) == 2
    assert why in capsys.readouterr().err


# --- the client ---------------------------------------------------------------------------------------

def _recording_server():
    """A listener that records the raw bytes of the first message it receives, then answers a
    WELCOME. Returns (port, list that receives the bytes, thread)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    seen = []

    def run():
        conn, _ = srv.accept()
        with conn:
            r = conn.makefile("rb")
            header = r.read(4)
            body = r.read(int.from_bytes(header, "big"))
            seen.append(header + body)
            conn.sendall(wire.encode(wire.welcome(_Spy().caps())))
            r.read()
        srv.close()

    th = threading.Thread(target=run, daemon=True)
    th.start()
    return srv.getsockname()[1], seen, th


def test_a_tcp_target_gets_the_hello_1_0_vector_byte_for_byte(monkeypatch):
    """Labs and third-party targets: the client never sends a token to a target it was given."""
    monkeypatch.setattr(virtual, "__version__", "1.0.0")
    for how in ("--target", "ESP_PROBE"):
        port, seen, th = _recording_server()
        if how == "ESP_PROBE":
            monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
            b = VirtualBackend(baud=115200)
        else:
            b = VirtualBackend(f"tcp://127.0.0.1:{port}", baud=115200)
        assert b.token is None
        b.open()
        b.close()
        th.join(timeout=5)
        assert seen == [HELLO_1_0], (how, seen)


def test_the_vector_pinned_here_is_the_documented_one():
    from test_wire_doc_complete import _doc, doc_vectors
    vectors = doc_vectors(_doc())
    assert vectors["HELLO_V1"] == HELLO_V1 and vectors["HELLO_1_0"] == HELLO_1_0


def test_the_token_refusal_is_named_with_the_way_to_reach_the_bridge(serve):
    port, _ = serve(_Spy(), token=TOKEN)
    with pytest.raises(ProbeError) as ei:
        VirtualBackend(f"tcp://127.0.0.1:{port}").open()
    assert str(ei.value) == (
        "target refused the connection: token required: this bridge serves only the user who "
        "started it (a bridge probe started for its own use: reach it with --backend MEDIUM "
        "--target DEVICE, not by its port)")


def test_a_tokenless_registration_of_an_older_daemon_still_works(probe_runtime):
    """1.0.0 client, rc daemon: its announce file has no token, so none is sent."""
    class _Recording(BridgeServer):
        seen = []

        def _read_control(self, conn, r, **kw):
            msg = super()._read_control(conn, r, **kw)
            self.seen.append(msg)
            return msg

    srv = _Recording(_Spy(), "127.0.0.1", 0)
    port = srv.bind()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        endpoint = "COM250" if os.name == "nt" else "/nonexistent/ttyOLDRC0"   # never opened
        info = os.path.join(launcher._runtime_dir(), f"{launcher._target_key('serial', endpoint)}.json")
        with open(info, "w", encoding="utf-8") as fh:
            json.dump({"port": port, "pid": os.getpid()}, fh)     # what an rc daemon writes
        b = SerialBackend(endpoint)
        b.open()
        try:
            assert b.token is None and b.capabilities().protocol == "spi"
        finally:
            b.close()
        hellos = [m for m in srv.seen if m is not None]     # None: the launcher's reachability probe
        assert hellos and hellos[0]["t"] == wire.HELLO and "token" not in hellos[0], srv.seen
    finally:
        srv.close()
        os.unlink(info)


@pytest.mark.parametrize("token", [42, "\u00e9" * 32, "a" * 200, None, ""])
def test_a_malformed_token_in_a_registration_is_stale(probe_runtime, token):
    info = os.path.join(launcher._runtime_dir(), "x.json")
    with open(info, "w", encoding="utf-8") as fh:
        json.dump({"port": 41000, "pid": os.getpid(), "token": token}, fh)
    try:
        assert launcher._read_registration(info) is None
        assert launcher._connect_existing(info) is None
    finally:
        os.unlink(info)         # it names this process: the fixture's teardown would signal it


def test_a_well_formed_registration_reads_back(probe_runtime):
    info = os.path.join(launcher._runtime_dir(), "x.json")
    with open(info, "w", encoding="utf-8") as fh:
        json.dump({"port": 41000, "pid": 7, "token": TOKEN}, fh)
    try:
        assert launcher._read_registration(info) == (41000, 7, TOKEN)
    finally:
        os.unlink(info)


# --- the real daemon, spawned by the launcher on a pty ---------------------------------------------

def _daemon_processes(info_path):
    """The pids whose command line names this announce file (Linux /proc)."""
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
        except OSError:
            continue
        if b"espilon_probe.bridges" in argv and info_path.encode() in argv:
            pids.append(int(entry))
    return pids


@needs_pty
def test_the_launcher_daemon_requires_its_token_and_keeps_it_private(probe_runtime, monkeypatch):
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        b = SerialBackend(path)
        b.open()
        b.close()
        infos = glob.glob(str(probe_runtime / "espilon-probe" / "*.json"))
        assert len(infos) == 1
        info = json.load(open(infos[0], encoding="utf-8"))
        token, pid, port = info["token"], info["pid"], info["port"]
        assert re.fullmatch(r"[0-9a-f]{32}", token) and b.token == token
        if os.name == "posix":
            assert stat.S_IMODE(os.stat(infos[0]).st_mode) == 0o600
        if os.path.exists(f"/proc/{pid}/cmdline"):
            for what in ("cmdline", "environ"):
                with open(f"/proc/{pid}/{what}", "rb") as fh:
                    assert token.encode() not in fh.read(), what

        # An older client: it read {port, pid} and ignored the token it does not know.
        replies, closed = _exchange(port, HELLO_1_0)
        assert replies == [wire.error(wire.TOKEN_REFUSAL)] and closed
        # The same, through the launcher of a client that predates the token: refused, exit 1,
        # and no second daemon (the pid is alive and the port answers, so nothing respawns).
        with monkeypatch.context() as m:
            real = launcher._read_registration
            m.setattr(launcher, "_read_registration",
                      lambda p: (lambda r: r and (r[0], r[1], None))(real(p)))
            with pytest.raises(SystemExit) as ei:
                cli.main(["--backend", "serial", "--target", path, "info"])
            assert str(ei.value).startswith(f"probe: target refused the connection: "
                                            f"{wire.TOKEN_REFUSAL}"), ei.value
        assert json.load(open(infos[0], encoding="utf-8"))["pid"] == pid
        if os.path.isdir("/proc"):
            assert _daemon_processes(infos[0]) == [pid]
        # And the 1.0.0 client still drives it.
        assert cli.main(["--backend", "serial", "--target", path, "info"]) == 0
    finally:
        os.close(master)


@needs_pty
def test_the_ready_line_carries_no_token(tmp_path):
    master, slave = os.openpty()
    endpoint = os.ttyname(slave)
    announce = tmp_path / "run" / "x.json"
    announce.parent.mkdir(mode=0o700)
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", endpoint, "--announce", str(announce),
                             "--idle-timeout", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC})
    try:
        line = proc.stdout.readline().decode()
        info = json.loads(announce.read_text())
        assert line == f"{bridge_cli.READY_PREFIX} {info['port']}\n", line
        assert info["token"] not in line
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        os.close(master)
        os.close(slave)


# --- another user cannot starve the owner, or keep the daemon alive, without the token ---------------

def _served_thread(token, idle, control=3.0):
    srv = BridgeServer(_Spy(), "127.0.0.1", 0, token=token)
    srv._control_timeout = control
    port = srv.bind()
    th = threading.Thread(target=srv.serve_forever, kwargs={"idle_timeout": idle}, daemon=True)
    th.start()
    return srv, port, th


def _silent_for(port) -> float:
    """Connect, say nothing, and return how long the server holds the connection open."""
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    start = time.monotonic()
    try:
        assert s.recv(1) == b""
    finally:
        s.close()
    return time.monotonic() - start


def test_a_silent_peer_is_dropped_after_a_second_on_a_token_bridge():
    srv, port, _ = _served_thread(TOKEN, idle=None)
    try:
        assert _silent_for(port) < 1.8
        silent = [socket.create_connection(("127.0.0.1", port)) for _ in range(3)]
        start = time.monotonic()
        b = VirtualBackend(f"tcp://127.0.0.1:{port}")
        b.token = TOKEN
        b.open()                                   # waits behind the three, about a second each
        b.close()
        assert time.monotonic() - start < 5.0
        for s in silent:
            s.close()
    finally:
        srv.close()


def test_negative_proof_without_the_short_deadline_a_silent_peer_holds_the_daemon():
    """The same silent peer, with the pre-token deadline as long as the control one: it holds the
    daemon for the whole control deadline, which the test above would see."""
    srv, port, _ = _served_thread(TOKEN, idle=None)
    srv._preauth_timeout = srv._control_timeout
    try:
        assert _silent_for(port) >= 2.5
    finally:
        srv.close()


def test_a_bridge_without_a_token_keeps_the_control_deadline_for_hello():
    srv, port, _ = _served_thread(None, idle=None)
    try:
        assert _silent_for(port) >= 2.5           # serve(), a hand-run bridge: unchanged
    finally:
        srv.close()


def _poke(port, until, hello=None):
    while time.monotonic() < until:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=2)
            if hello is not None:
                s.sendall(hello)
                s.recv(4096)
            s.close()
        except OSError:
            pass
        time.sleep(0.25)


@pytest.mark.parametrize("hello", [None, HELLO_1_0], ids=["connect-close", "refused-hello"])
def test_refused_connections_do_not_keep_a_token_bridge_alive(hello):
    srv, port, th = _served_thread(TOKEN, idle=1.5)
    try:
        _poke(port, time.monotonic() + 3.5, hello=hello)
        assert not th.is_alive(), "tokenless connections kept the daemon alive"
    finally:
        srv.close()


def test_a_session_with_the_token_keeps_it_alive():
    srv, port, th = _served_thread(TOKEN, idle=1.5)
    try:
        _poke(port, time.monotonic() + 3.0, hello=_hello_bytes(token=TOKEN))
        assert th.is_alive(), "the owner's own sessions must extend the daemon's life"
    finally:
        srv.close()
        th.join(timeout=2.0)


def test_negative_proof_on_a_bridge_without_a_token_every_connection_counts():
    """Unchanged behaviour where no token is required, and proof that the pokes above are frequent
    enough to keep a daemon alive when they count."""
    srv, port, th = _served_thread(None, idle=1.5)
    try:
        _poke(port, time.monotonic() + 3.0)
        assert th.is_alive()
    finally:
        srv.close()
        th.join(timeout=2.0)
