"""The generic interactive console loop (`core/console.py`), surfaced as `probe uart console`.

Drives `run_console` with an `os.openpty()` pair as OUR stdin: a driver thread writes a keystroke
tape to the pty master while `run_console` runs in the test's MAIN thread (so its SIGTERM/SIGHUP
handlers install). Asserts stdin->device forwarding, Ctrl-] detach (not forwarded), local-echo and
--eol behaviour, remote-close exit code, the no-tty refusal, and - the load-bearing one - that the
terminal is restored on EVERY exit path INCLUDING an injected SIGTERM. A second test runs the same
tape against BOTH the virtual bridge and a pty-serial bridge and asserts the device-visible byte
streams are identical (the fidelity thesis, now for console).
"""

import os
import select
import signal
import socket
import socketserver
import struct
try:
    import termios
except ImportError:      # no termios off POSIX: every test here is marked
    termios = None
import threading
import time

import pytest

from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core import console, wire
from espilon_probe.core.errors import ProbeError

from _host import needs_pty, tty_attrs_as_set

# Every test here drives run_console on a pty (or its POSIX no-tty refusal); off POSIX the console
# is refused before any of it (tests/test_platforms.py).
pytestmark = needs_pty

UART_CAPS = {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"],
             "shape": "stream", "meta": {}}


class _Srv(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _serve_console(echo=True, banner=b"", close_on_recv=False, host="127.0.0.1", chatty=False,
                   reset_on_recv=False):
    """A minimal in-process duplex console bridge that RECORDS what the client forwarded.

    `echo`: echo the client's bytes back (an echoing device) or not (a silent device).
    `banner`: pre-attach backlog queued for the pump to emit on attach (tests attach-clean).
    `close_on_recv`: close the connection right after the first client bytes (tests remote-close).
    Returns (server, port, state); state["received"] is the device-visible input stream."""
    state = {"received": bytearray()}
    lock = threading.Lock()

    class _H(socketserver.StreamRequestHandler):
        def handle(self):
            r, w = self.rfile, self.wfile
            hello = wire.decode(r)
            if not hello or hello.get("t") != wire.HELLO:
                return
            wire.send(w, wire.welcome(UART_CAPS))
            msg = wire.decode(r)
            if not msg or msg.get("t") != wire.STREAM_ATTACH:
                return
            wire.send(w, wire.stream_ready())
            sock = self.connection
            sock.setblocking(True)
            fifo = bytearray(banner)
            n = 0
            while True:
                if chatty:                      # a device that never pauses (a boot loop)
                    fifo += b"I (%d) wifi: log line\r\n" % n
                    n += 1
                if fifo:
                    try:
                        sent = sock.send(bytes(fifo))
                    except OSError:
                        return
                    del fifo[:sent]
                    if fifo:
                        continue
                rd, _, _ = select.select([sock], [], [], 0.01 if chatty else 0.02)
                if not rd:
                    continue
                try:
                    chunk = sock.recv(4096)
                except OSError:
                    return
                if not chunk:
                    return
                with lock:
                    state["received"] += chunk
                if close_on_recv:
                    return                      # drop the connection: client sees remote close
                if reset_on_recv:               # end it with a reset, nothing before it
                    self.wfile.flush()
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                    struct.pack("ii", 1, 0))
                    socket.socket(fileno=sock.detach()).close()
                    return
                if echo:
                    fifo += chunk

    srv = _Srv((host, 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1], state


def _drive(*, script, echo=True, banner=b"", local_echo=False, eol="cr", replay_buffer=False,
           escape=True, signal_after=None, close_on_recv=False, lead=0.3, typed_before=b"",
           stderr_to_stdout=False, chatty=False, reset_on_recv=False):
    """Run one console session in the MAIN thread; a driver thread writes `script` to the pty master.

    `escape`: end by writing Ctrl-] (clean detach). `signal_after`: instead send this signal to our
    own process after the tape (external-kill path). `close_on_recv`: the bridge drops the connection
    on first bytes (remote-close path). `typed_before`: keys typed on the terminal before the
    console starts (while probe connects). `stderr_to_stdout`: the console's own lines go into the
    same pipe as the device output, so their order is observable. Returns a dict of observables
    incl. termios_restored."""
    srv, port, state = _serve_console(echo=echo, banner=banner, close_on_recv=close_on_recv,
                                      chatty=chatty, reset_on_recv=reset_on_recv)
    master, slave = os.openpty()
    r_out, w_out = os.pipe()
    saved_before = termios.tcgetattr(slave)
    if typed_before:
        os.write(master, typed_before)
    err = os.fdopen(os.dup(w_out), "w") if stderr_to_stdout else None
    backend = VirtualBackend(f"tcp://127.0.0.1:{port}")
    backend.open()
    channel = backend.stream_open("duplex")

    done = threading.Event()

    def driver():
        time.sleep(lead)                         # let attach-clean finish + the loop go live
        for chunk in script:
            if done.is_set():
                return
            os.write(master, chunk)
            time.sleep(0.08)
        time.sleep(0.2)
        if done.is_set():
            return
        if signal_after is not None:
            os.kill(os.getpid(), signal_after)
        elif escape:
            state["escape_at"] = time.monotonic()
            os.write(master, bytes((console.ESCAPE,)))

    def watchdog():
        # Independent safety net so a logic bug can never HANG CI: force a detach if the session is
        # still alive well past its expected end. CANCELABLE via `done`: after a normal end it returns
        # WITHOUT writing. This is load-bearing - an unconditional late write to `master` is NOT a
        # harmless OSError once the fd is closed: its NUMBER may have been recycled (to another test's
        # socket or device pty), so the write would inject the detach byte into an UNRELATED stream.
        # Gating on `done` + the join below guarantees no write to `master` after teardown.
        if done.wait(8.0):
            return
        try:
            os.write(master, bytes((console.ESCAPE,)))
        except OSError:
            pass

    def terminal():
        # What the terminal emulator on the master side does: read what the tty writes to it. The
        # keys typed before the attach are echoed by the line discipline while it is still cooked,
        # and that echo waits in the tty's output queue for the master to read it. The console's
        # restore is a TCSADRAIN, which waits for that queue to drain: on macOS it does wait for a
        # pty's master to read (the 1.0.0 CI run hung there for 40 minutes), on Linux it does not.
        while not done.is_set():
            try:
                if select.select([master], [], [], 0.05)[0]:
                    os.read(master, 4096)
            except OSError:
                return

    t = threading.Thread(target=driver, daemon=True)
    t.start()
    wd = threading.Thread(target=watchdog, daemon=True)
    wd.start()
    tt = threading.Thread(target=terminal, daemon=True)
    tt.start()
    code = None
    try:
        code = console.run_console(channel, stdin_fd=slave, stdout_fd=w_out,
                                   local_echo=local_echo, eol=eol, replay_buffer=replay_buffer,
                                   attach_banner="[probe] attached", stderr=err)
        state["ended_at"] = time.monotonic()
    finally:
        done.set()                               # stop the driver/watchdog from any further write
        saved_after = termios.tcgetattr(slave)
        if err is not None:
            err.close()
        os.close(w_out)
        out = bytearray()
        while True:
            chunk = os.read(r_out, 65536)
            if not chunk:
                break
            out += chunk
        os.close(r_out)
        # JOIN both writer threads, and the terminal reader, BEFORE closing master/slave. All are
        # bounded (the driver's longest sleep is 0.2s, the watchdog returns the instant `done` is
        # set, the reader within its 0.05s select), so a closed master fd is never handed back to a
        # live writer that could scribble into a recycled fd, nor to a reader that could take bytes
        # from one.
        t.join(timeout=2.0)
        wd.join(timeout=2.0)
        tt.join(timeout=2.0)
        backend.close()
        srv.shutdown()
        srv.server_close()
        os.close(master)
        os.close(slave)
    latency = (state["ended_at"] - state["escape_at"]
               if "ended_at" in state and "escape_at" in state else None)
    restored = tty_attrs_as_set(saved_before) == tty_attrs_as_set(saved_after)
    return {"code": code, "stdout": bytes(out), "received": bytes(state["received"]),
            "termios_restored": restored, "detach_latency": latency}


def test_the_restore_check_drops_only_the_bit_a_bsd_kernel_sets():
    """`termios_restored` compares through tty_attrs_as_set: it may ignore PENDIN, which macOS
    sets on its own after a restore, and nothing else; on Linux, nothing at all."""
    import sys
    base = [0x2B02, 0x3, 0x4B00, 1483, 9600, 9600, [b"\x00"] * 20]
    pendin = base[:3] + [base[3] | termios.PENDIN] + base[4:]
    for bit in (termios.ICANON, termios.ECHO, termios.ISIG, termios.IEXTEN):
        changed = base[:3] + [base[3] ^ bit] + base[4:]
        assert tty_attrs_as_set(changed) != tty_attrs_as_set(base), hex(bit)
    for i in (0, 1, 2, 4, 5):
        changed = list(base)
        changed[i] ^= 0x1
        assert tty_attrs_as_set(changed) != tty_attrs_as_set(base), i
    linux = sys.platform.startswith("linux")
    assert (tty_attrs_as_set(pendin) == tty_attrs_as_set(base)) is not linux
    assert pendin[3] == base[3] | termios.PENDIN                   # the input is left as it was


def test_stdin_is_forwarded_to_the_device():
    res = _drive(script=[b"hello"])
    assert res["received"] == b"hello"
    assert b"hello" in res["stdout"]             # the echoing device's echo came back
    assert res["code"] == 0


def test_escape_detaches_and_is_not_forwarded():
    # The escape byte and everything after it in the same read is consumed by the client and never
    # sent to the device. Position-independent: mid-chunk here, no separate escape write.
    res = _drive(script=[b"ab\x1dcd"], escape=False)
    assert res["received"] == b"ab"
    assert bytes((console.ESCAPE,)) not in res["received"]
    assert b"cd" not in res["received"]
    assert res["code"] == 0


def test_f12_detaches_and_is_not_forwarded():
    """A layout where `]` needs AltGr has Ctrl-] on another key; F12 is the same key on all."""
    res = _drive(script=[b"ab\x1b[24~cd"], escape=False)
    assert res["received"] == b"ab"
    assert res["code"] == 0 and res["termios_restored"]


def test_the_first_detach_key_wins_and_other_function_keys_go_out():
    assert _drive(script=[b"a\x1db\x1b[24~"], escape=False)["received"] == b"a"
    assert _drive(script=[b"a\x1b[24~b\x1d"], escape=False)["received"] == b"a"
    others = b"\x1b[23~\x1b[24;2~\x1b"                        # F11, Shift-F12, a lone Escape
    assert _drive(script=[others])["received"] == others


def test_f12_typed_while_connecting_or_during_the_clean_up_detaches():
    res = _drive(script=[], escape=False, typed_before=b"\x1b[24~")
    assert res["code"] == 0 and res["received"] == b""
    res = _drive(script=[b"\x1b[24~"], escape=False, chatty=True)
    assert res["code"] == 0 and res["received"] == b""


def test_the_attach_line_says_how_to_leave():
    assert console.banner("COM3", 57600) == (
        "[probe] attached to COM3 (uart, 57600 baud) - to leave: F12 or Ctrl-]")
    assert "(uart) -" in console.banner("COM3", None)


def test_pressing_ctrl_c_again_and_again_says_once_how_to_leave():
    """Ctrl-C belongs to the device, so it still goes there, every time."""
    hint = b"To leave: F12 or Ctrl-]"
    res = _drive(script=[b"\x03"] * 8, echo=False, stderr_to_stdout=True)
    assert res["received"] == b"\x03" * 8
    assert res["stdout"].count(hint) == 1
    res = _drive(script=[b"\x03", b"\x03"], echo=False, stderr_to_stdout=True)
    assert hint not in res["stdout"]


def test_ctrl_c_pressed_now_and_then_says_nothing(monkeypatch):
    import io
    now = [0.0]
    monkeypatch.setattr(console.time, "monotonic", lambda: now[0])
    err = io.StringIO()
    hint = console._LeaveHint(err)
    for _ in range(6):
        hint.saw(b"\x03")
        now[0] += 2.0
    assert err.getvalue() == ""


def test_local_echo_off_does_not_double_on_an_echoing_device():
    res = _drive(script=[b"x"], echo=True, local_echo=False)
    assert res["received"] == b"x"
    assert res["stdout"].count(b"x") == 1        # only the device echo, no local double


def test_local_echo_on_shows_a_silent_device_and_doubles_an_echoing_one():
    silent = _drive(script=[b"y"], echo=False, local_echo=True)
    assert silent["received"] == b"y"
    assert silent["stdout"] == b"y"              # silent device: local echo is the only copy
    echoing = _drive(script=[b"z"], echo=True, local_echo=True)
    assert echoing["stdout"].count(b"z") == 2    # local echo + device echo


def test_eol_mapping_on_the_input_path():
    assert _drive(script=[b"\r"], eol="cr")["received"] == b"\r"
    assert _drive(script=[b"\r"], eol="lf")["received"] == b"\n"
    assert _drive(script=[b"\r"], eol="crlf")["received"] == b"\r\n"


def test_device_output_is_verbatim_never_eol_rewritten():
    # --eol maps the INPUT path only; device -> stdout is byte-verbatim. The echoing device returns
    # our CR unchanged even under --eol lf (which only rewrote what we SENT).
    res = _drive(script=[b"\r"], eol="lf", echo=True)
    assert res["received"] == b"\n"              # input path mapped
    assert b"\n" in res["stdout"]                # device echoed our mapped byte, verbatim


def test_attach_clean_discards_backlog_by_default():
    res = _drive(script=[b"q"], banner=b"STALEBOOTBANNER", replay_buffer=False)
    assert b"STALEBOOTBANNER" not in res["stdout"]   # pre-attach backlog dropped, like screen
    assert res["received"] == b"q"                   # live forwarding still works


def test_replay_buffer_keeps_the_backlog():
    res = _drive(script=[b"q"], banner=b"STALEBOOTBANNER", replay_buffer=True)
    assert b"STALEBOOTBANNER" in res["stdout"]
    assert res["received"] == b"q"


def test_terminal_restored_on_clean_detach():
    res = _drive(script=[b"hi"])
    assert res["termios_restored"], "tty not restored after a clean detach"


def test_remote_close_exits_nonzero_and_restores_terminal():
    res = _drive(script=[b"go"], close_on_recv=True, escape=False)
    assert res["received"] == b"go"
    assert res["code"] != 0                       # remote close is distinct from operator detach
    assert res["termios_restored"]


def test_a_reset_connection_ends_the_session_as_a_remote_close():
    """A bridge that lost its device resets the stream (wire-protocol.md section 6.3): the console
    says `[probe] connection closed` and exits 1, whether the reset is read or met by a key sent
    after it."""
    res = _drive(script=[b"go", b"more", b"keys"], reset_on_recv=True, escape=False,
                 stderr_to_stdout=True)
    assert res["received"] == b"go"
    assert res["code"] == 1
    assert b"[probe] connection closed" in res["stdout"], res["stdout"]
    assert b"detached" not in res["stdout"], res["stdout"]
    assert res["termios_restored"]


def test_terminal_restored_on_injected_sigterm():
    # The classic footgun: an external kill must not leave the tty in raw mode. The SIGTERM handler
    # exists solely to make the `finally` restore fire. Exit code is nonzero (not a clean detach).
    res = _drive(script=[b"live"], signal_after=signal.SIGTERM, escape=False)
    assert res["termios_restored"], "tty not restored after SIGTERM"
    assert res["code"] != 0


def test_non_tty_stdin_is_refused_before_touching_the_channel():
    class _DummyChannel:
        def fileno(self):
            raise AssertionError("channel must not be touched when stdin is not a tty")

    r, w = os.pipe()
    try:
        with pytest.raises(ProbeError) as ei:
            console.run_console(_DummyChannel(), stdin_fd=r, stdout_fd=w)
        assert "not a tty" in str(ei.value)
    finally:
        os.close(r)
        os.close(w)


# --- the attach: no key lost, a line that ends where a raw terminal needs it, before the replay ----

def test_keys_typed_before_the_attach_reach_the_device():
    """Keys typed while probe connects sit in the terminal's input queue. Setting raw mode with
    TCSAFLUSH threw them away; the console now keeps them and forwards them first."""
    res = _drive(script=[b"!"], typed_before=b"early", echo=False)
    assert res["received"] == b"early!", res["received"]


def test_the_attach_line_ends_with_crlf_on_a_terminal_only():
    """In raw mode the terminal does not turn LF into CR LF: a bare LF left the next device line
    starting under the end of `[probe] attached`. Into a file or a pipe, a plain LF."""
    class Stream:
        def __init__(self, tty):
            self.tty, self.text = tty, ""

        def isatty(self):
            return self.tty

        def write(self, text):
            self.text += text
    assert console._line_end(Stream(True)) == "\r\n"
    assert console._line_end(Stream(False)) == "\n"
    res = _drive(script=[b"q"], echo=False, stderr_to_stdout=True)
    assert b"[probe] attached\n" in res["stdout"], res["stdout"]          # stderr is a pipe here


def test_the_attach_line_comes_before_the_replayed_backlog():
    res = _drive(script=[b"q"], banner=b"OLDBANNER", replay_buffer=True, echo=False,
                 stderr_to_stdout=True)
    out = res["stdout"]
    assert out.index(b"[probe] attached") < out.index(b"OLDBANNER"), out


def test_the_no_tty_refusal_points_to_uart_send_in_one_line():
    assert "\n" not in console.NO_TTY_MESSAGE
    assert "probe uart send" in console.NO_TTY_MESSAGE
    assert "uart write" not in console.NO_TTY_MESSAGE and "uart read" not in console.NO_TTY_MESSAGE


def test_a_device_that_never_pauses_does_not_hold_the_attach():
    """A boot or panic loop sends a line every 10 ms, never one idle gap of quiet: the attach
    clean-up used to loop forever with the terminal raw, Ctrl-] and Ctrl-C ignored. Now it is
    bounded, and Ctrl-] typed during it detaches at once."""
    t0 = time.monotonic()
    res = _drive(script=[], chatty=True, lead=0.3)
    assert res["code"] == 0 and time.monotonic() - t0 < 4, res
    assert res["received"] == b""


def test_ctrl_bracket_during_the_attach_clean_up_detaches_at_once():
    """The keyboard is read DURING the clean-up, not after it: Ctrl-] typed while a flooding
    device keeps the clean-up busy detaches within a poll, far under its 2 s time bound (a
    console that read the keys only once the clean-up ended would pass a test on that bound)."""
    from espilon_probe.core.backend import UART_READ_DRAIN_CAP
    res = _drive(script=[], chatty=True, lead=0.3)
    assert res["code"] == 0 and res["received"] == b"", res
    assert res["detach_latency"] is not None
    # Ctrl-] is written 0.5 s after the start, well inside the clean-up window.
    assert res["detach_latency"] < min(0.5, UART_READ_DRAIN_CAP / 4), res["detach_latency"]


class _Flood:
    """A channel that always has bytes: `chunk`-sized receives of numbered lines, `total` bytes in
    all, then end of stream. Its fd is a socket kept readable."""

    def __init__(self, total, chunk):
        import socket
        self._a, self._b = socket.socketpair()
        self._b.send(b"x")
        data = b"".join(b"%010d\n" % i for i in range(total // 11 + 1))[:total]
        self.chunks = [data[i:i + chunk] for i in range(0, len(data), chunk)]
        self.data = data
        self.taken = 0

    def take_backlog(self):
        return b""

    def fileno(self):
        return self._a.fileno()

    def recv(self, n=65536):
        if not self.chunks:
            return b""
        c = self.chunks.pop(0)
        self.taken += len(c)
        return c

    def close(self):
        self._a.close()
        self._b.close()


def _attach_clean_to_file(channel, replay, keys=None):
    import tempfile
    with tempfile.TemporaryFile() as f:
        typed, detach = console._attach_clean(channel, f.fileno(), replay, keys)
        f.seek(0)
        return typed, detach, f.read()


def test_the_attach_clean_up_stops_at_its_byte_bound_before_its_time_bound():
    """A device sending faster than the clean-up can drop: it stops once it holds
    ATTACH_CLEAN_MAX_BYTES (at most one receive more), whatever is still coming."""
    cap = console.ATTACH_CLEAN_MAX_BYTES
    ch = _Flood(total=4 * cap, chunk=100000)
    try:
        t0 = time.monotonic()
        _, detach, _ = _attach_clean_to_file(ch, False)
        assert time.monotonic() - t0 < 1.0
        assert not detach
        assert cap <= ch.taken < cap + 100000, ch.taken
        assert ch.chunks                            # the rest is left for the live loop
    finally:
        ch.close()


def test_replay_buffer_prints_every_byte_the_clean_up_took():
    """The review's c2_cap: the receive that crossed the 1 MiB bound was cut at the bound, and its
    tail was neither replayed nor shown live (51424 bytes in the repro)."""
    ch = _Flood(total=3 * console.ATTACH_CLEAN_MAX_BYTES, chunk=100000)
    try:
        _, _, out = _attach_clean_to_file(ch, True)
        assert len(out) == ch.taken                 # nothing taken off the line went missing
        assert out == ch.data[:ch.taken]
        assert len(out) > console.ATTACH_CLEAN_MAX_BYTES     # the crossing receive, whole
    finally:
        ch.close()


def test_keys_typed_before_ctrl_bracket_in_the_clean_up_still_go_to_the_device():
    ch = _Flood(total=4 * console.ATTACH_CLEAN_MAX_BYTES, chunk=1000)
    calls = []

    def keys():
        calls.append(1)
        return b"ab\x1dcd" if len(calls) == 3 else b""
    try:
        typed, detach, _ = _attach_clean_to_file(ch, False, keys)
        assert detach and typed == b"ab" and len(calls) == 3
    finally:
        ch.close()


def test_the_end_of_the_keyboard_during_the_clean_up_detaches():
    ch = _Flood(total=4 * console.ATTACH_CLEAN_MAX_BYTES, chunk=1000)
    try:
        typed, detach, _ = _attach_clean_to_file(ch, False, lambda: None)
        assert detach and typed == b""
    finally:
        ch.close()


def test_after_the_bounded_attach_a_chatty_device_is_shown_live():
    res = _drive(script=[b"x"], chatty=True, lead=2.6, echo=False)
    assert res["received"] == b"x" and b"wifi: log line" in res["stdout"]


def test_enter_typed_while_connecting_follows_eol():
    """Typed in the terminal's cooked mode, Enter became LF; it goes to the device as Enter does in
    the console, through --eol, not as a raw LF."""
    assert _drive(script=[b"!"], typed_before=b"reboot\r", echo=False,
                  eol="crlf")["received"] == b"reboot\r\n!"
    assert _drive(script=[b"!"], typed_before=b"reboot\r", echo=False,
                  eol="cr")["received"] == b"reboot\r!"


def test_ctrl_bracket_typed_while_connecting_detaches():
    res = _drive(script=[], typed_before=b"ab\x1d", echo=False, escape=False)
    assert res["code"] == 0 and res["received"] == b"ab"


def test_shell_type_ahead_is_dropped_before_connecting():
    master, slave = os.openpty()
    try:
        os.write(master, b"reboot\r")
        console.drop_type_ahead(slave)
        import tty
        tty.setraw(slave, termios.TCSANOW)
        r, _, _ = select.select([slave], [], [], 0.2)
        assert not r
    finally:
        os.close(master)
        os.close(slave)
