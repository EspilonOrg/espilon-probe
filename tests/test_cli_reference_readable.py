"""The generated CLI reference reads as a manual: no argparse internals, no example that only
repeats the usage line.

A metavar argparse derives from a `dest` (`USE_BAUD` for `dest="use_baud"`) or a placeholder like
`X` names the code, not the value; this test refuses either in docs/reference/cli/, and an
"Example:" whose command is the usage line just above it.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAGES = sorted((ROOT / "docs" / "reference" / "cli").glob("*.md"))
INTERNAL = re.compile(r"(?<![\w-])-{1,2}[\w-]+ (USE_[A-Z_]+|[A-Z])\b")


def test_no_metavar_is_an_argparse_internal():
    assert PAGES
    found = [(p.name, m.group(0)) for p in PAGES for m in INTERNAL.finditer(p.read_text("utf-8"))]
    assert not found, found


def test_the_pattern_sees_an_internal_metavar():
    assert INTERNAL.search("probe use [--target X] [--baud USE_BAUD]")
    assert not INTERNAL.search("probe use [--target ENDPOINT] [--baud BAUD] [-t SECONDS]")


def test_no_example_repeats_its_usage_line():
    seen = 0
    for page in PAGES:
        text = page.read_text("utf-8")
        for usage, example in re.findall(r"```text[^\n]*\n([^\n]+)\n```\n\nExample:\n\n```console\n\$ ([^\n]+)\n",
                                         text):
            seen += 1
            assert example.split() != usage.split(), (page.name, example)
    assert seen >= 20, f"only {seen} usage lines with an example: the pattern no longer reads the pages"


# --- the help texts are written for users, and the Default column says what a default is ---------

# The upper-case words a help text may hold: protocol and hardware names, environment variables,
# eFuse field names. Anything else in capitals is emphasis or jargon (FIRST, SILENT, NOTE, RISK).
ACRONYMS = {"F12", "ATT", "BLE", "CAN", "COM3", "CPU", "DTR", "EEPROM", "ESP32", "I2C", "IDCODE", "IDE",
            "ISM", "JEDEC", "JTAG", "MISO", "MOSI", "RDID", "RD_DIS", "RTS", "SPI", "SSH", "TAP",
            "TCP", "UART", "UTF", "UUID", "SECURE_BOOT_EN", "SPI_BOOT_CRYPT_CNT"}
JARGON = re.compile(r"\biff\b|client-bounded|-grade\b|send-then-drain|\be\.g\.|omit\b")


def _helps():
    import argparse

    from espilon_probe import cli
    from espilon_probe.bridges import cli as bridge_cli

    def walk(parser, path):
        for a in parser._actions:
            if isinstance(a, argparse._SubParsersAction):
                for choice in a._choices_actions:
                    yield f"{path} {choice.dest}", choice.help or ""
                for name, sub in a.choices.items():
                    yield from walk(sub, f"{path} {name}")
            elif not isinstance(a, (argparse._HelpAction, argparse._VersionAction)):
                yield f"{path} {'/'.join(a.option_strings) or a.dest}", a.help or ""
    yield from walk(cli.build_parser(), "probe")
    yield from walk(bridge_cli.build_parser(), "probe-bridge")


def test_every_option_has_a_help_text():
    assert not [where for where, text in _helps() if not text.strip()]


def test_help_texts_use_no_jargon_and_no_capitals_for_emphasis():
    bad = []
    for where, text in _helps():
        if JARGON.search(text):
            bad.append((where, JARGON.search(text).group(0)))
        for word in re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", text):
            if word not in ACRONYMS and not word.startswith("ESP_PROBE"):
                bad.append((where, word))
    assert not bad, bad


def test_the_jargon_check_sees_jargon():
    assert JARGON.search("exit 0 iff it matches") and JARGON.search("(client-bounded)")


def test_the_default_column_fills_static_defaults():
    page = (ROOT / "docs" / "reference" / "cli" / "spi.md").read_text("utf-8")
    assert page.count("| `--cs` | `CS` | `0` |") == 6, page
    core = (ROOT / "docs" / "reference" / "cli" / "index.md").read_text("utf-8")
    assert "| `--backend` | `BACKEND` | `virtual` |" in core
    uart = (ROOT / "docs" / "reference" / "cli" / "uart.md").read_text("utf-8")
    assert "| `--no-read` |  | off |" in uart and "| `-t`, `--timeout` | `TIMEOUT` | `1.0` |" in uart
