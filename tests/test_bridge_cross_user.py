"""Another user of the machine cannot drive a bridge `probe` started for you.

The repro of the review, extended to its real setting: a second local account finds the loopback
port of my daemon the way an attacker does (/proc/net/tcp is world-readable and lists every
listening socket with its owner's uid), connects, and sends the HELLO every v1 client sends. It
must be refused with the token refusal, the line must not move (no byte reaches the device, the
line rate is not changed by its `config`), and my own next command must still work. The attacker
is tests/_cross_user_attacker.py, a module the child imports with nothing but the package.

The boundary test needs root, to run a child as a second uid (`nobody`). CI runs this file
under sudo and fails on a skip (.github/workflows/ci.yml, job vcan). Without root it skips with
the reason, and the same attacker code runs as the same user instead, which proves the discovery
and the refusal but not the boundary. Linux only: /proc/net/tcp, a pty, termios.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading

import pytest

from espilon_probe.backends.serial import SerialBackend
from espilon_probe.bridges.server import BridgeServer
from espilon_probe.core import wire

from _cross_user_attacker import PAYLOAD, attack
from _host import HAS_PTY

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")

linux_pty = pytest.mark.skipif(
    not (HAS_PTY and os.path.exists("/proc/net/tcp")),
    reason="needs /proc/net/tcp and a pty (Linux)")


def _nobody():
    try:
        import pwd
        return pwd.getpwnam("nobody")
    except (ImportError, KeyError):
        return None


needs_root = pytest.mark.skipif(
    not (hasattr(os, "geteuid") and os.geteuid() == 0 and _nobody() is not None),
    reason="needs root to run a child as a second uid (nobody); CI runs this file under sudo")


def _others_can_enter(path: str) -> bool:
    """Whether a user with no other claim (the "other" class) can traverse every directory down to
    `path`, `path` included."""
    p = os.path.realpath(path)
    while True:
        if not os.stat(p).st_mode & stat.S_IXOTH:
            return False
        parent = os.path.dirname(p)
        if parent == p:
            return True
        p = parent


@pytest.fixture
def readable_dir():
    """A fresh directory of the system temp dir that every user can enter and read, and only this
    (root) user can write. tmp_path will not do: pytest keeps it under a 0700 directory."""
    top = tempfile.mkdtemp(prefix="probe-cross-user-")
    try:
        os.chmod(top, 0o755)
        assert _others_can_enter(top), (
            f"{top}: another user cannot reach the system temp dir (TMPDIR?), so the child run as "
            "nobody could import nothing from it")
        yield top
    finally:
        shutil.rmtree(top, ignore_errors=True)


@pytest.fixture
def runtime_others_can_enter(readable_dir, probe_runtime, monkeypatch):
    """The launcher's rendezvous under a base every user can traverse, as a shared /tmp is: what
    keeps another user out of the announce file is then the launcher's own doing (its 0700
    espilon-probe directory, the 0600 file), not the 0700 pytest directory tmp_path sits in.
    Listed after `readable_dir`, so the probe_runtime teardown retires the daemon (through the
    symlink below) before the directory is removed."""
    base = os.path.join(readable_dir, "runtime")
    os.mkdir(base)
    os.chmod(base, 0o755)
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", base)
    probe_runtime.mkdir()
    os.symlink(os.path.join(base, "espilon-probe"), probe_runtime / "espilon-probe")
    return base


def _as_other_user(readable_dir: str, fn, *args) -> dict:
    """Run `fn(*args)` (a function of tests/_cross_user_attacker.py) in a new process running as
    `nobody`; return its result. A new interpreter, not a fork: this test process runs bridge
    threads. The child imports a copy of the package and of the attacker module made in
    `readable_dir`, never the checkout: nobody may not be able to enter the directory the checkout
    is in (on the hosted runners it sits under a 0750 home). A child that fails fails the test,
    with its error: it never reads as a refusal."""
    code_dir = os.path.join(readable_dir, "code")
    if not os.path.isdir(code_dir):
        shutil.copytree(os.path.join(SRC, "espilon_probe"), os.path.join(code_dir, "espilon_probe"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(HERE, "_cross_user_attacker.py"), code_dir)
        for folder, _, names in os.walk(code_dir):
            os.chmod(folder, 0o755)
            for name in names:
                os.chmod(os.path.join(folder, name), 0o644)
    nobody = _nobody()
    code = ("import json, sys; sys.path[:0] = [sys.argv[1]]; import _cross_user_attacker as a; "
            "print(json.dumps(getattr(a, sys.argv[2])(*json.loads(sys.argv[3]))))")
    try:
        r = subprocess.run([sys.executable, "-c", code, code_dir, fn.__name__, json.dumps(args)],
                           user=nobody.pw_uid, group=nobody.pw_gid, extra_groups=[],
                           capture_output=True, text=True, timeout=60, cwd="/")
    except OSError as e:                # nobody cannot even run this interpreter
        pytest.fail(f"the child could not start as nobody ({sys.executable}): {e}")
    if r.returncode != 0:
        pytest.fail(f"the child run as nobody failed (exit {r.returncode}):\n{r.stderr[-2000:]}")
    return json.loads(r.stdout)


def _line_rate(fd: int):
    import termios
    attrs = termios.tcgetattr(fd)
    return attrs[4], attrs[5]


def _pending(fd: int) -> bytes:
    import select
    data = b""
    while select.select([fd], [], [], 0.5)[0]:
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        data += chunk
    return data


def _daemon(probe_runtime, path: str):
    """Start my daemon through the launcher, at 9600 baud (so a HELLO applying 115200 shows)."""
    b = SerialBackend(path, baud=9600)
    b.open()
    b.close()
    infos = list((probe_runtime / "espilon-probe").glob("*.json"))
    assert len(infos) == 1, infos
    return str(infos[0]), json.loads(infos[0].read_text(encoding="utf-8"))


def _refused(result: dict) -> None:
    assert result["port_found"], result
    assert result["replies"] == [[wire.error(wire.TOKEN_REFUSAL), True]] * 3, result


def _my_read_still_works(path: str, master: int) -> None:
    os.write(master, b"still mine\r\n")
    r = subprocess.run([sys.executable, "-c", "import sys; from espilon_probe.cli import main; "
                        "sys.exit(main(sys.argv[1:]))", "--backend", "serial", "--target", path,
                        "--baud", "9600", "uart", "read", "-t", "1"],
                       capture_output=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": SRC})
    assert r.returncode == 0 and b"still mine" in r.stdout, (r.returncode, r.stdout, r.stderr)


@linux_pty
@needs_root
def test_another_user_reaching_the_port_gets_nothing(readable_dir, runtime_others_can_enter,
                                                     probe_runtime):
    import termios
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        announce, info = _daemon(probe_runtime, path)
        announce = os.path.realpath(announce)       # the path any user would try, not tmp_path's
        assert os.path.dirname(os.path.dirname(announce)) == os.path.realpath(
            runtime_others_can_enter), announce
        assert _others_can_enter(runtime_others_can_enter)
        _pending(master)
        assert _line_rate(master) == (termios.B9600, termios.B9600)
        result = _as_other_user(readable_dir, attack, os.getuid(), info["port"], announce)
        assert result["uid"] == _nobody().pw_uid, result
        # Refused by what the launcher made (the negative proof below reads a file there that is
        # left readable): the base above it lets every user through.
        assert result["announce"] == "PermissionError", result
        _refused(result)
        assert _pending(master) == b""                                   # no byte reached the line
        assert _line_rate(master) == (termios.B9600, termios.B9600)      # its config never applied
        _my_read_still_works(path, master)
    finally:
        os.close(master)


class _Spy:
    shape = "stream"

    def __init__(self):
        self.calls = []

    def apply_config(self, config):
        self.calls.append("apply_config")

    def caps(self):
        return {"protocol": "uart", "channels": [], "verbs": ["scan", "uart"], "shape": "stream",
                "meta": {}}


@linux_pty
@needs_root
def test_negative_proof_the_same_attacker_is_served_by_an_open_bridge(readable_dir):
    """Against a bridge that requires no token, the very same child is welcomed: the test above
    detects an open bridge, it does not pass for want of a connection. And a file left readable
    where the launcher puts its rendezvous is read: the test above detects an announce file
    another user can read, it does not pass for want of a path that user can reach."""
    base = os.path.join(readable_dir, "runtime", "espilon-probe")
    os.makedirs(base)
    for folder in (os.path.dirname(base), base):
        os.chmod(folder, 0o755)
    left_open = os.path.join(base, "left-open.json")
    with open(left_open, "w", encoding="utf-8") as fh:
        fh.write('{"port": 1}')
    os.chmod(left_open, 0o644)
    srv = BridgeServer(_Spy(), "127.0.0.1", 0)
    port = srv.bind()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        result = _as_other_user(readable_dir, attack, os.getuid(), port, left_open)
    finally:
        srv.close()
    assert result["uid"] == _nobody().pw_uid, result
    assert result["announce"] == 'read: {"port": 1}', result
    assert result["port_found"], result
    assert result["replies"][0] == ["welcome"], result


@linux_pty
def test_same_user_attacker_code_without_the_announce_file_is_refused(probe_runtime):
    """The same attacker, run as this user (no root needed): it finds the port in /proc/net/tcp
    and is refused, the line does not move. This proves the discovery and the refusal; the
    boundary between two uids is the root test above."""
    import termios
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        announce, info = _daemon(probe_runtime, path)
        _pending(master)
        result = attack(os.getuid(), info["port"], "/nonexistent/announce.json")
        _refused(result)
        assert _pending(master) == b""
        assert _line_rate(master) == (termios.B9600, termios.B9600)
        _my_read_still_works(path, master)
    finally:
        os.close(master)


@linux_pty
def test_negative_proof_same_user_attacker_drives_an_open_bridge(probe_runtime, monkeypatch):
    """With the daemon's check disabled (no token passed to its server), the same attacker is
    served and its payload reaches the line: the refusal above is the token's doing."""
    import termios
    from espilon_probe.backends import serial as launcher
    wrapper = probe_runtime.parent / "no_token_bridge.py"
    wrapper.write_text(
        "import sys\n"
        "from espilon_probe.bridges import cli\n"
        "real = cli.BridgeServer\n"
        "cli.BridgeServer = lambda *a, token=None, **k: real(*a, **k)\n"
        "raise SystemExit(cli.main(sys.argv[1:]))\n")
    real_popen = launcher.subprocess.Popen

    def popen(cmd, *a, **k):
        if cmd[1:3] == ["-m", "espilon_probe.bridges"]:
            cmd = [cmd[0], str(wrapper)] + cmd[3:]
        return real_popen(cmd, *a, **k)

    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    master, slave = os.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    try:
        _, info = _daemon(probe_runtime, path)
        _pending(master)
        result = attack(os.getuid(), info["port"], "/nonexistent/announce.json")
        assert result["port_found"] and result["replies"][0] == ["welcome"], result
        assert PAYLOAD in _pending(master)
        assert _line_rate(master) == (termios.B115200, termios.B115200)   # its config applied
    finally:
        os.close(master)
