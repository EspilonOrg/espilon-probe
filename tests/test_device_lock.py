"""One probe daemon per device, without locking other tools out of it.

The launcher finds the running daemon of a device through its registration file, in the
rendezvous directory that ESPILON_PROBE_RUNTIME or XDG_RUNTIME_DIR names. When the next command
does not find that file while the daemon lives (a `probe release` of a development build between
1.0.0rc1 and 1.0.0rc2 removed it; a cron job or `su` sees another runtime directory than the
desktop session; a hand-started daemon used another announce file), it started a second daemon on
the same line: it opened it, set its own rate under the first and took half the bytes.

Every serial bridge (the one probe starts, one run by hand, the systemd unit) now holds, for its
whole life, an exclusive flock on a lock file named after the device's real path, taken before it
opens the line, in /tmp/espilon-probe-<uid>-locks: a directory fixed per user that no environment
variable moves, so two bridges of one user meet there whatever their runtime directories. A second
bridge refuses to start in one line and never touches the line. The lock file or its directory can
still be removed under a running bridge (a temp-dir cleaner, a hand `rm`): every KEEP_INTERVAL
seconds, during a session as well as between two, the bridge takes its lock back and writes its
announce file again, and if another bridge got the lock first it ends its session and retires. The
tty itself is not locked (no TIOCEXCL): esptool still opens it.

The suite never touches the real lock directory: tests/conftest.py points LOCK_BASE at one of its
own, in this process and in every bridge it starts (tests/_lockbase/sitecustomize.py).
"""

import json
import os
import signal
import time

import pytest

from espilon_probe.backends import serial as launcher
from espilon_probe.backends.serial import SerialBackend
from espilon_probe.bridges import cli as bridge_cli

from _host import HAS_PTY, needs_posix_uid, needs_pty

if HAS_PTY:
    import termios


@pytest.fixture
def pty_line(tmp_path):
    """A pty whose slave stays open here (to read its rate), its path, and a symlink to it: the
    same device under a second spelling."""
    master, slave = os.openpty()
    path = os.ttyname(slave)
    alias = tmp_path / "by-id-usb-board"
    os.symlink(path, alias)
    yield path, str(alias), slave
    os.close(master)
    os.close(slave)


@pytest.fixture
def lock_dir(tmp_path):
    """A private directory standing in for /tmp/espilon-probe-<uid>-locks in the unit tests."""
    d = tmp_path / "locks"
    d.mkdir(mode=0o700)
    return str(d)


def _info_path(path):
    return os.path.join(launcher._runtime_dir(), f"{launcher._target_key('serial', path)}.json")


def _registration(path):
    with open(_info_path(path), encoding="utf-8") as fh:
        return json.load(fh)


@needs_pty
def test_a_second_daemon_for_the_same_device_refuses_and_never_opens_the_line(probe_runtime,
                                                                                pty_line,
                                                                                monkeypatch,
                                                                                tmp_path):
    """The second command does not find the first daemon's registration (another runtime
    directory, as a cron job has) and starts a daemon for the device under another spelling."""
    path, alias, slave = pty_line
    first = SerialBackend(path, baud=115200)
    first.open()
    first.close()
    registration = _registration(path)
    pid = registration["pid"]
    assert termios.tcgetattr(slave)[5] == termios.B115200
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(tmp_path / "elsewhere"))
    with pytest.raises(RuntimeError) as ei:
        SerialBackend(alias, baud=9600).open()
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(probe_runtime))
    msg = str(ei.value)
    # The reason first, the line to act on (the docs review v7: it came after 90 characters of
    # which-process preamble), then which bridge said it.
    assert msg == (f"{os.path.realpath(path)} is already served by another probe bridge "
                   f"(pid {pid}, started for {path!r}); stop it with `probe --backend serial "
                   f"--target {path} release`, or end pid {pid} if that finds none (the serial "
                   f"bridge for {alias!r} exited, code 1)"), msg
    # The refused daemon never opened the line: the first daemon's rate is still on it.
    assert termios.tcgetattr(slave)[5] == termios.B115200
    assert launcher.release_bridge("serial", path) is True
    second = SerialBackend(alias, baud=9600)              # the device is free again
    second.open()
    second.close()
    assert termios.tcgetattr(slave)[5] == termios.B9600


@needs_pty
def test_the_tty_itself_stays_open_to_other_tools(probe_runtime, pty_line):
    """No TIOCEXCL: while the daemon runs, another program (esptool) can open the device."""
    path, _, _ = pty_line
    b = SerialBackend(path)
    b.open()
    b.close()
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    os.close(fd)


@needs_pty
def test_the_lock_goes_with_the_daemon_however_it_dies(probe_runtime, pty_line):
    """A SIGKILLed daemon runs no cleanup; the kernel drops its flock, so the next daemon starts."""
    path, alias, _ = pty_line
    b = SerialBackend(path)
    b.open()
    b.close()
    pid = _registration(path)["pid"]
    os.unlink(_info_path(path))                         # so the next command spawns, not connects
    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                break
        except ChildProcessError:
            if not launcher._pid_alive(pid):
                break
        time.sleep(0.02)
    other = SerialBackend(alias)
    other.open()
    other.close()


@needs_pty
def test_a_lock_that_cannot_be_taken_is_an_error_not_a_pass(pty_line, lock_dir):
    """Anything but contention (here the lock path is a directory) refuses the start too: a daemon
    that cannot tell whether it is alone does not open the line."""
    path, _, _ = pty_line
    os.makedirs(bridge_cli._device_lock_path(path, lock_dir))
    with pytest.raises(RuntimeError, match=f"cannot take the lock of {os.path.realpath(path)}: "):
        bridge_cli._hold_device_lock("serial", path, lock_dir)


@needs_pty
def test_a_symlink_planted_at_the_lock_path_is_not_followed(pty_line, lock_dir, tmp_path):
    """O_NOFOLLOW: a symlink at the lock's name (planted by whoever could write there) is refused,
    never followed to lock, create or truncate a file elsewhere."""
    path, _, _ = pty_line
    elsewhere = tmp_path / "victim"
    elsewhere.write_text("keep me")
    os.symlink(elsewhere, bridge_cli._device_lock_path(path, lock_dir))
    with pytest.raises(RuntimeError, match="cannot take the lock of .*Too many levels of symbolic"):
        bridge_cli._hold_device_lock("serial", path, lock_dir)
    assert elsewhere.read_text() == "keep me"


@needs_posix_uid
def test_the_lock_dir_is_fixed_per_user_whatever_the_environment(monkeypatch, tmp_path):
    """ESPILON_PROBE_RUNTIME, XDG_RUNTIME_DIR and TMPDIR move the rendezvous directory, never the
    locks: a desktop session, a cron job and ssh (or `su` to the same user) meet on one lock.
    Checked on the path alone: creating the real directory is what this suite must never do."""
    import ast
    tree = ast.parse(open(bridge_cli.__file__, encoding="utf-8").read())
    shipped = [n.value.value for n in tree.body if isinstance(n, ast.Assign)
               and any(getattr(t, "id", None) == "LOCK_BASE" for t in n.targets)]
    assert shipped == ["/tmp"]
    expected = f"/tmp/espilon-probe-{os.getuid()}-locks"
    for name in ("ESPILON_PROBE_RUNTIME", "XDG_RUNTIME_DIR", "TMPDIR"):
        monkeypatch.setenv(name, str(tmp_path / name))
    assert bridge_cli._lock_dir_path("/tmp") == expected
    monkeypatch.setattr(bridge_cli, "LOCK_BASE", "/tmp")
    assert bridge_cli._lock_dir_path() == expected


def test_the_suite_never_reaches_the_real_lock_dir():
    """tests/conftest.py moved LOCK_BASE away from /tmp for this process (and its children)."""
    assert bridge_cli.LOCK_BASE != "/tmp"
    assert os.environ.get("PROBE_TEST_LOCK_BASE") == bridge_cli.LOCK_BASE


@needs_posix_uid
@pytest.mark.parametrize("make", ["world", "symlink", "file"])
def test_a_lock_dir_another_user_could_use_is_refused(tmp_path, make):
    target = tmp_path / f"espilon-probe-{os.getuid()}-locks"
    if make == "world":
        target.mkdir()
        os.chmod(target, 0o777)
        why, fix = "other users can enter it", f"make it private with `chmod 700 {target}`"
    elif make == "symlink":
        (tmp_path / "real").mkdir(mode=0o700)
        os.symlink(tmp_path / "real", target)
        why, fix = "it is a symlink", f"remove it with `rm {target}`"
    else:
        target.write_text("")
        why, fix = "it is not a directory", f"remove it with `rm {target}`"
    with pytest.raises(RuntimeError) as ei:
        bridge_cli._lock_dir(str(tmp_path))
    msg = str(ei.value)
    assert msg.startswith(f"refusing the lock directory {target}: ") and why in msg, msg
    assert fix in msg, msg


@needs_posix_uid
@pytest.mark.parametrize("mode", [0o700 | bit for bit in (0o040, 0o020, 0o010, 0o004, 0o002,
                                                           0o001)])
def test_any_group_or_other_permission_on_the_lock_dir_is_refused(tmp_path, mode):
    """Each of the six group and other bits alone is enough to refuse: one that lets another
    user enter the directory lets them reach a lock file in it."""
    target = tmp_path / f"espilon-probe-{os.getuid()}-locks"
    target.mkdir()
    os.chmod(target, mode)
    with pytest.raises(RuntimeError, match=f"its mode is {mode:04o}, other users can enter it"):
        bridge_cli._lock_dir(str(tmp_path))


@needs_posix_uid
def test_a_lock_dir_another_user_made_names_them_and_the_admin_fix(tmp_path, monkeypatch):
    """Under a sticky /tmp only the owner or root can remove an entry: the refusal says whose it
    is and the exact command an administrator runs, never "remove it", which the user cannot."""
    me = os.getuid()
    squatter = tmp_path / f"espilon-probe-{me + 1}-locks"
    squatter.mkdir(mode=0o700)                       # made by the real uid: "another user" below
    monkeypatch.setattr(bridge_cli.os, "getuid", lambda: me + 1)
    with pytest.raises(RuntimeError) as ei:
        bridge_cli._lock_dir(str(tmp_path))
    msg = str(ei.value)
    assert f"it belongs to {bridge_cli._user_named(me)}, not to you (uid {me + 1})" in msg, msg
    assert f"ask one to run `sudo rm -rf {squatter}`" in msg, msg
    assert "remove it with" not in msg


@needs_posix_uid
def test_a_symlink_another_user_planted_is_an_admin_fix_too(tmp_path, monkeypatch):
    me = os.getuid()
    (tmp_path / "real").mkdir(mode=0o700)
    os.symlink(tmp_path / "real", tmp_path / f"espilon-probe-{me + 1}-locks")
    monkeypatch.setattr(bridge_cli.os, "getuid", lambda: me + 1)
    with pytest.raises(RuntimeError, match="not to you .*`sudo rm -rf "):
        bridge_cli._lock_dir(str(tmp_path))


def test_the_owner_is_named_by_account_when_there_is_one():
    if not hasattr(os, "getuid"):
        pytest.skip("POSIX accounts only")
    import pwd
    assert bridge_cli._user_named(os.getuid()) == (f"user {pwd.getpwuid(os.getuid()).pw_name} "
                                                   f"(uid {os.getuid()})")
    unused = 2 ** 31 - 7
    with pytest.raises(KeyError):
        pwd.getpwuid(unused)
    assert bridge_cli._user_named(unused) == f"uid {unused}"


@needs_posix_uid
def test_the_lock_dir_is_created_private(tmp_path):
    made = bridge_cli._lock_dir(str(tmp_path))
    assert os.stat(made).st_mode & 0o777 == 0o700


@needs_pty
def test_two_runtime_directories_still_meet_on_one_lock(tmp_path, monkeypatch, pty_line):
    """The review's split: a desktop session and a cron job (two runtime directories) used to get
    one daemon each on the same device, and the second set its rate under the first."""
    path, _, slave = pty_line
    monkeypatch.setenv("ESPILON_PROBE_BRIDGE_IDLE", "10")
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(tmp_path / "desktop"))
    first = SerialBackend(path, baud=115200)
    first.open()
    first.close()
    try:
        monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(tmp_path / "cron"))
        with pytest.raises(RuntimeError, match="is already served by another probe bridge"):
            SerialBackend(path, baud=9600).open()
        assert termios.tcgetattr(slave)[5] == termios.B115200
    finally:
        monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(tmp_path / "desktop"))
        launcher.release_bridge("serial", path)


@needs_pty
def test_a_removed_lock_and_announce_file_are_put_back(probe_runtime, pty_line):
    """A cleaner removes the lock file and the whole rendezvous directory under a running daemon:
    on its next idle tick it holds its lock again and announces itself again, so the next command
    finds it instead of starting a second daemon."""
    path, _, _ = pty_line
    b = SerialBackend(path)
    b.open()
    b.close()
    pid = _registration(path)["pid"]
    lock = bridge_cli._device_lock_path(path)
    os.unlink(lock)
    import shutil
    shutil.rmtree(launcher._runtime_dir())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (os.path.exists(lock)
                                               and os.path.exists(_info_path(path))):
        time.sleep(0.05)
    assert _registration(path)["pid"] == pid
    with pytest.raises(bridge_cli.DeviceBusy, match=f"pid {pid}"):
        bridge_cli._hold_device_lock("serial", path)
    again = SerialBackend(path)
    again.open()                                    # finds the same daemon
    again.close()
    assert _registration(path)["pid"] == pid


@needs_pty
def test_a_daemon_whose_lock_was_taken_meanwhile_retires(pty_line, lock_dir):
    path, _, _ = pty_line
    mine = bridge_cli._hold_device_lock("serial", path, lock_dir)
    keeper = bridge_cli._Rendezvous(path, None, mine, lock_dir)
    assert keeper.ok()
    os.unlink(bridge_cli._device_lock_path(path, lock_dir))
    other = bridge_cli._hold_device_lock("serial", path, lock_dir)   # the newcomer
    try:
        assert keeper.ok() is False
    finally:
        keeper.close()
        os.close(other)


@needs_pty
def test_every_serial_bridge_takes_the_lock_and_other_media_none(pty_line, lock_dir):
    """A bridge run by hand or by the systemd unit (no --announce) locks the device too; the
    other media take no lock."""
    path, _, _ = pty_line
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir, announced=False)
    try:
        with pytest.raises(bridge_cli.DeviceBusy, match="started by hand or as a service"):
            bridge_cli._hold_device_lock("serial", path, lock_dir)
    finally:
        os.close(fd)
    for medium in ("socketcan", "hci", "ftdi"):
        assert bridge_cli._hold_device_lock(medium, "x", lock_dir) is None


@needs_pty
def test_the_lock_names_the_real_path_so_every_spelling_shares_it(pty_line, lock_dir):
    path, alias, _ = pty_line
    assert (bridge_cli._device_lock_path(path, lock_dir)
            == bridge_cli._device_lock_path(alias, lock_dir))
    fd = bridge_cli._hold_device_lock("serial", path, lock_dir)
    try:
        with pytest.raises(bridge_cli.DeviceBusy, match=f"started for {path!r}"):
            bridge_cli._hold_device_lock("serial", alias, lock_dir)
    finally:
        os.close(fd)
    os.close(bridge_cli._hold_device_lock("serial", alias, lock_dir))


# --- the rendezvous key: every spelling of the device finds the same daemon ------------------------

@needs_pty
def test_a_symlink_spelling_keys_the_same_daemon_at_the_launcher(pty_line):
    """docs/hardware/serial.md: /dev/serial/by-id/... and the /dev/ttyUSB0 it names are the same
    bridge, whoever calls the launcher (not only the backend, which resolves the path itself)."""
    path, alias, _ = pty_line
    assert launcher._target_key("serial", alias) == launcher._target_key("serial", path)
    assert launcher._target_key("socketcan", "can0") != launcher._target_key("socketcan", "vcan0")


@needs_pty
def test_release_by_a_symlink_spelling_stops_the_daemon_and_keeps_nothing_stale(probe_runtime,
                                                                                pty_line):
    path, alias, _ = pty_line
    b = SerialBackend(path)
    b.open()
    b.close()
    pid = _registration(path)["pid"]
    assert launcher.release_bridge("serial", alias) is True
    assert not launcher._pid_alive(pid)
