"""serial medium: a real UART over a POSIX serial device or pty (/dev/ttyUSB0, /dev/pts/N).

POSIX only: the fd is opened with os.open, configured with termios and polled with select(), so on
Linux it is a /dev/ttyUSB* or /dev/ttyACM* node and on macOS the /dev/cu.* callout node of the
adapter (its /dev/tty.* twin waits for carrier on open). On Windows probe-bridge uses the COM-port
twin of this medium instead (bridges/media/winserial.py). The rate is set from the termios
B<rate> constant the host defines. A rate with no constant (74880, the ESP32 ROM boot rate;
250000) is set on Linux through termios2 (TCSETS2 with BOTHER and the rate itself), and on macOS,
which defines no constant above B230400, with the IOSSIOSPEED ioctl. A rate the driver refuses is
an error (at open, or as a wire error to the client that asked). Where the host can read the rate
back (Linux, and the B constants elsewhere), a driver that runs the nearest rate it can is
accepted within RATE_TOLERANCE (3 %, inside what UART framing absorbs: a CP2102 runs 74880 as
76800) and that real rate is shown as `meta.line_baud`; further off, it is refused. A pty takes
every rate, and a file that is not a tty has no rate to set.

This is the migration of the old in-client `backends/serial.py` raw-fd I/O into the generic bridge
(docs/design/00 section 5, docs/design/02 section 3): the client no longer touches the fd; the bridge opens it,
sets raw mode + a best-effort termios baud, and raw-pumps bytes. A pty pair makes it provable with
no hardware. Executor position: a raw byte pump (the purest relay) - it parses nothing; the device
owns all UART semantics.

RX buffering (the load-bearing bit for a persistent bridge): a background thread reads the fd into
a buffer CONTINUOUSLY, independent of any client connection. That is what lets device output that
arrives BETWEEN two discrete per-verb connections (e.g. a command's response emitted after the
write connection closed, before the read connection opens) survive to the next read - the "line
state lives device-side / the persistent session realizes the OS RX buffer" property the corpus
calls for (docs/design/01 section 4). A short-lived auto-spawned bridge that serves one connection then
dies does NOT persist across verbs (its fd closes), exactly like real hardware across port
open/close; the conformance harness therefore runs ONE persistent bridge for a multi-verb tape.

Stopping at once (`interrupt()`, called by the server from another thread when the bridge lost its
device lock): the RX reader stops, and a write waiting for a line that does not drain (a pty nobody
reads, CRTSCTS with CTS low, a USB adapter whose firmware stopped reading) returns at once with an
error instead of waiting for room forever. Both waits select on a pipe that `interrupt()` writes
to, so neither is a poll. The write in progress when `interrupt()` lands (at most what the tty
takes in one write) may still reach the line; nothing after it does.

The close that follows discards nothing. The output queue belongs to the tty, not to this fd: when
the bridge that took the line has it open too, a flush here would throw away what THAT bridge queued
for the device. And the kernel waits for the queue to drain only on the LAST close of a tty, so in
that case this close does not wait anyway. It waits only when nobody else has the line open: up to
the driver's closing wait (30 s by default for a Linux USB serial adapter) while the bytes this
bridge wrote go out or time out. Which case applies cannot be known here, so the close never
guesses: the retiring bridge may take that long to exit, the line and its lock are the other
bridge's from the start.

Stdlib only; no third-party dependency.
"""

from __future__ import annotations

import errno
import os
import platform
import select
import struct
import sys
import threading
import time

from . import DropNote

# A pty slave whose master has closed reports EOF as b"" and, on Linux, can also surface EIO once
# the master is gone; both mean "the line is dead", not a transient would-block.
_EOF_ERRNOS = (errno.EIO,)
_WOULDBLOCK = (errno.EAGAIN, errno.EWOULDBLOCK)

# Cap on the un-drained RX byte buffer. The background reader appends device output CONTINUOUSLY,
# independent of any client, so a chatty device on a persistent daemon that is never read would grow
# the buffer without bound. At the cap the OLDEST bytes are dropped to admit the newest (a console
# reader wants the most recent output, like a scrollback ring) and a dropped-byte counter is bumped
# so the loss is observable, never silent. 1 MiB is generous for interactive console backlog.
_BUF_MAX = 1024 * 1024

# macOS: _IOW('T', 2, speed_t), the ioctl that sets any rate the driver takes (IOKit/serial/ioss.h).
_IOSSIOSPEED = 0x80045402

# Linux: struct termios2 of asm-generic/termbits.h (c_iflag, c_oflag, c_cflag, c_lflag, c_line,
# c_cc[19], c_ispeed, c_ospeed; ints and chars only, so the same on 32- and 64-bit), and the
# ioctls of asm-generic/ioctls.h, which carry its size: TCGETS2 = _IOR('T', 0x2A, struct termios2),
# TCSETS2 = _IOW('T', 0x2B, struct termios2). BOTHER in the CBAUD bits of c_cflag says "the rate
# is c_ospeed" (and, shifted by IBSHIFT, "the input rate is c_ispeed").
_TERMIOS2 = struct.Struct("=4I B 19B 2I")
_TCGETS2 = (2 << 30) | (_TERMIOS2.size << 16) | (ord("T") << 8) | 0x2A
_TCSETS2 = (1 << 30) | (_TERMIOS2.size << 16) | (ord("T") << 8) | 0x2B
_CBAUD = 0o010017
_BOTHER = 0o010000
_IBSHIFT = 16
# The machines whose kernel uses that layout and those numbers. Others differ: powerpc keeps the
# speeds in struct termios itself and has no TCGETS2, and mips, sparc and alpha number the ioctls
# and size the struct otherwise. There, only the B<rate> constants are set; any other rate is
# refused, never guessed.
_TERMIOS2_MACHINES = frozenset({"x86_64", "amd64", "i386", "i486", "i586", "i686", "aarch64",
                                "arm64", "armv6l", "armv7l", "armv8l", "riscv64"})

# How far the rate a driver really runs may be from the one asked. Both ends of a UART resample
# each bit, and 8N1 framing absorbs a few percent of mismatch between them; 3 % is inside that,
# and it takes the usual rounding of USB bridges (CP2102: 74880 as 76800, 2.6 % off).
RATE_TOLERANCE = 0.03


def check_line_rate(endpoint: str, asked: int, runs: int | None) -> None:
    """Raise when the line runs `runs` baud and that is not within RATE_TOLERANCE of `asked`. Shared
    with the Windows medium so both apply one rule."""
    if runs is None or runs <= 0:
        raise RuntimeError(f"{endpoint} refuses {asked} baud: the line reads back no rate")
    if abs(runs - asked) > asked * RATE_TOLERANCE:
        raise RuntimeError(f"{endpoint} refuses {asked} baud: the line runs at {runs} baud, "
                           f"{abs(runs - asked) * 100 / asked:.1f} % off (more than "
                           f"{RATE_TOLERANCE * 100:g} %)")


def _rate_of(termios, const) -> int | None:
    """The rate in baud a termios speed constant stands for (on macOS and the BSDs the constant is
    the rate itself), or None for one this host does not name."""
    for name in dir(termios):
        if name[:1] == "B" and name[1:].isdigit() and getattr(termios, name) == const:
            return int(name[1:])
    return None


class SerialMedium:
    shape = "stream"

    def __init__(self, endpoint: str, baud: int = 115200, reset_on_open: bool = False):
        self.endpoint = endpoint
        self.baud = baud
        self._operator_baud = baud          # `probe-bridge --baud`: the rate when a client asks none
        self.line_baud: int | None = None   # the rate the line really runs at, when read back
        self.reset_on_open = reset_on_open
        self._fd: int | None = None
        self._buf = bytearray()
        self._dropped = 0            # bytes dropped-oldest at the buffer cap (observable in caps/meta)
        self._drop_note = DropNote(
            f"serial-rx: buffer full ({_BUF_MAX} bytes), dropping the oldest bytes "
            "(dropped={total})",
            "serial-rx: buffer still full, {since} more byte(s) dropped since the last note "
            "(dropped={total})")
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._closed = threading.Event()
        self._halted = threading.Event()    # interrupt(): stop reading, abandon a waiting write
        self._wake: tuple[int, int] | None = None   # the pipe interrupt() writes to
        self._platform = sys.platform
        self._machine = platform.machine()
        self._ioctl = None                  # fcntl.ioctl, injectable for the macOS and Linux paths

    def open(self) -> None:
        try:
            fd = os.open(self.endpoint, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as e:
            # The OS error without its own copy of the file name: this line names it already.
            why = f"[Errno {e.errno}] {e.strerror}" if e.strerror else str(e)
            raise RuntimeError(f"cannot open serial endpoint {self.endpoint!r}: {why}")
        try:
            self._configure(fd)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        self._wake = os.pipe()
        self._reader = threading.Thread(target=self._read_loop, name="serial-rx", daemon=True)
        self._reader.start()
        if self.reset_on_open:
            # Reset the board AFTER the RX reader is running so the boot banner is captured. On a
            # board whose banner is only emitted at boot, this is how the real-device conformance
            # run captures it (docs conformance/hardware/uart-console-esp32/README.md).
            self._reset_board(fd)

    def _configure(self, fd: int) -> None:
        """Best-effort raw + baud for a real tty; a pty is not a tty so termios is a harmless
        no-op there (the pilot's pty has no bit clock - baud is cosmetic on it).

        Use TCSANOW, NOT tty.setraw's default TCSAFLUSH: TCSAFLUSH DISCARDS buffered RX when the
        port is configured, so opening the line would drop device output already in the OS/pty
        buffer (verified on a pty: TCSAFLUSH -> empty, TCSANOW -> bytes preserved). A serial line
        must not lose pending RX just because it was opened."""
        try:
            import termios
            import tty
            tty.setraw(fd, termios.TCSANOW)
        except Exception:
            pass
        self.line_baud = self._apply_baud(fd, self.baud)

    def _termios2(self) -> bool:
        return self._platform.startswith("linux") and self._machine.lower() in _TERMIOS2_MACHINES

    def _apply_baud(self, fd: int, baud: int) -> int | None:
        """Set the line to `baud` and return the rate it really runs at, or raise: a rate that is
        not applied must never be reported as the line's rate, and one the driver rounds is
        accepted only within RATE_TOLERANCE (check_line_rate). None for a file that is not a tty
        (no termios attributes): it has no rate to set."""
        try:
            import termios
        except ImportError:
            return None
        try:
            attrs = termios.tcgetattr(fd)
        except (termios.error, OSError):
            return None
        const = getattr(termios, f"B{baud}", None)
        if self._termios2():
            # Every rate through termios2 here, a B constant too: tcsetattr leaves the input-rate
            # bits of c_cflag alone, so after a BOTHER rate the line kept receiving at it.
            return self._linux_speed(fd, baud, const)
        if const is None:
            if self._platform == "darwin":
                self._darwin_speed(fd, baud)
                return baud
            raise RuntimeError(f"{self.endpoint}: {baud} baud is not a rate this host's termios "
                               "can set (a rate without a B constant is set on Linux on x86, ARM "
                               f"and RISC-V, and on macOS; this host is {self._platform} "
                               f"{self._machine})")
        saved = attrs[:6] + [list(attrs[6])]
        attrs[4] = const   # ispeed
        attrs[5] = const   # ospeed

        def restore() -> bool:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
            return termios.tcgetattr(fd)[4:6] == saved[4:6]
        try:
            try:
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
                now = termios.tcgetattr(fd)
                ispeed, ospeed = _rate_of(termios, now[4]), _rate_of(termios, now[5])
            except (termios.error, OSError) as e:
                raise RuntimeError(f"{self.endpoint} refuses {baud} baud: {e}")
            check_line_rate(self.endpoint, baud, ospeed)
            check_line_rate(self.endpoint, baud, ispeed)
        except RuntimeError as e:
            raise self._refused(e, restore, (termios.error, OSError)) from None
        return ospeed

    def _refused(self, err: RuntimeError, restore, errors) -> RuntimeError:
        """The line refused a rate, or runs it too far off: put back the settings it had before, so
        it keeps running the rate the caps report (the client that asked gets `err`, the next one
        the line as it was). `restore()` writes them back and says whether the line reads back the
        rate it had. When it cannot, the rate the line runs is unknown: the medium forgets the one
        it had, so the next HELLO sets a rate before any byte is served, and the error says so."""
        try:
            restored = restore()
            why = "the line reads back another rate"
        except errors as e:
            restored, why = False, str(e)
        if restored:
            return err
        self.baud = self.line_baud = None
        return RuntimeError(f"{err}; the previous rate could not be put back ({why}): the line's "
                            "rate is unknown until a client sets one")

    def _termios2_speeds(self, fd: int) -> tuple[int, int]:
        """(c_ispeed, c_ospeed) of the line, through TCGETS2 (Linux)."""
        ioctl = self._ioctl
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        buf = bytearray(_TERMIOS2.size)
        ioctl(fd, _TCGETS2, buf)
        return tuple(_TERMIOS2.unpack(buf)[-2:])

    def _darwin_speed(self, fd: int, baud: int) -> None:
        """A rate macOS termios has no constant for (above B230400): the IOSSIOSPEED ioctl, as
        pyserial does. The driver refuses a rate it cannot run with an error, raised here. There is
        no read-back of the rate IOSSIOSPEED set (termios keeps the previous speed), so the line's
        rate is taken to be the one the driver accepted."""
        ioctl = self._ioctl
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        if not 0 < baud <= 0x7FFFFFFF:
            raise RuntimeError(f"{self.endpoint} refuses {baud} baud: not a rate")
        try:
            ioctl(fd, _IOSSIOSPEED, struct.pack("i", baud))
        except OSError as e:
            raise RuntimeError(f"{self.endpoint} refuses {baud} baud: {e}")

    def _linux_speed(self, fd: int, baud: int, const: int | None = None) -> int:
        """Any rate on Linux, through termios2: the B constant `const` when the rate has one, else
        BOTHER and the rate itself (as pyserial does), in the output and in the input bits of
        c_cflag alike, with c_ispeed and c_ospeed set to it; then read back. The kernel keeps the
        rate the driver really runs in c_ispeed and c_ospeed. A driver that cannot run the rate
        refuses it, or runs the nearest one it can, accepted within RATE_TOLERANCE and returned.
        A rate refused either way leaves the line on the settings it had (`_refused`)."""
        ioctl = self._ioctl
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        if not 0 < baud <= 0xFFFFFFFF:
            raise RuntimeError(f"{self.endpoint} refuses {baud} baud: not a rate")
        buf = bytearray(_TERMIOS2.size)
        try:
            ioctl(fd, _TCGETS2, buf)
        except OSError as e:
            raise RuntimeError(f"{self.endpoint} refuses {baud} baud: {e}")
        saved = bytes(buf)

        def restore() -> bool:
            ioctl(fd, _TCSETS2, saved)
            return self._termios2_speeds(fd) == tuple(_TERMIOS2.unpack(saved)[-2:])
        try:
            try:
                t = list(_TERMIOS2.unpack(buf))
                bits = _BOTHER if const is None else const
                t[2] = ((t[2] & ~(_CBAUD | (_CBAUD << _IBSHIFT)))
                        | bits | (bits << _IBSHIFT))
                t[-2] = t[-1] = baud
                ioctl(fd, _TCSETS2, _TERMIOS2.pack(*t))
                ispeed, ospeed = self._termios2_speeds(fd)
            except OSError as e:
                raise RuntimeError(f"{self.endpoint} refuses {baud} baud: {e}")
            check_line_rate(self.endpoint, baud, ospeed)
            check_line_rate(self.endpoint, baud, ispeed)
        except RuntimeError as e:
            raise self._refused(e, restore, (OSError,)) from None
        return ospeed

    def _reset_board(self, fd: int) -> None:
        """Pulse the classic ESP32 auto-reset (run mode): keep IO0 high (DTR deasserted) and pulse
        EN low->high via RTS, so the board reboots and re-emits its boot banner. Best-effort: on a
        pty (or a wire without an auto-reset circuit) the modem-control lines are a harmless no-op,
        so this is safe to call unconditionally in CI. Mirrors esptool's ClassicReset polarity."""
        try:
            import fcntl
            import struct
            import termios
            dtr = struct.pack("I", termios.TIOCM_DTR)
            rts = struct.pack("I", termios.TIOCM_RTS)
            fcntl.ioctl(fd, termios.TIOCMBIC, dtr)      # DTR off  -> IO0 high (run, not download)
            fcntl.ioctl(fd, termios.TIOCMBIS, rts)      # RTS on   -> EN low  (reset asserted)
            time.sleep(0.1)
            fcntl.ioctl(fd, termios.TIOCMBIC, rts)      # RTS off  -> EN high (released -> boots)
            time.sleep(0.05)
        except Exception:
            pass

    def apply_config(self, config: dict) -> None:
        """Honour client link settings from HELLO.config before serving any verb (docs/design/01
        section 2). Today that is `{"baud": N}`; on a real tty it re-sets termios, on a pty it is
        a no-op. The daemon outlives connections, so the rate is set on every HELLO: a client that
        asks for none gets the operator's `--baud`, never the rate a previous client left (the
        same rule as the FTDI medium's `spi_hz`). An absent, non-integer or non-positive value
        means "none asked"."""
        if self._fd is None:
            return
        baud = config.get("baud") if isinstance(config, dict) else None
        if isinstance(baud, int) and not isinstance(baud, bool) and baud > 0:
            line = self._apply_baud(self._fd, baud)     # raises: the line keeps its rate
            self.baud, self.line_baud = baud, line
        elif self.baud != self._operator_baud:
            line = self._apply_baud(self._fd, self._operator_baud)
            self.baud, self.line_baud = self._operator_baud, line

    def _read_loop(self) -> None:
        wake = self._wake[0] if self._wake is not None else None
        watched = [self._fd] if wake is None else [self._fd, wake]
        while not self._closed.is_set():
            try:
                ready, _, _ = select.select(watched, [], [], 0.05)
            except (OSError, ValueError):
                break
            if self._halted.is_set():
                break               # interrupt(): not one more byte from a line no longer ours
            if self._fd not in ready:
                continue
            try:
                data = os.read(self._fd, 4096)
            except OSError as e:
                if e.errno in _WOULDBLOCK:
                    continue
                break               # EIO / hard error: the line is gone
            if not data:
                break               # EOF: the far side closed
            self._append(data)

    def _append(self, data: bytes) -> None:
        """Append device RX to the buffer, dropping the OLDEST bytes past the cap and counting the
        loss. Split out from the reader so the drop-oldest bound is unit-testable without a real fd.
        The loss is said on stderr at a bounded rate, after the lock is released (DropNote)."""
        note = None
        with self._lock:
            self._buf += data
            overflow = len(self._buf) - _BUF_MAX
            if overflow > 0:
                del self._buf[:overflow]            # drop-oldest: keep the newest _BUF_MAX bytes
                self._dropped += overflow
                note = self._drop_note.due(overflow, self._dropped)
        self._drop_note.say(note)

    def drain(self) -> bytes:
        """Return and clear all buffered RX (non-blocking)."""
        with self._lock:
            if not self._buf:
                return b""
            data = bytes(self._buf)
            self._buf.clear()
            return data

    def peek(self) -> bytes:
        """Return buffered RX WITHOUT removing it (non-blocking). The pump removes only what it
        actually sends (`consume`), so device output the client did not receive is never cleared."""
        with self._lock:
            return bytes(self._buf)

    def consume(self, n: int) -> None:
        """Drop the first `n` buffered RX bytes (those just sent to a client)."""
        if n <= 0:
            return
        with self._lock:
            del self._buf[:n]

    def write(self, data: bytes) -> None:
        """Write all of `data`, waiting for room as long as the line drains; RuntimeError when
        `interrupt()` was called before or during the wait (the bytes not written yet are not)."""
        if self._fd is None:
            raise RuntimeError("serial medium not open")
        wake = [self._wake[0]] if self._wake is not None else []
        view = memoryview(data)
        while view:
            if self._halted.is_set():
                raise RuntimeError(f"write to {self.endpoint} interrupted")
            try:
                n = os.write(self._fd, view)
            except OSError as e:
                if e.errno in _WOULDBLOCK:
                    select.select(wake, [self._fd], [], 0.5)
                    continue
                raise
            view = view[n:]

    def interrupt(self) -> None:
        """Stop at once, from another thread: the reader reads no more, and a write waiting for room
        returns. The fd stays open until close() (its owner's), so no other thread can find it
        closed or reused under it."""
        self._halted.set()
        if self._wake is not None:
            try:
                os.write(self._wake[1], b"x")
            except OSError:
                pass                        # the pipe is full: it already wakes every wait

    def caps(self) -> dict:
        with self._lock:
            dropped = self._dropped
        meta = {"port": self.endpoint, "baud": self.baud, "rx_dropped": dropped,
                "rx_buf_max": _BUF_MAX}
        if self.line_baud is not None and self.line_baud != self.baud:
            meta["line_baud"] = self.line_baud      # the driver rounded the rate, within tolerance
        return {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream",
                "meta": meta}

    def scan(self, seconds: float | None = None, count: int | None = None) -> list[dict]:
        # A stream port advertises itself instantly; the listen-window/count hints do not apply.
        return [{"port": self.endpoint, "baud": self.baud}]

    def alive(self) -> bool:
        """False once the RX reader has stopped because the line hit EOF / a hard error (e.g. a
        pty whose master closed). The daemon uses this to retire when the medium goes away."""
        return self._reader is not None and self._reader.is_alive()

    def close(self) -> None:
        self._closed.set()
        if self._reader is not None:
            self._reader.join(timeout=0.5)
        if self._fd is not None:
            # No tcflush, halted or not: the output queue is the tty's, shared with any other
            # opener (the bridge that took the line), see the module docstring.
            try:
                os.close(self._fd)
            except OSError:
                pass
        self._fd = None
        if self._wake is not None:
            for end in self._wake:
                try:
                    os.close(end)
                except OSError:
                    pass
            self._wake = None
