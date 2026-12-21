"""serial medium on Windows: a real UART over a COM port (COM3, \\\\.\\COM10), stdlib only.

The Windows twin of `SerialMedium` (bridges/media/serial.py): the same stream shape, the same
capabilities, the same continuous RX buffer that keeps device output arriving between two per-verb
connections, the same drop-oldest cap. Only the port I/O differs, and it is the Win32 comm API
through ctypes, so no third-party dependency (no pyserial):

  - `CreateFileW("\\\\.\\COMn")`, exclusive, synchronous (no overlapped I/O);
  - `GetCommState` / `SetCommState` for the line: the rate asked, 8 data bits, no parity, one stop
    bit, no flow control, DTR and RTS asserted, binary mode. That is what `tty.setraw` plus the
    rate gives the POSIX medium, and what a USB-UART or a plain 16550 COM1 both accept;
  - `SetCommTimeouts` with the documented "return what is there, else wait at most 50 ms" read
    setting (ReadIntervalTimeout and ReadTotalTimeoutMultiplier MAXDWORD, the constant 50 ms), so
    the reader thread wakes often enough to see `close()`. Writes block until sent;
  - a reader thread looping `ReadFile` into the buffer, `WriteFile` for writes, `EscapeCommFunction`
    for the DTR/RTS reset pulse, `PurgeComm` and `CloseHandle` on close.

As on POSIX, a rate the port refuses is an error (at open, or as a wire error on a HELLO that asks
for it), never reported as the line's rate, and a rate a DWORD cannot hold is refused before the
DCB is touched. What differs from the POSIX medium:

  - the port is opened exclusively, as Windows opens a COM port: esptool or the Arduino IDE cannot
    open it while the daemon holds it (`probe release` stops the daemon);
  - the handle is synchronous, so Windows serialises a write behind a read in progress: a write
    waits at most the 50 ms read timeout before it goes out.

`kernel32` is injectable so the tests drive the whole medium on any host against a fake port; the
real one is loaded only when the medium opens, so importing this module works everywhere.
"""

from __future__ import annotations

import ctypes
import threading
import time

from ...core.platforms import com_device_path, com_port_name
from .serial import SerialMedium, check_line_rate

# winbase.h / fileapi.h / winerror.h
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_MAXDWORD = 0xFFFFFFFF
_NOPARITY = 0
_ONESTOPBIT = 0
_DTR_CONTROL_ENABLE = 1
_RTS_CONTROL_ENABLE = 1
_SETRTS, _CLRRTS, _SETDTR, _CLRDTR = 3, 4, 5, 6
_PURGE_TXABORT, _PURGE_RXABORT, _PURGE_TXCLEAR, _PURGE_RXCLEAR = 0x1, 0x2, 0x4, 0x8
_XON, _XOFF = b"\x11", b"\x13"                # DC1 / DC3, the usual pair (pyserial sets the same)

# The read timeout: how long ReadFile waits for a first byte before returning none.
READ_WAIT_MS = 50
# Driver queue sizes asked for with SetupComm (a hint the driver may round or ignore).
_QUEUE = 64 * 1024

# The Win32 errors an operator meets opening a port, in words (the code is always shown too).
_ERRORS = {
    2: "no such port",
    3: "no such port",
    5: "the port is in use by another program, or access is denied",
    31: "the device does not respond",
    87: "the port refused the setting",
    121: "the device did not answer in time",
    1167: "the device is not connected",
}

_DWORD = ctypes.c_uint32
_WORD = ctypes.c_uint16
_BYTE = ctypes.c_ubyte


class DCB(ctypes.Structure):
    """winbase.h DCB, 28 bytes: the line settings GetCommState reads and SetCommState writes."""

    _fields_ = [
        ("DCBlength", _DWORD), ("BaudRate", _DWORD),
        ("fBinary", _DWORD, 1), ("fParity", _DWORD, 1), ("fOutxCtsFlow", _DWORD, 1),
        ("fOutxDsrFlow", _DWORD, 1), ("fDtrControl", _DWORD, 2), ("fDsrSensitivity", _DWORD, 1),
        ("fTXContinueOnXoff", _DWORD, 1), ("fOutX", _DWORD, 1), ("fInX", _DWORD, 1),
        ("fErrorChar", _DWORD, 1), ("fNull", _DWORD, 1), ("fRtsControl", _DWORD, 2),
        ("fAbortOnError", _DWORD, 1), ("fDummy2", _DWORD, 17),
        ("wReserved", _WORD), ("XonLim", _WORD), ("XoffLim", _WORD),
        ("ByteSize", _BYTE), ("Parity", _BYTE), ("StopBits", _BYTE),
        ("XonChar", ctypes.c_char), ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
        ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char), ("wReserved1", _WORD),
    ]


class COMMTIMEOUTS(ctypes.Structure):
    """winbase.h COMMTIMEOUTS, five DWORDs in milliseconds."""

    _fields_ = [("ReadIntervalTimeout", _DWORD), ("ReadTotalTimeoutMultiplier", _DWORD),
                ("ReadTotalTimeoutConstant", _DWORD), ("WriteTotalTimeoutMultiplier", _DWORD),
                ("WriteTotalTimeoutConstant", _DWORD)]


_H, _P, _BOOL = ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int
# The kernel32 functions this medium calls: (argtypes, restype). A HANDLE is pointer-sized: left
# to ctypes' default int it would be cut to 32 bits on 64-bit Windows.
PROTOTYPES = {
    "CreateFileW": ([ctypes.c_wchar_p, _DWORD, _DWORD, _P, _DWORD, _DWORD, _H], _H),
    "GetCommState": ([_H, _P], _BOOL),
    "SetCommState": ([_H, _P], _BOOL),
    "SetCommTimeouts": ([_H, _P], _BOOL),
    "SetupComm": ([_H, _DWORD, _DWORD], _BOOL),
    "ReadFile": ([_H, _P, _DWORD, _P, _P], _BOOL),
    "WriteFile": ([_H, _P, _DWORD, _P, _P], _BOOL),
    "EscapeCommFunction": ([_H, _DWORD], _BOOL),
    "PurgeComm": ([_H, _DWORD], _BOOL),
    "CloseHandle": ([_H], _BOOL),
}


def _load_kernel32():
    """The real kernel32, with PROTOTYPES declared."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, (args, res) in PROTOTYPES.items():
        fn = getattr(k, name)
        fn.argtypes = args
        fn.restype = res
    return k


def _last_error() -> int:
    return ctypes.get_last_error()


def _describe(code: int) -> str:
    return f"{_ERRORS.get(code, 'Windows error')} (error {code})"


class ComPortMedium(SerialMedium):
    """SerialMedium on a Windows COM port: the buffer, `drain`/`peek`/`consume`, `caps`, `scan`
    and `apply_config` are inherited; the port I/O is the Win32 comm API."""

    def __init__(self, endpoint: str, baud: int = 115200, reset_on_open: bool = False,
                 kernel32=None):
        name = com_port_name(endpoint)
        if name is None:
            raise RuntimeError(f"not a COM port: {endpoint!r} (expected COM3, com3 or \\\\.\\COM10)")
        super().__init__(name, baud=baud, reset_on_open=reset_on_open)
        self._k = kernel32
        self._handle = None

    # --- open / configure ---------------------------------------------------------------------

    def open(self) -> None:
        if self._k is None:
            self._k = _load_kernel32()
        k = self._k
        handle = k.CreateFileW(com_device_path(self.endpoint), _GENERIC_READ | _GENERIC_WRITE, 0,
                               None, _OPEN_EXISTING, 0, None)
        if not handle or handle == _INVALID_HANDLE:
            raise RuntimeError(f"cannot open serial endpoint {self.endpoint!r}: "
                               f"{_describe(_last_error())}")
        try:
            k.SetupComm(handle, _QUEUE, _QUEUE)          # a hint: its failure changes nothing
            self.line_baud = self._set_line(handle, self.baud)
            timeouts = COMMTIMEOUTS(_MAXDWORD, _MAXDWORD, READ_WAIT_MS, 0, 0)
            if not k.SetCommTimeouts(handle, ctypes.byref(timeouts)):
                raise RuntimeError(f"cannot set the timeouts of {self.endpoint}: "
                                   f"{_describe(_last_error())}")
        except BaseException:
            k.CloseHandle(handle)
            raise
        self._handle = handle
        self._fd = handle                       # SerialMedium.apply_config tests `_fd is None`
        self._reader = threading.Thread(target=self._read_loop, name="serial-rx", daemon=True)
        self._reader.start()
        if self.reset_on_open:
            self._reset_board(handle)

    def _set_line(self, handle, baud: int) -> int:
        """`baud` 8N1, no flow control, DTR and RTS asserted, binary. Raises when the port refuses
        it: a rate that is not applied must never be reported as the line's rate. Returns the rate
        GetCommState reads back, accepted within RATE_TOLERANCE of `baud` (check_line_rate), as on
        POSIX; a refused rate leaves the port on the settings it had."""
        if not (isinstance(baud, int) and not isinstance(baud, bool) and 0 < baud <= _MAXDWORD):
            # DCB.BaudRate is a DWORD: a larger value would be cut to its low 32 bits and the
            # line run at a rate nobody asked for (2**32 + 9600 is 9600).
            raise RuntimeError(f"{self.endpoint} refuses {baud!r} baud: not a rate a COM port "
                               f"takes (1 to {_MAXDWORD})")
        k = self._k
        dcb = DCB()
        dcb.DCBlength = ctypes.sizeof(DCB)
        if not k.GetCommState(handle, ctypes.byref(dcb)):
            raise RuntimeError(f"cannot read the line settings of {self.endpoint}: "
                               f"{_describe(_last_error())}")
        saved = DCB.from_buffer_copy(dcb)
        dcb.BaudRate = baud
        dcb.ByteSize = 8
        dcb.Parity = _NOPARITY
        dcb.StopBits = _ONESTOPBIT
        dcb.fBinary = 1
        dcb.fParity = 0
        dcb.fOutxCtsFlow = 0
        dcb.fOutxDsrFlow = 0
        dcb.fDtrControl = _DTR_CONTROL_ENABLE
        dcb.fDsrSensitivity = 0
        dcb.fOutX = 0
        dcb.fInX = 0
        dcb.fErrorChar = 0
        dcb.fNull = 0
        dcb.fRtsControl = _RTS_CONTROL_ENABLE
        dcb.fAbortOnError = 0
        # Software flow control is off, but SetCommState still checks the two characters: equal
        # ones (both 0, as a fresh DCB from some drivers has them) fail with ERROR_INVALID_PARAMETER.
        dcb.XonChar = _XON
        dcb.XoffChar = _XOFF

        def restore() -> bool:
            if not k.SetCommState(handle, ctypes.byref(saved)):
                raise OSError(_describe(_last_error()))
            now = DCB()
            now.DCBlength = ctypes.sizeof(DCB)
            if not k.GetCommState(handle, ctypes.byref(now)):
                raise OSError(_describe(_last_error()))
            return now.BaudRate == saved.BaudRate
        try:
            if not k.SetCommState(handle, ctypes.byref(dcb)):
                raise RuntimeError(f"{self.endpoint} refuses {baud} baud 8N1: "
                                   f"{_describe(_last_error())}")
            back = DCB()
            back.DCBlength = ctypes.sizeof(DCB)
            if not k.GetCommState(handle, ctypes.byref(back)):
                raise RuntimeError(f"cannot read the line settings of {self.endpoint}: "
                                   f"{_describe(_last_error())}")
            check_line_rate(self.endpoint, baud, back.BaudRate)
        except RuntimeError as e:
            # The settings the port had go back on it (SerialMedium._refused), so a refused rate
            # is never left on the line while the caps report the previous one.
            raise self._refused(e, restore, (OSError,)) from None
        return back.BaudRate

    def _apply_baud(self, fd, baud: int) -> int:
        return self._set_line(fd, baud)

    def _reset_board(self, handle) -> None:
        """The ESP32 auto-reset pulse of the POSIX medium: DTR off (IO0 high, run mode), RTS on
        (EN low) for 100 ms, then RTS off (EN high, the board boots). Best-effort, like there: on a
        port without the lines wired it changes nothing."""
        k = self._k
        k.EscapeCommFunction(handle, _CLRDTR)
        k.EscapeCommFunction(handle, _SETRTS)
        time.sleep(0.1)
        k.EscapeCommFunction(handle, _CLRRTS)
        time.sleep(0.05)

    # --- I/O ----------------------------------------------------------------------------------

    def _read_loop(self) -> None:
        k = self._k
        buf = ctypes.create_string_buffer(4096)
        got = _DWORD(0)
        while not self._closed.is_set():
            got.value = 0
            if not k.ReadFile(self._handle, buf, len(buf), ctypes.byref(got), None):
                break                   # the port is gone (unplugged, closed): the line is dead
            if got.value:
                self._append(buf.raw[:got.value])

    def write(self, data: bytes) -> None:
        if self._handle is None:
            raise RuntimeError("serial medium not open")
        k = self._k
        view = memoryview(bytes(data))
        sent = _DWORD(0)
        while view:
            chunk = view[:_QUEUE].tobytes()
            sent.value = 0
            if not k.WriteFile(self._handle, chunk, len(chunk), ctypes.byref(sent), None):
                raise OSError(f"write to {self.endpoint} failed: {_describe(_last_error())}")
            if sent.value == 0:
                raise OSError(f"write to {self.endpoint} sent nothing")
            view = view[sent.value:]

    def close(self) -> None:
        self._closed.set()
        handle, self._handle = self._handle, None
        if handle is not None:
            # Clear both queues. The handle is synchronous, so PURGE_RXABORT has no overlapped read
            # to cancel: the reader's ReadFile returns within READ_WAIT_MS on its own and then
            # sees the close. It is joined BEFORE the handle is closed: a ReadFile on a closed
            # handle could hit a reused one.
            self._k.PurgeComm(handle, _PURGE_TXABORT | _PURGE_RXABORT | _PURGE_TXCLEAR
                              | _PURGE_RXCLEAR)
        if self._reader is not None:
            self._reader.join(timeout=1.0)
        if handle is not None:
            self._k.CloseHandle(handle)
        self._fd = None

