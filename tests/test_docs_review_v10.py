"""The details of the tenth documentation review (19/20), each pinned.

- DETAIL 1: `probe info --help` (and the generated CLI reference) said it shows the backend, the
  protocol, the channels and the verbs; since 1.0.0rc7 it also prints the server's name and a
  `meta:` line.
- DETAIL 2: the specification said every key of `meta` goes on the meta line; `line_baud` does not,
  it is the first line's `line rate: N baud`.
- DETAIL 3: on Windows the `probe use` file is under %APPDATA% (config.config_path), which the
  environment page did not say.
- DETAIL 4: `probe demo` prints the first fields of `probe info` and a `scan` with no header row;
  the demo page now says what a real target adds.
- Observations: on the Deploy probe-bridge page, "The journal says so once" followed the new meta
  sentence and read as the meta line; the specification wrote the medium-fault error of an
  operation `<verb> failed: <reason>`, where the bridge sends `op '<verb>' failed: <reason>`.

Each test was seen red on 8ac7b85.
"""

import argparse
import pathlib

from espilon_probe import cli
from espilon_probe.bridges import server

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SPEC = DOCS / "reference" / "wire-protocol.md"


def _flat(path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_info_help_names_the_server_and_the_meta_line():
    sub = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    helps = {c.dest: c.help for c in sub._choices_actions}
    want = ("show the backend, the protocol, its channels, the verbs the target serves, the "
            "server's name and its meta annotations")
    assert helps["info"] == want, helps["info"]
    assert want in _flat(DOCS / "reference" / "cli" / "core.md")


def test_the_specification_says_line_baud_is_not_on_the_meta_line():
    spec = _flat(SPEC)
    assert ("`line_baud` is not repeated there, the first line shows it as `line rate: N baud`"
            in spec)
    assert "The line is for reading, not for parsing" in spec


def test_the_environment_page_names_the_windows_config_path():
    page = _flat(DOCS / "reference" / "environment.md")
    assert ("| `XDG_CONFIG_HOME` | `probe use` | where the config file lives | `~/.config` "
            "(`%APPDATA%` on Windows) |") in page
    assert "`%APPDATA%\\probe\\config.json` on Windows; `probe use --show` prints the path" in page


def test_the_config_path_is_what_the_page_says(monkeypatch):
    from espilon_probe import config
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("APPDATA", "C:\\Users\\u\\AppData\\Roaming")
    assert config.config_path("nt").startswith("C:\\Users\\u\\AppData\\Roaming")


def test_the_demo_page_says_what_a_real_target_adds_to_info():
    page = _flat(DOCS / "getting-started" / "demo.md")
    assert ("The demo prints the first fields of `probe info`; against a target, `probe info` adds "
            "the server's name and a `meta:` line, and `probe scan` a header row") in page
    assert "(first-target.md#2-point-probe-at-it)" in page


def test_the_bridge_page_journal_sentence_does_not_read_as_the_meta_line():
    page = _flat(DOCS / "server" / "probe-bridge.md")
    assert "The journal says so once" not in page
    assert "The journal reports the first drop at once, then at most once a minute" in page


def test_the_specification_writes_the_op_error_as_the_bridge_sends_it():
    spec = _flat(SPEC)
    assert "`op '<verb>' failed: <reason>` for a medium fault in an operation" in spec
    assert "`<verb> failed: <reason>` for a medium fault" not in spec
    src = (ROOT / "src" / "espilon_probe" / "bridges" / "server.py").read_text(encoding="utf-8")
    assert 'f"op {_type_label(verb)} failed: {_detail(e)}"' in src
    assert server._type_label("gatt.enum") == "'gatt.enum'"
