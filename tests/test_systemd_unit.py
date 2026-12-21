"""contrib/systemd/probe-bridge@.service: a hardened, unprivileged unit that systemd accepts as is.

`systemd-analyze verify` reports a unit problem as a line of output, often with exit status 0 (an
unknown key is "ignoring"), so a clean verify is exit 0 AND no output; a planted unknown key proves
the check sees one. The shipped ExecStart names /usr/local/bin/probe-bridge, which a test machine
need not have: the unit is verified once as shipped, where the only line allowed is that missing
binary, and once with that one path pointed at a stub, where nothing at all is allowed.
"""

import pathlib
import re
import shutil
import subprocess

import pytest

from espilon_probe.bridges import cli

from _host import needs_posix_uid

ROOT = pathlib.Path(__file__).resolve().parent.parent
UNIT = ROOT / "contrib" / "systemd" / "probe-bridge@.service"
BINARY = "/usr/local/bin/probe-bridge"


def _text():
    return UNIT.read_text(encoding="utf-8")


def _settings():
    """{key: [values]} of the unit's assignments (comments and section headers dropped)."""
    out = {}
    for line in _text().splitlines():
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, _, value = line.partition("=")
        out.setdefault(key.strip(), []).append(value.strip())
    return out


def test_the_service_runs_unprivileged_and_hardened():
    s = _settings()
    assert s["User"] == ["probe"] and s["Group"] == ["probe"]
    for key, value in [("NoNewPrivileges", "yes"), ("ProtectSystem", "strict"),
                       ("ProtectHome", "yes"), ("RestrictSUIDSGID", "yes"),
                       ("CapabilityBoundingSet", "")]:
        assert s.get(key) == [value], (key, s.get(key))
    assert "PrivateDevices" not in s, "the medium is a device: it must stay visible"


@needs_posix_uid
def test_every_instance_meets_one_lock_directory_no_other_account_can_make():
    """The rc3 review (NIT): PrivateTmp= gives each instance of a template its own /tmp, so two
    instances on one device each took the lock in their own copy and both served. rc4 answered
    with the host's /tmp (PrivateTmp=no), and the rc4 review (2.6) found that a local DoS: the
    probe user's uid is public, any account could create its lock directory there first and keep
    every instance from starting. The unit keeps PrivateTmp=yes and binds one directory on /tmp for
    all instances: /run/probe-bridge, created by systemd as root, owned by probe, mode 0700, kept
    when an instance stops (another one may still hold a lock in it). Measured on systemd 252 as
    PID 1 (the lot's notes): the second instance refuses, a squatted host /tmp changes nothing."""
    s = _settings()
    assert s.get("PrivateTmp") == ["yes"], s.get("PrivateTmp")
    assert s.get("RuntimeDirectory") == ["probe-bridge"], s.get("RuntimeDirectory")
    assert s.get("RuntimeDirectoryMode") == ["0700"], s.get("RuntimeDirectoryMode")
    assert s.get("RuntimeDirectoryPreserve") == ["yes"], s.get("RuntimeDirectoryPreserve")
    assert s.get("BindPaths") == ["/run/probe-bridge:/tmp"], s.get("BindPaths")
    assert "/tmp" not in " ".join(s.get("ReadWritePaths", [])).split(), "the host's /tmp"
    assert "JoinsNamespaceOf" not in s
    assert cli._lock_dir_path("/tmp").startswith("/tmp/espilon-probe-")


# Options that give a unit a device ACL (systemd 252, systemd.exec(5) and
# systemd.resource-control(5)). With one, DevicePolicy=auto denies every device node it does not
# list: ProtectClock= implies DeviceAllow=char-rtc r, so it alone closes the serial port.
_TRUE = ("yes", "true", "on", "1")
_ACL_OPTIONS = {
    "ProtectClock": lambda v: v.lower() in _TRUE,
    "PrivateDevices": lambda v: v.lower() in _TRUE,
    "DevicePolicy": lambda v: v in ("closed", "strict"),
    "DeviceAllow": lambda v: bool(v),
}
# What a relay opens: USB serial adapters, CDC-ACM boards (ESP32-C3/C6/S3 USB), raw USB (FT232H).
_NEEDED_DEVICES = ("char-ttyUSB", "char-ttyACM", "char-usb_device")


def device_acl_problems(settings):
    """Why the unit would deny the devices a relay opens, as a list (empty: none)."""
    problems = []
    active = sorted(k for k, test in _ACL_OPTIONS.items()
                    if any(test(v) for v in settings.get(k, [])))
    if not active:
        return problems
    if any(_ACL_OPTIONS["PrivateDevices"](v) for v in settings.get("PrivateDevices", [])):
        problems.append("PrivateDevices= hides every device node")
    allowed = {}
    for value in settings.get("DeviceAllow", []):
        dev, _, mode = value.partition(" ")
        allowed[dev] = allowed.get(dev, "") + mode
    for dev in _NEEDED_DEVICES:
        if not {"r", "w"} <= set(allowed.get(dev, "")):
            problems.append(f"{', '.join(active)} sets a device ACL without DeviceAllow={dev} rw")
    return problems


def test_no_option_closes_the_devices_a_relay_opens():
    assert device_acl_problems(_settings()) == []


def test_the_device_acl_check_sees_a_planted_problem():
    s = _settings()
    assert device_acl_problems({**s, "ProtectClock": ["yes"]}), "ProtectClock implies an ACL"
    assert device_acl_problems({**s, "DevicePolicy": ["closed"]})
    assert device_acl_problems({**s, "PrivateDevices": ["true"]})
    assert device_acl_problems({**s, "DeviceAllow": ["char-ttyUSB rw"]})
    full = ["char-ttyUSB rw", "char-ttyACM rw", "char-usb_device rw"]
    assert device_acl_problems({**s, "ProtectClock": ["yes"], "DeviceAllow": full}) == []
    assert device_acl_problems({**s, "ProtectClock": ["yes"], "DeviceAllow": full[:2]})
    assert device_acl_problems({**s, "ProtectClock": ["no"]}) == []


def test_serial_access_is_granted_by_group():
    assert "dialout" in _settings()["SupplementaryGroups"][0].split()


def test_exec_start_is_a_loopback_service_of_options_probe_bridge_has(capsys):
    s = _settings()
    (exec_start,) = s["ExecStart"]
    assert exec_start.split()[0] == BINARY
    assert "--idle-timeout 0" in exec_start, "a service must not retire when idle"
    assert "--allow-remote" not in exec_start, "remote listening is the operator's explicit choice"
    defaults = dict(kv.split("=", 1) for kv in s["Environment"][0].split())
    assert defaults["LISTEN"].startswith("127.0.0.1:"), defaults
    assert s["EnvironmentFile"] == ["/etc/probe-bridge/%i.env"]
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    help_text = capsys.readouterr().out
    for option in re.findall(r"(--[a-z-]+)", exec_start):
        assert option in help_text, f"ExecStart passes {option}, which probe-bridge does not have"


def _verify(path):
    proc = subprocess.run(["systemd-analyze", "verify", str(path)], capture_output=True,
                          text=True, timeout=60)
    return proc.returncode, [line for line in (proc.stdout + proc.stderr).splitlines() if line]


needs_systemd = pytest.mark.skipif(shutil.which("systemd-analyze") is None,
                                   reason="systemd-analyze not installed")


@needs_systemd
def test_systemd_analyze_verify_is_clean(tmp_path):
    stub = tmp_path / "probe-bridge"
    stub.write_text("#!/bin/sh\n")
    stub.chmod(0o755)
    assert _text().count(BINARY) == 1, "the stub must replace the one ExecStart path, nothing else"
    for name in ("probe-bridge@.service", "probe-bridge@uart0.service"):
        unit = tmp_path / name
        unit.write_text(_text().replace(BINARY, str(stub)), encoding="utf-8")
        rc, lines = _verify(unit)
        assert rc == 0 and lines == [], (name, rc, lines)

    rc, lines = _verify(UNIT)                   # as shipped: only the absent binary may be named
    if pathlib.Path(BINARY).exists():
        assert rc == 0 and lines == [], lines
    else:
        assert lines and all(f"Command {BINARY} is not executable" in line for line in lines), lines


@needs_systemd
def test_the_verify_check_sees_a_planted_problem(tmp_path):
    stub = tmp_path / "probe-bridge"
    stub.write_text("#!/bin/sh\n")
    stub.chmod(0o755)
    unit = tmp_path / "probe-bridge@.service"
    unit.write_text(_text().replace(BINARY, str(stub)).replace(
        "NoNewPrivileges=yes", "NoNewPrivileges=yes\nNoNewPrivilege=yes"), encoding="utf-8")
    rc, lines = _verify(unit)
    assert any("NoNewPrivilege" in line for line in lines), (rc, lines)


def test_the_unit_check_does_not_send_a_usb_serial_jtag_board_through_a_reset():
    """The rc6 review (2.8): the check names an ESP32-C6 on its USB-Serial/JTAG port and said to
    press RESET to see the boot log, while the same file says such a chip re-enumerates on reset,
    which ends the bridge (exit 1, back 5 s later): followed as written, the read is cut and the
    boot log goes by with no bridge on the port. The check now says what to expect instead."""
    check = " ".join(_text().split("Checking that the service reaches the device", 1)[1]
                     .split("[Unit]", 1)[0].replace("#", " ").split())
    assert "press its RESET" not in check and "RESET button" not in check, check
    assert "re-enumerates" in check and "USB-UART adapter" in check, check
