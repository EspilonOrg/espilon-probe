"""`probe uart console` on the Windows console (core/console.py `_WindowsTerminal`), on any host.

The terminal takes its kernel32 as a parameter, so these tests drive `run_console` with a fake
console: its modes and code page, and its input queue of key records (what ReadConsoleInputW
returns: key down and key up, the character the layout produced or a virtual-key code), fed from a
scripted tape, over a real stream channel to an in-process echoing bridge. They check what the POSIX
console tests check on a pty: keystrokes reach the device as bytes (Ctrl-C included), Ctrl-]
detaches and is never sent, --eol maps Enter, device output is written verbatim, the console
modes are set for the session and put back on every exit, and a stdin that is not a console is
refused before anything changes.
"""

import os
import threading
import time
import types

import pytest

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core import console, platforms
from espilon_probe.core.errors import ProbeError

from _mock_bridge import serve_stream_mock

UART_CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"],
             "shape": "stream", "meta": {}}
IN, OUT = 0x10, 0x11                    # the fake console's two handles
COOKED_IN, COOKED_OUT, CP = 0x01F7, 0x0003, 850


VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_F1, VK_SHIFT, VK_MENU = 0x26, 0x28, 0x25, 0x27, 0x70, 0x10, 0x12


def key(char="", vk=0, down=True, repeat=1, state=0):
    """One KEY_EVENT record: (down, repeat, vk, utf-16 unit, control key state)."""
    return (down, repeat, vk, ord(char) if char else 0, state)


def typed(text):
    """What typing `text` puts in the queue: a key down with its character, then the key up, per
    UTF-16 code unit (a character outside the BMP comes as its two halves)."""
    units = text.encode("utf-16-le")
    out = []
    for i in range(0, len(units), 2):
        u = chr(int.from_bytes(units[i:i + 2], "little"))
        out += [key(u, vk=0x41), key(u, vk=0x41, down=False)]
    return out


class Keyboard:
    """The console input queue over a tape of (delay, records): each group arrives after its delay.
    A non-key event (focus, mouse, resize) is queued as None."""

    def __init__(self, tape):
        self.tape, self.pending, self.t0 = list(tape), [], None

    def _due(self):
        if self.t0 is None:
            self.t0 = time.monotonic()
        while self.tape and time.monotonic() - self.t0 >= self.tape[0][0]:
            self.pending.extend(self.tape.pop(0)[1])

    def count(self):
        self._due()
        return len(self.pending)

    def read(self, records, n):
        take, self.pending = self.pending[:n], self.pending[n:]
        for rec, item in zip(records, take):
            if item is None:
                rec.EventType = 0x0010                     # FOCUS_EVENT
                continue
            rec.EventType = 0x0001
            k = rec.Event.KeyEvent
            (k.bKeyDown, k.wRepeatCount, k.wVirtualKeyCode, k.UnicodeChar,
             k.dwControlKeyState) = item
        return len(take)


class Console:
    """GetStdHandle / Get/SetConsoleMode / Get/SetConsoleOutputCP of one console."""

    def __init__(self, stdin_is_console=True, keyboard=None):
        self.modes = {IN: COOKED_IN, OUT: COOKED_OUT}
        self.cp, self.stdin_is_console, self.history = CP, stdin_is_console, []
        self.keyboard = keyboard or Keyboard([])
        self.reads = 0

    def GetNumberOfConsoleInputEvents(self, handle, ref):
        assert handle == IN
        ref._obj.value = self.keyboard.count()
        return 1

    def ReadConsoleInputW(self, handle, records, n, ref):
        assert handle == IN
        if not self.keyboard.pending:
            raise AssertionError("ReadConsoleInputW with no input waiting would block the pump")
        self.reads += 1
        ref._obj.value = self.keyboard.read(records, n)
        return 1

    def GetStdHandle(self, which):
        return IN if which == 0xFFFFFFF6 else OUT

    def GetConsoleMode(self, handle, ref):
        if handle == IN and not self.stdin_is_console:
            return 0
        ref._obj.value = self.modes[handle]
        return 1

    def SetConsoleMode(self, handle, mode):
        self.modes[handle] = mode
        self.history.append((handle, mode))
        return 1

    def GetConsoleOutputCP(self):
        return self.cp

    def SetConsoleOutputCP(self, cp):
        self.cp = cp
        self.history.append(("cp", cp))
        return 1


def _closing_bridge():
    """A stream bridge that attaches, then closes the line as soon as the client sends a byte."""
    import socket
    import socketserver

    from espilon_probe.core import wire

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            if (wire.decode(self.rfile) or {}).get("t") != wire.HELLO:
                return
            wire.send(self.wfile, wire.welcome(UART_CAPS))
            if (wire.decode(self.rfile) or {}).get("t") != wire.STREAM_ATTACH:
                return
            wire.send(self.wfile, wire.stream_ready())
            self.connection.recv(1)
            self.connection.shutdown(socket.SHUT_RDWR)

    class S(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = S(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1], {"writes": []}


def _run(monkeypatch, tape, *, eol="cr", local_echo=False, closing=False,
         stdin_is_console=True, device_says=b""):
    """run_console on a pretended Windows host; returns (rc, device_input, stdout_bytes, console)."""
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(console.os, "isatty", lambda fd: True)
    tape = [(d, typed(x) if isinstance(x, str) else x) for d, x in tape]
    con = Console(stdin_is_console, Keyboard(tape))
    monkeypatch.setattr(console, "_terminal", lambda fd: console._WindowsTerminal(kernel32=con))
    if closing:
        srv, port, state = _closing_bridge()
    else:
        srv, port, state = serve_stream_mock(UART_CAPS, {"fifo": bytearray(), "writes": []})
    r, w = os.pipe()
    out = bytearray()

    def drain():
        while True:
            chunk = os.read(r, 4096)
            if not chunk:
                return
            out.extend(chunk)
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    b = VirtualBackend(f"tcp://127.0.0.1:{port}")
    b.open()
    channel = b.stream_open("duplex")
    if device_says:
        def later():
            time.sleep(0.3)
            state["fifo"] += device_says
        threading.Thread(target=later, daemon=True).start()
    try:
        rc = console.run_console(channel, stdin_fd=0, stdout_fd=w, local_echo=local_echo, eol=eol,
                                 stderr=open(os.devnull, "w"))
    finally:
        b.close()
        srv.shutdown()
        srv.server_close()
        os.close(w)
        reader.join(timeout=2)
        os.close(r)
    return rc, b"".join(state["writes"]), bytes(out), con


def test_keys_reach_the_device_and_ctrl_bracket_detaches_unsent(monkeypatch):
    rc, sent, _, con = _run(monkeypatch, [(0.2, "ls\r"), (0.4, "\x03"), (0.6, "x\x1dnot-sent")])
    assert rc == 0
    assert sent == b"ls\r\x03x"                     # Ctrl-C is a byte for the device
    assert b"\x1d" not in sent and b"not-sent" not in sent


def test_f12_detaches_and_the_keys_of_a_french_ctrl_bracket_do_what_windows_gives(monkeypatch):
    """F12 has no character, only its virtual key. On the French layout Ctrl-$ is 0x1d, and
    Ctrl-AltGr-) is a plain `]`, which goes to the device."""
    altgr = 0x0001 | 0x0008
    rc, sent, _, con = _run(monkeypatch, [(0.2, [key("]", vk=0xDB, state=altgr)]),
                                          (0.4, [key(vk=0x7B)]), (0.6, "not-sent")])
    assert rc == 0 and sent == b"]"
    assert con.modes == {IN: COOKED_IN, OUT: COOKED_OUT}
    rc, sent, _, _ = _run(monkeypatch, [(0.2, [key("\x1d", vk=0xBA, state=0x0008)])])
    assert rc == 0 and sent == b""


def test_the_console_modes_are_set_for_the_session_and_put_back(monkeypatch):
    rc, _, _, con = _run(monkeypatch, [(0.2, "\x1d")])
    assert rc == 0
    session_in = [m for h, m in con.history if h == IN][0]
    assert session_in & 0x0007 == 0                 # no Ctrl-C processing, line editing, echo
    assert session_in == COOKED_IN & ~0x0007        # every other mode bit kept
    assert [m for h, m in con.history if h == OUT][0] == COOKED_OUT | 0x0004      # VT output
    assert ("cp", 65001) in con.history
    assert con.modes == {IN: COOKED_IN, OUT: COOKED_OUT} and con.cp == CP          # restored


def test_device_output_is_written_verbatim(monkeypatch):
    rc, _, out, _ = _run(monkeypatch, [(1.0, "\x1d")], device_says=b"\x1b[32mok\x1b[0m\r\n\xff")
    assert rc == 0
    assert out == b"\x1b[32mok\x1b[0m\r\n\xff"


def test_arrow_keys_go_out_as_vt_sequences_and_keys_without_a_character_are_dropped(monkeypatch):
    tape = [(0.2, [key(vk=VK_UP), key(vk=VK_UP, down=False), key(vk=VK_DOWN), key(vk=VK_F1),
                   key(vk=VK_SHIFT), key(vk=VK_LEFT, repeat=2), key(vk=VK_RIGHT)]),
            (0.5, "\x1d")]
    rc, sent, _, _ = _run(monkeypatch, tape)
    assert sent == b"\x1b[A\x1b[B\x1b[D\x1b[D\x1b[C"


def test_typed_french_reaches_the_device_whole(monkeypatch):
    """msvcrt.getwch() returned "\xe0" both for an extended-key prefix and for a-grave: "voila"
    with its accent lost the a and the Enter, and a lone a-grave blocked the pump. Every
    character an AZERTY layout types, AltGr ones included, now goes out as UTF-8."""
    text = "voil\u00e0 d\u00e9j\u00e0 \u00e8 \u00e7 \u00f9 \u00e0\r"
    altgr = 0x0001 | 0x0008                                 # RIGHT_ALT_PRESSED | LEFT_CTRL_PRESSED
    tape = [(0.2, typed(text)),
            (0.4, [key("\u20ac", vk=0x45, state=altgr), key("@", vk=0x30, state=altgr),
                   key("#", vk=0x33, state=altgr), key("\u00e0")]),        # a lone a-grave last
            (0.6, "\x1d")]
    rc, sent, _, _ = _run(monkeypatch, tape)
    assert rc == 0
    assert sent == (text + "\u20ac@#\u00e0").encode("utf-8")


def test_ctrl_c_alt_numpad_repeat_and_other_events(monkeypatch):
    tape = [(0.2, [key("\x03", vk=0x43, state=0x0008), None,             # Ctrl-C, a focus event
                   key("", vk=VK_MENU), key("\u00e9", vk=VK_MENU, down=False),   # Alt+0233
                   key("z", vk=0x5A, repeat=3)]),
            (0.5, "\x1d")]
    rc, sent, _, _ = _run(monkeypatch, tape)
    assert sent == b"\x03\xc3\xa9zzz"


def test_a_lone_accent_never_blocks_the_pump(monkeypatch):
    """The pump reads only what GetNumberOfConsoleInputEvents counts (the fake refuses a blocking
    read): one key, then nothing for a while, then Ctrl-] still detaches on time."""
    t0 = time.monotonic()
    rc, sent, _, _ = _run(monkeypatch, [(0.2, "\u00e0"), (0.8, "\x1d")])
    assert rc == 0 and sent == "\u00e0".encode("utf-8")
    assert time.monotonic() - t0 < 5


def test_non_ascii_keys_are_utf8_and_a_split_surrogate_pair_is_joined(monkeypatch):
    halves = typed("\U0001f600")                    # high half, then low half, across two reads
    rc, sent, _, _ = _run(monkeypatch, [(0.2, typed("\u00e9") + halves[:2]), (0.4, halves[2:]),
                                        (0.6, [key("\udc00")]), (0.7, "\x1d")])
    assert sent == "\u00e9\U0001f600\ufffd".encode("utf-8")      # a lone low half: replaced


@pytest.mark.parametrize("eol, want", [("cr", b"a\r"), ("lf", b"a\n"), ("crlf", b"a\r\n")])
def test_eol_maps_enter_on_the_input_path(monkeypatch, eol, want):
    rc, sent, _, _ = _run(monkeypatch, [(0.2, "a\r"), (0.5, "\x1d")], eol=eol)
    assert sent == want


def test_a_remote_close_ends_the_session_nonzero_and_restores(monkeypatch):
    rc, _, _, con = _run(monkeypatch, [(0.2, "x")], closing=True)
    assert rc == 1
    assert con.modes == {IN: COOKED_IN, OUT: COOKED_OUT} and con.cp == CP


def test_a_stdin_that_is_not_a_console_is_refused_before_anything_changes(monkeypatch):
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(console.os, "isatty", lambda fd: True)    # NUL is a "tty" for os.isatty
    con = Console(stdin_is_console=False)
    monkeypatch.setattr(console, "_terminal",
                        lambda fd: console._WindowsTerminal(kernel32=con))

    class Channel:
        def __getattr__(self, name):
            raise AssertionError("the channel was touched")

    with pytest.raises(ProbeError, match="interactive terminal"):
        console.run_console(Channel())
    assert con.history == []


def test_the_console_prototypes_are_declared_pointer_sized():
    """A HANDLE left to ctypes' default int is cut to 32 bits on 64-bit Windows: GetStdHandle must
    return a c_void_p, and every function takes the handle as one."""
    protos = console._CONSOLE_PROTOTYPES
    assert protos["GetStdHandle"] == (["c_uint32"], "c_void_p")
    for name in ("GetConsoleMode", "SetConsoleMode", "GetNumberOfConsoleInputEvents",
                 "ReadConsoleInputW"):
        assert protos[name][0][0] == "c_void_p", name


def test_the_input_record_has_the_wincon_layout():
    import ctypes
    rec = console.INPUT_RECORD
    assert ctypes.sizeof(rec) == 20 and rec.Event.offset == 4
    k = type(rec().Event.KeyEvent)
    assert ([getattr(k, f).offset for f in ("bKeyDown", "wRepeatCount", "wVirtualKeyCode",
                                            "wVirtualScanCode", "UnicodeChar",
                                            "dwControlKeyState")] == [0, 4, 6, 8, 10, 12])


def test_backspace_goes_out_as_del_like_a_posix_terminal_and_ctrl_h_stays(monkeypatch):
    """A Windows console types 0x08 for Backspace; a POSIX terminal sends 0x7f. The device shell
    gets 0x7f from either host. Ctrl-H is 0x08 on both, and stays 0x08."""
    tape = [(0.2, [key("\b", vk=0x08), key("\b", vk=0x08, down=False), key("\b", vk=0x48,
                                                                          state=0x0008)]),
            (0.5, "\x1d")]
    rc, sent, _, _ = _run(monkeypatch, tape)
    assert rc == 0 and sent == b"\x7f\x08"


def test_a_dead_key_then_e_reaches_the_device_as_utf8_e_circumflex(monkeypatch):
    """AZERTY `^` then `e`: the console reports the dead key's press with no character (its
    keyboard layout holds it) and the `e` press with the composed U+00EA. What goes out is that one
    character, UTF-8, and nothing for the dead key. (The real console's records for a dead key are
    not exercised here: this is the reader's handling of them.)"""
    VK_OEM_6 = 0xDD                                  # the AZERTY `^` key
    tape = [(0.2, [key("", vk=VK_OEM_6), key("", vk=VK_OEM_6, down=False),
                   key("\u00ea", vk=0x45), key("\u00ea", vk=0x45, down=False)]),
            (0.5, "\x1d")]
    rc, sent, _, _ = _run(monkeypatch, tape)
    assert rc == 0 and sent == "\u00ea".encode("utf-8") == b"\xc3\xaa"
