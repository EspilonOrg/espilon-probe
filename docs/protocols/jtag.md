---
description: "Enumerate a JTAG chain, halt the core, read memory and registers and dump a range, as OpenOCD does."
search_fr: débogage, registres, mémoire, processeur
search:
  boost: 3
---

# JTAG

Drive a chip's test access port: enumerate the scan chain, read IDCODEs, halt the core, read and
write memory and registers, dump a memory range. This is what you do with OpenOCD (`scan_chain`,
`halt`, `mdw`, `mww`, `dump_image`) once a JTAGulator found the pins.

!!! lab "Try it on an Espilon lab"
    The [JTAG Debug Unlock](https://learn.espilon.net/learn/labs/lab-jtag-debug-unlock) lab on
    Espilon Learn runs this protocol. Start the lab, then point `probe` at the port its panel shows.
    Against the lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe jtag scan-chain
    $ probe jtag halt
    $ probe jtag reg
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

| Property | Value |
|---|---|
| Shape | `transaction` |
| Verbs | `scan`, `jtag` (`scan-chain`, `idcode`, `halt`, `resume`, `read`, `write`, `reg`, `dump`) |
| Real backend | none in 1.0: virtual targets only (`openocd` is planned for 1.1, see the [Roadmap](../roadmap.md)) |
| Capture | no sniff: `jtag dump` writes a raw binary image, optionally a transaction pcap |
| Reference | [`probe jtag`](../reference/cli/jtag.md) |

## Enumerate the chain

```console
$ probe scan
$ probe jtag scan-chain
$ probe jtag idcode --tap 0
```

`scan` and `jtag scan-chain` list the TAPs of the chain with their IDCODE and IR length; `idcode`
decodes one IDCODE (manufacturer, part, version).

## Halt, inspect, resume

```console
$ probe jtag halt
$ probe jtag reg
$ probe jtag reg --name pc
$ probe jtag read --addr 0x3ff00000 --words 4
$ probe jtag write --addr 0x3ff00010 --word 0x1
$ probe jtag resume
$ probe jtag resume --addr 0x40080000
```

Memory and registers are read on a halted core, as with OpenOCD. Addresses and values take hex
(`0x...`) or decimal. A target can refuse to halt (a locked debug port): that is a refusal with exit
status 1, as a real chip with JTAG disabled would give.

## Dump memory

```console
$ probe jtag dump --addr 0x3f400000 --len 0x10000 -w rom.bin
$ probe jtag dump --addr 0x3f400000 --len 0x10000 -w rom.bin --pcap session.pcap
```

`dump` reads the range in a loop and writes a raw binary image, what OpenOCD's `dump_image`
writes. A dump is capped at 16 MiB; ask for more and it is refused before anything is read.
`--pcap` also writes the transactions as a pcap (link type 149, `DLT_USER2`), one record per
transaction; stock tools show those records as raw bytes (layout in
[Protocol conventions](../protocol-conventions.md#transaction-logs)).

## Capture: none, and why {#why-no-sniff}

A TAP you drive is not a bus you listen to: `sniff`, `inject` and `replay` are refused on JTAG,
and `probe info` does not list them.

## From the tools you know

| OpenOCD | With probe |
|---|---|
| `scan_chain` | `probe jtag scan-chain` |
| `halt` / `resume` | `probe jtag halt` / `probe jtag resume` |
| `mdw 0x3ff00000 4` | `probe jtag read --addr 0x3ff00000 --words 4` |
| `mww 0x3ff00010 1` | `probe jtag write --addr 0x3ff00010 --word 0x1` |
| `reg pc` | `probe jtag reg --name pc` |
| `dump_image rom.bin 0x3f400000 0x10000` | `probe jtag dump --addr 0x3f400000 --len 0x10000 -w rom.bin` |
