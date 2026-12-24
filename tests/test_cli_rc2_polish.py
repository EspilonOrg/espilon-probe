"""The client polish of 1.0.0rc2: what a player sees when a UART answer does not come, a lab port
that refuses, a device prompt with no newline, a failed --expect, a verb a protocol lacks, an
argument that is not UTF-8, and a console refused for want of a terminal.

Each test was seen red against 1.0.0rc1's client before its fix.
"""

import os
import subprocess
import sys
import time

import pytest

from espilon_probe import cli
from espilon_probe.core import wire

from _host import needs_pty
from _mock_bridge import serve_mock, serve_stream_mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
UART_CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream",
             "meta": {}}
# Since 1.1.2 the line says first what happened, then what to try, and the other console last: it
# was named first and was never the cause testers met.
NO_REPLY = ("probe: the device sent no reply within 1.0s (try -t 3; else a probe uart console "
            "open elsewhere takes its replies)")


@pytest.fixture
def uart_target(monkeypatch):
    """A UART target on loopback: `echo` True answers each line with itself, False is silent."""
    servers = []

    def start(echo=True, fifo=b""):
        srv, port, state = serve_stream_mock(UART_CAPS, {"fifo": bytearray(fifo), "writes": [],
                                                         "echo": echo})
        servers.append(srv)
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        return state
    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


# --- nothing came back: one line on stderr, exit 0 unchanged ---------------------------------------

def test_uart_send_with_no_reply_says_so_on_stderr(uart_target, capsys):
    uart_target(echo=False)
    assert cli.main(["uart", "send", "help"]) == 0
    out, err = capsys.readouterr()
    assert out == "" and err.strip() == NO_REPLY


def test_uart_send_with_a_reply_says_nothing_more(uart_target, capsys):
    uart_target(echo=True)
    assert cli.main(["uart", "send", "help"]) == 0
    out, err = capsys.readouterr()
    assert out == "help\r" and err == ""


def test_uart_send_no_read_expects_no_reply(uart_target, capsys):
    uart_target(echo=False)
    assert cli.main(["uart", "send", "reset", "--no-read"]) == 0
    assert capsys.readouterr().err == ""


def test_uart_read_with_nothing_says_so_and_names_the_wait(uart_target, capsys):
    uart_target()
    assert cli.main(["uart", "read", "-t", "0.5"]) == 0
    out, err = capsys.readouterr()
    assert out == "" and err.strip() == (
        "probe: the device sent nothing within 0.5s (try -t 3, or send it something: probe uart "
        "send help; else a probe uart console open elsewhere takes its output)")


def test_a_longer_wait_suggests_a_longer_one(uart_target, capsys):
    uart_target(echo=False)
    assert cli.main(["uart", "send", "x", "-t", "4"]) == 0
    assert "sent no reply within 4.0s (try -t 8;" in capsys.readouterr().err


# --- --expect -------------------------------------------------------------------------------------

def test_expect_failure_shows_the_pattern_as_typed(uart_target):
    uart_target(echo=True)
    with pytest.raises(SystemExit) as ei:
        cli.main(["uart", "send", "ver", "--expect", r"v\d+\.\d+"])
    assert str(ei.value) == r"probe: expected pattern 'v\d+\.\d+' not found in the response"


# --- a verb the protocol lacks is named as typed ---------------------------------------------------

@pytest.mark.parametrize("argv,verb", [(["can", "dump", "-w", "x.pcap", "-c", "1"], "can dump"),
                                       (["can", "send", "0x7df", "0201"], "can send")])
def test_a_can_verb_on_a_uart_target_names_the_can_verb(uart_target, tmp_path, monkeypatch, argv,
                                                        verb):
    uart_target()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    msg = str(ei.value)
    assert f"'{verb}' is not supported on protocol 'uart'" in msg, msg
    assert "sniff" not in msg and "inject" not in msg, msg


# --- a refused connection to a lab says what to check -----------------------------------------------

LAB_HINT = "(is the lab started, and is the port the one its panel shows?)"


def test_connection_refused_on_a_lab_host_says_what_to_check(monkeypatch):
    from espilon_probe.backends import virtual

    def refused(address, timeout=None):
        assert address == ("lab.example.net", 41000)
        raise ConnectionRefusedError(111, "Connection refused")
    monkeypatch.setattr(virtual.socket, "create_connection", refused)
    monkeypatch.setenv("ESP_PROBE", "tcp://lab.example.net:41000")
    with pytest.raises(SystemExit) as ei:
        cli.main(["info"])
    msg = str(ei.value)
    assert msg == f"probe: cannot connect: [Errno 111] Connection refused {LAB_HINT}", msg


def test_connection_refused_on_this_machine_has_no_lab_hint(monkeypatch):
    """A target on 127.0.0.1 is one the user started (an example target, a probe-bridge)."""
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                     # nothing listens there now
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    with pytest.raises(SystemExit) as ei:
        cli.main(["info"])
    msg = str(ei.value)
    assert msg.startswith("probe: cannot connect: ") and "refused" in msg.lower(), msg
    assert LAB_HINT not in msg, msg


@pytest.mark.parametrize("target,remote", [
    ("tcp://espilon.net:41000", True), ("tcp://203.0.113.7:41000", True),
    ("tcp://127.0.0.1:41000", False), ("tcp://127.1.2.3:41000", False),
    ("tcp://localhost:41000", False), ("tcp://LOCALHOST:41000", False),
    ("tcp://[::1]:41000", False), ("tcp://::1:41000", False)])
def test_the_lab_hint_is_for_hosts_that_are_not_this_machine(target, remote):
    from espilon_probe.backends.virtual import VirtualBackend
    assert cli._remote_tcp_target(VirtualBackend(target)) is remote


def test_a_local_hardware_backend_never_gets_the_lab_hint(monkeypatch):
    from espilon_probe.backends.serial import SerialBackend
    b = SerialBackend("COM3" if os.name == "nt" else "/dev/ttyUSB0")
    b.target = "tcp://203.0.113.7:41000"          # even with a non-local address, not a lab
    assert cli._remote_tcp_target(b) is False


# --- an argument that is not UTF-8 -----------------------------------------------------------------

@pytest.mark.parametrize("argv", [["uart", "send", "\udcff"], ["uart", "write", "a\udce9b"],
                                  ["--target", "tcp://\udcff:1", "info"],
                                  ["use", "--target", "/dev/\udcff"]])
def test_an_argument_that_is_not_utf8_is_one_clean_line(argv, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    err = capsys.readouterr().err.strip()
    assert err.startswith("probe: an argument is not UTF-8 text: "), err
    assert "\\xff" in err or "\\xe9" in err, err
    assert "codec" not in err and "surrogate" not in err and "\n" not in err, err
    assert not list(tmp_path.rglob("*.json"))     # nothing was stored


@pytest.mark.parametrize("argv", [["sniff", "-w", "cap\udcff.pcap", "-c", "1"],
                                  ["replay", "-r", "cap\udcff.pcap"],
                                  ["inject", "-r", "frame\udcff.bin"],
                                  ["can", "dump", "-w", "cap\udcff.pcap"],
                                  ["spi", "dump", "--len", "16", "-w", "img\udcff.bin"],
                                  ["i2c", "dump", "--addr", "0x50", "-w", "a.bin",
                                   "--pcap", "t\udcff.pcap"]])
def test_a_file_name_keeps_its_bytes(argv):
    """A file name is the exception: a POSIX path may be any bytes, and Python opens it as given."""
    parser = cli.build_parser()
    cli._refuse_non_utf8(parser.parse_args(argv), parser)       # no error


@pytest.mark.parametrize("argv", [["spi", "reg", "status", "--write", "\udcff"],
                                  ["i2c", "reg", "config", "--write", "\udcff"]])
def test_a_hex_value_named_write_is_not_a_file_name(argv):
    """`--write` is a file under sniff and the dump verbs, a hex value under `spi reg` and `i2c
    reg`: the exemption follows the option, not its dest."""
    parser = cli.build_parser()
    with pytest.raises(cli.UsageError, match="an argument is not UTF-8 text"):
        cli._refuse_non_utf8(parser.parse_args(argv), parser)


@pytest.mark.parametrize("value", ["9e307", "1e10", "604801", "inf", "nan", "-1"])
def test_a_uart_wait_out_of_range_is_one_usage_line(uart_target, capsys, value):
    uart_target()
    with pytest.raises(SystemExit) as ei:
        cli.main(["uart", "read", "-t", value])
    assert ei.value.code == 2
    err = capsys.readouterr().err.strip()
    assert err.startswith("probe: -t/--timeout must be a number of seconds from 0 to 604800"), err


def test_the_longest_uart_wait_is_accepted():
    assert cli._require_timeout(604800.0, "-t") == 604800.0


@needs_pty
def test_python_dash_m_exits_with_the_status_main_returns(tmp_path):
    """`python -m espilon_probe.cli` dropped main()'s return value: a console the target closed
    (status 1) exited 0."""
    import socketserver
    import threading
    from espilon_probe.core import wire

    class Closer(socketserver.StreamRequestHandler):
        def handle(self):
            if not wire.decode(self.rfile):
                return
            wire.send(self.wfile, wire.welcome(UART_CAPS))
            if wire.decode(self.rfile):
                wire.send(self.wfile, wire.stream_ready())      # then close: a remote close

    srv = socketserver.TCPServer(("127.0.0.1", 0), Closer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        out = _console_on_a_terminal(srv.server_address[1])
    finally:
        srv.shutdown()
        srv.server_close()
    assert out == 1


def _console_on_a_terminal(port):
    import pty
    env = {**os.environ, "PYTHONPATH": SRC}
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.cli", "--target",
                             f"tcp://127.0.0.1:{port}", "uart", "console"], stdin=slave,
                            stdout=slave, stderr=slave, env=env)
    os.close(slave)
    try:
        while True:
            try:
                if not os.read(master, 4096):
                    break
            except OSError:
                break
        return proc.wait(timeout=20)
    finally:
        os.close(master)


# --- the end of a device prompt on a terminal ---------------------------------------------------

@needs_pty
@pytest.mark.parametrize("verb", [["uart", "send", "x"], ["uart", "read", "-t", "1"]])
def test_a_prompt_without_newline_gets_one_on_a_terminal_only(uart_target, verb):
    """`boot> ` with no newline glued the shell prompt to it. On a terminal a newline is added; in
    a file or a pipe the device's bytes stay exactly as they came."""
    import pty
    uart_target(echo=False, fifo=b"boot> ")
    env = {**os.environ, "PYTHONPATH": SRC}
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.cli", *verb], stdout=slave,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env)
    os.close(slave)
    out = b""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    proc.wait(timeout=20)
    os.close(master)
    assert out.endswith(b"boot> \r\n"), out           # the tty's onlcr turns the LF into CR LF

    uart_target(echo=False, fifo=b"boot> ")               # a fresh target: the first one drained
    env = {**os.environ, "PYTHONPATH": SRC}
    piped = subprocess.run([sys.executable, "-m", "espilon_probe.cli", *verb], env=env,
                           capture_output=True, timeout=20)
    assert piped.stdout == b"boot> ", piped.stdout


def _on_a_terminal(argv):
    import pty
    env = {**os.environ, "PYTHONPATH": SRC}
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, "-m", "espilon_probe.cli", *argv], stdout=slave,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env)
    os.close(slave)
    out = b""
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    proc.wait(timeout=20)
    os.close(master)
    return out


@needs_pty
@pytest.mark.parametrize("verb", [["uart", "send", "x"], ["uart", "read", "-t", "1"]])
def test_output_already_ending_with_a_newline_gets_no_second_one(uart_target, verb):
    uart_target(echo=False, fifo=b"ok\r\n")
    out = _on_a_terminal(verb)
    # the device's CR, then its LF as the terminal shows it (CR LF): no blank line after
    assert out.endswith(b"ok\r\r\n") and not out.endswith(b"\n\r\n"), out


@needs_pty
@pytest.mark.parametrize("parts,end", [((b"line\n", b"boot> "), b"boot> \r\n"),
                                       ((b"boot> ", b"ok\n"), b"ok\r\n")])
def test_uart_read_judges_the_newline_on_the_last_chunk(uart_target, parts, end):
    """The answer arrives in two chunks: what decides is the last byte of the last one."""
    import threading
    state = uart_target(echo=False, fifo=parts[0])

    def second():
        deadline = time.monotonic() + 15
        while state["fifo"] and time.monotonic() < deadline:   # the first part was sent
            time.sleep(0.005)
        time.sleep(0.03)                                        # under the 0.1 s idle gap
        state["fifo"] += parts[1]
    threading.Thread(target=second, daemon=True).start()
    out = _on_a_terminal(["uart", "read", "-t", "5"])
    assert out.endswith(end) and not out.endswith(b"\n\r\n"), out
    assert parts[0].replace(b"\n", b"\r\n") in out, out


# --- the console without a terminal, end to end -------------------------------------------------

def test_uart_console_without_a_terminal_is_one_readable_line(uart_target):
    uart_target()
    env = {**os.environ, "PYTHONPATH": SRC}
    r = subprocess.run([sys.executable, "-m", "espilon_probe.cli", "uart", "console"], env=env,
                       stdin=subprocess.PIPE, capture_output=True, text=True, timeout=20)
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert len(lines) == 1 and "\\x0a" not in r.stderr, r.stderr
    assert "probe uart send" in lines[0] and "uart write" not in lines[0], lines[0]


# --- probe info prints no empty field ----------------------------------------------------------

def test_info_on_a_uart_target_has_no_empty_channels_field(uart_target, capsys):
    uart_target()
    assert cli.main(["info"]) == 0
    out = capsys.readouterr().out
    assert "channels:" not in out and "verbs: scan,uart" in out, out


def test_info_lists_channels_when_there_are_some(capsys, monkeypatch):
    caps = {"protocol": "ble", "channels": [37, 38, 39], "verbs": ["scan"], "meta": {}}
    srv, port = serve_mock(caps, lambda m: wire.error("unhandled"))
    try:
        monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
        assert cli.main(["info"]) == 0
        assert "channels: 37,38,39" in capsys.readouterr().out
    finally:
        srv.shutdown()
        srv.server_close()
