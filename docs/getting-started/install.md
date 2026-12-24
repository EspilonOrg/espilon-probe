---
description: "Install probe with pip or pipx, the [hci] and [ftdi] extras for real BLE and SPI, the supported platforms and the example targets."
---

# Install

`espilon-probe` is tested on Python 3.10 to 3.13. The base install has no dependency outside the
Python standard library; the two real-hardware backends that need a native library come as extras.

## With pip

On Linux or macOS, in a terminal (the same first line the Espilon labs give):

```console
$ python3 -m venv ~/probe && source ~/probe/bin/activate
$ pip install espilon-probe
$ probe --version
espilon-probe 1.1.2 (wire protocol 1)
```

On Windows, in PowerShell (the second line lets this window run the venv's activation script):

```powershell
py -m venv probe
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
probe\Scripts\activate
pip install espilon-probe
probe --version
```

To reach an Espilon lab, give probe the port its panel shows: `export
ESP_PROBE=tcp://espilon.net:PORT` on Linux or macOS, `$env:ESP_PROBE="tcp://espilon.net:PORT"`
in PowerShell.

A new terminal starts outside the venv: activate it again (`source ~/probe/bin/activate`, or
`probe\Scripts\activate` in PowerShell) before you call `probe`. The install gives two commands:
`probe`, the client, and `probe-bridge`, the server that puts a real device on the wire (see
[Deploy probe-bridge](../server/probe-bridge.md)).

## With pipx

```console
$ pipx install espilon-probe
```

pipx gives `probe` its own environment and puts it on your `PATH`.

## A given version

Pin the version with `==`. pip skips a release candidate (a version with `rc` in it) unless asked:
`--pre` takes the newest version, a candidate included, and a range such as `espilon-probe==1.1.*`
does not match a pre-release.

```console
$ pip install espilon-probe==1.1.2
$ pip install --pre espilon-probe
```

From a wheel file downloaded from a release, check it against the sha256 the release publishes
before installing it:

```console
$ sha256sum espilon_probe-1.1.2-py3-none-any.whl
$ pip install './espilon_probe-1.1.2-py3-none-any.whl[hci]'
```

### The example targets

The two example targets these pages use ship in the package: a BLE door lock and a CAN bus, each
a small server on your own machine. Run them with the Python of the venv probe is installed in
(once the venv is activated, `python` is that one):

```console
$ python -m espilon_probe.examples.toy_target
PROBE_BRIDGE_LISTENING 41000
$ python -m espilon_probe.examples.can_target
PROBE_BRIDGE_LISTENING 41001
```

pipx keeps its environment to itself and gives you no Python to call there: install in a venv as
above to run the examples.

## Extras: real BLE and FT232H

| Extra | Pulls | For | Notes |
|---|---|---|---|
| `[hci]` | `bleak>=0.21` | `--backend hci`, real BLE GATT through the host adapter | Linux with BlueZ |
| `[ftdi]` | `pyftdi>=0.55` | `--backend ftdi`, SPI through an FT232H or FT2232H | needs libusb; experimental |

```console
$ pip install 'espilon-probe[hci]'
$ pip install 'espilon-probe[ftdi]'
$ pipx install 'espilon-probe[hci,ftdi]'
```

An extra is imported only by the backend that needs it. Selecting `--backend hci` without `[hci]`
fails with one line that names the `pip install` command to run.

The `serial` and `socketcan` backends need no extra: they use the standard library (termios, and
the kernel's `PF_CAN` sockets).

## Platforms

| Platform | What works |
|---|---|
| Linux | `virtual`, `serial`, `hci`; `socketcan` (validated on vcan, no physical adapter yet); `ftdi` (experimental); what ran on which hardware is in [Tested hardware](../hardware/validation.md) |
| macOS | not validated yet: the code for `virtual` and `serial` (`/dev/cu.*` devices) is there; `socketcan` and `hci` are refused; `ftdi` has never run there |
| Windows (PowerShell) | the labs, `probe demo` and the `virtual` backend; `--backend serial` on a COM port (`--target COM3`) and `uart console`, run on a Windows Server 2022 virtual machine whose COM1 is wired to a simulated board; real USB-UART adapters not validated yet; `socketcan`, `hci` and `ftdi` are refused in one line ([details](../hardware/serial.md#on-windows)) |

## Permissions on Linux

- Serial adapters (`/dev/ttyUSB*`, `/dev/ttyACM*`): your user must be in the group that owns the
  device node, usually `dialout` (on some systems `plugdev`, check with `ls -l /dev/ttyACM0`).
- FT232H: a udev rule that gives your user access to the USB device.
- BLE: access to BlueZ over D-Bus, which a desktop session normally has.

Details per backend: [Real hardware](../hardware/index.md).

## From a source checkout

```console
$ git clone https://github.com/EspilonOrg/espilon-probe
$ cd espilon-probe
$ python3 -m venv .venv
$ .venv/bin/pip install '.[hci]'
$ .venv/bin/probe demo
```

## Troubleshooting

**`ensurepip is not available`** when you create the venv (Debian, Ubuntu): the venv module is a
separate package there. Install it, then create the venv again:

```console
$ sudo apt install python3-venv
```

**`running scripts is disabled on this system`** when you activate the venv (Windows PowerShell):
PowerShell refuses unsigned scripts by default. Allow them for this window only, then activate:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
probe\Scripts\activate
```

**`No module named 'espilon_probe'`** when you start an example target: that `python` is not the
venv's. Activate the venv first, or call the venv's own Python (`~/probe/bin/python`).

**`probe: command not found`** in a new terminal: activate the venv again.

**`probe: cannot connect: [Errno 111] Connection refused`** (`[WinError 10061]` on Windows):
nothing listens on that port. probe adds `(is the lab started, and is the port the one its panel
shows?)` to a tcp:// target on another machine: on a lab, the lab is not started, it stopped, or the port is not the
one its panel shows; start it and copy the port again. With a target of your own, start it first.

**`uart read` prints nothing**, and stderr says `probe: the device sent nothing within 1.0s (try
-t 3, or send it something: probe uart send help; else a probe uart console open elsewhere takes
its output)`: the device said nothing during the wait. Many boards print only at boot or when
asked: send a command, or wait longer. `uart send` says `probe: the device sent no reply within
1.0s (...)` the same way. On a real board, check the line rate and the wiring. Last, a `probe
uart console` left open in another terminal takes the output: leave it (F12 or Ctrl-]). More on
the [UART page](../protocols/uart.md#troubleshooting).

```console
$ probe uart send help
$ probe uart read -t 3
```

## Upgrade

```console
$ pip install --upgrade espilon-probe
$ pipx upgrade espilon-probe
```

The command surface is frozen within 1.x: a verb or an option does not disappear before 2.0.
