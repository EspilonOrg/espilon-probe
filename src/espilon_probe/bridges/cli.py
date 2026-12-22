"""probe-bridge - the generic real/loopback bridge entry point (docs/design/02-bridge-contract.md).

    probe-bridge --medium serial --endpoint /dev/ttyUSB0 --listen 127.0.0.1:0

opens the medium, binds a TCP listener, announces the chosen port, then serves the wire tunnel
against that medium as a PERSISTENT daemon (docs/design/00 decision 5): it holds the medium open and its
RX FIFO across the discrete per-verb `probe` connections, retiring on an idle timeout or when the
medium goes away. Invoked two ways, same code:

  - auto-spawned + detached on loopback by `probe --backend serial --target <path>` (the first
    invocation spawns it; later invocations for the same target connect to the running one);
  - run long-lived near hardware (or for the conformance harness, over a pty).

The client never imports this; it spawns it as a subprocess (`python -m espilon_probe.bridges`),
so the client core stays stdlib-only (docs/design/02 section 4).

The wire has no authentication and no encryption. `--listen` on anything but a loopback address
is refused (exit 2) unless `--allow-remote` is given; the recommended way to reach a bridge from
another machine is an SSH or WireGuard tunnel to its loopback port.

With `--announce PATH` (how the launcher starts its daemon) the bridge makes up a session token,
writes it only into that 0600 file and refuses every HELLO that does not carry it: another user of
the machine reaches the loopback port but not the medium. The token is never on argv, in the
environment or on stdout. It is not network authentication: it travels in clear.

Every serial bridge on POSIX (the daemon the launcher starts, one run by hand, the systemd unit)
also holds, for its whole life, an exclusive flock on a lock file named after the device's real
path (`_hold_device_lock`), taken BEFORE the line is opened. The lock lives in one directory per
user that no environment variable moves, /tmp/espilon-probe-<uid>-locks (`_lock_dir`): the
rendezvous directory follows ESPILON_PROBE_RUNTIME and XDG_RUNTIME_DIR, which differ between a
desktop session, cron, ssh and `su` to the same user, and two daemons keyed by two rendezvous
directories must still meet on one lock. A second bridge of the same user for the same device
refuses to start in one line instead of opening the line, changing its rate and stealing half its
bytes. Another user (root through sudo, the systemd unit's own `probe` user) has another lock
directory and does not meet this one; the instances of the systemd unit meet each other in the
/tmp the unit gives them all (/run/probe-bridge, bound on /tmp). Any local account can create
this directory in the host's /tmp first: the bridge then refuses to start (a local limit of 1.0,
SECURITY.md), it never locks in a directory another user owns.

Every KEEP_INTERVAL seconds, on a thread of its own and so during a session as well as between
two, the bridge checks that its lock file and its announce file are still there and re-creates them
when something removed them (`_Rendezvous`): a second bridge started after that is refused. One
that took the lock in the interval before the check wins it: the older bridge then ends the
session it serves, stops reading the line and abandons a write still waiting on it, and retires.
The tty itself is not locked (no TIOCEXCL), so esptool or the
Arduino IDE can still open it. On Windows the COM port is opened exclusively, which already refuses
a second bridge.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import secrets
import signal
import stat
import sys
import threading

from ..core import platforms
from ..core.render import escape_unencodable_output, safe_text
from .server import (IPV6_UNSUPPORTED, BridgeServer, RemoteListenRefused, _alive,
                     _is_ipv6_literal, _resolves_to_loopback)

# Emitted on stdout once the listener is bound (for a foreground/interactive run); the
# machine-readable rendezvous for a launcher is the --announce file.
READY_PREFIX = "PROBE_BRIDGE_LISTENING"

# Default daemon idle lifetime: retire after this many seconds with no client connection, so an
# auto-spawned bridge can never leak. Overridable with --idle-timeout (<=0 disables).
DEFAULT_IDLE_TIMEOUT = 120.0

REMOTE_RISK = ("the probe wire has no authentication and no encryption: anyone who can reach the "
               "port drives the medium (reads, writes, resets the device)")


def _make_medium(name: str, endpoint: str, baud: int, reset_on_open: bool = False):
    refusal = platforms.medium_refusal(name)
    if refusal is not None:
        raise SystemExit(f"probe-bridge: {refusal}")
    if name == "serial":
        if platforms.is_windows():
            # A COM port through the Win32 comm API (ctypes, stdlib): same shape, caps and verbs.
            from .media.winserial import ComPortMedium
            try:
                return ComPortMedium(endpoint, baud=baud, reset_on_open=reset_on_open)
            except RuntimeError as e:
                raise SystemExit(f"probe-bridge: {e}")
        from .media.serial import SerialMedium
        return SerialMedium(endpoint, baud=baud, reset_on_open=reset_on_open)
    if name == "socketcan":
        from .media.socketcan import CanMedium
        return CanMedium(endpoint)
    if name == "hci":
        # Real BLE central over BlueZ (bleak), behind the [hci] extra. The import of bleak is LAZY,
        # inside HciMedium, so selecting hci here without the extra installed fails with a clear,
        # actionable error and NOTHING imports bleak at module load (docs/design/ble-gatt.md
        # section 7). The medium owns an asyncio loop thread + one persistent BleakClient to the
        # target and the D-Bus-error -> ATT-code map.
        from .media.hci import HciMedium
        return HciMedium(endpoint)
    if name in ("ftdi-spi", "ftdi"):
        # Real SPI master over an FT232H/FT2232H (pyftdi), behind the [ftdi] extra. The import of
        # pyftdi is LAZY, inside SpiFtdiMedium.open(), so selecting ftdi-spi here without the extra
        # installed fails with a clear, actionable error and NOTHING imports pyftdi at module load
        # (docs/design/real-bus-backends.md section 2). `ftdi` is an alias, so the medium answers to
        # the same name as the client backend (`probe --backend ftdi`); `ftdi-spi` stays the name
        # the launcher spawns, so a daemon already running under it is still found. The I2C twin
        # (ftdi-i2c) is not shipped; it falls through to the clean refusal below.
        from .media.ftdi import SpiFtdiMedium
        return SpiFtdiMedium(endpoint, baud=baud)
    # Other hardware media (ftdi-i2c, openocd, sdr, killerbee...) land later, each importing its own
    # optional dependency lazily inside its module. Refuse clean until then.
    raise SystemExit(f"probe-bridge: medium {name!r} is not implemented yet")


def _parse_listen(listen: str) -> tuple[str, int]:
    host, _, port = listen.rpartition(":")
    if not host:
        raise SystemExit(f"probe-bridge: bad --listen {listen!r} (expected host:port)")
    if not (port.isascii() and port.isdigit()):    # int() would also take "+0", "0_0", " 0"
        raise SystemExit(f"probe-bridge: bad --listen {listen!r} (port not a number)")
    return host, int(port)


def _write_announce(path: str, port: int, token: str) -> None:
    """Atomically publish {port, pid, token} so a launcher can discover a running daemon by
    --target, and prove to it that it read this file."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        # 0600: only this user reads or replaces the rendezvous (its directory is private too), and
        # so only this user learns the token.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"port": port, "pid": os.getpid(), "token": token}, fh)
        os.replace(tmp, path)
    except BaseException:
        _remove_announce(tmp)           # a SIGTERM mid-write leaves no temporary file either
        raise


def _remove_announce(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _retire_announce(path: str) -> None:
    """Remove the announce file on exit, but only while it still names this process. It is the
    auto-spawned daemon's rendezvous: once another daemon has published itself there, removing it
    would hide a live daemon and let the next launcher spawn a second one on the same target."""
    try:
        with open(path, encoding="utf-8") as fh:
            owner = json.load(fh).get("pid")
    except (OSError, ValueError, AttributeError):
        return                              # gone, or not ours to judge: leave it
    if owner == os.getpid():
        _remove_announce(path)


class DeviceBusy(Exception):
    """Another probe daemon of this user already serves the device."""


# Where the device locks live: fixed per user and read from no environment variable, so every
# bridge of this user meets the others' locks whatever its session set (see the module docstring).
# /tmp is shared by every user of the host, so the directory is checked as the rendezvous one is.
# Read at call time (the test suite points it at a directory of its own).
LOCK_BASE = "/tmp"

# How often a bridge checks its device lock and its announce file, between sessions and during one.
KEEP_INTERVAL = 0.25


def _say(line: str) -> None:
    """One line to stderr that can never end the caller: a bridge run by hand may have its stderr
    on a pipe whose reader left (`probe-bridge ... 2>&1 | grep -m1 LISTENING`) or on a terminal
    that hung up, and a failed print must not kill the thread that keeps the lock."""
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _lock_dir_path(base: str | None = None) -> str:
    """The path of this user's device-lock directory, under `base` (LOCK_BASE when not given)."""
    return os.path.join(LOCK_BASE if base is None else base, f"espilon-probe-{os.getuid()}-locks")


def _user_named(uid: int) -> str:
    """`user NAME (uid N)`, or `uid N` for a uid with no account name."""
    try:
        import pwd
        return f"user {pwd.getpwuid(uid).pw_name} (uid {uid})"
    except (ImportError, KeyError):
        return f"uid {uid}"


def _lock_dir(base: str | None = None) -> str:
    """This user's device-lock directory, created 0700 when absent; refused (RuntimeError) when it
    is another user's, a symlink, not a directory, or one others can enter: whoever can write in it
    could hold a lock this bridge would then wait on, or plant a symlink for it to follow. The
    refusal says what to run: what is the user's own they can fix; an entry another user made in
    a shared /tmp (sticky: only its owner or root can remove it) needs an administrator."""
    path = _lock_dir_path(base)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    uid = os.getuid()
    if st.st_uid != uid:
        raise RuntimeError(
            f"refusing the lock directory {path}: it belongs to {_user_named(st.st_uid)}, not to "
            f"you (uid {uid}), so that user could hold or swap your device locks; only its owner "
            f"or an administrator can remove it: ask one to run `sudo rm -rf {path}` (probe "
            "re-creates it)")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        what = "a symlink" if stat.S_ISLNK(st.st_mode) else "not a directory"
        raise RuntimeError(f"refusing the lock directory {path}: it is {what}; remove it with "
                           f"`rm {path}` (probe re-creates it as a private directory)")
    if st.st_mode & 0o077:
        raise RuntimeError(f"refusing the lock directory {path}: its mode is "
                           f"{stat.S_IMODE(st.st_mode):04o}, other users can enter it; make it "
                           f"private with `chmod 700 {path}`")
    return path


def _key_lock_path(real: str, lock_dir: str | None = None) -> str:
    """The lock file of the device whose real path is `real`, in `lock_dir` (this user's,
    `_lock_dir()`, when not given)."""
    key = hashlib.sha1(real.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return os.path.join(lock_dir or _lock_dir(), f"device-{key}.lock")


def _device_lock_path(endpoint: str, lock_dir: str | None = None) -> str:
    """The lock file of the device behind `endpoint`, named after its real path, so every
    spelling of the device shares it."""
    return _key_lock_path(os.path.realpath(endpoint), lock_dir)


def _hold_device_lock(medium: str, endpoint: str, lock_dir: str | None = None, *,
                      announced: bool = True) -> int | None:
    """Take, without waiting, the exclusive flock of the device a serial bridge serves, and return
    its fd: the lock lasts as long as the fd stays open (the bridge's life; the kernel drops it
    when the process dies, however it dies). None when no lock applies: another medium, or
    Windows, where the COM port opens exclusively. Every serial bridge takes it, the one probe
    starts (--announce) and one run by hand or by the systemd unit alike: two of them on one
    device would each set the rate and take half the bytes. `announced` only words a later
    refusal (a bridge run by hand has no `probe release`).

    The lock file is separate from the tty, so the tty stays open to other tools. It holds the pid
    and the spelling of the bridge that took it, read only to word the refusal; the flock alone
    decides. Raises DeviceBusy when another bridge holds it, RuntimeError when the lock cannot be
    taken for any other reason: a bridge that cannot tell whether it is alone does not start."""
    if medium != "serial" or os.name == "nt":
        return None
    return _take_device_lock(endpoint, lock_dir, announced=announced)


def _take_device_lock(endpoint: str, lock_dir: str | None = None, *, real: str | None = None,
                      announced: bool = True) -> int:
    """The flock of `_hold_device_lock`, with no question of whether one applies (the keeper takes
    it back with this, giving the `real` path it resolved once at start). Same errors: DeviceBusy,
    RuntimeError."""
    import fcntl
    real = os.path.realpath(endpoint) if real is None else real
    try:
        path = _key_lock_path(real, lock_dir)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except Exception as e:
        raise RuntimeError(f"cannot take the lock of {real}: {e}") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        holder = None
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            try:
                holder = json.loads(os.pread(fd, 4096, 0).decode("utf-8"))
            except (OSError, ValueError):
                holder = {}
            if not isinstance(holder, dict):
                holder = {}
        os.close(fd)
        if holder is None:
            raise RuntimeError(f"cannot take the lock of {real}: {e}") from None
        raise DeviceBusy(_busy_message(real, holder)) from None
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": os.getpid(), "endpoint": endpoint,
                                  "announced": announced}).encode(), 0)
    except OSError:
        pass                    # the words of a later refusal only; the flock is held
    return fd


def _busy_message(real: str, holder: dict) -> str:
    """Why a second bridge for `real` refuses, from what the holder wrote in the lock file."""
    pid, given = holder.get("pid"), holder.get("endpoint")
    if not (isinstance(pid, int) and isinstance(given, str)):
        return (f"{real} is already served by another probe bridge; stop it with `probe --backend "
                "serial --target DEVICE release`, or end the probe-bridge process that serves it")
    if holder.get("announced") is False:
        return (f"{real} is already served by a probe-bridge started by hand or as a service (pid "
                f"{pid}, for {given!r}): use it through its --listen port (probe --target "
                f"tcp://127.0.0.1:PORT ...), or stop pid {pid}")
    return (f"{real} is already served by another probe bridge (pid {pid}, started for "
            f"{given!r}); stop it with `probe --backend serial --target {given} release`, or end "
            f"pid {pid} if that finds none")


def _same_file(path: str, fd: int) -> bool:
    """Whether `path` is still the file open on `fd` (not removed, not replaced by another one)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    mine = os.fstat(fd)
    return (st.st_dev, st.st_ino) == (mine.st_dev, mine.st_ino)


class _Rendezvous:
    """What a bridge keeps in place while it runs: its device lock and, when it has one, its
    announce file. A temp-dir cleaner, a logout that wipes the runtime directory, or a `probe
    release` of a development build can remove either while the bridge lives; then the next command
    would not find it, and a second bridge would not meet its lock. `watch()` runs `ok()` every
    KEEP_INTERVAL seconds on a thread of its own, whether a client is served or not, and `ok()` puts
    back what disappeared. It returns False when the bridge must retire: another bridge took the
    device's lock in the meantime (it serves the line now), or the lock can no longer be taken or
    checked at all; `watch()` then calls its `on_lost`, which ends the session in progress. It never
    goes on serving without knowing it holds the lock.

    The device's real path is resolved once, here: re-resolving it on each check would move the
    lock to another device when a udev symlink given as the endpoint is re-pointed, leaving the
    line this bridge has open unlocked."""

    def __init__(self, endpoint: str, announce: str | None, lock_fd: int | None,
                 lock_dir: str | None = None):
        self.endpoint, self.announce = endpoint, announce
        self.real = os.path.realpath(endpoint) if lock_fd is not None else endpoint
        self.lock_fd, self.lock_dir = lock_fd, lock_dir
        self.port: int | None = None
        self.token: str | None = None
        self.lost = threading.Event()
        self._stop = threading.Event()
        # Whether the keeper thread runs, said by the thread itself under `_gate`, which stop()
        # takes too; `_done` is set when it has returned. See stop().
        self._gate = threading.Lock()
        self._running = False
        self._done = threading.Event()
        self._closed = False
        self._said: str | None = None        # the announce error last printed, said only once

    def needed(self) -> bool:
        """Whether there is anything to keep: a lock, or an announce file."""
        return self.lock_fd is not None or bool(self.announce)

    def ok(self) -> bool:
        if self.lock_fd is not None:
            try:
                if not _same_file(_key_lock_path(self.real, self.lock_dir), self.lock_fd):
                    fd = _take_device_lock(self.endpoint, self.lock_dir, real=self.real,
                                           announced=bool(self.announce))
                    os.close(self.lock_fd)
                    self.lock_fd = fd
            except (DeviceBusy, RuntimeError, OSError) as e:
                _say(f"probe-bridge: the lock of {self.real} was removed and cannot be taken "
                     f"back ({e}); retiring")
                return False
        if self.announce and self.port is not None and not os.path.exists(self.announce):
            self._announce_again()
        return True

    def watch(self, on_lost) -> None:
        """Check every KEEP_INTERVAL seconds until stop(); on a failed check, call `on_lost()`
        once and stop checking. A check that raises anything is a failed check: a keeper that
        cannot tell whether it still holds the lock must not let the bridge serve on (a thread that
        died on the error would leave it serving next to the bridge that took the line)."""
        def run() -> None:
            with self._gate:
                if self._stop.is_set():
                    return                  # stopped before it ran: nothing waits for it
                self._running = True
            try:
                while not self._stop.wait(KEEP_INTERVAL):
                    try:
                        kept = self.ok()
                    except Exception as e:
                        _say(f"probe-bridge: cannot check the lock of {self.real} ({e}); retiring")
                        kept = False
                    if not kept:
                        self.lost.set()
                        try:
                            on_lost()
                        except Exception:
                            pass            # `lost` is set: the serving loop ends on it too
                        return
            finally:
                self._done.set()
        threading.Thread(target=run, name="probe-bridge-keeper", daemon=True).start()

    def stop(self) -> None:
        """End the checks and wait for one in progress, so nothing is re-written after this. Only
        ever called from the clean-up, where a SIGTERM or SIGINT no longer raises (`_stop_once`): the
        locks taken here can then not be left held.

        The thread is waited for only if it says it runs, never through Thread.join(): a thread
        whose start was cut by an exception is one Python will not join ("cannot join thread before
        it is started"), which used to skip the rest of the clean-up with a traceback. `_serve`
        no longer lets a SIGTERM or a Ctrl-C raise inside the start (`_stop_once`, `deferred`); an
        in-process caller that starts the keeper with a handler of its own still could. `_gate`
        orders the two sides: either the thread said it runs before the stop, and this waits for
        it to return, or it sees the stop first and makes no check (its loop's wait returns at
        once; the early return under `_gate` says so before the loop)."""
        with self._gate:
            self._stop.set()
            running = self._running
        if running:
            self._done.wait()

    def _announce_again(self) -> None:
        """Write the announce file again, in a directory re-created private (POSIX). On Windows a
        directory that is gone is not re-created: its access list could not be checked here. A
        failure is printed once, not on every check (the bridge's stderr is a file nobody reads
        while it runs, and a check comes four times a second)."""
        folder = os.path.dirname(os.path.abspath(self.announce))
        try:
            if not os.path.isdir(folder):
                if os.name == "nt":
                    return
                os.makedirs(folder, mode=0o700, exist_ok=True)
            if os.name != "nt":
                from ..backends.serial import _check_private
                _check_private(folder)
            _write_announce(self.announce, self.port, self.token)
            self._said = None
        except Exception as e:
            said = f"probe-bridge: cannot write the announce file again: {e}"
            if said != self._said:
                _say(said)
                self._said = said

    def close(self) -> None:
        """Stop the checks, then drop the lock. Once only: a second call does nothing."""
        if self._closed:
            return
        self._closed = True
        self.stop()
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


# The exit status of a bridge stopped by SIGINT (Ctrl-C): 128 + the signal number, as a shell
# reports a process a SIGINT ended, so a script tells "interrupted" from "retired" (0).
INTERRUPTED = 128 + 2

# The exit status of a bridge whose medium went away (an adapter unplugged, a line hung up): a
# failure, so a service manager that restarts on failure (the systemd unit's Restart=on-failure)
# starts it again, and it serves once the device is back. Retiring for idleness or a lost lock is 0.
MEDIUM_GONE = 1


def _stop_once():
    """A handler for SIGTERM and SIGINT that raises SystemExit the first time only, the call that
    disarms it, and a context in which it only takes note: SystemExit(0) for SIGTERM,
    SystemExit(INTERRUPTED) for SIGINT.

    SIGTERM is how a daemon is stopped (`kill`, systemd, a launcher's teardown), SIGINT how a
    person stops one run in a terminal (Ctrl-C). Python's default for SIGTERM ends the process
    without running `finally`, which left the --announce file (the auto-spawned daemon's
    rendezvous) naming a dead PID; its default for SIGINT raises KeyboardInterrupt wherever the
    main thread is, which printed a traceback on every Ctrl-C. So the first of either becomes a
    normal exit and the clean-up runs. Every later one, of either signal, does nothing: a second
    signal (systemd's stop sequence, an impatient `kill`, a second Ctrl-C) raised inside the
    clean-up used to cut it short, and when it landed inside a lock the clean-up was taking, left
    that lock held and the bridge wedged for good.

    The one-shot is a list.pop(), a single step no other handler can run inside of: of two
    handlers that race, exactly one raises.

    Inside `deferred()`, a signal is noted and the handler returns; the first one noted raises as
    the context ends, outside whatever the body was doing. This is for code that an exception must
    not cut, whatever bytecode it lands on: starting the keeper thread. `Thread.start()` waits on a
    `threading.Condition`, and CPython's `Condition.wait()` is not safe against an exception raised
    between releasing its lock and re-taking it: the `with` around it then releases an unlocked
    lock, and `RuntimeError: release unlocked lock` replaces the SystemExit (a traceback, exit 1).
    Blocking the two signals in the main thread around the start is not enough: the kernel then
    hands a signal sent to the process to another thread (the line's reader), and Python still runs
    the handler in the main thread, at its next bytecode. The handler is what runs there, whichever
    thread the signal reached and on every platform, so the handler is what waits."""
    armed = [True]
    holding: list[bool] = []
    noted: list[int] = []

    def handler(signum, frame) -> None:
        if holding:
            noted.append(signum)
            return
        try:
            armed.pop()
        except IndexError:
            return
        raise SystemExit(INTERRUPTED if signum == signal.SIGINT else 0)

    def disarm() -> None:
        try:
            armed.pop()
        except IndexError:
            pass

    @contextlib.contextmanager
    def deferred():
        holding.append(True)
        try:
            yield
        finally:
            holding.pop()
            if noted:
                handler(noted[0], None)
    return handler, disarm, deferred


def _install_stop_handler(handler) -> dict:
    """Install `handler` for SIGTERM, and for SIGINT unless SIGINT is ignored (a bridge started in
    the background of a script, or under nohup, keeps ignoring it, as it was asked to). Only from
    the main thread, where Python allows it. Returns {signal: previous handler} of what it
    replaced."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous = {signal.SIGTERM: signal.signal(signal.SIGTERM, handler)}
    if signal.getsignal(signal.SIGINT) is not signal.SIG_IGN:
        previous[signal.SIGINT] = signal.signal(signal.SIGINT, handler)
    return previous


def build_parser() -> argparse.ArgumentParser:
    """The probe-bridge command line. Separate from main() so the generated CLI reference
    (scripts/gen_cli_ref.py) documents the parser that actually runs."""
    ap = argparse.ArgumentParser(
        prog="probe-bridge",
        description="Generic bridge: terminate the probe wire tunnel into a real medium.",
        epilog=f"Security: {REMOTE_RISK}. Keep the default loopback --listen and reach it through "
               "a tunnel (ssh -L 41000:127.0.0.1:41000 BRIDGE_HOST); --allow-remote is for a network "
               "you control end to end.")
    ap.add_argument("--medium", required=True,
                    help="serial, socketcan, hci or ftdi (ftdi-spi is the same)")
    ap.add_argument("--endpoint", required=True,
                    help="the device or interface: /dev/ttyUSB0, COM3, /dev/pts/3, can0")
    ap.add_argument("--listen", default="127.0.0.1:0",
                    help="TCP address to listen on (port 0: any free port); an address that is "
                         "not loopback is refused without --allow-remote")
    ap.add_argument("--allow-remote", action="store_true",
                    help="accept a --listen address that is not loopback. Risk: no "
                         "authentication, no encryption, whoever reaches the port drives the "
                         "device; prefer an SSH or WireGuard tunnel")
    ap.add_argument("--baud", type=int, default=115200,
                    help="line rate of a serial device, used when a client asks for none")
    ap.add_argument("--announce", metavar="PATH",
                    help="write the port, the pid and a session token to this file once "
                         "listening (removed on exit), and serve only the clients that send that "
                         "token: how probe starts its own bridge")
    ap.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT,
                    help="exit after this many seconds with no client (0 or less: never)")
    ap.add_argument("--reset-on-open", action="store_true",
                    help="reset the board through DTR and RTS once the line is open, to capture "
                         "a banner printed only at boot")
    return ap


def main(argv: list[str] | None = None) -> int:
    """The probe-bridge command. Stopped by Ctrl-C (SIGINT) once this function runs, it says so in
    one line and exits INTERRUPTED (130), never with a traceback, whether the signal came before
    the handler was in place (while the line opens) or after (through the clean-up). A Ctrl-C while
    the interpreter is still importing the package, before this runs, is Python's own."""
    try:
        return _main(argv)
    except SystemExit as e:
        if e.code == INTERRUPTED:
            _say("probe-bridge: interrupted")
        raise
    except KeyboardInterrupt:
        _say("probe-bridge: interrupted")
        return INTERRUPTED


def _main(argv: list[str] | None) -> int:
    escape_unencodable_output()        # an endpoint or an OS error message in any language
    args = build_parser().parse_args(argv)

    host, port = _parse_listen(args.listen)
    if _is_ipv6_literal(host):
        print(f"probe-bridge: refusing --listen {args.listen}: {IPV6_UNSUPPORTED}",
              file=sys.stderr, flush=True)
        return 2
    # Refuse a remote listen BEFORE the medium is opened (opening a serial line can reset the
    # board). This early check resolves the name; bind() checks the address it really got.
    if not args.allow_remote and not _resolves_to_loopback(host):
        print(f"probe-bridge: refusing --listen {args.listen}: not a loopback address. "
              f"{REMOTE_RISK[0].upper()}{REMOTE_RISK[1:]}. Reach it through a tunnel "
              "(ssh -L 41000:127.0.0.1:41000 BRIDGE_HOST), or pass --allow-remote to accept the risk.",
              file=sys.stderr, flush=True)
        return 2
    medium = _make_medium(args.medium, args.endpoint, args.baud, reset_on_open=args.reset_on_open)
    # Before the line is opened: opening it sets its rate (and with --reset-on-open resets the
    # board) under the daemon that already serves it.
    try:
        device_lock = _hold_device_lock(args.medium, args.endpoint,
                                        announced=bool(args.announce))
    except (DeviceBusy, RuntimeError) as e:
        print(f"probe-bridge: {e}", file=sys.stderr, flush=True)
        return 1
    keeper = _Rendezvous(args.endpoint, args.announce, device_lock)
    try:
        # The process ends right after: SIGTERM and SIGINT stay ignored until it does, so a second
        # one that comes once the clean-up is over still does nothing. Given back, the default
        # handler would end the process by that signal instead of with its status, and a spent
        # Python handler is not enough: the interpreter puts SIG_DFL back as it shuts down.
        return _serve(args, medium, host, port, keeper, restore_signals=False)
    finally:
        keeper.close()                  # a no-op once _serve has closed it (after the medium)


def _serve(args, medium, host: str, port: int, keeper: _Rendezvous | None = None, *,
           restore_signals: bool = True) -> int:
    """Open the medium, bind, announce and serve until the bridge retires or is stopped, then clean
    up. SIGTERM and SIGINT stop it through the clean-up (`_stop_once`); their previous handlers are
    given back on return when `restore_signals` (an in-process caller), and both are left ignored
    when the caller is the process's own entry point (main), which exits next."""
    try:
        medium.open()
    except Exception as e:
        print(f"probe-bridge: {e}", file=sys.stderr, flush=True)
        return 1

    # An announced daemon serves only whoever can read its announce file: 128 random bits, made up
    # here, written only there (never argv, environment or stdout, which other users can read).
    token = secrets.token_hex(16) if args.announce else None
    server = BridgeServer(medium, host, port, allow_remote=args.allow_remote, token=token)
    try:
        bound = server.bind()
    except RemoteListenRefused as e:
        medium.close()
        print(f"probe-bridge: {e}; pass --allow-remote to accept the risk", file=sys.stderr,
              flush=True)
        return 2
    except OSError as e:
        medium.close()
        print(f"probe-bridge: cannot bind {args.listen}: {e}", file=sys.stderr, flush=True)
        return 1
    if args.allow_remote and not _resolves_to_loopback(host):
        print(f"probe-bridge: warning: listening on {args.listen} with no authentication "
              "(--allow-remote)", file=sys.stderr, flush=True)

    # SIGTERM and SIGINT exit through the `finally` below (the announce file is removed on exit, as
    # --help says). Installed BEFORE the announce is written, so no window leaves a file behind;
    # only from the main thread, where Python allows it (an in-process caller on another thread
    # keeps its own).
    on_stop, disarm, deferred = _stop_once()
    previous = _install_stop_handler(on_stop)
    idle_timeout = args.idle_timeout if args.idle_timeout and args.idle_timeout > 0 else None
    medium_alive = getattr(medium, "alive", None)
    if keeper is not None:
        keeper.port, keeper.token = bound, token

    failed = False

    def liveness() -> bool:
        if keeper is not None and keeper.lost.is_set():
            return False
        return bool(medium_alive()) if medium_alive is not None else True
    try:
        # The endpoint is already open by this point, which the conformance harness relies on for
        # ordering (it boots the device only after the bridge is up so the banner is captured, not
        # lost to a closed fd). Announce, then serve.
        if args.announce:
            _write_announce(args.announce, bound, token)
        # From here the lock and the announce file are checked during a session too: a bridge
        # that lost its lock ends the session it serves at once (server.interrupt). A signal that
        # comes while the keeper starts raises once it has started (`_stop_once`, `deferred`).
        if keeper is not None and keeper.needed():
            with deferred():
                keeper.watch(server.interrupt)
        print(f"{READY_PREFIX} {bound}", flush=True)
        try:
            server.serve_forever(idle_timeout=idle_timeout, liveness=liveness)
        except OSError as e:
            # The listener cannot wait or accept any more (out of descriptors, the network stack
            # gone): said, and an error status, never taken for an idle retirement.
            _say(f"probe-bridge: stopped accepting connections: {safe_text(str(e), limit=160)}; "
                 "exiting with status 1")
            failed = True
        gone = _medium_gone(medium_alive, keeper)
        if gone:
            # Said before the clean-up, which can wait on the line: the journal shows it at once.
            _say(f"probe-bridge: {safe_text(args.endpoint, limit=120)} went away (unplugged, or "
                 f"its line closed); exiting with status {MEDIUM_GONE}")
    finally:
        # Disarmed first, inside a try whose `finally` is the clean-up: a signal that lands before
        # the disarm raises there (and disarms the handler itself) and the clean-up still runs; one
        # that lands after does nothing. Either way nothing can raise inside the clean-up, so it
        # runs to its end and never leaves a lock it takes held.
        try:
            disarm()
        finally:
            _clean_up(server, medium, keeper, args.announce,
                      previous if restore_signals else dict.fromkeys(previous, signal.SIG_IGN))
    return 1 if failed else MEDIUM_GONE if gone else 0


def _medium_gone(medium_alive, keeper) -> bool:
    """Whether serving stopped because the medium died, rather than for a reason of the bridge's
    own: idle, a lost lock (interrupt() halts the medium, so its `alive()` reads False too), a
    signal (which never gets here). A medium without `alive()` never dies as far as we know."""
    if medium_alive is None:
        return False
    if keeper is not None and keeper.lost.is_set():
        return False
    return not _alive(medium_alive)


def _clean_up(server, medium, keeper, announce, previous) -> None:
    """The end of `_serve`, in this order: stop the keeper (nothing is re-announced once the clean-up
    has begun), close the listener and the line, retire the announce file, drop the device lock
    (after the line is closed: the next bridge may open it), and only then give SIGTERM and SIGINT
    the handlers in `previous` ({signal: handler}; None or empty: none set)."""
    if keeper is not None:
        keeper.stop()
    server.close()
    medium.close()
    if announce:
        _retire_announce(announce)
    if keeper is not None:
        keeper.close()
    for signum, handler in (previous or {}).items():
        signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
