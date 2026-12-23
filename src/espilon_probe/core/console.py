"""Generic interactive console loop over a StreamChannel - screen/picocom-grade, stdlib only.

This is pure stream plumbing: a `select` over our stdin fd and a channel fd, forwarding our
keystrokes to the device and the device's bytes back to stdout. It holds NO UART / baud / device
knowledge, so any `shape == "stream"` protocol reuses it by wiring a CLI verb to `run_console`
(surfaced today as `probe uart console`). Stdlib only: termios, tty, select, os, signal, sys.

The load-bearing correctness points (docs/design/uart-console.md sections 3-4):
  - full `tty.setraw` on OUR stdin, so Ctrl-C (0x03) / Ctrl-D (0x04) / Ctrl-\\ reach the DEVICE as
    bytes, not local signals; only F12 and Ctrl-] (0x1d) detach, and neither is ever forwarded;
  - device output is written to stdout VERBATIM (a raw pipe; we never rewrite what the device
    emits). The only permitted input rewrite is `--eol` (Enter mapping), on the INPUT path only;
  - the terminal is restored (TCSADRAIN) in a `finally` on EVERY exit path, and SIGTERM/SIGHUP
    handlers exist solely to make that `finally` fire on an external kill (the classic footgun is a
    killed console leaving the operator's tty in raw mode). SIGWINCH is ignored;
  - on attach the pre-attach backlog is discarded client-side (consume take_backlog() then recv to
    one idle gap, drop), so a live line does not replay history - exactly like screen/picocom;
    `--replay-buffer` keeps it. This needs NO wire change. The clean-up is bounded (at most
    UART_READ_DRAIN_CAP seconds and about ATTACH_CLEAN_MAX_BYTES), so a device that never pauses
    (a boot or panic loop) cannot hold the attach forever, and the keyboard is read meanwhile:
    Ctrl-] detaches at once. With `--replay-buffer` every byte the clean-up took is printed;
  - keys typed before probe is up (shell type-ahead, and the first fraction of a second after
    Enter while the interpreter starts) are dropped (`drop_type_ahead`, called by the CLI right
    before the connection); keys typed while it connects are kept and go to the device once it
    is attached, Enter as `--eol` says (`_PosixTerminal.type_ahead`). The terminal is still in
    its normal mode while probe connects: Ctrl-] is a key like any other there (it detaches once
    attached, being read first), and Ctrl-C interrupts the connection.

On Windows the same loop runs on the Windows console instead of a tty (_WindowsTerminal): the
console modes stand for termios (Ctrl-C processing, line editing and echo off; VT output and the
UTF-8 code page on), the console input records for the select() on stdin that Windows lacks, and
the arrow and editing keys go out as the VT sequences a POSIX terminal sends. F12 and Ctrl-] detach.
"""

from __future__ import annotations

import os
import select
import signal
import sys
import time

from . import platforms
from .backend import UART_READ_DRAIN_CAP, UART_READ_IDLE_GAP
from .errors import ProbeError

# Ctrl-] (GS): the telnet convention, and a byte effectively never sent to a UART device on purpose.
# Deliberately NOT screen/picocom's Ctrl-A, which is beginning-of-line in every readline shell you
# would want to drive on the target.
ESCAPE = 0x1d
# F12 detaches too: on a layout where `]` needs AltGr, Ctrl-] is another key (Ctrl-$ on a French
# Windows keyboard), and somebody who does not know which one is locked in. F12 is F12 on all of
# them. This is what xterm and its descendants, the Linux console and tmux send for it.
F12 = b"\x1b[24~"
LEAVE_KEYS = "F12 or Ctrl-]"
# Somebody who wants out presses Ctrl-C, which goes to the device. This many within this many
# seconds, and the console says once how to leave.
_CTRL_C = 0x03
_HINT_AFTER, _HINT_WITHIN = 3, 3.0

# One line: the CLI renders every failure through safe_text, which writes a newline as a visible
# `\x0a` (a message may carry target text, and no raw control byte reaches the terminal).
NO_TTY_MESSAGE = (
    "uart console needs an interactive terminal (stdin is not a tty); in a script, use "
    "'probe uart send TEXT', which sends a line and prints the answer")


class _ConsoleInterrupt(Exception):
    """Raised by the SIGTERM/SIGHUP handler so the loop unwinds through the `finally` that restores
    the terminal. Its only job is to make that restore fire on an external kill."""


def _map_eol(data: bytes, eol: str) -> bytes:
    """Map Enter (CR, 0x0d) on the INPUT path only. `cr` (default) is verbatim pass-through; in raw
    mode the tty already delivers Enter as CR, so the default forwards stdin unchanged."""
    if eol == "lf":
        return data.replace(b"\r", b"\n")
    if eol == "crlf":
        return data.replace(b"\r", b"\r\n")
    return data


def banner(target: str, baud: int | None) -> str:
    """The line shown on attach: where the keys go now, and how to get out."""
    rate = f", {baud} baud" if baud is not None else ""
    return f"[probe] attached to {target} (uart{rate}) - to leave: {LEAVE_KEYS}"


def _leave_at(keys: bytes) -> int:
    """Where the first detach key starts in `keys`, -1 without one. An F12 cut between two reads is
    not seen and goes to the device: the next press detaches."""
    found = [i for i in (keys.find(ESCAPE), keys.find(F12)) if i != -1]
    return min(found, default=-1)


class _LeaveHint:
    """Says once, on stderr, how to leave, to somebody who keeps pressing Ctrl-C."""

    def __init__(self, stderr):
        self._stderr = stderr
        self._presses: list[float] = []
        self._said = False

    def saw(self, keys: bytes) -> None:
        if self._said or _CTRL_C not in keys:
            return
        now = time.monotonic()
        self._presses = [t for t in self._presses if now - t <= _HINT_WITHIN]
        self._presses += [now] * keys.count(_CTRL_C)
        if len(self._presses) >= _HINT_AFTER:
            self._said = True
            end = _line_end(self._stderr)
            self._stderr.write(f"{end}[probe] Ctrl-C goes to the device. "
                               f"To leave: {LEAVE_KEYS}{end}")
            self._stderr.flush()


def _write_all(fd: int, data: bytes) -> None:
    """Write every byte to a raw fd (os.write may accept a short count). Unbuffered, so a redirected
    `probe uart console > capture.log` gets the exact device bytes and nothing else."""
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


# The most the attach clean-up drops (or, with --replay-buffer, prints) before going live, on top
# of its time bound (UART_READ_DRAIN_CAP): it stops receiving once it holds this much (so it may
# hold up to one receive more), and what a chatty device sends after that is shown live.
ATTACH_CLEAN_MAX_BYTES = 1024 * 1024


def _attach_clean(channel, stdout_fd: int, replay_buffer: bool, keys=None) -> tuple[bytes, bool]:
    """Discard (or, with --replay-buffer, print) the pre-attach backlog, then go live.

    The bridge emits its whole accumulated RX (the virtual boot banner, a real daemon's buffered
    device output) as one burst at pump start. Consume take_backlog() - those bytes are invisible to
    select() - then non-blocking-recv until one idle gap of quiet, dropping everything. This mirrors
    screen/picocom (attaching to a live line does not replay history) and is faithful to hardware: a
    device's boot banner arrives only AFTER a reset, i.e. after attach, so a post-attach banner is
    preserved. An EOF here means the line closed during attach; the main loop observes it next.

    Bounded: a device that never goes quiet for one idle gap (a boot loop, a log flood) used to keep
    this loop, and the terminal already raw, forever, Ctrl-] included. It stops after
    UART_READ_DRAIN_CAP seconds or once it holds ATTACH_CLEAN_MAX_BYTES, whichever comes first, and
    the rest is shown live. With `replay_buffer` all it received is printed, the receive that
    crossed the byte bound included: a byte taken off the line here is either printed or, without
    --replay-buffer, dropped on purpose, never lost between the two. `keys()`, read between two receives, returns what was typed (b"" for nothing, None
    at the end of input). Returns (the keys typed meanwhile, True if one detaches or the input
    ended): the caller forwards the keys, then detaches or goes live."""
    captured = bytearray(channel.take_backlog())
    typed = bytearray()
    deadline = time.monotonic() + UART_READ_DRAIN_CAP
    detach = False
    while len(captured) < ATTACH_CLEAN_MAX_BYTES:
        if keys is not None:
            k = keys()
            if k is None:
                detach = True
                break
            idx = _leave_at(k)
            if idx != -1:
                typed += k[:idx]
                detach = True
                break
            typed += k
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            ready, _, _ = select.select([channel.fileno()], [], [],
                                        min(UART_READ_IDLE_GAP, remaining))
        except (OSError, ValueError):
            break
        if not ready:
            break
        chunk = channel.recv()
        if not chunk:
            break                       # remote close during attach-clean; observed by the loop
        captured += chunk
    if replay_buffer and captured:
        _write_all(stdout_fd, bytes(captured))
    return bytes(typed), detach


def _pump(channel, stdin_fd: int, stdout_fd: int, local_echo: bool, eol: str,
          hint: _LeaveHint) -> str:
    """The live select loop. Returns "detach" (a detach key or stdin EOF) or "remote" (channel EOF)."""
    chan_fd = channel.fileno()
    while True:
        try:
            ready, _, _ = select.select([stdin_fd, chan_fd], [], [])
        except InterruptedError:
            continue                    # a benign signal (e.g. ignored SIGWINCH) woke select
        for fd in ready:
            if fd == stdin_fd:
                data = os.read(stdin_fd, 65536)
                if data == b"":
                    return "detach"     # stdin EOF (controlling terminal vanished): clean detach
                idx = _leave_at(data)
                if idx != -1:
                    # Forward everything BEFORE the escape, then detach: the escape byte and every
                    # byte after it in this read is consumed by the client and never sent.
                    _forward(channel, data[:idx], stdout_fd, local_echo, eol)
                    return "detach"
                _forward(channel, data, stdout_fd, local_echo, eol)
                hint.saw(data)
            elif fd == chan_fd:
                data = channel.recv()
                if data == b"":
                    return "remote"     # bridge / medium hit EOF: remote close
                _write_all(stdout_fd, data)     # device output is written VERBATIM


def _forward(channel, payload: bytes, stdout_fd: int, local_echo: bool, eol: str) -> None:
    mapped = _map_eol(payload, eol)
    if not mapped:
        return
    channel.send(mapped)
    if local_echo:
        # Opt-in echo for a genuinely silent device: write the EXACT bytes we forward. On an
        # echoing device this doubles - the operator's explicit choice, documented as such.
        _write_all(stdout_fd, mapped)


class _PosixTerminal:
    """Our tty in full raw mode for the session, restored after (TCSADRAIN, queued output first)."""

    def __init__(self, stdin_fd: int):
        import termios
        self._termios = termios
        self._fd = stdin_fd
        self._saved = termios.tcgetattr(stdin_fd)

    def enter(self) -> None:
        # Full raw (not cbreak): a device console needs Ctrl-C/Ctrl-\\ delivered as bytes, and the
        # CR/LF input maps off, exactly like screen/picocom. TCSANOW, not setraw's default
        # TCSAFLUSH: that one discards the input queue, so the keys typed while probe connected
        # were lost. They stay queued and go to the device first.
        import tty
        tty.setraw(self._fd, self._termios.TCSANOW)

    def restore(self) -> None:
        try:
            self._termios.tcsetattr(self._fd, self._termios.TCSADRAIN, self._saved)
        except (self._termios.error, OSError):
            pass

    def type_ahead(self) -> bytes:
        """The keys typed while probe connected, read right after enter(). They went through the
        line discipline in its cooked mode: the terminal echoed them, an erase was applied, and
        Enter became LF (ICRNL). LF is turned back into the CR Enter sends in raw mode, so the
        caller's `--eol` mapping applies to them as to the keys typed afterwards."""
        data = self.keys() or b""
        if self._saved[0] & self._termios.ICRNL:
            data = data.replace(b"\n", b"\r")
        return data

    def keys(self) -> bytes | None:
        """What is waiting on the terminal, without waiting: b"" for nothing, None at its end."""
        try:
            ready, _, _ = select.select([self._fd], [], [], 0)
        except (OSError, ValueError):
            return b""
        if not ready:
            return b""
        data = os.read(self._fd, 65536)
        return data if data else None

    def pump(self, channel, stdout_fd: int, local_echo: bool, eol: str,
             hint: _LeaveHint) -> str:
        return _pump(channel, self._fd, stdout_fd, local_echo, eol, hint)


# wincon.h console modes and handles, and the Windows console's code page for UTF-8.
_ENABLE_PROCESSED_INPUT = 0x0001
_ENABLE_LINE_INPUT = 0x0002
_ENABLE_ECHO_INPUT = 0x0004
_ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
_STD_INPUT_HANDLE = 0xFFFFFFF6              # (DWORD)-10
_STD_OUTPUT_HANDLE = 0xFFFFFFF5             # (DWORD)-11
_CP_UTF8 = 65001
# How often the Windows pump looks at the keyboard between two waits on the channel.
_KEY_POLL = 0.02
# wincon.h input records. ReadConsoleInputW hands each key as a KEY_EVENT_RECORD: its character
# (uChar, already through the keyboard layout, so AltGr+e is a euro sign and Ctrl-C is 0x03 with
# Ctrl-C processing off), or no character and a virtual-key code for a key that types none.
_KEY_EVENT = 0x0001
_VK_MENU = 0x12                             # Alt: an Alt+numpad character arrives on its key up
# Backspace types 0x08 in a Windows console; a POSIX terminal sends DEL (0x7f) for it, and that is
# what is sent, so the key erases on a device shell whichever host the console runs on. Ctrl-H
# (0x08 on both) is left alone.
_VK_BACK = 0x08
_BS, _DEL = 0x08, 0x7F
# The keys with no character a shell on the device understands, as the VT sequences a POSIX
# terminal sends for them. Any other (F1..F11, Shift alone, ...) is dropped, never sent.
_VK_SEQUENCES = {0x26: "\x1b[A", 0x28: "\x1b[B", 0x27: "\x1b[C", 0x25: "\x1b[D",  # arrows
                 0x24: "\x1b[H", 0x23: "\x1b[F", 0x2D: "\x1b[2~", 0x2E: "\x1b[3~",  # home end ins del
                 0x21: "\x1b[5~", 0x22: "\x1b[6~",                               # page up/down
                 0x7B: F12.decode()}                                             # detaches here
_INPUT_BATCH = 64


def _input_record_type():
    import ctypes

    class KEY_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("bKeyDown", ctypes.c_int32), ("wRepeatCount", ctypes.c_uint16),
                    ("wVirtualKeyCode", ctypes.c_uint16), ("wVirtualScanCode", ctypes.c_uint16),
                    ("UnicodeChar", ctypes.c_uint16), ("dwControlKeyState", ctypes.c_uint32)]

    class _Event(ctypes.Union):
        # KEY_EVENT_RECORD and MOUSE_EVENT_RECORD are the largest members, 16 bytes each.
        _fields_ = [("KeyEvent", KEY_EVENT_RECORD), ("_size", ctypes.c_byte * 16)]

    class INPUT_RECORD(ctypes.Structure):
        _fields_ = [("EventType", ctypes.c_uint16), ("Event", _Event)]

    return INPUT_RECORD


INPUT_RECORD = _input_record_type()

# The console functions this terminal calls: (argtypes, restype). A HANDLE is pointer-sized.
_CONSOLE_PROTOTYPES = {
    "GetStdHandle": (["c_uint32"], "c_void_p"),
    "GetConsoleMode": (["c_void_p", "c_void_p"], "c_int"),
    "SetConsoleMode": (["c_void_p", "c_uint32"], "c_int"),
    "GetConsoleOutputCP": ([], "c_uint"),
    "SetConsoleOutputCP": (["c_uint"], "c_int"),
    "GetNumberOfConsoleInputEvents": (["c_void_p", "c_void_p"], "c_int"),
    "ReadConsoleInputW": (["c_void_p", "c_void_p", "c_uint32", "c_void_p"], "c_int"),
}


def _windows_kernel32():
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, (args, res) in _CONSOLE_PROTOTYPES.items():
        fn = getattr(k, name)
        fn.argtypes = [getattr(ctypes, a) for a in args]
        fn.restype = getattr(ctypes, res)
    return k


class _WindowsTerminal:
    """The Windows console for the session: the analogue of tty.setraw, restored after.

    Input: line editing, echo and Ctrl-C processing off (ENABLE_PROCESSED_INPUT cleared is what
    makes Ctrl-C a 0x03 byte for the device instead of an interrupt here); the keys are the console
    input records (ReadConsoleInputW), read only when GetNumberOfConsoleInputEvents says some are
    there, so a read never blocks the pump. A record carries the character the keyboard layout
    produced (accented letters, AltGr combinations, Ctrl codes) or, for a key that types none, its
    virtual-key code: the character is never confused with a key prefix, as msvcrt.getwch()'s
    "\xe0" was with an a-grave. Output: VT processing on, so the device's escape sequences drive
    the console as they drive a POSIX terminal, and the UTF-8 code page, so its bytes render. All
    three modes are put back on every exit path. A stdin that is not a console (NUL, a pipe, a
    file: os.isatty says yes for NUL) is refused before anything is changed."""

    def __init__(self, kernel32=None):
        import ctypes
        self._ctypes = ctypes
        self._k = _windows_kernel32() if kernel32 is None else kernel32
        self._records = (INPUT_RECORD * _INPUT_BATCH)()
        self._high = None                   # a high surrogate whose low half has not come yet
        k = self._k
        self._in = k.GetStdHandle(_STD_INPUT_HANDLE)
        self._out = k.GetStdHandle(_STD_OUTPUT_HANDLE)
        mode = ctypes.c_uint32(0)
        if not k.GetConsoleMode(self._in, ctypes.byref(mode)):
            raise ProbeError(NO_TTY_MESSAGE)
        self._in_mode = mode.value
        out = ctypes.c_uint32(0)
        self._out_mode = out.value if k.GetConsoleMode(self._out, ctypes.byref(out)) else None
        self._cp = k.GetConsoleOutputCP() if self._out_mode is not None else None

    def enter(self) -> None:
        k = self._k
        k.SetConsoleMode(self._in, self._in_mode & ~(_ENABLE_PROCESSED_INPUT | _ENABLE_LINE_INPUT
                                                     | _ENABLE_ECHO_INPUT))
        if self._out_mode is not None:          # stdout redirected to a file: bytes go out as is
            k.SetConsoleMode(self._out, self._out_mode | _ENABLE_VIRTUAL_TERMINAL_PROCESSING)
            k.SetConsoleOutputCP(_CP_UTF8)

    def restore(self) -> None:
        k = self._k
        k.SetConsoleMode(self._in, self._in_mode)
        if self._out_mode is not None:
            k.SetConsoleMode(self._out, self._out_mode)
            k.SetConsoleOutputCP(self._cp)

    def read_keys(self) -> bytes:
        """Every key waiting, as the bytes a POSIX terminal would send for them (UTF-8). Returns
        b"" at once when no input is waiting."""
        ctypes, k = self._ctypes, self._k
        out: list[str] = []
        while True:
            waiting = ctypes.c_uint32(0)
            if not k.GetNumberOfConsoleInputEvents(self._in, ctypes.byref(waiting)):
                break
            if not waiting.value:
                break
            got = ctypes.c_uint32(0)
            if not k.ReadConsoleInputW(self._in, self._records, min(waiting.value, _INPUT_BATCH),
                                       ctypes.byref(got)):
                break
            for rec in self._records[:got.value]:
                if rec.EventType == _KEY_EVENT:
                    self._key(rec.Event.KeyEvent, out)
        return "".join(out).encode("utf-8")

    def _key(self, key, out: list) -> None:
        char = key.UnicodeChar
        if not key.bKeyDown:
            # Key releases type nothing, except Alt released after Alt+numpad digits: that
            # release carries the character the digits spelled.
            if key.wVirtualKeyCode == _VK_MENU and char:
                self._char(char, out)
            return
        times = max(1, key.wRepeatCount)
        if char == _BS and key.wVirtualKeyCode == _VK_BACK:
            char = _DEL
        if char:
            for _ in range(times):
                self._char(char, out)
            return
        seq = _VK_SEQUENCES.get(key.wVirtualKeyCode)
        if seq:
            out.append(seq * times)

    def _char(self, unit: int, out: list) -> None:
        """One UTF-16 code unit: a character outside the BMP comes as two, possibly in two reads.
        A half without its other half becomes the replacement character, never a lone surrogate."""
        if 0xD800 <= unit <= 0xDBFF:
            if self._high is not None:
                out.append("\ufffd")
            self._high = unit
            return
        if 0xDC00 <= unit <= 0xDFFF:
            if self._high is None:
                out.append("\ufffd")
                return
            out.append(chr(0x10000 + ((self._high - 0xD800) << 10) + (unit - 0xDC00)))
            self._high = None
            return
        if self._high is not None:
            out.append("\ufffd")
            self._high = None
        out.append(chr(unit))

    def type_ahead(self) -> bytes:
        """Keys typed while probe connected: the console input records keep them as they were
        typed (Enter as CR), so they are read like any other key."""
        return self.read_keys()

    def keys(self) -> bytes:
        return self.read_keys()

    def pump(self, channel, stdout_fd: int, local_echo: bool, eol: str,
             hint: _LeaveHint) -> str:
        """The Windows live loop: select() on the channel (a socket, which Windows select takes)
        for at most _KEY_POLL, then the keyboard. Same forwarding, detach and output as _pump."""
        chan_fd = channel.fileno()
        while True:
            try:
                ready, _, _ = select.select([chan_fd], [], [], _KEY_POLL)
            except InterruptedError:
                continue
            if ready:
                data = channel.recv()
                if data == b"":
                    return "remote"
                _write_all(stdout_fd, data)     # device output is written VERBATIM
            keys = self.read_keys()
            if keys:
                idx = _leave_at(keys)
                if idx != -1:
                    _forward(channel, keys[:idx], stdout_fd, local_echo, eol)
                    return "detach"
                _forward(channel, keys, stdout_fd, local_echo, eol)
                hint.saw(keys)


def drop_type_ahead(stdin_fd: int = 0) -> None:
    """Drop what was typed on the terminal before the console started connecting (shell
    type-ahead, meant for the shell, not for the device): the input queue on POSIX, the console
    input buffer on Windows. Best effort: a terminal that cannot be flushed keeps its keys."""
    if not os.isatty(stdin_fd):
        return
    if platforms.is_windows():
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.GetStdHandle.argtypes = [ctypes.c_uint32]
            k.GetStdHandle.restype = ctypes.c_void_p
            k.FlushConsoleInputBuffer.argtypes = [ctypes.c_void_p]
            k.FlushConsoleInputBuffer(k.GetStdHandle(_STD_INPUT_HANDLE))
        except (OSError, AttributeError):
            pass
        return
    import termios
    try:
        termios.tcflush(stdin_fd, termios.TCIFLUSH)
    except (termios.error, OSError):
        pass


def _line_end(stream) -> str:
    """CR LF on a terminal in raw mode (it no longer turns LF into CR LF), LF elsewhere (a file)."""
    try:
        return "\r\n" if stream.isatty() else "\n"
    except (AttributeError, ValueError):
        return "\n"


def _terminal(stdin_fd: int):
    """The operator's terminal for this host (core/platforms.py says which hosts have one)."""
    if platforms.is_windows():
        return _WindowsTerminal()
    return _PosixTerminal(stdin_fd)


def run_console(channel, *, stdin_fd: int = 0, stdout_fd: int = 1, stderr=None,
                local_echo: bool = False, eol: str = "cr", replay_buffer: bool = False,
                attach_banner: str | None = None) -> int:
    """Run the interactive console on `channel` until detach / remote close / external kill.

    Returns 0 on an operator-initiated detach (F12, Ctrl-]) or stdin EOF, and nonzero on a remote close
    or an external SIGTERM/SIGHUP/SIGBREAK (all distinct from a clean detach). Refuses a non-tty
    stdin up front (clean error, no silent line-buffered fallback). The terminal is restored on
    EVERY path. A POSIX tty or a Windows console (_PosixTerminal, _WindowsTerminal).
    """
    if stderr is None:
        stderr = sys.stderr
    # Refuse a host with neither a POSIX terminal nor a Windows console first (core/platforms.py).
    refusal = platforms.console_refusal()
    if refusal is not None:
        raise ProbeError(refusal)
    # Refuse a non-tty stdin BEFORE touching the terminal or the channel: console is definitionally
    # interactive (it raw-ifies the tty and its only detach is a keystroke). The scripted path is
    # `uart send`. No silent degrade to a second, subtly different line-buffered code path.
    if not os.isatty(stdin_fd):
        raise ProbeError(NO_TTY_MESSAGE)

    term = _terminal(stdin_fd)
    prev_handlers: dict = {}
    outcome = "detach"

    def _on_signal(signum, frame):
        raise _ConsoleInterrupt()

    try:
        # Handlers whose ONLY job is to make the `finally` restore fire on an external kill. Guarded
        # so running off the main thread (tests) does not crash on signal.signal's ValueError.
        # SIGBREAK is Windows' Ctrl-Break, which still interrupts with Ctrl-C processing off.
        for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                prev_handlers[sig] = signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass
        winch = getattr(signal, "SIGWINCH", None)
        if winch is not None:
            try:
                prev_handlers[winch] = signal.signal(winch, signal.SIG_IGN)
            except (ValueError, OSError):
                pass

        term.enter()
        if attach_banner:
            # Before the replayed backlog, which belongs under it. CR LF on a terminal: it is raw
            # now and no longer turns LF into CR LF, so a bare LF left the next line under its end.
            stderr.write(attach_banner + _line_end(stderr))
            stderr.flush()
        typed = term.type_ahead()
        idx = _leave_at(typed)
        detach = idx != -1
        if detach:
            typed = typed[:idx]
        else:
            more, detach = _attach_clean(channel, stdout_fd, replay_buffer, term.keys)
            typed += more
        _forward(channel, typed, stdout_fd, local_echo, eol)
        if detach:
            outcome = "detach"
        else:
            hint = _LeaveHint(stderr)
            hint.saw(typed)
            outcome = term.pump(channel, stdout_fd, local_echo, eol, hint)
    except _ConsoleInterrupt:
        outcome = "signal"
    except ConnectionError:
        # A key sent to a connection the far end had reset or closed: the session is over, as when
        # the end is read (wire-protocol.md section 6.3).
        outcome = "remote"
    finally:
        # Restore the terminal on EVERY exit path (the classic footgun is a killed console leaving
        # the tty in raw mode).
        term.restore()
        for sig, handler in prev_handlers.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        if outcome == "remote":
            print("[probe] connection closed", file=stderr, flush=True)
        else:
            print("[probe] detached", file=stderr, flush=True)

    return 0 if outcome == "detach" else 1
