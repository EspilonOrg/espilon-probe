"""README.md is the short front page, and PyPI's description: it must render outside GitHub.

It stays between 60 and 100 lines and sends everything else to https://probe.espilon.net. On PyPI a
relative link or image is broken, so every link and image target is absolute (https). Nothing
"planned" is announced (the roadmap page says what waits), and the install, `probe demo` and the
documentation link are there. Its `probe` commands parse (tests/test_doc_examples_parse.py).
Every file it shows from the repository (raw URL on main) exists in the tree. Its protocol table
names every protocol the client ships, links each one to its Espilon lab (or says there is none),
and each real backend it names is one the client has, with the status the client gives it, in the
status words of the site. The same table is on the site's Real hardware page, row for row.
While the version is a pre-release, the install line carries `--pre`.
"""

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)|<img[^>]*src=\"([^\"]+)\"|href=\"([^\"]+)\"")


def targets(text):
    return [next(g for g in m.groups() if g) for m in LINK.finditer(text)]


def test_it_is_short():
    # 110, was 90 until 1.0.0rc4: the lab session became a block of commands and a block of the
    # board's answers (one block mixed `$` prompts and output, which pasted badly from GitHub), and
    # the CAN recording came back next to it (100); in 1.0.0rc5 the command that gives the pairing
    # code, `probe uart send status`, and its seven-line answer joined them (docs review v7).
    assert 60 <= len(README.splitlines()) <= 110, len(README.splitlines())


FENCE = re.compile(r"^```([^\n`]*)\n(.*?)^```$", re.M | re.S)
PRE = re.compile(r"<pre>\n?(.*?)</pre>", re.S)


def test_every_code_block_is_commands_to_paste_and_output_is_not_in_one():
    """GitHub's copy button takes a fenced block as it is: a `$` or a line of output in one pasted
    `$: command not found`, and `welcome> led on` made a file named `led` (docs review v6, MINEUR 1).
    So every fenced block is `sh`, holds commands only, and the output is in a <pre> block, which
    GitHub and PyPI show without a copy button."""
    blocks = FENCE.findall(README)
    assert len(blocks) >= 3, "no fenced block found: the pattern is broken"
    for lang, body in blocks:
        assert lang == "sh", (lang, body)
        for line in body.splitlines():
            if not line.strip():
                continue
            assert not line.lstrip().startswith(("$", "#", ">")), line
            assert line.split()[0] in ("pip", "pipx", "probe", "export"), line
            assert "<" not in line and ">" not in line, line          # no redirection, no <PORT>
    outputs = PRE.findall(README)
    assert outputs, "the session's output is not shown"
    for out in outputs:
        assert "<" not in out and ">" not in out, "write > as &gt; inside <pre>"


def test_the_block_rule_sees_a_prompt_in_a_block():
    planted = "```sh\n$ probe info\n```\n"
    (lang, body), = FENCE.findall(planted)
    assert body.lstrip().startswith("$")


def test_every_link_and_image_is_absolute():
    found = targets(README)
    assert found, "no link found: the pattern is broken"
    relative = [t for t in found if not t.startswith("https://")]
    assert not relative, relative


def _prerelease():
    text = (ROOT / "src" / "espilon_probe" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "([^"]+)"', text, re.M).group(1)
    return bool(re.search(r"[a-z]", version))


def test_it_points_to_the_documentation_and_announces_nothing_planned():
    assert "https://probe.espilon.net" in README
    assert "pip install espilon-probe" in README and "probe demo" in README
    if _prerelease():        # pip skips a release candidate unless asked
        assert "pip install --pre espilon-probe" in README
    assert not re.search(r"\bplanned\b", README, re.I)
    for absent in ("killerbee", "openocd", "sdr"):            # backends that do not ship
        assert absent not in README.lower(), absent


def test_the_checker_catches_a_relative_link():
    assert targets("[a](CONTRIBUTING.md) ![b](assets/x.gif)") == ["CONTRIBUTING.md", "assets/x.gif"]


RAW = "https://raw.githubusercontent.com/EspilonOrg/espilon-probe/main/"
# The label each protocol module of the client carries in the table.
LABELS = {"uart": "UART", "can": "CAN", "ble": "BLE GATT", "spi": "SPI flash", "jtag": "JTAG",
          "i2c": "I2C", "zigbee": "Zigbee", "subghz": "sub-GHz", "esp": "ESP32 eFuse and secure boot"}
# The Espilon Learn lab of each protocol; None: there is no lab yet, and the table says so.
LABS = {"UART": "lab-uart-bootloader", "CAN": "lab-can-uds-unlock", "BLE GATT": "lab-ble-smart-lock",
        "SPI flash": "lab-spi-flash-unlock", "JTAG": "lab-jtag-debug-unlock", "I2C": None,
        "Zigbee": "lab-zigbee-onoff", "sub-GHz": "lab-subghz-remote-replay",
        "ESP32 eFuse and secure boot": "lab-esp32-secure-boot"}
LAB_URL = "https://learn.espilon.net/learn/labs/"
STATUS_WORDS = ("validated on", "virtual only", "experimental")


def test_every_file_shown_from_the_repository_exists():
    shown = [t[len(RAW):] for t in targets(README) if t.startswith(RAW)]
    assert shown, "no image from the repository: the pattern is broken"
    missing = [rel for rel in shown if not (ROOT / rel).is_file()]
    assert not missing, missing


COLUMNS = {"lab": "Espilon lab", "backend": "Real backend", "status": "Status on real hardware"}


def protocol_rows(text):
    """{protocol: (lab cell, backend cell, status cell)} from the first protocol table of `text`,
    whose header names the protocol first, then the three columns of COLUMNS in any order."""
    lines = text[text.index("| Protocol |"):].split("\n\n", 1)[0].splitlines()
    rows = [[c.strip() for c in l.strip().strip("|").split("|")] for l in lines if l.startswith("|")]
    head = rows[0] if rows else []
    assert head[:1] == ["Protocol"] and sorted(head[1:]) == sorted(COLUMNS.values()), head
    at = {key: head.index(name) for key, name in COLUMNS.items()}
    return {r[0]: (r[at["lab"]], r[at["backend"]], r[at["status"]]) for r in rows[2:]}


def table_problems(text, backends):
    rows = protocol_rows(text)
    out = []
    if set(rows) != set(LABELS.values()):
        out.append(f"protocols differ: {set(rows) ^ set(LABELS.values())}")
    for name, (lab, backend, status) in rows.items():
        slug = LABS.get(name)
        want = "no lab yet" if slug is None else re.compile(r"\[[^\]]+\]\(" + re.escape(LAB_URL + slug)
                                                              + r"\)")
        if (lab != want) if isinstance(want, str) else not want.fullmatch(lab):
            out.append(f"{name}: lab {lab!r}")
        if not status.startswith(STATUS_WORDS):
            out.append(f"{name}: status {status!r} is not in the status words {STATUS_WORDS}")
        named = re.findall(r"`([^`]+)`", backend)
        if not named:
            if backend not in ("not yet", "virtual only, by design"):
                out.append(f"{name}: backend {backend!r}")
            continue
        if len(named) != 1 or named[0] not in backends or named[0] == "virtual":
            out.append(f"{name}: {backend} is not a real backend of the client")
            continue
        if (backends[named[0]][1] == "experimental") != ("experimental" in status):
            out.append(f"{name}: status {status!r} against {backends[named[0]][1]!r}")
    return out


def test_the_protocol_table_is_the_client_s_truth():
    from espilon_probe.cli import _BACKENDS
    shipped = {p.stem for p in (ROOT / "src" / "espilon_probe" / "protocols").glob("*.py")
               if p.stem != "__init__"}
    assert set(LABELS) == shipped, "a protocol module has no label here"
    assert table_problems(README, _BACKENDS) == []


@pytest.mark.parametrize("old,new,expect", [
    ("| experimental: never run on a real chip yet | `ftdi` |", "| validated | `ftdi` |", "status"),
    ("| `serial` |", "| a serial adapter |", "backend 'a serial adapter'"),
    ("| `serial` |", "| `virtual` |", "real backend"),
    ("| `socketcan` |", "| `kvaser` |", "real backend"),
    ("| I2C | virtual only; a real backend in 1.1 | not yet | no lab yet |\n", "", "protocols differ"),
    ("| not yet | no lab yet |", "| not yet | soon |", "lab"),
    ("lab-can-uds-unlock)", "lab-can-other)", "CAN: lab"),
    ("| validated on vcan, no physical adapter yet |", "| stable |", "status words"),
])
def test_the_table_checker_catches_a_wrong_row(old, new, expect):
    from espilon_probe.cli import _BACKENDS
    bad = README.replace(old, new, 1)
    assert bad != README, old
    assert any(expect in b for b in table_problems(bad, _BACKENDS))


def test_the_real_hardware_page_shows_the_same_table():
    page = (ROOT / "docs" / "hardware" / "index.md").read_text(encoding="utf-8")
    assert protocol_rows(page) == protocol_rows(README)
