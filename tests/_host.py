"""What the host running the suite provides, as skip markers that name the missing facility.

The suite runs on Linux, macOS and Windows (the CI matrix). A test that needs something one host
lacks by nature is skipped there with the facility in the reason, never as a blanket skip of its
file: everything else in the file still runs. What the client does on such a host is tested on its
own (tests/test_platforms.py: the one-line refusal), so a skip here never hides a broken refusal.
"""

from __future__ import annotations

import os
import socket
import sys

import pytest


def _importable(name: str) -> bool:
    try:
        __import__(name)
    except ImportError:
        return False
    return True


HAS_PTY = _importable("pty") and _importable("termios") and hasattr(os, "openpty")
POSIX = os.name == "posix"
HAS_SOCKETCAN = all(hasattr(socket, a) for a in ("AF_CAN", "PF_CAN", "CAN_RAW"))

needs_pty = pytest.mark.skipif(
    not HAS_PTY, reason="needs a POSIX pty (pty, termios, os.openpty), absent on this host")

needs_windows = pytest.mark.skipif(
    os.name != "nt", reason="calls the real Win32 API (kernel32, msvcrt): Windows only")

needs_posix_signals = pytest.mark.skipif(
    not POSIX, reason="needs POSIX signal delivery to a child (SIGTERM/SIGINT run its handlers; "
                      "on Windows they terminate the process)")

needs_select_on_pipes = pytest.mark.skipif(
    not POSIX, reason="needs select() on a pipe or a tty: Windows select() takes sockets only")

needs_socketcan = pytest.mark.skipif(
    not HAS_SOCKETCAN, reason="needs SocketCAN (socket.AF_CAN), Linux only")

needs_posix_uid = pytest.mark.skipif(
    not hasattr(os, "getuid"),
    reason="needs a POSIX uid: the device lock is POSIX only (Windows opens a COM port exclusively)")
needs_proc_net_tcp = pytest.mark.skipif(
    not os.path.exists("/proc/net/tcp"),
    reason="needs /proc/net/tcp to read the address another process listens on (Linux)")


def minimal_env() -> dict:
    """An environment with nothing of this checkout in it (no PYTHONPATH), for a peer that must not
    import this package: PATH, and on Windows SYSTEMROOT, without which a child cannot create a
    socket (WinError 10106)."""
    env = {"PATH": os.environ.get("PATH", "")}
    for name in ("SYSTEMROOT", "SystemRoot"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def _hci_refusal():
    from espilon_probe.core import platforms
    return platforms.backend_refusal("hci")


needs_hci_host = pytest.mark.skipif(
    _hci_refusal() is not None,
    reason="the hci backend is refused on this host (not validated there yet, core/platforms.py)")


def tty_attrs_as_set(attrs: list) -> list:
    """`termios.tcgetattr(fd)` as a program sets it: without PENDIN in c_lflag on a host whose
    kernel sets that bit on its own. macOS (a BSD tty) raises it when a terminal goes from raw
    back to canonical, there may be raw input to reprocess, and clears it at the next read: a
    restore that wrote the saved settings back exactly reads back with it (lflag 1483 saved,
    536872395 = 1483 | PENDIN after, the 1.0.0 ci-macos run). Linux never sets it, so there the
    settings are compared whole. Every other bit is compared on every host."""
    attrs = list(attrs)
    if HAS_PTY and not sys.platform.startswith("linux"):
        import termios
        attrs[3] &= ~getattr(termios, "PENDIN", 0)
    return attrs
