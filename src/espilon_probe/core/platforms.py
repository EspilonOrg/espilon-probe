"""Which host each local facility needs, in one place: the refusal is one line, never a traceback.

Most of probe is plain sockets and runs wherever Python does: every verb over `tcp://` (a lab, a
remote `probe-bridge`), `probe demo`, pcap writing and replay, `wirecheck`. A few facilities are
bound to the host. Asking for one on a host that lacks it used to surface whatever the first
missing piece raised (`No module named 'termios'`, `module 'socket' has no attribute 'PF_CAN'`); it
is now refused up front, before anything is spawned or opened, with one line that says what is
missing and what to use instead:

  - `socketcan` is the Linux kernel's CAN stack (AF_CAN). Linux only, as backend and as medium.
  - `serial` is a POSIX tty through termios (`/dev/ttyUSB0` on Linux, `/dev/cu.*` on macOS) or,
    on Windows, a COM port through the Win32 comm API (bridges/media/winserial.py). On Windows the
    target is a serial device name (`COM3`, `com3`, `COM3:`, `\\\\.\\COM10`, a virtual port's own
    name such as com0com's `CNCA0`), checked here by `com_port_name` so the client and the bridge
    agree on one spelling (one daemon per port). On POSIX the target is resolved through its
    symlinks (`/dev/serial/by-id/...` is the same daemon as the `/dev/ttyUSB0` it names).
  - `hci` sits on bleak and `ftdi` on pyftdi, which carry their own platform support, but probe has
    run hci on Linux only and ftdi on no host but Linux: hci is refused off Linux and ftdi on
    Windows until they have been run there, rather than shipped unproven.
  - `probe uart console` drives a POSIX terminal (termios) or a Windows console (msvcrt and the
    console modes, core/console.py). A host that is neither is refused.

The local probe-bridge launcher (backends/serial.py) runs on POSIX and on Windows: the file lock,
the user id in the rendezvous key and the daemon liveness check each have a Windows form.

The decision reads `os.name` and `sys.platform` and nothing else: no probing, no import attempt
that could half-succeed. A host this table does not name is judged by the same two values, so a
BSD is POSIX (serial, the console) and is not Linux (no socketcan). Every function takes the two
values as parameters so the tests can ask what each host gets without being on it.
"""

from __future__ import annotations

import os
import re
import sys

# The local hardware backends: each one starts its probe-bridge daemon through the launcher.
LAUNCHED_BACKENDS = ("serial", "socketcan", "hci", "ftdi")

# What the operator can do instead, on any host: a lab or a bridge reached over the wire.
_REMOTE = ("use a lab or a probe-bridge on another host: probe --target "
           "tcp://BRIDGE_HOST:PORT ...")

# Bound at import: the tests replace `os` in this module with a stand-in that carries a name only.
_realpath = os.path.realpath

# A Windows serial port name: COM1 to COM999, or a com0com virtual pair end (CNCA0, CNCB0), any
# case, with or without the \\.\ device prefix (COM10 and above open only with it) and the DOS
# trailing colon (COM3:). Any other device name (PhysicalDrive0, a volume, NUL, CON, LPT1) is
# refused before CreateFileW is ever called on it.
_COM_PORT = re.compile(r"(?:\\\\\.\\)?(COM[1-9][0-9]{0,2}|CNC[AB][0-9]{1,3}):?",
                       re.IGNORECASE)


def host_name(os_name: str | None = None, platform: str | None = None) -> str:
    """A readable name for the host, for the refusal lines."""
    os_name = os.name if os_name is None else os_name
    platform = sys.platform if platform is None else platform
    if os_name == "nt":
        return "Windows"
    if platform == "darwin":
        return "macOS"
    if platform.startswith("linux"):
        return "Linux"
    return platform


def is_windows(os_name: str | None = None) -> bool:
    """Whether the host is Windows: where the serial medium is a COM port, the console msvcrt."""
    return (os.name if os_name is None else os_name) == "nt"


def com_port_name(endpoint: str) -> str | None:
    """The canonical name of a Windows COM port target (`COM3`), or None when `endpoint` is not
    one. `com3`, `COM3` and `\\\\.\\COM3` are the same port and give the same name."""
    m = _COM_PORT.fullmatch(endpoint) if isinstance(endpoint, str) else None
    return m.group(1).upper() if m else None


def com_device_path(name: str) -> str:
    """The path CreateFileW opens for a canonical COM port name: always with the \\\\.\\ prefix,
    which COM1 to COM9 accept and COM10 and above require."""
    return "\\\\.\\" + name


def _is_posix(os_name: str) -> bool:
    return os_name == "posix"


def _is_linux(os_name: str, platform: str) -> bool:
    return _is_posix(os_name) and platform.startswith("linux")


def backend_refusal(name: str, os_name: str | None = None,
                    platform: str | None = None) -> str | None:
    """Why `probe --backend <name>` cannot run on this host, as one line, or None when it can.

    None does not promise the backend works here: it says nothing on this host stops it before it
    starts (the adapter, the driver and the optional extra are still checked where they are used)."""
    os_name = os.name if os_name is None else os_name
    platform = sys.platform if platform is None else platform
    host = host_name(os_name, platform)
    if name == "socketcan" and not _is_linux(os_name, platform):
        return (f"backend 'socketcan' needs Linux (SocketCAN, the kernel's CAN stack), not "
                f"available on {host}; {_REMOTE}")
    if name == "serial" and not (_is_posix(os_name) or os_name == "nt"):
        return f"backend 'serial' needs a POSIX tty or a Windows COM port, not {host}; {_REMOTE}"
    if name == "hci" and not _is_linux(os_name, platform):
        return f"backend 'hci' has not been validated on {host} yet; {_REMOTE}"
    if name == "ftdi" and not _is_posix(os_name):
        return f"backend 'ftdi' has not been validated on {host} yet; {_REMOTE}"
    return None


def launcher_refusal(medium: str, os_name: str | None = None,
                     platform: str | None = None) -> str | None:
    """Why the local launcher (backends/serial.py `_ensure_bridge`) cannot start a probe-bridge
    for `medium` on this host, or None: the backend's own refusal, ftdi-spi read as ftdi."""
    backend = "ftdi" if medium.startswith("ftdi") else medium
    return backend_refusal(backend, os_name, platform)


def medium_refusal(name: str, os_name: str | None = None,
                   platform: str | None = None) -> str | None:
    """Why `probe-bridge --medium <name>` cannot run on this host, as one line, or None.

    Only what the host itself rules out: the hci and ftdi media sit on their optional extras
    (bleak, pyftdi), which carry their own platform support and fail with their own line."""
    os_name = os.name if os_name is None else os_name
    platform = sys.platform if platform is None else platform
    host = host_name(os_name, platform)
    if name == "socketcan" and not _is_linux(os_name, platform):
        return (f"medium 'socketcan' needs Linux (SocketCAN, the kernel's CAN stack), not "
                f"available on {host}")
    if name == "serial" and not (_is_posix(os_name) or os_name == "nt"):
        return f"medium 'serial' needs a POSIX tty or a Windows COM port, not {host}"
    return None


def console_refusal(os_name: str | None = None, platform: str | None = None) -> str | None:
    """Why `probe uart console` cannot run on this host, as one line, or None when it can."""
    os_name = os.name if os_name is None else os_name
    platform = sys.platform if platform is None else platform
    if _is_posix(os_name) or os_name == "nt":
        return None
    return (f"uart console needs a POSIX terminal or a Windows console, not "
            f"{host_name(os_name, platform)}; use 'probe uart send' for send-then-read, or "
            "'probe uart write' / 'uart read'")


# HOST:PORT with no scheme and no path separator: a name or an IPv4 address, or an IPv6 address
# between brackets (a zone id included, [fe80::1%eth0], an empty one too), a colon, a port; USER@
# before it, as ssh writes one, is a network address too. Matched on the target without the spaces
# around it. A device path has a separator (/dev/ttyUSB0, a by-path name full of colons included),
# a COM port has no colon.
_HOST_PORT = re.compile(r"([A-Za-z0-9._-]+@)?"  # group 1: USER@, as ssh writes it
                        r"(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+(?:%[A-Za-z0-9_.-]*)?\])"
                        r":[0-9]{1,5}")


def _ssh_like(target: str) -> bool:
    """An `@` and no path separator: what ssh takes (pi@raspberrypi, user@host:22), never a device
    path (which has a separator) nor a COM port (which has no `@`). Or an `@`, then a `:`, both
    before the first separator: what scp takes (user@host:/dev/ttyUSB0), never an absolute path
    (whose first separator comes first) nor a by-path name (no `@`). A file of such a name in the
    current directory is still reached as ./NAME."""
    head = re.split(r"[/\\]", target, maxsplit=1)[0]
    if head == target:
        return "@" in target
    return "@" in head and ":" in head.split("@", 1)[1]


def _scp_like(target: str) -> bool:
    """An ssh address with a path after it (user@host:/dev/ttyUSB0), see _ssh_like."""
    return _ssh_like(target) and re.search(r"[/\\]", target) is not None


def serial_target(endpoint: str | None, os_name: str | None = None) -> str:
    """The serial target the launcher keys its daemon on: on Windows the canonical COM port name
    (a ValueError for anything else, and for none: a default COM port could be the wrong device);
    elsewhere the real path of the device, `/dev/ttyUSB0` when none is given. A network target
    (`tcp://...`, `HOST:PORT` without a scheme, an ssh address `USER@HOST[:PORT]` or, as scp
    writes one, `USER@HOST:PATH`) and an empty
    or blank one are a ValueError on
    every host: resolved as a path, they named a file in the current directory and the default
    device."""
    os_name = os.name if os_name is None else os_name
    if isinstance(endpoint, str) and not endpoint.strip():
        raise ValueError("the serial target is empty: name the device (--target /dev/ttyUSB0, "
                         "--target COM3)")
    if isinstance(endpoint, str) and "://" in endpoint:
        raise ValueError(f"'{endpoint}' is a network address, not a serial device: drop "
                         "--backend serial (a tcp:// target needs no backend)")
    network = _HOST_PORT.fullmatch(endpoint.strip()) if isinstance(endpoint, str) else None
    if (network and network.group(1)) or (isinstance(endpoint, str) and _ssh_like(endpoint)):
        form = "USER@HOST:PORT" if network else \
            "USER@HOST:PATH" if _scp_like(endpoint) else "USER@HOST"
        raise ValueError(f"'{endpoint}' looks like an ssh address ({form}), not a serial "
                         f"device: probe reaches a bridge as --target tcp://HOST:PORT, with no "
                         f"user (a file of that name here: --target ./{endpoint})")
    if network:
        bare = endpoint.strip()
        raise ValueError(f"'{endpoint}' looks like a network address (HOST:PORT), not a serial "
                         f"device: drop --backend serial and write it --target tcp://{bare} "
                         f"(a file of that name here: --target ./{endpoint})")
    if os_name != "nt":
        return _realpath(endpoint or "/dev/ttyUSB0")
    if not endpoint:
        raise ValueError("on Windows the serial backend needs --target COMn (the port Device "
                         "Manager lists for the adapter)")
    name = com_port_name(endpoint)
    if name is None:
        raise ValueError(f"on Windows a serial target is a port name (COM3, \\\\.\\COM10), "
                         f"not '{endpoint}'")
    return name
