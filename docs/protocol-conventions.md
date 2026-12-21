---
description: "The rules every probe protocol shares: options that apply or are refused, capture bounds and windows, pcap link types, transaction logs, errors and exit codes."
search_fr: conventions, format des trames, champs
search:
  boost: 2
---

# Protocol conventions

The rules every protocol in `probe` follows. They are why one command set can cover a radio, a bus
and a flash chip without surprising you.

## 1. Verbs are offered, not assumed

A target announces the verbs it serves; `probe info` prints them. A verb that is not announced is
refused before anything is sent:

```text
probe: 'sniff' is not supported on protocol 'jtag' (supported: scan, jtag)
```

The same protocol can offer different verbs on different targets: a BLE lab that models the radio
offers `sniff`, the `hci` backend does not. `probe info` is always the authority.

`scan` means "what is here" on every protocol, adapted to it: the advertising devices on BLE, the
arbitration ids on CAN, the nodes on Zigbee, the active frequencies on sub-GHz, the TAPs of the
scan chain on JTAG, the JEDEC id on SPI, the addresses that acknowledge on I2C, the port itself on
UART.

## 2. Each shape keeps only the verbs that mean something

| Shape | Core verbs | Protocols |
|---|---|---|
| `packet` | `scan`, `sniff`, `inject`, `replay` | CAN, Zigbee, sub-GHz, BLE on a radio lab |
| `stream` | `scan`, then the `uart` verbs | UART |
| `transaction` | `scan`, then the protocol's group | BLE GATT, JTAG, SPI, I2C |
| `op_console` | `scan`, the group, and `uart read` for the console | ESP32 |

There is no `sniff` on SPI or JTAG, because a master does not sniff the bus it drives, and no
`inject` on a UART, because a byte stream has no frames: you `uart write`.

## 3. Options are honoured or refused

Every option a verb accepts either takes effect or is refused with exit status 2. None is
silently dropped:

- `--channel` must be one of the channels `probe info` lists;
- `--cs` must be a chip-select the target announces (0 when it announces none);
- `--freq`, `--mod`, `--rate` apply to sub-GHz only;
- `--baud` applies to a UART line only.

The one deliberate exception is a sub-GHz frequency the target does not list: a receiver can be
tuned anywhere, so the command runs, with one warning naming the frequencies the target lists.

## 4. Numbers

Addresses, lengths, ids and register values take hex (`0x7df`, `0x1000`) or decimal. Data is
hex without separators (`deadbeef`, `02010c`). An argument that does not parse is a usage error,
never guessed. In output, addresses are printed in hex.

## 5. Every capture is bounded

`sniff` (and `can dump`) stops at the first of:

- `-c N` frames;
- `-t S` seconds;
- 30 seconds, when you give neither, and 60 seconds when you give `-c` alone;
- the end of the window plus 1 s, so a target that never ends the capture cannot hold the
  terminal. The second is there to receive the frames the target captured at the very end of its
  window, which it opened a moment after `probe` sent the request: none of them is lost.

When the target cannot finish a capture (its device failed), the frames already received stay in
the file and `probe` says the capture is partial, exit status 1.

Reads are bounded the same way: 10 s for the handshake, 30 s per request (`ESP_PROBE_TIMEOUT`),
and `uart read` stops after 1 s without a first byte (`-t`) and 8 MiB at most. Dumps are capped:
16 MiB for `jtag dump`, 32 MiB for `spi dump` and `i2c dump`.

## 6. Captures are standard pcap

| Link type | Name | Protocol | Opens in tshark as |
|---|---|---|---|
| 227 | `LINKTYPE_CAN_SOCKETCAN` | CAN | CAN, decoded |
| 256 | `LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR` | BLE (radio labs) | BLE link layer down to ATT |
| 195 | `LINKTYPE_IEEE802_15_4_WITHFCS` | Zigbee / 802.15.4 | 802.15.4 and Zigbee |
| 147 | `DLT_USER0` | sub-GHz | raw bytes: [8-byte header](protocols/subghz.md#the-capture-format) + payload |
| 148 | `DLT_USER1` | SPI transaction log | raw bytes, layout below |
| 149 | `DLT_USER2` | JTAG transaction log | raw bytes, layout below |
| 150 | `DLT_USER3` | ESP32 transaction log | reserved; no 1.0 verb writes it |
| 151 | `DLT_USER4` | I2C transaction log | raw bytes, layout below |

`replay` reads the link type of the pcap and refuses one that is not the target's: a Zigbee capture
never goes out on a CAN bus. Filter a capture with
`tshark -r in.pcap -Y "<filter>" -F pcap -w out.pcap` before replaying part of it: without
`-F pcap`, tshark writes pcapng, which probe refuses and names. A CAN capture written by probe 0.x
(identifiers little-endian) is refused too, see [CAN](protocols/can.md#byte-order-of-can-identifiers).

The `DLT_USER` range (147 to 162) is libpcap's space for private link types. Stock tshark shows
these records as raw bytes unless you add a dissector; the layouts below are what one needs.

## Transaction logs

`jtag dump`, `spi dump` and `i2c dump` write a raw binary image; with `--pcap` they also log each
transaction as one pcap record. All fields are little-endian.

SPI (148), 12 bytes then the data:

```text
offset  size  field
0       1     op           1 = id, 2 = read, 3 = write, 4 = reg, 5 = xfer
1       1     cs           chip-select
2       2     flags        bit 0 = response, bit 1 = error
4       4     addr
8       2     mosi_len
10      2     miso_len
12      ...   mosi bytes, then miso bytes
```

JTAG (149), 16 bytes then the payload:

```text
offset  size  field
0       1     op           1 = scan_chain, 2 = idcode, 3 = halt, 4 = resume,
                           5 = read, 6 = write, 7 = reg
1       1     tap
2       2     flags        bit 0 = response, bit 1 = error
4       4     addr
8       4     value        written value, first word read, or IDCODE
12      2     count        words read
14      2     payload_len
16      ...   payload      words read (u32 each), register blob, or IDCODEs
```

I2C (151), 8 bytes then the data:

```text
offset  size  field
0       1     op           1 = read, 2 = write, 3 = reg
1       1     addr         7-bit device address
2       2     flags        bit 0 = response, bit 1 = error
4       2     reg          register pointer
6       2     length
8       ...   data
```

## 7. Errors

Every failure is one `probe: ...` line on stderr, never a traceback, with the exit status listed in
[Environment and exit codes](reference/environment.md#exit-status). `PROBE_DEBUG=1` shows the
traceback. A refusal the protocol defines is reported in the protocol's
own terms: an ATT error code on BLE, a failed `--expect` on UART.

## 8. Analysis stays in your tools

`probe` moves bytes and writes standard files: pcap captures and raw binary images. It does not
decode payloads, crack keys or solve anything. tshark, Wireshark, `rtl_433`, `zbdsniff`, `binwalk`
and your own scripts do that, on files they already read.
