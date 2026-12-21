---
description: "What each real backend of probe was run on, case by case, with the commands, the results and the terminal captures."
search_fr: matériel testé, preuves, validation, captures
---

# Tested hardware

Each real backend is run, one at a time, on what the table below names (a board, the kernel's
virtual CAN interface, a virtual machine, or nothing yet), with the commands below. This page
records what ran, on what, and what came out, including what failed and what has not been run
yet.

| Backend | Run on | Status | Cases |
|---|---|---|---|
| `serial` | ESP32-C6-DevKitC-1, its native USB-Serial-JTAG port | validated on an ESP32-C6, final pass pending | 11 pass, 2 observations, 1 not applicable, the service check in part |
| `hci` | Intel AX201 (built in) as the central, an ESP32-C6-DevKitC-1 as the peripheral | validated on an ESP32-C6, final pass pending | 14 pass, after the fixes they found |
| `serial` on Windows | COM1 of a Windows Server 2022 virtual machine, wired to a simulated board | run on a virtual machine; no real USB-UART adapter on Windows yet | 10 pass (the COM1 session, `uart console`, `probe demo`, a tcp:// session, the suite) |
| `socketcan` | `vcan0`, the kernel's virtual CAN interface, in CI | validated on vcan, no physical adapter yet | every commit |
| `ftdi` (SPI) | nothing yet | experimental: never run on a real chip yet | none |

**Two runs, and what "final pass pending" means.** A backend is run twice. The first run plays
every case on a pre-release of probe, to find defects while they are cheap to fix. The final run
plays the same cases again on a released version, the build users install. As of 2026-12-21 no
physical backend has had its final run: the `serial` and `hci` results below are the first
run, which is why their status says "final pass pending". The Windows run below is on the release
itself, 1.0.0, on a virtual machine.

**Evidence.** Each case links to a capture of its terminal, and each section to the full session
transcripts. The transcripts are the sessions as recorded; the captures are rendered from them.
Every identifier of a device (MAC address, `/dev/serial/by-id` name, the daemon's rendezvous file
name) is replaced by `[masked]` in a transcript and drawn as a solid rectangle in a capture; other
Bluetooth devices in range were filtered out of the scans while they ran. Each capture was checked
by eye for identifiers before it was published. The two benches need no wiring beyond one USB
cable, so there is no wiring photo.

## serial

**Result (first run):** 11 cases pass, 2 observations, 1 case not applicable on this port, and the
service check passes in part (SD). No failure caused by probe's code; one minor probe defect was
found and fixed (below).

In the commands, `P` stands for `probe --backend serial --target <port>`.

| Case | Command | Result | Evidence |
|---|---|---|---|
| S01 | `P info` | PASS | [capture](validation/serial/serial-A-S01.png) |
| S04 | `P uart send xyz --no-read`, then `P uart read -t 1` | PASS | |
| S05 | `P uart write hello`, then `P uart read -t 1` | PASS | [capture](validation/serial/serial-A-S05.png) |
| S07 bis | `P uart send help --expect '^help'`, then `--expect pong` | PASS | [capture](validation/serial/serial-A-S07bis.png) |
| S08 | `P uart write <4096-byte line>`, then `P uart read -t 1` | PASS | [capture](validation/serial/serial-A-S08-fix.png) |
| FW2 | `P uart send "echo <300 bytes>"`, then `P uart send help` | PASS | [capture](validation/serial/serial-A-FW2-fix.png) |
| S11 | `probe --backend serial --target <absent path> uart read` | PASS | [capture](validation/serial/serial-A-S11.png) |
| S12 | the USB cable unplugged under a running daemon | PASS | [capture](validation/serial/serial-A-S12.png) |
| S20 | `make conformance-uart-real TARGET=<port>` | PASS | [capture](validation/serial/serial-A-S20.png) |
| S21 | the same, with `GARBLE=57600` | not applicable | |
| S22 | `P uart send help`; `P uart send printenv --eol crlf` | PASS | [capture](validation/serial/serial-A-S22-fix.png) |
| S23 | `P --baud 57600 uart send help -t 1`, then `--baud 115200` | observation | |
| S24 | `P uart console`, `help`, then Ctrl-] | PASS | [capture](validation/serial/serial-A-S24-fix.png) |
| R01 | `probe-bridge --reset-on-open` on the port | observation | [capture](validation/serial/serial-A-R01.png) |
| SD | the hardened `probe-bridge@.service` unit on the port | PASS, in part | [journal](validation/serial/serial-systemd-root.txt) |

??? note "What each case expects, and the notes"
    - **S01**: `backend: serial`, `protocol: uart`, `shape: stream`, verbs `scan,uart`.
    - **S04**: the first command prints nothing, rc 0; the second reads `xyz` back in another
      process. The console echoes what it receives, so the check was on the echo.
    - **S05**: `wrote 5 byte(s)`, then `hello`.
    - **S07 bis**: rc 0, then rc 1.
    - **S08**: the 4096 bytes read back, same sha256; 3 bursts out of 3 on the fixed firmware.
    - **FW2**: the full answer, then `help` still answers.
    - **S11**: rc 1, one `probe: cannot connect: ...` line, no traceback.
    - **S12**: daemon running, cable unplugged, `P uart read -t 1`, cable plugged back. Expected:
      rc 1 on one line, the daemon gone in under 3 s, `help` answers after the replug. The daemon
      exited 0.13 s after the unplug was detected.
    - **S20**: `RESULT: PASS (virtual == real, content present)`, in 6.2 s, the boot banner captured
      with `--reset-on-open`.
    - **S21**: the wrong rate should read garbled; a USB-Serial-JTAG port has no line rate.
    - **S22**: `commands:` and one prompt; then `ver=pilot-1` and exactly one prompt.
    - **S23**: no line rate on CDC-ACM, both rates answer; the daemon did receive each `--baud`.
    - **S24**: `[probe] attached to`, the answer, `[probe] detached`, rc 0 (driven through `script`).
    - **R01**: the board resets through RTS/DTR without the USB device re-enumerating; the
      bridge's file descriptor stays valid.
    - **SD**: the `[Service]` of `contrib/systemd/probe-bridge@.service`, played as transient
      units with the group `dialout`, then `plugdev`. With `dialout` the service gets `Permission
      denied` (the port is `root:plugdev` on this host); with `plugdev` it runs, opens the port and
      prints `PROBE_BRIDGE_LISTENING 41000`: the hardening does not block the device. Not played:
      a read through the service end to end. The transient units ran with `DynamicUser` instead of
      the `probe` user.

**Defects found.** In probe (minor, fixed): a `probe-bridge` stopped by SIGTERM left its
`--announce` file behind. In the target firmware, not probe (fixed in the firmware): the console
froze on an answer over 256 bytes, and dropped data in a burst over about 2 KiB; S08 and FW2 failed
on the first firmware and pass on the fixed one.

**Known limits.** On USB-Serial-JTAG `--baud` has no physical effect. Opening the port does not
reset the board; `--reset-on-open` does.

??? info "Run details: probe build, host, hardware, firmware, transcripts"
    - **probe:** pre-release commit `c5c6be8` (version string `0.1.0`, wire protocol 1),
      installed from a source archive in a fresh venv, no extra. The announce-file fix is commit
      `0aac0da`; the firmware fix is commit `59241f0`.
    - **Host:** Linux 6.1, Python 3.11.2. No pyserial: the `serial` backend is the standard
      library's termios.
    - **Hardware:** an ESP32-C6-DevKitC-1, chip ESP32-C6 v0.2, USB id `303a:1001`, used as both
      the target and the USB link: the chip's native USB-Serial-JTAG port (CDC-ACM,
      `/dev/ttyACM*`), no separate adapter. One USB data cable, host to the board.
    - **Target firmware:** `conformance/hardware/uart-console-esp32`, ESP32-C6 USB-Serial-JTAG
      variant, ESP-IDF v5.3.2, application image sha256
      `4248ec62e6b412195d7c90e71b637c966aefe94c2f9929bb37b690a3ead43fe1`, from the sources of
      commit `59241f0`. Application flash only; eFuses untouched.
    - **Transcripts:** [first run](validation/serial/serial-A-M4.txt) (S01 to S24, R01, S20, on
      the first firmware), [replay after a reset](validation/serial/serial-A-M4-replay.txt),
      [run on the fixed firmware](validation/serial/serial-A-M4-fix.txt) (S08, FW2, S22, S24),
      [unplug test](validation/serial/serial-A-M4-S12.txt) (S12),
      [service check](validation/serial/serial-systemd-root.txt) (SD, played during the hci
      session; it stopped before the end-to-end read).

??? example "Captures: S20, the byte-for-byte comparison with the virtual model"
    ![S20: make conformance-uart-real, RESULT: PASS](validation/serial/serial-A-S20.png){ width="1100" }

??? example "Captures: S08, a 4096-byte burst read back intact"
    ![S08: 4096 bytes written and read back, same sha256](validation/serial/serial-A-S08-fix.png){ width="1100" }

??? example "Captures: S12, the cable unplugged under a running daemon"
    ![S12: rc 1 on one line, the daemon gone in 0.13 s](validation/serial/serial-A-S12.png){ width="1100" }

## serial on Windows {#serial-on-windows}

**Result:** on 1.0.0 (commit `5cc90b0`), the COM-port medium, the launcher, `probe release`,
`uart console`, `probe demo`, a tcp:// session and a read cut by its bridge work on Windows, against an emulated 16550 COM1
wired to a simulated board and the example target the package ships. No real USB-UART adapter has
been run on Windows yet, so the status is "run on a virtual machine", not "validated" on hardware.

| Case | Command | Result | Evidence |
|---|---|---|---|
| W01 | `P info` | PASS: `backend: serial   protocol: uart   shape: stream   verbs: scan,uart   server: probe-bridge/1.0.0`, then `meta: port=COM1   baud=115200   rx_dropped=0   rx_buf_max=1048576` | |
| W02 | `P uart send help -t 1`, `P uart send status -t 1` | PASS: the board's answers | |
| W03 | `P --baud 74880 info`, then `P info` | PASS: refused in one line, `COM1 refuses 74880 baud 8N1: the port refused the setting (error 87)` (the 16550 takes standard rates only); the next command answers | [capture](validation/windows/windows-W03.png) |
| W04 | `P --baud 9600 uart send "led on" -t 1` | PASS | |
| W05 | `P release` while a `uart read -t 20` holds the bridge, then after it | PASS: `is busy`, exit 1; after W11, `no serial bridge running` | [capture](validation/windows/windows-W05.png) |
| W06 | `probe --backend serial --target PhysicalDrive0 info` (and `\\.\PhysicalDrive0`), `probe --backend socketcan --target can0 info`, a `tcp://` address and a `HOST:PORT` without its scheme under `--backend serial` (a space after it, an IPv6 address included), an ssh address with no port (`pi@raspberrypi`) and its scp form (`user@host:/dev/ttyUSB0`), an IPv6 address with an empty zone id, an empty or blank `--target`, a blank `ESP_PROBE` | PASS: refused before any open, in one line each, exit 2 for every usage error | |
| W07 | `P uart console`: keys, Enter, Ctrl-C, Ctrl-] | PASS: Ctrl-C reached the board as 0x03, Ctrl-] detached, exit 0 | [capture](validation/windows/windows-W07.png) |
| W08 | the test suite of the `5cc90b0` sdist on the virtual machine | PASS: 2334 passed, 321 skipped, each skip naming what the host lacks | |
| W09 | `probe demo` | PASS: the same output as on Linux | |
| W10 | `probe info`, `scan`, `gatt enum`, `gatt read`, `gatt write`, `gatt read` over tcp:// against `python -m espilon_probe.examples.toy_target` | PASS: `locked`, `ok`, `open` | |
| W11 | the bridge of that `uart read -t 20` killed (TerminateProcess) while the read waits | PASS: `the connection closed after 7.9s, before the read was over ...`, exit 1, not a silent end at 20 s | [capture](validation/windows/windows-W05.png) |

In the commands, `P` stands for `probe --backend serial --target COM1`.

??? info "Run details and transcript"
    - **probe:** 1.0.0, the wheel and the sdist built from commit `5cc90b0` of
      `probe-dev/1.0-rc1`, copied to the virtual machine and checked there against their sha256
      (section 0 of the transcript prints `Get-FileHash` for both), the wheel installed in a fresh
      venv, run from PowerShell on 21 December 2026. The wheel run is
      `espilon_probe-1.0.0-py3-none-any.whl`{ .esp-nw }, sha256
      `4fe3ce07a2d6d694164c040b115c18bda59c046aa323b17d09109b2dd42fcb0b`; the sdist run,
      `db2eee6456064bbbfebc81bae41fe15efc0c5372548a35a70a7cc0ebd7a7ed56`.
    - **Why the released wheel is the one run here:** the commit after `5cc90b0` changes this
      section, the transcript, the W03 and W05 captures and their two lines of the image manifest,
      says at the top of this page that the run is on the release itself, with the test that
      holds that sentence, moves the Windows version note of the FAQ, the serial page, the roadmap
      and one test's docstring from 1.0.0rc8 to 1.0.0, and updates the test that holds this
      paragraph: eleven files, none of them a file the wheel is built from (`src/`, `pyproject.toml`, `README.md`,
      `LICENSE`, `MANIFEST.in`). While this page names the current version, a test
      (`tests/test_docs_review_v7.py`) fails as soon as a later commit changes one of those inputs. The build stamps the wheel with
      the time of the last commit that changed one of them, so the release head builds this
      wheel, byte for byte. The sdist holds the docs and the tests, so the released one differs
      from the one run here by those eleven files.
    - **Host:** Windows Server 2022 (10.0.20348) under QEMU/KVM, Python 3.12.10.
    - **Line:** the guest's COM1, an emulated 16550, connected to a socket on the host where a
      board simulator answers (boot banner, `board> ` prompt, help, status, led, reboot).
    - **Transcript:** [W01 to W11, the console and the suite](validation/windows/windows-vm-com1.txt).

??? example "Captures: W03, W05 with W11, and W07"
    ![W03: 74880 refused by COM1 in one line, then the port answers](validation/windows/windows-W03.png){ width="1100" }

    ![W05 and W11: probe release while another command holds the bridge, the bridge killed during that read, then after it](validation/windows/windows-W05.png){ width="1100" }

    ![W07: uart console on the Windows console, Ctrl-C to the board, Ctrl-] to detach](validation/windows/windows-W07.png){ width="1100" }

## hci

**Result (first run):** 14 cases pass. The probe defects found on the first run were fixed, then the
cases they touched were played again; H07 (with its btmon witness) and H11 (the unplug) were
played after the fixes.

In the commands, `H` stands for `probe --backend hci`. Handles read on this firmware: firmware
version `0x000f`, unlock `0x0012`, secret `0x0014`.

| Case | Command | Result | Evidence |
|---|---|---|---|
| H01 | `H info`, with and without `--target` | PASS | [capture](validation/hci/hci-A-p4-H01.png) |
| H02 | `H scan -t 5` | PASS | [capture](validation/hci/hci-A-H02.png) |
| H03 | `H scan -t 1`; `-t 8`; `ESP_PROBE_SCAN_SECS=2 H scan`; `H scan -t 8 -c 1` | PASS | [capture](validation/hci/hci-A-H03.png) |
| H04 | `H --target probe-gatt gatt enum` | PASS | [capture](validation/hci/hci-A-p4-H04.png) |
| H05 | the eight steps of `conformance/tapes/gatt_smoke.json` | PASS | [capture](validation/hci/hci-A-p4-H05.png) |
| H06 | the daemon stopped; `H --target probe-gatt gatt read 0x0014` | PASS | [capture](validation/hci/hci-A-p4-H06.png) |
| H07 | `gatt write --no-response`, then `gatt write`, under btmon | PASS | [capture](validation/hci/hci-A-H07.png), [btmon](validation/hci/hci-A-H07-att.txt) |
| H08 | `H --target <board address> gatt read 0x000f` | PASS | |
| H09 | `H --target probe-gatt gatt read <UUID>` | PASS | |
| H10 | `H --target absent-xyz gatt enum` | PASS | [capture](validation/hci/hci-A-H10.png) |
| H11 | the board unplugged under a held link, then plugged back | PASS | [unplugged](validation/hci/hci-A-H11b.png), [replugged](validation/hci/hci-A-H11c.png) |
| H12 | `H sniff -w x.pcap -t 2` | PASS | [capture](validation/hci/hci-A-H12.png) |
| H13 | `H scan` without the `[hci]` extra | PASS | [capture](validation/hci/hci-A-H13.png) |
| CONF | `make conformance-gatt-real TARGET=<board address>` | PASS | [capture](validation/hci/hci-A-p4-CONF.png) |

??? note "What each case expects, and the notes"
    - **H01**: `protocol: ble`, `shape: transaction`; without a target only `scan`, and `gatt`
      refused with a hint to pass `--target`. The first run showed `gatt` without a target: fixed,
      then passed.
    - **H02**: a `probe-gatt` line with manufacturer data `0xffff` + `pilot`.
    - **H03**: about 1, 8 and 2 s; the last returns well before 8 s (`-c 1` returned in 0.30 s).
    - **H04**: the three test characteristics, by UUID, sorted by handle, the same order on two
      links. The first run's order varied: fixed, then passed.
    - **H05**: `pilot-1`; `ATT error 0x02` rc 1; `ATT error 0x03` rc 1; `00000000`; `ok`;
      `00000000`; `ok`; `pilot-secret`. The first run failed: with bleak 3 the ATT errors came out
      as a bleak exception name. Fixed, then passed.
    - **H06**: `00000000`: a new link starts locked, so H05 held one link across processes.
    - **H07**: `ok`, `pilot-secret`. On the air the `--no-response` write is an ATT Write Command
      (0x52), the plain one a Write Request (0x12); the other Write Requests of the trace are
      BlueZ's own at each connection.
    - **H08**: `pilot-1`, the peripheral named by its address.
    - **H09**: `pilot-1`, the characteristic named by its UUID
      `00000002-e5b1-4f00-9c00-70726f626500`.
    - **H10**: rc 1 in under 15 s, `no advertising BLE peripheral named 'absent-xyz' found`
      (8.3 s).
    - **H11**: rc 1 on one line within 30 s, then `pilot-1` after the replug: rc 1 in 8.2 s, no
      traceback, and the next command reads `pilot-1`.
    - **H12**: refused, no `x.pcap`: BLE sniffing is not a 1.0 feature (rc 1 on this build; rc 2
      expected on the release candidate).
    - **H13**: rc 1, one line naming `pip install 'espilon-probe[hci]'`.
    - **CONF**: `virtual == real by uuid`, twice in a row; after each run the link is closed and
      the board advertises again.

**Defects found.** In probe, all fixed: ATT errors raised by bleak 3 were not mapped to their ATT
code (this one blocked the release); `info` without a target listed `gatt`; the line order of
`gatt enum` varied between links. In the conformance harness, fixed: stopping the real leg left the
BLE link open in bluetoothd.

**Known limits.** probe uses BlueZ's default adapter (usually `hci0`); there is no adapter
selection in 1.0. The firmware also exposes three standard SIG characteristics, listed by
`gatt enum`. On the air the unlock value handle is `0x0013`, one past the `0x0012` that `gatt enum`
prints: bleak numbers a characteristic by its declaration.

??? info "Run details: probe build, host, hardware, firmware, transcripts"
    - **probe:** pre-release commit `095acf6` (version string `0.1.0`, wire protocol 1), extra
      `[hci]` with bleak 3.1.0; the fixes (commit `713aefc`) replayed, and H07 and H11 played, on
      `9fded95` (still `0.1.0`), which also fixed the harness. The case without `[hci]` ran in a
      second venv of the same commit.
    - **Host:** Linux 6.1, Python 3.11.2, BlueZ 5.66 (`bluetoothctl`), dbus-fast 5.2.0.
    - **Hardware:** the central is the host's built-in Intel AX201, `hci0`, HCI and LMP 5.2. The
      peripheral is an ESP32-C6-DevKitC-1, chip ESP32-C6 v0.2, USB id `303a:1001` (power and
      console only), advertising as `probe-gatt`. No wiring: the board is powered over USB.
    - **Target firmware:** `conformance/hardware/gatt-peripheral-esp32`, ESP32-C6 build, ESP-IDF
      v5.3.2, application image sha256
      `a5b888b369591e4f8c129dbef9762402b5f12e278047cc6530d1f9424dddfdb1`. No pairing, no
      bonding.
    - **Transcripts:** [first run](validation/hci/hci-A-C6.txt) (H01 to H13, with the serial
      console of the board as a witness of each BLE connection),
      [replay after the fixes](validation/hci/hci-A-C6-p4.txt) (H01, H04, H05, H06, CONF),
      [the unplug](validation/hci/hci-A-C6-H11.txt) (H11), [the btmon witness](validation/hci/hci-A-C6-H07.txt)
      (H07) and its [ATT extract](validation/hci/hci-A-H07-att.txt), filtered to the link with the
      board (the raw trace, which held other devices, was deleted).

??? example "Captures: H05, the GATT smoke tape on one held link"
    ![H05: eight steps, ATT errors 0x02 and 0x03 by name, one link](validation/hci/hci-A-p4-H05.png){ width="1100" }

??? example "Captures: CONF, the virtual and real GATT legs compared by UUID"
    ![CONF: make conformance-gatt-real, RESULT: PASS](validation/hci/hci-A-p4-CONF.png){ width="1100" }

## socketcan

Validated on `vcan0` by the CI `vcan` job on every commit: the socketcan tests (none may skip),
`make conformance-can`, and `wirecheck --strict` against `probe-bridge --medium socketcan`. No
physical CAN adapter has been validated.

## ftdi (SPI)

Not run on real hardware. `probe` marks it experimental: one stderr line when it opens, and
`backend: ftdi (experimental)` in `probe info`.
