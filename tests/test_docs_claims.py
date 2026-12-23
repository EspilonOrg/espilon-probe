"""What the pages promise stays within what was proven.

The pages that state platform support (Install in both languages, the FAQ, the Roadmap) and the
home page must say the same thing, and no more than the validation record holds. This test
refuses:

  - a platform page that calls macOS anything but "not validated yet" (French: "pas encore
    validé"), or that tells Windows users to use Linux;
  - a Windows sentence that says "validated on", or names a USB-UART adapter without saying it is
    not validated yet: COM ports and the console ran on a virtual machine and in CI, no real
    adapter has run on Windows (1.0.0);
  - a Windows row on the Install pages without the labs, `probe demo`, the `virtual` backend, COM
    ports, `uart console` and the adapters not validated yet;
  - a home page card about a protocol with no status line that links to Real hardware, or a lead
    sentence that promises the real device for every protocol;
  - a lab box (home, UART) that does not name the probe tutorial lab first, then the UART
    bootloader lab;
  - the Install pages without their troubleshooting anchor (`#troubleshooting`, `#depannage`),
    which the labs link to.
"""

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
TUTORIAL = "https://learn.espilon.net/learn/labs/lab-probe-tutorial"
UART_LAB = "https://learn.espilon.net/learn/labs/lab-uart-bootloader"


def read(rel):
    return (DOCS / rel).read_text(encoding="utf-8")


def sentences_about(text, word):
    """Every table row or sentence of `text` that names `word`."""
    parts = re.split(r"(?<=[.!?])\s+|\n(?=\|)", text)
    return [p for p in parts if word in p]


@pytest.mark.parametrize("rel,phrase", [
    ("getting-started/install.md", "not validated yet"),
    ("getting-started/install.fr.md", "pas encore validé"),
    ("faq.md", "not validated yet"),
    ("roadmap.md", "not validated yet"),
])
def test_macos_is_said_not_validated(rel, phrase):
    text = read(rel)
    if rel.startswith("getting-started/install"):
        # The install commands say "on Linux or macOS"; the claim is the Platforms row.
        found = [l for l in text.splitlines() if l.startswith("| macOS")]
    else:
        found = sentences_about(text, "macOS")
    assert found, rel
    assert all(phrase in s for s in found), (rel, found)


@pytest.mark.parametrize("rel", ["getting-started/install.md", "getting-started/install.fr.md",
                                 "faq.md", "roadmap.md"])
def test_windows_is_neither_overclaimed_nor_sent_to_linux(rel):
    text = read(rel)
    assert not re.search(r"use Linux|utilisez Linux", text), rel
    found = sentences_about(text, "Windows")
    assert found, rel
    for s in found:
        assert not re.search(r"validated on|validé sur", s), (rel, s)
        if re.search(r"adapter|adaptateur", s):
            assert re.search(r"not validated yet|pas encore validé", s), (rel, s)


@pytest.mark.parametrize("rel", ["getting-started/install.md", "getting-started/install.fr.md"])
def test_the_windows_row_names_labs_demo_and_virtual(rel):
    row = next(l for l in read(rel).splitlines() if l.startswith("| Windows"))
    assert "probe demo" in row and "`virtual`" in row and re.search(r"labs", row), row
    assert "COM" in row and "`uart console`" in row and "Windows Server 2022" in row, row
    assert re.search(r"USB-UART adapters not validated yet|adaptateurs USB-UART réels pas encore "
                     r"validés", row), row


def test_the_windows_check_sees_an_overclaim():
    bad = "Windows: COM ports validated on a USB-UART adapter."
    assert any(re.search(r"validated on", s) for s in sentences_about(bad, "Windows"))
    unsaid = "Windows (PowerShell) drives a real USB-UART adapter."
    assert not re.search(r"not validated yet", sentences_about(unsaid, "Windows")[0])


@pytest.mark.parametrize("rel,anchor", [("getting-started/install.md", "## Troubleshooting\n"),
                                        ("getting-started/install.fr.md", "{#depannage}")])
def test_the_install_pages_keep_their_troubleshooting_anchor(rel, anchor):
    text = read(rel)
    assert anchor in text
    for error in ("ensurepip is not available", "running scripts is disabled on this system",
                  "sudo apt install python3-venv", "Set-ExecutionPolicy -Scope Process"):
        assert error in text, (rel, error)


def _cards(text):
    return re.findall(r'<div class="esp-case" markdown>(.*?)</div>', text, re.S)


@pytest.mark.parametrize("rel,label", [("index.md", "[Real hardware]"),
                                       ("index.fr.md", "[Matériel réel]")])
def test_every_protocol_card_on_the_home_page_states_its_real_hardware(rel, label):
    cards = _cards(read(rel))
    assert len(cards) == 6, len(cards)
    for card in cards:
        if "protocols/" in card:
            assert label + "(hardware/index.md#what-runs-on-real-hardware)" in card, card[:80]


@pytest.mark.parametrize("rel,real,can", [
    ("index.md", "for UART and BLE, the real one", "CAN through SocketCAN (validated on vcan)"),
    ("index.fr.md", "pour l'UART et le BLE, sur le vrai", "pour le CAN par SocketCAN (validé sur vcan)"),
])
def test_the_lead_promises_the_real_device_only_where_there_is_one(rel, real, can):
    # CAN has run on the kernel's vcan only, no physical adapter: the lead says so, as Real
    # hardware does, and does not list CAN with the protocols validated on a real device.
    lead = " ".join(re.search(r'<p class="esp-lead">(.*?)</p>', read(rel), re.S).group(1).split())
    assert real in lead and can in lead, lead
    assert "UART, CAN" not in lead and "UART, le CAN" not in lead, lead


def test_the_changelog_promises_real_can_hardware_nowhere():
    text = " ".join((ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split())
    assert "for UART and BLE, real hardware, and CAN through SocketCAN (validated on vcan)" in text
    assert "UART, CAN and BLE, real hardware" not in text


@pytest.mark.parametrize("rel", ["index.md", "index.fr.md", "protocols/uart.md"])
def test_the_lab_box_starts_with_the_probe_tutorial(rel):
    text = read(rel)
    assert TUTORIAL in text and UART_LAB in text, rel
    assert text.index(TUTORIAL) < text.index(UART_LAB), rel


FR_PAGES = ["index.fr.md", "getting-started/install.fr.md", "getting-started/first-target.fr.md",
            "getting-started/shell.fr.md"]


def fr_plain_spaces(text):
    """Prose lines of a French page with an ordinary space before `:`, `;`, `!` or `?` (French
    typography wants a no-break space there, or the sign can start a line). Code blocks, inline
    code and the front matter are skipped."""
    found, fence, lines = [], False, text.split("\n")
    start = lines.index("---", 1) + 1 if lines and lines[0] == "---" else 0
    for n, line in enumerate(lines[start:], start + 1):
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        prose = re.sub(r"`[^`]*`", "x", line)
        if not fence and re.search(r" [:;!?](\s|$)", prose):
            found.append((n, line))
    return found


@pytest.mark.parametrize("rel", FR_PAGES)
def test_french_punctuation_keeps_its_no_break_space(rel):
    assert fr_plain_spaces(read(rel)) == []


def test_the_punctuation_check_sees_a_plain_space():
    assert fr_plain_spaces("Un mot : un autre ; `a : b`") == [(1, "Un mot : un autre ; `a : b`")]
    assert fr_plain_spaces("Un mot\u202f: `a : b`") == []
