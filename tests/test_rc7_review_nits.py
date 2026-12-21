"""NITs of the rc7 review, each pinned.

- Under --backend serial, the scp form of a remote device, `user@host:/dev/ttyUSB0` (the likeliest
  "remote serial" typo of all), has a separator, so it was resolved as a file of the current
  directory: a bridge was spawned on `<cwd>/user@host:/dev/ttyUSB0` and the user read that it could
  not be opened. It is refused with the ssh address hint, as `pi@raspberrypi` and `user@host:22`
  are; a path whose first separator comes before the `@` is still a path.

Each test was seen red on 8ac7b85.
"""

import os

import pytest

from espilon_probe import cli
from espilon_probe.core import platforms


def _usage(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    return capsys.readouterr().err.strip()


@pytest.mark.parametrize("target", ["user@host:/dev/ttyUSB0", "pi@raspberrypi:/dev/ttyACM0",
                                    "pi@raspberrypi:dev/ttyACM0", "root@10.0.0.1:/dev/ttyS0",
                                    "me@[::1]:/dev/ttyUSB0", "user@host:C:\\dev\\x",
                                    " user@host:/dev/ttyUSB0 "])
def test_the_scp_form_is_refused_as_an_ssh_address(capsys, target, linux_host):
    err = _usage(["--backend", "serial", "--target", target, "uart", "read"], capsys)
    assert err.startswith(f"probe: '{target}' looks like an ssh address (USER@HOST:PATH), not a "
                          f"serial device"), err
    assert "--target tcp://HOST:PORT, with no user" in err and f"--target ./{target}" in err
    assert os.getcwd() not in err and err.count("\n") == 0


@pytest.mark.parametrize("os_name", ["posix", "nt"])
def test_the_same_refusal_on_every_host(os_name):
    with pytest.raises(ValueError, match=r"looks like an ssh address \(USER@HOST:PATH\)"):
        platforms.serial_target("user@host:/dev/ttyUSB0", os_name)


@pytest.mark.parametrize("path", ["./user@host:/dev/ttyUSB0", "/dev/serial/by-id/usb-me@lab:1",
                                  "/dev/serial/by-path/pci-0000:00:14.0-usb-0:2:1.0-port0",
                                  "serial/by-id/usb-me@lab:1", "/dev/ttyUSB0"])
def test_a_path_whose_first_separator_comes_first_is_still_a_path(path):
    assert platforms.serial_target(path, "posix") == os.path.realpath(path)


def test_the_ssh_forms_keep_their_label():
    for target, form in (("pi@raspberrypi", "USER@HOST"), ("user@host:22", "USER@HOST:PORT")):
        with pytest.raises(ValueError, match=rf"looks like an ssh address \({form}\)"):
            platforms.serial_target(target, "posix")
