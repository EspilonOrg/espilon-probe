"""Every `probe` and `probe-bridge` command line shown in the docs still parses.

A command in a code block of README.md or of a site page (docs/, without the design notes and the
generated reference) is fed to the real parser, `build_parser().parse_args()`. An example whose
verb or option was renamed or removed fails here, in the suite and in the CI `docs` job: it is the
cheapest drift check that also covers the prose written by hand.

Which lines count, stated so nothing is skipped by accident:

  - every line of a fenced code block that starts with `probe ` or `probe-bridge ` once a `$ `
    prompt and leading `NAME=value` environment assignments are removed; a line ending in `\\` is
    joined with the next; `# comments` are dropped;
  - EXCEPT in a block fenced as ```text, which is the convention for a usage synopsis
    (`[--rate N]`) or for program output, and is not run.

A block without a language is checked, so the safe default is to be checked.
"""

import contextlib
import io
import pathlib
import re
import shlex

import pytest

from espilon_probe import cli
from espilon_probe.bridges import cli as bridge_cli

ROOT = pathlib.Path(__file__).resolve().parent.parent
FENCE = re.compile(r"^\s*(```+|~~~+)\s*([\w+-]*)")
ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
PARSERS = {"probe": cli.build_parser, "probe-bridge": bridge_cli.build_parser}


def _pages(root):
    docs = root / "docs"
    skip = (docs / "design", docs / "reference" / "cli")
    pages = [p for p in sorted(docs.rglob("*.md"))
             if not any(p.is_relative_to(s) for s in skip)]
    return [root / "README.md"] + pages


def examples(path):
    """[(line number, command words)] for every checked command line of a markdown file."""
    found, fence, lang, pending, start = [], None, "", "", 0
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = FENCE.match(line)
        if fence is None:
            if m:
                fence, lang = m.group(1), m.group(2).lower()
            continue
        if m and line.strip().startswith(fence) and not m.group(2):
            fence = None
            continue
        if lang == "text":
            continue
        text = line.strip()
        if pending:
            text, start = pending + " " + text, start
        else:
            start = n
        if text.endswith("\\"):
            pending = text[:-1]
            continue
        pending = ""
        if text.startswith("$ "):
            text = text[2:]
        try:
            words = shlex.split(text, comments=True)
        except ValueError:
            words = text.split()
        while words and ENV.match(words[0]):
            words = words[1:]
        if words and words[0] in PARSERS:
            found.append((start, words))
    return found


def _parse_error(words):
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            PARSERS[words[0]]().parse_args(words[1:])
    except SystemExit as e:
        if e.code:
            return err.getvalue().strip().splitlines()[-1]
    return None


CASES = [(p, n, w) for p in _pages(ROOT) for n, w in examples(p)]


def test_the_docs_carry_examples():
    # A walker that finds nothing would pass every page: make sure it reads the obvious ones.
    pages = {p.relative_to(ROOT).as_posix() for p, _, _ in CASES}
    assert {"README.md", "docs/getting-started/demo.md",
            "docs/getting-started/first-target.md", "docs/server/probe-bridge.md"} <= pages
    assert len(CASES) > 40


@pytest.mark.parametrize("path,line,words", CASES,
                         ids=[f"{p.relative_to(ROOT)}:{n}" for p, n, _ in CASES])
def test_every_example_parses(path, line, words):
    error = _parse_error(words)
    assert error is None, f"{path.relative_to(ROOT)}:{line}: {' '.join(words)}\n  {error}"


def test_a_stale_example_is_caught(tmp_path):
    page = tmp_path / "page.md"
    page.write_text(
        "```console\n"
        "$ probe uart send help --eol crlf      # fine\n"
        "$ ESP_PROBE_SCAN_SECS=2 probe scan --frobnicate\n"
        "$ probe --backend hci \\\n"
        "    gatt lookup 0x0003\n"
        "$ probe-bridge --medium serial\n"
        "```\n"
        "```text\n"
        "probe scan [--band 433|868|915]\n"
        "```\n"
        "```\n"
        "probe jtag halt --tap x\n"
        "```\n", encoding="utf-8")
    found = examples(page)
    assert [n for n, _ in found] == [2, 3, 4, 6, 12]
    bad = [n for n, w in found if _parse_error(w)]
    assert bad == [3, 4, 6, 12]
