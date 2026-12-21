"""docs/reference/cli/ is generated from the argparse trees, and must equal what the code generates.

`scripts/gen_cli_ref.py` writes one page per protocol verb group from `espilon_probe.cli` and
`espilon_probe.bridges.cli`. A flag, a help string, a default or a verb changed without running it
leaves the committed reference describing a CLI that no longer exists; this test fails on that, in
the suite and in the CI `docs` job. The negative tests below plant each kind of drift and show the
comparison goes red, so the gate cannot pass by comparing nothing.
"""

import argparse
import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest

from espilon_probe import cli
from espilon_probe.bridges import cli as bridge_cli

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "gen_cli_ref.py"
OUT = ROOT / "docs" / "reference" / "cli"


def _load():
    spec = importlib.util.spec_from_file_location("gen_cli_ref", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen = _load()


def _drift(tmp_path, monkeypatch, module, edit):
    """The pages a parser edit makes stale. The baseline is the unedited code rendered into
    `tmp_path`, not the committed pages, so these tests say the same thing whether or not the
    committed reference is fresh (that is the first test's job)."""
    for name, text in gen.render().items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    real = module.build_parser

    def patched():
        p = real()
        edit(p)
        return p
    monkeypatch.setattr(module, "build_parser", patched)
    return gen.stale(gen.render(), tmp_path)


def _sub(parser, *path):
    for name in path:
        parser = next(a for a in parser._actions
                      if isinstance(a, argparse._SubParsersAction)).choices[name]
    return parser


def test_the_committed_reference_is_what_the_code_generates():
    bad = gen.stale(gen.render(), OUT)
    assert not bad, "\n".join(f"docs/reference/cli/{n} is stale: run python scripts/gen_cli_ref.py"
                              for n in bad)


def test_the_check_mode_agrees_and_ignores_the_terminal_width():
    # argparse's own help formatter wraps to $COLUMNS; the generator must not depend on it.
    env = dict(os.environ, COLUMNS="20", PYTHONPATH="")
    r = subprocess.run([sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True,
                       timeout=60, cwd=str(ROOT), env=env)
    assert r.returncode == 0, r.stderr


def test_an_added_option_makes_the_reference_stale(tmp_path, monkeypatch):
    assert _drift(tmp_path, monkeypatch, cli, lambda p: _sub(p, "uart", "read").add_argument(
        "--drift-probe", help="an option nobody documented")) == ["uart.md"]


def test_a_changed_help_string_makes_the_reference_stale(tmp_path, monkeypatch):
    def edit(p):
        for a in _sub(p, "spi", "dump")._actions:
            if a.dest == "len":
                a.help = "length, reworded"
    assert _drift(tmp_path, monkeypatch, cli, edit) == ["spi.md"]


def test_a_changed_default_makes_the_reference_stale(tmp_path, monkeypatch):
    def edit(p):
        for a in p._actions:
            if a.dest == "idle_timeout":
                a.default = 60.0
    assert _drift(tmp_path, monkeypatch, bridge_cli, edit) == ["probe-bridge.md"]


def test_an_added_core_verb_makes_the_reference_stale(tmp_path, monkeypatch):
    def edit(p):
        next(a for a in p._actions if isinstance(a, argparse._SubParsersAction)).add_parser(
            "drift", help="a verb nobody documented")
    assert _drift(tmp_path, monkeypatch, cli, edit) == ["core.md", "index.md"]


def test_a_verb_group_without_a_title_is_refused(tmp_path, monkeypatch):
    def edit(p):
        sp = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        sp.add_parser("swd").add_subparsers(dest="swd_cmd").add_parser("read")
    with pytest.raises(SystemExit, match="GROUP_TITLES"):
        _drift(tmp_path, monkeypatch, cli, edit)


def test_a_missing_page_or_a_leftover_file_is_stale(tmp_path):
    pages = gen.render()
    for name, text in pages.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert gen.stale(pages, tmp_path) == []
    (tmp_path / "zigbee.md").write_text("old page of a removed group\n", encoding="utf-8")
    (tmp_path / "can.md").unlink()
    assert gen.stale(pages, tmp_path) == ["can.md", "zigbee.md"]


def test_every_generated_page_is_in_the_site_nav():
    nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    missing = [n for n in gen.render() if f"reference/cli/{n}" not in nav]
    assert not missing, f"add to the nav of mkdocs.yml: {missing}"


def test_help_text_cannot_break_a_table_or_inject_markup():
    assert gen._md("a | b") == "a \\| b"
    assert gen._md("<text> *x* _y_ [z]") == "&lt;text&gt; \\*x\\* \\_y\\_ \\[z\\]"
    assert gen._md("see `probe use | x`") == "see `probe use | x`"
    assert gen._md("one ` tick") == "one ' tick"


def test_every_option_in_the_reference_has_a_description():
    import re
    empty = []
    for name, text in gen.render().items():
        for line in text.splitlines():
            if line.startswith("| `"):
                cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
                if len(cells) == 4 and not cells[3]:
                    empty.append(f"{name}: {cells[0]}")
    assert not empty, "options without a help string: " + ", ".join(empty)
