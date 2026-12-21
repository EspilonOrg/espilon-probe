---
description: "Rehearse ESP32 secure boot and flash encryption on a virtual chip: burn keys and eFuses, write images, read the boot verdict."
search_fr: fusibles, démarrage sécurisé, chiffrement de la flash, clé, image
search:
  boost: 3
---

# ESP32 eFuse and secure boot

Harden an ESP32 the way Espressif's tools do: burn the key blocks and the eFuses that enable
secure boot and flash encryption, read-protect a key, write signed and encrypted images, reboot
and read the verdict in the boot log. On a **virtual** target only, by design: every step here is
irreversible on silicon.

The fields, key purposes and flash layout are those of the **ESP32-C3, ESP32-S3 and ESP32-C6**
(secure boot V2, key blocks `key0` to `key5`, `SPI_BOOT_CRYPT_CNT`, the bootloader at `0x0`). The
original ESP32 has another layout (`FLASH_CRYPT_CNT`, `ABS_DONE_0`, the bootloader at `0x1000`):
the sequence below does not apply to it as written.

!!! lab "Try it on an Espilon lab"
    The [ESP32 Secure Boot Hardening](https://learn.espilon.net/learn/labs/lab-esp32-secure-boot) lab on
    Espilon Learn runs this protocol. Start the lab, then point `probe` at the port its panel shows.
    Against the lab, the commands of this page run without `--backend` and `--target`.

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe esp summary
    $ probe uart read
    ```

    `PORT` is the number on the lab's panel. In PowerShell, the first line is:

    ```powershell
    $env:ESP_PROBE="tcp://espilon.net:PORT"
    ```

| Property | Value |
|---|---|
| Shape | `op_console`: transactions, plus the boot log as a read-only console |
| Verbs | `scan`, `esp` (`summary`, `burn-key`, `burn-efuse`, `read-protect`, `write-flash`, `read-flash`, `reboot`), `uart read` |
| Real backend | none, by choice: on silicon use `espefuse` and `espsecure` |
| Capture | none; `probe uart read` shows the boot log |
| Reference | [`probe esp`](../reference/cli/esp.md) |

## Why virtual only

An eFuse bit can be burnt once and never cleared. A wrong key, a wrong purpose or the wrong order
and the chip refuses to boot, for good. A virtual target lets you learn and rehearse the exact
sequence, see what each step changes and what the ROM decides at boot, and make the mistakes where
they cost nothing. The verbs use the real field names, key purposes and regions of those chips, so
on an ESP32-C3, S3 or C6 the sequence transfers to `espefuse` unchanged (table below).

## The verbs

```console
$ probe esp summary
$ probe esp burn-key key0 secure_boot_digest0 --data 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
$ probe esp burn-key key1 xts_aes_128 --data 00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff
$ probe esp burn-efuse SECURE_BOOT_EN 1
$ probe esp burn-efuse SPI_BOOT_CRYPT_CNT 1
$ probe esp read-protect key1
$ probe esp write-flash bootloader 00
$ probe esp write-flash --encrypt app 00
$ probe esp read-flash app
$ probe esp reboot
$ probe uart read
```

- `summary` prints the eFuse fields, the key blocks with their purpose, and the flash and
  secure-boot state. A read-protected key block shows as `[read-protected]`, never its bytes.
- `burn-key BLOCK PURPOSE --data HEX` writes a key block (`key0` to `key5`) once.
- `burn-efuse FIELD VALUE` burns a named field; a bit only goes from 0 to 1, like the real fuse.
- `read-protect BLOCK` sets the read-disable bit of a key block.
- `write-flash [--encrypt] REGION HEX` writes an image you built and signed or encrypted off the
  device (`bootloader`, `app`, `nvs`, ...); `read-flash REGION` reads it back, as ciphertext when
  the region is encrypted and its key is read-protected. The image is given **as hex on the
  command line**, not as a file name: see [an image file](#an-image-file) below.
- `reboot` recomputes what the ROM decides (secure boot verified or not, flash encryption on or
  off) and rewrites the boot log, which `probe uart read` then shows.

The keys and signatures are made on your machine with `espsecure` (`generate_signing_key`,
`digest_sbv2_public_key`, `generate_flash_encryption_key`, `sign_data`, `encrypt_flash_data`):
`probe esp` stores, burns and checks the results, as the chip does. The values in the examples
above are placeholders.

## An image file

`write-flash` takes the image's bytes as one hex argument. To pass a file, let the shell turn it
into hex (`od` is on every Linux and macOS system):

```console
$ probe esp write-flash --encrypt app "$(od -An -v -tx1 app.bin | tr -dc 0-9a-f)"
```

A command-line argument has a size limit, and hex doubles the size of the image: on Linux one
argument is at most 128 KiB, so the image is at most about **64 KiB**; on Windows the whole command
line is at most 32,767 characters, about 16 KiB of image. A real application is often larger:
`probe esp` is for rehearsing the sequence, and a small image you built goes through every step.

## From espefuse and esptool

| Espressif tool | With probe (virtual target) |
|---|---|
| `espefuse.py summary` | `probe esp summary` |
| `espefuse.py burn_key BLOCK_KEY0 digest.bin SECURE_BOOT_DIGEST0` | `probe esp burn-key key0 secure_boot_digest0 --data <hex>` |
| `espefuse.py burn_key BLOCK_KEY1 xts.bin XTS_AES_128_KEY` | `probe esp burn-key key1 xts_aes_128 --data <hex>` |
| `espefuse.py burn_efuse SECURE_BOOT_EN 1` | `probe esp burn-efuse SECURE_BOOT_EN 1` |
| `espefuse.py burn_efuse SPI_BOOT_CRYPT_CNT 1` | `probe esp burn-efuse SPI_BOOT_CRYPT_CNT 1` |
| `espefuse.py burn_efuse DIS_PAD_JTAG 1` | `probe esp burn-efuse DIS_PAD_JTAG 1` |
| `espefuse.py read_protect_efuse BLOCK_KEY1` | `probe esp read-protect key1` |
| `esptool.py write_flash 0x0 bootloader-signed.bin` | `probe esp write-flash bootloader <hex>` |
| `esptool.py write_flash --encrypt 0x10000 app.bin` | `probe esp write-flash --encrypt app <hex>` (a file: [an image file](#an-image-file)) |
| `esptool.py read_flash 0x10000 0x4000 out.bin` | `probe esp read-flash app` |
| reset the board | `probe esp reboot` |
| `screen /dev/ttyUSB0 115200` (boot log) | `probe uart read` |
