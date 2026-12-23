---
description: "Lancer deux cibles d'exemple, une serrure BLE et un bus CAN, et les piloter avec probe : info, scan, lectures et écritures GATT, une capture CAN lue avec tshark."
---

# Votre première cible

!!! note "Langue"
    Cette page, [l'accueil](../index.md), [l'installation](install.md) et [le shell](shell.md)
    existent en français.
    Toutes les autres pages de la documentation sont en anglais. Les sorties de `probe` restent en
    anglais : ce sont celles que vous verrez.

`probe demo` faisait tourner une cible à l'intérieur du processus `probe`. Dans une vraie séance,
la cible est ailleurs : un lab, un appareil simulé, un `probe-bridge` devant du matériel. Cette
page lance les deux cibles d'exemple livrées avec probe comme des processus à part et les pilote
comme vous en piloterez n'importe quelle autre : une serrure BLE (des transactions) et un bus CAN
(des trames que vous capturez dans un pcap et lisez avec tshark).

Lancez les cibles avec le Python du venv où probe est installé (une fois le venv activé, le
`python` ci-dessous est celui-là ; un Python du système répond `No module named 'espilon_probe'`),
voir [Installation : les cibles d'exemple](install.md#the-example-targets). L'étape 5 demande
`tshark`, le Wireshark en ligne de commande (`apt install tshark` sous Debian et Ubuntu).

!!! lab "Sur un lab Espilon plutôt"
    Le lab [probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial){ lang="en" hreflang="en" }
    d'Espilon Learn est une carte UART, pas les deux cibles ci-dessous : il ne répond qu'à `scan`
    et `uart`, les verbes de la [page UART](../protocols/uart.md), et les étapes 1 à 7 emploient
    les cibles d'exemple. Démarrez le lab, puis dirigez `probe` vers le port qu'affiche son
    panneau :

    ```console
    $ export ESP_PROBE=tcp://espilon.net:PORT
    $ probe info
    $ probe uart send status
    ```

    ??? example "Une vraie séance sur ce lab, enregistrée le 20 décembre 2026"
        Le code d'appairage est celui de cette séance, le drapeau est masqué.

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

## 1. Lancer une cible {#1-start-a-target}

Dans un premier terminal :

```console
$ python -m espilon_probe.examples.toy_target
PROBE_BRIDGE_LISTENING 41000
```

Elle sert la serrure jouet de `probe demo` sur `127.0.0.1:41000`. Laissez-la tourner.

## 2. Diriger `probe` vers elle {#2-point-probe-at-it}

![Une cible en TCP : info, scan, puis des lectures GATT et une écriture sur la serrure jouet](../assets/demos/toy-gatt@2x.gif){ width="945" }

Dans un second terminal, dites à `probe` où est la cible. `ESP_PROBE` est l'adresse du backend
`virtual`, celui par défaut :

```console
$ export ESP_PROBE=tcp://127.0.0.1:41000
$ probe info
backend: virtual   protocol: ble   shape: transaction   verbs: scan,gatt   server: probe-bridge/1.0.0
meta: peripheral=demo-door-lock
```

`--target tcp://127.0.0.1:41000` fait la même chose pour une seule commande. Passons à la
serrure :

```console
$ probe scan
name            addr               rssi
demo-door-lock  00:DE:00:00:00:01  -40
$ probe gatt enum
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R
$ probe gatt read 0x0003
locked
$ probe gatt write 0x0002 01
ok
$ probe gatt read 0x0003
open
```

Une caractéristique se désigne par son handle (`0x0003`) ou par son UUID tel que `gatt enum` le
liste (`demo-0003-door`). Une valeur s'affiche en texte quand elle est imprimable, en hexadécimal
sinon.

## 3. Retenir la cible {#3-remember-the-target}

`probe use` enregistre des valeurs par défaut pour que vous n'ayez plus à les répéter :

```console
$ probe use virtual --target tcp://127.0.0.1:41000
$ probe use --show
$ probe use --clear
```

Ordre de priorité : une option de la ligne de commande, puis l'environnement (`ESP_PROBE_BACKEND`,
`ESP_PROBE_TARGET`), puis `probe use`, puis la valeur intégrée. `ESP_PROBE` vient en dernier : le
backend `virtual` ne le lit que si rien au-dessus n'a fixé de cible, et `probe` le signale sur
stderr quand une valeur de `probe use` le masque. Voir
[Environnement et codes de sortie](../reference/environment.md) (en anglais).

## 4. Capturer un bus dans un pcap {#4-capture-a-bus-to-a-pcap}

![Un bus CAN vers un pcap, lu avec tshark, puis une requête et sa réponse](../assets/demos/can-capture@2x.gif){ width="747" }

Arrêtez la serrure (Ctrl-C) et lancez le bus CAN jouet dans le premier terminal :

```console
$ python -m espilon_probe.examples.can_target
PROBE_BRIDGE_LISTENING 41001
```

Il porte un battement de cœur sur l'identifiant `0x100` toutes les 100 ms et le régime moteur sur
`0x0c0` toutes les 200 ms, et répond à une requête OBD-II. Dans le second terminal :

```console
$ export ESP_PROBE=tcp://127.0.0.1:41001
$ probe info
backend: virtual   protocol: can   shape: packet   verbs: scan,sniff,inject,replay,can   server: probe-bridge/1.0.0
meta: bus=toy
$ probe scan
id
0x100
0xc0
$ probe sniff -w bus.pcap -t 2
captured 30 frame(s) -> bus.pcap
```

Le nombre varie d'une trame environ d'une fois à l'autre. `sniff` s'arrête tout seul : après `-t`
secondes, à `-c` trames, ou après 30 secondes si vous ne donnez ni l'un ni l'autre ; avec `-c` seul,
il attend ses trames jusqu'à 60 secondes. Le fichier est un pcap standard, avec le type de lien
SocketCAN (227), et chaque trame porte l'heure de sa capture.

## 5. Le lire avec tshark {#5-read-it-with-tshark}

```console
$ tshark -r bus.pcap
$ tshark -r bus.pcap -Y "can.id == 0x0c0"
$ tshark -r bus.pcap -Y "can.id == 0x0c0" -V
```

La première commande liste toutes les trames, la deuxième garde celles du régime moteur, la
troisième les détaille une à une, données comprises (`0c b0` : 0x0cb0 = 3248, divisé par 4 = 812 tr/min). Wireshark ouvre le même fichier. `probe` ne dissèque jamais : l'analyse reste dans
les outils que vous connaissez déjà.

## 6. Envoyer une trame et attraper la réponse {#6-send-a-frame-and-catch-the-answer}

```console
$ probe can send 0x7df 02010c
sent
$ probe can dump -w answer.pcap -c 20
captured 20 frame(s) -> answer.pcap
$ tshark -r answer.pcap -Y "can.id == 0x7e8"
```

`can send` est un `inject` avec des arguments CAN : un identifiant d'arbitrage et des données en
hexadécimal. La requête `02 01 0c` (OBD-II, mode 01, PID 0c) reçoit sa réponse sur `0x7e8` :
`04 41 0c 0c b0`. `can dump` est `sniff` sous un autre nom. `probe replay -r answer.pcap` renvoie
une capture sur le bus ; il refuse un pcap dont le type de lien n'est pas celui du bus.

## 7. Quand quelque chose ne va pas {#7-when-something-goes-wrong}

Chaque échec tient en une ligne sur stderr, avec un code de sortie : `1` quand l'opération a
échoué, `2` quand la commande elle-même est fausse.

```console
$ probe gatt enum
probe: 'gatt' is not supported on protocol 'can' (supported: scan, sniff, inject, replay, can)
$ probe sniff -w x.pcap -t 1 --channel 3
probe: --channel: protocol 'can' advertises no channels
$ probe --target tcp://127.0.0.1:1 info
probe: cannot connect: [Errno 111] Connection refused
```

La première et la dernière sortent avec `1`, la deuxième avec `2`. `PROBE_DEBUG=1` affiche la
trace Python derrière un échec, pour un rapport de bug.

## Et ensuite {#next}

- Taper moins sur un lab, à partir de la 1.1 : [Le shell](shell.md).
- Utiliser un vrai adaptateur : [Matériel réel](../hardware/index.md) (en anglais).
- Mettre un appareil sur le réseau : [Déployer probe-bridge](../server/probe-bridge.md) (en anglais).
- Écrire votre propre cible, et vérifier avec `wirecheck` qu'elle parle le protocole :
  [Écrire une cible](../server/write-a-target.md) (en anglais).
