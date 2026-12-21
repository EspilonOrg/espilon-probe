---
description: "The socketcan backend: drive a Linux CAN interface (can0, vcan0) through raw PF_CAN sockets, with no extra to install."
search_fr: adaptateur CAN, bus CAN, interface
search:
  boost: 2
---

# socketcan

Drives a Linux SocketCAN interface: a USB-CAN adapter the kernel exposes as `can0`, a CAN HAT, or
`vcan0`, the kernel's virtual CAN bus. No extra to install: raw `PF_CAN` sockets from the standard
library. Linux only.

!!! info "Status: validated on vcan, no physical adapter yet"
    **Validated on `vcan0`** by the CI on every commit: the socketcan tests
    (none may skip), the CAN conformance tape, and `wirecheck --strict` against
    `probe-bridge --medium socketcan`. **No physical CAN adapter has been validated yet**; the
    frames go through the same kernel stack, but wiring, bitrate and termination on a real bus are
    yours to check. See [Tested hardware](validation.md#socketcan).

## Use it

```console
$ probe --backend socketcan --target can0 info
$ probe --backend socketcan --target can0 scan -t 2
$ probe --backend socketcan --target can0 sniff -w bus.pcap -t 10
$ probe --backend socketcan --target can0 can send 0x7df 02010c
$ probe --backend socketcan --target can0 can dump -w answer.pcap -c 20
$ probe --backend socketcan --target can0 replay -r answer.pcap
```

Frames are classic CAN (11-bit and 29-bit ids, up to 8 data bytes), relayed as they are. Captures
use the SocketCAN link type (227): tshark and Wireshark dissect them as CAN with nothing to add.

## Try it without hardware: vcan0

```console
$ sudo modprobe vcan
$ sudo ip link add dev vcan0 type vcan
$ sudo ip link set up vcan0
$ probe --backend socketcan --target vcan0 info
```

Then use `cansend` / `candump` (package `can-utils`) in another terminal to put frames on the bus or
watch what `probe` sends. Creating the interface needs root once; `probe` itself does not.

## A real adapter

Bring the interface up with the bus's bitrate before `probe` opens it:

```console
$ sudo ip link set can0 type can bitrate 500000
$ sudo ip link set up can0
$ ip -details link show can0
```

- Common bitrates: 500 kbit/s (cars, OBD-II), 250 kbit/s (trucks, J1939), 125 kbit/s.
- A CAN bus needs a 120 ohm terminator at each end. A bench of one adapter and one ECU needs both.
- CAN-H to CAN-H, CAN-L to CAN-L, and a common ground.
- `probe` does not set the bitrate: `ip link` does. A wrong bitrate shows up as error frames and
  silence, not as a `probe` error.

## Known limits

- Classic CAN only; CAN FD frames are not relayed.
- `scan` lists the arbitration ids seen during its window (`-t`); `-c` stops it once that many
  distinct ids were seen.
- No `--channel` on CAN: it is refused with exit status 2.

The verbs themselves are on [CAN](../protocols/can.md).
