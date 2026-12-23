---
title: "probe, la ligne de commande de la couche physique"
description: "probe pilote BLE, CAN, UART, Zigbee, JTAG, SPI, I2C, sub-GHz et les eFuses de l'ESP32 avec les mêmes commandes, sur un lab Espilon, une cible simulée ou du vrai matériel."
search:
  boost: 2
---

# probe, la ligne de commande de la couche physique

![Bannière d'Espilon probe : le sigma en pixels d'Espilon, puis « ESPILON / probe, physical-layer CLI, probe.espilon.net »](assets/brand/probe-banner.png){ .esp-banner width="1188" height="336" loading="eager" }

!!! note "Langue"
    Quatre pages existent en français : cet accueil, [l'installation](getting-started/install.md),
    [votre première cible](getting-started/first-target.md) et [le shell](getting-started/shell.md). Toutes les autres pages de la
    documentation sont en anglais, et le disent en tête de page.

<p class="esp-lead">Une seule ligne de commande pour capturer, injecter, rejouer et lire des
registres sur la radio et les bus matériels : les mêmes commandes sur un lab Espilon, sur un
appareil simulé et, pour l'UART et le BLE, sur le vrai, et pour le CAN par SocketCAN (validé sur
vcan) ; chaque capture est un pcap standard pour Wireshark.</p>

## Ce qu'il fait {#what-it-does}

<div class="esp-cases" markdown>
<div class="esp-case" markdown>

### Capturer un bus dans un pcap

Un bus CAN, un canal Zigbee ou une bande sub-GHz, pendant une durée bornée, puis l'ouvrir dans
Wireshark. [CAN](protocols/can.md), [Zigbee](protocols/zigbee.md), [Sub-GHz](protocols/subghz.md).

```console
$ probe --backend socketcan --target can0 sniff -w bus.pcap -t 10
$ tshark -r bus.pcap
```

[Matériel réel](hardware/index.md#what-runs-on-real-hardware) : le CAN par `socketcan` (validé sur
vcan) ; Zigbee et sub-GHz sur les labs et les cibles simulées seulement en 1.0.

</div>
<div class="esp-case" markdown>

### Injecter une trame, rejouer une capture

Envoyer une trame construite à la main, ou rejouer une capture telle qu'elle a été entendue.
[CAN](protocols/can.md#replay), [Sub-GHz](protocols/subghz.md#replay-a-fixed-code).

```console
$ probe --backend socketcan --target can0 can send 0x7df 02010c
$ probe replay -r fob.pcap
```

[Matériel réel](hardware/index.md#what-runs-on-real-hardware) : le CAN par `socketcan` ; le
sub-GHz sur les labs et les cibles simulées seulement en 1.0.

</div>
<div class="esp-case" markdown>

### Lire des registres, extraire le contenu d'une puce

Une EEPROM I2C, une flash SPI, la mémoire d'un cœur arrêté, vers une image brute.
[I2C](protocols/i2c.md), [SPI](protocols/spi.md), [JTAG](protocols/jtag.md).

```console
$ probe i2c read --addr 0x50 --reg 0x00 -n 16
$ probe spi dump --len 0x1000000 -w flash.bin
```

[Matériel réel](hardware/index.md#what-runs-on-real-hardware) : le SPI par `ftdi`, expérimental
(jamais lancé sur une vraie puce) ; l'I2C et le JTAG sur les labs et les cibles simulées en 1.0, un
backend réel en 1.1.

</div>
<div class="esp-case" markdown>

### Parler à une console UART

Envoyer une commande et lire sa réponse dans un script, ou tenir une console interactive.
[UART](protocols/uart.md).

```console
$ probe --backend serial --target /dev/ttyACM0 uart send help
$ probe --backend serial --target /dev/ttyACM0 uart console
```

[Matériel réel](hardware/index.md#what-runs-on-real-hardware) : `serial`, validé sur la console USB
native d'un ESP32-C6 ; les adaptateurs USB-UART ne sont pas encore validés.

</div>
<div class="esp-case" markdown>

### Lire et écrire en BLE GATT

Lister les caractéristiques d'un périphérique, les lire, les écrire, sur une seule liaison tenue.
[BLE](protocols/ble.md).

```console
$ probe --backend hci --target my-lock gatt enum
$ probe --backend hci --target my-lock gatt write 0x0014 01
```

[Matériel réel](hardware/index.md#what-runs-on-real-hardware) : `hci`, validé sur un ESP32-C6.

</div>
<div class="esp-case" markdown>

### Simuler votre propre appareil

Servir en Python un appareil que vous modélisez, sur le protocole de probe, et vérifier qu'il le
parle correctement. [Écrire une cible](server/write-a-target.md).

```console
$ python my_target.py
$ python -m espilon_probe.bridges.wirecheck tcp://127.0.0.1:41000 --strict
```

</div>
</div>

Les mêmes verbes pilotent tous les protocoles, avec les mêmes options, la même sortie et les mêmes
codes de retour. Entre un lab et un vrai appareil, seuls `--backend` et `--target` changent ; le
client n'utilise que la bibliothèque standard de Python.

## L'installer et l'essayer {#install-it-and-try-it}

```console
$ pip install espilon-probe
$ probe demo
```

[Installation](getting-started/install.md) donne les commandes pour Windows PowerShell. `probe demo`
lance une serrure BLE jouet fournie avec l'outil et la pilote avec le vrai client : aucun matériel,
rien à configurer.

![probe demo : une serrure BLE jouet pilotée par le vrai client, sans matériel](assets/demos/probe-demo@2x.gif){ width="792" }

## Sur un lab Espilon {#on-an-espilon-lab}

Commencez par le lab
[probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial){ lang="en" hreflang="en" }
sur Espilon Learn, où il porte ce titre anglais : sans points, environ cinq minutes, une carte de
bienvenue sur une console série qui vous guide dans vos premières commandes. Puis le lab
[U-Boot Debug Header Secrets](https://learn.espilon.net/learn/labs/lab-uart-bootloader){ lang="en" hreflang="en" }. Chaque
[page de protocole](protocols/index.md) qui a un lab commence par lui. Lancez le lab, puis dirigez
`probe` vers le port qu'affiche son panneau :

```console
$ export ESP_PROBE=tcp://espilon.net:PORT
$ probe info
```

`PORT` est le numéro affiché sur le panneau du lab. Dans PowerShell, la première ligne
est :

```powershell
$env:ESP_PROBE="tcp://espilon.net:PORT"
```

Une vraie séance sur le lab tutoriel probe d'Espilon Learn, enregistrée le 2026-12-20 avec
le client : le code d'appairage est celui de cette séance, chaque lancement du lab en fait un
nouveau, et le flag est masqué ici. La carte garde son état entre deux commandes, si bien que
`status` voit la LED que `led on` a allumée :

```{.console .no-copy .esp-notab}
$ export ESP_PROBE=tcp://espilon.net:PORT
$ probe info
backend: virtual   protocol: uart   shape: stream   verbs: scan,uart   server: espilon-lab-kit/1.0.0
$ probe uart read

  _________
  \             E S P I L O N
   \            welcome board
   /
  /________     physical-layer CLI · probe.espilon.net

  boot: welcome board rev A, uart 115200 8N1
  boot: console ready. You are talking to it through probe.
  boot: type 'help' to see what this board can do.
  boot: docs at probe.espilon.net (FR: probe.espilon.net/fr/)

welcome>
$ probe uart send "led on"
welcome> led on
led: on
welcome>
$ probe uart send status
welcome> status
welcome board rev A
  line      uart 115200 8N1
  uptime    00:00:24
  led       on
  pairing   5FA1-8FDF
  claimed   no
welcome>
$ probe uart send "claim 5FA1-8FDF"
welcome> claim 5FA1-8FDF
pairing code 5FA1-8FDF accepted.

  flag      ESPILON{...}

Submit it on the lab page. Then, two next steps:
  1. a real console: the beginner lab "U-Boot Debug Header Secrets"
     (lab-uart-bootloader), same uart verbs, and a baud to find
  2. the documentation: probe.espilon.net (FR: probe.espilon.net/fr/)
welcome>
```

Arrive avec la 1.1 : [le shell](getting-started/shell.md), une invite où vous collez l'adresse du lab
une seule fois, puis tapez `send led on` ou `read 0x0003`.

Ce que chaque protocole fait aujourd'hui sur du vrai matériel, et ce qui y a été validé, est sur la
page [Matériel réel](hardware/index.md#what-runs-on-real-hardware) (en anglais).

## Et ensuite {#where-to-go-next}

| Vous voulez | Lisez |
|---|---|
| Piloter votre première cible | [Votre première cible](getting-started/first-target.md) |
| Voir l'invite pour les labs qui arrive en 1.1 | [Le shell](getting-started/shell.md) |
| Comprendre les backends, les formes et les captures | [Concepts](concepts.md) (en anglais) |
| Utiliser un vrai adaptateur (série, SocketCAN, BLE, FT232H) | [Matériel réel](hardware/index.md) et [Matériel testé](hardware/validation.md) (en anglais) |
| Mettre un appareil sur le réseau pour `probe` | [Déployer probe-bridge](server/probe-bridge.md) (en anglais) |
| Simuler votre propre appareil | [Écrire une cible](server/write-a-target.md) (en anglais) |
| Écrire un serveur dans un autre langage | [Protocole réseau v1](reference/wire-protocol.md) (en anglais) |
| Savoir ce qui n'est pas dans la 1.0 | [Feuille de route](roadmap.md) (en anglais) |

## Ce que `probe` n'est pas {#what-probe-is-not}

`probe` fait des entrées et sorties en direct et des captures normalisées. Les captures sont des
fichiers pcap standard, que vous analysez avec vos outils habituels (tshark, Wireshark). Ce n'est
pas un dissecteur, et il ne traite pas les protocoles IP, qui ont déjà leurs clients éprouvés.
