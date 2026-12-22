"""`probe shell`: a prompt that keeps the lab between commands (stdlib only).

It holds NO protocol logic. Each line is a command line of `probe` without its first word, parsed
by the same parser and run by the same `cli._run`, so a line behaves and fails as the command does.

It holds no connection either: every line opens its own, as the command line does. A server drops
a connection that stays quiet (10 s for probe-bridge), a UART connection cannot go back to commands
once it streams, and a second terminal must be able to use the lab. A lab keeps its state in its
container, not in the connection, so nothing is lost between two lines.

What it keeps is the address and what answered there (protocol, shape, server, device name). A lab that stops
frees its port, and another lab can get it: when what answers has changed, nothing is sent.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
import time

from .core.errors import ProbeError
from .core.render import safe_text

# How long `connect` waits for a lab whose port is not open yet: a lab page shows the address a few
# seconds before the lab listens.
START_WAIT = 15.0
_RETRY_EVERY = 0.5

# The verb group of each protocol: `read 0x0003` on a BLE lab is `gatt read 0x0003`.
_GROUPS = {"ble": "gatt", "can": "can", "uart": "uart", "jtag": "jtag", "spi": "spi",
           "i2c": "i2c", "esp": "esp", "subghz": "subghz"}
_ALIASES = {("gatt", "ls"): "enum"}
# Commands of `probe` that make no sense against the lab the prompt holds.
_NOT_HERE = ("use", "wizard", "demo", "shell", "release")
_BUILTINS = {
    "connect": "connect to a lab: paste its ESP_PROBE line, or connect tcp://HOST:PORT",
    "disconnect": "forget the lab (the lab itself keeps running)",
    "baud": "UART labs: read and write at this line rate (baud 9600); alone, show it",
    "cli": "show the last command as you would type it outside this prompt",
    "help": "this list; help COMMAND for its options",
    "exit": "leave (Ctrl-D too)",
}

_EXPORT = re.compile(r"""^(?:export\s+|set\s+|\$env:)?ESP_PROBE\s*=\s*(["']?)(.*?)\1\s*;?$""", re.I)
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
        self.address: str | None = None
        self.seen: tuple | None = None      # what answered there, see _identity
        self.offered: list[str] = []
        self.baud: int | None = None        # UART: the line rate asked for, None for the lab's own
        self.lost = False
        self.last: list[str] | None = None  # the last command, as `probe` words

    @staticmethod
    def _subcommands(parser) -> dict:
        import argparse
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action.choices
        return {}

    # -- what can be typed --------------------------------------------------------------------
    def group(self) -> str | None:
        return _GROUPS.get(self.seen[0]) if self.seen else None

    def short_commands(self) -> list[str]:
        """The commands of the lab's own protocol, typed without their group."""
        group = self.group()
        if group is None:
            return []
        names = [n for n in self._subcommands(self.verbs[group])
                 if n not in self.verbs and n not in _BUILTINS]
        aliased = {full for (g, _), full in _ALIASES.items() if g == group}
        return sorted([n for n in names if n not in aliased]
                      + [a for g, a in _ALIASES if g == group])

    def _builtins(self) -> list[str]:
        return [n for n in _BUILTINS if n != "baud" or self.group() == "uart"]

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
                and not any(w.startswith("-") for w in rest):
            rest = [" ".join(rest)]          # `send led on`: the line takes one text, no quotes needed
        return [group, sub, *rest]

    # -- running ------------------------------------------------------------------------------
    def _guarded(self, run) -> SystemExit | None:
        """Run through the command line's own error mapping. None when it went well."""
        try:
            self.cli._guarded(run)
        except SystemExit as done:
            if isinstance(done.code, str):
                self._say_err(done.code)
            return done if done.code not in (0, None) else None
        return None

    @staticmethod
    def _say_err(text: str) -> None:
        sys.stdout.flush()
        print(text, file=sys.stderr, flush=True)

    def _identity(self, backend) -> tuple:
        caps = backend.capabilities()
        name = caps.meta.get("device")
        return (str(caps.protocol), str(caps.shape), getattr(backend, "server", None),
                name if isinstance(name, str) else None)

    def _still_the_same(self, backend) -> None:
        now = self._identity(backend)
        if now != self.seen:
            self.lost = True
            raise ProbeError(
                f"another target answers at {self.address}: it was {self._describe(self.seen)}, it "
                f"is now {self._describe(now)}. Nothing was sent. Paste the address your lab page "
                "shows, or type `connect` to use this one")

    @staticmethod
    def _describe(seen: tuple) -> str:
        name = f" '{safe_text(seen[3], limit=60)}'" if seen[3] else ""
        return safe_text(seen[0], limit=40) + name

    def execute(self, words: list[str]) -> None:
        try:
            args = self.parser.parse_args(words)
        except SystemExit:
            return                          # argparse printed the help or the usage line
        if any(getattr(args, dest) is not None for _, dest in self.cli._GLOBALS):
            self._say_err("probe: --backend, --target, --baud and --spi-hz do not apply here: the "
                          "prompt holds the target (`connect` changes it)")
            return
        self.last = words
        opened = []

        def on_open(backend):
            opened.append(True)
            self._still_the_same(backend)
            self.lost = False
        args.backend, args.target = "virtual", self.address
        args.baud = self.baud

        def run():
            self.cli._refuse_non_utf8(args, self.parser)
            return self.cli._run(args, self.cfg, on_open=on_open)
        failed = self._guarded(run)
        if failed is not None and not opened and failed.code not in (2, 130):
            self._lab_gone()

    def _lab_gone(self) -> None:
        # Only a connection that failed reaches this: a usage error is status 2.
        self.lost = True
        self._say_err("The lab does not answer: it may have stopped or reached its time limit. "
                      "Start it again on its page, then paste its new ESP_PROBE line here.")

    # -- the prompt's own commands --------------------------------------------------------------
    def connect(self, address: str | None) -> bool:
        address = address or self.address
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
        deadline = time.monotonic() + START_WAIT
        waiting = False
        while True:
            backend = self.cli._make_backend("virtual", found)
            try:
                backend.open()
                break
            except ConnectionRefusedError as e:
                if time.monotonic() >= deadline:
                    self._cannot_connect(found, e)
                    return False
                if not waiting:
                    waiting = True
                    print("nothing listens there yet, waiting for the lab to start "
                          "(Ctrl-C to stop) ...", flush=True)
                time.sleep(_RETRY_EVERY)
            except (ProbeError, RuntimeError, OSError, ValueError, TypeError) as e:
                self._cannot_connect(found, e)
                return False
        try:
            seen = self._identity(backend)
            if found != self.address or seen != self.seen:
                self.baud = None            # another lab: its rate is not the last one's
            self.seen = seen
            verbs = backend.capabilities().verbs
            self.offered = [v for v in verbs if isinstance(v, str)]
        finally:
            backend.close()
        self.address, self.lost, self.last = found, False, None
        print(f"connected to {self.where()}: {self._describe(self.seen)}")
        print("commands: " + " ".join(self.core_commands() + self.short_commands())
              + "   (help for more)")
        return True

    def _cannot_connect(self, address: str, e: Exception) -> None:
        if address == self.address:
            self.lost = True
        self._say_err(f"probe: cannot connect to {safe_text(address, limit=80)}: "
                      f"{safe_text(str(e), limit=300)}")
        if isinstance(e, ConnectionRefusedError):
            self._say_err("Is the lab started, and is this the address its page shows now? It "
                          "changes each time the lab starts.")

    def where(self) -> str:
        return safe_text((self.address or "").removeprefix("tcp://"), limit=60)

    def disconnect(self) -> None:
        if self.address is None:
            print("not connected")
            return
        print(f"left {self.where()} (the lab keeps running: stop it on its page)")
        self.address = self.seen = self.last = self.baud = None
        self.lost = False

    def show_cli(self) -> None:
        if self.last is None:
            print("no command yet")
            return
        rate = [] if self.baud is None else ["--baud", str(self.baud)]
        print(shlex.join(["probe", "--target", self.address, *rate, *self.last]))

    def set_baud(self, words: list[str]) -> None:
        if self.group() != "uart":
            self._say_err("probe: baud sets the line rate of a UART lab"
                          + ("" if self.seen is None else
                             f"; this one is {safe_text(self.seen[0], limit=40)}"))
            return
        if words:
            text = words[0]
            if len(words) > 1 or not (text.isascii() and text.isdigit()) or not 0 < int(text[:12]):
                self._say_err("probe: baud takes one rate above 0, as in: baud 9600")
                return
            self.baud = int(text[:12])
        print("the lab's own line rate" if self.baud is None else f"{self.baud} baud")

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
            self._say_err(f"probe: unknown command '{shown}' on this {safe_text(self.seen[0], limit=40)} "
                          f"lab (try: {' '.join(self.words())})")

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
        try:
            words = split(line)
        except ValueError as e:
            self._say_err(f"probe: {e} (a quote is not closed)" if "quotation" in str(e)
                          else f"probe: {e}")
            return True
        if words and words[0] == "probe":
            words = words[1:]                # `probe gatt read 0x3` from a course works as it is
        if not words:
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
                self.execute(full)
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
            try:
                if not self.handle(line):
                    return 0
            except KeyboardInterrupt:
                print()


def _use_readline(shell: Shell) -> None:
    """Tab completion and the arrow keys, where Python has readline (not on Windows). The history
    stays in memory: a line can hold a key or a flag."""
    try:
        import readline
    except ImportError:
        return

    def complete(text: str, state: int):
        if readline.get_begidx() != 0:
            return None
        found = [w + " " for w in shell.words() if w.startswith(text)]
        return found[state] if state < len(found) else None
    readline.set_completer(complete)
    readline.set_completer_delims(" \t\n")
    libedit = "libedit" in (readline.__doc__ or "")
    readline.parse_and_bind("bind ^I rl_complete" if libedit else "tab: complete")


def run(cfg: dict, address: str | None = None) -> int:
    shell = Shell(cfg)
    _use_readline(shell)
    print("probe shell: type help, or exit to leave.")
    address = address or (os.environ.get("ESP_PROBE") or "").strip() or None
    if address is None:
        print("Start a lab on its page, then paste its ESP_PROBE line here.")
    else:
        try:
            shell.connect(address)
        except KeyboardInterrupt:
            print()
    return shell.loop()
