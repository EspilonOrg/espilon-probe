"""`probe shell` against labs: what can be pasted, what a line runs, and what happens when the lab
stops, starts again or leaves its port to another one. Each lab is a mock wire server."""

import errno
import os
import socket
import sys
import struct
import threading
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
    "export ESP_PROBE=tcp://espilon.net:40001  # my lab",
    "export ESP_PROBE=tcp://espilon.net:40001;",
    "  tcp://espilon.net:40001  ",
    "espilon.net:40001",
])
def test_every_form_a_lab_page_gives_is_an_address(line):
    assert shell.pasted_address(line) == "tcp://espilon.net:40001"


@pytest.mark.parametrize("line", ["read 0x0003", "send a:b", "scan", "host:port", "tcp://a b:1",
                                  "export OTHER=tcp://a:1", "export ESP_PROBE=tcp://a:1; probe info", "/dev/ttyUSB0", ""])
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


@pytest.mark.parametrize("other", [
    UART, {**BLE, "meta": {"device": "ANOTHER"}}, {**BLE, "meta": {"device": "LOCK", "hint": "x"}},
    {**BLE, "channels": [37]}, {**BLE, "verbs": ["scan", "gatt", "sniff"]}])
def test_another_lab_on_the_same_port_receives_nothing(other, capsys):
    srv, port = _ble()
    sh = _connected(port, capsys)
    _stop(srv)
    seen = []
    srv, port2 = _ble(seen, caps=other)
    sh.address = sh.wanted = f"tcp://127.0.0.1:{port2}"      # the port the first lab had
    try:
        sh.handle("write 2 01")
        err = capsys.readouterr().err
        assert "another lab answers" in err and "was not sent" in err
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
        for bad in ("baud 0", "baud 99999999999999999999", "baud x", "baud 1 2", "baud -5"):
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


class _Raw:
    """A server that answers every connection with `reply`, then closes it."""

    def __init__(self, reply=b"", hold=False):
        self.reply, self.hold, self.held = reply, hold, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            if self.hold:
                self.held.append(c)
                continue
            try:
                c.recv(4096)
                c.sendall(self.reply)
                c.shutdown(socket.SHUT_WR)
                c.recv(4096)
            except OSError:
                pass
            c.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()
        for c in self.held:
            c.close()


def _frame(body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + body


@pytest.mark.parametrize("reply", [
    b"HTTP/1.1 400 Bad Request\r\n\r\n", _frame(b""), _frame(b"\xff\xfe"), _frame(b"{}")[:5],
    _frame(b"[1]"), _frame(b"[" * 990 + b"]" * 990), _frame(b'{"t":"welcome","capabilities":3}'),
    b""])
def test_no_answer_to_connect_costs_the_prompt(reply, capsys):
    with _Raw(reply) as srv:
        lines = iter([f"127.0.0.1:{srv.port}", "help", "exit"])
        assert shell.Shell({}, read_line=lambda prompt: next(lines)).loop() == 0
    got = capsys.readouterr()
    assert "cannot connect to" in got.err and "internal error" not in got.err
    assert "this prompt:" in got.out


def test_a_line_that_is_not_utf8_keeps_the_prompt(capsys):
    def bad():
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "bad")
    steps = iter([bad, lambda: "exit"])
    assert shell.Shell({}, read_line=lambda prompt: next(steps)()).loop() == 0
    assert "not UTF-8" in capsys.readouterr().err


def test_a_failure_that_is_not_the_lab_does_not_call_it_lost(capsys, monkeypatch):
    srv, port = _ble(caps={**BLE, "verbs": ["scan", "gatt", "inject"]})
    try:
        sh = _connected(port, capsys)
        sh.handle("inject --read /nonexistent")
        assert "cannot read frame file" in capsys.readouterr().err and not sh.lost
    finally:
        _stop(srv)
    monkeypatch.setenv("ESP_PROBE_TXN_TIMEOUT", "1")
    with _Raw(_frame(b'{"t":"error","msg":"3 baud not supported"}')) as srv:
        sh.address = f"tcp://127.0.0.1:{srv.port}"
        sh.handle("read 3")
        err = capsys.readouterr().err
        assert "3 baud not supported" in err and "does not answer" not in err and not sh.lost


def test_a_busy_lab_is_not_lost(capsys, monkeypatch):
    from espilon_probe.backends import virtual
    monkeypatch.setattr(virtual, "_handshake_timeout", lambda: 0.2)
    srv, port = _ble()
    sh = _connected(port, capsys)
    _stop(srv)
    with _Raw(hold=True) as srv:
        sh.address = f"tcp://127.0.0.1:{srv.port}"
        sh.handle("read 3")
        assert "may be busy" in capsys.readouterr().err and not sh.lost


def test_a_lab_that_stops_during_a_command_is_lost(capsys):
    srv, port = _ble()
    sh = _connected(port, capsys)

    def die(args, b):
        _stop(srv)
        raise RuntimeError("connection closed by target")
    real, cli._dispatch = cli._dispatch, die
    try:
        sh.handle("read 3")
    finally:
        cli._dispatch = real
    assert sh.lost and "Start it again" in capsys.readouterr().err


def test_the_stored_rate_and_backend_are_not_the_labs(capsys):
    captured = {}
    srv, port = serve_mock(UART, lambda msg: None, captured=captured)
    try:
        sh = shell.Shell({"baud": 57600, "backend": "serial", "target": "/dev/ttyUSB0"})
        sh.handle(f"127.0.0.1:{port}")
        sh.handle("info")
        assert captured["hello"].get("config", {}) == {}
        sh.handle("baud 9600")
        capsys.readouterr()
        sh.handle("cli")                      # `info` ran before the rate was set
        assert capsys.readouterr().out == \
            f"probe --backend virtual --target tcp://127.0.0.1:{port} info\n"
    finally:
        _stop(srv)


def test_debug_shows_the_traceback_and_keeps_the_prompt(capsys, monkeypatch):
    monkeypatch.setenv("PROBE_DEBUG", "1")
    srv, port = _ble()
    try:
        sh = _connected(port, capsys)
        assert sh.handle("read zz") is True
        assert "Traceback" in capsys.readouterr().err
    finally:
        _stop(srv)


def test_only_what_the_lab_offers_is_listed(capsys):
    srv, port = _ble(caps={**BLE, "verbs": ["scan"]})
    try:
        sh = _connected(port, capsys)
        assert "read" not in sh.words() and "scan" in sh.words()
    finally:
        _stop(srv)


def test_connect_alone_tries_the_last_address_again(capsys):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    sh = shell.Shell({})
    sh.handle(f"127.0.0.1:{port}")
    capsys.readouterr()
    sh.handle("connect")
    assert f"cannot connect to tcp://127.0.0.1:{port}" in capsys.readouterr().err


def _named_lab(asked):
    table = [{"handle": 0x11, "uuid": "e5920000-1b2c-4a9d-8f3e-b1e5c0de1a7c", "props": "read"},
             {"handle": 0x13, "uuid": "fff2", "props": "write"}]

    def respond(msg):
        asked.append(msg)
        if msg.get("verb") == "gatt.enum":
            return {"t": wire.OP_RESULT, "result": {"characteristics": table}}
        return {"t": wire.OP_RESULT, "result": {"value": b"locked".hex(), "ok": True}}
    return serve_mock(BLE, respond)


def test_a_name_stands_for_a_handle_or_a_uuid(capsys):
    asked = []
    srv, port = _named_lab(asked)
    try:
        sh = _connected(port, capsys)
        for line in ("name 0x11 secret", "name lock FFF2", "name"):
            sh.handle(line)
        out = capsys.readouterr().out
        assert "secret is 0x11" in out and "lock is FFF2" in out
        sh.handle("read secret")
        sh.handle("gatt read secret")
        assert [m["args"]["handle"] for m in asked if m["verb"] == "gatt.read"] == [0x11, 0x11]
        capsys.readouterr()
        sh.handle("cli")
        assert capsys.readouterr().out.endswith("gatt read 0x11\n")
        sh.handle("ls")
        got = capsys.readouterr().out.splitlines()
        assert got[0].endswith("read  [secret]") and got[1].endswith("write  [lock]")
        assert sh.completions("read ", "s") == ["secret"]
        assert sh.completions("name -d ", "") == ["lock", "secret"]
        assert sh.completions("write secret ", "") == []
        sh.handle("name -d secret")
        sh.handle("read secret")
        assert "no characteristic with handle/uuid secret" in capsys.readouterr().err
    finally:
        _stop(srv)


def test_the_data_of_a_write_is_never_a_name(capsys):
    asked = []
    srv, port = _named_lab(asked)
    try:
        sh = _connected(port, capsys)
        sh.handle("name 0x13 lock")
        sh.handle("write lock lock")
        assert asked[-1]["args"]["handle"] == 0x13 and asked[-1]["args"]["value"] == "lock"
        assert sh._with_names(["gatt", "write", "lock", "lock"]) == ["gatt", "write", "0x13", "lock"]
    finally:
        _stop(srv)


@pytest.mark.parametrize("line", ["name 0x11 beef", "name 0x11 -x", "name 0x11 a.b", "name zz yy",
                                  "name 0x11", "name 0x11 a b", "name -1 low", "name -d nothing",
                                  "name 0x11 " + "a" * 40])
def test_a_bad_name_is_refused(line, capsys):
    srv, port = _named_lab([])
    try:
        sh = _connected(port, capsys)
        assert sh.handle(line) and not sh.names()
        assert capsys.readouterr().err.startswith("probe: ")
    finally:
        _stop(srv)


def test_names_come_back_with_the_lab_and_do_not_follow_to_another(capsys):
    srv, port = _named_lab([])
    other, port2 = _ble(caps={**BLE, "meta": {"device": "OTHER"}})
    try:
        sh = _connected(port, capsys)
        sh.handle("name 0x11 secret")
        sh.handle(f"127.0.0.1:{port2}")
        assert sh.names() == {}
        sh.handle("disconnect")
        sh.handle("name")
        assert "name gives a name" in capsys.readouterr().err
        sh.handle(f"127.0.0.1:{port}")
        assert sh.names() == {"secret": "0x11"}
    finally:
        _stop(srv)
        _stop(other)


def test_a_can_id_has_a_name_and_a_uart_lab_has_none(capsys):
    asked = []

    def respond(msg):
        asked.append(msg)
        return {"t": wire.ACK}
    srv, port = serve_mock({"protocol": "can", "shape": "packet",
                            "verbs": ["scan", "sniff", "inject"]}, respond)
    uart, port2 = serve_mock(UART, lambda msg: None)
    try:
        sh = _connected(port, capsys)
        sh.handle("name 0x7E0 ecu")
        sh.handle("send ecu 0201")
        sh.handle("cli")
        got = capsys.readouterr()
        assert "can send 0x7E0 0201" in got.out and not got.err
        sh.handle(f"127.0.0.1:{port2}")
        assert "name" not in sh.words()
    finally:
        _stop(srv)
        _stop(uart)


@pytest.mark.parametrize("line, kept", [
    ("read 0x3 # the token", "read 0x3"), ("read 0x3  #", "read 0x3"),
    ("send color #ff0000", "send color #ff0000"), ("send a#b", "send a#b"),
    ("send 'a # b'", "send 'a # b'"), ('send "a # b" # c', 'send "a # b"')])
def test_a_trailing_comment_is_dropped_and_data_is_not(line, kept):
    assert shell.without_comment(line) == kept


def test_the_line_cli_prints_works_in_the_prompt(capsys):
    asked = []
    srv, port = _named_lab(asked)
    try:
        sh = _connected(port, capsys)
        sh.handle(f"probe --backend virtual --target tcp://127.0.0.1:{port} gatt read 0x11")
        assert asked[-1]["args"]["handle"] == 0x11 and "locked" in capsys.readouterr().out
        asked.clear()
        for line in ("--target tcp://127.0.0.1:1 gatt read 0x11", "--backend serial read 0x11",
                     "--target", "--baud x read 0x11"):
            sh.handle(line)
            assert not asked and capsys.readouterr().err.startswith("probe: --")
    finally:
        _stop(srv)


def test_a_wrong_line_says_what_is_wrong(capsys):
    srv, port = _named_lab([])
    try:
        sh = _connected(port, capsys)
        sh.handle("write 0x13 a5 5a")
        err = capsys.readouterr().err
        assert "usage: probe gatt write" in err and "wizard" not in err and "5a" in err
        sh.handle("ls | grep e592")
        assert "no pipe" in capsys.readouterr().err
        sh.handle("raed 0x13")
        assert "did you mean read?" in capsys.readouterr().err
        sh.handle("strings cap.pcap")
        assert "ordinary terminal" in capsys.readouterr().err
        sh.handle("help read")
        assert "--target" not in capsys.readouterr().out
    finally:
        _stop(srv)


def test_tab_knows_the_handles_ls_showed(capsys):
    srv, port = _named_lab([])
    try:
        sh = _connected(port, capsys)
        assert sh.completions("read ", "0x") == []
        sh.handle("ls")
        assert sh.completions("read ", "0x") == ["0x0011", "0x0013"]
        assert sh.completions("name ", "0x0013") == ["0x0013"]
    finally:
        _stop(srv)


def test_an_empty_value_is_said(capsys):
    srv, port = serve_mock(BLE, lambda m: {"t": wire.OP_RESULT, "result": {"value": ""}})
    try:
        sh = _connected(port, capsys)
        sh.handle("read 0x99")
        assert "0x0099 answered with an empty or blank value" in capsys.readouterr().err
    finally:
        _stop(srv)


def test_a_uart_lab_says_its_rate_and_keeps_it_across_disconnect(capsys):
    srv, port = serve_mock(UART, lambda msg: None)
    try:
        sh = shell.Shell({})
        sh.handle(f"127.0.0.1:{port}")
        assert "not set" in capsys.readouterr().out
        sh.handle("baud")
        assert "38400" in capsys.readouterr().out
        sh.handle("baud 38400")
        sh.handle("disconnect")
        sh.handle(f"127.0.0.1:{port}")
        assert sh.baud == 38400 and "38400 baud, as before" in capsys.readouterr().out
        sh.handle("AT+INFO")
        assert "put send in front" in capsys.readouterr().err
    finally:
        _stop(srv)


def test_a_rate_on_the_line_is_for_that_line(capsys):
    captured = {}
    srv, port = serve_mock(UART, lambda msg: None, captured=captured)
    try:
        sh = _connected(port, capsys)
        sh.handle("probe --baud 38400 info")
        assert captured["hello"]["config"]["baud"] == 38400 and sh.baud is None
        capsys.readouterr()
        sh.handle("cli")
        assert "--baud 38400 info" in capsys.readouterr().out
    finally:
        _stop(srv)


def test_a_pipe_is_not_sent_to_the_device_unless_quoted(capsys):
    srv, port = serve_mock(UART, lambda msg: None)
    try:
        sh = _connected(port, capsys)
        assert sh.expand(["send", "a | b"]) == ["uart", "send", "a | b"]
        sh.handle("send AT | tee x")
        assert "no pipe" in capsys.readouterr().err and sh.last is None
    finally:
        _stop(srv)


def test_a_name_never_shows_on_a_row_it_does_not_reach(capsys):
    table = [{"handle": 0x11, "uuid": "1234", "props": "read"}]
    srv, port = serve_mock(BLE, lambda m: {"t": wire.OP_RESULT,
                                          "result": {"characteristics": table}})
    try:
        sh = _connected(port, capsys)
        sh.handle("name 1234 secret")
        assert "reads as the handle 0x04d2" in capsys.readouterr().err and not sh.names()
        sh.handle("name 0x4d2 other")
        sh.handle("ls")
        assert "[other]" not in capsys.readouterr().out.splitlines()[-1]
    finally:
        _stop(srv)


def test_connect_alone_goes_to_the_last_address_pasted(capsys):
    srv, port = _ble()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        gone = free.getsockname()[1]
    try:
        sh = _connected(port, capsys)
        sh.handle(f"127.0.0.1:{gone}")
        capsys.readouterr()
        sh.handle("connect")
        assert f"cannot connect to tcp://127.0.0.1:{gone}" in capsys.readouterr().err
    finally:
        _stop(srv)


@pytest.mark.parametrize("line, text", [
    ('send AT+CWJAP="ssid","pw"', 'AT+CWJAP="ssid","pw"'), ("send led  on", "led  on"),
    ("send a\\nb", "a\\nb"), ("send it's", "it's"), ('send "a # b"  # note', "a # b"),
    ("send color #ff0000", "color #ff0000"), ("write C:\\x", "C:\\x"), ("send led on", "led on")])
def test_a_uart_text_goes_out_as_typed(line, text, capsys, monkeypatch):
    srv, port = serve_mock(UART, lambda msg: None)
    try:
        sh = _connected(port, capsys)
        ran = []
        monkeypatch.setattr(sh, "execute", lambda words, rate=None: ran.append(words))
        sh.handle(line)
        assert ran == [["uart", line.split()[0], text]]
        assert "sending" not in capsys.readouterr().err
    finally:
        _stop(srv)


def test_a_uart_text_that_is_changed_or_cut_is_said(capsys, monkeypatch):
    srv, port = serve_mock(UART, lambda msg: None)
    try:
        sh = _connected(port, capsys)
        ran = []
        monkeypatch.setattr(sh, "execute", lambda words, rate=None: ran.append(words))
        sh.handle("send echo hi # tag")
        assert "not sent" in capsys.readouterr().err and not ran
        sh.handle('uart send AT+X="a"')
        assert "sending: AT+X=a" in capsys.readouterr().err and ran
        monkeypatch.undo()
        sh.handle("--baud 9600")
        assert "To keep it: baud 9600" in capsys.readouterr().err
    finally:
        _stop(srv)


def test_an_error_from_the_lab_does_not_open_a_second_connection(capsys):
    srv, port = serve_mock(BLE, lambda m: {"t": wire.ERROR, "msg": "att busy"})
    try:
        sh = _connected(port, capsys)
        sh._answers = lambda: pytest.fail("asked again")
        sh.handle("read 3")
        assert "att busy" in capsys.readouterr().err and not sh.lost
    finally:
        _stop(srv)
