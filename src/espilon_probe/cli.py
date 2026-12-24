"""probe CLI - parse, select a backend, dispatch verbs, print results.

Target selection:
  - default backend `virtual`, reading the target endpoint from ESP_PROBE (tcp://host:port)
  - `--backend serial|socketcan|hci|ftdi` selects a real adapter (see _BACKENDS for each status)

Core verbs: info, scan, sniff, inject, replay
Protocol verbs: gatt (BLE), can, uart, jtag, spi, i2c, esp, subghz

Exit codes: 0 success, 1 the operation failed, 2 usage error. Every failure is one `probe: ...`
line on stderr; PROBE_DEBUG=1 lets the traceback through for support.
"""

from __future__ import annotations

import argparse
import errno
import math
import os
import stat
import struct
import sys
import warnings

from . import __version__, config
from .core import platforms, wire
from .core.backend import UART_READ_IDLE_GAP, UART_READ_TIMEOUT_DEFAULT
from .core.errors import ConnectionClosed, ProbeError, UsageError
from .core.render import escape_controls, escape_unencodable_output, safe_text as _txt


# The backends that ship, in the order `--help` and the unknown-backend error list them. Each entry
# is (factory, status). A backend that is planned but not shipped is NOT here: naming one is an
# unknown backend (exit 2), and it is listed in the docs' roadmap, never in `--help`.
# "experimental" means not yet validated on real hardware with a recorded trace (the hardware
# validation protocol decides each status); it prints a stderr line when it opens and shows in
# `probe info`. The factories import lazily so the client core stays stdlib-only.
def _open_virtual(target, baud, verb):
    from .backends.virtual import VirtualBackend
    return VirtualBackend(target, baud=baud)


def _open_serial(target, baud, verb):
    from .backends.serial import SerialBackend
    return SerialBackend(target, baud=baud)


def _open_socketcan(target, baud, verb):
    from .backends.socketcan import CanBackend
    return CanBackend(target, baud=baud)


def _open_hci(target, baud, verb):
    # The real BLE leg: a loopback launcher that spawns the `probe-bridge --medium hci` daemon
    # (bleak over BlueZ, behind the `[hci]` extra) and holds ONE persistent BLE connection to the
    # peripheral across the per-verb `probe gatt` processes (docs/design/ble-gatt.md
    # sections 2, 4.3). bleak is imported LAZILY inside the medium, so selecting hci without the
    # extra fails with one clear line; the client core stays stdlib-only.
    from .backends.hci import HciBackend
    return HciBackend(target, baud=baud)


def _open_ftdi(target, baud, verb):
    # The real SPI leg: a loopback launcher that spawns the `probe-bridge --medium ftdi-spi` daemon
    # (pyftdi over an FT232H/FT2232H, behind the `[ftdi]` extra) and holds the adapter across the
    # per-verb `probe spi` processes (docs/design/real-bus-backends.md sections 1-2). pyftdi is
    # imported LAZILY inside the medium, so selecting ftdi without the extra fails with one clear
    # line; the client core stays stdlib-only. `verb` picks SPI vs I2C mode (the operator already
    # typed the verb group; no --mode flag).
    from .backends.ftdi import FtdiBackend, _ftdi_mode
    return FtdiBackend(target, baud=baud, mode=_ftdi_mode(verb))


_BACKENDS = {
    "virtual": (_open_virtual, "stable"),
    "serial": (_open_serial, "stable"),
    "socketcan": (_open_socketcan, "stable"),
    "hci": (_open_hci, "stable"),
    "ftdi": (_open_ftdi, "experimental"),     # FT232H SPI read path, never run on a real chip yet
}

# Where an experimental backend points the operator for its current limits: its page on the
# documentation site, docs/hardware/<backend>.md in this repository (tests/test_docs_links_from_code.py
# holds the two together).
_DOCS_URL = "https://probe.espilon.net/"
_EXPERIMENTAL_DOC = _DOCS_URL + "hardware/{backend}/"

# Protocols whose `scan` is one bus enumerate (scan-chain, JEDEC id, address sweep) routed through
# op(): a listen window, an early stop or a radio band mean nothing there.
_ENUMERATE_SCAN = ("jtag", "spi", "i2c")


def _backend_help() -> str:
    names = [n + (" (experimental)" if st == "experimental" else "") for n, (_, st) in
             _BACKENDS.items()]
    names[0] += " (default)"
    return (" | ".join(names) + "; without this flag, $ESP_PROBE_BACKEND, then the one "
            "`probe use` stored")


_CS_HELP = ("chip-select (0 when not given; another one only when the target lists it in "
            "`probe info`)")


# The metavars of the options whose value is a file name (a capture, a frame, an image). Such a value
# may hold bytes that are not UTF-8 (a POSIX file name may be any bytes, and Python opens it as
# given), so `_refuse_non_utf8` lets it through; every other argument is text probe sends, stores
# or resolves. Marked on the action itself (`_mark_file_options`), not by dest: `--write` is a file
# for `sniff` and a hex value for `spi reg`.
_FILE_METAVARS = frozenset({"PCAP", "FRAME", "BIN"})


def _describe_subcommands(parser: argparse.ArgumentParser) -> None:
    """`probe <verb> -h` says what the verb does: each sub-command's description is the help line
    its parent lists, plus where the global options go, unless it has its own description."""
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            helps = {c.dest: c.help for c in a._choices_actions}
            for name, sub in a.choices.items():
                if sub.description is None and helps.get(name):
                    sub.description = helps[name]
                    if sub.prog.startswith("probe ") and name not in ("use", "wizard", "demo", "shell"):
                        sub.epilog = ("--backend, --target and --baud go before the verb: probe "
                                      "--backend serial --target /dev/ttyUSB0 "
                                      f"{sub.prog[len('probe '):]} ...")
                _describe_subcommands(sub)


def _mark_file_options(parser: argparse.ArgumentParser) -> None:
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            for sub in a.choices.values():
                _mark_file_options(sub)
        elif a.metavar in _FILE_METAVARS:
            a.probe_file = True


def _doc_default(action: argparse.Action, value: str) -> argparse.Action:
    """The value an option takes when it is not given, for the CLI reference's Default column
    (scripts/gen_cli_ref.py), where argparse's own default is None on purpose."""
    action.doc_default = value
    return action


def _add_radio_args(p: argparse.ArgumentParser) -> None:
    """sub-GHz radio params that extend the core verbs (rather than adding new ones).

    `--freq` accepts 433.92M / 868.3M / a raw Hz int; `--mod` in {ook, ask, 2fsk, gfsk};
    `--rate` is the symbol rate. On any other protocol they are a usage error, never ignored.
    """
    p.add_argument("--freq", help="sub-GHz centre frequency: 433.92M, 868.3M or a number of Hz")
    p.add_argument("--mod", help="sub-GHz modulation: ook, ask, 2fsk or gfsk")
    p.add_argument("--rate", type=int, help="sub-GHz symbol rate in baud (without it, the "
                                            "band's usual rate)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="probe", description="One CLI for the physical layer.",
        epilog="exit status: 0 success, 1 the operation failed, 2 usage error")
    p.add_argument("--version", action="version",
                   version=f"espilon-probe {__version__} (wire protocol {wire.PROTO_VERSION})")
    # These three default to a None SENTINEL so the config layer can sit BETWEEN env and the
    # built-in default (resolved in _resolve_config_defaults). A None here means "the user did not
    # pass the flag"; with no config file the resolved values are byte-identical to the historical
    # env-or-default behaviour (the regression contract).
    _doc_default(p.add_argument("--backend", default=None, help=_backend_help()), "virtual")
    p.add_argument("--target", default=None,
                   help="what the backend talks to: a device (/dev/ttyUSB0, COM3, can0), an "
                        "address, or tcp://host:port for virtual; without this flag, "
                        "$ESP_PROBE_TARGET, then the one `probe use` stored, then $ESP_PROBE for "
                        "virtual")
    p.add_argument("--baud", type=int, default=None,
                   help="UART line rate in baud (or the one `probe use` stored). `--backend "
                        "serial` always sets a rate: this one, else 115200. A tcp:// target gets "
                        "it only when given, and keeps its own rate otherwise. A wrong rate reads "
                        "as garbage on a real line, and the virtual targets do the same.")
    p.add_argument("--spi-hz", default=None, metavar="HZ",
                   help="SPI clock of a real SPI adapter (1M, 500k, 4000000), sent when "
                        "connecting; SPI only")
    sub = p.add_subparsers(dest="verb", required=False)

    u = sub.add_parser("use", help="remember a default backend, target, line rate and scan "
                                   "window (writes the config file only, connects to nothing)")
    u.add_argument("use_backend", nargs="?", metavar="BACKEND", choices=list(_BACKENDS),
                   help="backend to remember (leave it out to set only --target, --baud or "
                        "--scan-secs)")
    u.add_argument("--target", dest="use_target", metavar="ENDPOINT", help="target to remember")
    u.add_argument("--baud", dest="use_baud", metavar="BAUD", type=int,
                   help="UART line rate to remember")
    u.add_argument("--scan-secs", dest="use_scan_secs", metavar="SECONDS", type=float,
                   help="scan window, in seconds, to remember")
    ug = u.add_mutually_exclusive_group()
    ug.add_argument("--show", dest="use_show", action="store_true",
                    help="print where the config file is, what it holds, and the value each "
                         "setting takes with where that value comes from")
    ug.add_argument("--clear", dest="use_clear", action="store_true",
                    help="delete the config file (nothing to do when there is none)")

    sub.add_parser("wizard", help="a guided menu (needs a terminal)")
    sh = sub.add_parser("shell", help="a prompt that keeps the lab between commands: connect once, "
                                      "then `read 0x0003` (needs a terminal)")
    sh.add_argument("address", nargs="?", metavar="ADDRESS",
                    help="the lab to connect to, as its page shows it (default: $ESP_PROBE when it is "
                         "set; `connect` changes it later)")

    sub.add_parser("demo", help="a short tour against a toy target bundled with probe (no "
                                "hardware, nothing to set up)")

    sub.add_parser("info", help="show the backend, the protocol, its channels, the verbs the "
                                "target serves, the server's name and its meta annotations")
    sub.add_parser("release", help="stop the bridge probe started for --target (serial, "
                                   "socketcan, hci, ftdi), so another tool (esptool, the Arduino "
                                   "IDE) can open the device now instead of after the bridge's "
                                   "idle timeout; a bridge busy with another probe command is "
                                   "left running (exit 1)")
    scn = sub.add_parser("scan", help="list what is on the bus or in the air")
    scn.add_argument("--band", help="sub-GHz: the ISM band to sweep (433, 868 or 915)")
    scn.add_argument("-t", "--seconds", type=float,
                     help="how long to listen, in seconds, on BLE, CAN and the other packet "
                          "protocols: this flag, else $ESP_PROBE_SCAN_SECS, else the protocol's "
                          "own window. `-t 2` is a quick look, `-t 15` collects rotating "
                          "addresses. JTAG, SPI and I2C scans answer at once and ignore it.")
    scn.add_argument("-c", "--count", type=int,
                     help="stop as soon as this many different devices are seen (the -t window "
                          "still ends the scan)")

    sn = sub.add_parser("sniff",
                        help="capture frames to a pcap file (stops after -c frames or -t "
                             "seconds, 30 s when neither is given)")
    sn.add_argument("-w", "--write", required=True, metavar="PCAP",
                    help="pcap file to write (in the protocol's link type)")
    sn.add_argument("-c", "--count", type=int,
                    help="stop after this many frames (with -c alone, wait at most 60 s for "
                         "them)")
    sn.add_argument("-t", "--seconds", type=float,
                    help="stop after this many seconds (30 when neither -c nor -t is given)")
    sn.add_argument("--channel", type=int,
                    help="capture on this channel (one of those `probe info` lists; refused on "
                         "a protocol without channels)")
    _add_radio_args(sn)

    inj = sub.add_parser("inject", help="send one raw frame")
    g = inj.add_mutually_exclusive_group(required=True)
    g.add_argument("--hex", help="the whole frame as hex, in the protocol's wire format (a CAN "
                                 "frame is the 16-byte SocketCAN struct, can_id little-endian)")
    g.add_argument("-r", "--read", metavar="FRAME",
                   help="read the frame from a raw binary file (its bytes as they are, not a "
                        "pcap)")
    inj.add_argument("--channel", type=int, help="channel to send on (protocols that have "
                                                 "channels)")
    _add_radio_args(inj)

    rp = sub.add_parser("replay", help="send again the frames of a pcap (pick them first with "
                                       "tshark -F pcap -w)")
    rp.add_argument("-r", "--read", required=True, metavar="PCAP",
                    help="classic pcap to replay (pcapng is refused: convert or filter it "
                         "first with tshark -F pcap -w)")
    rp.add_argument("--can-id-order", choices=["be", "le"],
                    help="CAN only: how the capture stores identifiers. be: network order, as "
                         "link type 227 requires; le: little-endian, as probe wrote before "
                         "1.0.0rc1. Without it, a capture that reads as little-endian is refused")
    _add_radio_args(rp)

    gt = sub.add_parser("gatt", help="read and write the characteristics of a BLE device")
    gs = gt.add_subparsers(dest="gatt_cmd", required=True)
    gs.add_parser("enum", help="list the services and characteristics")
    gr = gs.add_parser("read", help="read a characteristic")
    gr.add_argument("handle", help="handle (0x0011) or UUID")
    gw = gs.add_parser("write", help="write a characteristic")
    gw.add_argument("handle", help="handle (0x0014) or UUID (fff2)")
    gw.add_argument("value", help="value in hex (01)")
    gw.add_argument("--no-response", action="store_true",
                    help="write without response (an ATT Write Command) instead of a Write "
                         "Request the device acknowledges")

    cn = sub.add_parser("can", help="send and capture CAN frames")
    cs = cn.add_subparsers(dest="can_cmd", required=True)
    csend = cs.add_parser("send", help="send a CAN frame")
    csend.add_argument("id", help="arbitration ID (0x7DF)")
    csend.add_argument("data", help="payload in hex (0201)")
    cdump = cs.add_parser("dump", help="capture CAN frames to a pcap file")
    cdump.add_argument("-w", "--write", required=True, metavar="PCAP",
                       help="pcap file to write (link type 227, SocketCAN)")
    cdump.add_argument("-c", "--count", type=int,
                       help="stop after this many frames (with -c alone, wait at most 60 s for "
                            "them)")
    cdump.add_argument("-t", "--seconds", type=float,
                       help="stop after this many seconds (30 when neither -c nor -t is given)")

    ut = sub.add_parser("uart", help="read, write and drive a serial console")
    us = ut.add_subparsers(dest="uart_cmd", required=True)
    uw = us.add_parser("write", help="send text as it is, with no line ending")
    uw.add_argument("data", help="text to send")
    ur = us.add_parser("read", help="print what the device sends")
    ur.add_argument("-t", "--timeout", type=_float_as_typed, default=UART_READ_TIMEOUT_DEFAULT,
                    help="seconds to wait for the first byte, then read until the line has been "
                         "quiet for 0.1 s (default %(default)s; 0 waits only those 0.1 s)")
    uc = us.add_parser("console",
                       help="an interactive terminal on the line, like screen or picocom. F12 or "
                            "Ctrl-] leaves it; Ctrl-C and Ctrl-D go to the device, not to your shell. "
                            "Needs a terminal.")
    uc.add_argument("--local-echo", action="store_true",
                    help="also show what you type, for a device that does not echo it (on one "
                         "that does, every key shows twice)")
    uc.add_argument("--eol", choices=["cr", "lf", "crlf"], default="cr",
                    help="what Enter sends: cr (as typed), lf or crlf")
    uc.add_argument("--replay-buffer", action="store_true",
                    help="first print what the device sent before you attached (dropped "
                         "otherwise, as screen would not see it)")
    usnd = us.add_parser("send",
                         help="send a line and print the answer, both on one connection, so the "
                              "answer belongs to this command (the form for scripts)")
    usnd.add_argument("text", help="text to send (UTF-8); the --eol line ending is added")
    usnd.add_argument("-t", "--timeout", type=_float_as_typed, default=UART_READ_TIMEOUT_DEFAULT,
                      help="seconds to wait for the first byte of the answer, then read until "
                           "the line has been quiet for 0.1 s (default %(default)s). 0 waits only "
                           "those 0.1 s: a slower answer is left for the next read or send")
    usnd.add_argument("--eol", choices=["cr", "lf", "crlf"], default="cr",
                      help="line ending added to the text: cr, lf or crlf")
    usnd.add_argument("--expect", metavar="REGEX",
                      help="exit 0 only when the answer matches this regular expression, "
                           "else 1")
    usnd.add_argument("--no-read", action="store_true",
                      help="send only, read and print nothing (the line ending is still added). "
                           "The answer is left to the next uart read: probe-bridge keeps it while "
                           "it runs; another server only if it keeps output between connections")

    jt = sub.add_parser("jtag", help="drive a JTAG TAP: the scan chain, the core, memory")
    js = jt.add_subparsers(dest="jtag_cmd", required=True)
    js.add_parser("scan-chain", help="list the TAPs of the scan chain and their IDCODEs")
    ji = js.add_parser("idcode", help="read a TAP's IDCODE")
    ji.add_argument("--tap", type=int, default=0, help="TAP index in the scan chain (default 0)")
    jh = js.add_parser("halt", help="halt the core")
    jh.add_argument("--tap", type=int, default=0, help="TAP index in the scan chain (default 0)")
    jr = js.add_parser("resume", help="resume the core")
    jr.add_argument("--tap", type=int, default=0, help="TAP index in the scan chain (default 0)")
    jr.add_argument("--addr", help="resume at address (hex or int)")
    jrd = js.add_parser("read", help="read memory words")
    jrd.add_argument("--addr", required=True, help="address (hex or int)")
    jrd.add_argument("--words", type=int, default=1, help="how many 32-bit words to read")
    jw = js.add_parser("write", help="write a memory word")
    jw.add_argument("--addr", required=True, help="address (hex or int)")
    jw.add_argument("--word", required=True, help="value (hex or int)")
    jrg = js.add_parser("reg", help="read CPU register(s)")
    jrg.add_argument("--name", help="register name (leave it out for all of them)")
    jd = js.add_parser("dump", help="dump a memory range to a raw binary image")
    jd.add_argument("--addr", required=True, help="start address (hex or int)")
    jd.add_argument("--len", required=True, help="length in bytes (hex or int)")
    jd.add_argument("-w", "--write", required=True, metavar="BIN",
                    help="file to write the raw image to")
    jd.add_argument("--pcap", metavar="PCAP", help="also write the transactions to this pcap")

    sp = sub.add_parser("spi", help="talk to an SPI device as the master: ID, read, write, dump")
    sps = sp.add_subparsers(dest="spi_cmd", required=True)
    spi_id = sps.add_parser("id", help="read the JEDEC ID (RDID)")
    _doc_default(spi_id.add_argument("--cs", type=int, default=None, help=_CS_HELP), "0")
    spr = sps.add_parser("read", help="read bytes from the device")
    spr.add_argument("--addr", required=True, help="address (hex or int)")
    spr.add_argument("--len", required=True, help="length in bytes (hex or int)")
    _doc_default(spr.add_argument("--cs", type=int, default=None, help=_CS_HELP), "0")
    spw = sps.add_parser("write", help="write bytes to the device (page program)")
    spw.add_argument("--addr", required=True, help="address (hex or int)")
    spw.add_argument("--hex", required=True, help="hex payload")
    _doc_default(spw.add_argument("--cs", type=int, default=None, help=_CS_HELP), "0")
    spg = sps.add_parser("reg", help="read or write a named register")
    spg.add_argument("name", help="register name; each target has its own, often status, status2 or "
                                 "security, and wren to arm a write")
    spgx = spg.add_mutually_exclusive_group()
    spgx.add_argument("--read", action="store_true", help="read the register (the default)")
    spgx.add_argument("--write", metavar="HEX", help="write the register with a hex value")
    _doc_default(spg.add_argument("--cs", type=int, default=None, help=_CS_HELP), "0")
    spx = sps.add_parser("xfer", help="one raw transaction: clock bytes out on MOSI, print what "
                                      "came back on MISO")
    spx.add_argument("--hex", required=True, help="bytes to send on MOSI, in hex")
    _doc_default(spx.add_argument("--cs", type=int, default=None, help=_CS_HELP), "0")
    spd = sps.add_parser("dump", help="dump a flash range to a raw image file")
    spd.add_argument("--addr", default="0", help="start address (hex or int, default 0)")
    spd.add_argument("--len", required=True, help="length in bytes (hex or int)")
    _doc_default(spd.add_argument("--cs", type=int, default=None, help=_CS_HELP), "0")
    spd.add_argument("-w", "--write", required=True, metavar="BIN",
                     help="file to write the raw image to")
    spd.add_argument("--pcap", metavar="PCAP", help="also write the transactions to this pcap")

    ic = sub.add_parser("i2c", help="talk to I2C devices as the master: scan, read, write, dump")
    ics = ic.add_subparsers(dest="i2c_cmd", required=True)
    ics.add_parser("scan", help="list the 7-bit addresses that answer on the bus")
    icr = ics.add_parser("read", help="read bytes from a device, at a register if given")
    icr.add_argument("--addr", required=True, help="7-bit slave address (hex or int)")
    icr.add_argument("--reg", help="register/memory pointer to read from (hex or int)")
    icr.add_argument("-n", "--len", required=True, help="number of bytes to read (hex or int)")
    icw = ics.add_parser("write", help="write bytes to a device, at a register if given")
    icw.add_argument("--addr", required=True, help="7-bit slave address (hex or int)")
    icw.add_argument("--reg", help="register/memory pointer to write at (hex or int)")
    icw.add_argument("--hex", required=True, help="hex payload")
    icg = ics.add_parser("reg", help="read or write a named register")
    icg.add_argument("name", help="register name; each target has its own, often config")
    icgx = icg.add_mutually_exclusive_group()
    icgx.add_argument("--read", action="store_true", help="read the register (the default)")
    icgx.add_argument("--write", metavar="HEX", help="write the register with a hex value")
    icd = ics.add_parser("dump", help="dump a whole EEPROM to a raw image file")
    icd.add_argument("--addr", required=True, help="7-bit slave address (hex or int)")
    icd.add_argument("--reg", default="0", help="start register/memory pointer (hex or int, default 0)")
    icd.add_argument("--size", help="bytes to read (hex or decimal; without it, the size the "
                                    "target gives for that address)")
    icd.add_argument("-w", "--write", required=True, metavar="BIN",
                     help="file to write the raw image to")
    icd.add_argument("--pcap", metavar="PCAP", help="also write the transactions to this pcap")

    ep = sub.add_parser("esp", help="ESP32 eFuses, secure boot and flash encryption (read the "
                                    "boot banner with `probe uart read`)")
    eps = ep.add_subparsers(dest="esp_cmd", required=True)
    eps.add_parser("summary", help="show the eFuses, key blocks, flash and boot state")
    ebk = eps.add_parser("burn-key", help="burn a key block (write-once)")
    ebk.add_argument("block", help="key block (key0..key5)")
    ebk.add_argument("purpose", help="key purpose (xts_aes_128, secure_boot_digest0)")
    ebkd = ebk.add_mutually_exclusive_group(required=True)
    ebkd.add_argument("--data", help="the key or digest in hex (made off the device)")
    ebkd.add_argument("--data-file", metavar="BIN",
                      help="read the key or digest from this file, as raw bytes (what espsecure "
                           "writes), instead of --data")
    ebe = eps.add_parser("burn-efuse", help="burn a named eFuse field (bits only go from 0 to 1, "
                                            "for good)")
    ebe.add_argument("field", help="eFuse field (SECURE_BOOT_EN, SPI_BOOT_CRYPT_CNT)")
    ebe.add_argument("value", help="value, decimal or 0x hex; a bit only goes from 0 to 1")
    erp = eps.add_parser("read-protect", help="set RD_DIS on a key block, so it reads back as "
                                              "zeros")
    erp.add_argument("block", help="key block (key0..key5)")
    ewf = eps.add_parser("write-flash", help="write an image to a flash region")
    ewf.add_argument("--encrypt", action="store_true", help="have the chip encrypt it as it is "
                                                            "written")
    ewf.add_argument("region", help="flash region (bootloader, app, nvs)")
    ewf.add_argument("data", nargs="?",
                     help="the image in hex (built, signed or encrypted off the device); leave it "
                          "out with --data-file")
    ewf.add_argument("--data-file", metavar="BIN",
                     help="read the image from this file, as raw bytes, instead of hex on the "
                          "command line (up to about 4 MiB, one wire message)")
    erf = eps.add_parser("read-flash", help="read a flash region back")
    erf.add_argument("region", help="flash region (bootloader, app, nvs)")
    eps.add_parser("reboot", help="reboot: the boot checks run again and the banner is printed "
                                  "again")

    sg = sub.add_parser("subghz", help="sub-GHz radio: the bands, and a guess at a capture's "
                                       "modulation")
    sgs = sg.add_subparsers(dest="subghz_cmd", required=True)
    sgd = sgs.add_parser("demod", help="guess the modulation and bit rate of a capture (a hint, "
                                       "not a decoder)")
    sgd.add_argument("-r", "--read", metavar="PCAP", help="capture to analyse")
    sgs.add_parser("bands", help="list the ISM bands")
    _mark_file_options(p)
    _describe_subcommands(p)
    return p


def _backend_status(name: str, source: str = "flag") -> str:
    """The registry status of a backend name, or a usage error naming the ones that ship. When the
    name came from the environment or the `probe use` config file (an old config may still name a
    backend that was never shipped), the error says where it came from and how to fix it."""
    entry = _BACKENDS.get(name)
    if entry is None:
        available = ", ".join(_BACKENDS)
        shown = _txt(name, limit=40)
        if source == "env":
            raise UsageError(f"unknown backend '{shown}' from $ESP_PROBE_BACKEND "
                             f"(available: {available})")
        if source == "config":
            raise UsageError(f"unknown backend '{shown}' from {config.config_path()} "
                             f"(available: {available}; fix it with 'probe use BACKEND' or "
                             "'probe use --clear')")
        raise UsageError(f"unknown backend '{shown}' (available: {available})")
    return entry[1]


# Verbs a backend can serve, when it cannot serve them all. The FT232H backend ships the SPI read
# path only: any other verb group would spawn an adapter daemon for a medium that does not exist.
_BACKEND_VERBS = {"ftdi": ("info", "scan", "spi")}


def _make_backend(name: str, target: str | None, baud: int | None = None,
                  verb: str | None = None):
    _backend_status(name)
    refusal = platforms.backend_refusal(name)
    if refusal is not None:
        raise ProbeError(refusal)
    allowed = _BACKEND_VERBS.get(name)
    if allowed is not None and verb not in (None, "release") and verb not in allowed:
        raise UsageError(f"backend '{name}' serves {', '.join(allowed)} only; "
                         f"'{verb}' is not available on it")
    return _BACKENDS[name][0](target, baud, verb)


def _parse_hz(text: str) -> int:
    """Parse `--spi-hz`: an integer in Hz with an optional k/M suffix (500k, 1M, 1.5M, 4000000).
    Anything else, or a value outside 1 Hz..100 MHz, is a usage error, never a guessed clock."""
    s = str(text).strip().lower()
    mult = {"k": 1_000, "m": 1_000_000}.get(s[-1:], 1)
    if mult != 1:
        s = s[:-1]
    if not s or not all(c.isdigit() or c == "." for c in s) or s.count(".") > 1 or s == ".":
        raise UsageError(f"invalid --spi-hz {text!r} (expected Hz, e.g. 1M, 500k or 4000000)")
    hz = int(round(float(s) * mult))
    if not 1 <= hz <= 100_000_000:
        raise UsageError(f"--spi-hz {text!r} is out of range (1 Hz .. 100 MHz)")
    return hz


def _parse_int(text: str, what: str = "value") -> int:
    """Parse an operator-supplied integer (accepts 0x.. hex or decimal), failing clean.

    A malformed numeric argument is a `ProbeError` (rendered `probe: ...`), never a traceback;
    these are addresses/words/lengths only the protocol layer can judge."""
    try:
        return int(str(text), 0)
    except (ValueError, TypeError):
        raise UsageError(f"invalid {what} {_txt(text, limit=40)} "
                         "(expected an int, e.g. 0x20000000 or 12)")


def _parse_hex(text: str, what: str = "hex") -> bytes:
    """Parse an operator-supplied hex string to bytes, failing clean.

    Malformed operator hex (`probe inject --hex zz`, `probe spi write --hex zz`) is a
    `ProbeError` rendered `probe: invalid hex ...`, matching the address-error wording, never
    the bare `non-hexadecimal number found in fromhex()` text from `bytes.fromhex`."""
    try:
        return bytes.fromhex(str(text))
    except (ValueError, TypeError):
        raise UsageError(f"invalid {what} {_txt(text, limit=40)} "
                         "(expected hex bytes, e.g. 0201 or deadbeef)")


def _hex_value(text: str, what: str = "hex") -> str:
    """Normalize an operator hex value: accept an optional `0x`/`0X` prefix, validate, return the
    bare hex string.

    Mirrors how `_parse_int` accepts `0x..`, so the `spi` hex-payload args are consistent with
    `jtag write --word` (a beginner who types `0x00` is no longer rejected). Bare hex keeps
    working unchanged: a hex string can never itself start with `0x` (`x` is not a hex digit), so
    stripping the prefix is unambiguous and never eats a valid payload. Genuinely-invalid hex is
    refused exactly as `_parse_hex` would (`ProbeError`, never a raw `fromhex` traceback).

    An EMPTY payload is refused: a bare `""`, a lone `0x`/`0X` prefix, or a value that decodes to
    zero bytes carries nothing to write, so `spi write --hex 0x` used to silently write nothing. The
    empty check is made on the DECODED result, not the raw text: `bytes.fromhex` silently ignores
    ASCII whitespace, so `0x ` / `  ` / `0x\n` / `0x\t` all parse to `b""` and slipped past a bare
    `bare == ""` string check. Parsing first and refusing an empty result closes that hole. A write
    with no bytes is an operator mistake, not a meaningful empty payload, so it fails loud like any
    other bad hex."""
    bare = str(text)
    if bare[:2] in ("0x", "0X"):
        bare = bare[2:]
    parsed = _parse_hex(bare, what)  # validate; raises a clean ProbeError on bad hex
    if not parsed:
        raise UsageError(f"invalid {what} {_txt(text, limit=40)} "
                         "(expected hex bytes, e.g. 0201 or deadbeef)")
    return bare


def _require_positive_seconds(val: float, label: str) -> float:
    """A `-t/--seconds` window must be a POSITIVE, FINITE number of seconds, else a clean ProbeError.

    Rejects <= 0, nan, and inf. A non-positive value silently captures nothing (`elapsed >= seconds`
    is true at once, or never for a wall guard), and nan/inf never satisfy the stop conditions and
    leak a raw stdlib error (e.g. `settimeout` on a nan/inf deadline). All three fail loud here
    instead so an operator who fat-fingered the window is told, not left with a silent empty
    capture."""
    if math.isnan(val) or math.isinf(val) or val <= 0:
        raise UsageError(f"{label} must be a positive number of seconds (got {val:g})")
    return val


# The longest UART wait: one week. select() and the socket waits take no more than about 2**31
# seconds on Windows and 2**63 nanoseconds elsewhere; past that a wait failed with a raw
# "timestamp too large" instead of a usage line.
MAX_UART_WAIT = 7 * 24 * 3600


def _require_timeout(val: float, label: str) -> float:
    """A UART read wait: a finite number of seconds, zero allowed (the bounded quick poll), at most
    MAX_UART_WAIT. nan, inf, a negative or a larger value is a usage error, never a silent
    zero-wait, an endless one or a stdlib overflow."""
    if math.isnan(val) or math.isinf(val) or val < 0 or val > MAX_UART_WAIT:
        # As typed: `-t 604800.001` printed "(got 604800)", the bound itself, and `-t 1e400`
        # "(got inf)". repr for a value that was not typed (a default, a caller's float).
        raise UsageError(f"{label} must be a number of seconds from 0 to {MAX_UART_WAIT} "
                         f"(got {_txt(getattr(val, 'typed', None) or repr(val), limit=40)})")
    return val


class _TypedFloat(float):
    """A float that keeps the text it was parsed from, for the usage line that refuses it."""
    typed: str


def _float_as_typed(text: str) -> float:
    value = _TypedFloat(text)           # ValueError on a non-number: argparse says "invalid float"
    value.typed = text
    return value


_float_as_typed.__name__ = "float"      # argparse names the type in "invalid float value: 'x'"


def _require_positive_count(val: int, label: str) -> int:
    """A `-c/--count` early-stop must be > 0, else a clean ProbeError. A non-positive count stops the
    capture before the first frame (`n >= count` holds at n=0), silently capturing nothing."""
    if val <= 0:
        raise UsageError(f"{label} must be > 0 (got {val})")
    return val


def _capture_bounds(args) -> tuple[float | None, int | None]:
    """Validate the `-t/--seconds` and `-c/--count` bounds a capture (`sniff` / `can dump`) was
    given, returning the (seconds, count) to hand the backend. Either may be omitted (None); a value
    that is present must be positive and finite, matching how `scan` validates its window, so a
    non-positive / nan / inf bound fails loud rather than silently capturing nothing."""
    seconds = getattr(args, "seconds", None)
    count = getattr(args, "count", None)
    if seconds is not None:
        seconds = _require_positive_seconds(seconds, "-t/--seconds")
    if count is not None:
        count = _require_positive_count(count, "-c/--count")
    return seconds, count


def _scan_seconds(args, cfg: dict | None = None) -> float | None:
    """Resolve the scan listen window: the `-t/--seconds` flag, else `$ESP_PROBE_SCAN_SECS`, else
    the config file's `scan_secs`, else None (the medium's own default). Precedence is
    flag > env > config > medium default.

    A malformed or non-positive value from the FLAG or the ENV is a clean `ProbeError`, never a
    silent fallback: an operator who asked for a specific window per-invocation must not have a typo
    quietly swallowed. A bad `scan_secs` in the CONFIG file is the operator's own persisted default
    (not a per-invocation typo), so it degrades to the medium default with a one-line warning rather
    than aborting the command (consistent with config.load's degrade-not-crash rule). This is
    operator config, not attacker input; the wire-side bound (server clamps `seconds` to a hard
    ceiling) is what stays conservative against a hostile value.
    """
    val = getattr(args, "seconds", None)
    src = "--seconds"
    if val is None:
        raw = os.environ.get("ESP_PROBE_SCAN_SECS")
        if raw is not None and raw != "":
            src = "ESP_PROBE_SCAN_SECS"
            try:
                val = float(raw)
            except ValueError:
                raise UsageError(f"invalid {src} {_txt(raw, limit=40)} (expected seconds, e.g. 3 or 1.5)")
        else:
            return _cfg_scan_seconds(cfg)
    return _require_positive_seconds(val, src)


def _cfg_scan_seconds(cfg: dict | None) -> float | None:
    """The config-file scan window, degrading a bad stored value to the medium default + warning."""
    cv = (cfg or {}).get("scan_secs")
    if cv is None:
        return None
    try:
        val = float(cv)
    except (ValueError, TypeError):
        val = 0.0
    if val <= 0:
        print(f"probe: ignoring invalid config scan_secs {cv!r}; using the medium default",
              file=sys.stderr)
        return None
    return val


def _scan_rows(items) -> list[dict]:
    """Normalize the generic `scan` result for the display loop, matching jtag/spi.scan_rows.

    The packet protocols (ble/zigbee/subghz) route `scan` through the generic SCAN wire verb,
    whose `items` are backend-supplied. A non-list `items` is a clean `ProbeError` (we do not
    guess a shape we cannot read), and individual non-dict rows are skipped rather than crashing
    the display loop on `.get()` (which used to leak `'NoneType' object has no attribute 'get'`).
    """
    if items is None:
        return []
    if not isinstance(items, list):
        raise ProbeError(f"backend returned non-list scan items '{_txt(items, limit=80)}'")
    return [it for it in items if isinstance(it, dict)]


# `probe scan` leads with these canonical columns (when a row carries them) so the packet
# protocols read name/addr/rssi first; every other key follows in first-appearance order.
_SCAN_LEAD_COLS = ("name", "addr", "rssi")

# Hard caps on the HUMAN scan table. The rows/keys are backend-supplied and a hostile or buggy
# bridge can return an arbitrary count of rows, each with distinct keys, turning the union-of-keys
# grid into an O(rows x cols) dense matrix (rows distinct keys => cols == rows => an N^2 blow-up
# that OOMs/hangs the terminal). These bound the rendered table to a fixed size; the structured
# `op()` result the scripts read is never touched, only this pretty-print is truncated.
_SCAN_MAX_ROWS = 200            # render at most this many rows, then a "... N more rows" line
_SCAN_MAX_COLS = 32             # render at most this many columns, extra keys dropped with a note
_SCAN_MAX_CELL = 200            # ellipsize any single cell wider than this many display chars


def _scan_sanitize(text: str) -> str:
    """Escape control bytes in a scan-table cell (see core.render.escape_controls): scan fields are
    attacker-controlled, a raw newline would forge a row and a raw CSI would drive the terminal."""
    return escape_controls(text)


def _scan_cell(value) -> str:
    """One scan-table cell: the shared safe rendering (core.render.safe_text), bounded to
    `_SCAN_MAX_CELL` characters so a hostile field cannot blow up a column width."""
    return _txt(value, limit=_SCAN_MAX_CELL)


def _scan_table(items: list[dict]) -> str:
    """Render scan rows as an aligned, human-readable TABLE (header row + one row per entry).

    This is the HUMAN pretty-print ONLY; the structured/`op()` result the scripts read is
    untouched. Columns are the UNION of the per-entry keys (canonical `name/addr/rssi` lead,
    the rest in first-appearance order), so heterogeneous rows line up with blank cells for the
    keys they lack. A BLE advertiser's `mfg` (manufacturer_data hex) is surfaced as its own
    column, so attacker-controlled advertising data is shown explicitly, never folded away.
    Cells are rendered by `_scan_cell` (scalars `str()`-ed, containers joined, control bytes
    escaped, over-long cells ellipsized); this never coerces or interprets a field.

    The table is HARD-BOUNDED as a unit: the row count (`_SCAN_MAX_ROWS`), column count
    (`_SCAN_MAX_COLS`), AND the per-cell work (`_scan_cell` truncates each raw cell to ~
    `_SCAN_MAX_CELL` before escaping) are all capped, so the total render work is bounded by a fixed
    constant independent of how large a payload the bridge returns (it does NOT rely on the wire-side
    size cap). A hostile or buggy bridge returning a huge, key-heterogeneous result therefore cannot
    build an O(rows x cols) matrix, nor spend O(total-bytes) escaping one giant cell, so it cannot
    OOM or hang the terminal. Rows and columns beyond the cap are dropped with an explicit trailing
    note; the structured result is never affected.
    """
    total_rows = len(items)
    shown = items[:_SCAN_MAX_ROWS]
    cols: list[str] = [c for c in _SCAN_LEAD_COLS if any(c in it for it in shown)]
    for it in shown:
        for k in it:
            if k not in cols:
                cols.append(k)
    dropped_cols = 0
    if len(cols) > _SCAN_MAX_COLS:
        dropped_cols = len(cols) - _SCAN_MAX_COLS
        cols = cols[:_SCAN_MAX_COLS]
    grid = [[_scan_cell(it.get(c, "")) for c in cols] for it in shown]
    # The column names are row KEYS, target-supplied like the values: rendered (escaped, bounded)
    # the same way, the raw keys only ever used to look the values up.
    heads = [_scan_cell(c) for c in cols]
    widths = [max(len(heads[i]), *(len(row[i]) for row in grid)) for i in range(len(cols))]

    def _line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    lines = [_line(heads)] + [_line(row) for row in grid]
    if dropped_cols:
        lines.append(f"... {dropped_cols} more column(s) (truncated)")
    if total_rows > len(shown):
        lines.append(f"... {total_rows - len(shown)} more rows (truncated)")
    return "\n".join(lines)


def _hex_field(value, field: str) -> bytes:
    """Coerce a backend hex string to bytes for display, or raise a clean `ProbeError`.

    Reuses spi's guarded `_hex_bytes` so a bad backend hex value (spi read / gatt read display)
    gives `backend returned malformed hex for <field>` instead of leaking
    `non-hexadecimal number found in fromhex()`. spi.dump already routes through this path;
    this makes the interactive read display consistent."""
    from .protocols.spi import _hex_bytes
    return _hex_bytes(value if value else "", field)


def _dropped_note(b) -> str:
    """A ` (N malformed frame(s) dropped)` suffix for the capture line, or "" when none dropped.

    Surfaces the skip-and-count total from the last `sniff` so the operator knows a hostile
    target sent frames that were dropped rather than the capture silently missing them."""
    dropped = getattr(b, "dropped_frames", 0) or 0
    if dropped:
        return f" ({dropped} malformed frame(s) dropped)"
    return ""


def _report_write(res, what: str = "write") -> None:
    """Render a protocol write result, or raise a clean `ProbeError` on a rejected write.

    A successful write prints `ok`, then any extra fields the backend returned as `key=value`
    pairs sorted by key, each rendered like a scan cell (containers joined, control bytes escaped,
    length bounded): the fields are target-supplied, and a raw Python dict is not output. A rejected
    write used to be dumped as a raw Python dict (`{'ok': False, 'addr': 1073741828}`); instead
    we raise a one-line operator error (`write rejected at 0x40000004`, plus a reason when the
    backend supplies one) so the CLI exits nonzero with an honest message rather than leaking a
    repr. A non-dict result is refused loud, never coerced.
    """
    if not isinstance(res, dict):
        raise ProbeError(f"backend returned a non-object {what} result: {_txt(res, limit=80)}")
    if res.get("ok") is True:
        extra = sorted(((str(k), val) for k, val in res.items() if k != "ok"), key=lambda kv: kv[0])
        print("ok" + "".join(f" {_txt(k, limit=_SCAN_MAX_CELL)}={_kv_value(k, val)}"
                             for k, val in extra))
        return
    from .core.fields import as_int
    msg = f"{what} rejected"
    addr = res.get("addr")
    if addr is not None:
        try:
            msg += f" at 0x{as_int(addr, 'addr'):08x}"
        except ProbeError:
            msg += f" at {_txt(addr, limit=40)}"
    reason = res.get("reason") or res.get("error") or res.get("msg") or res.get("note")
    if reason:
        msg += f" ({_txt(reason, limit=200)})"
    raise ProbeError(msg)


def _print_reg(res: dict, asked: str) -> None:
    """Print `name = value`, or fail when the target gave no value: a lab answers an empty one for a
    name it does not have, and `foo = ` with exit status 0 read like an empty register."""
    value = res.get("value")
    if value is None or value == "":
        raise ProbeError(f"the target returned no value for register '{_txt(asked, limit=80)}': "
                         f"it may have no register of that name")
    print(f"{_txt(res.get('name', asked), limit=80)} = {_txt(value)}")


def _kv_value(key: str, value) -> str:
    """A `key=value` result field: an integer address renders in hex, everything else through the
    shared safe rendering."""
    if (key == "addr" or key.endswith("_addr")) and isinstance(value, int) \
            and not isinstance(value, bool) and value >= 0:
        return f"0x{value:08x}"
    return _txt(value, limit=_SCAN_MAX_CELL)


def _fmt_value(hexstr, field: str = "value") -> str:
    raw = _hex_field(hexstr, field)
    try:
        s = raw.decode()
        if s.isprintable():
            return s
    except Exception:
        pass
    return raw.hex()


# CLI verb -> the top-level capability verb it requires. `info` is never gated: it is the
# operator-visible gate display itself. `can`/`gatt`/`uart` map to their group name, matching
# how those verbs appear in `capabilities().verbs`.
_VERB_REQUIRES = {
    "scan": "scan",
    "sniff": "sniff",
    "inject": "inject",
    "replay": "replay",
    "gatt": "gatt",
    "uart": "uart",
    "jtag": "jtag",
    "spi": "spi",
    "i2c": "i2c",
    "esp": "esp",
    "subghz": "subghz",
}
# `can` is sugar over the core verbs (send -> inject, dump -> sniff), so its sub-commands
# gate on the underlying core verb rather than a "can" group that backends do not advertise.
_CAN_REQUIRES = {"send": "inject", "dump": "sniff"}

# Each protocol's own action-verb group, as the CLI exposes it. `probe info` renders this
# verb alongside the core verbs so the surface is uniform across protocols; a protocol with
# no group verb (zigbee is pure packet) simply has no entry here.
_PROTOCOL_VERB = {
    "ble": "gatt",
    "can": "can",
    "uart": "uart",
    "jtag": "jtag",
    "spi": "spi",
    "i2c": "i2c",
    "esp": "esp",
    "subghz": "subghz",
}


def _info_verbs(caps) -> list[str]:
    """The verb list `probe info` prints: deduplicated, and listing only what the gate would let
    through.

    The advertised `caps.verbs` can arrive with duplicates (a sloppy bridge once sent
    `scan,...,scan,jtag`), so repeats are dropped in the advertised order. A protocol verb that is
    sugar over the core verbs (`can`: send is inject, dump is sniff) is not advertised by a CAN
    bridge, yet `probe can` works when its core verbs are there, so it is appended then. A group
    verb the target does not advertise is NOT appended: `probe gatt` would be refused, and info
    must not announce what the gate refuses (an hci bridge without a target serves scan only).
    """
    raw = caps.verbs if isinstance(caps.verbs, list) else []
    verbs: list[str] = []
    for v in raw:
        if v not in verbs:
            verbs.append(v)
    own = _PROTOCOL_VERB.get(caps.protocol)
    if own == "can" and own not in verbs and any(v in verbs for v in _CAN_REQUIRES.values()):
        verbs.append(own)
    return verbs


def _gate_hint(args, verb: str) -> str:
    """What to do when the gate refuses `verb`, when the refusal has a known cause on our side: an
    hci bridge started without a peripheral serves `scan` only, and `gatt` needs one."""
    if verb == "gatt" and getattr(args, "backend", None) == "hci" and not getattr(args, "target", None):
        return ("pass --target ADDRESS (or its name) to connect to a peripheral "
                "(`probe --backend hci scan` lists them)")
    return ""


def _require_verb(caps, verb: str, hint: str = "", shown: str | None = None) -> None:
    """Hard-error clean if `verb` is not advertised by the protocol's capabilities.

    This is the single capability gate (convention C1). It runs BEFORE any protocol verb is
    routed, so an unsupported verb is a clean `ProbeError`, never a traceback from a backend
    that does not implement it.

    `caps.verbs` MUST be a list for membership to be authoritative: a bare string would make
    `verb in caps.verbs` a SUBSTRING test (`"uart" in "scan,uart"`), so a lying bridge could pass
    the gate for a verb it never advertised. The virtual backend already coerces this to a list, but
    the gate re-checks defensively - a non-list means "nothing advertised", refuse loud - so no
    backend can ever route a verb past a substring accident.
    """
    verbs = caps.verbs if isinstance(caps.verbs, list) else []
    if verb not in verbs:
        # Name what `probe info` names (`can` included where it works), one list for both.
        supported = ", ".join(str(x) for x in _info_verbs(caps)) or "(none)"
        raise ProbeError(
            f"'{shown or verb}' is not supported on protocol '{caps.protocol}' (supported: "
            f"{supported})" + (f"; {hint}" if hint else ""))


def _warn_short_count(n: int, count) -> None:
    """A capture asked for `count` frames that ended with fewer: the window ran out first (60 s for
    `-c` alone). Still exit 0, the file holds what came, but say so."""
    if count is not None and n < count:
        print(f"probe: warning: captured {n} of the {count} frame(s) asked for: the capture "
              "window ended first", file=sys.stderr)


def _dispatch(args, b) -> int:
    from .protocols import ble
    v = args.verb
    shown = None
    if v == "can":
        # `can dump` is sniff underneath: the refusal names the command the user typed.
        required = _CAN_REQUIRES.get(args.can_cmd)
        shown = f"can {args.can_cmd}"
    else:
        required = _VERB_REQUIRES.get(v)
    if required is not None:
        _require_verb(b.capabilities(), required, hint=_gate_hint(args, required), shown=shown)
    if v == "info":
        c = b.capabilities()
        label = c.transport
        if getattr(args, "_backend_status", "stable") == "experimental":
            label += " (experimental)"
        server = getattr(b, "server", None)
        chans = ",".join(_txt(x, limit=40) for x in c.channels[:_SCAN_MAX_COLS])
        verbs = ",".join(_txt(x, limit=40) for x in _info_verbs(c)[:_SCAN_MAX_COLS])
        # A serial line whose driver runs a rounded rate (within 3 % of the one asked) says so.
        line_baud = c.meta.get("line_baud")
        line_baud = (line_baud if isinstance(line_baud, int) and not isinstance(line_baud, bool)
                     and line_baud > 0 else None)
        # `channels:` only when the target announces some: an empty field reads as a defect.
        print(f"backend: {label}   protocol: {_txt(c.protocol, limit=80)}   "
              f"shape: {_txt(c.shape, limit=40)}   "
              + (f"channels: {chans}   " if chans else "") + f"verbs: {verbs}"
              + (f"   server: {_txt(server, limit=_SCAN_MAX_CELL)}" if isinstance(server, str)
                 else "")
              + (f"   line rate: {line_baud} baud" if line_baud is not None else ""))
        # Then what the server annotated (capabilities.meta, wire-protocol.md "Object meta"), one
        # line in its order: target-supplied, so every key and value goes through the safe
        # renderer, bounded, at most _SCAN_MAX_COLS of them. line_baud is said above.
        meta = [(k, x) for k, x in c.meta.items() if k != "line_baud"] \
            if isinstance(c.meta, dict) else []
        if meta:
            more = len(meta) - _SCAN_MAX_COLS
            print("meta: " + "   ".join(f"{_txt(k, limit=40)}={_txt(x, limit=80)}"
                                        for k, x in meta[:_SCAN_MAX_COLS])
                  + (f"   (+{more} more)" if more > 0 else ""))
    elif v == "scan":
        # For the transaction protocols, `scan` is repurposed as a bus enumerate routed
        # through op() (jtag scan-chain / spi JEDEC-ID), so the protocol module produces the
        # rows; every other protocol uses the generic SCAN wire verb.
        caps = b.capabilities()
        proto = caps.protocol
        _check_scan_options(args, proto)
        if proto == "jtag":
            from .protocols import jtag
            items = jtag.scan_rows(b)
        elif proto == "spi":
            from .protocols import spi
            items = spi.scan_rows(b)
        elif proto == "i2c":
            from .protocols import i2c
            items = i2c.scan_rows(b)
        else:
            items = _scan_rows(b.scan(seconds=_scan_seconds(args, getattr(args, "_cfg", None)),
                                      count=args.count))
            if getattr(args, "band", None):
                items = _filter_band(items, caps, args.band)
            if args.count is not None:
                # A target that ignores the SCAN `count` field still cannot return more rows than
                # asked: the early stop is enforced here too.
                items = items[:args.count]
        if not items:
            print("(nothing on the protocol)")
        else:
            # Render an aligned table over the union of the per-entry keys. The `mfg` advertising
            # manufacturer_data (docs/design/ble-gatt.md section 6) surfaces as its own column, so
            # attacker-controlled advertising data stays explicit rather than a raw dict dump.
            print(_scan_table(items))
    elif v == "sniff":
        caps = b.capabilities()
        radio = _radio_params(args, caps.protocol)
        _check_channel(args, caps)
        _warn_off_channel(radio, caps)
        # sub-GHz tunes the capture by frequency: --freq resolves to the int-channel field (what a
        # server that predates SNIFF.radio reads) and travels in `radio` with --mod/--rate.
        channel = radio["freq"] if "freq" in radio else args.channel
        seconds, count = _capture_bounds(args)
        extra = {"radio": radio} if radio else {}
        n = b.sniff(args.write, count=count, seconds=seconds, channel=channel, **extra)
        print(f"captured {n} frame(s) -> {args.write}{_dropped_note(b)}")
        _warn_short_count(n, count)
    elif v == "inject":
        frame, channel = _build_inject(b, args)
        b.inject(frame, channel=channel)
        print("injected")
    elif v == "replay":
        radio = _radio_params(args, b.capabilities().protocol)
        _warn_off_channel(radio, b.capabilities())
        extra = {}
        if radio:
            from .protocols import subghz
            extra["rewrite"] = lambda raw: subghz.rewrite_header(
                raw, freq=radio.get("freq"), mod=radio.get("mod"), rate=radio.get("rate"))
        order = getattr(args, "can_id_order", None)
        if order is not None:
            if b.capabilities().protocol != "can":
                raise UsageError("--can-id-order applies to CAN captures only "
                                 f"(protocol is '{b.capabilities().protocol}')")
            extra["can_id_order"] = order
        print(f"replayed {b.replay(args.read, **extra)} frame(s)")
    elif v == "can":
        from .protocols import can
        if args.can_cmd == "send":
            can_id = _parse_int(args.id, "arbitration id")
            _parse_hex(args.data, "hex payload")   # validate operator hex at source, clean error
            can.send(b, can_id, args.data)
            print("sent")
        elif args.can_cmd == "dump":
            seconds, count = _capture_bounds(args)
            n = b.sniff(args.write, count=count, seconds=seconds)
            print(f"captured {n} frame(s) -> {args.write}{_dropped_note(b)}")
            _warn_short_count(n, count)
    elif v == "uart":
        from .protocols import uart
        if args.uart_cmd == "write":
            n = uart.write(b, args.data.encode())
            print(f"wrote {n} byte(s)")
        elif args.uart_cmd == "read":
            _uart_read(b, args.timeout)
        elif args.uart_cmd == "console":
            return _uart_console(b, args)
        elif args.uart_cmd == "send":
            return _uart_send(b, args)
    elif v == "gatt":
        if args.gatt_cmd == "enum":
            from .core.fields import as_int
            # Each characteristic is backend-supplied: skip non-dict rows and coerce `handle`
            # through as_int so a `handle:"0x11"` string cannot leak a format/`int()` error, and
            # a missing uuid/props renders empty rather than raising KeyError.
            for c in ble.gatt_enum(b).get("characteristics", []) or []:
                if not isinstance(c, dict):
                    continue
                handle = as_int(c.get("handle", 0), "gatt handle")
                print(f"0x{handle:04x}  {_txt(c.get('uuid', ''), limit=80)}  "
                      f"{_txt(c.get('props', ''), limit=80)}".rstrip())
        elif args.gatt_cmd == "read":
            h = _resolve_handle(b, args.handle)
            res = ble.gatt_read(b, h)
            # An ATT error (a static permission error, ...) renders deterministically and exits
            # nonzero, the way UDS renders an NRC - checked BEFORE the value gate, since an error
            # result carries no `value` key (docs/design/ble-gatt.md section 5).
            err = ble.att_error(res)
            if err is not None:
                raise err
            # An unreadable/unknown handle must not print a silent empty line. We require an
            # authoritative `value` key: a result that omits it is refused loud rather than
            # rendered as an empty read (which is indistinguishable from a real empty value).
            if not isinstance(res, dict) or "value" not in res:
                raise ProbeError(f"no such handle 0x{h:04x} (handle not readable)")
            shown = _fmt_value(res.get("value", ""), "gatt.read value")
            print(shown)
            if not shown.strip():
                # A blank line alone reads as a success: some targets answer so for a handle that
                # cannot be read, or does not exist.
                print(f"probe: 0x{h:04x} answered with an empty or blank value", file=sys.stderr)
        elif args.gatt_cmd == "write":
            h = _resolve_handle(b, args.handle)
            res = ble.gatt_write(b, h, args.value, response=not args.no_response)
            # A write to a read-only characteristic returns an ATT error (0x03); render it the same
            # deterministic way, before the generic write-reject rendering.
            err = ble.att_error(res)
            if err is not None:
                raise err
            _report_write(res, "write")
    elif v == "jtag":
        _dispatch_jtag(args, b)
    elif v == "spi":
        _dispatch_spi(args, b)
    elif v == "i2c":
        _dispatch_i2c(args, b)
    elif v == "esp":
        _dispatch_esp(args, b)
    elif v == "subghz":
        _dispatch_subghz(args, b)
    return 0


_EOL_TERMINATOR = {"cr": b"\r", "lf": b"\n", "crlf": b"\r\n"}


def _require_stream(caps, verb: str) -> None:
    """Gate `uart console`/`uart send` on a stream shape (docs/design/uart-console.md section 6),
    in addition to the `uart`-in-verbs gate. These are byte-pipe verbs; a packet/transaction backend
    has no raw stream to attach, so refuse loud rather than attempt a stream upgrade it cannot honour.
    """
    if caps.shape != "stream":
        raise ProbeError(
            f"'uart {verb}' needs a stream protocol, but '{caps.protocol}' is shape "
            f"'{caps.shape}' (not a byte stream)")


def _uart_console(b, args) -> int:
    """`probe uart console`: hand a duplex StreamChannel to the generic console loop."""
    import sys

    from .core import console
    caps = b.capabilities()
    _require_stream(caps, "console")
    # Refuse a non-tty stdin BEFORE attaching (a console session holds the bridge exclusively).
    if not sys.stdin.isatty():
        raise ProbeError(console.NO_TTY_MESSAGE)
    target = args.target or caps.meta.get("port") or "target"
    channel = b.stream_open("duplex")
    return console.run_console(channel, local_echo=args.local_echo, eol=args.eol,
                               replay_buffer=args.replay_buffer,
                               attach_banner=console.banner(target, args.baud))


def _uart_read(b, timeout) -> None:
    """`probe uart read`: stream the drained line to stdout INCREMENTALLY, as the device's bytes.

    The read is already size-bounded at the backend (see StreamChannel.drain_into), and each
    drained chunk is written as it arrives, never materialised whole. The bytes go out as the
    device sent them, through stdout's binary buffer like `uart send`: line ends untranslated (a
    Windows text stdout turned a CRLF into CR CR LF), and a byte that is not UTF-8 left for the
    terminal to show, never rewritten into an escape or a replacement character in a capture."""
    from .protocols import uart
    tail = bytearray()

    def sink(data: bytes) -> None:
        tail[:] = data[-1:]
        _write_stdout_bytes(data)
    try:
        got = uart.read_into(b, sink, timeout)
    except ConnectionClosed:
        # Not "nothing received": a bridge or a lab that went away is not a quiet line (exit 1).
        _end_line_on_a_terminal(bytes(tail))
        sys.stdout.flush()
        raise
    if got == 0:
        _no_reply_note(timeout, sending=False)
    else:
        _end_line_on_a_terminal(bytes(tail))
    sys.stdout.flush()


def _no_reply_note(timeout: float, sending: bool) -> None:
    """The one stderr line of a UART read or send that got nothing: what happened first, in the
    wait it really gave (never under one idle gap, see StreamChannel.drain_into), then what to try,
    and the other console last: it was named first until 1.1.1 and was never the cause testers
    met. The exit status stays 0: a silent line is not an error, and a script tells it from the
    empty output. `probe uart send help` also runs as typed in `probe shell`."""
    waited = max(timeout, UART_READ_IDLE_GAP)
    longer = 3 if waited < 3 else math.ceil(waited * 2)
    if sending:
        print(f"probe: the device sent no reply within {waited:.1f}s (try -t {longer}; else a "
              "probe uart console open elsewhere takes its replies)", file=sys.stderr)
    else:
        print(f"probe: the device sent nothing within {waited:.1f}s (try -t {longer}, or send it "
              "something: probe uart send help; else a probe uart console open elsewhere takes "
              "its output)", file=sys.stderr)


def _end_line_on_a_terminal(last: bytes) -> None:
    """On a terminal, end the device's output with a newline when it did not (a `boot> ` prompt),
    so the shell prompt that follows starts on a line of its own. A file or a pipe gets the device's
    bytes exactly as they came."""
    if last and last != b"\n" and _stdout_is_tty():
        _write_stdout_bytes(b"\n")


def _stdout_is_tty() -> bool:
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _uart_send(b, args) -> int:
    """`probe uart send`: atomic send-then-drain on one duplex connection, byte-faithful stdout."""
    from .protocols import uart
    caps = b.capabilities()
    _require_stream(caps, "send")
    if args.no_read and args.expect is not None:
        raise ProbeError("--expect cannot be combined with --no-read (nothing is read to match)")
    payload = args.text.encode() + _EOL_TERMINATOR[args.eol]
    try:
        resp = uart.send(b, payload, timeout=args.timeout, read=not args.no_read)
    except ConnectionClosed as e:
        # What came before the close is the device's: printed, then the close is the error.
        sys.stdout.flush()
        _write_stdout_bytes(e.received)
        _end_line_on_a_terminal(e.received[-1:])
        raise
    if not args.no_read:
        # Byte-faithful: write the raw response bytes to stdout so a redirected capture gets the
        # exact device bytes, with no text-mode newline mangling (unlike print()).
        sys.stdout.flush()
        _write_stdout_bytes(resp)
        if not resp:
            _no_reply_note(args.timeout, sending=True)
        else:
            _end_line_on_a_terminal(resp[-1:])
        if args.expect is not None:
            import re
            if re.search(args.expect, resp.decode(errors="replace")) is None:
                # As typed, between quotes: repr() doubled every backslash of the pattern. The
                # failure line is rendered control-safe (_fail), so the pattern cannot inject one.
                raise ProbeError(f"expected pattern '{args.expect}' not found in the response")
    return 0


def _write_stdout_bytes(data: bytes) -> None:
    """The device's bytes to stdout as they came: through stdout's binary buffer, which on a
    Windows console is the console's own UTF-8 writer (an fd write would go out in the console's
    code page) and elsewhere the raw file, after any text already printed. An fd write when
    stdout has no buffer."""
    sys.stdout.flush()
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        import os
        view = memoryview(data)
        while view:
            view = view[os.write(1, view):]
        return
    buffer.write(data)
    buffer.flush()


def _is_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _filter_band(items, caps, band: str):
    """Restrict sub-GHz scan rows to a named ISM band (client-side, using caps.meta.bands).

    A band the protocol does not advertise is a clean `UsageError` rather than a silent
    empty result. Rows whose `freq` falls in [lo, hi] are kept; rows without a numeric `freq`
    pass through unfiltered (we do not drop data we cannot authoritatively place).

    `meta.bands` comes from the target. When it cannot be read as a list of named bands, or the
    chosen band has no numeric [lo, hi] range, the filter cannot be applied: that is a clean
    `ProbeError`, never a crash and never the rows returned as if they had been filtered."""
    raw = caps.meta.get("bands", []) if isinstance(caps.meta, dict) else []
    if not isinstance(raw, list):
        raise ProbeError(f"target advertised malformed meta.bands '{_txt(raw, limit=80)}' "
                         "(expected a list of bands)")
    bands = {}
    for x in raw:
        if not isinstance(x, dict) or not isinstance(x.get("name"), (str, int)) \
                or isinstance(x.get("name"), bool):
            raise ProbeError(f"target advertised a malformed band '{_txt(x, limit=80)}' "
                             "in meta.bands (expected an object with a name)")
        bands[str(x["name"])] = x
    spec = bands.get(str(band))
    if spec is None:
        known = ", ".join(bands) or "(none advertised)"
        raise UsageError(f"unknown sub-GHz band '{_txt(band, limit=40)}' (known: {_txt(known, limit=200)})")
    lo, hi = spec.get("lo"), spec.get("hi")
    if not (_is_number(lo) and _is_number(hi) and lo <= hi):
        shown = ", ".join(f"{k} absent" if v is None else f"{k} '{_txt(v, limit=20)}'"
                          for k, v in (("lo", lo), ("hi", hi)))
        raise ProbeError(f"band '{_txt(band, limit=40)}' has no usable range in meta.bands "
                         f"({shown}): cannot filter")
    out = []
    for it in items:
        f = it.get("freq")
        if not _is_number(f) or lo <= f <= hi:
            out.append(it)
    return out


def _radio_params(args, proto: str) -> dict:
    """The validated sub-GHz radio options of a packet verb, as `{freq: Hz, mod, rate}` (only the
    ones given), or a usage error.

    `--freq/--mod/--rate` apply to sub-GHz only: on any other protocol they are refused, never
    ignored. Each value is checked here, before anything is sent: a frequency that does not parse, a
    modulation outside ook/ask/2fsk/gfsk, a rate that does not fit the 16-bit pseudo-header field.
    `--freq` together with `--channel` is refused too, since both would set the frequency."""
    freq, mod, rate = (getattr(args, k, None) for k in ("freq", "mod", "rate"))
    if freq is None and mod is None and rate is None:
        return {}
    if proto != "subghz":
        raise UsageError(f"--freq/--mod/--rate apply to subghz only (protocol is '{proto}')")
    from .protocols import subghz
    out: dict = {}
    try:
        if freq is not None:
            out["freq"] = subghz.parse_freq(freq)
        if mod is not None:
            subghz.mod_code(mod)
            out["mod"] = str(mod).strip().lower()
    except UsageError:
        raise
    except ProbeError as e:
        raise UsageError(str(e)) from None
    if rate is not None:
        if not 1 <= rate <= 0xFFFF:
            raise UsageError(f"--rate {rate} is out of range (1..65535 symbols/s)")
        out["rate"] = rate
    if "freq" in out and getattr(args, "channel", None) is not None:
        raise UsageError("--freq and --channel both set the frequency; give one of them")
    return out


def _warn_off_channel(radio: dict, caps) -> None:
    """Say so when `--freq` is not one of the frequencies the target advertises. Not a refusal: a
    receiver may be tuned anywhere, and hearing nothing on the wrong frequency is a result in its
    own right. One stderr line, the exit status unchanged."""
    freq = radio.get("freq")
    chans = caps.channels
    if freq is None or not chans or freq in chans:
        return
    shown = ", ".join(f"{c / 1e6:g} MHz" if isinstance(c, int) and not isinstance(c, bool)
                      else _txt(c, limit=20) for c in chans[:_SCAN_MAX_COLS])
    print(f"probe: warning: --freq {freq / 1e6:g} MHz is not an advertised channel "
          f"(target advertises {shown})", file=sys.stderr)


def _check_channel(args, caps) -> None:
    """`--channel` must name a channel the protocol advertises: on a protocol with no channels it
    has nothing to select, and a channel outside the list would tune to nothing. Refuse both."""
    ch = getattr(args, "channel", None)
    if ch is None:
        return
    if not caps.channels:
        raise UsageError(f"--channel: protocol '{_txt(caps.protocol, limit=40)}' advertises "
                         "no channels")
    if ch not in caps.channels:
        shown = ",".join(_txt(x, limit=20) for x in caps.channels[:_SCAN_MAX_COLS])
        raise UsageError(f"--channel {ch} is not advertised by this target (channels: {shown})")


def _check_scan_options(args, proto: str) -> None:
    """Refuse a `scan` option the protocol's scan cannot honour, instead of dropping it.

    A bus enumerate (jtag/spi/i2c) is one fixed transaction: no listen window, no early stop, no
    radio band. `--band` filters on the sub-GHz band table, so it means nothing elsewhere either."""
    given = [opt for opt, val in (("-t/--seconds", getattr(args, "seconds", None)),
                                  ("-c/--count", getattr(args, "count", None)),
                                  ("--band", getattr(args, "band", None))) if val is not None]
    if proto in _ENUMERATE_SCAN and given:
        raise UsageError(f"scan {given[0]} does not apply to protocol '{proto}' "
                         "(its scan is one bus enumerate)")
    if getattr(args, "band", None) is not None and proto != "subghz":
        raise UsageError(f"scan --band does not apply to protocol '{proto}' (sub-GHz only)")


def _build_inject(b, args) -> tuple[bytes, int | None]:
    """Build the frame and channel for `inject`.

    On a sub-GHz (PACKET radio) protocol, `--freq`/`--mod` build the 8-byte pseudo-header
    around the `--hex` payload so the transmitted frame self-describes its radio params; the
    frequency also resolves to the int-channel. Without `--freq`, the bytes must already be a
    full pseudo-header frame (a captured frame, re-sent as is): raw payload bytes with no radio
    header are not a transmission, so they are refused rather than "injected" into nothing. On
    every other protocol the bytes are injected verbatim (`--hex` or a frame file)."""
    caps = b.capabilities()
    proto = caps.protocol
    radio = _radio_params(args, proto)
    _check_channel(args, caps)
    _warn_off_channel(radio, caps)
    if proto == "subghz":
        from .protocols import subghz
        if "freq" in radio:
            if not args.hex:
                raise UsageError("subghz inject needs --hex HEX together with --freq")
            if "mod" not in radio:
                raise UsageError(
                    "subghz inject needs --mod (ook|ask|2fsk|gfsk) together with --freq")
            frame = subghz.encode_frame(_parse_hex(args.hex, "inject --hex"), radio["freq"],
                                        radio["mod"], radio.get("rate", subghz.DEFAULT_RATE))
            return frame, radio["freq"]
        if radio:
            raise UsageError("subghz inject: --mod/--rate need --freq")
    if args.hex:
        frame = _parse_hex(args.hex, "inject --hex")
    elif getattr(args, "_inject_frame", None) is not None:
        frame = args._inject_frame              # already read, bounded, before connecting
    else:
        with open(args.read, "rb") as fh:
            frame = fh.read(_INJECT_FILE_MAX + 1)
        if len(frame) > _INJECT_FILE_MAX:
            raise UsageError(f"frame file {args.read} is larger than one wire message can carry "
                             f"({_INJECT_FILE_MAX} bytes)")
    if proto == "subghz":
        from .protocols import subghz
        try:
            subghz.decode_frame(frame)
        except ProbeError:
            raise UsageError("subghz inject needs --freq and --mod, or a full pseudo-header frame")
    return frame, args.channel


def _dispatch_jtag(args, b) -> None:
    from .protocols import jtag
    from .core.fields import as_int
    cmd = args.jtag_cmd
    if cmd == "scan-chain":
        for tap in jtag.taps(b):           # already coerced + malformed rows dropped
            print(f"[{tap['index']}] idcode=0x{tap['idcode']:08x}  "
                  f"irlen={_txt(tap['irlen'], limit=20)}  {_txt(tap['name'], limit=80)}".rstrip())
    elif cmd == "idcode":
        r = jtag.idcode(b, tap=args.tap)
        print(f"idcode=0x{as_int(r.get('idcode', 0), 'idcode'):08x}  "
              f"mfg={_txt(r.get('manufacturer', ''), limit=80)}  "
              f"part={_txt(r.get('part', ''), limit=80)}  name={_txt(r.get('name', ''), limit=80)}")
    elif cmd == "halt":
        r = jtag.halt(b, tap=args.tap)
        pc = r.get("pc")
        print(f"state={_txt(r.get('state', ''), limit=80)}"
              + (f"  pc=0x{as_int(pc, 'pc'):08x}" if pc is not None else ""))
    elif cmd == "resume":
        addr = _parse_int(args.addr, "address") if args.addr is not None else None
        print(f"state={_txt(jtag.resume(b, tap=args.tap, addr=addr).get('state', ''), limit=80)}")
    elif cmd == "read":
        addr = _parse_int(args.addr, "address")
        for i, w in enumerate(jtag.read_words(b, addr, count=args.words)):
            print(f"0x{addr + i * 4:08x}: 0x{w:08x}")
    elif cmd == "write":
        addr = _parse_int(args.addr, "address")
        word = _parse_int(args.word, "word")
        _report_write(jtag.write(b, addr, word), "write")
    elif cmd == "reg":
        r = jtag.reg(b, name=args.name)
        regs = r.get("regs")
        if isinstance(regs, dict):
            for name, val in regs.items():
                print(f"{_txt(name, limit=80)} = 0x{as_int(val, 'reg value'):08x}")
        else:
            print(f"{_txt(r.get('name', ''), limit=80)} = "
                  f"0x{as_int(r.get('value', 0), 'reg value'):08x}")
    elif cmd == "dump":
        addr = _parse_int(args.addr, "address")
        length = _parse_int(args.len, "length")
        n = jtag.dump(b, addr, length, args.write, pcap_path=args.pcap)
        print(f"dumped {n} byte(s) -> {args.write}"
              + (f" (pcap -> {args.pcap})" if args.pcap else ""))


def _chip_select(args, caps) -> int:
    """The chip-select to send: 0 when `--cs` is absent (the historical default, unchanged on the
    wire), the given one only when the target advertises it in `meta.chip_selects`. A target that
    advertises none has one device on cs 0: any other `--cs` would select nothing, so refuse it."""
    if args.cs is None:
        return 0
    advertised = caps.meta.get("chip_selects") if isinstance(caps.meta, dict) else None
    if not isinstance(advertised, list):
        advertised = [0]
    if args.cs not in advertised:
        shown = ",".join(_txt(x, limit=12) for x in advertised[:_SCAN_MAX_COLS])
        raise UsageError(f"--cs {args.cs} is not a chip-select this target advertises "
                         f"(chip-selects: {shown})")
    return args.cs


def _dispatch_spi(args, b) -> None:
    from .protocols import spi
    cmd = args.spi_cmd
    cs = _chip_select(args, b.capabilities())
    if cmd == "id":
        from .core.fields import as_int
        r = spi.device_id(b, cs=cs)
        jedec = r.get("jedec_id", 0)
        jedec_s = (_txt(jedec, limit=40) if isinstance(jedec, str)
                   else f"0x{as_int(jedec, 'jedec_id'):06x}")
        print(f"jedec={jedec_s}  mfg={_txt(r.get('manufacturer', ''), limit=80)}  "
              f"capacity={_txt(r.get('capacity', ''), limit=40)}  "
              f"name={_txt(r.get('name', ''), limit=80)}")
    elif cmd == "read":
        addr = _parse_int(args.addr, "address")
        length = _parse_int(args.len, "length")
        print(_fmt_value(spi.read(b, addr, length, cs=cs).get("data", ""), "spi.read data"))
    elif cmd == "write":
        addr = _parse_int(args.addr, "address")
        # Normalize + validate operator hex at source (optional 0x prefix), clean error on bad hex.
        payload = _hex_value(args.hex, "spi write --hex")
        _report_write(spi.write(b, addr, payload, cs=cs), "write")
    elif cmd == "reg":
        if args.write is not None:
            value_hex = _hex_value(args.write, "spi.reg value")
            _report_write(spi.reg(b, args.name, value_hex=value_hex, cs=cs), "register write")
        else:
            r = spi.reg(b, args.name, cs=cs)
            _print_reg(r, args.name)
    elif cmd == "xfer":
        mosi = _hex_value(args.hex, "spi xfer --hex")
        print(_txt(spi.xfer(b, mosi, cs=cs).get("miso", "")))
    elif cmd == "dump":
        addr = _parse_int(args.addr, "address")
        length = _parse_int(args.len, "length")
        n = spi.dump(b, length, args.write, addr=addr, cs=cs, pcap_path=args.pcap)
        print(f"dumped {n} byte(s) -> {args.write}"
              + (f" (pcap -> {args.pcap})" if args.pcap else ""))


def _dispatch_i2c(args, b) -> None:
    from .protocols import i2c
    cmd = args.i2c_cmd
    if cmd == "scan":
        rows = i2c.scan_rows(b)
        if not rows:
            print("(no devices ACKed on the bus)")
        else:
            print(_scan_table(rows))
    elif cmd == "read":
        addr = _parse_int(args.addr, "slave address")
        length = _parse_int(args.len, "length")
        reg = _parse_int(args.reg, "register pointer") if args.reg is not None else None
        print(_fmt_value(i2c.read(b, addr, length, reg=reg).get("data", ""), "i2c.read data"))
    elif cmd == "write":
        addr = _parse_int(args.addr, "slave address")
        reg = _parse_int(args.reg, "register pointer") if args.reg is not None else None
        # Normalize + validate operator hex at source (optional 0x prefix), clean error on bad hex.
        payload = _hex_value(args.hex, "i2c write --hex")
        _report_write(i2c.write(b, addr, payload, reg=reg), "write")
    elif cmd == "reg":
        if args.write is not None:
            value_hex = _hex_value(args.write, "i2c.reg value")
            _report_write(i2c.reg(b, args.name, value_hex=value_hex), "register write")
        else:
            r = i2c.reg(b, args.name)
            _print_reg(r, args.name)
    elif cmd == "dump":
        addr = _parse_int(args.addr, "slave address")
        reg_base = _parse_int(args.reg, "register pointer")
        size = _parse_int(args.size, "size") if args.size is not None else None
        n = i2c.dump(b, addr, args.write, size=size, reg_base=reg_base, pcap_path=args.pcap)
        print(f"dumped {n} byte(s) -> {args.write}"
              + (f" (pcap -> {args.pcap})" if args.pcap else ""))


def _dispatch_esp(args, b) -> None:
    from .protocols import esp
    cmd = args.esp_cmd
    if cmd == "summary":
        _print_esp_summary(esp.summary(b))
    elif cmd == "burn-key":
        _report_write(esp.burn_key(b, args.block, args.purpose, args.data), "burn-key")
    elif cmd == "burn-efuse":
        _report_write(esp.burn_efuse(b, args.field, args.value), "burn-efuse")
    elif cmd == "read-protect":
        _report_write(esp.read_protect(b, args.block), "read-protect")
    elif cmd == "write-flash":
        _report_write(esp.write_flash(b, args.region, args.data, encrypt=args.encrypt),
                      "write-flash")
    elif cmd == "read-flash":
        res = esp.read_flash(b, args.region)
        data = _hex_field(res.get("data", ""), "esp.read-flash data")
        if res.get("opaque"):
            # Ciphertext: never interpret it, print it as opaque hex so the operator sees it is
            # not recoverable plaintext.
            print(f"{_txt(res.get('region', args.region), limit=80)}: [opaque {len(data)} bytes] "
                  f"{data.hex()}")
        else:
            print(f"{_txt(res.get('region', args.region), limit=80)}: "
                  f"{_fmt_value(res.get('data', ''), 'esp.read-flash data')}")
    elif cmd == "reboot":
        res = esp.reboot(b)
        raw_banner = res.get("banner", "")
        banner = (_hex_field(raw_banner, "esp.reboot banner") if _looks_hex(raw_banner)
                  else (raw_banner if isinstance(raw_banner, str) else _txt(raw_banner)).encode())
        sys.stdout.write(_banner_text(banner.decode("utf-8", "replace")))
        if not banner.endswith(b"\n"):
            sys.stdout.write("\n")
        verdict = res.get("verdict")
        if isinstance(verdict, dict) and verdict.get("summary"):
            print(f"verdict: {_txt(verdict['summary'], limit=_SCAN_MAX_CELL)}")


def _banner_text(text: str) -> str:
    """A boot banner is multi-line text, usually CRLF: line ends become newlines, tabs stay, every
    other control (a lone carriage return included) is escaped like any target text."""
    return escape_controls(text.replace("\r\n", "\n"), keep="\n\t")


def _looks_hex(value) -> bool:
    """True when a backend banner field is an even-length hex string (so it decodes to raw bytes).

    The device may return the banner either as a UTF-8 string or hex-encoded; we render both
    faithfully rather than guessing a shape and mangling the boot log."""
    if not isinstance(value, str) or not value or (len(value) % 2) != 0:
        return False
    try:
        bytes.fromhex(value)
        return True
    except ValueError:
        return False


def _print_esp_summary(res: dict) -> None:
    """Render `esp summary`: eFuse fields, key blocks, flash/secure-boot booleans, boot verdict.

    Every field is backend-supplied, so each is coerced defensively (a non-dict row is skipped, a
    non-int value is shown verbatim) and a read-protected block renders `[read-protected]` - the
    raw key/digest bytes of a redacted block are never printed."""
    from .core.fields import as_int
    if not isinstance(res, dict):
        raise ProbeError(f"backend returned a non-object esp summary: {_txt(res, limit=80)}")
    print("eFuses:")
    for f in res.get("efuses", []) or []:
        if not isinstance(f, dict):
            continue
        flags = []
        if f.get("writeprot"):
            flags.append("wp")
        if f.get("readprot"):
            flags.append("rp")
        try:
            val = f"0x{as_int(f.get('value', 0), 'efuse value'):x}"
        except ProbeError:
            val = _txt(f.get("value", ""), limit=80)
        tag = f"  ({','.join(flags)})" if flags else ""
        print(f"  {_txt(f.get('name', ''), limit=80)} = {val}{tag}")
    print("key blocks:")
    for blk in res.get("blocks", []) or []:
        if not isinstance(blk, dict):
            continue
        if blk.get("readprot") or not blk.get("readable", True):
            shown = "[read-protected]"
        elif "digest" in blk:
            shown = _txt(blk.get("digest", ""), limit=_SCAN_MAX_CELL)
        else:
            shown = "(empty)"
        wp = "  (wp)" if blk.get("writeprot") else ""
        print(f"  {_txt(blk.get('name', ''), limit=80)}  "
              f"purpose={_txt(blk.get('purpose', ''), limit=80) or '-'}  {shown}{wp}")
    print(f"flash_encryption={_txt(bool(res.get('flash_encryption')))}  "
          f"secure_boot={_txt(bool(res.get('secure_boot')))}  "
          f"crypt_cnt={_txt(res.get('crypt_cnt', 0), limit=40)}")
    boot = res.get("boot")
    if isinstance(boot, dict):
        print(f"last boot: {_txt(boot.get('verdict', ''), limit=80)}  "
              f"{_txt(boot.get('summary', ''), limit=_SCAN_MAX_CELL)}".rstrip())


def _dispatch_subghz(args, b) -> None:
    from .protocols import subghz
    cmd = args.subghz_cmd
    if cmd == "demod":
        r = subghz.demod(b, capture=args.read)
        print(f"modulation={_txt(r.get('modulation', ''), limit=40)}  "
              f"bitrate={_txt(r.get('bitrate', ''), limit=40)}  "
              f"encoding={_txt(r.get('encoding', ''), limit=40)}  "
              f"confidence={_txt(r.get('guess_conf', ''), limit=40)}")
    elif cmd == "bands":
        for band in subghz.band_list(b):           # coerced; non-dict rows dropped
            print(f"{_txt(band.get('name', ''), limit=40)}: {_txt(band.get('lo', ''), limit=20)}.."
                  f"{_txt(band.get('hi', ''), limit=20)} Hz  "
                  f"default={_txt(band.get('default', ''), limit=20)}")


def _resolve_handle(b, arg: str) -> int:
    """Accept a numeric handle (0x0011 / 17) or a characteristic uuid (fff1)."""
    try:
        return int(arg, 0)
    except ValueError:
        from .core.fields import as_int
        from .protocols import ble
        for c in ble.gatt_enum(b).get("characteristics", []) or []:
            if not isinstance(c, dict):
                continue
            if str(c.get("uuid", "")).lower() == arg.lower():
                return as_int(c.get("handle", 0), "gatt handle")
        raise ProbeError(f"no characteristic with handle/uuid {arg}")


def _layer(flag, env, conf, default):
    """First non-empty of flag > env > config, else the built-in default, with its SOURCE label.

    Returns `(value, source)` where `source` is one of "flag" / "env" / "config" / "default".
    The source is load-bearing, not cosmetic: a value that resolved from the CONFIG FILE is
    surfaced to the operator before a backend opens (see _config_source_notice), so a stale
    `probe use` default can never silently redirect an expected-virtual write onto real hardware.
    """
    if flag is not None and flag != "":
        return flag, "flag"
    if env is not None and env != "":
        return env, "env"
    if conf is not None and conf != "":
        return conf, "config"
    return default, "default"


def _refuse_a_blank_target(args) -> None:
    """A target made of spaces is a usage error (exit 2) from wherever it comes, as a blank
    --target is: $ESP_PROBE_TARGET, the target `probe use` stored, or $ESP_PROBE when the virtual
    backend would read it. It used to reach the backend and fail there as a connection error,
    exit 1. An empty variable is an unset one, as everywhere else."""
    if args.target is not None:
        if isinstance(args.target, str) and not args.target.strip():
            where = {"env": "$ESP_PROBE_TARGET", "config": "the target `probe use` stored"}.get(
                args._target_source, "the target")
            raise UsageError(f"the target is empty ({where} is blank): name the device or the "
                             "address it should reach (--target /dev/ttyUSB0, --target COM3, "
                             "--target tcp://HOST:PORT)")
        return
    esp_probe = os.environ.get("ESP_PROBE")
    if args.backend == "virtual" and esp_probe and not esp_probe.strip():
        raise UsageError("the target is empty ($ESP_PROBE is blank): set "
                         "ESP_PROBE=tcp://host:port or pass --target tcp://host:port")


def _resolve_config_defaults(args, cfg: dict) -> None:
    """Fold flag > env > config file > built-in default into `args`, in place.

    `args.<x>` is None iff the user did not pass the flag (the sentinel defaults). With NO config
    file present this reproduces the historical env-or-default behaviour exactly (regression
    contract): the config layer only ever fills a slot both the flag and the env left empty.

    The SOURCE of the resolved backend/target is stashed on `args` (`_backend_source` /
    `_target_source`) so the opener can name a config-sourced value to the operator. Tracking the
    source changes no resolved VALUE, so the no-config path stays byte-identical to before.
    """
    args._baud_flag = args.baud is not None
    args.backend, args._backend_source = _layer(
        args.backend, os.environ.get("ESP_PROBE_BACKEND"), cfg.get("backend"), "virtual")
    args.target, args._target_source = _layer(
        args.target, os.environ.get("ESP_PROBE_TARGET"), cfg.get("target"), None)
    if args.baud is None:
        args.baud = cfg.get("baud")         # None: no rate asked, none sent (the link keeps its own)
    # Stash for _dispatch's scan-seconds resolution (config sits below $ESP_PROBE_SCAN_SECS).
    args._cfg = cfg


def _config_source_notice(args) -> None:
    """Warn on stderr, BEFORE a backend opens, when the resolved backend/target came from the
    CONFIG FILE, or when $ESP_PROBE is set but will be ignored because a config value shadowed it.

    This is the anti-surprise guard for the redirect hazard behind the BLOCKER: a stale
    `probe use` default (e.g. `{"backend":"hci","target":"my-lock"}`) silently shadows an operator
    who exported `ESP_PROBE=tcp://...` expecting the virtual endpoint, so a `gatt write` they
    believe hits the in-process virtual model instead writes a real peripheral's RX with no signal.
    Naming the source + path makes that redirect impossible to miss.

    It fires ONLY on a config-sourced backend/target (or a config value that shadows $ESP_PROBE),
    so a run with NO config file emits nothing and stays byte-identical to before (the regression
    contract). Flags and $ESP_PROBE_*/env are explicit per-invocation/per-shell operator intent and
    are deliberately NOT nagged about. Called on every verb that actually opens a backend to talk to
    a target (info included, as the diagnostic); `use`/`wizard` return before this and stay quiet.
    """
    path = config.config_path()
    backend_src = getattr(args, "_backend_source", None)
    target_src = getattr(args, "_target_source", None)

    from_config = []
    if backend_src == "config":
        from_config.append(f"backend {args.backend!r}")
    if target_src == "config":
        from_config.append(f"target {args.target!r}")
    if from_config:
        print(f"probe: using {' '.join(from_config)} from {path} "
              f"(override with --backend/--target or 'probe use --clear')", file=sys.stderr)

    # $ESP_PROBE (the documented virtual endpoint) is read by VirtualBackend ONLY when the backend
    # is virtual AND no target was resolved above it. If it is set but a CONFIG value steered us off
    # that path, say so explicitly rather than silently ignoring the endpoint the operator exported.
    esp_probe = os.environ.get("ESP_PROBE")
    if not esp_probe:
        return
    if args.backend == "virtual" and args.target is None:
        return                                  # $ESP_PROBE is actually in use; nothing to warn
    if args.backend != "virtual" and backend_src == "config":
        why = f"config sets backend {args.backend!r} (not virtual)"
    elif args.backend == "virtual" and args.target is not None and target_src == "config":
        if args.target == esp_probe:
            return                              # the same endpoint either way: nothing ignored
        why = f"config sets target {args.target!r}"
    else:
        return                                  # shadowed by an explicit flag/env: intended, quiet
    print(f"probe: $ESP_PROBE is set ({esp_probe!r}) but not being used: {why} "
          f"(clear it with 'probe use --clear' or override with --backend/--target)",
          file=sys.stderr)


def _print_friendly_help() -> None:
    """Bare `probe` on a non-tty: a friendly nudge + copy-pasteable examples (never input())."""
    print("probe - one CLI for the physical layer.")
    print("Run `probe` in a terminal for a guided wizard, or use a verb directly:")
    print("  probe info                   # backend, protocol, and capabilities")
    print("  probe scan                   # see what is on the protocol")
    print("  probe use hci --target NAME  # remember a default backend/target")
    print("  probe use --show             # show the stored + effective defaults")
    print("  probe --help                 # the full command list")


def _cmd_use(args, cfg: dict) -> int:
    """`probe use`: persist/show/clear client defaults. Opens no backend, connects to nothing."""
    writes: dict = {}
    if args.use_backend is not None:
        writes["backend"] = args.use_backend
    if args.use_target is not None:
        writes["target"] = args.use_target
    if args.use_baud is not None:
        writes["baud"] = args.use_baud
    if args.use_scan_secs is not None:
        writes["scan_secs"] = args.use_scan_secs

    if (args.use_show or args.use_clear) and writes:
        raise UsageError("use --show/--clear cannot be combined with a write argument")

    if args.use_clear:
        removed = config.clear()
        print(f"cleared {config.config_path()}" if removed else "nothing to clear")
        return 0
    if args.use_show or not writes:
        # `probe use` with no write keys shows the current state (the least-surprising help for a
        # curious newbie); `--show` does the same explicitly.
        return _use_show(args, cfg)

    if "baud" in writes and writes["baud"] <= 0:
        raise UsageError(f"baud must be > 0 (got {writes['baud']})")
    if "scan_secs" in writes and writes["scan_secs"] <= 0:
        raise UsageError(f"--scan-secs must be > 0 (got {writes['scan_secs']:g})")
    config.save(writes)
    print("saved " + ", ".join(f"{k}={v}" for k, v in writes.items())
          + f" -> {config.config_path()}")
    return 0


def _use_show(args, cfg: dict) -> int:
    import json
    path = config.config_path()
    print(f"config: {path}")
    print(f"  stored: {json.dumps(cfg, sort_keys=True)}")
    print("  effective:")
    for key, value, source in config.effective(args, cfg):
        if key == "scan_secs" and source == "default":
            print(f"      {key:<9} = (medium default)")
        else:
            disp = "(none)" if value is None else value
            print(f"      {key:<9} = {str(disp):<10} ({source})")
    print("  (note: backend/target also read $ESP_PROBE_BACKEND/$ESP_PROBE_TARGET; the virtual "
          "backend falls back to $ESP_PROBE (tcp://host:port) only when no target is set above it; "
          "baud has no env var)")
    return 0


# Pure argument checks per leaf, run BEFORE any connection: an operator typo is a usage error
# (exit 2) that never spawns a daemon nor talks to a target. The same parsers run again at
# dispatch; they are cheap and deterministic.
def _nonneg(text, what):
    val = _parse_int(text, what)
    if val < 0:
        raise UsageError(f"{what} must be >= 0 (got {val})")
    return val


def _positive(text, what):
    val = _parse_int(text, what)
    if val <= 0:
        raise UsageError(f"{what} must be > 0 (got {val})")
    return val


_LEAF_CHECKS = {
    ("can", "send"): [("id", _nonneg, "arbitration id"), ("data", _parse_hex, "hex payload")],
    ("jtag", "resume"): [("addr", _nonneg, "address")],
    ("jtag", "read"): [("addr", _nonneg, "address"), ("words", _positive, "--words")],
    ("jtag", "write"): [("addr", _nonneg, "address"), ("word", _nonneg, "word")],
    ("jtag", "dump"): [("addr", _nonneg, "address"), ("len", _positive, "length")],
    ("spi", "read"): [("addr", _nonneg, "address"), ("len", _positive, "length")],
    ("spi", "write"): [("addr", _nonneg, "address"), ("hex", _hex_value, "spi write --hex")],
    ("spi", "reg"): [("write", _hex_value, "spi.reg value")],
    ("spi", "xfer"): [("hex", _hex_value, "spi xfer --hex")],
    ("spi", "dump"): [("addr", _nonneg, "address"), ("len", _positive, "length")],
    ("i2c", "read"): [("addr", _nonneg, "slave address"), ("reg", _nonneg, "register pointer"),
                      ("len", _positive, "length")],
    ("i2c", "write"): [("addr", _nonneg, "slave address"), ("reg", _nonneg, "register pointer"),
                       ("hex", _hex_value, "i2c write --hex")],
    ("i2c", "reg"): [("write", _hex_value, "i2c.reg value")],
    ("i2c", "dump"): [("addr", _nonneg, "slave address"), ("reg", _nonneg, "register pointer"),
                      ("size", _positive, "size")],
}

# The largest frame `inject -r` will read: it travels hex-encoded inside one wire message.
_INJECT_FILE_MAX = (wire.MAX_MSG - 4096) // 2


# A bare number (no 0x) is decimal, always: that does not change. What it says is one stderr line
# when the text reads like hex, before anything is sent. The rule, per kind of field:
#   - two digits or more (0 to 9 read the same either way), ASCII digits only (no sign, no `_`,
#     no leading 0: `0100` is refused as a number anyway), and the hex reading is a valid value of
#     the field, so a decimal that could not be meant as hex is never flagged (`104` is no 7-bit
#     I2C address in hex, `123456789` no 32-bit address);
#   - a CAN ID or an I2C slave address: always then. Both are written in hex wherever they come
#     from (candump, cansend, i2cdetect, datasheets), and `0x` costs nothing to the rare decimal;
#   - a memory address or a register pointer (SPI, JTAG, I2C) or a BLE handle: only when the text
#     is round in hex and not in binary (`1000`, `8000`, `100`: a multiple of 0x100 read as hex,
#     not of 256 read as decimal), or written at the field's full hex width (8 digits for a 32-bit
#     address, `20000000`; 4 for a handle). `4096`, `256`, `1024`, `12` pass in silence.
# Never a count, a length, a size, a speed or a timeout: those are decimal by habit.
# Kind: (largest value, full hex width, always when valid, hex digits shown).
_HEX_KINDS = {
    "can_id": (0x1FFFFFFF, None, True, None),
    "i2c_addr": (0x7F, None, True, 2),
    "addr": (0xFFFFFFFF, 8, False, 8),
    "reg": (0xFFFF, 4, False, None),
    "handle": (0xFFFF, 4, False, 4),
}

# The arguments of each leaf that name an address, an ID or a handle: (dest, kind, as named).
_ADDRESS_ARGS = {
    ("can", "send"): [("id", "can_id", "arbitration id")],
    ("gatt", "read"): [("handle", "handle", "handle")],
    ("gatt", "write"): [("handle", "handle", "handle")],
    ("jtag", "resume"): [("addr", "addr", "address")],
    ("jtag", "read"): [("addr", "addr", "address")],
    ("jtag", "write"): [("addr", "addr", "address")],
    ("jtag", "dump"): [("addr", "addr", "address")],
    ("spi", "read"): [("addr", "addr", "address")],
    ("spi", "write"): [("addr", "addr", "address")],
    ("spi", "dump"): [("addr", "addr", "address")],
    ("i2c", "read"): [("addr", "i2c_addr", "slave address"), ("reg", "reg", "register pointer")],
    ("i2c", "write"): [("addr", "i2c_addr", "slave address"), ("reg", "reg", "register pointer")],
    ("i2c", "dump"): [("addr", "i2c_addr", "slave address"), ("reg", "reg", "register pointer")],
}


def _probably_hex(text, kind: str) -> bool:
    """Whether `text`, a number typed without 0x, reads like hex meant for a field of `kind` (see
    _HEX_KINDS for the rule)."""
    if not (isinstance(text, str) and text.isascii() and text.isdigit()) \
            or len(text) < 2 or text[0] == "0":
        return False
    top, width, always, _ = _HEX_KINDS[kind]
    as_hex = int(text, 16)
    if as_hex > top:
        return False
    if always:
        return True
    return len(text) == width or (as_hex % 0x100 == 0 and int(text) % 0x100 != 0)


def _warn_bare_decimals(args, sub) -> None:
    """One stderr line per address, ID or handle that was typed as decimal but reads like hex,
    naming the value it is taken as, in hex. stdout is left as it is, for scripts."""
    for dest, kind, what in _ADDRESS_ARGS.get((args.verb, sub), []):
        text = getattr(args, dest, None)
        if not _probably_hex(text, kind):
            continue
        value = int(text)
        if kind == "can_id":
            digits = 3 if value <= 0x7FF else 8         # a standard ID, else an extended one
        elif kind == "reg":
            digits = 2 if value <= 0xFF else 4
        else:
            digits = _HEX_KINDS[kind][3]
        print(f"probe: warning: {what} {text} is decimal, 0x{value:0{digits}x}; for hex, write "
              f"0x{text}", file=sys.stderr)


def _esp_data_room(verb: str, **op_args) -> int:
    """The most bytes of content (`data`, sent as hex) one OP message for `verb` with these other
    arguments can carry: the wire's own ceiling (wire.MAX_MSG on the JSON body), less the rest of
    the message, halved by the hex. About 4 MiB."""
    framed = wire.encode({"t": wire.OP, "verb": verb, "args": {**op_args, "data": ""}})
    return (wire.MAX_MSG - (len(framed) - 4)) // 2


def _read_data_file(path: str, what: str, room: int) -> bytes:
    """The raw bytes of a content file, or one line that says why not: unreadable (exit 1, as for
    `inject -r`), empty or larger than one wire message (usage errors). At most room + 1 bytes are
    read, so a device or a pipe that never ends (/dev/zero) is refused, not read whole."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(room + 1)
            try:
                st = os.fstat(fh.fileno())
                size = st.st_size if stat.S_ISREG(st.st_mode) else None
            except OSError:
                size = None
    except OSError as e:
        raise ProbeError(f"cannot read the {what} file {path}: {e.strerror or e}")
    if not data:
        raise UsageError(f"the {what} file {path} is empty")
    if len(data) > room:
        shown = f"{size} bytes" if size and size > room else f"more than {room} bytes"
        raise UsageError(f"the {what} file {path} is {shown}; one wire message carries at most "
                         f"{room} bytes of it (sent as hex), nothing was sent")
    return data


def _esp_content(args) -> None:
    """`esp write-flash` and `esp burn-key`: the content as hex, or read from --data-file, one of
    the two. A file's bytes become the hex the command already sends, so every check after this
    (the key block, the hex, the target's verdict) is the same for both forms."""
    if args.esp_cmd == "write-flash":
        if args.data is not None and args.data_file is not None:
            raise UsageError("write-flash takes the image as hex (DATA) or --data-file FILE, "
                             "not both")
        if args.data is None and args.data_file is None:
            raise UsageError("write-flash needs the image: as hex (DATA) or --data-file FILE")
        if args.data_file is not None:
            room = _esp_data_room("esp.write_flash", region=str(args.region),
                                  encrypt=bool(args.encrypt))
            args.data = _read_data_file(args.data_file, "image", room).hex()
    elif args.data_file is not None:            # burn-key: argparse already made them exclusive
        room = _esp_data_room("esp.burn_key", block=str(args.block), purpose=str(args.purpose))
        args.data = _read_data_file(args.data_file, "key", room).hex()


def _prevalidate(args) -> None:
    """Every check that needs no target, so a usage error never opens a connection."""
    if args._baud_flag and args.baud <= 0:
        raise UsageError(f"--baud must be > 0 (got {args.baud})")
    if args.spi_hz is not None:
        _parse_hz(args.spi_hz)
        if args.backend != "ftdi":
            raise UsageError("--spi-hz sets the clock of a real SPI adapter: it applies to "
                             "--backend ftdi only")
    sub = None
    for attr in ("gatt_cmd", "can_cmd", "uart_cmd", "jtag_cmd", "spi_cmd", "i2c_cmd",
                 "esp_cmd", "subghz_cmd"):
        sub = getattr(args, attr, None) or sub
    for attr, check, what in _LEAF_CHECKS.get((args.verb, sub), []):
        val = getattr(args, attr, None)
        if val is not None:
            check(val, what)
    if getattr(args, "tap", None) is not None and args.tap < 0:
        raise UsageError(f"--tap must be >= 0 (got {args.tap})")
    if getattr(args, "cs", None) is not None and args.cs < 0:
        raise UsageError(f"--cs must be >= 0 (got {args.cs})")
    if args.verb in ("sniff", "scan") or (args.verb == "can" and args.can_cmd == "dump"):
        _capture_bounds(args)
    if args.verb in ("sniff", "inject", "replay") and any(
            getattr(args, k, None) is not None for k in ("freq", "mod", "rate")):
        _radio_params(args, "subghz")           # value syntax; the protocol check needs the target
    if args.verb == "inject":
        if args.hex:
            _parse_hex(args.hex, "inject --hex")
        elif args.read:
            # Read it HERE, bounded: a file's size says nothing for a device or a pipe
            # (/dev/zero has size 0 and never ends), so read at most one byte past the limit.
            try:
                with open(args.read, "rb") as fh:
                    frame = fh.read(_INJECT_FILE_MAX + 1)
            except OSError as e:
                raise ProbeError(f"cannot read frame file {args.read}: {e.strerror}")
            if len(frame) > _INJECT_FILE_MAX:
                raise UsageError(f"frame file {args.read} is larger than one wire message can "
                                 f"carry ({_INJECT_FILE_MAX} bytes)")
            args._inject_frame = frame
    if args.verb == "uart" and args.uart_cmd in ("read", "send"):
        _require_timeout(args.timeout, "-t/--timeout")
    if args.verb == "uart" and args.uart_cmd == "send" and args.expect is not None:
        import re
        try:
            re.compile(args.expect)
        except re.error as e:
            raise UsageError(f"invalid --expect regex: {e}")
    if args.verb == "esp" and args.esp_cmd in ("write-flash", "burn-key"):
        _esp_content(args)
    # Last: a command refused above says only why, with no warning on top.
    _warn_bare_decimals(args, sub)


def _remote_tcp_target(backend) -> bool:
    """Whether `backend` is the tcp:// tunnel to a host that is not this machine (a lab)."""
    if getattr(backend, "_transport_label", None) != "virtual":
        return False
    try:
        host, _ = backend._endpoint()
    except Exception:
        return False
    host = host.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return False
    import ipaddress
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True                             # a name: a lab host such as espilon.net


def _cmd_release(args) -> int:
    """`probe release`: stop the local bridge a hardware backend keeps for its target."""
    if args.backend == "virtual":
        raise UsageError("`probe release` stops the local bridge of a hardware backend "
                         "(--backend serial|socketcan|hci|ftdi); a tcp:// target has none")
    backend = _make_backend(args.backend, args.target, baud=args.baud, verb="release")
    # The target as typed (a serial backend keys its bridge on the device's real path).
    shown = _txt(getattr(backend, "shown", backend.endpoint), limit=200)
    if args.backend == "hci" and backend.endpoint == "any":
        shown = "the default adapter"            # an hci bridge started without --target
    if backend.release():
        print(f"released the {args.backend} bridge for {shown}")
    else:
        print(f"no {args.backend} bridge running for {shown}")
    return 0


def _refuse_off_host(args) -> None:
    """What this host cannot do (core/platforms.py), refused in one line before any connection
    or spawn: a backend bound to another OS, and `uart console` without a POSIX terminal."""
    refusal = platforms.backend_refusal(args.backend)
    if refusal is None and args.verb == "uart" and args.uart_cmd == "console":
        refusal = platforms.console_refusal()
    if refusal is not None:
        raise ProbeError(refusal)


class _UsageExit(SystemExit):
    """Exit status 2 for a usage error. The message is printed to stderr when raised (a SystemExit
    with an int code prints nothing itself), and `str()` still returns it for in-process callers."""

    def __init__(self, message: str):
        super().__init__(2)
        self.message = message

    def __str__(self) -> str:
        return self.message


def _debug() -> bool:
    return os.environ.get("PROBE_DEBUG", "") not in ("", "0")


# Every failure line is rendered through the shared safe rendering: a message can carry text the
# target sent (an ERROR msg, a malformed field), and no raw control byte may reach the terminal.
_ERR_LIMIT = 1000


def _fail(e) -> SystemExit:
    return SystemExit(f"probe: {_txt(str(e), limit=_ERR_LIMIT)}")


class _PipeGuard:
    """stdout (or its binary buffer) for one run on Windows. A write there to a pipe whose reader
    went away (`probe ... | more` quitting early) fails with OSError EINVAL, CPython's mapping of
    the pipe's ERROR_NO_DATA, where POSIX raises BrokenPipeError. The guard turns exactly that,
    and only for a write or flush of stdout itself, into BrokenPipeError, so it ends the run
    quietly as on POSIX. An EINVAL from anything else (a pcap on a share that went away) is not
    stdout's and surfaces as the error it is."""

    def __init__(self, stream):
        self._stream = stream

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except BrokenPipeError:
            raise
        except OSError as e:
            if e.errno == errno.EINVAL:
                raise BrokenPipeError(errno.EPIPE, "the reader of stdout went away") from None
            raise

    def write(self, data):
        return self._call(self._stream.write, data)

    def flush(self):
        return self._call(self._stream.flush)

    @property
    def buffer(self):
        return _PipeGuard(self._stream.buffer)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _on_windows() -> bool:
    """Where a closed stdout is an EINVAL (a function, so a test can ask without changing os)."""
    return os.name == "nt"


def _stdout_gone(e: BaseException) -> bool:
    """Whether `e` is a write to a stdout whose reader went away (`probe ... | head -1`): a
    BrokenPipeError, which _PipeGuard also raises for Windows' EINVAL on stdout."""
    return isinstance(e, BrokenPipeError)


def _silence_stdout() -> None:
    """The reader of stdout went away (`probe ... | head -1`): point stdout at /dev/null so the
    interpreter's final flush cannot print a broken-pipe traceback, and leave quietly."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass


def main(argv: list[str] | None = None) -> int:
    """The `probe` entry point: 0 success, 1 the operation failed, 2 usage error.

    Every failure is one `probe: ...` line on stderr and never a traceback, including an exception
    nobody anticipated; PROBE_DEBUG=1 re-raises instead, for support. A closed stdout (a pipe whose
    reader exited) ends the run silently with status 1."""
    escape_unencodable_output()
    guarded = _on_windows() and not isinstance(sys.stdout, _PipeGuard)
    if guarded:
        sys.stdout = _PipeGuard(sys.stdout)
    try:
        return _guarded(lambda: _main(argv))
    finally:
        if guarded and isinstance(sys.stdout, _PipeGuard):
            sys.stdout = sys.stdout._stream


def _guarded(run) -> int:
    """Run `run()` and turn every failure into the SystemExit `main` documents. `probe shell` runs
    each of its lines through it too, so a line fails with the words the command line uses."""
    try:
        with warnings.catch_warnings():
            # A probe warning raised by the library (a CAN capture in the wrong byte order) is one
            # `probe: warning: ...` line, like the CLI's own; any other warning keeps Python's form.
            from .core.frame import CanIdOrderWarning
            warnings.simplefilter("always", CanIdOrderWarning)
            default_show = warnings.showwarning

            def show(message, category, filename, lineno, file=None, line=None):
                if issubclass(category, CanIdOrderWarning):
                    print(f"probe: warning: {_txt(str(message), limit=_ERR_LIMIT)}",
                          file=sys.stderr)
                else:
                    default_show(message, category, filename, lineno, file, line)
            warnings.showwarning = show
            rc = run()
        sys.stdout.flush()
        return rc
    except SystemExit as done:
        # argparse (--help, --version, a usage error) exits from inside parse_args: its output may
        # still sit in the stdout buffer, so flush here, where a closed pipe can still be silenced.
        try:
            sys.stdout.flush()
        except OSError as e:
            if isinstance(done.code, str):
                raise done from None        # already a failure line: it says more than the flush
            if not _stdout_gone(e):
                # The output could not be written (a full disk): say so rather than exit 0, or
                # let the flush error replace the line the run was ending with.
                raise SystemExit(f"probe: cannot write the output: "
                                 f"{_txt(str(e), limit=_ERR_LIMIT)}") from None
            _silence_stdout()
            raise SystemExit(1) from None
        raise
    except UsageError as e:
        if _debug():
            raise
        msg = f"probe: {_txt(str(e), limit=_ERR_LIMIT)}"
        print(msg, file=sys.stderr)
        raise _UsageExit(msg) from None
    except BrokenPipeError:
        _silence_stdout()
        raise SystemExit(1) from None
    except ProbeError as e:
        # An operation failure raised before any target was involved (an unreadable frame file).
        if _debug():
            raise
        raise _fail(e) from None
    except KeyboardInterrupt:
        if _debug():
            raise
        print("probe: interrupted", file=sys.stderr)
        raise SystemExit(130) from None
    except Exception as e:
        if _debug():
            raise
        raise SystemExit(f"probe: internal error: {_txt(str(e), limit=_ERR_LIMIT)} "
                         "(set PROBE_DEBUG=1 for the traceback)") from None


# Global options a client-only command cannot use: they would be parsed and dropped.
_GLOBALS = (("--backend", "backend"), ("--target", "target"), ("--baud", "baud"),
            ("--spi-hz", "spi_hz"))


def _undecodable(text: str) -> str | None:
    """`text` with each byte that was not UTF-8 shown as \\xNN, or None when it was all UTF-8.
    Python hands such a byte of argv over as a lone surrogate (U+DC80 to U+DCFF; on Windows argv
    is UTF-16 and a lone surrogate there is not text either)."""
    if not any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        return None
    return "".join(f"\\x{ord(c) - 0xDC00:02x}" if 0xDC80 <= ord(c) <= 0xDCFF
                   else (f"\\u{ord(c):04x}" if 0xD800 <= ord(c) <= 0xDFFF else c) for c in text)


def _file_dests(parser: argparse.ArgumentParser, args) -> set[str]:
    """The dests of the file-name options (`_mark_file_options`) of the command `args` ran: the
    parser, then each sub-command chosen, so `--write` counts as a file only under `sniff`, `can
    dump` or a `dump` verb, never under `spi reg`."""
    found: set[str] = set()
    while parser is not None:
        nxt = None
        for a in parser._actions:
            if isinstance(a, argparse._SubParsersAction):
                nxt = a.choices.get(getattr(args, a.dest, None))
            elif getattr(a, "probe_file", False):
                found.add(a.dest)
        parser = nxt
    return found


def _refuse_non_utf8(args, parser: argparse.ArgumentParser | None = None) -> None:
    """One usage line for an argument that is not UTF-8 text, before it is sent, stored in the
    config or resolved as a host name, where it failed as a raw codec message. A file name keeps
    its bytes (`_file_dests`)."""
    files = _file_dests(parser or build_parser(), args)
    for dest, value in vars(args).items():
        if not isinstance(value, str) or dest in files:
            continue
        shown = _undecodable(value)
        if shown is not None:
            raise UsageError(f"an argument is not UTF-8 text: '{_txt(shown, limit=80)}' (probe "
                             "reads its arguments as UTF-8; check the terminal's locale or the "
                             "script that built the command)")


def _main(argv: list[str] | None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _refuse_non_utf8(args, parser)
    cfg = config.load()

    if args.verb in (None, "demo", "use", "wizard", "shell"):
        given = [flag for flag, dest in _GLOBALS if getattr(args, dest) is not None]
        if given:
            where = f"`probe {args.verb}`" if args.verb else "probe without a verb"
            raise UsageError(f"{', '.join(given)} do not apply to {where}"
                             + (" (use `probe use --target/--baud` to store defaults)"
                                if args.verb == "use" else ""))

    if args.verb is None:
        # Bare `probe`: an interactive terminal gets the wizard; a piped/CI invocation gets help.
        # Check BOTH stdin and stdout so `probe > log` never drops into a menu it cannot show, and
        # NEVER call input() on a non-tty (it would hang a pipeline).
        if sys.stdin.isatty() and sys.stdout.isatty():
            from . import wizard
            return wizard.run(cfg)
        _print_friendly_help()
        return 0

    if args.verb == "demo":
        # A self-contained onboarding tour: spins a bundled toy target and drives it. Opens no
        # user backend and needs no ESP_PROBE / hardware, so it runs straight after install.
        from . import demo
        return demo.run()

    if args.verb == "use":
        return _cmd_use(args, cfg)

    if args.verb == "wizard":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("probe: wizard needs an interactive terminal (stdin/stdout are not a tty)")
        from . import wizard
        return wizard.run(cfg)

    if args.verb == "shell":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("probe: shell needs an interactive terminal (stdin/stdout are not a "
                             "tty); in a script, run the commands themselves")
        from . import shell
        return shell.run(cfg, args.address)

    return _run(args, cfg)


def _run(args, cfg: dict, on_open=None) -> int:
    """Run one parsed command against its target: resolve, check, open, dispatch, close.

    `on_open(backend)`, when given, is called once the target answered and before anything is sent
    to it; a ProbeError it raises ends the command there (`probe shell` checks that the lab is
    still the one it connected to)."""
    if args.target is not None and not args.target.strip():
        # An empty (or blank) --target used to fall through to $ESP_PROBE_TARGET, the config, or the default
        # device (/dev/ttyUSB0 for serial): a command aimed at nothing must not reach something.
        raise UsageError("--target is empty: name the device or the address it should reach "
                         "(--target /dev/ttyUSB0, --target COM3, --target tcp://HOST:PORT), or "
                         "leave --target out")
    _resolve_config_defaults(args, cfg)
    _refuse_a_blank_target(args)
    args._backend_status = _backend_status(args.backend, args._backend_source)
    _prevalidate(args)
    _refuse_off_host(args)
    if args.verb == "release":
        return _cmd_release(args)
    spi_hz = _parse_hz(args.spi_hz) if args.spi_hz is not None else None
    _config_source_notice(args)
    backend = _make_backend(args.backend, args.target, baud=args.baud, verb=args.verb)
    if spi_hz is not None:
        backend.link_config = {**getattr(backend, "link_config", {}), "spi_hz": spi_hz}
    if args._backend_status == "experimental":
        print(f"probe: backend '{args.backend}' is experimental, see "
              f"{_EXPERIMENTAL_DOC.format(backend=args.backend)}",
              file=sys.stderr)
    if args.verb == "uart" and args.uart_cmd == "console":
        # Keys typed before probe started were meant for the shell, not the device: drop them.
        # Keys typed from here on reach the device once attached (core/console.py).
        from .core import console
        try:
            stdin_fd = sys.stdin.fileno()
        except (AttributeError, OSError, ValueError):
            stdin_fd = None                 # no real stdin: the console refuses it right after
        if stdin_fd is not None:
            console.drop_type_ahead(stdin_fd)
    try:
        backend.open()
    except ProbeError as e:
        # The handshake's own verdicts (silent target, newer wire) are already operator-worded.
        if _debug():
            raise
        raise _fail(e)
    except Exception as e:
        if _debug():
            raise
        hint = ""
        if isinstance(e, ConnectionRefusedError) and _remote_tcp_target(backend):
            # Nothing listens on that tcp:// port: on a lab, a lab not started (or stopped) or a
            # port mistyped. A target on this machine (127.0.0.1, localhost, ::1) is the user's
            # own, and a local hardware backend's port is probe's: no lab to ask about.
            hint = " (is the lab started, and is the port the one its panel shows?)"
        raise _fail(f"cannot connect: {e}{hint}")
    try:
        if on_open is not None:
            on_open(backend)
        proto = backend.capabilities().protocol
        if args._baud_flag and proto != "uart":
            raise UsageError(f"--baud sets a UART line rate: it does not apply to protocol "
                             f"'{_txt(proto, limit=40)}'")
        return _dispatch(args, backend)
    except (UsageError, BrokenPipeError):
        raise
    except NotImplementedError as e:
        # A backend that defensively refused a verb the gate did not catch. Render clean.
        if _debug():
            raise
        verb = str(e) or "operation"
        raise _fail(f"'{verb}' is not supported by this backend")
    except (ProbeError, wire.ProtocolError, RuntimeError, OSError, ValueError,
            AttributeError, TypeError, KeyError, struct.error, OverflowError) as e:
        # AttributeError/TypeError/KeyError/struct.error/OverflowError are a backstop: a malformed
        # backend response is partly attacker-influenced with a remote target, and the protocol
        # layer must already refuse it cleanly (a hostile ts is coerced in Frame.from_msg and
        # clamped in PcapWriter, never reaching struct.pack or a float() overflow). If any future
        # path still lets a malformed value through, it surfaces here as a clean `probe: ...`
        # line, never a raw traceback.
        if _debug():
            raise
        raise _fail(e)
    finally:
        backend.close()


if __name__ == "__main__":
    raise SystemExit(main())
