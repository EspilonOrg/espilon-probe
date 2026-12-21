"""Your first target, step 2: the page prints what the toy target prints, command by command.

docs/getting-started/first-target.md (and its French page) shows a session against
`espilon_probe.examples.toy_target`: `probe scan`, `probe gatt enum`, then reads and a write on the
lock. A reader compares the page with their terminal, so a command shown with no output when it
prints something, or with an output it does not print, reads as a fault. This test starts the
packaged example on a free loopback port, runs every `$ probe` line of that block through the real
client in order, and compares each command's output with the lines the page shows under it.
Loopback only: the config is the suite's isolated one and the backend the default `virtual`.
"""

import os
import pathlib
import subprocess
import sys

import pytest

from espilon_probe import cli

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
EXAMPLE = SRC / "espilon_probe" / "examples" / "toy_target.py"
PAGES = ["docs/getting-started/first-target.md", "docs/getting-started/first-target.fr.md"]


def session(path):
    """[(command words, [output lines])] of the console block that opens on `$ probe scan`."""
    text = (ROOT / path).read_text(encoding="utf-8")
    start = text.index("```console\n$ probe scan\n")
    block = text[start + len("```console\n"):text.index("\n```", start)]
    steps = []
    for line in block.split("\n"):
        if line.startswith("$ "):
            steps.append((line[2:].split(), []))
        else:
            steps[-1][1].append(line)
    return steps


@pytest.fixture
def target():
    proc = subprocess.Popen([sys.executable, str(EXAMPLE), "--listen", "127.0.0.1:0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PYTHONPATH": str(SRC)})
    try:
        line = proc.stdout.readline().decode()
        assert line.startswith("PROBE_BRIDGE_LISTENING"), (line, proc.stderr.read1(4096))
        yield f"tcp://127.0.0.1:{int(line.split()[1])}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.mark.parametrize("page", PAGES)
def test_step_two_shows_what_the_toy_target_prints(page, target, monkeypatch, capsys):
    for var in ("ESP_PROBE_BACKEND", "ESP_PROBE_TARGET"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ESP_PROBE", target)
    steps = session(page)
    assert [words[:2] for words, _ in steps[:2]] == [["probe", "scan"], ["probe", "gatt"]]
    for words, shown in steps:
        assert words[0] == "probe", words
        assert cli.main(words[1:]) == 0, words
        printed = capsys.readouterr().out.rstrip("\n").split("\n")
        assert printed == shown, (page, words, printed, shown)


def test_the_check_sees_a_command_shown_without_its_output():
    steps = session(PAGES[0])
    assert steps[0][1] and steps[1][1], "scan and gatt enum are shown with their output"
    assert session(PAGES[0]) == session(PAGES[1])        # the same session in both languages
