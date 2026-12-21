---
description: "The ideas behind probe: backends and targets, the four shapes (packet, stream, transaction, op console), bounded captures, one client at a time."
search_fr: cible, forme, capture, matériel réel, appareil simulé
---

# Concepts

Five ideas explain everything `probe` does: the client and its server, backends, shapes,
capabilities, and bounded captures. Read this once; every other page builds on it.

## Client, wire, server

```text
  your terminal                            the target
  +-----------+      probe wire v1       +----------------------------------+
  |  probe    | ---- TCP, JSON msgs ---> | a lab / a simulated device       |
  |  (client) | <----------------------- | or probe-bridge -> real device   |
  +-----------+                          +----------------------------------+
```

`probe` is a client. Every command opens a TCP connection to a server, says hello, sends one
request and prints the answer. The server is one of:

- a **lab** or any simulated device, written with the [`serve` API](server/write-a-target.md);
- **`probe-bridge`** in front of a real device: it opens the serial port, the CAN interface, the
  BLE peripheral or the FT232H, and relays the wire to it.

Both speak the same protocol, the [wire protocol v1](reference/wire-protocol.md). That is the
point of the design: a command you tried against a lab runs unchanged against the real device,
because nothing on the client side can tell them apart.

## Backends

The backend is how `probe` reaches its server. You pick it with `--backend` (or
`ESP_PROBE_BACKEND`, or `probe use`):

| Backend | Reaches | Target (`--target`) |
|---|---|---|
| `virtual` (default) | any server over TCP | `tcp://host:port`, or `ESP_PROBE` |
| `serial` | a tty on this machine | `/dev/ttyUSB0`, `/dev/ttyACM0`, ... |
| `socketcan` | a Linux CAN interface | `can0`, `vcan0` |
| `hci` | a BLE peripheral through the host adapter | a BLE address or an advertised name |
| `ftdi` | an SPI flash through an FT232H | a pyftdi URL, default `ftdi://ftdi:232h/1` |

A real backend (`serial`, `socketcan`, `hci`, `ftdi`) is a `virtual` backend plus a local
`probe-bridge` that `probe` starts for you on loopback. The first command for a device starts that
bridge in the background; the following commands find it and reuse it; it exits on its own after
120 seconds without a command (`ESPILON_PROBE_BRIDGE_IDLE`). This is why state survives from one
command to the next: the bytes a console printed between two `uart read`, or the BLE connection a
`gatt write` opened and the `gatt read` after it uses. The bridge's rendezvous files live in
`$XDG_RUNTIME_DIR/espilon-probe/` (or `ESPILON_PROBE_RUNTIME`).

### One client at a time

A bridge, the one `probe` starts for a real backend as well as `probe-bridge` itself, serves one
connection at a time; the next one waits in line. A command that holds the connection, such as a
`can dump -c 1` still waiting for its frame (up to 60 seconds) or an open `uart console`, makes a
second command in another terminal wait, and after 10 seconds fail with `the bridge may be busy
serving another session`. So send first, then capture, in the same terminal, as the examples do:

```console
$ probe --backend socketcan --target can0 can send 0x7df 02010c
$ probe --backend socketcan --target can0 can dump -w answer.pcap -c 1
```

The bridge keeps receiving between the two commands, so the answer that came right after the
request is waiting for the dump.

`--backend` lists only the backends that ship. What each one was validated on, or whether it is
still experimental, is on [Real hardware](hardware/index.md).

## Shapes

Each server announces how it serves its verbs. The shape decides which verbs make sense:

| Shape | How it works | Verbs that apply | Example |
|---|---|---|---|
| `packet` | discrete frames, relayed both ways | `scan`, `sniff`, `inject`, `replay` | CAN, Zigbee, sub-GHz |
| `stream` | a raw byte pipe, no frame boundary | `scan`, `uart` | a UART console |
| `transaction` | one request, one answer | `scan` plus the protocol's group (`gatt`, `spi`, ...) | BLE GATT, JTAG, SPI, I2C |
| `op_console` | transactions plus a read-only console | `scan`, the group, `uart read` | ESP32 eFuse and boot log |

`probe` does not pretend a flash chip is a radio: there is no `sniff` on SPI, because a master
does not sniff the bus it drives. The exact rules are in the
[wire protocol, section 6](reference/wire-protocol.md#6-shapes-and-verbs).

## Capabilities: `probe info`

```console
$ probe info
backend: virtual   protocol: can   shape: packet   verbs: scan,sniff,inject,replay,can   server: probe-bridge/1.0.0
meta: bus=toy
```

`probe info` prints what the server announced: protocol, shape, channels, verbs, and the
server's name and version, then on a second line the free annotations of its `meta`, as
`key=value` (a serial bridge's `port`, `baud`, `rx_dropped`, `rx_buf_max`; this toy bus says
which bus it is). The verb list is a gate: a verb the server did not announce is refused
before anything is sent, with exit status 1:

```text
probe: 'sniff' is not supported on protocol 'spi' (supported: scan, spi)
```

An option the target cannot honour is refused too, with exit status 2: `--channel` outside the
channels `info` lists, `--cs` outside the chip-selects the target announces, `--freq` on a protocol
that is not sub-GHz. `probe` never drops an option silently.

## Bounded captures, pcap and link types

`sniff` always stops on its own: at `-c` frames, after `-t` seconds, or at the end of a default
window (the exact rule is in [Protocol conventions](protocol-conventions.md#5-every-capture-is-bounded)).
A target that keeps talking cannot hold your terminal. Each frame in the file carries the time it was captured.

Captures are standard pcap files. Each packet protocol writes its own link type (DLT), so tshark
and Wireshark dissect the capture with nothing to install:

| Protocol | Link type | Dissected by stock tools |
|---|---|---|
| CAN | 227, `LINKTYPE_CAN_SOCKETCAN` | yes |
| BLE | 256, `LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR` | yes |
| Zigbee / 802.15.4 | 195, `LINKTYPE_IEEE802_15_4_WITHFCS` | yes |
| Sub-GHz | 147, `DLT_USER0` with a documented 8-byte header | no: raw bytes, layout in [Sub-GHz](protocols/subghz.md) |

`replay` checks the link type of the pcap against the protocol of the target and refuses a
mismatch: you cannot replay a Zigbee capture onto a CAN bus. The transaction protocols have no
capture verb; their `dump` verbs write a raw binary image, and can also write an optional
transaction log as pcap (`DLT_USER` 148 to 151, see [Protocol conventions](protocol-conventions.md)).

## Output and errors

- Results go to stdout, one line or one table per command, never a Python repr. A value from the
  target is printed as text when it is printable, as hex otherwise, with control characters,
  format characters (bidi controls, zero-width characters) and line separators escaped.
- Every failure is one `probe: ...` line on stderr, with an exit status: see
  [Environment and exit codes](reference/environment.md#exit-status). `PROBE_DEBUG=1` shows the
  traceback, for a bug report.
