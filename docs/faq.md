---
description: "Frequent questions about probe: why not the usual tools, root, exposing probe-bridge, decoding, BLE sniffing, eFuses, platforms, timeouts, bug reports."
search_fr: questions fréquentes
---

# FAQ

## Why not bluetoothctl, gatttool, can-utils or OpenOCD?

Keep them: they are good at their own jobs, and `probe` writes standard pcap, which their
companions (tshark, Wireshark) read. What
`probe` adds is one command set across protocols, the same against a simulated target and against
the real device:

- a GATT read, a CAN frame, a UART command and an SPI dump are all `probe <verb>`, with the same
  flags, the same output style and the same exit codes, so one script drives them all;
- a workflow you build against a lab runs unchanged on hardware: only `--backend` and `--target`
  change;
- every capture is bounded and written as standard pcap, so it opens in tshark and Wireshark.

## Does `probe` need root?

No. A serial adapter needs the group that owns its device node (`dialout`), an FT232H a udev rule,
BLE a normal session with access to BlueZ. Creating a CAN interface (`ip link`) needs root once;
using it does not. See each page under [Real hardware](hardware/index.md).

## Is it safe to expose `probe-bridge` on my network?

Not as is: the wire has no authentication and no encryption, and whoever reaches the port drives
the device. That is why a non-loopback `--listen` is refused unless you add `--allow-remote`.
Reach a remote bridge through an SSH or WireGuard tunnel to its loopback port:
[Deploy probe-bridge](server/probe-bridge.md#security-no-authentication-no-encryption).

## Can another user of this machine use my bridge?

Not the one `probe` starts for you. When you run `probe --backend serial --target /dev/ttyUSB0 ...`
(or `socketcan`, `hci`, `ftdi`), the local bridge it starts makes up a session token, keeps it in a
file only you can read, and refuses any connection without it, before it touches the device.
Another account on a shared lab machine can see the port but gets
`token required: this bridge serves only the user who started it`. It can still make your next
command wait, about a second per connection it opens. A bridge you run by hand with `--listen`, the
systemd unit, or the local end of an `ssh -L` tunnel is open to every local user:
[Deploy probe-bridge](server/probe-bridge.md#security-no-authentication-no-encryption).
Run `probe release` when you are done with the device.

## How do I free the serial port for esptool?

The bridge `probe` starts keeps the port open between commands, and exits after 120 s without one
(30 s on Windows, where it holds the port exclusively). To free the port at once, ask it to stop:

```console
$ probe --backend serial --target /dev/ttyUSB0 release
released the serial bridge for /dev/ttyUSB0
```

A bridge busy with another `probe` command (a long `uart read`, a console) is left running: the
command says it is busy and exits 1. End that command, then run `release` again. See
[serial](hardware/serial.md#free-the-port).

## Does `probe` decode protocols?

No. It does live I/O and writes standard pcap; the analysis is for tshark, Wireshark, `rtl_433`,
`zbdsniff`. The one exception is a hint: `probe subghz demod` guesses a modulation and bit rate
from a capture, it does not decode the payload.

## Why is there no BLE sniffing, real JTAG, real Zigbee or SDR?

Because they are not finished. `--backend` lists only the backends that ship, and each says how far
it was tested: `serial` and `hci` were validated on an ESP32-C6 (the final pass on the release
candidate is pending), `socketcan` on the kernel's `vcan` only, and `ftdi` is experimental, never
run on a real chip ([Real hardware](hardware/index.md#what-runs-on-real-hardware)). The rest is on
the [Roadmap](roadmap.md) with the reason it waits. All of these protocols already work against
Espilon labs and virtual targets.

## Can `probe` burn eFuses on a real ESP32?

No, by choice. Burning an eFuse is irreversible, and a mistake bricks the chip. `probe esp` drives
virtual targets, to learn the sequence safely; on silicon, use Espressif's `espefuse` and
`espsecure`. The [ESP32 page](protocols/esp.md) maps each `probe esp` verb to its espefuse command.

## Which platforms are supported?

Linux for every backend; what ran on which hardware is in
[Tested hardware](hardware/validation.md). Windows (PowerShell): the labs, `probe demo`, and
`--backend serial` on a COM port with `uart console`, run on a Windows Server 2022 virtual machine
whose COM1 is wired to a simulated board (1.0.0); a real USB-UART adapter on Windows
is not validated yet, and `socketcan`, `hci` and `ftdi` are Linux only. macOS is not validated yet:
the code for the `virtual` and `serial` backends is there. Tested on Python 3.10 to 3.13. See
[Install](getting-started/install.md#platforms).

## `probe shell` is an unknown command

The [shell](getting-started/shell.md) comes with probe 1.1. `probe --version` says which one you have;
once 1.1 is out, `pip install --upgrade espilon-probe` brings it. Every lab works without it.

## My command hangs, or fails with a timeout

- `probe` gives up on its own: 10 s for the handshake (`target did not answer the handshake`), then
  30 s per request (`ESP_PROBE_TIMEOUT`). A target that answers neither is not running, or not at
  that address: check with `probe info`.
- On a real backend, another program may hold the device (a terminal on the serial port, another
  BLE central connected to the peripheral).
- A background bridge from an earlier command still holds the device (every command sets its own
  line rate on it, so its settings are not the problem): `probe --backend serial --target
  /dev/ttyUSB0 release` stops it at once, otherwise it exits after 120 s idle, or when the device
  disappears.
- `the bridge may be busy serving another session`: a bridge serves one command at a time, and
  another one is still running (a capture waiting for its frames, a console). See
  [One client at a time](concepts.md#one-client-at-a-time).

## `probe` says it is using a target I did not ask for

A `probe use` default is in effect. `probe` names it on stderr; `probe use --show` prints each
setting and where it came from, `probe use --clear` removes them.

## How do I report a bug?

Run the command again with `PROBE_DEBUG=1` to get the traceback, and include `probe --version`,
`probe info` and the command. Open an issue at
<https://github.com/EspilonOrg/espilon-probe/issues>. Remove device identifiers first: a
`/dev/serial/by-id/` name or a BLE address identifies your hardware. For a security issue, follow
the [security policy](https://github.com/EspilonOrg/espilon-probe/blob/main/SECURITY.md) instead.
