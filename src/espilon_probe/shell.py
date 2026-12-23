"""`probe shell`: a prompt that keeps the lab between commands (stdlib only).

It holds NO protocol logic. Each line is a command line of `probe` without its first word, parsed
by the same parser and run by the same `cli._run`, so a line behaves and fails as the command does.

It holds no connection either: every line opens its own, as the command line does. A server drops
a connection that stays quiet (10 s for probe-bridge), a UART connection cannot go back to commands
once it streams, and a second terminal must be able to use the lab. A lab keeps its state in its
container, not in the connection, so nothing is lost between two lines.

What it keeps is the address and what answered there (the server and its capabilities). A lab that
stops frees its port, and another lab can get it: when what answers has changed, the command is not
sent. Two labs that announce the same thing cannot be told apart, nor can a lab from its own
restart: the wire carries no instance identity.

A name given with `name` is replaced by what it stands for before the line runs: the command line
never sees it. Names are kept in memory, for what answered, so they are back when the lab restarts.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
import time

from .core import wire
from .core.errors import ConnectionClosed, ProbeError, Unreachable
from .core.render import safe_text

# How long `connect` waits for a lab whose port is not open yet: a lab page shows the address a few
# seconds before the lab listens.
START_WAIT = 15.0
_RETRY_EVERY = 0.5

# What a server reports about the line itself: it changes while the lab stays the same.
_VOLATILE_META = ("baud", "line_baud", "rx_dropped")
_MAX_BAUD = 100_000_000

# The verb group of each protocol: `read 0x0003` on a BLE lab is `gatt read 0x0003`.
_GROUPS = {"ble": "gatt", "can": "can", "uart": "uart", "jtag": "jtag", "spi": "spi",
           "i2c": "i2c", "esp": "esp", "subghz": "subghz"}
_ALIASES = {("gatt", "ls"): "enum"}
# The commands whose first word is a thing of the lab that `name` can name, and the kind of thing.
_NAMED = {("gatt", "read"): "a handle or a UUID", ("gatt", "write"): "a handle or a UUID",
          ("can", "send"): "an arbitration ID"}
# The listings that show the names, matched on the first column (and the second, a UUID, for BLE).
_LISTINGS = (("gatt", "enum"), ("scan",))
# Bluetooth SIG numbers a listing can hold: the rest of a table is the vendor's own.
_SIG_UUID = re.compile(r"^(?:0000)?([0-9a-f]{4})(?:-0000-1000-8000-00805f9b34fb)?$", re.I)
_SIG = {"1800": "Generic Access", "1801": "Generic Attribute", "180a": "Device Information",
        "180f": "Battery", "2803": "declaration", "2901": "description",
        "2902": "notification switch", "2a00": "Device Name", "2a01": "Appearance",
        "2a05": "Service Changed", "2a19": "Battery Level", "2a24": "Model Number",
        "2a25": "Serial Number", "2a26": "Firmware Revision", "2a27": "Hardware Revision",
        "2a28": "Software Revision", "2a29": "Manufacturer Name"}
_REDIRECTS = ("|", ">", ">>", "<", "&&", "||", ";", "&")
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_HEX = re.compile(r"^[0-9A-Fa-f]+$")
_UUID = re.compile(r"^(?:[0-9A-Fa-f]{4}|[0-9A-Fa-f]{8}|[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})$")
# Commands of `probe` that make no sense against the lab the prompt holds.
_NOT_HERE = ("use", "wizard", "demo", "shell", "release")
_BUILTINS = {
    "connect": "connect to a lab: paste its ESP_PROBE line, or connect tcp://HOST:PORT",
    "disconnect": "forget the lab (the lab itself keeps running)",
    "baud": "UART labs: read and write at this line rate (baud 9600); alone, show it",
    "name": "BLE and CAN labs: name 0x0013 secret, then read secret; alone, list the names; "
            "name -d secret forgets one",
    "cli": "show the last command as you would type it outside this prompt",
    "help": "this list; help COMMAND for its options",
    "exit": "leave (Ctrl-D too)",
}

_EXPORT = re.compile(r"""^(?:export\s+|set\s+|\$env:)?ESP_PROBE\s*=\s*(["']?)([^"'#;]*)\1\s*;?\s*(?:#.*)?$""", re.I)
_HOST_PORT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*:[0-9]{1,5}$")


def pasted_address(line: str) -> str | None:
    """The tcp:// address in what a lab page gives to copy (`export ESP_PROBE=tcp://...`, its
    PowerShell form, the bare address, `HOST:PORT`), or None when `line` is something else."""
    line = line.strip()
    m = _EXPORT.match(line)
    text = m.group(2).strip() if m else line
    if text.startswith("tcp://") and not re.search(r"\s", text):
        return text
    if _HOST_PORT.match(text):
        return "tcp://" + text
    return None


def without_comment(line: str) -> str:
    """`line` without a trailing `# comment`, as a shell drops it. A `#` that is quoted, glued to
    a word before it, or followed by more than a space (`#ff0000`) is kept: it is data."""
    quote, i, escaped = "", 0, -1
    while i < len(line):
        c = line[i]
        if c == "\\" and quote != "'" and os.name != "nt":
            i += 1
            escaped = i
        elif quote:
            quote = "" if c == quote else quote
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or line[i - 1].isspace() and escaped != i - 1) and line[i + 1:i + 2] in ("", " ", "\t"):
            return line[:i].rstrip()
        i += 1
    return line


def split(line: str) -> list[str]:
    """`line` in words, quotes as in a shell. On Windows a backslash is a path separator."""
    lex = shlex.shlex(line, posix=True, punctuation_chars=False)
    lex.whitespace_split = True
    lex.commenters = ""
    if os.name == "nt":
        lex.escape = ""
    return list(lex)


class Shell:
    def __init__(self, cfg: dict, read_line=input):
        from . import cli
        self.cli = cli
        self.cfg = cfg
        self.read_line = read_line
        self.parser = cli.build_parser()
        self.verbs = self._subcommands(self.parser)
        self._forget_epilogs(self.parser)
        self.handles: list[str] = []        # the first column of the last `ls`, for Tab
        self._found: list[str] = []         # what Tab offers for the word being completed
        self.address: str | None = None
        self.seen: tuple | None = None      # what answered there, see _identity
        self.offered: list[str] = []
        self.baud: int | None = None        # UART: the line rate asked for, None for the lab's own
        self.left: tuple | None = None      # (address, what answered, rate) at `disconnect`
        self.lost = False
        self.last: list[str] | None = None  # the last command, as `probe` words, and its rate
        self.last_baud: int | None = None
        self.named: list[tuple] = []        # (what answered, {name: handle, UUID or ID})
        self.wanted: str | None = None      # the last address given, for a bare `connect`

    @staticmethod
    def _subcommands(parser) -> dict:
        import argparse
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action.choices
        return {}

    def _forget_epilogs(self, parser) -> None:
        """The help of each command ends on where --target goes: the prompt holds the target."""
        for sub in self._subcommands(parser).values():
            if "--target" in (sub.epilog or ""):
                sub.epilog = None
            self._forget_epilogs(sub)

    def _parse(self, words: list[str]):
        """The parsed line, or None once its error (or its help) is printed. An argument too many
        shows the usage of its own command, where argparse shows the one of `probe`."""
        try:
            args, extra = self.parser.parse_known_args(words)
        except SystemExit:
            return None
        if not extra:
            return args
        leaf = self.parser
        for word in words[:2]:
            leaf = self._subcommands(leaf).get(word, leaf)
        sys.stdout.flush()
        leaf.print_usage(sys.stderr)
        self._say_err(f"probe: unrecognized arguments: {safe_text(' '.join(extra), limit=120)}")
        if any(w in _REDIRECTS for w in extra):
            self._say_err("This prompt has no pipe and no redirection. Type `cli` after a command "
                          "to get it for an ordinary terminal. To send such a character, put the "
                          "text in quotes.")
        return None

    # -- what can be typed --------------------------------------------------------------------
    def group(self) -> str | None:
        return _GROUPS.get(self.seen[0]) if self.seen else None

    def short_commands(self) -> list[str]:
        """The commands of the lab's own protocol, typed without their group."""
        group = self.group()
        if group is None or (group != "can" and group not in self.offered):
            return []
        needs = self.cli._CAN_REQUIRES if group == "can" else {}
        names = [n for n in self._subcommands(self.verbs[group])
                 if n not in self.verbs and n not in _BUILTINS
                 and needs.get(n, group) in (group, *self.offered)]
        aliased = {full for (g, _), full in _ALIASES.items() if g == group}
        return sorted([n for n in names if n not in aliased]
                      + [a for g, a in _ALIASES if g == group])

    def _builtins(self) -> list[str]:
        return [n for n in _BUILTINS if (n != "baud" or self.group() == "uart")
                and (n != "name" or self._takes_names())]

    def _takes_names(self) -> bool:
        return any(g == self.group() for g, _ in _NAMED)

    def names(self) -> dict:
        """The names given on this lab. Another lab starts with none."""
        for seen, names in self.named:
            if seen == self.seen:
                return names
        return {}

    def core_commands(self) -> list[str]:
        """`info`, and the commands without a group that this lab serves."""
        if self.seen is None:
            return []
        return ["info"] + [v for v in ("scan", "sniff", "inject", "replay") if v in self.offered]

    def words(self) -> list[str]:
        return sorted({*self._builtins(), *self.short_commands(), *self.core_commands()})

    def expand(self, words: list[str]) -> list[str]:
        """The `probe` words for what was typed: `read 0x3` on a BLE lab is `gatt read 0x3`."""
        first, rest = words[0], words[1:]
        group = self.group()
        if first in self.verbs or group is None or (
                first not in self.short_commands()
                and first not in self._subcommands(self.verbs[group])):
            return words
        sub = _ALIASES.get((group, first), first)
        if group == "uart" and sub in ("send", "write") and len(rest) > 1 \
                and not any(w.startswith("-") or w in _REDIRECTS for w in rest):
            rest = [" ".join(rest)]          # `send led on`: the line takes one text, no quotes needed
        return [group, sub, *rest]

    def _with_names(self, words: list[str]) -> list[str]:
        """`words` with the name of a handle or an ID replaced by it. Only where one is expected:
        the data of a write is sent as typed, even when it reads like a name."""
        if tuple(words[:2]) in _NAMED:
            for i in range(2, len(words)):
                if not words[i].startswith("-") or words[i][1:2].isdigit():
                    return [*words[:i], self.names().get(words[i], words[i]), *words[i + 1:]]
        return words

    def completions(self, before: str, text: str) -> list[str]:
        """What Tab offers for `text`, typed after `before`."""
        if not before.strip():
            return [w for w in self.words() if w.startswith(text)]
        words = before.split()
        if words[0] == "probe":
            words = words[1:]
        if words == ["name", "-d"] or (words and tuple(self.expand(words)) in _NAMED):
            handles = [] if words[0] == "name" else self.handles
            return sorted(n for n in self.names() if n.startswith(text)) + \
                [h for h in handles if h.startswith(text)]
        if words == ["name"]:
            return [h for h in self.handles if h.startswith(text)]
        return []

    # -- running ------------------------------------------------------------------------------
    def _guarded(self, run) -> SystemExit | None:
        """Run through the command line's own error mapping. None when it went well."""
        try:
            self.cli._guarded(run)
        except SystemExit as done:
            if isinstance(done.code, str):
                self._say_err(done.code)
            return done if done.code not in (0, None) else None
        except Exception as e:               # PROBE_DEBUG=1 lets it through: show it, keep the prompt
            import traceback
            traceback.print_exc()
            done = SystemExit(1)
            done.__context__ = e
            return done
        return None

    def _listed(self, run, table: bool) -> SystemExit | None:
        """Run a listing, and add the names to the lines of what they stand for."""
        import contextlib
        import io
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                return self._guarded(run)
        finally:
            lines = out.getvalue().splitlines()
            for line in lines:
                print(line + self._names_of(line.split()[:2], table))
            if table:
                self.handles = [w[0] for w in map(str.split, lines)
                                if w and re.match(r"^0x[0-9a-f]{4}$", w[0])][:2000] or self.handles

    def _names_of(self, columns: list[str], table: bool) -> str:
        if not columns:
            return ""
        # The first column is a number as the listing prints one (0x0011). The second is a UUID, even
        # when it is all digits: a name that stands for the handle 1234 is not the UUID 1234.
        number = self._key(columns[0]) if columns[0].startswith("0x") else None
        uuid = columns[1].lower() if table and len(columns) > 1 else None
        found = [n for n, value in self.names().items()
                 if self._key(value) in (number, uuid) and self._key(value) is not None]
        known = _SIG_UUID.match(uuid) if uuid else None
        label = _SIG.get(known.group(1).lower()) if known else None
        return (f"  ({label})" if label else "") + (f"  [{', '.join(found)}]" if found else "")

    @staticmethod
    def _key(text: str):
        """`0x0013` and `19` are one handle; a UUID has no case."""
        try:
            return int(text, 0)
        except ValueError:
            return text.lower()

    @staticmethod
    def _say_err(text: str) -> None:
        sys.stdout.flush()
        print(text, file=sys.stderr, flush=True)

    def _identity(self, backend) -> tuple:
        caps = backend.capabilities()
        meta = {k: v for k, v in caps.meta.items() if k not in _VOLATILE_META}
        name = meta.get("device")
        return (str(caps.protocol), name if isinstance(name, str) else None, str(caps.shape),
                getattr(backend, "server", None), caps.verbs, caps.channels, meta)

    def _still_the_same(self, backend) -> None:
        now = self._identity(backend)
        if now != self.seen:
            self.lost = True
            was, is_now = self._describe(self.seen), self._describe(now)
            change = (f"it was {was}, it is now {is_now}" if was != is_now else
                      f"still {is_now}, but it announces other commands or details")
            raise ProbeError(
                f"another lab answers at {self.address}: {change}. The command was not sent. Paste the address your lab page "
                "shows, or type `connect` to use this one")

    @staticmethod
    def _describe(seen: tuple) -> str:
        name = f" '{safe_text(seen[1], limit=60)}'" if seen[1] else ""
        return safe_text(seen[0], limit=40) + name

    def _own_target(self, words: list[str]) -> tuple[list[str], int | None] | None:
        """`words` without the options `cli` prints when they name this lab, and the rate they
        ask for. None, said, when they name another target."""
        rate = None
        words = list(words)
        while words and words[0].split("=")[0] in ("--target", "--backend", "--baud"):
            option, eq, value = words.pop(0).partition("=")
            if not eq:
                if not words:
                    self._say_err(f"probe: {option} takes a value")
                    return None
                value = words.pop(0)
            if option == "--baud":
                if not (value.isascii() and value.isdigit() and 0 < int(value[:12]) <= _MAX_BAUD):
                    self._say_err("probe: --baud takes one rate, as in: --baud 9600")
                    return None
                rate = int(value)
            elif value != ("virtual" if option == "--backend" else self.address):
                self._say_err(f"probe: {option} {safe_text(value, limit=80)} is not the lab this "
                              "prompt holds (`connect` changes it)")
                return None
        return words, rate

    def execute(self, words: list[str], rate: int | None = None) -> None:
        args = self._parse(words)
        if args is None:
            return
        if any(getattr(args, dest) is not None for _, dest in self.cli._GLOBALS):
            self._say_err("probe: this option does not apply here: the prompt holds the target "
                          "(`connect` changes it)")
            return
        words = self._with_names(words)
        args = self._parse(words)
        if args is None:
            return
        rate = self.baud if rate is None else rate
        self.last, self.last_baud = words, rate
        opened = []

        def on_open(backend):
            opened.append(True)
            self._still_the_same(backend)
            self.lost = False
        args.backend, args.target = "virtual", self.address
        args.baud = rate

        def run():
            self.cli._refuse_non_utf8(args, self.parser)
            return self.cli._run(args, cfg, on_open=on_open)
        # The stored defaults are for the devices of this machine: only the scan window applies.
        cfg = {k: v for k, v in self.cfg.items() if k not in ("backend", "target", "baud")}
        table = tuple(words[:2]) == ("gatt", "enum")
        if table or (self.names() and tuple(words[:1]) in _LISTINGS):
            failed = self._listed(run, table)
        else:
            failed = self._guarded(run)
        if failed is None or self.lost:
            return
        cause = failed.__context__
        if opened:
            if self._cut(cause) and not self._answers():
                self._lab_gone()             # it stopped while the command ran
        elif self._no_connection(cause):
            self._lab_gone()

    @staticmethod
    def _no_connection(e) -> bool:
        """Whether nothing answered as a lab. Not a busy lab, one that refused and said why, or a
        file of this machine: those are ProbeErrors with their own line."""
        return isinstance(e, (OSError, Unreachable)) or \
            (isinstance(e, RuntimeError) and not isinstance(e, ProbeError))

    @staticmethod
    def _cut(e) -> bool:
        return isinstance(e, (OSError, ConnectionClosed)) or \
            (isinstance(e, RuntimeError) and not isinstance(e, ProbeError))

    def _answers(self) -> bool:
        backend = self.cli._make_backend("virtual", self.address)
        try:
            backend.open()
        except Exception as e:
            return not self._no_connection(e)
        finally:
            backend.close()
        return True

    def _lab_gone(self) -> None:
        # Only a connection that failed reaches this: a usage error is status 2.
        self.lost = True
        self._say_err("The lab does not answer: it may have stopped or reached its time limit. "
                      "Start it again on its page, then paste its new ESP_PROBE line here.")

    # -- the prompt's own commands --------------------------------------------------------------
    def connect(self, address: str | None) -> bool:
        address = address or self.wanted or self.address
        if address is None:
            self._say_err("probe: connect to what? Paste the ESP_PROBE line of the lab page, or "
                          "type connect tcp://HOST:PORT")
            return False
        found = pasted_address(address)
        if found is None:
            self._say_err(f"probe: '{safe_text(address, limit=80)}' is not a lab address "
                          "(tcp://HOST:PORT). For a device on this machine, use the commands "
                          "outside this prompt for now: probe --backend serial --target DEVICE ...")
            return False
        self.wanted = found
        deadline = time.monotonic() + START_WAIT
        waiting = False
        while True:
            backend = self.cli._make_backend("virtual", found)
            try:
                backend.open()
                break
            except Exception as e:           # whatever answers there, the prompt stays
                if not self._starting(e):
                    self._cannot_connect(found, e)
                    return False
                if time.monotonic() >= deadline:
                    if waiting:
                        self._drop_typed()  # typed for a lab that never came
                    self._cannot_connect(found, e)
                    return False
                if not waiting:
                    waiting = True
                    print("nothing listens there yet, waiting for the lab to start "
                          "(Ctrl-C to stop) ...", flush=True)
                time.sleep(_RETRY_EVERY)
        try:
            seen = self._identity(backend)
            if found != self.address or seen != self.seen:
                self.handles = []
                self.baud = None            # another lab: its rate is not the last one's
            if self.address is None and self.left and self.left[:2] == (found, seen):
                self.baud = self.left[2]    # the same lab again: so is its rate
            self.seen = seen
            verbs = backend.capabilities().verbs
            self.offered = [v for v in verbs if isinstance(v, str)]
        finally:
            backend.close()
        self.address, self.lost, self.last = found, False, None
        print(f"connected to {self.where()}: {self._describe(self.seen)}")
        print("commands: " + " ".join(self.core_commands() + self.short_commands())
              + "   (help for more)")
        if self.group() == "uart":
            print(f"line rate: {self.baud} baud, as before" if self.baud is not None else
                  "line rate: not set. If what you read is garbage, try another: baud 9600")
        return True

    @staticmethod
    def _drop_typed() -> None:
        try:
            import termios
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except (ImportError, OSError, ValueError, AttributeError):
            pass                            # Windows, or not a terminal
        except termios.error:
            pass

    @staticmethod
    def _starting(e: Exception) -> bool:
        """Refused, or accepted and closed at once: a lab (or the proxy in front of it) starting."""
        return isinstance(e, (ConnectionRefusedError, ConnectionResetError)) or \
            (isinstance(e, RuntimeError) and str(e).startswith("handshake failed"))

    def _cannot_connect(self, address: str, e: Exception) -> None:
        if address == self.address and self._no_connection(e):
            self.lost = True
        if isinstance(e, wire.ProtocolError):
            e = ProbeError("what answers there is not a probe target")
        self._say_err(f"probe: cannot connect to {safe_text(address, limit=80)}: "
                      f"{safe_text(str(e), limit=300)}")
        if self._starting(e):
            self._say_err("Is the lab started, and is this the address its page shows now? It "
                          "changes each time the lab starts.")

    def where(self) -> str:
        return safe_text((self.address or "").removeprefix("tcp://"), limit=60)

    def disconnect(self) -> None:
        if self.address is None:
            print("not connected")
            return
        print(f"left {self.where()} (the lab keeps running: stop it on its page)")
        self.left = (self.address, self.seen, self.baud)
        self.address = self.seen = self.last = self.baud = self.wanted = None
        self.lost = False

    def show_cli(self) -> None:
        if self.last is None:
            print("no command yet")
            return
        rate = [] if self.last_baud is None else ["--baud", str(self.last_baud)]
        # Outside, a stored or exported backend would apply: name this one.
        other = os.environ.get("ESP_PROBE_BACKEND") or self.cfg.get("backend") or "virtual"
        backend = [] if other == "virtual" else ["--backend", "virtual"]
        print(shlex.join(["probe", *backend, "--target", self.address, *rate, *self.last]))
        stored = self.cfg.get("baud")
        if stored and self.last_baud is None and self.group() == "uart":
            self._say_err(f"(outside this prompt, the rate stored by `probe use` applies too: "
                          f"{safe_text(stored, limit=20)} baud)")

    def set_name(self, words: list[str]) -> None:
        if not self._takes_names():
            self._say_err("probe: name gives a name to a handle of a BLE lab or an ID of a CAN lab"
                          + ("" if self.seen is None else
                             f"; this one is {safe_text(self.seen[0], limit=40)}"))
            return
        names = self.names()
        if not words:
            for name, value in names.items():
                print(f"  {name:<16} {value}")
            if not names:
                print("no name yet: name 0x0013 secret")
            return
        if words[0] == "-d" and len(words) == 2:
            if names.pop(words[1], None) is None:
                self._say_err(f"probe: no name '{safe_text(words[1], limit=40)}' on this lab")
            return
        if len(words) != 2 or words[0].startswith("-"):
            self._say_err("probe: name takes what to name, then its name, as in: name 0x0013 secret")
            return
        value, name = words
        if self._valued(name) and not self._valued(value):
            value, name = name, value        # `name secret 0x0013`: only one reading is possible
        if not self._valued(value):
            kind = next(k for (g, _), k in _NAMED.items() if g == self.group())
            self._say_err(f"probe: '{safe_text(value, limit=40)}' is not {kind}")
            return
        if self.group() == "gatt" and re.match(r"^[0-9]{4}(?:[0-9]{4})?$", value):
            self._say_err(f"probe: {value} reads as the handle 0x{int(value):04x}. For that handle, "
                          f"type 0x{int(value):04x}; for the characteristic of UUID {value}, type "
                          "its handle, which `ls` shows")
            return
        if not _NAME.match(name) or _HEX.match(name):
            self._say_err(f"probe: '{safe_text(name, limit=40)}' cannot be a name: a letter, then "
                          "letters, digits, - or _ (32 at most), and not something that reads as "
                          "hex, like add or beef")
            return
        if not names:
            names = {}
            self.named = [(s, n) for s, n in self.named if s != self.seen] + [(self.seen, names)]
        names[name] = value
        print(f"{name} is {value}")

    def _valued(self, text: str) -> bool:
        """Whether `text` is what the command takes: a number, or a UUID on a BLE lab."""
        try:
            return int(text, 0) >= 0
        except ValueError:
            return self.group() == "gatt" and _UUID.match(text) is not None

    def set_baud(self, words: list[str]) -> None:
        if self.group() != "uart":
            self._say_err("probe: baud sets the line rate of a UART lab"
                          + ("" if self.seen is None else
                             f"; this one is {safe_text(self.seen[0], limit=40)}"))
            return
        if words:
            text = words[0]
            if len(words) > 1 or not (text.isascii() and text.isdigit()) or not 0 < int(text[:12]) <= _MAX_BAUD:
                self._say_err("probe: baud takes one rate, as in: baud 9600")
                return
            self.baud = int(text)
        print("not set: the lab uses its default, which may not be the device's rate. If what you "
              "read is garbage, try the usual ones: 9600, 19200, 38400, 57600, 115200"
              if self.baud is None else f"{self.baud} baud")

    def help(self, words: list[str]) -> None:
        if words and words[0] in _BUILTINS:
            print(f"{words[0]}: {_BUILTINS[words[0]]}")
            return
        if words:
            full = self.expand(words)
            if full[0] in self.verbs and full[0] not in _NOT_HERE:
                self.execute_help(full)
            else:
                self._unknown(words[0])
            return
        if self.seen is not None:
            group = self.group()
            subs = self._help_lines(self.verbs[group]) if group else {}
            tops = self._help_lines(self.parser)
            print(f"on this lab ({safe_text(self.seen[0], limit=40)}):")
            for name in self.core_commands():
                self._row(name, tops.get(name, ""))
            for name in self.short_commands():
                self._row(name, subs.get(_ALIASES.get((group, name), name), ""))
        else:
            print("Not connected: paste the ESP_PROBE line of your lab, then help lists its commands.")
        print("this prompt:")
        for name in self._builtins():
            self._row(name, _BUILTINS[name])

    def execute_help(self, words: list[str]) -> None:
        depth = 2 if len(words) > 1 and words[1] in self._subcommands(self.verbs[words[0]]) else 1
        try:
            self.parser.parse_args([*words[:depth], "--help"])
        except SystemExit:
            pass

    def _help_lines(self, parser) -> dict:
        import argparse
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                return {c.dest: c.help or "" for c in action._choices_actions}
        return {}

    @staticmethod
    def _row(name: str, text: str) -> None:
        import textwrap
        lines = textwrap.wrap(text, 64) or [""]
        print(f"  {name:<11} {lines[0]}")
        for more in lines[1:]:
            print(" " * 14 + more)

    def _unknown(self, word: str) -> None:
        shown = safe_text(word, limit=40)
        if self.seen is None:
            self._say_err(f"probe: unknown command '{shown}' (not connected: paste the ESP_PROBE "
                          "line of your lab, or type help)")
        else:
            import difflib
            near = difflib.get_close_matches(word, self.words(), 1)
            hint = f"did you mean {near[0]}?" if near else f"try: {' '.join(self.words())}"
            self._say_err(f"probe: unknown command '{shown}' on this {safe_text(self.seen[0], limit=40)} "
                          f"lab ({hint})")
            if self.group() == "uart":
                self._say_err("To send it to the device, put send in front: send TEXT")
            elif not near:
                self._say_err("Other programs run in an ordinary terminal, not here.")

    def _typed_text(self, line: str) -> list[str] | None:
        """The words of `send TEXT` and `write TEXT` on a UART lab, where TEXT is what was typed, to
        the byte: quotes and backslashes are data to a modem. An empty list for any other line, and
        for a text that starts with a quote or comes with options, which are read as in a shell.
        None, said, for what a shell would take out of the text."""
        m = re.match(r"^(send|write)\s(.+)$", line, re.S)
        if self.group() != "uart" or not m:
            return []
        text = m.group(2) if not m.group(2)[0].isspace() else m.group(2).lstrip()
        if not text or text[0] in "\"'" or any(w.startswith("-") for w in text.split()):
            return []
        for word in text.split():
            if word == "#" or word in _REDIRECTS:
                what = "comment" if word == "#" else "pipe and no redirection"
                self._say_err(f"probe: not sent: this prompt has no {what} here. To send the "
                              f"'{word}' too, put the text in quotes" + (
                                  "" if word == "#" else "; to use another program, type `cli` "
                                  "after a command and run it in an ordinary terminal"))
                return None
        return [m.group(1), text]

    def _say_if_altered(self, full: list[str], typed: str) -> None:
        """Say what goes out when quotes or a backslash changed the text of a UART line."""
        if full[:2] in (["uart", "send"], ["uart", "write"]):
            args = [w for w in full[2:] if w not in typed]
            if args:
                self._say_err("sending: " + safe_text(" ".join(args), limit=300))

    # -- one line, then the loop ----------------------------------------------------------------
    def handle(self, line: str) -> bool:
        """Run one typed line. False when it asks to leave."""
        line = line.strip()
        if line.startswith("$ "):
            line = line[2:].lstrip()         # a line copied from a course, with its prompt
        if not line or line.startswith("#"):
            return True
        address = pasted_address(line)
        if address is not None:
            self.connect(address)
            return True
        words = self._typed_text(line)
        if words is None:
            return True
        typed, line = line, without_comment(line)
        try:
            words = words or split(line)
        except ValueError as e:
            self._say_err("probe: a quote is not closed" if "quotation" in str(e)
                          else f"probe: {e}")
            return True
        if words and words[0] == "probe":
            words = words[1:]                # `probe gatt read 0x3` from a course works as it is
        rate = None
        if words and self.address is not None:
            own = self._own_target(words)    # the line `cli` prints works here too
            if own is None:
                return True
            words, rate = own
        if not words:
            if rate is not None:
                self._say_err(f"probe: --baud is for the command after it. To keep it: baud {rate}")
            return True
        first, rest = words[0], words[1:]
        if first in ("exit", "quit"):
            return False
        if first in ("help", "?"):
            self.help(rest)
        elif first == "connect":
            self.connect(" ".join(rest) or None)
        elif first == "disconnect":
            self.disconnect()
        elif first == "baud":
            self.set_baud(rest)
        elif first == "name":
            self.set_name(rest)
        elif first == "cli":
            self.show_cli()
        elif first in _NOT_HERE:
            self._say_err(f"probe: '{first}' is not available in this prompt")
        else:
            full = self.expand(words)
            if full[0] not in self.verbs and not full[0].startswith("-"):
                self._unknown(first)
            elif self.address is None:
                self._say_err("probe: not connected: paste the ESP_PROBE line of your lab")
            else:
                self._say_if_altered(full, typed)
                self.execute(full, rate)
        return True

    def prompt(self) -> str:
        if self.address is None:
            return "probe> "
        return f"probe({self.where()}{', lost' if self.lost else ''})> "

    def loop(self) -> int:
        while True:
            try:
                sys.stdout.flush()
                line = self.read_line(self.prompt())
            except EOFError:
                print()
                return 0
            except KeyboardInterrupt:
                print()                      # Ctrl-C drops the line being typed, as in a shell
                continue
            except UnicodeDecodeError:
                self._say_err("probe: that line is not UTF-8 text (check the terminal's locale)")
                continue
            try:
                if not self.handle(line):
                    return 0
            except KeyboardInterrupt:
                print()
            except Exception as e:           # one line must never cost the session
                self._say_err(f"probe: internal error: {safe_text(str(e), limit=300)}")


def _use_readline(shell: Shell) -> None:
    """Tab completion and the arrow keys, where Python has readline (not on Windows). The history
    stays in memory: a line can hold a key or a flag."""
    try:
        import readline
    except ImportError:
        return

    def complete(text: str, state: int):
        if state == 0:                      # asked once per answer: build the list once
            before = readline.get_line_buffer()[:readline.get_begidx()]
            shell._found = [w + " " for w in shell.completions(before, text)]
        return shell._found[state] if state < len(shell._found) else None
    readline.set_completer(complete)
    readline.set_completer_delims(" \t\n")
    libedit = "libedit" in (readline.__doc__ or "")
    readline.parse_and_bind("bind ^I rl_complete" if libedit else "tab: complete")


def run(cfg: dict, address: str | None = None) -> int:
    shell = Shell(cfg)
    _use_readline(shell)
    print("probe shell: type help, or exit to leave.")
    if address is None:
        address = (os.environ.get("ESP_PROBE") or "").strip() or None
    if address is None:
        print("Start a lab on its page, then paste its ESP_PROBE line here.")
    else:
        try:
            shell.connect(address or " ")
        except KeyboardInterrupt:
            print()
    return shell.loop()
