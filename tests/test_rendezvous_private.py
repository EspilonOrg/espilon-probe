"""Nobody else decides which bridge `probe --backend serial|socketcan|hci|ftdi` connects to.

The launcher finds its daemon through a rendezvous file ({port, pid}) in a runtime directory.
Whoever can write that file points the client at a port of their choice. The review's repro: with
XDG_RUNTIME_DIR unset the directory was /tmp/espilon-probe, which another user could create first,
world-writable, and fill with a file naming their own bridge and pid 1 (alive, so trusted). Now:
under a shared temp dir the name carries the uid, a directory that is a symlink, someone else's, or
open to other users is refused loudly, a pid this user cannot signal is never taken for our daemon,
and the rendezvous file is written 0600.
"""

import json
import os
import socket
import stat
import tempfile

import pytest

from espilon_probe.backends import serial as launcher
from espilon_probe.bridges import cli as bridge_cli
from espilon_probe.core.errors import ProbeError

from _host import needs_windows

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and modes (Windows: "
                                                            "its owner and ACL check, below)")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("ESPILON_PROBE_RUNTIME", str(tmp_path))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    return tmp_path / "espilon-probe"


@posix_only
def test_a_shared_temp_dir_gets_a_per_user_name(tmp_path, monkeypatch):
    monkeypatch.delenv("ESPILON_PROBE_RUNTIME", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    path = launcher._runtime_dir()
    assert path == str(tmp_path / f"espilon-probe-{os.getuid()}")
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o700


@posix_only
def test_a_directory_others_can_enter_is_refused(runtime):
    runtime.mkdir(mode=0o700)
    os.chmod(runtime, 0o777)                      # what the attacker of the repro pre-created
    with pytest.raises(ProbeError, match="its mode is 0777: other users can enter it"):
        launcher._runtime_dir()


@posix_only
def test_a_symlinked_directory_is_refused(runtime, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    os.symlink(elsewhere, runtime)
    with pytest.raises(ProbeError, match="it is a symlink"):
        launcher._runtime_dir()


@posix_only
def test_a_directory_of_another_user_is_refused(runtime, monkeypatch):
    runtime.mkdir(mode=0o700)
    real = os.getuid()
    monkeypatch.setattr(launcher.os, "getuid", lambda: real + 1)
    with pytest.raises(ProbeError, match=f"belongs to uid {real}"):
        launcher._runtime_dir()


@posix_only
@pytest.mark.skipif(os.name == "posix" and os.geteuid() == 0, reason="root can signal any pid")
def test_a_planted_registration_with_a_pid_not_ours_is_stale(runtime):
    """The repro's plant: a rendezvous naming an attacker's listening port and pid 1 (alive, not
    ours). It is stale, removed, and the attacker's port is never handed to the client."""
    attacker = socket.socket()
    attacker.bind(("127.0.0.1", 0))
    attacker.listen(1)
    try:
        info = os.path.join(launcher._runtime_dir(), "planted.json")
        with open(info, "w", encoding="utf-8") as fh:
            json.dump({"port": attacker.getsockname()[1], "pid": 1}, fh)
        assert launcher._pid_alive(1) is False
        assert launcher._connect_existing(info) is None
        assert not os.path.exists(info)
    finally:
        attacker.close()


@posix_only
def test_the_rendezvous_file_is_written_0600(tmp_path):
    path = str(tmp_path / "x.json")
    old = os.umask(0)
    try:
        bridge_cli._write_announce(path, 41000, "ab" * 16)
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
    info = json.loads(open(path, encoding="utf-8").read())
    assert info["port"] == 41000 and info["token"] == "ab" * 16


# --- Windows: an explicit runtime dir must be this user's alone (the re-review of cd3f90e) -----------

def _sid(*parts):
    """S-1-<authority>-<sub>... as the binary SID Windows stores."""
    authority, subs = parts[0], parts[1:]
    return (bytes([1, len(subs)]) + authority.to_bytes(6, "big")
            + b"".join(s.to_bytes(4, "little") for s in subs))


ME = "S-1-5-21-1-2-3-1001"
ME_BIN = _sid(5, 21, 1, 2, 3, 1001)
OTHER_BIN = _sid(5, 21, 1, 2, 3, 1002)


def _ace(kind, mask, sid, flags=0):
    body = mask.to_bytes(4, "little") + sid
    return bytes([kind, flags]) + (4 + len(body)).to_bytes(2, "little") + body


def _acl(*aces):
    body = b"".join(aces)
    return bytes([2, 0]) + (8 + len(body)).to_bytes(2, "little") + len(aces).to_bytes(2, "little") \
        + b"\0\0" + body


FULL = 0x001F01FF
MODIFY = 0x001301BF
READ_EXECUTE = 0x001200A9
TRAVERSE_ONLY = 0x00100020
TRUSTED = set(launcher._TRUSTED_SIDS) | {ME}


def test_a_binary_sid_reads_as_text():
    assert launcher._sid_text(_sid(5, 18)) == "S-1-5-18"
    assert launcher._sid_text(ME_BIN) == ME
    assert launcher._sid_text(_sid(1, 0)) == "S-1-1-0"
    for bad in (b"", b"\x02\x01" + b"\0" * 10, _sid(5, 21, 1)[:-2]):
        assert launcher._sid_text(bad) is None


def test_the_profile_default_access_list_is_accepted():
    acl = _acl(_ace(0, FULL, _sid(5, 18)), _ace(0, FULL, _sid(5, 32, 544)), _ace(0, FULL, ME_BIN),
               _ace(0, FULL, _sid(3, 0), flags=0x0B),            # CREATOR OWNER, inherit-only
               _ace(0, TRAVERSE_ONLY, _sid(1, 0)),               # everyone may only traverse
               _ace(1, FULL, OTHER_BIN))                         # a deny entry restricts
    assert launcher._dacl_problem(acl, TRUSTED) is None


@pytest.mark.parametrize("acl,why", [
    (None, "no access list at all"),
    (_acl(_ace(0, FULL, ME_BIN), _ace(0, MODIFY, _sid(5, 11))), "gives S-1-5-11 access"),
    (_acl(_ace(0, READ_EXECUTE, _sid(5, 32, 545))), "gives S-1-5-32-545 access"),   # Users read
    (_acl(_ace(0, MODIFY, OTHER_BIN, flags=0x0B)), "gives S-1-5-21-1-2-3-1002 access"),
    (_acl(_ace(0, 0x80000000, _sid(1, 0))), "gives S-1-1-0 access"),                # GENERIC_READ
    (_acl(_ace(5, FULL, ME_BIN)), "an entry of a kind this check does not read (5)"),
    (_acl(_ace(0, FULL, ME_BIN))[:-3], "cannot be read"),
    (b"\x02\x00", "cannot be read"),
])
def test_an_access_list_open_to_another_account_is_refused(acl, why):
    assert why in (launcher._dacl_problem(acl, TRUSTED) or ""), launcher._dacl_problem(acl, TRUSTED)


class _FakeSecurity:
    """advapi32/kernel32 stand-ins: GetNamedSecurityInfoW hands back pointers to real memory."""

    def __init__(self, owner, acl, err=0):
        import ctypes
        self.owner = ctypes.create_string_buffer(owner, len(owner)) if owner else None
        self.acl = ctypes.create_string_buffer(acl, len(acl)) if acl is not None else None
        self.err, self.freed = err, []

    def GetNamedSecurityInfoW(self, path, kind, info, owner, group, dacl, sacl, sd):
        import ctypes
        assert (kind, info) == (1, 0x5)
        if self.owner is not None:
            owner._obj.value = ctypes.addressof(self.owner)
        if self.acl is not None:
            dacl._obj.value = ctypes.addressof(self.acl)
        sd._obj.value = 0x1000
        return self.err

    def LocalFree(self, p):
        self.freed.append(p.value)


@pytest.mark.parametrize("owner,acl,why", [
    (ME_BIN, _acl(_ace(0, FULL, ME_BIN)), None),
    (OTHER_BIN, _acl(_ace(0, FULL, ME_BIN)), "it belongs to S-1-5-21-1-2-3-1002, not to you"),
    (ME_BIN, _acl(_ace(0, MODIFY, _sid(5, 11))), "gives S-1-5-11 access"),
    (ME_BIN, None, "no access list at all"),
])
def test_the_windows_check_reads_owner_and_access_list(monkeypatch, owner, acl, why):
    monkeypatch.setattr(launcher, "_windows_sid", lambda info_class=1: ME)
    fake = _FakeSecurity(owner, acl)
    if why is None:
        launcher._check_private_windows("C:\\rt\\espilon-probe", advapi32=fake, kernel32=fake)
    else:
        with pytest.raises(ProbeError, match=f"refusing the rendezvous directory .*{why}"):
            launcher._check_private_windows("C:\\rt\\espilon-probe", advapi32=fake, kernel32=fake)
    assert fake.freed == [0x1000]


def test_an_unreadable_descriptor_is_refused(monkeypatch):
    monkeypatch.setattr(launcher, "_windows_sid", lambda info_class=1: ME)
    with pytest.raises(ProbeError, match=r"cannot be read \(error 5\)"):
        launcher._check_private_windows("C:\\rt", advapi32=_FakeSecurity(None, None, err=5),
                                        kernel32=_FakeSecurity(None, None))


def test_an_elevated_admins_directory_is_its_own(monkeypatch):
    """An elevated administrator's new directories are owned by the Administrators group (the
    token's default owner), not by the user: still this user's."""
    monkeypatch.setattr(launcher, "_windows_sid",
                        lambda info_class=1: "S-1-5-32-544" if info_class == 4 else ME)
    fake = _FakeSecurity(_sid(5, 32, 544), _acl(_ace(0, FULL, _sid(5, 32, 544))))
    launcher._check_private_windows("C:\\rt", advapi32=fake, kernel32=fake)



@needs_windows
def test_windows_accepts_a_runtime_dir_of_its_own(runtime):
    assert launcher._runtime_dir() == str(runtime)


@needs_windows
def test_windows_refuses_a_runtime_dir_everyone_can_write(runtime):
    import subprocess
    runtime.mkdir()
    subprocess.run(["icacls", str(runtime), "/grant", "*S-1-1-0:(OI)(CI)M"], check=True,
                   capture_output=True)
    with pytest.raises(ProbeError, match="gives S-1-1-0 access"):
        launcher._runtime_dir()
