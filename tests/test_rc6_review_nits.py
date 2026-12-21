"""NITs of the rc6 review (section 1 and 2.5), each pinned.

- Under --backend serial, `pi@raspberrypi` (an ssh login with no port, the likelier typo),
  `user@.host:22` and `[fe80::1%]:5555` (an empty zone id) were still a file of the current
  directory; they are refused with the hint, as `user@host:22` and `[fe80::1%eth0]:5555` are.
- `make build` took any string of digits as SOURCE_DATE_EPOCH: a time past 2107 (or before 1980)
  built the sdist, then the wheel backend failed on a date a zip cannot hold, leaving a lone sdist.
- The launcher's open error named the path three times: the bridge's line, the OS error's own
  copy of the file name, and the launcher's "(the serial bridge for ... exited)".
- scripts/reproducible_wheel.py promised one line and exit 1 on what it refuses, but a wheel whose
  data was damaged ended its self-check on a traceback (BadZipFile, zlib.error,
  NotImplementedError); and no test had a group-only execute bit.

Each test was seen red on 16dd123. The SOURCE_DATE_EPOCH ceiling moved down to the gzip's in
1.0.0rc8 (the rc7 review, 7): those tests were seen red on 8ac7b85.
"""

import os
import pathlib
import shutil
import stat
import struct
import subprocess
import sys
import zipfile

import pytest

from espilon_probe import cli
from espilon_probe.backends import serial as launcher
from espilon_probe.core import platforms

from test_reproducible_wheel import MEMBERS, _wheel, rw

from _host import needs_posix_uid

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")


def _usage(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    return capsys.readouterr().err.strip()


# --- serial targets that are network addresses ---------------------------------------------------

@pytest.mark.parametrize("target", ["pi@raspberrypi", "root@10.0.0.1", "me@[::1]",
                                    "user@.host:22", " pi@raspberrypi "])
def test_an_ssh_login_with_or_without_a_port_is_refused(capsys, target, linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err.startswith(f"probe: '{target}' looks like an ssh address (USER@HOST"), err
    assert "--target tcp://HOST:PORT, with no user" in err and f"--target ./{target}" in err
    assert os.getcwd() not in err and err.count("\n") == 0


@pytest.mark.parametrize("target", ["[fe80::1%]:5555", "[::1%]:41000"])
def test_an_ipv6_address_with_an_empty_zone_id_is_refused(capsys, target, linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err.startswith(f"probe: '{target}' looks like a network address (HOST:PORT)"), err
    assert os.getcwd() not in err


@pytest.mark.parametrize("path", ["./pi@raspberrypi", "/dev/serial/by-id/usb-me@lab",
                                  "./[fe80::1%]:5555"])
def test_a_path_with_a_separator_is_still_a_path(path):
    assert platforms.serial_target(path, "posix") == os.path.realpath(path)


def test_the_same_refusal_on_windows():
    with pytest.raises(ValueError, match="looks like an ssh address"):
        platforms.serial_target("pi@raspberrypi", "nt")


# --- SOURCE_DATE_EPOCH: the dates a zip can hold -------------------------------------------------

def _make_build(tmp_path, sde):
    shutil.copy(ROOT / "Makefile", tmp_path / "Makefile")
    log = tmp_path / "calls.log"
    fake = tmp_path / "python"
    fake.write_text(f'#!/bin/sh\necho "$SOURCE_DATE_EPOCH $*" >> "{log}"\nexit 0\n',
                    encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    r = subprocess.run(["make", "build", f"PYTHON={fake}"], cwd=tmp_path,
                       env={**os.environ, "SOURCE_DATE_EPOCH": sde},
                       capture_output=True, text=True, timeout=60)
    return r, (log.read_text(encoding="utf-8") if log.exists() else "")


needs_make = pytest.mark.skipif(os.name != "posix" or shutil.which("make") is None,
                                reason="needs make")


@needs_make
@pytest.mark.parametrize("sde", ["4294967296", "4354819199", "4354819200",
                                 "99999999999999999999", "315532799", "0",
                                 "00000000001700000000"])
def test_make_build_refuses_a_time_a_zip_or_a_gzip_cannot_hold(tmp_path, sde):
    r, calls = _make_build(tmp_path, sde)
    assert r.returncode != 0, r.stdout + r.stderr
    assert (f"SOURCE_DATE_EPOCH must be a unix time from 1980 to 2106 (what a zip and a gzip "
            f"header can hold), not '{sde}'") in r.stderr, r.stderr
    assert "-m build" not in calls, calls
    assert not (tmp_path / "dist").exists()


@needs_make
@pytest.mark.parametrize("sde", ["315532800", "4294967295", "1766188800"])
def test_make_build_takes_the_ends_of_the_range(tmp_path, sde):
    # A stand-in python: this sees the Makefile's bound only. That the real build chain honours
    # the upper end is `make check`'s real build (scripts/check_sde_range.py).
    r, calls = _make_build(tmp_path, sde)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"{sde} -m build" in calls, calls


def test_the_range_is_the_one_a_zip_and_a_gzip_can_hold(tmp_path):
    """The low end is the first second zipfile accepts (1980, UTC); the high end the last a gzip
    header's 32-bit mtime holds (2106-02-07), which a zip holds too (its dates end in 2107). The
    rc7 review: the high end was the zip's, and a build past the gzip's died in the sdist's
    normalisation with both artifacts left in dist/."""
    import calendar
    import gzip
    import io
    assert calendar.timegm((1980, 1, 1, 0, 0, 0)) == 315532800
    assert calendar.timegm((2106, 2, 7, 6, 28, 15)) == 4294967295 == 2 ** 32 - 1
    with gzip.GzipFile(fileobj=io.BytesIO(), mode="wb", mtime=4294967295):
        pass
    with pytest.raises(struct.error):
        with gzip.GzipFile(fileobj=io.BytesIO(), mode="wb", mtime=4294967296):
            pass
    with zipfile.ZipFile(tmp_path / "z.zip", "w") as zf:
        zf.writestr(zipfile.ZipInfo("a", date_time=(2106, 2, 7, 6, 28, 14)), b"")


def test_the_sdist_normaliser_refuses_a_time_past_the_gzip_in_one_line(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "reproducible_sdist", pathlib.Path(__file__).resolve().parent.parent / "scripts"
        / "reproducible_sdist.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "4294967295")
    assert mod.epoch() == 4294967295
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "4294967296")
    with pytest.raises(SystemExit) as ei:
        mod.epoch()
    assert str(ei.value) == ("reproducible_sdist: SOURCE_DATE_EPOCH 4294967296 is past what a "
                             "gzip header can hold (4294967295, 2106-02-07)")


def test_make_check_builds_at_the_ceiling_for_real():
    """`make check` (CI, release.yml, RELEASING.md) runs the real build at the ceiling and one past
    it; the stand-in python above cannot."""
    root = pathlib.Path(__file__).resolve().parent.parent
    make = (root / "Makefile").read_text(encoding="utf-8")
    check = make.split("\ncheck: build\n", 1)[1].split("\n\n", 1)[0]
    assert "scripts/check_sde_range.py" in check, check
    mod = (root / "scripts" / "check_sde_range.py").read_text(encoding="utf-8")
    assert "CEILING = 4294967295" in mod
    assert "-le 4294967295 ]" in make


# --- the launcher's open error names the path once -----------------------------------------------

@needs_posix_uid
def test_a_device_that_cannot_be_opened_is_named_once(probe_runtime, tmp_path):
    absent = str(tmp_path / "no-such-tty")
    with pytest.raises(RuntimeError) as ei:
        launcher.SerialBackend(absent).open()
    msg = str(ei.value)
    assert msg.count(absent) == 1, msg
    assert msg == (f"cannot open serial endpoint {absent!r}: [Errno 2] No such file or directory "
                   f"(the serial bridge exited, code 1)"), msg


def test_the_launcher_names_the_bridge_only_when_its_line_does_not(monkeypatch, tmp_path):
    class _Exited:
        returncode = 1

        def __init__(self, cmd, stdout, stderr, **kw):
            stderr.write(self.line)
            stderr.flush()

        def poll(self):
            return 1

    for line, want in [
            (b"probe-bridge: cannot open serial endpoint 'COM9': no such port\n",
             "cannot open serial endpoint 'COM9': no such port (the serial bridge exited, code 1)"),
            (b"probe-bridge: no permission\n",
             "no permission (the serial bridge for 'COM9' exited, code 1)")]:
        monkeypatch.setattr(launcher.subprocess, "Popen",
                            type("P", (_Exited,), {"line": line}))
        with pytest.raises(RuntimeError) as ei:
            launcher._spawn_daemon("serial", "COM9", 115200, str(tmp_path / "r.json"))
        assert str(ei.value) == want


# --- reproducible_wheel.py: one line, whatever the damage ----------------------------------------

def _damaged_data(tmp_path):
    """A wheel whose first member's compressed bytes are flipped: its headers are intact, so the
    rewrite goes through, and the self-check reads damaged data back."""
    path = _wheel(tmp_path / "d.whl", False)
    data = bytearray(pathlib.Path(path).read_bytes())
    with zipfile.ZipFile(path) as zf:
        info = zf.infolist()[0]
    start = info.header_offset + 30 + len(info.filename.encode())
    for i in range(start, start + info.compress_size):
        data[i] ^= 0x55
    pathlib.Path(path).write_bytes(bytes(data))
    return path, bytes(data)


def _unknown_method(tmp_path):
    """A wheel whose first member says compression method 99, in both headers."""
    path = _wheel(tmp_path / "m.whl", False)
    data = bytearray(pathlib.Path(path).read_bytes())
    with zipfile.ZipFile(path) as zf:
        info = zf.infolist()[0]
    data[info.header_offset + 8:info.header_offset + 10] = (99).to_bytes(2, "little")
    cd = int.from_bytes(data[-6:-2], "little")
    data[cd + 10:cd + 12] = (99).to_bytes(2, "little")
    pathlib.Path(path).write_bytes(bytes(data))
    return path, bytes(data)


@pytest.mark.parametrize("make", [_damaged_data, _unknown_method])
def test_a_wheel_it_cannot_read_back_is_refused_in_one_line(tmp_path, make):
    path, before = make(tmp_path)
    with pytest.raises(SystemExit) as ei:
        rw.normalise(path)
    msg = str(ei.value.code)
    assert msg.startswith(f"reproducible_wheel: {path}: cannot read it back as a zip ("), msg
    assert "\n" not in msg
    assert pathlib.Path(path).read_bytes() == before            # left as it was
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "reproducible_wheel.py"), path],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "Traceback" not in r.stderr, r.stderr
    assert r.stderr.count("\n") == 1 and r.stdout == "", (r.stdout, r.stderr)


def test_a_missing_wheel_is_one_line(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "reproducible_wheel.py"),
                        str(tmp_path / "absent.whl")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "Traceback" not in r.stderr, r.stderr
    assert r.stderr.count("\n") == 1, r.stderr


@pytest.mark.parametrize("bits", [0o010, 0o001])
def test_any_execute_bit_makes_0755(tmp_path, bits):
    """The rule the docstring states, `0755 when any execute bit is set` (rc6 review, mutant
    `rwexecowner`, which read the owner's bit only)."""
    members = MEMBERS + [("pkg/tool", b"#!/bin/sh\n", 0o644 | bits)]
    path = _wheel(tmp_path / "x.whl", False, members)
    rw.normalise(path)
    with zipfile.ZipFile(path) as zf:
        assert zf.getinfo("pkg/tool").external_attr >> 16 == stat.S_IFREG | 0o755
