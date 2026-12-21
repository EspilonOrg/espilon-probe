"""The messages the fourth documentation review read as unclear, each as the user now sees it.

- `probe <verb> -h` said only `usage: probe release [-h]`: it now says what the verb does and
  where `--backend` and `--target` go.
- `probe --backend hci release` answered `no hci bridge running for any`.
- A rate the local port refuses read `target refused the connection: config or capabilities
  failed: COM1 refuses ...`, as if a remote target had refused; and a Windows target that is not a
  COM port was shown through repr(), its backslashes doubled.
- `$ESP_PROBE is set ... but not being used` was printed when `probe use` stored the very same
  endpoint.
"""

import socketserver
import threading

import pytest

from espilon_probe import cli
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core import platforms, wire
from espilon_probe.core.errors import ProbeError


@pytest.mark.parametrize("argv,words", [
    (["release", "-h"], "stop the bridge probe started for --target"),
    (["info", "-h"], "show the backend, the protocol"),
    (["uart", "send", "-h"], "send a line and print the answer"),
])
def test_a_verb_help_says_what_it_does_and_where_the_globals_go(argv, words, capsys):
    with pytest.raises(SystemExit):
        cli.main(argv)
    out = " ".join(capsys.readouterr().out.split())
    assert words in out, out
    assert "--backend, --target and --baud go before the verb" in out, out


@pytest.mark.usefixtures("linux_host")
def test_hci_release_without_a_target_names_the_default_adapter(probe_runtime, capsys):
    assert cli.main(["--backend", "hci", "release"]) == 0
    assert capsys.readouterr().out.strip() == "no hci bridge running for the default adapter"


def _refusing_server(text):
    class Refuse(socketserver.StreamRequestHandler):
        def handle(self):
            if wire.decode(self.rfile):
                wire.send(self.wfile, wire.error(text))
    srv = socketserver.TCPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


REFUSAL = "config or capabilities failed: COM1 refuses 74880 baud 8N1: the port refused the setting"


def test_a_local_port_that_refuses_a_rate_is_named_first():
    class LocalSerial(VirtualBackend):
        _transport_label = "serial"
    srv = _refusing_server(REFUSAL)
    try:
        with pytest.raises(ProbeError) as ei:
            LocalSerial(f"tcp://127.0.0.1:{srv.server_address[1]}").open()
        assert str(ei.value) == "COM1 refuses 74880 baud 8N1: the port refused the setting"
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_remote_target_that_refuses_is_still_said_so():
    srv = _refusing_server(REFUSAL)
    try:
        with pytest.raises(ProbeError, match=f"^target refused the connection: {REFUSAL}"):
            VirtualBackend(f"tcp://127.0.0.1:{srv.server_address[1]}").open()
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_windows_target_that_is_not_a_com_port_is_shown_as_typed():
    with pytest.raises(ValueError) as ei:
        platforms.serial_target("\\\\.\\PhysicalDrive0", os_name="nt")
    assert str(ei.value).endswith("not '\\\\.\\PhysicalDrive0'"), str(ei.value)


def test_esp_probe_equal_to_the_stored_target_raises_no_warning(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert cli.main(["use", "--target", "tcp://127.0.0.1:9"]) == 0
    capsys.readouterr()
    monkeypatch.setenv("ESP_PROBE", "tcp://127.0.0.1:9")
    with pytest.raises(SystemExit):
        cli.main(["info"])                       # nothing listens: what matters is the notice
    assert "but not being used" not in capsys.readouterr().err
    monkeypatch.setenv("ESP_PROBE", "tcp://127.0.0.1:10")
    with pytest.raises(SystemExit):
        cli.main(["info"])
    assert "$ESP_PROBE is set ('tcp://127.0.0.1:10') but not being used" in capsys.readouterr().err
