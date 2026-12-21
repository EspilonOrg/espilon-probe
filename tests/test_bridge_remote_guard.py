"""`probe-bridge` listens on loopback only, unless the operator says --allow-remote.

The wire has no authentication and no encryption, so `--listen 0.0.0.0:41000` used to expose the
medium to the whole network without a word. Now a non-loopback address is refused with exit 2 and a
message naming the risk and the flag, BEFORE the medium is opened (opening a serial line can reset
the board). The early check resolves the name; the authoritative one is `BridgeServer.bind`, on the
address the socket really holds, before listen(), so a name or short form that slips past the first
cannot reach a listening socket either.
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

from espilon_probe.bridges import cli
from espilon_probe.bridges import server as server_mod
from espilon_probe.bridges.server import BridgeServer, RemoteListenRefused
from espilon_probe.core import wire

from _host import needs_pty

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


class _Recorder:
    """A medium that records whether it was opened and closed, and serves `info`."""

    shape = "stream"

    def __init__(self, *_, **__):
        self.opened = self.closed = False

    def open(self):
        self.opened = True

    def close(self):
        self.closed = True

    def apply_config(self, config):
        pass

    def caps(self):
        return {"protocol": "uart", "channels": [], "verbs": ["uart"], "shape": "stream",
                "meta": {}}


@pytest.fixture
def recorder(monkeypatch):
    made = []

    def make(*args, **kwargs):
        made.append(_Recorder())
        return made[-1]

    monkeypatch.setattr(cli, "_make_medium", make)
    return made


def _main(*argv):
    return cli.main(["--medium", "serial", "--endpoint", "/dev/null", *argv])


@pytest.mark.parametrize("listen", ["0.0.0.0:0", "0.0.0.0:41000"])
def test_a_wildcard_listen_is_refused_without_the_flag(listen, recorder, capsys):
    assert _main("--listen", listen) == 2
    err = capsys.readouterr().err
    assert "not a loopback address" in err and "--allow-remote" in err, err
    assert "no authentication" in err, err                  # the risk is named, not just refused
    assert recorder == [], "the medium was built (and could have been opened) before the refusal"


def test_the_authoritative_check_holds_when_the_early_one_is_fooled(recorder, monkeypatch, capsys):
    # A name that resolves to loopback at the early check and to something else at bind() time
    # (DNS changed, /etc/hosts edited): bind() still refuses, on the address it really holds.
    monkeypatch.setattr(cli, "_resolves_to_loopback", lambda host: True)
    assert _main("--listen", "0.0.0.0:0") == 2
    err = capsys.readouterr().err
    assert "refusing to listen on 0.0.0.0" in err and "--allow-remote" in err, err
    assert len(recorder) == 1 and recorder[0].closed, "the medium was left open after the refusal"


@pytest.mark.parametrize("host", [
    "127.0.0.1",
    pytest.param("127.0.0.2", marks=pytest.mark.skipif(
        sys.platform == "darwin", reason="macOS assigns 127.0.0.1 only on lo0: 127.0.0.2 is not "
                                         "bindable without an alias")),
    pytest.param("127.1", marks=pytest.mark.skipif(
        os.name == "nt", reason="Windows getaddrinfo does not take the short form 127.1")),
    "localhost"])
def test_loopback_listens_need_no_flag(host):
    srv = BridgeServer(_Recorder(), host, 0)
    try:
        assert srv.bind() > 0
    finally:
        srv.close()


def test_bind_refuses_a_wildcard_before_listening():
    srv = BridgeServer(_Recorder(), "0.0.0.0", 0)
    with pytest.raises(RemoteListenRefused, match="not a loopback address"):
        srv.bind()
    assert srv._srv is None, "a refused bind kept a socket"


def test_bind_accepts_a_wildcard_with_allow_remote():
    srv = BridgeServer(_Recorder(), "0.0.0.0", 0, allow_remote=True)
    try:
        port = srv.bind()
        assert srv._srv.getsockname()[0] == "0.0.0.0"
        socket.create_connection(("127.0.0.1", port), timeout=2).close()   # it really listens
    finally:
        srv.close()


def test_early_check_is_conservative(monkeypatch):
    def fake(results):
        def getaddrinfo(host, *_):
            if isinstance(results, Exception):
                raise results
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in results]
        return getaddrinfo

    cases = [(["127.0.0.1"], True), (["127.0.0.1", "127.0.0.53"], True),
             (["127.0.0.1", "10.0.0.7"], False),       # one remote address is enough to refuse
             ([], False),                               # resolves to nothing: not known loopback
             (socket.gaierror("no such name"), False),   # does not resolve: not known loopback
             (["not-an-address"], False)]
    for results, expected in cases:
        monkeypatch.setattr(server_mod.socket, "getaddrinfo", fake(results))
        assert server_mod._resolves_to_loopback("h") is expected, results


def test_help_documents_the_risk(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--allow-remote" in out
    assert "no authentication" in out and "tunnel" in out, out


def _pty():
    master, slave = pty.openpty()
    return master, slave, os.ttyname(slave)


def _bridge(endpoint, *extra):
    return subprocess.Popen([sys.executable, "-m", "espilon_probe.bridges", "--medium", "serial",
                             "--endpoint", endpoint, "--idle-timeout", "0", *extra],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": SRC})


@needs_pty
def test_the_installed_entry_point_refuses_then_accepts():
    master, slave, endpoint = _pty()
    try:
        proc = _bridge(endpoint, "--listen", "0.0.0.0:0")
        out, err = proc.communicate(timeout=20)
        assert proc.returncode == 2, (proc.returncode, err)
        assert b"--allow-remote" in err and out == b"", (out, err)

        proc = _bridge(endpoint, "--listen", "0.0.0.0:0", "--allow-remote")
        try:
            ready = proc.stdout.readline().decode()
            assert ready.startswith(cli.READY_PREFIX), (ready, proc.stderr.read1(4096))
            port = int(ready.split()[-1])
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                wire.send(s.makefile("wb"), wire.hello())
                assert wire.decode(s.makefile("rb"))["t"] == wire.WELCOME
            finally:
                s.close()
        finally:
            proc.terminate()
            _, err = proc.communicate(timeout=20)
        assert b"warning" in err and b"no authentication" in err, err
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize("listen", ["::1:0", "[::1]:0"])
def test_an_ipv6_listen_is_refused_as_unsupported(listen, recorder, capsys):
    for extra in ((), ("--allow-remote",)):
        assert _main("--listen", listen, *extra) == 2
        err = capsys.readouterr().err
        assert "IPv6 listen addresses are not supported yet" in err, err
        assert "not a loopback address" not in err, err
    assert recorder == []
