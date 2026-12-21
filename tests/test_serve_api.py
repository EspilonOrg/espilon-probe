"""The public server API: `espilon_probe.bridges.serve`, `Medium`, `__all__`, and the toy example.

What a user writes against is frozen in 1.0, so it is pinned here: the exported names, the shape
table `serve` checks a medium against (it must cover every shape the wire knows), the hooks `serve`
calls (open before bind, close always, alive to stop), its refusals (an unknown shape, a missing
method, a remote address, a bad idle timeout) raised before anything is opened, and SIGTERM ending
it with `close()` run. `examples/toy_target.py` uses the public API only, answers exactly as the
`probe demo` medium does, and passes `wirecheck --strict` as a real process.
"""

import ast
import importlib.util
import inspect
import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import typing

import pytest

import espilon_probe.bridges as bridges
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import Medium, RemoteListenRefused, serve, wirecheck
from espilon_probe.core import wire
from espilon_probe.demo import _DemoLockMedium
from espilon_probe.protocols import ble

from _host import needs_posix_signals, needs_proc_net_tcp

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
EXAMPLE = ROOT / "src" / "espilon_probe" / "examples" / "toy_target.py"


def _example_module():
    spec = importlib.util.spec_from_file_location("toy_target_example", EXAMPLE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Hooked:
    """A transaction medium that records the order of its lifecycle hooks."""

    shape = "transaction"

    def __init__(self):
        self.calls = []
        self.running = True

    def open(self):
        self.calls.append("open")

    def close(self):
        self.calls.append("close")

    def alive(self):
        return self.running

    def apply_config(self, config):
        pass

    def caps(self):
        return {"protocol": "ble", "channels": [], "verbs": ["gatt"], "shape": "transaction",
                "meta": {}}

    def op(self, verb, args):
        if verb == "gatt.enum":
            return {"characteristics": []}
        raise ValueError("unsupported op")


def _serve_in_thread(medium, **kwargs):
    ready = threading.Event()
    port = []
    errors = []

    def on_ready(p):
        port.append(p)
        ready.set()

    def run():
        try:
            serve(medium, on_ready=on_ready, **kwargs)
        except BaseException as e:          # surfaced by the test, never swallowed
            errors.append(e)
            ready.set()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert ready.wait(10), "serve never reported ready"
    assert not errors, errors
    return t, port[0]


# --- the exported surface -------------------------------------------------------------------------

def test_all_is_the_frozen_public_surface():
    assert sorted(bridges.__all__) == ["BridgeServer", "Medium", "RemoteListenRefused", "serve"]
    for name in bridges.__all__:
        assert getattr(bridges, name) is not None
        assert inspect.getdoc(getattr(bridges, name)), f"{name} has no docstring"


def test_medium_is_a_protocol_covering_every_shape():
    assert issubclass(Medium, typing.Protocol)
    assert set(bridges._SHAPE_METHODS) == set(wire.SHAPES), "a wire shape serve cannot check"
    methods = {name for name, _ in inspect.getmembers(Medium, inspect.isfunction)
               if not name.startswith("_")}
    needed = {"caps", "apply_config", "scan"}
    for names in bridges._SHAPE_METHODS.values():
        needed |= set(names)
    assert needed <= methods, needed - methods
    for name in methods:
        assert inspect.getdoc(getattr(Medium, name)), f"Medium.{name} has no docstring"
    assert "shape" in typing.get_type_hints(Medium)


def test_every_method_the_server_calls_is_on_the_protocol():
    """The Protocol describes what BridgeServer calls: every `self.medium.<name>(` in server.py."""
    tree = ast.parse((SRC / "espilon_probe" / "bridges" / "server.py").read_text())
    called = {n.func.attr for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "medium"}
    assert called, "no medium call found: the collector is blind"
    methods = {name for name, _ in inspect.getmembers(Medium, inspect.isfunction)
               if not name.startswith("_")}
    assert called <= methods, called - methods


# --- serve(): lifecycle ---------------------------------------------------------------------------

def test_serve_opens_serves_and_closes():
    medium = _Hooked()
    t, port = _serve_in_thread(medium, idle_timeout=30)
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    try:
        assert b.capabilities().verbs == ["gatt"]
        assert ble.gatt_enum(b) == {"characteristics": []}
    finally:
        b.close()
    assert medium.calls == ["open"]
    medium.running = False                  # alive() turns False: the server stops on its own
    t.join(10)
    assert not t.is_alive(), "serve did not stop when alive() went False"
    assert medium.calls == ["open", "close"]


def test_serve_prints_the_bridge_ready_line_by_default(capsys):
    medium = _Hooked()
    medium.running = False                  # stop at once, after binding and announcing
    serve(medium)
    out = capsys.readouterr().out
    assert out.startswith("PROBE_BRIDGE_LISTENING "), out
    assert int(out.split()[1]) > 0
    assert medium.calls == ["open", "close"]


def test_serve_closes_the_medium_when_bind_fails():
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    medium = _Hooked()
    try:
        with pytest.raises(OSError):
            serve(medium, port=busy.getsockname()[1])
    finally:
        busy.close()
    assert medium.calls == ["open", "close"], "a failed bind left the medium open"


# --- serve(): refusals, all before anything is opened ---------------------------------------------

class _NoShape(_Hooked):
    shape = "radio"


class _NoOp:
    shape = "transaction"

    def __init__(self):
        self.calls = []

    def open(self):
        self.calls.append("open")

    def caps(self):
        return {}

    def apply_config(self, config):
        pass


class _PacketWithoutTake(_NoOp):
    shape = "packet"

    def inject(self, frame):
        pass


def _refusal(medium, timeout=5.0, **kwargs):
    """What serve() raises for `medium`, under a time limit: a serve() that does not refuse would
    otherwise serve forever and hold the whole run."""
    raised = []

    def run():
        try:
            serve(medium, on_ready=lambda port: None, **kwargs)
        except BaseException as e:
            raised.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), f"serve() did not refuse within {timeout:g}s, it is serving"
    assert raised, "serve() returned without refusing"
    return raised[0]


@pytest.mark.parametrize("medium, match", [
    (_NoShape(), "medium.shape must be one of"),
    (_NoOp(), "transaction medium needs: op"),
    (_PacketWithoutTake(), "packet medium needs: take_frames"),
])
def test_serve_refuses_an_incomplete_medium_before_opening_it(medium, match):
    e = _refusal(medium)
    assert isinstance(e, TypeError) and re.search(match, str(e)), e
    assert "open" not in medium.calls


@pytest.mark.parametrize("bad", [0, -1, True, "5", float("nan")])
def test_serve_refuses_a_bad_idle_timeout(bad):
    medium = _Hooked()
    with pytest.raises(ValueError, match="idle_timeout"):
        serve(medium, idle_timeout=bad)
    assert medium.calls == []


def test_serve_refuses_a_remote_address_before_opening_the_medium():
    medium = _Hooked()
    with pytest.raises(RemoteListenRefused, match="not a loopback address"):
        serve(medium, "0.0.0.0")
    assert medium.calls == []


def test_serve_accepts_a_remote_address_when_allowed():
    medium = _Hooked()
    t, port = _serve_in_thread(medium, host="0.0.0.0", allow_remote=True)
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    b.close()
    medium.running = False
    t.join(10)
    assert medium.calls == ["open", "close"]


@pytest.mark.parametrize("host", ["::1", "[::1]"])
def test_an_ipv6_address_is_refused_as_unsupported(host):
    medium = _Hooked()
    e = _refusal(medium, host=host)
    assert isinstance(e, ValueError) and "IPv6" in str(e) and "not supported" in str(e), e
    assert medium.calls == []
    with pytest.raises(ValueError, match="IPv6"):
        bridges.BridgeServer(medium, host).bind()


# --- a medium that misbehaves gets an ERROR, never the end of the server --------------------------

class _Packet:
    shape = "packet"

    def __init__(self, frames=None, alive=None):
        self.frames = frames
        self._alive = alive

    def caps(self):
        return {"protocol": "can", "channels": [], "verbs": ["scan", "sniff", "inject", "replay"],
                "shape": "packet", "meta": {}, "pcap_dlt": 227}

    def apply_config(self, config):
        pass

    def inject(self, frame):
        pass

    def take_frames(self, count, deadline):
        # A bus FIFO: what was captured is handed over once (the server calls once per slice).
        frames, self.frames = self.frames, []
        return frames

    def scan(self, seconds=None, count=None):
        return []


def _exchange(port, msg):
    """One connection: HELLO, `msg`, then every reply up to the one that ends the request."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    r = s.makefile("rb")
    try:
        s.sendall(wire.encode(wire.hello()))
        first = wire.decode(r)
        if first.get("t") != wire.WELCOME:
            return [first]
        s.sendall(wire.encode(msg))
        out = []
        while True:
            m = wire.decode(r)
            if m is None:
                return out
            out.append(m)
            if m["t"] in (wire.SNIFF_END, wire.ERROR, wire.SCAN_RESULT, wire.OP_RESULT):
                return out
    finally:
        r.close()
        s.close()


_SNIFF = {"t": wire.SNIFF, "count": None, "seconds": 0.2, "channel": None}


@pytest.mark.parametrize("frames", [None, [3, 5], ["0102"], [b"\x01", 5], {"a": b"x"}])
def test_take_frames_of_the_wrong_type_is_an_error_and_nothing_is_sent(frames):
    medium = _Packet(frames)
    t, port = _serve_in_thread(medium, idle_timeout=30)
    replies = _exchange(port, _SNIFF)
    assert [m["t"] for m in replies] == [wire.ERROR], replies       # no FRAME, no bytes(5) zeros
    assert replies[0]["msg"].startswith("sniff failed: the medium returned"), replies
    assert _exchange(port, {"t": wire.SCAN})[-1]["t"] == wire.SCAN_RESULT    # still serving
    assert t.is_alive()


def test_bytes_and_bytearray_frames_are_sent():
    medium = _Packet([b"\x01\x02", bytearray(b"\x03")])
    _, port = _serve_in_thread(medium, idle_timeout=30)
    replies = _exchange(port, _SNIFF)
    assert [m["t"] for m in replies] == [wire.FRAME, wire.FRAME, wire.SNIFF_END], replies
    assert [m["raw"] for m in replies[:2]] == ["0102", "03"]


@pytest.mark.parametrize("raises_after", [0, 3])
def test_alive_that_raises_stops_serve_cleanly(raises_after):
    calls = []

    def alive():
        calls.append(1)
        if len(calls) > raises_after:
            raise RuntimeError("usb gone")
        return True

    medium = _Packet([], alive=None)
    medium.alive = alive
    medium.close = lambda: calls.append("closed")
    raised = []

    def run():
        try:
            serve(medium, on_ready=lambda port: None)
        except BaseException as e:
            raised.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "serve kept running after alive() raised"
    assert raised == [], raised                     # a clean stop, no exception out of serve
    assert calls[-1] == "closed"


class _OpResult(_Hooked):
    def __init__(self, result):
        super().__init__()
        self.result = result

    def op(self, verb, args):
        return self.result


@pytest.mark.parametrize("result", [None, [1], "ok", 3])
def test_an_op_result_that_is_not_an_object_is_an_error(result):
    t, port = _serve_in_thread(_OpResult(result), idle_timeout=30)
    replies = _exchange(port, {"t": wire.OP, "verb": "gatt.enum", "args": {}})
    assert [m["t"] for m in replies] == [wire.ERROR], replies
    assert "returned no result object" in replies[0]["msg"]
    assert t.is_alive()


def test_a_scan_that_is_not_a_list_and_caps_that_are_not_an_object_are_errors():
    medium = _Packet([])
    medium.scan = lambda seconds=None, count=None: (x for x in [{"id": 1}])
    _, port = _serve_in_thread(medium, idle_timeout=30)
    replies = _exchange(port, {"t": wire.SCAN})
    assert replies[-1]["t"] == wire.ERROR and "no item list" in replies[-1]["msg"], replies
    medium = _Packet([])
    medium.caps = lambda: None
    _, port = _serve_in_thread(medium, idle_timeout=30)
    replies = _exchange(port, {"t": wire.SCAN})
    assert replies[0]["t"] == wire.ERROR and "not an object" in replies[0]["msg"], replies


# --- serve(): SIGTERM -----------------------------------------------------------------------------

_SIGTERM_TARGET = '''
import sys
from espilon_probe.bridges import serve

class M:
    shape = "transaction"
    def caps(self):
        return {"protocol": "ble", "channels": [], "verbs": [], "shape": "transaction", "meta": {}}
    def apply_config(self, config):
        pass
    def op(self, verb, args):
        raise ValueError("no op")
    def close(self):
        open(sys.argv[1], "w").write("closed")

serve(M())
'''


_SLOW_CLOSE_TARGET = _SIGTERM_TARGET.replace(
    '        open(sys.argv[1], "w").write("closed")',
    '        import time\n        time.sleep(1.5)\n        open(sys.argv[1], "w").write("closed")')


@needs_posix_signals
def test_a_second_sigterm_during_close_does_not_cut_it(tmp_path):
    script = tmp_path / "target.py"
    script.write_text(_SLOW_CLOSE_TARGET)
    assert "time.sleep(1.5)" in script.read_text()
    marker = tmp_path / "closed"
    proc = subprocess.Popen([sys.executable, str(script), str(marker)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(SRC)})
    try:
        line = proc.stdout.readline().decode()
        assert line.startswith("PROBE_BRIDGE_LISTENING"), (line, proc.stderr.read1(4096))
        proc.send_signal(signal.SIGTERM)
        time.sleep(0.5)                             # inside the slow close()
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert marker.exists() and marker.read_text() == "closed", "a second SIGTERM cut close()"
    assert rc == 0, (rc, proc.stderr.read())


@needs_posix_signals
def test_sigterm_ends_serve_with_close_run(tmp_path):
    script = tmp_path / "target.py"
    script.write_text(_SIGTERM_TARGET)
    marker = tmp_path / "closed"
    proc = subprocess.Popen([sys.executable, str(script), str(marker)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(SRC)})
    try:
        line = proc.stdout.readline().decode()
        assert line.startswith("PROBE_BRIDGE_LISTENING"), (line, proc.stderr.read1(4096))
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert rc == 0, (rc, proc.stderr.read())
    assert marker.read_text() == "closed", "SIGTERM ended serve without close()"


# --- examples/toy_target.py -----------------------------------------------------------------------

def test_the_example_uses_the_public_api_only():
    tree = ast.parse(EXAMPLE.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("espilon_probe"):
            assert node.module == "espilon_probe.bridges", node.module
            assert {a.name for a in node.names} <= set(bridges.__all__)
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("espilon_probe") for a in node.names)


def test_the_example_answers_as_the_demo_medium_does():
    """Promoted, not forked: the same caps, scan and op results, step for step."""
    toy, demo = _example_module().ToyLock(), _DemoLockMedium()
    assert toy.caps() == demo.caps()
    assert toy.scan() == demo.scan()
    steps = [("gatt.enum", {}), ("gatt.read", {"handle": 1}), ("gatt.read", {"handle": 2}),
             ("gatt.read", {"handle": 3}), ("gatt.read", {"handle": "0x0009"}),
             ("gatt.write", {"handle": 2, "value": "01"}), ("gatt.read", {"handle": 3}),
             ("gatt.write", {"handle": 3, "value": "01"}),
             ("gatt.write", {"handle": 2, "value": "00"}), ("gatt.read", {"handle": 3})]
    for verb, args in steps:
        assert toy.op(verb, args) == demo.op(verb, args), (verb, args)
    for verb, args in [("gatt.read", {"handle": True}), ("gatt.read", {"handle": "x"}),
                       ("gatt.read", {}), ("gatt.write", {"handle": 2, "value": "zz"}),
                       ("gatt.write", {"handle": 2, "value": 1}), ("gatt.nope", {})]:
        with pytest.raises(Exception):
            demo.op(verb, args)
        with pytest.raises(ValueError):
            toy.op(verb, args)


def test_the_example_passes_wirecheck_strict(capsys, run_example):
    proc = run_example("--listen", "127.0.0.1:0")
    line = proc.stdout.readline().decode()
    assert line.startswith("PROBE_BRIDGE_LISTENING"), (line, proc.stderr.read1(4096))
    port = int(line.split()[1])
    rc = wirecheck.main([f"tcp://127.0.0.1:{port}", "--strict"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "result: conformant" in out and "0 failed, 0 warning(s)" in out, out


@pytest.fixture
def run_example():
    """Start examples/toy_target.py; every process started is killed and reaped when the test
    ends, passed, failed or timed out, so none is left listening (on 0.0.0.0 in one test)."""
    started = []

    def start(*args):
        proc = subprocess.Popen([sys.executable, str(EXAMPLE), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(SRC)})
        started.append(proc)
        return proc
    yield start
    for proc in started:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        for stream in (proc.stdout, proc.stderr):
            stream.close()


def test_the_example_refuses_a_remote_listen_without_allow_remote(run_example):
    proc = run_example("--listen", "0.0.0.0:0")
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == 2
    assert out == b"", out                       # nothing listened, no port announced
    assert b"not a loopback address" in err and b"allow_remote" in err, err


def test_the_example_rejects_a_malformed_listen(run_example):
    for bad in ("41000", "host:", "host:port", "127.0.0.1:99999"):
        proc = run_example("--listen", bad)
        _, err = proc.communicate(timeout=30)
        assert proc.returncode == 2 and b"expected host:port" in err, (bad, err)


@needs_proc_net_tcp
def test_the_example_serves_every_interface_with_allow_remote(capsys, run_example):
    """The container recipe of docs/server/probe-bridge.md: 0.0.0.0, explicitly accepted."""
    proc = run_example("--listen", "0.0.0.0:0", "--allow-remote")
    line = proc.stdout.readline().decode()
    assert line.startswith("PROBE_BRIDGE_LISTENING"), (line, proc.stderr.read1(4096))
    port = int(line.split()[1])
    with socket.create_connection(("127.0.0.1", port), timeout=10):
        pass
    bound = [c for c in _listening_tcp() if c[1] == port]
    assert bound and bound[0][0] == "0.0.0.0", bound
    assert wirecheck.main([f"tcp://127.0.0.1:{port}", "--strict"]) == 0, capsys.readouterr().out


def _listening_tcp():
    """(address, port) of every IPv4 TCP socket in LISTEN state, from /proc/net/tcp."""
    rows = []
    with open("/proc/net/tcp", encoding="ascii") as fh:
        next(fh)
        for line in fh:
            local, state = line.split()[1], line.split()[3]
            if state != "0A":
                continue
            ip_hex, port_hex = local.split(":")
            ip = ".".join(str(int(ip_hex[i:i + 2], 16)) for i in (6, 4, 2, 0))
            rows.append((ip, int(port_hex, 16)))
    return rows
