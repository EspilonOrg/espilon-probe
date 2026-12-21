"""Version surface: `probe --version`, the additive HELLO/WELCOME identity fields, the client-side
wire-version check, and the package metadata (one version, an SPDX licence).

The wire stays v1. `HELLO.client` and `WELCOME.server` are optional fields a v1 receiver ignores;
a WELCOME without `version` (or with 1) is accepted, a higher version is refused loud rather than
spoken to with a protocol the target does not share.
"""

import pathlib
import re

import pytest

import espilon_probe
from espilon_probe import cli
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core import wire
from espilon_probe.core.errors import ProbeError

from _mock_bridge import GATT_CAPS, gatt_respond, serve_mock

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_probe_version_flag(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--version"])
    assert ei.value.code == 0
    assert capsys.readouterr().out.strip() == (
        f"espilon-probe {espilon_probe.__version__} (wire protocol {wire.PROTO_VERSION})")


def test_hello_announces_the_client():
    captured = {}
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}), captured=captured)
    try:
        with VirtualBackend(f"tcp://127.0.0.1:{port}"):
            pass
    finally:
        srv.shutdown()
        srv.server_close()
    hello = captured["hello"]
    assert hello["version"] == 1
    assert hello["client"] == f"espilon-probe/{espilon_probe.__version__}"
    assert hello["config"] == {}                # no line rate asked, none sent


def test_wire_constructors_stay_v1_shaped_without_the_new_fields():
    assert wire.hello({"baud": 9600}) == {"t": "hello", "version": 1, "config": {"baud": 9600}}
    assert wire.welcome({"protocol": "x"}) == {"t": "welcome", "version": 1,
                                               "capabilities": {"protocol": "x"}}
    assert wire.welcome({}, server="s/1")["server"] == "s/1"


def _welcome_server(welcome):
    """A raw server that answers HELLO with exactly `welcome`."""
    import socketserver
    import threading

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            if wire.decode(self.rfile):
                wire.send(self.wfile, welcome)
                wire.decode(self.rfile)

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


@pytest.mark.parametrize("version", [None, 1])
def test_welcome_v1_or_without_version_is_accepted(version):
    msg = {"t": "welcome", "capabilities": GATT_CAPS}
    if version is not None:
        msg["version"] = version
    srv, port = _welcome_server(msg)
    try:
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
            assert b.capabilities().protocol == "ble"
    finally:
        srv.shutdown()
        srv.server_close()


def test_welcome_from_a_newer_wire_is_refused():
    srv, port = _welcome_server({"t": "welcome", "version": 2, "capabilities": GATT_CAPS})
    try:
        b = VirtualBackend(f"tcp://127.0.0.1:{port}")
        with pytest.raises(ProbeError) as ei:
            b.open()
        assert str(ei.value) == ("target speaks wire protocol v2, this client speaks v1; "
                                 "upgrade espilon-probe")
        assert b._sock is None
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("version", ["1", 0, True, 1.5])
def test_welcome_with_an_unreadable_version_is_refused(version):
    srv, port = _welcome_server({"t": "welcome", "version": version, "capabilities": GATT_CAPS})
    try:
        with pytest.raises(ProbeError):
            VirtualBackend(f"tcp://127.0.0.1:{port}").open()
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("server", ["lab-kit/1.0\x1b[2J", "no-slash", 42, "x/" + "1" * 80])
def test_a_malformed_server_identity_is_read_as_absent(monkeypatch, capsys, server):
    # wire-protocol.md section 5: a client MUST NOT fail on a malformed `server`; it reads it as
    # absent. The command succeeds and prints no server line (and never the raw escape).
    srv, port = _welcome_server({"t": "welcome", "version": 1, "capabilities": GATT_CAPS,
                                 "server": server})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        rc = cli.main(["info"])
    finally:
        srv.shutdown()
        srv.server_close()
    out = capsys.readouterr().out
    assert rc in (0, None)
    assert "server:" not in out and "\x1b" not in out


def test_info_shows_a_well_formed_server_identity(monkeypatch, capsys):
    srv, port = _welcome_server({"t": "welcome", "version": 1, "capabilities": GATT_CAPS,
                                 "server": "espilon-lab-kit/1.0.0"})
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        cli.main(["info"])
    finally:
        srv.shutdown()
        srv.server_close()
    assert "server: espilon-lab-kit/1.0.0" in capsys.readouterr().out


def test_info_without_a_server_field_prints_no_server_line(monkeypatch, capsys):
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    try:
        cli.main(["info"])
    finally:
        srv.shutdown()
        srv.server_close()
    assert "server:" not in capsys.readouterr().out


def test_public_bridge_welcome_names_itself():
    class Medium:
        shape = "transaction"

        def apply_config(self, config):
            pass

        def caps(self):
            return {"protocol": "spi", "channels": [], "verbs": ["scan", "spi"],
                    "shape": "transaction", "meta": {}}

    import threading
    server = BridgeServer(Medium(), "127.0.0.1", 0)
    port = server.bind()
    threading.Thread(target=server.serve_forever, kwargs={"idle_timeout": 5}, daemon=True).start()
    try:
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
            assert b.server == f"probe-bridge/{espilon_probe.__version__}"
    finally:
        server.close()


def test_package_metadata_spdx_licence_and_single_version():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    project = text.split("[project]", 1)[1].split("\n[", 1)[0]
    assert re.search(r'^license = "GPL-3\.0-or-later"$', project, re.M)
    assert re.search(r'^license-files = \["LICENSE"\]$', project, re.M)
    assert not re.search(r"^version\s*=", project, re.M)            # written once, in __init__
    assert re.search(r'^dynamic = \["version"\]$', project, re.M)
    assert re.search(r'^version = \{ ?attr = "espilon_probe\.__version__" ?\}', text, re.M)
    assert "License :: " not in text      # PEP 639: no licence classifier next to an expression


def _pyproject() -> str:
    return (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def _section(text: str, name: str) -> str:
    return text.split(f"\n[{name}]\n", 1)[1].split("\n[", 1)[0]


def test_development_status_follows_the_version():
    """Beta while the version is a pre-release, Production/Stable from the final release on."""
    version = espilon_probe.__version__
    m = re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", version)
    assert m, f"__version__ {version!r} is neither X.Y.Z nor X.Y.Z(a|b|rc)N"
    statuses = re.findall(r'"Development Status :: ([^"]+)"', _pyproject())
    assert statuses == (["4 - Beta"] if m.group(1) else ["5 - Production/Stable"])


def test_python_classifiers_are_the_versions_ci_tests():
    text = _pyproject()
    classified = sorted(re.findall(r'"Programming Language :: Python :: (3\.\d+)"', text))
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    m = re.search(r'python-version: \[([^\]]*)\]\s*# the classifiers', ci)
    assert m, "ci.yml lost the test matrix line marked '# the classifiers'"
    tested = sorted(re.findall(r'"(3\.\d+)"', m.group(1)))
    assert classified == tested
    lowest = min(tested, key=lambda v: int(v.split(".")[1]))
    assert re.search(rf'^requires-python = ">={re.escape(lowest)}"$', text, re.M)


def test_extras_and_project_urls():
    text = _pyproject()
    extras = _section(text, "project.optional-dependencies")
    assert re.findall(r"^(\w+) = ", extras, re.M) == ["hci", "ftdi", "dev"]
    assert re.search(r'^hci = \["bleak>=0\.21"\]$', extras, re.M)     # a floor, no ceiling
    assert re.search(r'^ftdi = \["pyftdi>=0\.55"\]', extras, re.M)
    assert re.search(r"^dependencies = \[\]$", text, re.M)              # the core is stdlib only
    urls = _section(text, "project.urls")
    assert re.search(r'^Documentation = "https://probe\.espilon\.net/"$', urls, re.M)
    assert re.search(r'^Repository = "https://github\.com/EspilonOrg/espilon-probe"$', urls, re.M)
