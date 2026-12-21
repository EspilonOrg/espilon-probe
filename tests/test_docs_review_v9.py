"""The findings of the ninth documentation review (18/20, section 7), each pinned.

- MINOR 1: the Deploy probe-bridge page sent the operator to `rx_buf_max` and `rx_dropped` "in
  `probe info`", and the specification said `probe info` prints the keys of `meta`; it printed
  none. It now does (tests/test_info_meta.py); here, the pages say where they are.
- DETAIL 1: the rc6 CHANGELOG named `probe wirecheck`, a command that does not exist.
- DETAIL 2: section 8 of the specification said a fault of the medium never stops the server,
  while probe-bridge exits 1 when its device goes away; it now says a medium gone is not such a
  fault.
- Observations: section 10 counted `welcome.server` among the fields a 0.1 server ignores (a
  server sends it); and a blank `ESP_PROBE` exited 1 where a blank `--target` exits 2: every blank
  target is now the same usage error, exit 2.

Each test was seen red on 16dd123.
"""

import os
import pathlib
import re
import subprocess
import sys

import pytest

from espilon_probe import cli

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SPEC = DOCS / "reference" / "wire-protocol.md"


def _flat(path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_bridge_page_shows_the_meta_line_it_sends_the_operator_to():
    page = _flat(DOCS / "server" / "probe-bridge.md")
    section = page[page.index("### A board nobody reads"):page.index("### When the device goes")]
    assert "on the `meta:` line of `probe info`" in section, section
    line = re.search(r"`(meta: [^`]*)`", section).group(1)
    assert "rx_dropped=" in line and "rx_buf_max=1048576" in line, line


def test_the_specification_says_how_probe_info_prints_meta():
    spec = _flat(SPEC)
    assert ("a server may put any key there and `probe info` prints them, on one line of "
            "`key=value` in the server's order") in spec
    from espilon_probe.cli import _SCAN_MAX_COLS
    assert f"at most {_SCAN_MAX_COLS} keys" in spec


def test_the_changelog_names_wirecheck_as_it_runs():
    text = _flat(ROOT / "CHANGELOG.md")
    assert "`probe wirecheck`" not in text
    assert "`wirecheck` (`python -m espilon_probe.bridges.wirecheck`) flags any other value" in text
    r = subprocess.run([sys.executable, "-m", "espilon_probe.bridges.wirecheck", "--help"],
                       capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert r.returncode == 0, r.stderr


def test_section_8_says_a_medium_gone_may_stop_the_server():
    spec = _flat(SPEC)
    section = spec[spec.index("## 8. Errors and connection fate"):spec.index("## 9. Bounds")]
    assert "is never allowed to stop the server. A medium that is gone" in section, section
    assert ("is not a fault of this kind: the server ends the streams it serves (section 6.3) and "
            "MAY stop; `probe-bridge` exits with status 1") in section, section


def test_section_10_does_not_say_a_server_ignores_a_field_it_sends():
    spec = _flat(SPEC)
    assert "ignores the first five" not in spec
    assert ("0.1 server ignores the four a client sends (`hello.client`, `hello.token`, "
            "`sniff.radio`, `config.spi_hz`) and sends neither `server` nor `stream_end`") in spec


@pytest.mark.parametrize("env", [{"ESP_PROBE": " "}, {"ESP_PROBE": "\t"},
                                 {"ESP_PROBE_TARGET": "  "}])
def test_a_blank_target_from_the_environment_is_a_usage_error_as_on_the_command_line(
        monkeypatch, capsys, tmp_path, env):
    for name in ("ESP_PROBE", "ESP_PROBE_TARGET", "ESP_PROBE_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))     # no `probe use` file
    with pytest.raises(SystemExit) as ei:
        cli.main(["info"])
    assert ei.value.code == 2
    err = capsys.readouterr().err.strip()
    (name, _), = env.items()
    assert err.startswith(f"probe: the target is empty (${name} is blank):"), err
    assert "\n" not in err and "cannot connect" not in err, err
    with pytest.raises(SystemExit) as flag:
        cli.main(["--target", "  ", "info"])
    assert flag.value.code == ei.value.code


def test_a_blank_esp_probe_does_not_matter_when_a_target_is_given(monkeypatch, tmp_path):
    """$ESP_PROBE is read only when nothing above set a target: blank, it is not in the way."""
    monkeypatch.setenv("ESP_PROBE", " ")
    monkeypatch.delenv("ESP_PROBE_TARGET", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(SystemExit) as ei:
        cli.main(["--target", "tcp://127.0.0.1:1", "info"])
    # It tried port 1 and was refused there: SystemExit with the message is exit status 1.
    assert str(ei.value.code).startswith("probe: cannot connect"), ei.value.code
    assert "empty" not in str(ei.value.code)
