"""The Windows COM-port serial medium (bridges/media/winserial.py), on any host and on Windows.

Most of this runs everywhere: the medium takes its kernel32 as a parameter, and `FakePort` below
is a kernel32 that behaves as one COM port with a device on the far side (it records the line
settings, queues the device's output, takes what is written, answers ReadFile within the read
timeout). The struct layouts are checked against winbase.h byte for byte, the line is set to the
rate asked 8N1 with no flow control, a rate the port refuses is an error and never reported as the
line's rate, device output that arrives between two connections survives to the next one, and the
whole medium serves the probe wire exactly as the POSIX one does.

The tests marked `needs_windows` call the real Win32 API, on the Windows CI jobs: a COM port that
does not exist is one clear line, from the medium and from `probe --backend serial` through the
real launcher and a real daemon.
"""

import ctypes
import errno
import os
import subprocess
import sys
import threading
import time
import types

import pytest

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.bridges.media import winserial
from espilon_probe.bridges.media.winserial import COMMTIMEOUTS, DCB, ComPortMedium
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import platforms

from _host import needs_windows

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


class FakePort:
    """kernel32, as far as ComPortMedium calls it, for one COM port and the device behind it."""

    def __init__(self, exists=True, open_error=2, refuse=(), echo=False, short_writes=False,
                 rounds=None):
        self.exists, self.open_error, self.refuse = exists, open_error, set(refuse)
        self.rounds = dict(rounds or {})  # asked rate -> the rate the driver runs and reports
        self.echo, self.short_writes = echo, short_writes
        self.last_error = 0
        self.dcb = DCB()
        self.dcb.DCBlength = ctypes.sizeof(DCB)
        self.dcb.BaudRate = 9600
        self.dcb.ByteSize, self.dcb.Parity, self.dcb.StopBits = 7, 2, 2     # not 8N1 on purpose
        self.dcb.fOutxCtsFlow = self.dcb.fOutX = self.dcb.fInX = 1          # flow control on
        self.timeouts = None
        self.opened = None
        self.rx = bytearray()            # device -> host, not read yet
        self.tx = bytearray()            # host -> device
        self.escapes, self.purged, self.closed = [], [], []
        self.gone = False
        self.use_after_close = False
        self.handles = 0
        self.cond = threading.Condition()

    def device_sends(self, data: bytes) -> None:
        with self.cond:
            self.rx += data
            self.cond.notify_all()

    # --- the kernel32 surface ---
    def CreateFileW(self, path, access, share, sa, disposition, flags, template):
        self.opened = (path, access, share, disposition, flags)
        if not self.exists:
            self.last_error = self.open_error
            return winserial._INVALID_HANDLE
        self.handles += 1
        return 0x1234 + self.handles - 1                 # a fresh handle per open

    def SetupComm(self, h, inq, outq):
        return 1

    def GetCommState(self, h, ref):
        ctypes.memmove(ctypes.addressof(ref._obj), ctypes.addressof(self.dcb), ctypes.sizeof(DCB))
        return 1

    def SetCommState(self, h, ref):
        if ref._obj.XonChar == ref._obj.XoffChar:       # what the real SetCommState does
            self.last_error = 87
            return 0
        if ref._obj.BaudRate in self.refuse:
            self.last_error = 87
            return 0
        ctypes.memmove(ctypes.addressof(self.dcb), ctypes.addressof(ref._obj), ctypes.sizeof(DCB))
        self.dcb.BaudRate = self.rounds.get(self.dcb.BaudRate, self.dcb.BaudRate)
        return 1

    def SetCommTimeouts(self, h, ref):
        t = ref._obj
        self.timeouts = (t.ReadIntervalTimeout, t.ReadTotalTimeoutMultiplier,
                         t.ReadTotalTimeoutConstant, t.WriteTotalTimeoutMultiplier,
                         t.WriteTotalTimeoutConstant)
        return 1

    def ReadFile(self, h, buf, n, ref, overlapped):
        if h in self.closed:
            self.use_after_close = True
            return 0
        with self.cond:
            if not self.rx and not self.gone:
                self.cond.wait(winserial.READ_WAIT_MS / 1000)
            if h in self.closed:                    # closed while this read was in progress
                self.use_after_close = True
                return 0
            if self.gone:
                self.last_error = 1167
                return 0
            data = bytes(self.rx[:n])
            del self.rx[:len(data)]
        ctypes.memmove(buf, data, len(data))
        ref._obj.value = len(data)
        return 1

    def WriteFile(self, h, data, n, ref, overlapped):
        take = max(1, n // 2) if self.short_writes else n
        self.tx += data[:take]
        if self.echo:
            self.device_sends(data[:take])
        ref._obj.value = take
        return 1

    def EscapeCommFunction(self, h, fn):
        self.escapes.append(fn)
        return 1

    def PurgeComm(self, h, flags):
        self.purged.append(flags)
        with self.cond:
            self.cond.notify_all()
        return 1

    def CloseHandle(self, h):
        self.closed.append(h)
        with self.cond:
            self.cond.notify_all()
        return 1


@pytest.fixture
def port(monkeypatch):
    fake = FakePort()
    monkeypatch.setattr(winserial, "_last_error", lambda: fake.last_error)
    return fake


def _opened(fake, **kw):
    m = ComPortMedium("COM3", kernel32=fake, **kw)
    m.open()
    return m


def _wait(pred, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


# --- the structures and the names -----------------------------------------------------------------

def test_the_structures_have_the_winbase_layout():
    assert ctypes.sizeof(DCB) == 28
    assert ctypes.sizeof(COMMTIMEOUTS) == 20
    assert DCB.wReserved.offset == 12 and DCB.ByteSize.offset == 18 and DCB.wReserved1.offset == 26
    d = DCB()
    d.fDtrControl = 1
    d.fRtsControl = 1
    d.fBinary = 1
    flags = int.from_bytes(bytes(d)[8:12], "little")
    assert flags == (1 << 0) | (1 << 4) | (1 << 12)       # fBinary, fDtrControl, fRtsControl


@pytest.mark.parametrize("field, width, shift", [
    ("fBinary", 1, 0), ("fParity", 1, 1), ("fOutxCtsFlow", 1, 2), ("fOutxDsrFlow", 1, 3),
    ("fDtrControl", 2, 4), ("fDsrSensitivity", 1, 6), ("fTXContinueOnXoff", 1, 7), ("fOutX", 1, 8),
    ("fInX", 1, 9), ("fErrorChar", 1, 10), ("fNull", 1, 11), ("fRtsControl", 2, 12),
    ("fAbortOnError", 1, 14), ("fDummy2", 17, 15)])
def test_each_dcb_flag_sits_where_winbase_puts_it(field, width, shift):
    """Each bit field at its winbase.h position and width: a field one bit too narrow moves every
    later flag (RTS_CONTROL_TOGGLE is 3, two bits)."""
    d = DCB()
    setattr(d, field, (1 << width) - 1)
    assert int.from_bytes(bytes(d)[8:12], "little") == ((1 << width) - 1) << shift


@pytest.mark.parametrize("given, name, path", [
    ("COM3", "COM3", "\\\\.\\COM3"), ("com3", "COM3", "\\\\.\\COM3"),
    ("\\\\.\\COM10", "COM10", "\\\\.\\COM10"), ("\\\\.\\com256", "COM256", "\\\\.\\COM256"),
    ("COM3:", "COM3", "\\\\.\\COM3"), ("cnca0", "CNCA0", "\\\\.\\CNCA0"),     # DOS colon, com0com
    ("CNCB12", "CNCB12", "\\\\.\\CNCB12"), ("COM999", "COM999", "\\\\.\\COM999"),
])
def test_com_port_names(given, name, path):
    assert platforms.com_port_name(given) == name
    assert platforms.com_device_path(name) == path


@pytest.mark.parametrize("given", ["COM3 ", " COM3", "/dev/ttyUSB0", "COM3::", "3COM", "a b",
                                   "\\\\?\\COM3", "..\\COM3", "C" * 33, "", None,
                                   # device names CreateFileW opens, that are not a serial port:
                                   "PhysicalDrive0", "\\\\.\\PhysicalDrive0", "NUL", "CON",
                                   "LPT1", "COM0", "COM1234", "CNCC0", "CNCA", "Harddisk0"])
def test_anything_else_is_not_a_com_port(given):
    assert platforms.com_port_name(given) is None


def test_the_medium_refuses_a_target_that_is_not_a_com_port(port):
    with pytest.raises(RuntimeError, match="not a COM port"):
        ComPortMedium("/dev/ttyUSB0", kernel32=port)


# --- open and the line ----------------------------------------------------------------------------

def test_open_sets_the_rate_8n1_without_flow_control(port):
    m = _opened(port, baud=115200)
    try:
        path, access, share, disposition, flags = port.opened
        assert path == "\\\\.\\COM3" and share == 0 and disposition == 3 and flags == 0
        assert access == 0x80000000 | 0x40000000
        d = port.dcb
        assert (d.BaudRate, d.ByteSize, d.Parity, d.StopBits) == (115200, 8, 0, 0)
        assert (d.fOutxCtsFlow, d.fOutxDsrFlow, d.fOutX, d.fInX) == (0, 0, 0, 0)
        assert d.fBinary == 1 and d.fParity == 0 and d.fNull == 0 and d.fAbortOnError == 0
        assert d.fDtrControl == 1 and d.fRtsControl == 1          # DTR and RTS asserted
        # The whole flag word, so a field of the wrong width cannot pass: fBinary (bit 0),
        # fDtrControl = 1 (bits 4-5), fRtsControl = 1 (bits 12-13), every other flag clear.
        assert int.from_bytes(bytes(d)[8:12], "little") == 0x1011
        assert (d.XonChar, d.XoffChar) == (b"\x11", b"\x13")    # distinct, or SetCommState fails
        assert port.timeouts == (0xFFFFFFFF, 0xFFFFFFFF, winserial.READ_WAIT_MS, 0, 0)
    finally:
        m.close()


@pytest.mark.parametrize("error, words", [(2, "no such port"), (5, "in use by another program")])
def test_a_port_that_does_not_open_is_one_line(port, error, words):
    port.exists, port.open_error = False, error
    with pytest.raises(RuntimeError) as ei:
        ComPortMedium("com9", kernel32=port).open()
    assert str(ei.value) == (f"cannot open serial endpoint 'COM9': "
                             f"{winserial._ERRORS[error]} (error {error})")
    assert words in str(ei.value)


def test_a_rate_the_port_refuses_at_open_is_an_error_and_the_handle_is_closed(port):
    port.refuse = {921600}
    with pytest.raises(RuntimeError, match="COM3 refuses 921600 baud 8N1"):
        ComPortMedium("COM3", baud=921600, kernel32=port).open()
    assert port.closed == [0x1234]


def test_a_hello_rate_is_applied_and_a_refused_one_is_an_error_not_a_lie(port):
    m = _opened(port, baud=115200)
    try:
        m.apply_config({"baud": 9600})
        assert port.dcb.BaudRate == 9600 and m.caps()["meta"]["baud"] == 9600
        port.refuse = {250000}
        with pytest.raises(RuntimeError, match="refuses 250000"):
            m.apply_config({"baud": 250000})
        assert port.dcb.BaudRate == 9600 and m.caps()["meta"]["baud"] == 9600
        m.apply_config({})                                  # none asked: the operator's rate
        assert port.dcb.BaudRate == 115200 and m.caps()["meta"]["baud"] == 115200
    finally:
        m.close()


def test_reset_on_open_pulses_rts_with_dtr_off(port):
    m = _opened(port, reset_on_open=True)
    try:
        assert port.escapes == [winserial._CLRDTR, winserial._SETRTS, winserial._CLRRTS]
    finally:
        m.close()


# --- I/O ------------------------------------------------------------------------------------------

def test_device_output_is_buffered_with_no_client_and_written_bytes_reach_the_device(port):
    port.short_writes = True                              # the driver takes half each time
    m = _opened(port)
    try:
        port.device_sends(b"boot\r\n")
        assert _wait(lambda: m.peek() == b"boot\r\n")
        m.write(b"help\r\n")
        assert bytes(port.tx) == b"help\r\n"
        assert m.drain() == b"boot\r\n" and m.drain() == b""
    finally:
        m.close()


def test_the_caps_are_the_posix_mediums(port):
    m = ComPortMedium("\\\\.\\com4", baud=57600, kernel32=port)
    caps = m.caps()
    assert caps == {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"],
                    "shape": "stream", "meta": {"port": "COM4", "baud": 57600, "rx_dropped": 0,
                                                "rx_buf_max": winserial.SerialMedium(
                                                    "x").caps()["meta"]["rx_buf_max"]}}
    assert m.scan() == [{"port": "COM4", "baud": 57600}]


def test_a_port_that_goes_away_ends_the_medium(port):
    m = _opened(port)
    try:
        assert m.alive()
        with port.cond:
            port.gone = True
            port.cond.notify_all()
        assert _wait(lambda: not m.alive())
    finally:
        m.close()


def test_close_aborts_the_read_and_closes_the_handle(port):
    m = _opened(port)
    m.close()
    assert port.purged and port.purged[0] & winserial._PURGE_RXABORT
    assert port.closed == [0x1234] and not m.alive()
    with pytest.raises(RuntimeError, match="not open"):
        m.write(b"x")


def test_the_medium_serves_the_wire_like_the_posix_one(port):
    """write, then read in a later connection: the device's answer emitted between the two
    connections survives, as on /dev/ttyUSB0."""
    port.echo = True
    m = _opened(port)
    server = BridgeServer(m, host="127.0.0.1", port=0)
    p = server.bind()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    target = f"tcp://127.0.0.1:{p}"
    try:
        port.device_sends(b"BOOT\r\n")
        assert _wait(lambda: m.peek() == b"BOOT\r\n")
        with VirtualBackend(target) as b:
            caps = b.capabilities()
            assert (caps.protocol, caps.shape, caps.meta["port"]) == ("uart", "stream", "COM3")
            assert b.stream_read(1.0) == b"BOOT\r\n"
        with VirtualBackend(target) as b:
            assert b.stream_write(b"ping\r\n") == 6
        assert _wait(lambda: bytes(port.tx) == b"ping\r\n")    # the bridge wrote it to the port
        port.device_sends(b"pong\r\n")                          # then the device answers
        time.sleep(0.1)
        with VirtualBackend(target) as b:
            assert b.stream_read(1.0) == b"ping\r\npong\r\n"
        with VirtualBackend(target, baud=9600) as b:          # HELLO.config carries the rate
            b.capabilities()
        assert port.dcb.BaudRate == 9600
    finally:
        server.close()
        m.close()


# --- selection ------------------------------------------------------------------------------------

def test_probe_bridge_picks_the_com_medium_on_windows(monkeypatch):
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    m = bridge_cli._make_medium("serial", "com7", 9600)
    assert isinstance(m, ComPortMedium) and m.endpoint == "COM7" and m.baud == 9600
    with pytest.raises(SystemExit, match="probe-bridge: not a COM port: '/dev/ttyUSB0'"):
        bridge_cli._make_medium("serial", "/dev/ttyUSB0", 9600)


def test_probe_bridge_keeps_the_tty_medium_elsewhere(monkeypatch):
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="posix"))
    m = bridge_cli._make_medium("serial", "/dev/ttyUSB0", 9600)
    assert type(m).__name__ == "SerialMedium"


@pytest.mark.parametrize("given", ["COM3", "com3", "\\\\.\\COM3"])
def test_the_serial_backend_keys_one_daemon_per_port(monkeypatch, given):
    from espilon_probe.backends.serial import SerialBackend
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    assert SerialBackend(given).endpoint == "COM3"


@pytest.mark.parametrize("given, words", [(None, "needs --target COMn"),
                                          ("/dev/ttyUSB0", "a serial target is a port name")])
def test_the_serial_backend_on_windows_needs_a_com_port(monkeypatch, given, words):
    from espilon_probe.backends.serial import SerialBackend
    from espilon_probe.core.errors import UsageError
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    with pytest.raises(UsageError, match=words):
        SerialBackend(given)


# --- the launcher's Windows forms, against fakes ---------------------------------------------------

class _FakeProcesses:
    """OpenProcess / GetExitCodeProcess / CloseHandle for a table pid -> exit code (or None: the
    pid exists but is not ours, OpenProcess is denied)."""

    def __init__(self, table, exit_code_fails=False):
        self.table, self.exit_code_fails, self.closed, self.error = table, exit_code_fails, [], 0

    class _Fn:
        def __init__(self, fn):
            self.fn = fn

        def __call__(self, *a):
            return self.fn(*a)

    def __getattr__(self, name):
        return self._Fn(getattr(self, "_" + name))

    def _OpenProcess(self, access, inherit, pid):
        assert access == 0x1000                       # PROCESS_QUERY_LIMITED_INFORMATION only
        if pid not in self.table:
            self.error = 87
            return None
        if self.table[pid] is None:
            self.error = 5
            return None
        return 1000 + pid

    def _GetExitCodeProcess(self, handle, ref):
        if self.exit_code_fails:
            return 0
        ref._obj.value = self.table[handle.value - 1000]
        return 1

    def _CloseHandle(self, handle):
        self.closed.append(handle.value)
        return 1


@pytest.mark.parametrize("pid, alive", [(10, True), (11, False), (12, False), (13, False)])
def test_windows_pid_liveness_reads_the_exit_code(monkeypatch, pid, alive):
    from espilon_probe.backends import serial as launcher
    k = _FakeProcesses({10: 259, 11: 0, 12: None})
    monkeypatch.setattr(ctypes, "get_last_error", lambda: k.error, raising=False)
    assert launcher._windows_pid_alive(pid, kernel32=k) is alive
    if pid in (10, 11):
        assert k.closed == [1000 + pid]                # the handle is always closed


def test_windows_a_pid_it_cannot_read_is_not_our_daemon(monkeypatch):
    """Another user's process (OpenProcess denied, pid 12 above) or one whose exit code cannot be
    read is never taken for our daemon: its registration is stale, whatever port it names."""
    from espilon_probe.backends import serial as launcher
    k = _FakeProcesses({10: 0}, exit_code_fails=True)
    assert launcher._windows_pid_alive(10, kernel32=k) is False


def test_windows_pid_liveness_is_what_pid_alive_uses_there(monkeypatch):
    from espilon_probe.backends import serial as launcher
    seen = []
    monkeypatch.setattr(launcher, "_windows_pid_alive", lambda pid: seen.append(pid) or True)
    monkeypatch.setattr(launcher.os, "kill", lambda *a: pytest.fail("os.kill used on Windows"))
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    assert launcher._pid_alive(42) is True
    assert seen == [42]


def test_windows_lock_uses_msvcrt_and_retries_until_it_holds(monkeypatch, tmp_path):
    from espilon_probe.backends import serial as launcher
    calls = []

    def locking(fd, mode, n):
        calls.append((mode, n))
        if mode == 1 and sum(1 for m, _ in calls if m == 1) < 3:
            raise OSError(errno.EDEADLK, "Resource deadlock avoided")   # LK_LOCK's ten tries
    fake = types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    with open(tmp_path / "x.lock", "a+") as fh:
        with launcher._FileLock(fh, windows=True):
            assert calls == [(1, 1), (1, 1), (1, 1)]
    assert calls[-1] == (0, 1)                        # unlocked on the way out


def test_windows_lock_gives_up_loud_past_its_deadline(monkeypatch, tmp_path):
    from espilon_probe.backends import serial as launcher
    from espilon_probe.core.errors import ProbeError

    def locking(fd, mode, n):
        raise OSError(errno.EDEADLK, "Resource deadlock avoided")
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0,
                                                                    locking=locking))
    monkeypatch.setattr(launcher._FileLock, "_WINDOWS_DEADLINE", 0.05)
    with open(tmp_path / "x.lock", "a+") as fh:
        with pytest.raises(ProbeError, match="cannot lock"):
            with launcher._FileLock(fh, windows=True):
                pytest.fail("went ahead without the lock")


def test_windows_lock_does_not_spin_and_reports_what_is_not_contention(monkeypatch, tmp_path):
    """Only a held lock is retried, with a pause; any other failure (EACCES here) is reported at
    once. It used to be retried flat out until the deadline (about 450 000 calls a second)."""
    from espilon_probe.backends import serial as launcher
    from espilon_probe.core.errors import ProbeError
    calls = []

    def denied(fd, mode, n):
        calls.append(mode)
        raise OSError(errno.EACCES, "Permission denied")
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0,
                                                                    locking=denied))
    with open(tmp_path / "x.lock", "a+") as fh:
        with pytest.raises(ProbeError, match="Permission denied"):
            with launcher._FileLock(fh, windows=True):
                pytest.fail("went ahead without the lock")
    assert calls == [1]

    calls.clear()

    def held(fd, mode, n):
        calls.append(mode)
        raise OSError(errno.EDEADLK, "Resource deadlock avoided")
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0,
                                                                    locking=held))
    monkeypatch.setattr(launcher._FileLock, "_WINDOWS_DEADLINE", 0.3)
    with open(tmp_path / "y.lock", "a+") as fh:
        with pytest.raises(ProbeError, match="another probe holds it"):
            with launcher._FileLock(fh, windows=True):
                pass
    assert len(calls) <= 10                           # 0.3 s at 50 ms a try, not a spin


def test_the_daemon_is_detached_on_windows_only():
    from espilon_probe.backends import serial as launcher
    assert launcher._detach_flags(windows=False) == {}
    assert launcher._detach_flags(windows=True) == {"creationflags": 0x8 | 0x200}


def test_the_rendezvous_key_has_a_user_without_a_uid(monkeypatch):
    """Without a uid the key carries the SID of the process token, never a user name from the
    environment (which can be absent, or set to anyone's)."""
    from espilon_probe.backends import serial as launcher
    monkeypatch.delattr(launcher.os, "getuid", raising=False)
    monkeypatch.setattr(launcher, "_windows_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.delenv("USERNAME", raising=False)
    assert launcher._user_id() == "S-1-5-21-1-2-3-1001"
    assert launcher._target_key("serial", "COM3") != launcher._target_key("serial", "COM4")


# --- the real Win32 API ---------------------------------------------------------------------------

@needs_windows
def test_real_a_com_port_that_does_not_exist_is_one_line():
    with pytest.raises(RuntimeError) as ei:
        ComPortMedium("COM250").open()
    assert str(ei.value).startswith("cannot open serial endpoint 'COM250': no such port")


@needs_windows
def test_real_probe_through_the_launcher_and_a_daemon(tmp_path):
    """The real client path on Windows: the launcher locks, spawns a detached daemon, the daemon's
    COM medium fails to open, and its reason reaches the operator in one line."""
    env = {**os.environ, "PYTHONPATH": SRC, "ESPILON_PROBE_RUNTIME": str(tmp_path),
           "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    r = subprocess.run([sys.executable, "-m", "espilon_probe.cli", "--backend", "serial",
                        "--target", "com250", "info"], capture_output=True, text=True, env=env,
                       timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 1, r.stderr
    lines = r.stderr.strip().splitlines()
    assert len(lines) == 1 and "Traceback" not in r.stderr, r.stderr
    assert lines[0].startswith("probe: cannot connect: cannot open serial endpoint 'COM250': "
                               "no such port"), lines
    assert lines[0].endswith("(the serial bridge exited, code 1)"), lines    # COM250 named once
    assert lines[0].count("COM250") == 1, lines


@needs_windows
def test_real_the_rendezvous_user_is_the_token_sid(monkeypatch):
    from espilon_probe.backends import serial as launcher
    monkeypatch.delenv("USERNAME", raising=False)
    sid = launcher._windows_sid()
    assert sid.startswith("S-1-5-") and launcher._user_id() == sid


@needs_windows
def test_real_pid_liveness_never_signals():
    from espilon_probe.backends.serial import _pid_alive
    assert _pid_alive(os.getpid())
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    assert not _pid_alive(child.pid)


@needs_windows
def test_real_the_lock_excludes_a_second_holder(tmp_path):
    from espilon_probe.backends.serial import _FileLock
    path = tmp_path / "x.lock"
    probe = ("import msvcrt, sys\nf = open(sys.argv[1], 'a+')\nf.seek(0)\n"
             "try:\n    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)\nexcept OSError:\n"
             "    sys.exit(3)\nsys.exit(0)\n")
    with open(path, "a+") as fh, _FileLock(fh):
        held = subprocess.run([sys.executable, "-c", probe, str(path)], timeout=30)
    free = subprocess.run([sys.executable, "-c", probe, str(path)], timeout=30)
    assert (held.returncode, free.returncode) == (3, 0)


@pytest.mark.parametrize("baud", [2**32 + 9600, 2**32, 2**70])
def test_a_rate_a_dword_cannot_hold_is_refused_not_truncated(port, baud):
    """DCB.BaudRate is a DWORD: 2**32 + 9600 used to land as 9600 on the line while the caps said
    4294976896 (any wire client can send that HELLO)."""
    m = _opened(port, baud=115200)
    try:
        with pytest.raises(RuntimeError, match="not a rate a COM port takes"):
            m.apply_config({"baud": baud})
        assert port.dcb.BaudRate == 115200 and m.caps()["meta"]["baud"] == 115200
    finally:
        m.close()


def test_the_reader_is_joined_before_the_handle_is_closed(port):
    """A ReadFile on a closed handle could reach a reused one: close joins the reader first."""
    for _ in range(20):
        m = _opened(port)
        time.sleep(0.01)
        m.close()
    assert not port.use_after_close


def test_the_kernel32_prototypes_are_pointer_sized():
    """A HANDLE left to ctypes' default int is cut to 32 bits on 64-bit Windows: CreateFileW must
    return a c_void_p and every function take its handle as one (checked off Windows too)."""
    protos = winserial.PROTOTYPES
    assert protos["CreateFileW"][1] is ctypes.c_void_p
    assert protos["CreateFileW"][0][0] is ctypes.c_wchar_p
    for name, (args, res) in protos.items():
        if name != "CreateFileW":
            assert args[0] is ctypes.c_void_p and res is ctypes.c_int, name


def test_the_launcher_pid_prototypes_are_pointer_sized():
    from espilon_probe.backends import serial as launcher
    protos = launcher._PROCESS_PROTOTYPES
    assert protos["OpenProcess"][1] is ctypes.c_void_p
    assert protos["GetExitCodeProcess"][0][0] is ctypes.c_void_p
    assert protos["CloseHandle"][0][0] is ctypes.c_void_p



# --- the rate read back, as on POSIX: within 3 % accepted and shown, beyond refused ------------------

def test_a_rate_the_driver_rounds_within_3_percent_is_accepted_and_shown():
    port = FakePort(rounds={74880: 76800})
    m = _opened(port, baud=115200)
    try:
        m.apply_config({"baud": 74880})
        meta = m.caps()["meta"]
        assert meta["baud"] == 74880 and meta["line_baud"] == 76800
    finally:
        m.close()


def test_a_rate_the_driver_rounds_beyond_3_percent_is_refused():
    port = FakePort(rounds={74880: 115200})
    m = _opened(port, baud=115200)
    try:
        with pytest.raises(RuntimeError, match="refuses 74880 baud: the line runs at 115200 baud"):
            m.apply_config({"baud": 74880})
        assert m.caps()["meta"]["baud"] == 115200 and "line_baud" not in m.caps()["meta"]
    finally:
        m.close()


def test_a_refused_rate_puts_the_previous_line_settings_back():
    """The driver ran 74880 as 72000: refused, and the port is back on 115200 8N1, the settings the
    caps report. Before the fix the DCB was left at 72000."""
    port = FakePort(rounds={74880: 72000})
    m = _opened(port, baud=115200)
    try:
        with pytest.raises(RuntimeError, match="refuses 74880 baud: the line runs at 72000 baud"):
            m.apply_config({"baud": 74880})
        assert port.dcb.BaudRate == 115200 and m.caps()["meta"]["baud"] == 115200
        assert (port.dcb.ByteSize, port.dcb.Parity, port.dcb.StopBits) == (8, 0, 0)
    finally:
        m.close()


def test_a_port_that_cannot_be_put_back_has_no_rate_until_a_client_sets_one(port):
    port.rounds = {74880: 72000}
    m = _opened(port, baud=115200)
    try:
        port.refuse = {115200}
        with pytest.raises(RuntimeError, match=r"could not be put back \(the port refused "
                                               r"the setting \(error 87\)\): the line's rate "
                                               "is unknown"):
            m.apply_config({"baud": 74880})
        assert m.caps()["meta"]["baud"] is None
        port.refuse = set()
        m.apply_config({})
        assert port.dcb.BaudRate == 115200 and m.caps()["meta"]["baud"] == 115200
    finally:
        m.close()


def test_a_restore_the_port_reads_back_differently_makes_the_rate_unknown(port):
    m = _opened(port, baud=115200)
    try:
        port.rounds = {74880: 72000, 115200: 110000}
        with pytest.raises(RuntimeError, match="the line reads back another rate"):
            m.apply_config({"baud": 74880})
        assert m.caps()["meta"]["baud"] is None
    finally:
        m.close()
