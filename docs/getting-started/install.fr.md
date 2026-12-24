---
description: "Installer probe avec pip ou pipx, les extras [hci] et [ftdi] pour le BLE et le SPI réels, les plateformes prises en charge et les cibles d'exemple."
---

# Installation

!!! note "Langue"
    Cette page, [l'accueil](../index.md), [votre première cible](first-target.md) et
    [le shell](shell.md) existent en français. Toutes les autres pages de la documentation sont en anglais.

`espilon-probe` est testé sous Python 3.10 à 3.13. L'installation de base ne dépend de rien
d'autre que la bibliothèque standard de Python ; les deux backends matériels qui ont besoin d'une
bibliothèque native viennent en extras.

## Avec pip {#with-pip}

Sous Linux ou macOS, dans un terminal (la même première ligne que celle des labs Espilon) :

```console
$ python3 -m venv ~/probe && source ~/probe/bin/activate
$ pip install espilon-probe
$ probe --version
espilon-probe 1.1.2 (wire protocol 1)
```

Sous Windows, dans PowerShell (la deuxième ligne autorise cette fenêtre à lancer le script
d'activation du venv) :

```powershell
py -m venv probe
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
probe\Scripts\activate
pip install espilon-probe
probe --version
```

Pour joindre un lab Espilon, donnez à probe le port qu'affiche son panneau : `export
ESP_PROBE=tcp://espilon.net:PORT` sous Linux ou macOS, `$env:ESP_PROBE="tcp://espilon.net:PORT"`
dans PowerShell.

Un nouveau terminal démarre hors du venv : activez-le de nouveau (`source ~/probe/bin/activate`, ou
`probe\Scripts\activate` dans PowerShell) avant d'appeler `probe`. L'installation donne deux
commandes : `probe`, le client, et `probe-bridge`, le serveur qui met un vrai appareil sur le
réseau (voir [Déployer probe-bridge](../server/probe-bridge.md), en anglais).

## Avec pipx {#with-pipx}

```console
$ pipx install espilon-probe
```

pipx donne à `probe` son propre environnement et le met dans votre `PATH`.

## Une version précise {#a-given-version}

Fixez la version avec `==`. pip ignore une version candidate (une version qui contient `rc`) sauf
si vous la demandez : `--pre` prend la version la plus récente, candidate comprise, et un
intervalle comme `espilon-probe==1.1.*` ne prend pas une pré-version.

```console
$ pip install espilon-probe==1.1.2
$ pip install --pre espilon-probe
```

Depuis un fichier wheel téléchargé avec une version publiée, vérifiez-le avec le sha256 publié
avant de l'installer :

```console
$ sha256sum espilon_probe-1.1.2-py3-none-any.whl
$ pip install './espilon_probe-1.1.2-py3-none-any.whl[hci]'
```

### Les cibles d'exemple {#the-example-targets}

Les deux cibles d'exemple utilisées par ces pages sont livrées dans le paquet : une serrure BLE et
un bus CAN, chacune un petit serveur sur votre propre machine. Lancez-les avec le Python du venv
où probe est installé (une fois le venv activé, `python` est celui-là) :

```console
$ python -m espilon_probe.examples.toy_target
PROBE_BRIDGE_LISTENING 41000
$ python -m espilon_probe.examples.can_target
PROBE_BRIDGE_LISTENING 41001
```

pipx garde son environnement pour lui et ne vous offre pas de Python à y appeler : installez dans
un venv comme ci-dessus pour lancer les exemples.

## Extras : vrai BLE et FT232H {#extras-real-ble-and-ft232h}

| Extra | Installe | Pour | Remarques |
|---|---|---|---|
| `[hci]` | `bleak>=0.21` | `--backend hci`, le vrai GATT BLE par l'adaptateur de la machine | Linux avec BlueZ |
| `[ftdi]` | `pyftdi>=0.55` | `--backend ftdi`, le SPI par un FT232H ou un FT2232H | demande libusb ; expérimental |

```console
$ pip install 'espilon-probe[hci]'
$ pip install 'espilon-probe[ftdi]'
$ pipx install 'espilon-probe[hci,ftdi]'
```

Un extra n'est importé que par le backend qui en a besoin. Choisir `--backend hci` sans `[hci]`
échoue sur une seule ligne, qui donne la commande `pip install` à lancer.

Les backends `serial` et `socketcan` n'ont besoin d'aucun extra : ils utilisent la bibliothèque
standard (termios, et les sockets `PF_CAN` du noyau).

## Plateformes {#platforms}

| Plateforme | Ce qui marche |
|---|---|
| Linux | `virtual`, `serial`, `hci` ; `socketcan` (validé sur vcan, pas encore sur un adaptateur physique) ; `ftdi` (expérimental) ; ce qui a tourné sur quel matériel est dans [Matériel testé](../hardware/validation.md) (en anglais) |
| macOS | pas encore validé : le code de `virtual` et de `serial` (périphériques `/dev/cu.*`) est là ; `socketcan` et `hci` y sont refusés ; `ftdi` n'y a jamais tourné |
| Windows (PowerShell) | les labs, `probe demo` et le backend `virtual` ; `--backend serial` sur un port COM (`--target COM3`) et `uart console`, éprouvés sur une machine virtuelle Windows Server 2022 dont le COM1 est relié à une carte simulée ; adaptateurs USB-UART réels pas encore validés ; `socketcan`, `hci` et `ftdi` y sont refusés en une ligne ([détails](../hardware/serial.md#on-windows), en anglais) |

## Droits sous Linux {#permissions-on-linux}

- Adaptateurs série (`/dev/ttyUSB*`, `/dev/ttyACM*`) : votre utilisateur doit appartenir au
  groupe propriétaire du périphérique, en général `dialout` (sur certains systèmes `plugdev` :
  vérifiez avec `ls -l /dev/ttyACM0`).
- FT232H : une règle udev qui donne à votre utilisateur l'accès au périphérique USB.
- BLE : l'accès à BlueZ par D-Bus, qu'une session de bureau a normalement.

Détails par backend : [Matériel réel](../hardware/index.md) (en anglais).

## Depuis une copie des sources {#from-a-source-checkout}

```console
$ git clone https://github.com/EspilonOrg/espilon-probe
$ cd espilon-probe
$ python3 -m venv .venv
$ .venv/bin/pip install '.[hci]'
$ .venv/bin/probe demo
```

## Dépannage {#depannage}

**`ensurepip is not available`** à la création du venv (Debian, Ubuntu) : le module venv y est un
paquet à part. Installez-le, puis créez de nouveau le venv :

```console
$ sudo apt install python3-venv
```

**`running scripts is disabled on this system`** à l'activation du venv (Windows PowerShell) :
PowerShell refuse par défaut les scripts non signés. Autorisez-les pour cette fenêtre seulement,
puis activez :

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
probe\Scripts\activate
```

**`No module named 'espilon_probe'`** au lancement d'une cible d'exemple : ce `python` n'est pas
celui du venv. Activez d'abord le venv, ou appelez son propre Python (`~/probe/bin/python`).

**`probe: command not found`** dans un nouveau terminal : activez de nouveau le venv.

**`probe: cannot connect: [Errno 111] Connection refused`** (`[WinError 10061]` sous Windows) :
rien n'écoute sur ce port. Pour une cible tcp:// sur une autre machine, probe ajoute `(is the lab started, and is the port
the one its panel shows?)` : sur un lab, le lab n'est pas lancé, il s'est arrêté, ou le port
n'est pas celui qu'affiche son panneau ; lancez-le et recopiez le port. Avec votre propre cible,
lancez-la d'abord.

**`uart read` n'affiche rien**, et stderr dit `probe: the device sent nothing within 1.0s (try
-t 3, or send it something: probe uart send help; else a probe uart console open elsewhere takes
its output)` : l'appareil n'a rien dit pendant l'attente. Beaucoup de cartes n'écrivent qu'au
démarrage ou quand on le leur demande : envoyez une commande, ou attendez plus longtemps. `uart send` dit
de même `probe: the device sent no reply within 1.0s (...)`. Sur une vraie carte, vérifiez le
débit (`--baud`) puis le câblage (le TX de l'adaptateur sur le RX de la cible, et une masse
commune). En dernier, quittez (F12 ou Ctrl-]) une `probe uart console` restée ouverte dans un
autre terminal, qui recevrait la sortie.

```console
$ probe uart send help
$ probe uart read -t 3
```

**Quitter la console UART, clavier AZERTY.** Appuyez sur **F12** (depuis probe 1.1.1 ; Fn+F12 sur
certains portables). Avec une version plus ancienne, c'est Ctrl-], qui change de place. Sous Linux, `]` se tape avec AltGr+`)` :
la touche de détachement est **Ctrl+AltGr+`)`** (vérifié avec la disposition `fr` de
libxkbcommon et dans le terminal de GNOME, où Ctrl+`$` envoie un simple `$`). Sous Windows, c'est
l'inverse : les tables de la disposition française (`kbdfr.dll`) donnent à Ctrl+`$` l'octet de
Ctrl-], la touche de détachement y est donc **Ctrl+`$`**. Plus de détails sur la page
[UART](../protocols/uart.md#interactive-console) (en anglais).

## Mise à jour {#upgrade}

```console
$ pip install --upgrade espilon-probe
$ pipx upgrade espilon-probe
```

L'interface de commande est figée dans toute la série 1.x : un verbe ou une option ne disparaît
pas avant la 2.0.
