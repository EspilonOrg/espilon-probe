"""serial backend: a loopback launcher for a real UART over a serial device, a pty or a COM port.

`probe --backend serial --target /dev/ttyUSB0` (or `--target COM3` on Windows) stays simple for
the user, but internally probe reaches a PERSISTENT `probe-bridge` daemon for the serial medium
and connects to it over the ordinary wire tunnel (docs/design/00 decision 5, docs/design/02
sections 3-4). The client holds ZERO medium knowledge: the fd + termios (or COM handle) + raw-pump
I/O lives in the bridge's serial medium; here the client only does process orchestration +
rendezvous.

Why PERSISTENT (the fix for "async output lost between verbs"): each `probe` invocation is one
short-lived connection running one verb. If every verb spawned and tore down its own bridge, the
medium (and its RX buffer) would close between a `probe uart write` and a later `probe uart read`,
losing the device output emitted in between - exactly the failure mode the corpus's persistent
session solves. So the FIRST `probe --backend serial --target X` spawns a detached daemon that holds
the medium open and keeps its RX FIFO; SUBSEQUENT invocations for the same target DISCOVER and
connect to the already-running daemon instead of spawning a new one. The daemon retires itself on an
idle timeout or when the medium goes away, so nothing leaks. Discovery is a per-target rendezvous
file (port + pid) under a runtime dir; the spawn decision is serialized by a file lock AND the
liveness check trusts the registered PID - a transient reachability-probe failure under connection
fan-out is NOT read as "no daemon" - so concurrent first-touches converge on a SINGLE daemon.

The same launcher runs on POSIX and on Windows. The runtime dir is the user's own (checked on
POSIX, %TEMP% on Windows), the rendezvous file is 0600, the lock is fcntl or msvcrt, the user in
the key is the uid or the token's SID, and a registered pid this user cannot signal or query is
never taken for its daemon. On Windows the daemon holds the COM port exclusively and retires after
30 idle seconds (120 elsewhere); `probe release` stops it at once.

This is a subclass of the tunnel client (VirtualBackend): once connected it IS the tunnel client, so
the RAW-STREAM path (`stream_read`/`stream_write`) is inherited unchanged. `close()` only closes the
tunnel connection; it does NOT kill the daemon (that is the whole point of persistence).
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import time

from ..core import platforms, wire
from ..core.errors import ProbeError, UsageError
from .virtual import VirtualBackend

# How long to wait for a freshly-spawned daemon to announce its port.
_SPAWN_READY_TIMEOUT = 10.0
# Line rate a daemon spawned here starts at when the operator gives none (`probe-bridge --baud`).
DEFAULT_BAUD = 115200

# Idle lifetime handed to an auto-spawned daemon (overridable for tests via env, below). Shorter on
# Windows, where the daemon holds the COM port exclusively: esptool or the Arduino IDE cannot open
# it until the daemon retires (or `probe release` stops it).
def _default_idle_timeout(os_name: str | None = None) -> float:
    return 30.0 if (os.name if os_name is None else os_name) == "nt" else 120.0


_DEFAULT_IDLE_TIMEOUT = _default_idle_timeout()


class SerialBackend(VirtualBackend):
    _transport_label = "serial"

    def __init__(self, target: str | None = None, baud: int | None = None):
        # The tunnel target is not known until we discover/spawn the daemon (set in open()).
        # The rate is always the effective one (`--baud`, else DEFAULT_BAUD), so HELLO always
        # carries it. The daemon is spawned by whichever command ran first and keeps that
        # command's rate as its own; a command that sent no rate would run at it. Only the remote
        # tunnel (`virtual`) leaves the rate to the relay, whose operator chose it.
        super().__init__(target=None, baud=DEFAULT_BAUD if baud is None else baud)
        # The device's real path (/dev/ttyUSB0 by default); on Windows a COM port in its one
        # spelling (COM3), so COM3, com3 and \\.\COM3 find the same daemon (core/platforms.py).
        # `shown` names the target in the messages: on POSIX as typed (the real path of a by-id link
        # is not what the operator wrote), on Windows the port's one spelling (com3 is COM3).
        try:
            self.endpoint = platforms.serial_target(target)
        except ValueError as e:
            raise UsageError(str(e)) from None
        self.shown = self.endpoint if platforms.is_windows() else (target or "/dev/ttyUSB0")

    def open(self) -> None:
        port, self.token = _ensure_bridge("serial", self.endpoint, self.baud, shown=self.shown)
        self.target = f"tcp://127.0.0.1:{port}"
        super().open()

    def release(self) -> bool:
        """Stop the daemon holding this target (`probe release`): True if one was stopped."""
        return release_bridge("serial", self.endpoint, shown=self.shown)

    # close() is inherited from VirtualBackend: it closes ONLY the tunnel connection. The daemon is
    # persistent and retires on its own idle timeout / medium EOF; we deliberately do not kill it.


# --- persistent-daemon rendezvous ----------------------------------------------------------------

def _runtime_dir() -> str:
    """A per-user runtime dir for the rendezvous files. Overridable with ESPILON_PROBE_RUNTIME
    (tests point it at a tmp dir for isolation).

    Whoever can write a file here decides which port the client connects to, so it must be ours
    alone. Under a shared temp dir (/tmp, when XDG_RUNTIME_DIR is unset) the name carries the uid,
    and on POSIX the directory is checked whatever its base: a symlink, a directory owned by another
    user, or one group or world can enter is refused loudly, never used (an attacker who created it
    first could plant a rendezvous pointing at a bridge of their own). On Windows the default base,
    %TEMP%, is the user's own profile directory; an explicit one is checked (_check_private_windows):
    it must be owned by this user and give no other account any access beyond traversing it."""
    explicit = os.environ.get("ESPILON_PROBE_RUNTIME") or os.environ.get("XDG_RUNTIME_DIR")
    if explicit:
        path = os.path.join(explicit, "espilon-probe")
    elif os.name == "nt":
        path = os.path.join(tempfile.gettempdir(), "espilon-probe")
    else:
        path = os.path.join(tempfile.gettempdir(), f"espilon-probe-{os.getuid()}")
    os.makedirs(path, mode=0o700, exist_ok=True)
    _check_private(path)
    if explicit and os.name == "nt":
        _check_private_windows(path)
    return path


def _check_private(path: str) -> None:
    """Refuse a rendezvous dir another user could write into (POSIX; see _runtime_dir)."""
    if os.name == "nt":
        return
    st = os.lstat(path)
    why = None
    if stat.S_ISLNK(st.st_mode):
        why = "it is a symlink"
    elif not stat.S_ISDIR(st.st_mode):
        why = "it is not a directory"
    elif st.st_uid != os.getuid():
        why = f"it belongs to uid {st.st_uid}, not to you (uid {os.getuid()})"
    elif st.st_mode & 0o077:
        why = f"its mode is {stat.S_IMODE(st.st_mode):04o}: other users can enter it"
    if why:
        raise ProbeError(f"refusing the rendezvous directory {path}: {why}, so another user could "
                         "point probe at a bridge of their own; remove it, or set "
                         "ESPILON_PROBE_RUNTIME to a directory only you can write")


# The Windows security-descriptor calls of _check_private_windows (winnt.h, aclapi.h, accctrl.h).
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_ACCESS_ALLOWED_ACE_TYPE = 0
_ACCESS_DENIED_ACE_TYPE = 1
_SYSTEM_MANDATORY_LABEL_ACE_TYPE = 0x11
# What another account may hold on the rendezvous directory: traverse it, read its attributes and
# its security descriptor, wait on it. Nothing that lists it, reads or writes a file in it, or
# changes who may (an ACE that applies only to the files created in it counts the same way: our
# announce file, and the session token in it, would inherit it).
_HARMLESS_ACCESS = 0x00100000 | 0x00020000 | 0x00000080 | 0x00000008 | 0x00000020
# The accounts that may hold more: this user and the token's default owner (added at run time),
# SYSTEM, the Administrators group, and the CREATOR OWNER / OWNER RIGHTS placeholders, which
# stand for the owner of the object itself.
_TRUSTED_SIDS = frozenset({"S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4"})


def _sid_text(raw: bytes) -> str | None:
    """A binary SID (revision, sub-authority count, 6-byte big-endian authority, then that many
    32-bit little-endian sub-authorities) as S-1-...; None when `raw` does not hold one."""
    if len(raw) < 8 or raw[0] != 1:
        return None
    count = raw[1]
    if len(raw) < 8 + 4 * count:
        return None
    authority = int.from_bytes(raw[2:8], "big")
    subs = [int.from_bytes(raw[8 + 4 * i:12 + 4 * i], "little") for i in range(count)]
    return "-".join(["S", "1", str(authority)] + [str(x) for x in subs])


def _dacl_problem(acl: bytes | None, trusted: set[str]) -> str | None:
    """Why a directory's DACL lets another account at the rendezvous, or None. `acl` is the raw
    ACL (8-byte header: revision, pad, size, ACE count, pad; then the ACEs), None for a NULL
    DACL. Anything this cannot read as plain allow and deny entries is refused, not guessed."""
    if acl is None:
        return "it has no access list at all (everyone has full access)"
    if len(acl) < 8:
        return "its access list cannot be read"
    size = int.from_bytes(acl[2:4], "little")
    count = int.from_bytes(acl[4:6], "little")
    if size > len(acl):
        return "its access list cannot be read"
    off = 8
    for _ in range(count):
        if off + 8 > size:
            return "its access list cannot be read"
        kind, ace_size = acl[off], int.from_bytes(acl[off + 2:off + 4], "little")
        if ace_size < 8 or off + ace_size > size:
            return "its access list cannot be read"
        if kind == _ACCESS_ALLOWED_ACE_TYPE:
            mask = int.from_bytes(acl[off + 4:off + 8], "little")
            sid = _sid_text(acl[off + 8:off + ace_size])
            if sid is None:
                return "its access list cannot be read"
            if sid not in trusted and mask & ~_HARMLESS_ACCESS:
                return f"it gives {sid} access to it (mask 0x{mask:08x})"
        elif kind not in (_ACCESS_DENIED_ACE_TYPE, _SYSTEM_MANDATORY_LABEL_ACE_TYPE):
            return f"its access list holds an entry of a kind this check does not read ({kind})"
        off += ace_size
    return None


def _check_private_windows(path: str, advapi32=None, kernel32=None) -> None:
    """Refuse an explicit Windows rendezvous dir (ESPILON_PROBE_RUNTIME, XDG_RUNTIME_DIR) that is
    not this user's alone: owned by someone else, or whose access list lets another account list
    it, read or write a file in it. Whoever can write there points probe at a bridge of their own;
    whoever can read there reads the session token of our daemon. Fails loud when the descriptor
    cannot be read."""
    import ctypes
    if advapi32 is None:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32.GetNamedSecurityInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32,
                                                   ctypes.c_void_p, ctypes.c_void_p,
                                                   ctypes.c_void_p, ctypes.c_void_p,
                                                   ctypes.c_void_p]
        advapi32.GetNamedSecurityInfoW.restype = ctypes.c_uint32
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
    owner, dacl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    err = advapi32.GetNamedSecurityInfoW(
        path, _SE_FILE_OBJECT, _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(sd))
    if err != 0:
        raise ProbeError(f"refusing the rendezvous directory {path}: its owner and access list "
                         f"cannot be read (error {err})")
    try:
        head = ctypes.string_at(owner.value, 8) if owner.value else b""
        owner_sid = _sid_text(ctypes.string_at(owner.value, 8 + 4 * head[1])) if head else None
        acl = None
        if dacl.value:
            acl = ctypes.string_at(dacl.value, int.from_bytes(ctypes.string_at(dacl.value, 8)[2:4],
                                                              "little"))
    finally:
        kernel32.LocalFree(sd)
    me = {_windows_sid(), _windows_sid(info_class=_TOKEN_OWNER)}
    if owner_sid not in me:
        why = f"it belongs to {owner_sid or 'nobody this check can read'}, not to you"
    else:
        why = _dacl_problem(acl, set(_TRUSTED_SIDS) | me)
    if why:
        raise ProbeError(f"refusing the rendezvous directory {path}: {why}, so another user could "
                         "point probe at a bridge of their own or read its session token; use a "
                         "directory only you can open, or unset ESPILON_PROBE_RUNTIME to use "
                         "%TEMP%")


def _canonical_endpoint(medium: str, endpoint: str) -> str:
    """The one spelling of a serial device on POSIX: its real path, so /dev/serial/by-id/... and
    the /dev/ttyUSB0 it names reach the same daemon, whoever calls the launcher (the backend, `probe
    release`, a script calling release_bridge). Other media, and Windows (COM names, canonical in
    core/platforms.py), keep the endpoint as given."""
    if medium == "serial" and not platforms.is_windows():
        return os.path.realpath(endpoint)
    return endpoint


def _target_key(medium: str, endpoint: str) -> str:
    endpoint = _canonical_endpoint(medium, endpoint)
    raw = f"{medium}\0{endpoint}\0{_user_id()}".encode("utf-8", "surrogateescape")
    return hashlib.sha1(raw).hexdigest()[:16]


def _user_id() -> str:
    """Who owns the daemon, in the rendezvous key: the uid on POSIX, the SID of this process's
    token on Windows (which has no uid; a user name from the environment can be absent or set to
    anything)."""
    getuid = getattr(os, "getuid", None)
    if getuid is not None:
        return str(getuid())
    return _windows_sid()


# advapi32 / kernel32 for _windows_sid (winnt.h TOKEN_QUERY, TokenUser, TokenOwner).
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_TOKEN_OWNER = 4


def _windows_sid(advapi32=None, kernel32=None, info_class: int = _TOKEN_USER) -> str:
    """The string SID (S-1-5-21-...) of the user this process runs as. Fails loud: without it two
    users' daemons could share a key. With `info_class` _TOKEN_OWNER, the SID this token makes the
    owner of what it creates (the user, or the Administrators group for an elevated admin)."""
    import ctypes
    if advapi32 is None:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
        advapi32.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                                 ctypes.c_uint32, ctypes.c_void_p]
        advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    token = ctypes.c_void_p()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY,
                                     ctypes.byref(token)):
        raise ProbeError(f"cannot read this process's user (OpenProcessToken failed, error "
                         f"{ctypes.get_last_error()})")
    try:
        size = ctypes.c_uint32(0)
        advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(max(size.value, 64))
        if not advapi32.GetTokenInformation(token, info_class, buf, len(buf),
                                            ctypes.byref(size)):
            raise ProbeError(f"cannot read this process's user (GetTokenInformation failed, "
                             f"error {ctypes.get_last_error()})")
        psid = ctypes.c_void_p.from_buffer(buf).value      # TOKEN_USER.User.Sid / TOKEN_OWNER.Owner
        text = ctypes.c_wchar_p()
        if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(psid), ctypes.byref(text)):
            raise ProbeError(f"cannot read this process's user (ConvertSidToStringSidW failed, "
                             f"error {ctypes.get_last_error()})")
        try:
            return text.value
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)


class _FileLock:
    """An exclusive lock on an open file, held across the discover-or-spawn decision: fcntl.flock on
    POSIX, msvcrt.locking on the first byte on Windows. msvcrt's blocking mode gives up after about
    ten seconds, so it is retried up to a deadline; past it the spawn fails loud, it never goes ahead
    unlocked (two daemons on one line would steal each other's RX)."""

    _WINDOWS_DEADLINE = 60.0
    _WINDOWS_RETRY = 0.05
    # What msvcrt.locking(LK_LOCK) raises after its own ten one-second tries on a held byte.
    _CONTENDED = {errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}

    def __init__(self, fh, windows: bool | None = None):
        self._fh = fh
        self._windows = os.name == "nt" if windows is None else windows

    def __enter__(self):
        if self._windows:
            import msvcrt
            deadline = time.monotonic() + self._WINDOWS_DEADLINE
            while True:
                self._fh.seek(0)
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_LOCK, 1)
                    return self
                except OSError as e:
                    if e.errno not in self._CONTENDED:
                        raise ProbeError(f"cannot lock {self._fh.name}: {e}") from None
                    if time.monotonic() > deadline:
                        raise ProbeError(f"cannot lock {self._fh.name}: another probe holds it")
                    time.sleep(self._WINDOWS_RETRY)
        else:
            import fcntl
            fcntl.flock(self._fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self._windows:
            import msvcrt
            self._fh.seek(0)
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self._fh, fcntl.LOCK_UN)
        return False


def _idle_timeout() -> float:
    raw = os.environ.get("ESPILON_PROBE_BRIDGE_IDLE")
    if raw is None:
        return _DEFAULT_IDLE_TIMEOUT
    try:
        return float(raw)
    except ValueError:
        return _DEFAULT_IDLE_TIMEOUT


def _ensure_bridge(medium: str, endpoint: str, baud: int | None,
                   shown: str | None = None) -> tuple[int, str | None]:
    """Return (loopback port, session token) of a running daemon for (medium, endpoint), spawning
    one if needed. The token is the one its announce file holds, None for a daemon older than 1.0.0
    (which requires none); it is sent to that daemon only.

    `baud` is the operator's line rate, or None: a daemon this call spawns then starts at
    DEFAULT_BAUD, and a running one keeps its own (it is not sent in HELLO either).

    Discover-or-spawn under a per-target file lock so two concurrent first-invocations cannot spawn
    two daemons for the same target. A medium this host cannot run is refused in one line first
    (core/platforms.py), before any file is touched. `shown` is the target as the operator typed
    it, named in the errors (the daemon is keyed and started on the canonical endpoint)."""
    refusal = platforms.launcher_refusal(medium)
    if refusal is not None:
        raise ProbeError(refusal)
    shown = endpoint if shown is None else shown
    endpoint = _canonical_endpoint(medium, endpoint)
    key = _target_key(medium, endpoint)
    info_path = os.path.join(_runtime_dir(), f"{key}.json")
    lock_path = os.path.join(_runtime_dir(), f"{key}.lock")

    found = _connect_existing(info_path)
    if found is not None:
        return found

    with open(lock_path, "a+") as lockf, _FileLock(lockf):
        found = _connect_existing(info_path)             # re-check under the lock
        if found is not None:
            return found
        return _spawn_daemon(medium, endpoint, DEFAULT_BAUD if baud is None else baud, info_path,
                             shown=shown)


def _read_registration(info_path: str) -> tuple[int, int, str | None] | None:
    """(port, pid, token) of the registration at `info_path`, or None when it cannot be read.

    `token` is None when the file has no `token` key: a daemon older than 1.0.0, which requires
    none. A `token` that is present but not a non-empty ASCII string of at most wire.TOKEN_MAX
    characters makes the whole file unreadable, never a registration without a token: whatever
    wrote it is not a daemon this client knows how to talk to."""
    try:
        with open(info_path, "r", encoding="utf-8") as fh:
            info = json.load(fh)
        port, pid = int(info["port"]), int(info["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    token = info.get("token")
    if "token" in info and not wire.token_ok(token):
        return None
    return port, pid, token


def _connect_existing(info_path: str) -> tuple[int, str | None] | None:
    """If a live daemon is registered at `info_path`, return (its port, its token); else clean a
    stale file.

    Liveness trusts the registered PID. A daemon writes its rendezvous file only AFTER binding, so
    `pid alive` implies `port bound`; we then confirm reachability WITH RETRIES, because under a
    burst of concurrent connects a single probe can transiently fail (backlog pressure) even though
    the daemon is fine. We only declare a registration stale - remove it, so the caller spawns - when
    the PID is DEAD (or the file is unreadable). This is what stops a transient probe failure from
    being misread as absence and spawning a SECOND daemon (which would steal RX)."""
    registration = _read_registration(info_path)
    if registration is None:
        return None
    port, pid, token = registration
    if not _pid_alive(pid):
        try:
            os.unlink(info_path)                         # the daemon is gone: truly stale
        except OSError:
            pass
        return None
    # PID alive: the daemon exists. Confirm the port answers, RETRYING so a transient backlog blip
    # never demotes a live daemon to "absent" (that was the double-spawn bug). With the large listen
    # backlog the kernel completes the handshake for a genuinely-live daemon immediately, so several
    # retries always succeed for a real daemon under fan-out. Only if the port stays dead across all
    # retries (the PID was reused by an unrelated process after a SIGKILLed daemon left its file) do
    # we treat it as stale and let the caller respawn - self-healing without ever double-spawning a
    # live one.
    if _port_reachable(port, attempts=8):
        return port, token
    try:
        os.unlink(info_path)
    except OSError:
        pass
    return None


def _pid_alive(pid: int) -> bool:
    """Whether `pid` is a running daemon of ours. A pid we cannot signal (POSIX EPERM) or query
    (Windows access denied) belongs to another user: never our daemon, so its registration is
    stale, whatever port it names."""
    if platforms.is_windows():
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    return True


# Win32 constants for _windows_pid_alive (processthreadsapi.h, winerror.h, minwinbase.h).
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _process_prototypes():
    import ctypes
    return {"OpenProcess": ([ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32], ctypes.c_void_p),
            "GetExitCodeProcess": ([ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int),
            "CloseHandle": ([ctypes.c_void_p], ctypes.c_int)}


# The kernel32 functions _windows_pid_alive calls: (argtypes, restype). A HANDLE is pointer-sized.
_PROCESS_PROTOTYPES = _process_prototypes()


def _windows_pid_alive(pid: int, kernel32=None) -> bool:
    """Whether `pid` is a running daemon of ours, on Windows. Never os.kill: there signal 0 is
    CTRL_C_EVENT, and any other value terminates the process. OpenProcess fails with access denied
    for a process of another user (not ours: stale, as POSIX EPERM is) and with an invalid
    parameter for no such pid; an open handle is alive while its exit code reads STILL_ACTIVE, and
    one whose exit code cannot be read is not counted as ours either. A process that exited with
    code 259 reads as alive: the port check that follows sorts it out."""
    import ctypes
    if kernel32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, (args, res) in _PROCESS_PROTOTYPES.items():
            getattr(kernel32, name).argtypes = args
            getattr(kernel32, name).restype = res
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong(0)
        if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def release_bridge(medium: str, endpoint: str, timeout: float = 5.0,
                   shown: str | None = None) -> bool:
    """Stop the daemon registered for (medium, endpoint), so the device is free for another tool
    (esptool, the Arduino IDE: a COM port opens exclusively). True if one was stopped, False if
    none was running (a stale registration is cleaned).

    The registered pid is signalled only once its own command line says it is the bridge this
    registration belongs to (`_is_bridge_process`: `-m espilon_probe.bridges` with this medium,
    this endpoint and this announce file). A pid reused by an unrelated process after the daemon
    died is never signalled, whatever answers on the registered port; a command line this host
    cannot read stops nothing and says so. A daemon serving another probe command (it serves one
    at a time, so it does not answer) is left running, with its registration: stopping it would
    cut that command off, and removing the file would let the next command start a second daemon
    on the same device. On POSIX the daemon gets SIGTERM and cleans up itself; on Windows os.kill
    is TerminateProcess, so the registration is removed here. `shown` is the target as typed, for
    the errors."""
    refusal = platforms.launcher_refusal(medium)
    if refusal is not None:
        raise ProbeError(refusal)
    shown = endpoint if shown is None else shown
    endpoint = _canonical_endpoint(medium, endpoint)
    info_path = os.path.join(_runtime_dir(), f"{_target_key(medium, endpoint)}.json")
    registration = _read_registration(info_path)
    if registration is None:
        return False
    port, pid, token = registration
    if _reap(pid) or not _pid_alive(pid):               # a daemon child of ours that exited: gone
        _unlink_quietly(info_path)
        return False
    ours = _is_bridge_process(pid, medium, endpoint, info_path)
    if ours is None:
        raise ProbeError(f"cannot tell whether pid {pid} is the {medium} bridge for {shown!r}: "
                         "its command line cannot be read on this host, so nothing was stopped; "
                         "stop that process yourself if it is the bridge")
    if not ours:
        _unlink_quietly(info_path)                       # the daemon died; its pid was reused
        return False
    if _bridge_answer(port, token) == "busy":
        raise ProbeError(f"the {medium} bridge for {shown!r} (pid {pid}) is busy: another "
                         "probe command is using it (it serves one at a time); end that command, "
                         "then run `probe release` again")
    import signal
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while _reap(pid) or _pid_alive(pid):
        if time.monotonic() > deadline:
            raise ProbeError(f"the {medium} bridge for {shown!r} (pid {pid}) did not stop "
                             f"within {timeout:g}s")
        time.sleep(0.05)
    _unlink_quietly(info_path)
    return True


# How long `probe release` waits for its daemon to answer a HELLO before it calls it busy. An idle
# bridge on loopback answers at once; one serving another command does not answer until that
# command ends (it serves one connection at a time).
_RELEASE_ANSWER_TIMEOUT = 3.0


def _bridge_answer(port: int, token: str | None) -> str:
    """"answers" when 127.0.0.1:`port` replies to a HELLO (anything, a refusal or a close
    included), "busy" when it accepts the connection but says nothing within
    _RELEASE_ANSWER_TIMEOUT, "closed" when nothing listens there. It tells an idle daemon from a
    busy one; it never says whose the daemon is (that is `_is_bridge_process`)."""
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=_RELEASE_ANSWER_TIMEOUT)
    except socket.timeout:
        return "busy"                                    # its backlog is not being accepted
    except OSError:
        return "closed"
    try:
        sock.sendall(wire.encode(wire.hello(token=token)))
        sock.settimeout(_RELEASE_ANSWER_TIMEOUT)
        sock.recv(1)
        return "answers"
    except socket.timeout:
        return "busy"
    except OSError:
        return "answers"                                 # reset: it dealt with us, not busy
    finally:
        sock.close()


def _is_bridge_process(pid: int, medium: str, endpoint: str, info_path: str) -> bool | None:
    """Whether `pid` runs `python -m espilon_probe.bridges --medium <medium> --endpoint
    <endpoint> ... --announce <info_path>`, the daemon this registration names. None when its
    command line cannot be read here (never read as yes)."""
    argv = _process_argv(pid)
    if argv is None:
        return None
    return _argv_is_bridge(argv, medium, endpoint, info_path)


def _argv_is_bridge(argv: list[str], medium: str, endpoint: str, info_path: str) -> bool:
    def has(*pair: str) -> bool:
        return any(tuple(argv[i:i + len(pair)]) == pair for i in range(len(argv)))
    return (has("-m", "espilon_probe.bridges") and has("--medium", medium)
            and has("--endpoint", endpoint) and has("--announce", info_path))


def _process_argv(pid: int) -> list[str] | None:
    """The argument vector of process `pid`, or None when this host does not let us read it:
    /proc on Linux, sysctl KERN_PROCARGS2 on macOS, the process's command line on Windows."""
    try:
        if platforms.is_windows():
            return _windows_process_argv(pid)
        if os.path.exists(f"/proc/{pid}/cmdline"):
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                raw = fh.read()
            if not raw:
                return None                              # a zombie, or a kernel thread
            return [os.fsdecode(a) for a in raw.split(b"\0")[:-1]]
        if sys.platform == "darwin":
            return _parse_procargs2(_darwin_procargs2(pid))
    except (OSError, ValueError):
        return None
    return None


# sysctl(3) names for a process's arguments on macOS (sys/sysctl.h).
_CTL_KERN = 1
_KERN_PROCARGS2 = 49


def _darwin_procargs2(pid: int) -> bytes | None:
    import ctypes
    import ctypes.util
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    mib = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, int(pid))
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return None
    return buf.raw[:size.value]


def _parse_procargs2(buf: bytes | None) -> list[str] | None:
    """argv out of a KERN_PROCARGS2 buffer: a native int argc, the executable path, NUL padding,
    then argc NUL-terminated strings. None for anything that does not have that shape."""
    if not buf or len(buf) < 4:
        return None
    argc = int.from_bytes(buf[:4], sys.byteorder)
    rest = buf[4:]
    end = rest.find(b"\0")
    if argc <= 0 or end < 0:
        return None
    i = end
    while i < len(rest) and rest[i] == 0:
        i += 1
    args = rest[i:].split(b"\0")
    if len(args) <= argc:                                # the last one must end with a NUL
        return None
    return [os.fsdecode(a) for a in args[:argc]]


# NtQueryInformationProcess class and status for a process's command line (winternl.h, ntstatus.h).
_PROCESS_COMMAND_LINE_INFORMATION = 60
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004


def _windows_process_argv(pid: int, ntdll=None, kernel32=None, shell32=None) -> list[str] | None:
    """argv of `pid` on Windows: its command line (NtQueryInformationProcess,
    ProcessCommandLineInformation, Windows 8.1 and later), split by CommandLineToArgvW, which
    reads back what subprocess.list2cmdline wrote. None when the process cannot be opened or
    queried."""
    import ctypes
    from ctypes import wintypes
    if ntdll is None:
        ntdll = ctypes.WinDLL("ntdll")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        ntdll.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                                    ctypes.c_ulong, ctypes.c_void_p]
        ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        for name, (args, res) in _PROCESS_PROTOTYPES.items():
            getattr(kernel32, name).argtypes = args
            getattr(kernel32, name).restype = res
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                    ("Buffer", ctypes.c_void_p)]

    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        size = ctypes.c_ulong(4096)
        for _ in range(4):
            buf = ctypes.create_string_buffer(size.value)
            status = ntdll.NtQueryInformationProcess(ctypes.c_void_p(handle),
                                                     _PROCESS_COMMAND_LINE_INFORMATION, buf,
                                                     size, ctypes.byref(size))
            if status & 0xFFFFFFFF != _STATUS_INFO_LENGTH_MISMATCH:
                break
        if status != 0 or size.value < ctypes.sizeof(_UnicodeString):
            return None
        us = _UnicodeString.from_buffer(buf)
        if not us.Buffer:
            return None
        line = ctypes.wstring_at(us.Buffer, us.Length // 2)
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    argc = ctypes.c_int(0)
    argv = shell32.CommandLineToArgvW(line, ctypes.byref(argc))
    if not argv:
        return None
    try:
        return [argv[i] for i in range(argc.value)]
    finally:
        kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))


def _reap(pid: int) -> bool:
    """Reap `pid` if it is a child of this process (a long-lived caller that spawned the daemon
    itself), so an exited daemon is not counted alive as a zombie. Always False: it only helps
    _pid_alive see the truth."""
    if os.name != "nt":
        try:
            os.waitpid(pid, os.WNOHANG)
        except (ChildProcessError, OSError):
            pass
    return False


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _port_reachable(port: int, attempts: int = 1) -> bool:
    for i in range(attempts):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return True
        except OSError:
            if i + 1 < attempts:
                time.sleep(0.05)
    return False


def _child_env() -> dict:
    """Environment for the spawned bridge child, with THIS package's import root on `PYTHONPATH`.

    `python -m espilon_probe.bridges` only resolves if `espilon_probe` is importable in the child.
    A pip-installed package resolves from site-packages, but a SOURCE-only checkout (the running
    process found the package via a `sys.path` entry the child does not inherit) leaves the child
    with `ModuleNotFoundError: No module named 'espilon_probe'`. We derive the package's import
    root from `espilon_probe.__file__` (the parent of the package directory) and PREPEND it to the
    child's `PYTHONPATH`, so `--backend serial` works whether or not the package is installed."""
    env = dict(os.environ)
    import espilon_probe
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(espilon_probe.__file__)))
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = pkg_root + (os.pathsep + existing if existing else "")
    return env


# Win32 process creation flags (winbase.h), spelled out: subprocess defines them on Windows only.
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def _detach_flags(windows: bool | None = None) -> dict:
    """The extra Popen arguments that detach the daemon from this process on Windows, where
    start_new_session does nothing: no console (closing the operator's terminal or a Ctrl-C there
    never reaches the daemon) and its own process group. Nothing extra on POSIX."""
    if not (os.name == "nt" if windows is None else windows):
        return {}
    return {"creationflags": _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP}


def _spawn_daemon(medium: str, endpoint: str, baud: int, info_path: str,
                  shown: str | None = None) -> tuple[int, str | None]:
    """Spawn a DETACHED persistent bridge daemon and wait for it to announce its port (and the
    session token it requires), returned as `_connect_existing` reads them back.

    Detached (start_new_session=True, stdio to devnull) so it OUTLIVES this `probe` process. Invoked
    via `python -m espilon_probe.bridges`. The child is given a `PYTHONPATH` carrying this package's
    import root (`_child_env`) so a non-installed `espilon_probe` (a source-only checkout) resolves
    in the child, which would otherwise die `ModuleNotFoundError` because the subprocess does not
    inherit the parent's in-process `sys.path`."""
    cmd = [sys.executable, "-m", "espilon_probe.bridges",
           "--medium", medium, "--endpoint", endpoint,
           "--listen", "127.0.0.1:0", "--baud", str(baud),
           "--announce", info_path, "--idle-timeout", str(_idle_timeout())]
    # The child prints its actual failure reason to stderr (a missing [ftdi] extra, an
    # unimplemented medium, a bad target). Discarding it to devnull leaves the operator with only
    # "exited before announcing (code 1)", never the actionable line. Capture stderr to a temp file
    # so the reason can be surfaced on failure. On success the daemon is detached and long-lived, so
    # the path is unlinked (the inode survives on the daemon's open fd and auto-reaps when it exits).
    shown = endpoint if shown is None else shown
    devnull = open(os.devnull, "wb")
    errf = tempfile.NamedTemporaryFile(prefix="probe-bridge-", suffix=".err", delete=False)
    try:
        proc = subprocess.Popen(cmd, stdout=devnull, stderr=errf,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                                env=_child_env(), **_detach_flags())
    finally:
        devnull.close()
        errf.close()

    def _cleanup_errfile() -> None:
        # On Windows a file another process holds open cannot be unlinked: a running daemon's
        # (empty) error file stays in the temp dir, one per daemon started.
        try:
            os.unlink(errf.name)
        except OSError:
            pass

    deadline = time.monotonic() + _SPAWN_READY_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            reason = _last_stderr_line(errf.name)
            _cleanup_errfile()
            if reason:
                # The bridge's own reason first (`... is already served by ...`, a missing extra):
                # it is the line to act on; which process said it comes after, short.
                if reason.startswith(_BRIDGE_PREFIX):
                    reason = reason[len(_BRIDGE_PREFIX):]
                # The target is named once: not again here when the bridge's line names it.
                which = "" if repr(shown) in reason else f" for {shown!r}"
                raise RuntimeError(f"{reason} (the {medium} bridge{which} exited, code "
                                   f"{proc.returncode})")
            raise RuntimeError(
                f"loopback {medium} bridge for {shown!r} exited before announcing "
                f"(code {proc.returncode})")
        found = _connect_existing(info_path)
        if found is not None:
            _cleanup_errfile()
            return found
        time.sleep(0.02)
    try:
        proc.terminate()                                 # unhealthy: best-effort teardown
    except Exception:
        pass
    reason = _last_stderr_line(errf.name)
    _cleanup_errfile()
    detail = f": {reason}" if reason else ""
    raise RuntimeError(
        f"loopback {medium} bridge for {shown!r} did not announce a port in time{detail}")


# How every line probe-bridge prints to stderr starts.
_BRIDGE_PREFIX = "probe-bridge: "


def _last_stderr_line(path: str) -> str:
    """The last non-empty line the spawned daemon wrote to its captured stderr, or "" if none.

    Used to surface the child's actual failure reason (the install/deferred hint it printed) in the
    launcher's error. Best-effort and non-fatal: any read problem yields "" rather than masking the
    original spawn failure with an IO traceback."""
    try:
        with open(path, "r", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""
