---
description: "probe shell est une invite qui garde votre lab Espilon entre deux commandes : collez son adresse une fois, puis tapez read, write, send ou ls."
search:
  boost: 3
---

# Le shell

!!! note "Langue"
    Cette page, [l'accueil](../index.md), [l'installation](install.md) et
    [votre première cible](first-target.md) existent en français. Toutes les autres pages de la
    documentation sont en anglais. Les messages de `probe` restent en anglais : ce sont ceux que
    vous verrez.

`probe shell` est une invite de commande pour un lab. Vous collez l'adresse du lab une seule fois,
puis vous tapez des commandes courtes : `read 0x0003` au lieu de `probe gatt read 0x0003`.

!!! warning "Arrive avec probe 1.1"
    Le shell n'est pas dans la version que `pip install espilon-probe` installe aujourd'hui (1.0) :
    `probe shell` y est une commande inconnue. Cette page décrit ce qu'apporte la 1.1. D'ici là, tous
    les labs marchent avec les commandes ordinaires : [Votre première cible](first-target.md).

## Se connecter à un lab {#connect-to-a-lab}

Lancez le lab sur Espilon Learn, ouvrez le shell, puis collez la ligne que donne le panneau du lab :

```text
$ probe shell
probe shell: type help, or exit to leave.
Start a lab on its page, then paste its ESP_PROBE line here.
probe> export ESP_PROBE=tcp://espilon.net:PORT
connected to espilon.net:PORT: uart
commands: info scan console read send write   (help for more)
line rate: not set. If what you read is garbage, try another: baud 9600
probe(espilon.net:PORT)>
```

- La ligne PowerShell (`$env:ESP_PROBE="..."`) et l'adresse seule marchent aussi.
- Quand `ESP_PROBE` existe déjà, le shell se connecte tout seul.
- Si le lab démarre encore, le shell l'attend, 15 secondes au plus. Ctrl-C arrête l'attente.
- Pour un autre lab, ou un autre port du même lab, collez l'autre adresse.

`help` liste ce que ce lab sait faire, et `help read` montre les options d'une commande.

## Un lab UART {#a-uart-lab}

La carte de bienvenue du lab
[probe tutorial: your first five minutes](https://learn.espilon.net/learn/labs/lab-probe-tutorial){ lang="en" hreflang="en" } :

```text
probe(espilon.net:PORT)> send led on
welcome> led on
led: on
welcome>
probe(espilon.net:PORT)> send status
welcome> status
welcome board rev A
  line      uart 115200 8N1
  uptime    00:00:08
  led       on
  pairing   4B06-88FC
  claimed   no
welcome>
```

- `send` se passe de guillemets : le texte part comme vous l'avez tapé. Commencez-le par un guillemet
  (`send "a # b"`) quand il contient un `#` ou un `|` isolé.
- Des caractères illisibles signalent un mauvais débit. `baud 9600` le change pour les commandes
  suivantes, et `baud` seul l'affiche.
- `console` ouvre la console interactive. Ctrl-] vous ramène au shell.

## Un lab BLE {#a-ble-lab}

Ici sur la [serrure jouet](first-target.md) fournie avec `probe` :

```text
probe(127.0.0.1:41000)> ls
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R
probe(127.0.0.1:41000)> name 0x0003 door
door is 0x0003
probe(127.0.0.1:41000)> read door
locked
probe(127.0.0.1:41000)> ls
0x0001  demo-0001-model  R
0x0002  demo-0002-key  W
0x0003  demo-0003-door  R  [door]
```

`name` donne un nom à un handle, pour ne plus recopier de numéros. `name` seul liste les noms, et
`name -d door` en oublie un. Ils durent jusqu'à ce que vous quittiez le shell. Les entrées Bluetooth
standard, comme le nom de l'appareil, sont étiquetées par `ls` sans que vous fassiez rien.

## Un lab CAN {#a-can-lab}

```text
probe(espilon.net:PORT)> scan -t 2
probe(espilon.net:PORT)> name 0x7E0 ecu
probe(espilon.net:PORT)> send ecu 021003
probe(espilon.net:PORT)> sniff -w bus.pcap -t 10
```

`name` marche aussi sur les identifiants CAN. Les captures sont les mêmes fichiers pcap que hors du
shell.

## Quand le lab s'arrête {#when-the-lab-stops}

Prenez votre temps : rien ne se perd pendant que vous réfléchissez, et un second terminal peut
utiliser le lab en même temps. Quand le lab s'arrête ou atteint sa durée limite, l'invite le dit :

```text
probe(espilon.net:PORT)> read door
probe: cannot connect: [Errno 111] Connection refused
The lab does not answer: it may have stopped or reached its time limit. Start it again on its page, then paste its new ESP_PROBE line here.
probe(espilon.net:PORT, lost)>
```

Relancez-le et collez la nouvelle ligne : le port change à chaque lancement. Si ce qui répond à
l'ancienne adresse s'annonce autrement, votre commande ne lui est pas envoyée. Deux labs qui
s'annoncent de la même façon se ressemblent : vérifiez l'adresse sur la page de votre lab.

`disconnect` quitte le lab sans l'arrêter : cela se fait sur sa page. `exit` ou Ctrl-D ferme le shell.

## Du shell à la ligne de commande {#from-the-shell-to-the-command-line}

Le shell lance les commandes ordinaires. Une ligne copiée d'un cours marche telle quelle, avec ou
sans `probe` devant, et `cli` affiche la dernière commande comme vous la taperiez dans un terminal ou
un script :

```text
probe(127.0.0.1:41000)> cli
probe --target tcp://127.0.0.1:41000 gatt read 0x0003
```

| Commande | Ce qu'elle fait |
|---|---|
| `connect` | se connecter à un lab, ou réessayer la dernière adresse |
| `disconnect` | quitter le lab, qui continue de tourner |
| `name` | nommer un handle BLE ou un identifiant CAN |
| `baud` | régler ou afficher le débit d'un lab UART |
| `cli` | afficher la dernière commande sous sa forme longue |
| `help` | lister les commandes, ou montrer les options d'une seule |
| `exit` | quitter le shell |

Tab complète les commandes, les noms et les handles que `ls` a montrés ; pas sous Windows, où Python
n'a pas readline.

## Limites {#limits}

- Le shell est fait pour les labs et les cibles simulées (`tcp://`). Pour un appareil branché à votre
  machine, utilisez les commandes avec [`--backend`](../hardware/index.md) (en anglais).
- Ni tubes ni scripts : utilisez `cli`, puis un terminal ordinaire.
- Essayé sous Linux et sous Windows Server 2022. Pas encore sous macOS.
