---
description: "Sniff a CAN bus to pcap, send frames and replay captures, as candump, cansend and canplayer do."
search_fr: bus CAN, trame, capture, rejouer, rejeu, automobile, diagnostic
search:
  boost: 6
---

# CAN

A CAN bus: sniff the traffic, send a frame, replay a capture. This is what you do with
`candump`, `cansend` and `canplayer` against an ECU, an OBD-II port or a bench of nodes.

!!! lab "Try it on an Espilon lab"
    The [CAN UDS Security Access](https://learn.espilon.net/learn/labs/lab-can-uds-unlock) lab on Espilon
    Learn runs this protocol. Start the lab, then point `probe` at the port its panel shows. Against
    the lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe scan -t 2
    $ probe sniff -w bus.pcap -t 10
    $ probe can send 0x7df 02010c
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

    From 1.1 on, [the shell](../getting-started/shell.md) keeps the lab between commands: `scan`, `send 0x7df 02010c`, `sniff -w bus.pcap`.

| Property | Value |
|---|---|
| Shape | `packet` |
| Verbs | `scan`, `sniff`, `inject`, `replay`, and `can send` / `can dump` |
| Real backend | [`socketcan`](../hardware/socketcan.md), any Linux CAN interface (`can0`, `vcan0`) |
| Capture link type | 227, `LINKTYPE_CAN_SOCKETCAN`, dissected by tshark and Wireshark |
| Reference | [`probe can`](../reference/cli/can.md), [core verbs](../reference/cli/core.md) |

## Sniff the bus

```console
$ probe --backend socketcan --target can0 scan -t 2
$ probe --backend socketcan --target can0 sniff -w bus.pcap -t 10
$ probe --backend socketcan --target can0 can dump -w bus.pcap -c 100
```

`scan` lists the arbitration ids seen during its window. `sniff` and its CAN name `can dump` write
every frame to a pcap and stop at `-c` frames, after `-t` seconds, or at the end of the default
window ([Protocol conventions](../protocol-conventions.md#5-every-capture-is-bounded)).

## Send a frame

```console
$ probe --backend socketcan --target can0 can send 0x7df 02010c
$ probe --backend socketcan --target can0 can send 0x18db33f1 0201
```

`can send <id> <hex data>`: an id above `0x7ff` is sent as an extended (29-bit) frame, the data is
up to 8 bytes. `probe inject --hex` sends a whole frame you built yourself, as the 16-byte
SocketCAN structure:

```text
offset  size  field
0       4     can_id   (id, plus 0x80000000 for an extended frame,
                        little-endian)
4       1     dlc      (data length, 0 to 8)
5       3     padding
8       8     data     (dlc bytes, zero-padded)
```

A buffer that is not exactly one frame is refused; nothing is truncated.

## Send, then catch the answer

```console
$ probe --backend socketcan --target can0 can send 0x7df 02010c
$ probe --backend socketcan --target can0 can dump -w answer.pcap -c 20
```

The bridge keeps receiving between the two commands, so an answer that arrived right after the
request is in the capture. Filter it in tshark: `tshark -r answer.pcap -Y "can.id == 0x7e8"`.

## Replay

```console
$ probe --backend socketcan --target can0 replay -r unlock.pcap
```

`replay` sends every frame of the capture, in order. It refuses a pcap whose link type is not CAN
(227), before sending anything. To replay only part of a capture, filter it first with tshark,
asking for classic pcap (tshark writes pcapng by default, which probe refuses):

```console
$ tshark -r bus.pcap -Y "can.id == 0x7df" -F pcap -w unlock.pcap
```

## Byte order of CAN identifiers

probe writes `can_id` in network byte order (big-endian), as link type 227 requires and as tshark
and Wireshark read it. A probe older than 1.0 wrote it the other way: `replay` refuses such a
capture when it recognises one, until you say how to read it:

??? note "Migrating from probe 0.x: the byte order of CAN identifiers"
    In a link type 227 capture, `can_id` is in network byte order (big-endian), as the link type
    requires and as tshark, Wireshark and every other tool read it. probe writes it that way from
    1.0.0rc1 on. **probe 0.x wrote it little-endian**, the order of the SocketCAN struct on the host:
    tshark reads those captures with wrong identifiers, and replaying them as they are puts wrong
    identifiers on the bus.

    probe recognises such a capture by its frames. Each frame votes for the byte order in which it
    reads as an ordinary data frame: written little-endian and read in network order, an 11-bit
    identifier becomes a standard frame above 0x7FF (0x100 reads 0x10000), an error or remote frame
    (0x7e8, 0x7df), or an extended identifier whose low 16 bits are zero (0x080, CANopen SYNC, reads
    0x80000000). Error frames and remote frames that read as such in network order (`candump -e`, an
    RTR with stray bytes) do not vote, and neither does a frame that reads the same both ways. When
    more frames vote little-endian than network order, reading the capture warns and `replay` refuses
    it (exit 2) and says what to do:

    ```console
    $ probe --backend socketcan --target can0 replay -r old.pcap --can-id-order le
    ```

    `--can-id-order le` reads the identifiers little-endian, `--can-id-order be` sends the capture as it
    reads in network order, without the check. The check is evidence, not proof, though an 11-bit
    identifier written little-endian always reads as one of the frames above. To read an old capture
    with tshark: `tshark -o can.byte_swap:TRUE -r old.pcap`.

    The other way round, **probe 0.x reading a 1.0 capture** does not know the order changed: it
    replays it silently with byte-swapped identifiers. Update every client that replays CAN captures
    to 1.0.

    If you read probe's captures with your own code: from 1.0.0rc1 the 4 bytes of `can_id` in each
    record are big-endian (`struct.unpack(">I", record[:4])`); in captures made with probe 0.x they are
    little-endian. `espilon_probe.core.frame.read_pcap` returns the wire order for both, with
    `can_id_order="le"` for the old ones.

## What is not in the client

ISO-TP reassembly, UDS sessions, seed and key: they are the target's behaviour, not the bus's.
`probe` moves frames; the analysis is tshark's (it decodes ISO-TP and UDS), the logic is yours.
Classic CAN only: CAN FD frames are not relayed.

## From the tools you know

| You would type | With probe |
|---|---|
| `candump -l can0` | `probe --backend socketcan --target can0 sniff -w bus.pcap -t 30` |
| `cansend can0 7DF#02010C` | `probe --backend socketcan --target can0 can send 0x7df 02010c` |
| `canplayer -I candump.log` | `probe --backend socketcan --target can0 replay -r bus.pcap` |
