"""wirecheck against servers that conform, and against servers that do not.

Green: the shipped BridgeServer with the `probe demo` medium (transaction), the virtual CAN medium of
the conformance harness (packet, inject exercised with a real UDS request), the virtual console
(stream), and SocketCAN on vcan0 when the interface exists (one named skip otherwise).

Red, each for one reason the report must name: a medium that announces verbs its shape does not
serve (the lab defect Q6), a packet medium announcing an OP group, a server that dies on an unknown
type, a server that accepts a v2 HELLO (the 0.1 reference peer, in its own process on the 0.1.0
codec), a capture that ignores `count`, a capture that never ends, a server that waits for an
oversize body, and hostile text in WELCOME.server. Exit codes 0/1/2 are pinned.
"""

import io
import os
import pathlib
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time

import pytest

from conformance.virtual_bridge import ConsoleMedium
from conformance.virtual_can_bridge import CanFrameMedium
from espilon_probe.protocols import can
from conformance import can_isotp
from espilon_probe import __version__, cli
from espilon_probe.bridges import wirecheck
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import wire
from espilon_probe.demo import _DemoLockMedium

from _host import HAS_SOCKETCAN, minimal_env, needs_pty

COMPAT = pathlib.Path(__file__).resolve().parent / "compat"


# --- harness --------------------------------------------------------------------------------------

@pytest.fixture
def bridge():
    """Serve a medium on the shipped BridgeServer; return its endpoint."""
    servers = []

    def start(medium):
        srv = BridgeServer(medium, "127.0.0.1", 0)
        port = srv.bind()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"tcp://127.0.0.1:{port}"

    yield start
    for srv in servers:
        srv.close()


def _run(capsys, endpoint, *extra):
    rc = wirecheck.main([endpoint, *extra])
    out, err = capsys.readouterr()
    return rc, out, err


def _lines(out, status):
    return [line for line in out.splitlines() if line.startswith(status + "  ")]


def _line(out, name):
    hits = [line for line in out.splitlines() if line[6:].split("  ")[0].strip() == name]
    assert len(hits) == 1, (name, out)
    return hits[0]


class _Toy(socketserver.ThreadingTCPServer):
    """A hand-written v1 server with knobs, each knob one way to break the reference."""
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, **knobs):
        self.knobs = {"server": "toy/1.0", "refuse_version": True, "die_on_unknown": False,
                      "frames": 1, "end_sniff": True, "await_oversize": False,
                      "mute_on_malformed": False, "strict_fields": False,
                      "verbs": ["scan", "sniff", "inject", "replay"], "pcap_dlt": 227,
                      "serve_before_hello": False, "error_without_msg": False,
                      "ignore_seconds": False, "frame": {}, "hide_from_checkers": False,
                      "sniff_late": None, "stream_end": None,
                      **knobs}
        self.dead = False
        self.hellos = []
        super().__init__(("127.0.0.1", 0), _ToyHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def endpoint(self):
        return f"tcp://127.0.0.1:{self.server_address[1]}"


def _client_hello():
    """The HELLO a plain `probe` command sends, built by the client's own code."""
    from espilon_probe.backends.virtual import VirtualBackend
    b = VirtualBackend("tcp://127.0.0.1:1")      # what cli builds when no rate is asked
    return wire.hello(config=b._hello_config(), client=f"espilon-probe/{__version__}")


def _caps(k, verbs):
    caps = {"protocol": "can", "channels": [], "verbs": verbs, "shape": "packet", "meta": {}}
    if k["pcap_dlt"] is not None:
        caps["pcap_dlt"] = k["pcap_dlt"]
    if k["stream_end"] is not None:
        caps["stream_end"] = k["stream_end"]
    return caps


class _ToyHandler(socketserver.StreamRequestHandler):
    def handle(self):
        k, r, w = self.server.knobs, self.rfile, self.wfile
        if self.server.dead:
            return
        try:
            hello = wire.decode(r)
        except wire.ProtocolError:
            return
        if hello and hello.get("t") == wire.SCAN and k["serve_before_hello"]:
            wire.send(w, {"t": wire.SCAN_RESULT, "items": []})
            return
        if not hello or hello.get("t") != wire.HELLO:
            return
        self.server.hellos.append(hello)
        if k["strict_fields"] and (set(hello) - {"t", "version", "config", "client"}
                                   or set(hello.get("config") or {}) - {"baud"}):
            wire.send(w, wire.error("unknown field"))
            return
        v = hello.get("version")
        verbs = list(k["verbs"])
        if k["hide_from_checkers"] and hello != _client_hello():
            verbs.remove("inject")          # announces inject to players only
        if k["refuse_version"] == "echo":
            # answers every HELLO with a WELCOME that claims the version it was asked for
            wire.send(w, {"t": wire.WELCOME, "version": v, "capabilities": _caps(k, verbs)})
            return
        lenient = k["refuse_version"] == "lenient_str" and v == "1"
        if k["refuse_version"] and (isinstance(v, bool) or v != 1) and not lenient:
            if k["refuse_version"] == "silent":
                return                      # closes without saying why
            if k["refuse_version"] == "mute":
                r.read()                    # neither answers nor closes
                return
            wire.send(w, wire.error("unsupported version"))
            if k["refuse_version"] == "linger":
                r.read()                    # says why, then keeps the connection open
            return
        wire.send(w, wire.welcome(_caps(k, verbs), server=k["server"]))
        while True:
            if k["await_oversize"]:
                header = r.read(4)
                if not header:
                    return
                (n,) = struct.unpack(">I", header)
                body = r.read(n)            # waits for a body it should have refused
                if not body:
                    return
                msg = wire.decode(io.BytesIO(header + body))
            else:
                try:
                    msg = wire.decode(r)
                except wire.ProtocolError:
                    if k["mute_on_malformed"]:
                        r.read()            # neither answers nor closes
                        return
                    wire.send(w, wire.error("bad frame"))
                    return
            if msg is None:
                return
            t = msg.get("t")
            if t == wire.SCAN:
                wire.send(w, {"t": wire.SCAN_RESULT, "items": []})
            elif t == wire.REPLAY:
                wire.send(w, {"t": wire.REPLAYED, "count": len(msg.get("frames") or [])})
            elif t == wire.INJECT:
                wire.send(w, {"t": wire.ACK})
            elif t == wire.SNIFF:
                if k["ignore_seconds"]:
                    # traffic every 0.2 s, `seconds` ignored, ends on its own 4.5 s window
                    end, n, count = time.monotonic() + 4.5, 0, msg.get("count")
                    while time.monotonic() < end and (count is None or n < count):
                        time.sleep(0.2)
                        wire.send(w, wire.Frame(ts=0.0, channel=0, raw=b"\x01").to_msg())
                        n += 1
                    wire.send(w, {"t": wire.SNIFF_END, "count": n})
                    continue
                if k["sniff_late"] is not None:
                    # honours `seconds`, but its SNIFF_END arrives this much later: a slow link
                    time.sleep(msg.get("seconds", 0) + k["sniff_late"])
                for _ in range(k["frames"]):
                    frame = wire.Frame(ts=0.0, channel=0, raw=b"\x01").to_msg()
                    frame.update(k["frame"])
                    wire.send(w, frame)
                if k["end_sniff"]:
                    wire.send(w, {"t": wire.SNIFF_END, "count": k["frames"]})
            elif k["die_on_unknown"]:
                self.server.dead = True     # the whole server stops serving, as a crash would
                return
            elif k["error_without_msg"]:
                wire.send(w, {"t": wire.ERROR})
            else:
                wire.send(w, wire.error(f"unknown type {t}"))


@pytest.fixture
def toy():
    made = []

    def start(**knobs):
        srv = _Toy(**knobs)
        made.append(srv)
        start.last = srv
        return srv.endpoint

    yield start
    for srv in made:
        srv.shutdown()
        srv.server_close()


# --- green ----------------------------------------------------------------------------------------

def test_demo_medium_is_conformant(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_DemoLockMedium()))
    assert rc == 0, out
    assert not _lines(out, "FAIL") and not _lines(out, "WARN"), out
    for name in ("handshake", "server-field", "version-refusal", "unknown-type", "oversize",
                 "malformed", "unknown-field", "verb scan", "verb gatt"):
        assert _line(out, name).startswith("PASS"), name
    assert _line(out, "sniff-bound").startswith("SKIP")
    assert "discovery gatt.enum answered OP_RESULT" in out
    assert out.rstrip().endswith("skipped)") and "result: conformant" in out


def test_packet_medium_is_conformant_and_inject_is_exercised_only_on_request(bridge, capsys):
    endpoint = bridge(CanFrameMedium())
    rc, out, _ = _run(capsys, endpoint)
    assert rc == 0, out
    assert _line(out, "sniff-bound").startswith("PASS")
    assert _line(out, "verb sniff").startswith("PASS")
    assert _line(out, "verb replay").startswith("PASS")
    assert "no frame was transmitted" in _line(out, "verb replay")
    assert _line(out, "verb inject").startswith("SKIP")
    assert "--inject-hex" in _line(out, "verb inject")

    request = can_isotp.encode_request(bytes.fromhex("1001")).hex()
    rc, out, _ = _run(capsys, endpoint, "--inject-hex", request)
    assert rc == 0, out
    assert _line(out, "verb inject").startswith("PASS")


def test_strict_refuses_an_announced_verb_left_unexercised(bridge, capsys):
    """An announced inject is only proven by transmitting. Without --inject-hex the verdict says so,
    and --strict refuses to call the server conformant on an unproven announcement."""
    endpoint = bridge(CanFrameMedium())
    rc, out, _ = _run(capsys, endpoint)
    assert rc == 0 and "announced but not exercised: verb inject" in out, out
    rc, out, _ = _run(capsys, endpoint, "--strict")
    assert rc == 1 and "NOT conformant" in out, out
    request = can_isotp.encode_request(bytes.fromhex("1001")).hex()
    rc, out, _ = _run(capsys, endpoint, "--strict", "--inject-hex", request)
    assert rc == 0 and "not exercised" not in out, out


def test_stream_medium_is_conformant(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(ConsoleMedium()))
    assert rc == 0, out
    assert _line(out, "verb uart").startswith("PASS")
    assert "STREAM_ATTACH answered STREAM_READY" in out


def _has_vcan(name="vcan0"):
    try:
        s = socket.socket(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        s.bind((name,))
        s.close()
        return True
    except (OSError, AttributeError):
        return False


@pytest.mark.skipif(not _has_vcan(), reason="no vcan0: wirecheck against socketcan not run "
                                            "(sudo ip link add dev vcan0 type vcan && "
                                            "sudo ip link set up vcan0)" if HAS_SOCKETCAN else
                                            "needs SocketCAN (socket.AF_CAN), Linux only")
def test_socketcan_on_vcan_is_conformant(bridge, capsys):
    from espilon_probe.bridges.media.socketcan import CanMedium
    medium = CanMedium("vcan0")
    medium.open()
    try:
        rc, out, _ = _run(capsys, bridge(medium))
    finally:
        medium.close()
    assert rc == 0, out
    assert _line(out, "sniff-bound").startswith("PASS")


# --- red ------------------------------------------------------------------------------------------

class _LyingTransaction(_DemoLockMedium):
    """Announces the relay verbs on a transaction shape: the lab defect Q6."""

    def caps(self):
        return {"protocol": "spi", "channels": [], "shape": "transaction", "pcap_dlt": 148,
                "verbs": ["scan", "sniff", "inject", "replay", "gatt"], "meta": {}}


def test_medium_lying_about_its_verbs_is_red(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_LyingTransaction()))
    assert rc == 1, out
    for verb in ("sniff", "inject", "replay"):
        line = _line(out, f"verb {verb}")
        assert line.startswith("FAIL") and "packet shape only" in line, line
    assert _line(out, "sniff-bound").startswith("FAIL")
    assert _line(out, "verb gatt").startswith("PASS")      # the one verb it does serve
    assert "result: NOT conformant" in out


class _PacketWithGroup(CanFrameMedium):
    def caps(self):
        caps = super().caps()
        return {**caps, "verbs": caps["verbs"] + ["gatt", "uart"]}


def test_packet_medium_announcing_an_op_group_and_uart_is_red(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_PacketWithGroup()))
    assert rc == 1, out
    gatt = _line(out, "verb gatt")
    assert gatt.startswith("FAIL") and "gatt.enum" in gatt and "ERROR" in gatt, gatt
    uart = _line(out, "verb uart")
    assert uart.startswith("FAIL") and "stream" in uart, uart


def test_server_that_dies_on_an_unknown_type_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(die_on_unknown=True), "--timeout", "1")
    assert rc == 1, out
    assert _line(out, "unknown-type").startswith("FAIL"), out


def test_a_v1_answer_to_a_newer_hello_is_a_warning_and_fails_strict(toy, capsys):
    # wire-protocol.md section 4: SHOULD refuse, MAY answer `welcome` v1 (the deployed fleet does)
    endpoint = toy(refuse_version=False)
    rc, out, _ = _run(capsys, endpoint)
    assert rc == 0, out
    line = _line(out, "version-refusal")
    assert line.startswith("WARN") and "accepted and answered as v1 (SHOULD refuse)" in line, line
    for probe in ("2:", "true:", "1.0:", "0:", "null:", '"1" (a string):'):
        assert probe in line, (probe, line)
    rc, out, _ = _run(capsys, endpoint, "--strict")
    assert rc == 1, out


def test_a_welcome_claiming_another_version_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(refuse_version="echo"), "--timeout", "1")
    assert rc == 1, out
    line = _line(out, "version-refusal")
    assert line.startswith("FAIL") and "only v1 may answer" in line, line


def test_a_server_lenient_on_a_string_version_is_seen(toy, capsys):
    rc, out, _ = _run(capsys, toy(refuse_version="lenient_str"), "--strict")
    assert rc == 1, out
    line = _line(out, "version-refusal")
    assert line.startswith("WARN") and '"1" (a string): accepted' in line, line


@pytest.mark.parametrize("mode, status, reason", [
    ("silent", "WARN", "closed without ERROR"),
    ("linger", "FAIL", "the connection stayed open"),
    ("mute", "FAIL", "no answer")])
def test_version_refusal_forms(toy, capsys, mode, status, reason):
    rc, out, _ = _run(capsys, toy(refuse_version=mode), "--timeout", "0.5")
    line = _line(out, "version-refusal")
    assert line.startswith(status) and reason in line, line
    assert rc == (1 if status == "FAIL" else 0), out


def test_server_mute_on_a_malformed_body_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(mute_on_malformed=True), "--timeout", "0.5")
    assert rc == 1, out
    line = _line(out, "malformed")
    assert line.startswith("FAIL") and "no ERROR and no close" in line, line


def test_server_refusing_unknown_fields_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(strict_fields=True))
    assert rc == 1, out
    line = _line(out, "unknown-field")
    assert line.startswith("FAIL") and "unknown field" in line, line
    assert _line(out, "handshake").startswith("PASS")      # a plain HELLO is still served


def test_a_capture_that_ignores_seconds_is_red_whatever_the_timeout(toy, capsys):
    # traffic keeps flowing and the server ends on its own window, 4.5 s: within the default reply
    # budget, but well past `seconds` = 1 plus the slack
    rc, out, _ = _run(capsys, toy(ignore_seconds=True, verbs=["sniff"]))
    assert rc == 1, out
    line = _line(out, "sniff-bound")
    assert line.startswith("FAIL") and "did not end the capture on `seconds`" in line, line


def test_a_request_served_before_hello_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(serve_before_hello=True))
    assert rc == 1, out
    line = _line(out, "hello-first")
    assert line.startswith("FAIL") and "served" in line, line


def test_an_error_without_msg_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(error_without_msg=True))
    assert rc == 1, out
    assert _line(out, "error-form").startswith("FAIL"), out


@pytest.mark.parametrize("bad", [{"meta": "not-an-object"}, {"protocol": ["x"]},
                                 {"ts": {"a": 1}}, {"direction": "sideways"}])
def test_a_malformed_frame_is_red(toy, capsys, bad):
    rc, out, _ = _run(capsys, toy(frame=bad, verbs=["sniff"]))
    assert rc == 1, out
    assert _line(out, "sniff-bound").startswith("FAIL"), out


def test_sniff_announced_without_pcap_dlt_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(pcap_dlt=None))
    assert rc == 1, out
    line = _line(out, "handshake")
    assert line.startswith("FAIL") and "pcap_dlt" in line, line


@pytest.mark.parametrize("value", ["yes", "Close", True, ["close"]])
def test_a_stream_end_other_than_close_is_red(toy, capsys, value):
    """A client holds such a server to the strict rule (wire-protocol.md section 6.3), so its
    author most likely meant something the client will not do: the check says so."""
    rc, out, _ = _run(capsys, toy(stream_end=value))
    assert rc == 1, out
    line = _line(out, "handshake")
    assert line.startswith("FAIL") and "stream_end" in line, line


def test_a_stream_end_of_close_passes_the_handshake(toy, capsys):
    rc, out, _ = _run(capsys, toy(stream_end="close"))
    assert _line(out, "handshake").startswith("PASS"), out


def test_wirecheck_cannot_be_told_from_a_real_client(toy, capsys):
    """A server that announces inject to players only still shows it to wirecheck: every ordinary
    HELLO of the check is the one a plain `probe` sends."""
    endpoint = toy(hide_from_checkers=True)
    rc, out, _ = _run(capsys, endpoint, "--strict")
    assert rc == 1 and "announced but not exercised: verb inject" in out, out
    assert _client_hello() in toy.last.hellos
    assert wirecheck.CLIENT_ID == f"espilon-probe/{__version__}"


def test_capture_over_count_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(frames=3))
    assert rc == 1, out
    line = _line(out, "sniff-bound")
    assert line.startswith("FAIL") and "FRAMEs sent for count 1" in line, line


def test_capture_never_ended_by_the_server_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(end_sniff=False, frames=0), "--timeout", "0.5")
    assert rc == 1, out
    line = _line(out, "sniff-bound")
    assert line.startswith("FAIL") and "did not end the capture" in line, line


def test_server_awaiting_an_oversize_body_is_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(await_oversize=True), "--timeout", "0.5")
    assert rc == 1, out
    line = _line(out, "oversize")
    assert line.startswith("FAIL") and "body is being awaited" in line, line


def test_hostile_server_name_is_rendered_inert_and_red(toy, capsys):
    rc, out, _ = _run(capsys, toy(server="evil/1.0\x1b[2J\x07"))
    assert rc == 1, out
    assert "\x1b" not in out and "\x07" not in out
    line = _line(out, "server-field")
    assert line.startswith("FAIL") and "\\x1b" in line, line


def test_missing_server_name_warns_and_fails_only_under_strict(toy, capsys):
    endpoint = toy(server=None)
    rc, out, _ = _run(capsys, endpoint)
    assert rc == 0, out
    assert _line(out, "server-field").startswith("WARN")
    rc, out, _ = _run(capsys, endpoint, "--strict")
    assert rc == 1 and "count as failures" in out, out


def test_the_0_1_reference_peer_fails_the_version_refusal(tmp_path, capsys):
    """The 0.1 server behaviour, in its own process on the 0.1.0 codec: it answers every HELLO
    with WELCOME v1 and does not name itself, two warnings. The one failure is real: this test
    double announces the `subghz` group but serves none of its OPs."""
    log = tmp_path / "peer.log"
    log.touch()
    proc = subprocess.Popen([sys.executable, "-I", str(COMPAT / "v1_peer.py"), "--device", "radio",
                             "--log", str(log)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=minimal_env())
    try:
        line = proc.stdout.readline()
        assert line.startswith("PORT "), line
        rc, out, _ = _run(capsys, f"tcp://127.0.0.1:{int(line.split()[1])}")
    finally:
        proc.kill()
        proc.wait()
    assert rc == 1, out
    assert _line(out, "version-refusal").startswith("WARN")       # answers v1: allowed, not asked
    assert _line(out, "server-field").startswith("WARN")
    failed = {line[6:].split("  ")[0].strip() for line in _lines(out, "FAIL")}
    assert failed == {"verb subghz"}, out


# --- exit codes and drift -------------------------------------------------------------------------

def test_nothing_listening_is_no_verdict(capsys):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    rc, out, err = _run(capsys, f"tcp://127.0.0.1:{port}")
    assert rc == 2 and out == "" and "no verdict" in err


@pytest.mark.parametrize("argv", [["tcp://h:1", "--sniff-slack", "0"],
                                  ["tcp://h:1", "--sniff-slack", "-1"],
                                  ["tcp://h:1", "--sniff-slack", "nan"],
                                  ["tcp://h:1", "--sniff-slack", "31"]])
def test_sniff_slack_out_of_range_is_a_usage_error(argv, capsys):
    assert wirecheck.main(argv) == 2
    assert "--sniff-slack" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["nohost"], ["tcp://h:0"], ["udp://h:1"],
                                  ["tcp://h:1", "--inject-hex", "zz"],
                                  ["tcp://h:1", "--timeout", "nan"], ["tcp://h:\u0668\u0660"],
                                  ["tcp://h:+80"], ["tcp://h:1", "--baud", "0"], []])
def test_usage_errors_exit_2(argv, capsys):
    try:
        rc = wirecheck.main(argv)
    except SystemExit as e:
        rc = e.code
    assert rc == 2


def test_wirecheck_knows_every_verb_the_client_gates_on():
    assert set(wirecheck.VERBS) == set(cli._VERB_REQUIRES.values())


def test_discovery_ops_are_the_client_messages():
    # Built by the client's own protocol functions: the same verb and args the CLI sends.
    assert wirecheck.discovery_op("spi") == {"t": wire.OP, "verb": "spi.id", "args": {"cs": 0}}
    assert wirecheck.discovery_op("gatt") == {"t": wire.OP, "verb": "gatt.enum", "args": {}}
    for group in wirecheck.DISCOVERY:
        assert wirecheck.discovery_op(group)["verb"].startswith(group + ".")


class _FaultyPacket(CanFrameMedium):
    """A packet medium whose scan and capture raise, like a real one losing its interface."""

    def scan(self, seconds=None, count=None):
        raise RuntimeError("interface went away")

    def take_frames(self, count, deadline):
        raise RuntimeError("interface went away")


def test_medium_fault_is_an_error_and_the_server_keeps_serving(bridge, capsys):
    endpoint = bridge(_FaultyPacket())
    rc, out, _ = _run(capsys, endpoint, "--timeout", "1")
    assert rc == 1, out
    scan = _line(out, "verb scan")
    assert scan.startswith("FAIL") and "scan failed: interface went away" in scan, scan
    assert "sniff failed: interface went away" in _line(out, "verb sniff")
    # checked after both faults: the daemon is still accepting and answering
    assert _line(out, "verb replay").startswith("PASS"), out
    for name in ("version-refusal", "unknown-type", "oversize", "malformed"):
        assert _line(out, name).startswith("PASS"), name


class _FakeScanner:
    def __init__(self, detection_callback=None):
        pass

    async def start(self):
        pass

    async def stop(self):
        pass


def test_hci_without_a_target_is_conformant(bridge, capsys, monkeypatch):
    """`probe-bridge --medium hci` with no --target scans only: it announces scan, not gatt (which
    it would refuse, `gatt needs a target peripheral`)."""
    import sys
    import types
    from espilon_probe.bridges.media import hci
    fake = types.ModuleType("bleak")
    fake.BleakScanner = _FakeScanner
    monkeypatch.setitem(sys.modules, "bleak", fake)
    monkeypatch.setattr(hci, "_SCAN_WINDOW", 0.01)
    medium = hci.HciMedium("")
    medium.open()
    try:
        rc, out, _ = _run(capsys, bridge(medium))
    finally:
        medium.close()
    assert rc == 0, out
    assert "verb gatt" not in out and _line(out, "verb scan").startswith("PASS")


class _Console:
    shape = "op_console"

    def apply_config(self, config):
        pass

    def caps(self):
        return {"protocol": "esp", "channels": [], "verbs": ["scan", "esp", "uart"],
                "shape": "op_console", "meta": {}}

    def scan(self, seconds=None, count=None):
        return [{"chip": "esp32"}]

    def op(self, verb, args):
        return {"efuse": {}}

    def peek(self):
        return b""

    def consume(self, n):
        pass

    def write(self, data):
        raise AssertionError("an op_console is read-only")


def test_op_console_medium_is_conformant(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_Console()), "--timeout", "2")
    assert rc == 0, out
    assert _line(out, "verb esp").startswith("PASS")
    assert _line(out, "verb uart").startswith("PASS")


# --- the line rate: a check never changes it unless told to ---------------------------------------

def test_baud_is_sent_only_when_given(toy, capsys):
    endpoint = toy()
    _run(capsys, endpoint)
    assert toy.last.hellos, "the toy saw no HELLO"
    assert all("baud" not in (h.get("config") or {}) for h in toy.last.hellos), toy.last.hellos
    endpoint = toy()
    _run(capsys, endpoint, "--baud", "57600")
    ordinary = [h for h in toy.last.hellos if h.get("version") == wire.PROTO_VERSION]
    assert ordinary and all(h["config"].get("baud") == 57600 for h in ordinary), ordinary


def _line_rate(port):
    """The rate a serial relay runs at, read with a HELLO that asks for none."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        wire.send(s.makefile("wb"), wire.hello({}))
        return wire.decode(s.makefile("rb"))["capabilities"]["meta"]["baud"]
    finally:
        s.close()


@needs_pty
def test_wirecheck_leaves_a_live_serial_line_rate_alone(capsys):
    import pty
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", os.ttyname(slave), "--baud", "9600",
                             "--idle-timeout", "0"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": str(COMPAT.parent.parent / "src")})
    try:
        port = int(proc.stdout.readline().split()[-1])
        assert _line_rate(port) == 9600
        rc, out, _ = _run(capsys, f"tcp://127.0.0.1:{port}")
        assert rc == 0, out
        assert _line_rate(port) == 9600, "wirecheck changed the rate of a live serial link"
        rc, out, _ = _run(capsys, f"tcp://127.0.0.1:{port}", "--baud", "19200")
        assert rc == 0, out
        # the check's connections ran at 19200 (test_baud_is_sent_only_when_given pins the
        # HELLOs); once they are gone, a client asking no rate finds the operator's again
        assert _line_rate(port) == 9600, "the relay kept the rate a finished check asked for"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        os.close(master)
        os.close(slave)


# --- the sniff slack: a slow link is not a server that ignores `seconds` --------------------------

def test_a_slow_link_needs_the_slack_widened_and_says_so(toy, capsys):
    endpoint = toy(sniff_late=1.6, verbs=["sniff"], frames=0)
    rc, out, _ = _run(capsys, endpoint)
    assert rc == 1, out                     # the default bound: 1 s of slack is too short here
    assert _line(out, "sniff-bound").startswith("FAIL"), out
    rc, out, _ = _run(capsys, endpoint, "--sniff-slack", "3")
    line = _line(out, "sniff-bound")
    assert rc == 0 and line.startswith("PASS") and "slack 3s" in line, out


def test_a_widened_slack_still_catches_a_server_that_ignores_seconds(toy, capsys):
    # the server ends on its own 4.5 s window: past 1 s + 2 s of slack
    rc, out, _ = _run(capsys, toy(ignore_seconds=True, verbs=["sniff"]), "--sniff-slack", "2")
    assert rc == 1, out
    line = _line(out, "sniff-bound")
    assert line.startswith("FAIL") and "+ 2s" in line, line


class _Recorded(CanFrameMedium):
    """A medium written to the take_frames contract before 1.0.0rc1: its whole recording on every
    call. Served in slices, the capture is the recording again and again."""

    REC = [can.encode_frame(0x100 + i, bytes([i])) for i in range(3)]

    def take_frames(self, count, deadline):
        return list(self.REC[:count] if count is not None else self.REC)


class _Bus(CanFrameMedium):
    """A contract-abiding bus: each call returns what arrived since the previous one."""

    def __init__(self):
        super().__init__()
        self.n = 0

    def take_frames(self, count, deadline):
        out = []
        while (count is None or len(out) < count) and time.monotonic() < deadline:
            self.n += 1
            out.append(can.encode_frame(0x100, self.n.to_bytes(4, "big")))
            time.sleep(0.01)
        return out


def test_a_capture_repeating_the_old_contract_recording_is_a_warning(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_Recorded()), "--timeout", "2")
    line = _line(out, "sniff-bound")
    assert line.startswith("WARN") and "frames it already returned" in line, line


def test_a_bus_that_moves_on_is_not_flagged(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_Bus()), "--timeout", "2")
    assert _line(out, "sniff-bound").startswith("PASS"), out


def test_the_repetition_detector_needs_a_true_repetition():
    rb = wirecheck._repeated_block
    assert rb(["a", "b", "c"] * 4) == (3, 4)
    assert rb(["a", "b"] * 3) == (2, 3)
    assert rb(["a", "b"] * 2) is None                    # twice is not enough
    assert rb(["a"] * 9) is None                         # one constant frame: a plain periodic bus
    assert rb(["a", "b", "c"] * 3 + ["d"]) is None        # something else in the capture
    assert rb([]) is None


class _WholeQueue(CanFrameMedium):
    """The blind tester's faulty target: a queue that grows, handed over whole on every call."""

    def __init__(self):
        super().__init__()
        self.queue = []
        self.start = time.monotonic()

    def take_frames(self, count, deadline):
        while len(self.queue) < int((time.monotonic() - self.start) / 0.02):
            self.queue.append(can.encode_frame(0x100, len(self.queue).to_bytes(4, "big")))
        time.sleep(max(0.0, deadline - time.monotonic()))
        return list(self.queue[:count] if count is not None else self.queue)


def test_a_target_handing_over_its_whole_growing_queue_is_a_warning(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_WholeQueue()), "--timeout", "2", "--strict")
    line = _line(out, "sniff-bound")
    assert line.startswith("WARN") and "frames it already returned" in line, line
    assert rc == 1, out                               # --strict: a warning is a failure


def test_a_socketcan_like_bus_with_per_frame_times_is_not_flagged():
    cap = [(1000.0 + i * 0.01, "0001000001000000aa00000000000000") for i in range(100)]
    assert wirecheck._resent_frames(cap) is None      # a constant frame, its own time each


def test_the_resend_detector_on_batches():
    rs = wirecheck._resent_frames
    grow = [(t, f"f{i}") for t in range(5) for i in range(t + 2)]    # [f0 f1] [f0 f1 f2] ...
    assert "repeats each call's frames at the start of the next" in rs(grow)
    moving = [(t, f"f{t}{i}") for t in range(5) for i in range(3)]   # new frames each call
    assert rs(moving) is None


class _MonotonicStamps(CanFrameMedium):
    """Stamps its frames with time.monotonic(): pcaps dated 1970."""

    def take_frames(self, count, deadline):
        time.sleep(max(0.0, deadline - time.monotonic()))
        return [(time.monotonic(), can.encode_frame(0x100, b"\x01"))]


class _WallStamps(CanFrameMedium):
    def take_frames(self, count, deadline):
        time.sleep(max(0.0, deadline - time.monotonic()))
        return [(time.time(), can.encode_frame(0x100, int(time.time() * 10).to_bytes(8, "big")))]


def test_frames_stamped_with_a_monotonic_clock_are_a_warning(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_MonotonicStamps()), "--timeout", "2")
    line = _line(out, "sniff-bound")
    assert line.startswith("WARN") and "not a wall-clock time" in line, line


def test_frames_stamped_with_the_wall_clock_pass(bridge, capsys):
    rc, out, _ = _run(capsys, bridge(_WallStamps()), "--timeout", "2")
    assert _line(out, "sniff-bound").startswith("PASS"), out
