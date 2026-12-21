---
description: "The serial backend: drive a UART through a USB-UART adapter or a board's native USB console, with the standard library's termios."
search_fr: débit, bauds, port série, adaptateur USB série, console série
search:
  boost: 5
---

# serial

Drives a UART through a tty on this machine: a USB-UART adapter (FT232H, CP210x, CH340), or a
board's own USB console (an ESP32-C6's USB-Serial-JTAG port, any CDC-ACM device). No extra to
install: it uses the standard library's termios, not pyserial.

!!! info "Status: validated on an ESP32-C6, final pass pending"
    Every case played on an ESP32-C6-DevKitC-1, over its native USB-Serial-JTAG port, passed on a
    pre-release of probe; the same cases are still to be played again on a released version. A
    USB-UART adapter (FT232H, CP210x) has not been validated yet. On Windows, COM ports and
    `uart console` ran on a Windows Server 2022 virtual machine wired to a simulated board; a real
    USB-UART adapter there is not validated yet. Details, commands and captures:
    [Tested hardware](validation.md#serial) and [serial on Windows](validation.md#serial-on-windows).

## Use it

```console
$ probe --backend serial --target /dev/ttyUSB0 info
$ probe --backend serial --target /dev/ttyUSB0 uart send help
$ probe --backend serial --target /dev/ttyUSB0 uart read -t 2
$ probe --backend serial --target /dev/ttyUSB0 uart console
```

The first command starts a background `probe-bridge` that holds the port; the next commands reuse
it. The port stays open between commands, so output the device prints between two commands waits
in the bridge's buffer for the next `uart read`. The bridge exits after 120 s without a command, or
at once with `probe release` ([below](#free-the-port)).

To stop typing the backend and the port:

```console
$ probe use serial --target /dev/ttyUSB0 --baud 115200
$ probe uart send help
```

## The line rate (`--baud`) {#the-line-rate}

With `--backend serial`, every command sets the line rate: `--baud`, else the rate `probe use`
stored, else 115200. A command never runs at the rate a previous command left. (Through a remote
`probe-bridge` reached with `--backend virtual`, the rate is sent only when `--baud` or `probe use`
gives one;
otherwise the bridge keeps its own.) On a real UART a wrong rate reads as garbage, as it does with
any terminal. On a USB-Serial-JTAG or other CDC-ACM port there is no line rate: `--baud`
is accepted and has no physical effect.

```console
$ probe --backend serial --target /dev/ttyUSB0 --baud 57600 uart send help
```

Any rate the adapter can run works, not only the standard ones: 74880, the rate an ESP32's ROM
prints its boot log at, or 250000. On Linux (x86, ARM, RISC-V) a rate with no standard constant is
set through termios2, on macOS through the IOSSIOSPEED call, on Windows in the port settings,
where whether a rate outside the usual list is taken depends on the driver (the emulated 16550 COM1
of the test virtual machine refuses 74880: `the port refused the setting (error 87)`). A rate the
adapter's driver refuses is an error, never reported as the line's rate, and the line keeps the rate
it had. On Linux and
Windows the rate is also read back after it is set. Many USB bridges run the nearest rate they can:
an older CP2102 runs 74880 as 76800, 2.6 % off, which a UART absorbs. Such a line is accepted when
it is within 3 % of the rate you asked, and `probe info` shows the rate it really runs at
(`line rate: 76800 baud`, the `line_baud` of the capabilities); further off, the command is
refused with the rate the line runs at, and the line goes back to the rate it had.
macOS cannot read back a rate set through IOSSIOSPEED, so there the rate the driver accepted is
taken as the line's rate.

```console
$ probe --backend serial --target /dev/ttyUSB0 --baud 74880 uart read -t 3
```

## Free the port: `probe release` {#free-the-port}

The bridge keeps the port open between commands. Before esptool, the Arduino IDE or another
terminal uses the port, stop it:

```console
$ probe --backend serial --target /dev/ttyUSB0 release
released the serial bridge for /dev/ttyUSB0
```

`no serial bridge running for /dev/ttyUSB0` means there was none. A bridge busy with another
`probe` command (a `uart read -t 30`, a console) is left running: the command says it is busy and
exits 1; end that command, then run `release` again. Only the bridge `probe` started for this port
is stopped, recognised by its command line, never another process that reused its pid. `release`
works the same for `socketcan`, `hci` and `ftdi`.

## One bridge per device, and only for you {#one-bridge-per-device}

Each device gets one bridge of yours, whatever path names it: `/dev/serial/by-id/...` and the
`/dev/ttyUSB0` it points to are the same bridge. While it runs, every serial bridge holds a lock
named after the device in `/tmp/espilon-probe-<uid>-locks`, a directory of yours that no
environment variable moves: the bridge `probe` starts, and one you run yourself with
`probe-bridge`, by hand or as a service under your own account. So a second bridge for the same device, started from a cron
job, an ssh session or another terminal that sees another runtime directory, refuses to start in
one line (`... is already served by another probe bridge (pid N, ...)`, or `... by a probe-bridge
started by hand or as a service` for one `probe` did not start) instead of opening the line under
the first and taking half its bytes.

The lock is per account: a bridge run as another user (`sudo probe ...`, the systemd unit, which
runs as its own `probe` user) does not meet yours. Do not point `probe --backend serial` at a
device such a bridge holds; reach that bridge with `--target tcp://...` instead. The instances of
the systemd unit do meet each other: all run as `probe` and lock in one directory the unit gives
them, `/run/probe-bridge`, so a second instance on a device the first serves refuses to start
([the unit](../server/probe-bridge.md#as-a-systemd-service)).

Four times a second, during a command as well as between two, the bridge checks that its lock file
and its registration are still there, and puts back whatever a cleaner removed: a second bridge
started after that is refused. One that takes the lock between the removal and that check wins:
the older bridge then ends the command it is serving and exits. That command says so and exits 1:
`uart read` and `uart send` print what came, then `probe: the connection closed after N.Ns`,
and `uart console` prints `[probe] connection closed`. The older bridge stops reading the line
at once and abandons a write still waiting on it, so two bridges share the line for at most one
check and the time to close it, whatever the command was doing. Measured on Linux over
pseudo-terminals, from the newcomer holding the line to the older bridge letting it go: at most
0.22 s, over 30 idle sessions, 30 reading ones, 42 writing to a line that never drains and 21
writing to one that drains at 9600 baud. Letting go discards nothing: what the newcomer queued
for the device goes out. The older bridge's own last write, at most what the line took in one
write before the stop, may still reach the device, and when nobody else has the line open its
close waits for it to drain, up to the driver's closing wait (30 s by default for a USB adapter
on Linux), before that bridge exits; the line and its lock are the newcomer's all along. The port
itself is not locked: esptool can still open it, and then shares the bytes with the bridge, so run
`probe release` first.

**`refusing the lock directory /tmp/espilon-probe-<uid>-locks`.** The bridge does not start when that
directory could let another user hold or swap your locks, and the line says what to run. If it is
yours (a symlink, a file, or a mode other users can enter), `rm` it or `chmod 700` it as the line
says. If another account made it first (`it belongs to user NAME (uid N), not to you`), you cannot
remove it yourself, since `/tmp` lets only the owner of an entry remove it: an administrator runs
the `sudo rm -rf` the line gives, and probe makes the directory again, private, at the next
command. Until then no serial bridge of yours starts. This is a known limit of 1.0 on a machine
shared with people you do not trust: any local account can make that directory first and so keep
your serial bridges from starting (it cannot use your device or read your locks). See
[SECURITY.md](https://github.com/EspilonOrg/espilon-probe/blob/main/SECURITY.md#local-limitations).

The bridge serves only you. It makes up a session token, writes it in a file only you can read, and
refuses any connection without it before it touches the device: another account on a shared
machine finds the loopback port but cannot read the console, write to the line or change its rate.
It can still make your next command wait about a second per connection it opens. A bridge you start
by hand (`probe-bridge --listen`), the systemd unit and the local end of an `ssh -L` tunnel carry no
token: every local user reaches them ([Deploy probe-bridge](../server/probe-bridge.md)).

## On Windows {#on-windows}

```powershell
probe --backend serial --target COM3 info
probe --backend serial --target COM3 uart send help
probe --backend serial --target COM3 uart console
```

The target is the port name Device Manager lists for the adapter (`COM3`; `COM10` and above work as
written). Anything else, `PhysicalDrive0` for instance, is refused before it is opened. The bridge
opens the port exclusively, as Windows opens a COM port: while it runs, esptool or the Arduino IDE
cannot open it. It exits after 30 s without a command, or at once with `probe --backend serial
--target COM3 release`. `uart console` runs in the Windows console (PowerShell, Windows Terminal):
keys go out as a POSIX terminal sends them, Backspace as DEL, arrows as VT sequences, accented
letters in UTF-8.

Run on a Windows Server 2022 virtual machine whose COM1 is wired to a simulated board, on
1.0.0: [Tested hardware](validation.md#serial-on-windows). A real USB-UART adapter on Windows
is not validated yet. `socketcan`, `hci` and `ftdi` are Linux only: Windows refuses them in one
line.

## Which device path

- A USB-UART adapter is `/dev/ttyUSB0` (FTDI, CP210x, CH340); a native USB console is
  `/dev/ttyACM0`.
- The number changes with the plug order. `/dev/serial/by-id/` holds a stable name per device; use
  it in scripts and in `probe use`. That name embeds the adapter's serial number (on an ESP32's
  native USB port, its MAC address): do not paste it in a public bug report.

## Permissions

Your user must be in the group that owns the device node:

```console
$ ls -l /dev/ttyUSB0
$ sudo usermod -aG dialout "$USER"
```

The group is `dialout` on Debian and Ubuntu (`uucp` on Arch); log out and back in for it to apply.
`probe` itself never needs root.

## Wiring a USB-UART adapter

3.3 V logic unless the target says otherwise:

| Adapter | Target |
|---|---|
| TX | RX |
| RX | TX |
| GND | GND |

Do not connect the adapter's VCC to a board that has its own power.

## Resetting the board

Opening the port does not reset the board. To capture a boot banner that is printed only once,
start the bridge yourself with `--reset-on-open`: it pulses DTR and RTS after opening, which
resets boards wired like the ESP32 DevKits (auto-reset circuit or native USB console).

```console
$ probe-bridge --medium serial --endpoint /dev/ttyUSB0 --listen 127.0.0.1:41000 --reset-on-open
$ probe --target tcp://127.0.0.1:41000 uart read -t 2
```

## Known limits

- One bridge per port: a terminal program (screen, picocom) holding the same port at the same
  time will steal bytes from it. `probe release` frees the port first.
- When the device disappears (cable unplugged), a command in progress prints what came, then
  `probe: the connection closed ...` (exit 1), and the bridge exits with status 1 and the line
  `probe-bridge: <device> went away ...`; the next command fails with one line while the device
  is absent, and the one after it is back starts a new bridge.
- `uart console` needs an interactive terminal; `uart send` is the scriptable form.

The verbs themselves are on [UART](../protocols/uart.md).
