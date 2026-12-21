"""No hardware address in the documentation: a tripwire on the MAC notation and the device names.

The hardware validation pages are written from real test sessions, whose transcripts carry the
MAC address of the board under test (in `/dev/serial/by-id/...` paths, scan results, BlueZ output)
and sometimes of devices nearby. None of it belongs on a public site. This test fails on any
string in MAC notation (six hex octets separated by `:` or `-`, any case) in a text file under
`docs/` or in README.md, except the documented placeholders below; on a `/dev/serial/by-id/` name
(it embeds the adapter's serial number, the MAC on an ESP32's native USB) other than `[masked]`,
`absent` or a placeholder (`...`, `<...>`); and on a daemon rendezvous file name
(`espilon-probe/<16 hex>.json`, a hash of the endpoint short enough to be brute-forced back).

What it does NOT cover, on purpose stated here rather than assumed: images (a PNG of a terminal is
not read; each one is checked by hand before it is added, see docs/hardware/validation.md), and
an address written without separators or split across lines. It is a tripwire on the usual
notation, not a proof that no identifier is present.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent

MAC = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}([:-]))(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
                 r"(?![0-9A-Fa-f])")

# Addresses that are not a device's: each one says where it comes from.
ALLOWED = {
    "00:DE:00:00:00:01",   # the toy lock of `probe demo` and espilon_probe.examples.toy_target (synthetic)
    "AA:BB:CC:DD:EE:FF",   # the usual placeholder, as in the Makefile's usage line
}

BYID = re.compile(r"by-id/(?!\[masked\]|absent\b|\.\.\.|<)[\w.:+-]+")
RENDEZVOUS = re.compile(r"espilon-probe/[0-9a-f]{16}\.json")

TEXT = {".md", ".txt", ".yml", ".yaml", ".html", ".css", ".js", ".svg", ".json", ".conf", ".tsv"}


def _files(root):
    docs = root / "docs"
    found = [p for p in docs.rglob("*") if p.is_file() and p.suffix.lower() in TEXT]
    readme = root / "README.md"
    return found + ([readme] if readme.is_file() else [])


def scan(root):
    """[(relative path, line number, address)] for every MAC-shaped string not in ALLOWED."""
    hits = []
    for path in _files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            for m in MAC.finditer(line):
                if m.group(0).upper().replace("-", ":") not in ALLOWED:
                    hits.append((path.relative_to(root).as_posix(), n, m.group(0)))
            for rx in (BYID, RENDEZVOUS):
                hits += [(path.relative_to(root).as_posix(), n, m.group(0))
                         for m in rx.finditer(line)]
    return hits


def test_no_hardware_address_in_the_docs():
    hits = scan(ROOT)
    assert not hits, "MAC-shaped strings in the docs (remove them, or add a documented " \
                     "placeholder to ALLOWED):\n" + "\n".join(f"  {p}:{n}: {a}" for p, n, a in hits)


def test_the_tripwire_fires_on_each_notation(tmp_path):
    docs = tmp_path / "docs" / "hardware"
    docs.mkdir(parents=True)
    (docs / "page.md").write_text(
        "board 98:a3:16:00:00:01 up\n"
        "by-id usb-Espressif_USB_JTAG_serial_debug_unit_98:A3:16:00:00:02-if00\n"
        "dash 98-A3-16-00-00-03\n"
        "toy 00:de:00:00:00:01 is allowed\n"
        "not a MAC: 98:A3:16-00:00:04, 98:A3:16:00:00, sha 98a316000005\n"
        "ok: by-id/[masked] by-id/absent by-id/... by-id/<adapter>\n"
        "leak: /dev/serial/by-id/usb-FTDI_FT232H_FT4ABCD-if00-port0\n"
        "rdv: run/espilon-probe/ba43706b53277208.json and espilon-probe/[masked].json\n",
        encoding="utf-8")
    (tmp_path / "docs" / "img.png").write_bytes(b"98:A3:16:00:00:06")     # not a text file
    (tmp_path / "README.md").write_text("peripheral AA:BB:CC:DD:EE:01\n", encoding="utf-8")
    assert scan(tmp_path) == [
        ("docs/hardware/page.md", 1, "98:a3:16:00:00:01"),
        ("docs/hardware/page.md", 2, "98:A3:16:00:00:02"),
        ("docs/hardware/page.md", 3, "98-A3-16-00-00-03"),
        ("docs/hardware/page.md", 7, "by-id/usb-FTDI_FT232H_FT4ABCD-if00-port0"),
        ("docs/hardware/page.md", 8, "espilon-probe/ba43706b53277208.json"),
        ("README.md", 1, "AA:BB:CC:DD:EE:01"),
    ]
