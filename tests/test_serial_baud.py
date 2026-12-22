"""The POSIX serial medium sets the rate it reports, or says it cannot.

A rate the host's termios has no constant for used to be skipped without a word while the caps,
and `probe info`, reported it as the line's rate. Now such a rate is set another way, or refused:
on Linux through termios2 (TCSETS2 with BOTHER: 74880, the ESP32 ROM boot rate, and 250000 are set
and read back on a real pty), on macOS through the IOSSIOSPEED ioctl (faked here: the real one
needs a Mac). A host with neither (Linux on powerpc, a BSD) refuses it at open and as a wire error
on a HELLO that asks for it, and the line keeps the rate it really runs at.
"""

import os
import struct
import sys

import pytest

from espilon_probe.bridges.media import serial as serial_medium
from espilon_probe.bridges.media.serial import SerialMedium

from _host import HAS_PTY, needs_pty

if HAS_PTY:
    import termios


@pytest.fixture
def line():
    master, slave = os.openpty()
    path = os.ttyname(slave)
    yield path, slave
    os.close(master)
    os.close(slave)


@needs_pty
def test_a_rate_the_line_takes_is_set_and_reported(line):
    path, slave = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        m.apply_config({"baud": 9600})
        assert termios.tcgetattr(slave)[5] == termios.B9600
        assert m.caps()["meta"]["baud"] == 9600
    finally:
        m.close()


def _without_termios2(m):
    """The medium as on a host that has no termios2 and no IOSSIOSPEED (Linux on powerpc)."""
    m._platform, m._machine = "linux", "ppc64le"
    return m


@needs_pty
def test_a_rate_termios_cannot_set_is_refused_at_open(line):
    path, _ = line
    with pytest.raises(RuntimeError, match="250000 baud is not a rate this host's termios can set "
                                           r"\(.*this host is linux ppc64le\)"):
        _without_termios2(SerialMedium(path, baud=250000)).open()


@needs_pty
def test_a_hello_rate_termios_cannot_set_is_an_error_and_not_reported(line):
    path, slave = line
    m = _without_termios2(SerialMedium(path, baud=115200))
    m.open()
    try:
        with pytest.raises(RuntimeError, match="250000"):
            m.apply_config({"baud": 250000})
        assert m.caps()["meta"]["baud"] == 115200
        assert termios.tcgetattr(slave)[5] == termios.B115200
    finally:
        m.close()


@needs_pty
def test_macos_sets_a_high_rate_with_iossiospeed(line):
    path, _ = line
    calls = []
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        m._platform = "darwin"
        m._ioctl = lambda fd, req, arg: calls.append((req, struct.unpack("i", arg)[0]))
        m.apply_config({"baud": 250000})
        assert calls == [(0x80045402, 250000)] and m.caps()["meta"]["baud"] == 250000

        def refuse(fd, req, arg):
            raise OSError(22, "Invalid argument")
        m._ioctl = refuse
        with pytest.raises(RuntimeError, match="refuses 3000001 baud"):
            m.apply_config({"baud": 3000001})
        assert m.caps()["meta"]["baud"] == 250000
    finally:
        m.close()


def test_a_file_that_is_not_a_tty_has_no_rate_to_refuse(tmp_path):
    f = tmp_path / "capture"
    f.write_bytes(b"")
    fd = os.open(str(f), os.O_RDWR)
    try:
        SerialMedium(str(f))._apply_baud(fd, 250000)   # no termios attributes: nothing to set
    finally:
        os.close(fd)
    assert serial_medium._IOSSIOSPEED == 0x80045402


@needs_pty
def test_the_client_names_the_rate_the_line_refused(line, capsys):
    """The bridge refuses the HELLO with its reason; the operator reads that reason, not a bare
    "no welcome from target"."""
    import threading

    from espilon_probe import cli
    from espilon_probe.bridges.server import BridgeServer

    path, _ = line
    m = _without_termios2(SerialMedium(path, baud=115200))
    m.open()
    server = BridgeServer(m, host="127.0.0.1", port=0)
    port = server.bind()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(SystemExit) as ei:
            cli.main(["--target", f"tcp://127.0.0.1:{port}", "--baud", "250000", "info"])
    finally:
        server.close()
        m.close()
    assert "target refused the connection" in str(ei.value.code)
    assert "250000 baud is not a rate this host's termios can set" in str(ei.value.code)


# --- Linux: a rate with no B constant, through termios2 ----------------------------------------------

linux_termios2 = pytest.mark.skipif(
    not (HAS_PTY and sys.platform.startswith("linux")
         and serial_medium.platform.machine().lower() in serial_medium._TERMIOS2_MACHINES),
    reason="needs Linux on an architecture with asm-generic termios2 (x86, ARM, RISC-V) and a pty")


def _termios2_speeds(fd):
    """(output rate bits, input rate bits, c_ispeed, c_ospeed) as the kernel holds them."""
    import fcntl
    buf = bytearray(serial_medium._TERMIOS2.size)
    fcntl.ioctl(fd, serial_medium._TCGETS2, buf)
    t = serial_medium._TERMIOS2.unpack(buf)
    cbaud = serial_medium._CBAUD
    return t[2] & cbaud, (t[2] >> serial_medium._IBSHIFT) & cbaud, t[-2], t[-1]


def test_the_termios2_layout_is_the_kernels():
    """asm-generic: struct termios2 is 44 bytes, TCGETS2 0x802C542A, TCSETS2 0x402C542B, BOTHER
    0o010000 (the values pyserial uses too)."""
    assert serial_medium._TERMIOS2.size == 44
    assert serial_medium._TCGETS2 == 0x802C542A and serial_medium._TCSETS2 == 0x402C542B
    assert serial_medium._BOTHER == 0o010000 and serial_medium._CBAUD == 0o010017
    assert {"powerpc", "ppc64le", "mips", "sparc64", "alpha"}.isdisjoint(
        serial_medium._TERMIOS2_MACHINES)


@linux_termios2
@pytest.mark.parametrize("rate", [74880, 250000])
def test_linux_sets_a_rate_without_a_constant_and_reads_it_back(line, rate):
    path, slave = line
    m = SerialMedium(path, baud=rate)
    m.open()
    bother = serial_medium._BOTHER
    try:
        # BOTHER in the output AND the input rate bits, the rate in c_ispeed AND c_ospeed
        assert _termios2_speeds(slave) == (bother, bother, rate, rate)
        assert m.caps()["meta"]["baud"] == rate and "line_baud" not in m.caps()["meta"]
        m.apply_config({"baud": 9600})                         # back to a B constant
        assert termios.tcgetattr(slave)[4:6] == [termios.B9600, termios.B9600]
        # ...on the input side too: tcsetattr alone left the input bits at BOTHER and the line
        # receiving at the previous rate
        assert _termios2_speeds(slave) == (termios.B9600, termios.B9600, 9600, 9600)
        m.apply_config({"baud": rate})
        assert _termios2_speeds(slave) == (bother, bother, rate, rate)
        assert m.caps()["meta"]["baud"] == rate
    finally:
        m.close()


@linux_termios2
def test_the_esp32_boot_rate_works_end_to_end(probe_runtime):
    """The real-hardware command of the course: `--baud 74880 uart send`, through the launcher and
    a real daemon, on a pty."""
    import subprocess
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    try:
        r = subprocess.run([sys.executable, "-c", "import sys; from espilon_probe.cli import main; "
                            "sys.exit(main(sys.argv[1:]))", "--backend", "serial", "--target", path,
                            "--baud", "74880", "uart", "send", "diag", "-t", "0.5"],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "PYTHONPATH": src})
        assert r.returncode == 0, r.stderr
        assert os.read(master, 64).startswith(b"diag")
    finally:
        os.close(master)


# --- gates the re-review of cd3f90e found missing ----------------------------------------------------

@needs_pty
def test_the_device_is_closed_when_its_rate_is_refused(line, monkeypatch):
    path, _ = line
    opened = []
    real_open = serial_medium.os.open

    def recording_open(*a, **k):
        fd = real_open(*a, **k)
        opened.append(fd)
        return fd
    monkeypatch.setattr(serial_medium.os, "open", recording_open)
    with pytest.raises(RuntimeError, match="250000 baud"):
        _without_termios2(SerialMedium(path, baud=250000)).open()
    monkeypatch.undo()
    assert len(opened) == 1
    with pytest.raises(OSError):
        os.fstat(opened[0])                 # closed: a refused rate does not leak the device fd


# --- a driver that rounds the rate: accepted within 3 %, shown as line_baud, refused beyond ----------

# Linux's B constants (asm-generic/termbits.h). A medium made to run as on Linux takes its B
# constant from the host's termios module, and on macOS and the BSDs a B constant is the rate
# itself: B115200 == 115200, which overflows c_cflag once shifted by IBSHIFT (struct.error, the
# 1.0.0 ci-macos run). The termios2 path is Linux's, so these tests give it Linux's numbers.
_LINUX_B = {"B9600": 0o15, "B57600": 0o10001, "B115200": 0o10002}


def _as_linux_x86(m, monkeypatch):
    """The medium as on Linux x86 (termios2 and Linux's B constants), whatever the host; call it
    after open(), which ran on the host's real termios."""
    m._platform, m._machine = "linux", "x86_64"
    for name, value in _LINUX_B.items():
        monkeypatch.setattr(termios, name, value)
    return m


def _rounding_driver(runs, receives=None):
    """A termios2 ioctl stand-in whose driver runs `runs[asked]` for an asked rate (a CP2102 runs
    74880 as 76800, 2.6 % off) and reports it in c_ispeed and c_ospeed, as the kernel does;
    `receives` gives the input side another rate."""
    t2 = serial_medium._TERMIOS2
    state = {"t": [0] * 4 + [0] * 20 + [115200, 115200]}
    receives = runs if receives is None else receives

    def ioctl(fd, req, arg):
        if req == serial_medium._TCSETS2:
            t = list(t2.unpack(arg))
            t[-2], t[-1] = receives.get(t[-2], t[-2]), runs.get(t[-1], t[-1])
            state["t"] = t
        elif req == serial_medium._TCGETS2:
            arg[:] = t2.pack(*state["t"])
        else:
            raise AssertionError(hex(req))
    ioctl.state = state
    return ioctl


@needs_pty
def test_a_rate_the_driver_rounds_within_3_percent_is_accepted_and_shown(line, monkeypatch):
    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        _as_linux_x86(m, monkeypatch)
        m._ioctl = _rounding_driver({74880: 76800})
        m.apply_config({"baud": 74880})
        meta = m.caps()["meta"]
        assert meta["baud"] == 74880 and meta["line_baud"] == 76800    # asked, and really run
        m.apply_config({"baud": 115200})                               # not rounded: no line_baud
        assert "line_baud" not in m.caps()["meta"]
    finally:
        m.close()


@needs_pty
@pytest.mark.parametrize("runs", [115200, 72000, 77700])
def test_a_rate_the_driver_rounds_beyond_3_percent_is_refused(line, runs, monkeypatch):
    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        _as_linux_x86(m, monkeypatch)
        m._ioctl = _rounding_driver({74880: runs})
        with pytest.raises(RuntimeError, match=f"refuses 74880 baud: the line runs at {runs} "
                                               r"baud, .* % off \(more than 3 %\)"):
            m.apply_config({"baud": 74880})
        assert m.caps()["meta"]["baud"] == 115200 and "line_baud" not in m.caps()["meta"]

        def refuse(fd, req, arg):
            raise OSError(22, "Invalid argument")
        m._ioctl = refuse
        with pytest.raises(RuntimeError, match=r"refuses 74880 baud: \[Errno 22\]"):
            m.apply_config({"baud": 74880})
    finally:
        m.close()


def test_the_tolerance_is_3_percent_on_both_sides():
    check = serial_medium.check_line_rate
    for runs in (74880, 76800, 72634, 77126):                  # 2.6 % and the 3 % edges
        check("x", 74880, runs)
    for runs in (72633, 77127, 0, None):
        with pytest.raises(RuntimeError):
            check("x", 74880, runs)


@needs_pty
def test_a_host_without_termios2_reads_a_b_constant_back(line, monkeypatch):
    """Off termios2 (the BSDs, Linux on powerpc) the rate is read back from the B constant
    tcgetattr reports: another standard rate is far beyond 3 %, refused."""
    path, _ = line
    m = _without_termios2(SerialMedium(path, baud=115200))
    m.open()
    real = termios.tcgetattr

    def reads_back_9600(fd):
        attrs = real(fd)
        attrs[4] = attrs[5] = termios.B9600
        return attrs
    try:
        monkeypatch.setattr(termios, "tcgetattr", reads_back_9600)
        with pytest.raises(RuntimeError, match="refuses 57600 baud: the line runs at 9600 baud"):
            m.apply_config({"baud": 57600})
        assert m.caps()["meta"]["baud"] == 115200
    finally:
        monkeypatch.undo()
        m.close()


@needs_pty
def test_probe_info_shows_the_rate_the_line_really_runs(line, capsys, monkeypatch):
    import threading

    from espilon_probe import cli
    from espilon_probe.bridges.server import BridgeServer

    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    _as_linux_x86(m, monkeypatch)._ioctl = _rounding_driver({74880: 76800})
    server = BridgeServer(m, host="127.0.0.1", port=0)
    port = server.bind()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert cli.main(["--target", f"tcp://127.0.0.1:{port}", "--baud", "74880", "info"]) == 0
        first, meta = capsys.readouterr().out.splitlines()       # then the meta line
        assert first.endswith("line rate: 76800 baud"), first
        assert meta.startswith("meta: port=") and "   baud=74880   " in meta, meta
        assert "line_baud" not in meta, meta                       # said once, on the first line
        assert cli.main(["--target", f"tcp://127.0.0.1:{port}", "--baud", "115200", "info"]) == 0
        assert "line rate" not in capsys.readouterr().out
    finally:
        server.close()
        m.close()



@needs_pty
def test_an_input_rate_beyond_3_percent_is_refused_too(line, monkeypatch):
    """A driver that sends at the rate asked but receives at another one: the device's replies
    would be garbage, so the rate is refused on the input side as well."""
    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        _as_linux_x86(m, monkeypatch)
        m._ioctl = _rounding_driver({}, receives={74880: 115200})
        with pytest.raises(RuntimeError, match="refuses 74880 baud: the line runs at 115200 baud"):
            m.apply_config({"baud": 74880})
    finally:
        m.close()


# --- a refused rate is not left on the line: the settings it had go back before the error ---------

@needs_pty
@pytest.mark.parametrize("runs", [72000, 77700])
def test_a_rate_refused_after_rounding_leaves_the_previous_rate_on_the_line(line, runs,
                                                                            monkeypatch):
    """The driver ran 74880 as `runs`, too far off: refused, and the line runs 115200 again, the
    rate the caps report. Before the fix it was left at `runs` while the caps said 115200."""
    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        _as_linux_x86(m, monkeypatch)
        driver = m._ioctl = _rounding_driver({74880: runs})
        with pytest.raises(RuntimeError, match=f"the line runs at {runs} baud"):
            m.apply_config({"baud": 74880})
        assert driver.state["t"][-2:] == [115200, 115200]
        assert m.caps()["meta"]["baud"] == 115200
    finally:
        m.close()


@needs_pty
def test_a_rate_refused_off_termios2_leaves_the_previous_rate_on_the_line(line, monkeypatch):
    """The tcsetattr path (no termios2): a driver that runs 57600 as 9600 is refused, and the pty
    is back on B115200, read with the real tcgetattr."""
    path, slave = line
    m = _without_termios2(SerialMedium(path, baud=115200))
    m.open()
    real = termios.tcgetattr

    def rounds_57600_to_9600(fd):
        attrs = real(fd)
        if attrs[5] == termios.B57600:
            attrs[4] = attrs[5] = termios.B9600
        return attrs
    try:
        monkeypatch.setattr(termios, "tcgetattr", rounds_57600_to_9600)
        with pytest.raises(RuntimeError, match="refuses 57600 baud: the line runs at 9600 baud"):
            m.apply_config({"baud": 57600})
        monkeypatch.undo()
        assert real(slave)[4:6] == [termios.B115200, termios.B115200]
        assert m.caps()["meta"]["baud"] == 115200
    finally:
        monkeypatch.undo()
        m.close()


@needs_pty
def test_a_line_that_cannot_be_put_back_has_no_rate_until_a_client_sets_one(line, monkeypatch):
    """Even the old settings are refused: the error says the rate is unknown, the caps no longer
    claim one, and the next HELLO (asking none) sets the operator's rate before serving."""
    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        _as_linux_x86(m, monkeypatch)
        driver = _rounding_driver({74880: 72000})
        calls = []

        def stuck(fd, req, arg):
            if req == serial_medium._TCSETS2:
                calls.append(serial_medium._TERMIOS2.unpack(arg)[-1])
                if len(calls) > 1:
                    raise OSError(5, "Input/output error")
            return driver(fd, req, arg)
        m._ioctl = stuck
        with pytest.raises(RuntimeError, match=r"the line runs at 72000 baud.*; the previous rate "
                                               r"could not be put back \(\[Errno 5\].*\): the "
                                               "line's rate is unknown until a client sets one"):
            m.apply_config({"baud": 74880})
        assert m.caps()["meta"]["baud"] is None and "line_baud" not in m.caps()["meta"]
        m._ioctl = driver
        m.apply_config({})
        assert m.caps()["meta"]["baud"] == 115200 and driver.state["t"][-2:] == [115200, 115200]
    finally:
        m.close()


@needs_pty
def test_a_restore_the_line_reads_back_differently_makes_the_rate_unknown_termios2(line,
                                                                                  monkeypatch):
    """The old settings were written back without an error, but the driver runs them at another
    rate: the line's rate is not the one the caps would report, so it is unknown."""
    path, _ = line
    m = SerialMedium(path, baud=115200)
    m.open()
    try:
        _as_linux_x86(m, monkeypatch)
        m._ioctl = _rounding_driver({74880: 72000, 115200: 110000})
        with pytest.raises(RuntimeError, match=r"could not be put back \(the line reads back "
                                               r"another rate\)"):
            m.apply_config({"baud": 74880})
        assert m.caps()["meta"]["baud"] is None
    finally:
        m.close()


@needs_pty
def test_a_restore_the_line_reads_back_differently_makes_the_rate_unknown_termios(line,
                                                                                 monkeypatch):
    path, _ = line
    m = _without_termios2(SerialMedium(path, baud=115200))
    m.open()
    real_get, real_set = termios.tcgetattr, termios.tcsetattr
    calls = []

    def rounds_57600_to_9600(fd):
        attrs = real_get(fd)
        if attrs[5] == termios.B57600:
            attrs[4] = attrs[5] = termios.B9600
        return attrs

    def ignores_the_restore(fd, when, attrs):
        calls.append(attrs[5])
        if len(calls) == 1:
            real_set(fd, when, attrs)           # the new rate goes on; the old one is ignored
    try:
        monkeypatch.setattr(termios, "tcgetattr", rounds_57600_to_9600)
        monkeypatch.setattr(termios, "tcsetattr", ignores_the_restore)
        with pytest.raises(RuntimeError, match="the line reads back another rate"):
            m.apply_config({"baud": 57600})
        assert m.caps()["meta"]["baud"] is None
    finally:
        monkeypatch.undo()
        m.close()
