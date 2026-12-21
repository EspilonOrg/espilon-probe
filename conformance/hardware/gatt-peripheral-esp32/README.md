# gatt-peripheral-esp32 - real-hardware leg of the BLE GATT conformance test

This is the ESP-IDF counterpart of the virtual GATT reference model in `conformance/gatt_server.py`,
serving the shared attribute table `conformance/ble_attrs.py` as a NimBLE peripheral. One source,
`main/gatt_peripheral.c`, builds for the classic **ESP32** (Xtensa) and the **ESP32-C6** (RISC-V).

```text
probe --backend hci --target probe-gatt gatt ...      # this firmware, through the host adapter
   ==  (by uuid, value for value)  ==
probe --backend virtual gatt ...                     # conformance/gatt_server.py
```

It is a conformance TEST fixture. Like the rest of `conformance/`, it is NOT shipped in the
`espilon-probe` wheel. It carries no flag and no challenge content, and it does no pairing.

## What the peripheral serves

| | |
|---|---|
| Advertising | connectable, name `probe-gatt`, manufacturer data company `0xFFFF` (reserved for tests) + ASCII `pilot` |
| Service `00000001-e5b1-4f00-9c00-70726f626500` | Device Info |
| `fw_version` `...0002...` | read: `pilot-1`. A write is ATT `0x03` Write Not Permitted |
| Service `00000010-...` | Lock |
| `unlock` `...0011...` | write and write-without-response. `01020304` unlocks, any other value is acknowledged and changes nothing. A read is ATT `0x02` Read Not Permitted |
| `secret` `...0012...` | read: `00000000` until unlocked, then `pilot-secret`. A write is ATT `0x03` |

The ATT errors come from the static permissions, enforced by the stack before the firmware sees the
request. The unlocked state belongs to the link: it is cleared on every connect and every disconnect,
and only one central can be connected at a time (advertising stops while it is). A fresh link
therefore always starts locked, which is what makes the "relock after reconnect" case of the
hardware protocol meaningful.

`tests/test_gatt_firmware_port.py` reads this source and holds every value, UUID (byte order
included), flag and the per-link reset to the Python model.

## Handles

The stack assigns the handles: the GAP (`0x1800`) and GATT (`0x1801`) services come first, so the
vendor characteristics do not sit at the pilot handles `0x0003`/`0x0006`/`0x0008` of `ble_attrs.py`.
In addition, bleak over BlueZ reports a characteristic's declaration handle (read in the bleak
source, to be confirmed on the first run). The real leg therefore keys characteristics by UUID, the
documented fallback of `docs/design/ble-gatt.md` section 3.4: a discovery `gatt enum` gives the real
handle of each UUID, the tape's handles are translated through the table, and the run prints the
real layout (`real layout (record-then-encode, ...)`) so it can be recorded into `ble_attrs.py`.

## Build

ESP-IDF v5.3.2. One build directory per target, each with its own `sdkconfig`:

```
source ~/esp-idf/export.sh
idf.py -B build-esp32   -DSDKCONFIG=build-esp32/sdkconfig   -DIDF_TARGET=esp32   build
idf.py -B build-esp32c6 -DSDKCONFIG=build-esp32c6/sdkconfig -DIDF_TARGET=esp32c6 build
```

`sdkconfig.defaults` is shared (NimBLE, peripheral role only, one connection, no SMP, no stored
keys); `sdkconfig.defaults.esp32` puts the dual-mode controller in BLE-only mode;
`sdkconfig.defaults.esp32c6` pins the only eFuse-free ROM-log choice.

## Flash

Application flash only, over the board's own USB port:

```
idf.py -B build-esp32 -DSDKCONFIG=build-esp32/sdkconfig -p /dev/ttyUSB0 flash
idf.py -B build-esp32c6 -DSDKCONFIG=build-esp32c6/sdkconfig -p /dev/ttyACM0 flash
```

**Never touch an eFuse.** No `espefuse`, no `idf.py efuse-*`, no `encrypted-flash`, no `secure-*`.
Before a flash, the produced `sdkconfig` must not set `CONFIG_SECURE_BOOT`,
`CONFIG_SECURE_FLASH_ENC_ENABLED` or `CONFIG_EFUSE_VIRTUAL` to `y`, nor any `CONFIG_BOOT_ROM_LOG_`
other than `ALWAYS_ON`. `tests/test_hardware_firmware_safety.py` holds the defaults files to an
allowlist of options reviewed as eFuse-free.

## Operator log

The console (UART0 at 115200 on the ESP32; UART0 and the USB-Serial-JTAG port on the C6) prints one
line at start with the address to use for `--target <MAC>`, and one line per connect, unlock and
disconnect:

```text
I (...) probe-gatt: advertising as probe-gatt, address XX:XX:XX:XX:XX:XX (public), mfg ffff+pilot
I (...) probe-gatt: connected (conn 1), locked
I (...) probe-gatt: unlocked (conn 1)
I (...) probe-gatt: disconnected; reason=0x13, relocked
```

The log is not a fidelity surface; the GATT ops are.

## Conformance run

The first finds the board by its advertisement, the second names it:

```
make conformance-gatt-real
make conformance-gatt-real TARGET=AA:BB:CC:DD:EE:FF
```

It needs the `[hci]` extra and a powered host adapter, and skips (exit 77) when either, or the
board, is absent. Two advertising reference peripherals at once is a bring-up error (exit 2): power
one off or pass `TARGET`. It brings up its own hci bridge daemon on a fresh link, plays
`conformance/tapes/gatt_smoke.json` on both legs, and exits 0 only if every step matches (enum by
UUID and properties, every value, ATT error, stderr and exit code exactly) and the tape's own oracle
holds on both sides.
