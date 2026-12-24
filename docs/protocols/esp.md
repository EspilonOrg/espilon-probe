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
- `burn-key BLOCK PURPOSE --data HEX` writes a key block (`key0` to `key5`) once;
  `--data-file FILE` reads the key from a file instead (since 1.1.2).
- `burn-efuse FIELD VALUE` burns a named field; a bit only goes from 0 to 1, like the real fuse.
- `read-protect BLOCK` sets the read-disable bit of a key block.
- `write-flash [--encrypt] REGION HEX` writes an image you built and signed or encrypted off the
  device (`bootloader`, `app`, `nvs`, ...); `read-flash REGION` reads it back, as ciphertext when
  the region is encrypted and its key is read-protected. The image is given as hex on the
  command line, or as a file with `--data-file FILE`: see [an image file](#an-image-file) below.
- `reboot` recomputes what the ROM decides (secure boot verified or not, flash encryption on or
  off) and rewrites the boot log, which `probe uart read` then shows.

The keys and signatures are made on your machine with `espsecure` (`generate_signing_key`,
`digest_sbv2_public_key`, `generate_flash_encryption_key`, `sign_data`, `encrypt_flash_data`):
`probe esp` stores, burns and checks the results, as the chip does. The values in the examples
above are placeholders.

## An image file

`--data-file FILE` reads the image, or the key of `burn-key`, from a file, as raw bytes: the
`.bin` that `espsecure` or your build writes, not hex. It replaces the hex argument; giving both is
an error.

```console
$ probe esp write-flash --encrypt app --data-file app.bin
$ probe esp burn-key key1 xts_aes_128 --data-file xts.bin
```

Before connecting, probe refuses a file it cannot read, an empty one, and one larger than a wire
message can carry: the content travels as hex inside one message of at most 8 MiB, so a little
under 4 MiB of it. The error gives the exact limit and sends nothing. A target may accept less:
the regions of a virtual chip have their own sizes.

The hex form has the command line's limits, and hex doubles the size of the image: on Linux one
argument is at most 128 KiB, about 64 KiB of image; the Windows `cmd` prompt takes 8191
characters, about 4 KiB of image (8 KiB already fails). Use `--data-file` there.

## From espefuse and esptool

| Espressif tool | With probe (virtual target) |
|---|---|
| `espefuse.py summary` | `probe esp summary` |
| `espefuse.py burn_key BLOCK_KEY0 digest.bin SECURE_BOOT_DIGEST0` | `probe esp burn-key key0 secure_boot_digest0 --data-file digest.bin` |
| `espefuse.py burn_key BLOCK_KEY1 xts.bin XTS_AES_128_KEY` | `probe esp burn-key key1 xts_aes_128 --data-file xts.bin` |
| `espefuse.py burn_efuse SECURE_BOOT_EN 1` | `probe esp burn-efuse SECURE_BOOT_EN 1` |
| `espefuse.py burn_efuse SPI_BOOT_CRYPT_CNT 1` | `probe esp burn-efuse SPI_BOOT_CRYPT_CNT 1` |
| `espefuse.py burn_efuse DIS_PAD_JTAG 1` | `probe esp burn-efuse DIS_PAD_JTAG 1` |
| `espefuse.py read_protect_efuse BLOCK_KEY1` | `probe esp read-protect key1` |
| `esptool.py write_flash 0x0 bootloader-signed.bin` | `probe esp write-flash bootloader --data-file bootloader-signed.bin` |
| `esptool.py write_flash --encrypt 0x10000 app.bin` | `probe esp write-flash --encrypt app --data-file app.bin` |
| `esptool.py read_flash 0x10000 0x4000 out.bin` | `probe esp read-flash app` |
| reset the board | `probe esp reboot` |
| `screen /dev/ttyUSB0 115200` (boot log) | `probe uart read` |
