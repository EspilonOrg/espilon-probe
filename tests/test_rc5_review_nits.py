"""Client NITs of the rc5 review and of the eighth docs review, outside the bridge and the
stream code, each pinned.

- A target under --backend serial that is still a path in the current directory: an IPv6 address
  with a zone id (`[fe80::1%eth0]:5555`) and an ssh-style `user@host:22`.
- A blank $ESP_PROBE answered "tcp://host:port" and "tcp://HOST:PORT" in one line.

(The build NITs are in tests/test_source_date_epoch.py: a subdirectory, a checkout git refuses, a
SOURCE_DATE_EPOCH that is not a unix time; the session-stopping KeyboardInterrupt in
tests/test_bridge_sigint.py.) Each test was seen red on 31d1642.
"""

import os

import pytest

from espilon_probe import cli
from espilon_probe.backends.virtual import VirtualBackend
from espilon_probe.core import platforms


def _usage(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    return capsys.readouterr().err.strip()


@pytest.mark.parametrize("target", ["[fe80::1%eth0]:5555", "[fe80::1%25]:41000 "])
def test_an_ipv6_address_with_a_zone_id_is_refused_under_the_serial_backend(capsys, target,
                                                                           linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err.startswith(f"probe: '{target}' looks like a network address (HOST:PORT)"), err
    assert os.getcwd() not in err


@pytest.mark.parametrize("target", ["user@host:22", "pi@10.0.0.7:41000", " me@lab:5555"])
def test_an_ssh_style_address_is_refused_and_told_to_drop_the_user(capsys, target, linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err.startswith(f"probe: '{target}' looks like an ssh address (USER@HOST:PORT)"), err
    assert "--target tcp://HOST:PORT, with no user" in err and f"--target ./{target}" in err
    assert os.getcwd() not in err and err.count("\n") == 0


@pytest.mark.parametrize("path", ["./user@host:22", "/dev/serial/by-path/pci-0:1.0-usb-0:1:1.0",
                                  "./[fe80::1%eth0]:5555"])
def test_a_path_with_a_separator_is_still_a_path(path):
    assert platforms.serial_target(path, "posix") == os.path.realpath(path)


def test_a_blank_esp_probe_names_the_endpoint_in_one_casing():
    with pytest.raises(RuntimeError) as ei:
        VirtualBackend(" ")._endpoint()
    msg = str(ei.value)
    assert "the target is empty" in msg and "tcp://host:port" in msg, msg
    assert "HOST:PORT" not in msg, msg
