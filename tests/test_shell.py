"""`probe shell` against labs: what can be pasted, what a line runs, and what happens when the lab
stops, starts again or leaves its port to another one. Each lab is a mock wire server."""

import errno
import os
import socket
import sys
import time

import pytest

from espilon_probe import cli, shell
from espilon_probe.core import wire

from _mock_bridge import serve_mock, serve_stream_mock

BLE = {"protocol": "ble", "shape": "transaction", "verbs": ["scan", "gatt"],
       "meta": {"device": "LOCK"}}
UART = {"protocol": "uart", "shape": "stream", "verbs": ["scan", "uart"]}


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in ("ESP_PROBE", "ESP_PROBE_TARGET", "ESP_PROBE_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(shell, "START_WAIT", 0.0)


def _ble(seen=None, caps=BLE):
    def respond(msg):
        if seen is not None:
            seen.append(msg)
        if msg.get("verb") == "gatt.read":
            return {"t": wire.OP_RESULT, "result": {"value": b"locked".hex()}}
        return {"t": wire.OP_RESULT, "result": {"ok": True}}
    return serve_mock(caps, respond)


def _stop(srv):
    srv.shutdown()
    srv.server_close()


def _connected(port, capsys):
    sh = shell.Shell({})
    sh.handle(f"export ESP_PROBE=tcp://127.0.0.1:{port}")
    assert sh.seen is not None
    capsys.readouterr()
    return sh


@pytest.mark.parametrize("line", [
    "export ESP_PROBE=tcp://espilon.net:40001",
    'export ESP_PROBE="tcp://espilon.net:40001"',
    '$env:ESP_PROBE="tcp://espilon.net:40001"',
    "ESP_PROBE=tcp://espilon.net:40001",
    "  tcp://espilon.net:40001  ",
    "espilon.net:40001",
])
def test_every_form_a_lab_page_gives_is_an_address(line):
    assert shell.pasted_address(line) == "tcp://espilon.net:40001"


@pytest.mark.parametrize("line", ["read 0x0003", "send a:b", "scan", "host:port", "tcp://a b:1",
                                  "export OTHER=tcp://a:1", "/dev/ttyUSB0", ""])
def test_a_command_is_not_taken_for_an_address(line):
    assert shell.pasted_address(line) is None


def test_a_short_command_is_the_long_one(capsys):
    seen = []
    srv, port = _ble(seen)
    try:
        sh = _connected(port, capsys)
        for line in ("read 0x0003", "gatt read 0x0003", "probe gatt read 0x0003",
                     "$ probe gatt read 0x0003"):
            sh.handle(line)
            assert capsys.readouterr().out == "locked\n"
        assert len(seen) == 4 and all(m == seen[0] for m in seen)
        sh.handle("cli")
        assert capsys.readouterr().out == \
            f"probe --target tcp://127.0.0.1:{port} gatt read 0x0003\n"
    finally:
        _stop(srv)


def test_no_connection_is_held_between_two_lines(capsys):
    srv, port = _ble()
    live = []
    finish = srv.finish_request

    def counted(request, address):
        live.append(1)
        try:
            finish(request, address)
        finally:
            live.pop()
    srv.finish_request = counted
    try:
        sh = _connected(port, capsys)
        sh.handle("read 3")
        deadline = time.monotonic() + 5
        while live and time.monotonic() < deadline:
            time.sleep(0.01)
        assert live == []
    finally:
        _stop(srv)


def test_an_error_leaves_the_prompt_usable(capsys):
    srv, port = _ble()
    try:
        sh = _connected(port, capsys)
        for line in ("read", "read zz", "send x", "read 'a", "--target x info", "use hci",
                     "can send 1 00", "read --help", "\udce9 1", "read \udce9"):
            assert sh.handle(line) is True
            assert not sh.lost, line
        assert "Traceback" not in capsys.readouterr().err
        sh.handle("read 3")
        assert capsys.readouterr().out == "locked\n"
    finally:
        _stop(srv)


def test_a_lab_that_stopped_is_said_and_connect_finds_it_again(capsys):
    srv, port = _ble()
    sh = _connected(port, capsys)
    _stop(srv)
    sh.handle("read 3")
    assert "Start it again on its page" in capsys.readouterr().err
    assert sh.prompt() == f"probe(127.0.0.1:{port}, lost)> "
    srv, new = _ble()
    try:
        sh.handle(f"tcp://127.0.0.1:{new}")
        assert sh.prompt() == f"probe(127.0.0.1:{new})> "
    finally:
        _stop(srv)


@pytest.mark.parametrize("other", [UART, {**BLE, "meta": {"device": "ANOTHER"}}])
def test_another_lab_on_the_same_port_receives_nothing(other, capsys):
    srv, port = _ble()
    sh = _connected(port, capsys)
    _stop(srv)
    seen = []
    srv, port2 = _ble(seen, caps=other)
    sh.address = f"tcp://127.0.0.1:{port2}"      # the port the first lab had
    try:
        sh.handle("write 2 01")
        err = capsys.readouterr().err
        assert "another target answers" in err and "Nothing was sent" in err
        assert seen == [] and sh.lost
        sh.handle("connect")
        assert not sh.lost
    finally:
        _stop(srv)


def test_connect_waits_for_a_lab_that_is_starting(monkeypatch, capsys):
    monkeypatch.setattr(shell, "START_WAIT", 10.0)
    monkeypatch.setattr(shell, "_RETRY_EVERY", 0.02)
    from espilon_probe.backends.virtual import VirtualBackend
    srv, port = _ble()
    real, tries = VirtualBackend.open, []

    def late(self):
        tries.append(1)
        if len(tries) < 4:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
        real(self)
    monkeypatch.setattr(VirtualBackend, "open", late)
    try:
        assert shell.Shell({}).connect(f"127.0.0.1:{port}")
        out = capsys.readouterr().out
        assert out.count("waiting for the lab to start") == 1 and "connected to" in out
    finally:
        _stop(srv)


def test_a_failed_connect_keeps_the_lab_already_there(capsys):
    srv, port = _ble()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        closed = free.getsockname()[1]
        try:
            sh = _connected(port, capsys)
            sh.handle(f"127.0.0.1:{closed}")
            assert "cannot connect" in capsys.readouterr().err
            assert not sh.lost
            sh.handle("read 3")
            assert capsys.readouterr().out == "locked\n"
        finally:
            _stop(srv)


def test_uart_sends_the_whole_line_and_the_rate_asked_for(capsys, monkeypatch):
    sent, rates = [], []
    real = cli._dispatch

    def spy(args, b):
        if args.verb == "uart":
            sent.append(args.text)
            rates.append(b._hello_config())
            return 0
        return real(args, b)
    monkeypatch.setattr(cli, "_dispatch", spy)
    srv, port, _ = serve_stream_mock(UART)
    try:
        sh = _connected(port, capsys)
        sh.handle("send led on")
        sh.handle('send "a  b"')
        sh.handle("baud 9600")
        sh.handle("send help")
        assert sent == ["led on", "a  b", "help"]
        assert rates == [{}, {}, {"baud": 9600}]
        sh.handle("cli")
        assert "--baud 9600 uart send help" in capsys.readouterr().out
        for bad in ("baud 0", "baud x", "baud 1 2", "baud -5"):
            sh.handle(bad)
        assert sh.baud == 9600
    finally:
        _stop(srv)


def test_baud_is_for_uart_labs(capsys):
    srv, port = _ble()
    try:
        sh = _connected(port, capsys)
        assert "baud" not in sh.words()
        sh.handle("baud 9600")
        assert sh.baud is None and "UART lab" in capsys.readouterr().err
    finally:
        _stop(srv)


def test_a_hostile_lab_cannot_write_to_the_terminal(capsys):
    srv, port = _ble(caps={"protocol": "ble\x1b[2J", "shape": "x", "verbs": ["scan", 3],
                           "meta": {"device": "\x1b]0;t\x07\n"}})
    try:
        sh = shell.Shell({})
        sh.handle(f"127.0.0.1:{port}")
        sh.handle("nope")
        sh.handle("help")
        got = capsys.readouterr()
        assert "\x1b" not in got.out + got.err and "\x07" not in got.out
    finally:
        _stop(srv)


def test_the_loop_survives_ctrl_c_and_leaves_on_ctrl_d(capsys):
    lines = iter([KeyboardInterrupt, "help", EOFError])

    def read_line(prompt):
        item = next(lines)
        if isinstance(item, type):
            raise item
        return item
    assert shell.Shell({}, read_line=read_line).loop() == 0
    assert "this prompt:" in capsys.readouterr().out


def test_shell_needs_a_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", open(os.devnull))
    with pytest.raises(SystemExit, match="interactive terminal"):
        cli.main(["shell"])


def test_a_windows_path_keeps_its_backslashes(monkeypatch):
    monkeypatch.setattr(shell.os, "name", "nt")
    assert shell.split(r'dump -w C:\tmp\a.pcap "x y"') == ["dump", "-w", r"C:\tmp\a.pcap", "x y"]
