"""The client hands the target its line rate in HELLO.config, but only when one was asked for.

A real line garbles output when the client's baud != the device's true line rate, so a client
that asks for a rate (`--baud`, or `probe use --baud`) sends it at handshake time. A client that
asks for none sends none: a serial relay applies `baud`, so sending a default used to reset a live
link (a relay started at 9600 was left at 115200 by a plain `probe info`). On its side, the serial
medium returns to the operator's `probe-bridge --baud` when a client asks for none, so a client
never inherits the rate the previous one set. These tests pin all of it:

  - the wire `hello()` constructor is backward compatible (config defaults to {}),
  - VirtualBackend(baud=N) sends {"baud": N}; VirtualBackend() sends no baud,
  - `probe` sends the --baud flag, else the persisted `probe use --baud`, else nothing,
  - the serial medium falls back to its operator rate, on a pty and end to end.
"""

import os
try:
    import pty
except ImportError:          # no pty off POSIX: the tests that need one are marked
    pty = None
import socket
import subprocess
import sys

import pytest

from espilon_probe import cli, config
from espilon_probe.bridges.media.serial import SerialMedium
from espilon_probe.backends.serial import SerialBackend
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core import wire

from _mock_bridge import GATT_CAPS, serve_mock
from _host import needs_pty


def test_hello_is_backward_compatible():
    # Old callers pass nothing; config must still be present and empty (the bridge reads it).
    assert wire.hello() == {"t": wire.HELLO, "version": wire.PROTO_VERSION, "config": {}}
    assert wire.hello({"baud": 57600})["config"] == {"baud": 57600}


def test_virtual_backend_sends_baud_in_hello_config():
    captured: dict = {}
    srv, port = serve_mock(GATT_CAPS, lambda msg: wire.error("unused"), captured=captured)
    try:
        b = VirtualBackend(f"tcp://127.0.0.1:{port}", baud=57600)
        b.open()
        b.close()
    finally:
        srv.shutdown()
        srv.server_close()
    assert captured["hello"]["t"] == wire.HELLO
    assert captured["hello"].get("config", {}).get("baud") == 57600


def test_virtual_backend_sends_no_baud_when_none_is_asked():
    captured: dict = {}
    srv, port = serve_mock(GATT_CAPS, lambda msg: None, captured=captured)
    try:
        b = VirtualBackend(f"tcp://127.0.0.1:{port}")   # no rate asked
        b.open()
        b.close()
    finally:
        srv.shutdown()
        srv.server_close()
    assert captured["hello"]["config"] == {}


_UART_CAPS = {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream",
              "meta": {}}


def _cli_hello(argv, capsys):
    captured: dict = {}
    srv, port = serve_mock(_UART_CAPS, lambda msg: None, captured=captured)
    try:
        os.environ["ESP_PROBE"] = f"tcp://127.0.0.1:{port}"
        assert cli.main(argv + ["info"]) == 0
        capsys.readouterr()
    finally:
        os.environ.pop("ESP_PROBE", None)
        srv.shutdown()
        srv.server_close()
    return captured["hello"]["config"]


def test_probe_sends_the_rate_asked_for_and_no_other(capsys):
    assert _cli_hello([], capsys) == {}
    assert _cli_hello(["--baud", "57600"], capsys) == {"baud": 57600}
    config.save({"baud": 9600})                          # probe use --baud 9600
    assert _cli_hello([], capsys) == {"baud": 9600}
    assert _cli_hello(["--baud", "57600"], capsys) == {"baud": 57600}   # the flag wins


def test_the_hello_without_baud_is_a_valid_v1_codec_message():
    msg = wire.hello(config=VirtualBackend("tcp://h:1")._hello_config(), client="espilon-probe/x")
    assert wire.decode(__import__("io").BytesIO(wire.encode(msg))) == msg
    assert msg["config"] == {}


@needs_pty
def test_the_serial_medium_returns_to_the_operator_rate():
    master, slave = pty.openpty()
    medium = SerialMedium(os.ttyname(slave), baud=9600)
    medium.open()
    try:
        medium.apply_config({"baud": 19200})
        assert medium.caps()["meta"]["baud"] == 19200
        for none_asked in ({}, {"baud": 0}, {"baud": "fast"}, {"baud": True}, {"spi_hz": 1}):
            medium.apply_config({"baud": 19200})
            medium.apply_config(none_asked)
            assert medium.caps()["meta"]["baud"] == 9600, none_asked
    finally:
        medium.close()
        os.close(master)
        os.close(slave)


SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


@needs_pty
def test_a_plain_probe_leaves_a_live_relay_at_its_rate(capsys):
    """The P4 review repro (baud2): a relay at 9600, a plain `probe info`, still 9600."""
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", os.ttyname(slave), "--baud", "9600",
                             "--idle-timeout", "0"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": SRC})

    def rate(config=None):
        """The relay's rate as a connection sees it (a HELLO asking `config`, none by default)."""
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            s.sendall(wire.encode(wire.hello(config or {})))
            return wire.decode(s.makefile("rb"))["capabilities"]["meta"]["baud"]
        finally:
            s.close()

    def probe(*argv):
        os.environ["ESP_PROBE"] = f"tcp://127.0.0.1:{port}"
        try:
            assert cli.main(list(argv) + ["info"]) == 0
        finally:
            os.environ.pop("ESP_PROBE", None)
        capsys.readouterr()

    try:
        port = int(proc.stdout.readline().split()[-1])
        assert rate() == 9600
        probe()
        assert rate() == 9600, "a plain probe info changed the rate of a live relay"
        assert rate({"baud": 19200}) == 19200               # an asked rate is applied
        probe("--baud", "19200")
        assert rate() == 9600, "the next plain client inherited the previous client's rate"
        probe()
        assert rate() == 9600
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        os.close(master)
        os.close(slave)


@needs_pty
def test_the_local_serial_backend_always_sends_its_effective_rate(probe_runtime):
    """P4 counter-review (sticky): on the local serial backend the daemon is spawned by whichever
    command ran first, with that command's `--baud` as its operator rate. A later command without
    `--baud` sent none, so it ran at the rate of the command that started the daemon: 9600 after a
    `--baud 9600`, 115200 after a plain one. The local backend now always sends its effective rate
    (`--baud`, else 115200); only the remote `virtual` backend leaves the rate to the relay."""
    master, slave = pty.openpty()
    path = os.ttyname(slave)
    try:
        for asked, line in ((9600, 9600), (None, 115200), (57600, 57600), (None, 115200)):
            b = SerialBackend(path, baud=asked)
            b.open()
            try:
                assert b.capabilities().meta["baud"] == line, f"--baud {asked}"
                assert b._hello_config()["baud"] == line
            finally:
                b.close()
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.usefixtures("linux_host")
def test_only_the_remote_backend_omits_the_rate():
    assert "baud" not in VirtualBackend("tcp://h:1")._hello_config()
    assert SerialBackend("/dev/null")._hello_config() == {"baud": 115200}
    assert SerialBackend("/dev/null", baud=9600)._hello_config() == {"baud": 9600}
