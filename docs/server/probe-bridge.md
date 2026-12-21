---
description: "Deploy probe-bridge to put a real device on the network for probe: run it by hand, as a hardened systemd service, or in a container, behind a tunnel."
search_fr: serveur, déployer, service, exposer un appareil, réseau
search:
  boost: 5
---

# Deploy probe-bridge

`probe-bridge` puts a real device on the probe wire: it opens the device (a tty, a CAN interface, a
BLE peripheral, an FT232H) and serves it on a TCP port. `probe` on another machine then drives the
device with `--backend virtual --target tcp://...`, exactly as it drives a lab. It ships with
`espilon-probe`; there is no separate package.

Every option is in the [probe-bridge reference](../reference/cli/probe-bridge.md).

## Run it by hand

```console
$ probe-bridge --medium serial --endpoint /dev/ttyUSB0 --listen 127.0.0.1:41000 --idle-timeout 0
PROBE_BRIDGE_LISTENING 41000
```

On the same machine:

```console
$ probe --backend virtual --target tcp://127.0.0.1:41000 uart send help
```

`--idle-timeout 0` keeps it running with nobody connected; the default (120 s) suits the daemons
`probe` starts itself.

A serial bridge run this way locks its device as the one `probe` starts does, in your
`/tmp/espilon-probe-<uid>-locks`: a `probe --backend serial --target /dev/ttyUSB0` of yours is
then refused in one line (`already served by a probe-bridge started by hand or as a service`)
instead of starting a second bridge on the same line. Use this one through its port, as above
([One bridge per device](../hardware/serial.md#one-bridge-per-device)).

## Security: no authentication, no encryption

Whoever reaches the port drives the device: reads, writes, resets. So:

- A bridge `probe` starts for you serves only you: it refuses another user of the machine. The
  daemon that `probe --backend serial|socketcan|hci|ftdi` starts runs with `--announce`, makes up
  a session token, writes it only into its announce file (mode 0600, in your private runtime
  directory) and refuses every connection that does not present it, before it touches the device.
  Another account can find the loopback port, but gets `token required: this bridge serves only
  the user who started it` and nothing else.
- That protection is for the bridge `probe` starts. A bridge you run by hand with `--listen` and
  no `--announce`, the systemd unit below, and the workstation end of an `ssh -L` forward are
  reachable by every local user of the machine they listen on. Run them where you trust every
  account, or not at all. The token is not network authentication either: it travels in clear.
- Another user can still connect and hold the daemon (it serves one connection at a time) for
  about a second per connection, again and again: they cannot drive the device, but they can make
  your command wait. Their connections do not keep the daemon alive: it still retires after its
  idle timeout. Root and administrators can read your announce file, as they can open the device.
  The runtime directory holding that file must be yours alone: on Linux and macOS one another
  user owns or can enter is refused, and on Windows an `ESPILON_PROBE_RUNTIME` another account
  owns, or may list, read or write, is refused too (the default, `%TEMP%`, is your own).
- `--listen` on anything but a loopback address is refused (exit 2) unless `--allow-remote` is
  given. Use `--allow-remote` only on a network you control end to end.
- To reach a bridge from your workstation, tunnel to its loopback port (`BRIDGE_HOST` is the
  machine the bridge runs on, as you reach it with ssh):

    ```console
    $ ssh -N -L 41000:127.0.0.1:41000 BRIDGE_HOST
    $ probe --backend virtual --target tcp://127.0.0.1:41000 info
    ```

    A WireGuard link to a loopback-bound port works the same way.

![probe-bridge refuses to listen beyond loopback without --allow-remote](../assets/demos/bridge-remote@2x.gif){ width="927" }

## As a systemd service

The repository ships a hardened template unit, `contrib/systemd/probe-bridge@.service`. It is not
in the wheel: take it from the sdist (`espilon_probe-<version>.tar.gz`, folder `contrib/systemd/`)
or a checkout of the repository; the commands below run from that folder's parent. The instance
name picks `/etc/probe-bridge/<instance>.env`.

### 1. Install probe-bridge in its own venv

Debian, Ubuntu and most distributions refuse `sudo pip install` into the system Python (PEP 668,
`externally-managed-environment`). Give the service its own venv under `/opt`:

```console
$ sudo python3 -m venv /opt/probe-bridge
$ sudo /opt/probe-bridge/bin/pip install espilon-probe
$ /opt/probe-bridge/bin/probe-bridge --help
```

For BLE, add the `[hci]` extra (`'espilon-probe[hci]'`).

### 2. Find the group that owns the device

The service runs as an unprivileged `probe` user, which needs the group of the device node:

```console
$ ls -l /dev/ttyACM0
crw-rw----+ 1 root plugdev 166, 0 Dec 19 14:59 /dev/ttyACM0
$ stat -c %G /dev/ttyUSB0
```

The group differs from one device to the next: on Debian 12 an ESP32-C6 on its native USB port
(`/dev/ttyACM0`) was `root:plugdev`, as measured on the tested board, while a USB-UART adapter
(`/dev/ttyUSB0`) is usually `root:dialout`. An FT232H gets the group of your udev rule; `hci` needs
the group your BlueZ D-Bus policy allows (often `bluetooth`).

### 3. Install the unit and point it at the venv

```console
$ sudo useradd --system --no-create-home --shell /usr/sbin/nologin probe
$ sudo install -m 0644 contrib/systemd/probe-bridge@.service /etc/systemd/system/
$ sudo systemctl edit probe-bridge@.service
```

`systemctl edit` opens an override file; put in it the venv's path and the device's group (an
empty `ExecStart=` first clears the unit's own, as systemd requires before replacing it):

```ini
[Service]
ExecStart=
ExecStart=/opt/probe-bridge/bin/probe-bridge --medium ${MEDIUM} --endpoint ${ENDPOINT} --listen ${LISTEN} --baud ${BAUD} --idle-timeout 0 $EXTRA_ARGS
SupplementaryGroups=plugdev
```

`SupplementaryGroups=` in an override adds to the unit's (`dialout`). For one device only, edit
the instance instead (`sudo systemctl edit probe-bridge@c6`). Then the instance file and the start:

```console
$ sudo mkdir -p /etc/probe-bridge
$ printf 'MEDIUM=serial\nENDPOINT=/dev/ttyACM0\n' | sudo tee /etc/probe-bridge/c6.env
$ sudo systemctl daemon-reload
$ sudo systemctl enable --now probe-bridge@c6
$ journalctl -u probe-bridge@c6
```

| Key of the `.env` file | Meaning | Default |
|---|---|---|
| `MEDIUM` | `serial`, `socketcan`, `hci` or `ftdi` | required |
| `ENDPOINT` | `/dev/ttyUSB0`, `can0`, a BLE address, `ftdi://...` | required |
| `LISTEN` | `host:port` | `127.0.0.1:41000` |
| `BAUD` | line rate of a serial medium | `115200` |
| `EXTRA_ARGS` | more `probe-bridge` options | empty |

The unit runs as the unprivileged `probe` user with `--idle-timeout 0`. Without the override,
its `ExecStart` is `/usr/local/bin/probe-bridge`.

### One `.env` per medium

```text
# /etc/probe-bridge/uart0.env: a USB-UART adapter
MEDIUM=serial
ENDPOINT=/dev/serial/by-id/<your-adapter>
BAUD=115200

# /etc/probe-bridge/can0.env: a CAN interface, brought up beforehand with ip link
MEDIUM=socketcan
ENDPOINT=can0
LISTEN=127.0.0.1:41001

# /etc/probe-bridge/lock.env: a BLE peripheral (the service user needs BlueZ access)
MEDIUM=hci
ENDPOINT=<peripheral address>
LISTEN=127.0.0.1:41002

# /etc/probe-bridge/flash.env: an SPI flash on an FT232H (experimental)
MEDIUM=ftdi
ENDPOINT=ftdi://ftdi:232h/1
LISTEN=127.0.0.1:41003
```

One instance per device, each on its own port: `systemctl enable --now probe-bridge@can0`. Two
instances that name the same serial device do not both serve it. The unit sets `PrivateTmp=yes`
and binds one directory on `/tmp` for all its instances, `/run/probe-bridge`, which systemd creates
as root, owned by `probe` and closed to every other account (`RuntimeDirectory=`,
`RuntimeDirectoryMode=0700`, `RuntimeDirectoryPreserve=yes`, `BindPaths=/run/probe-bridge:/tmp`).
Every instance takes its lock there, so the second one refuses (`already served by a probe-bridge
started by hand or as a service`, in its journal) and systemd retries it every 5 s until the first
stops. No local account can create that directory first: the service does not depend on the host's
shared `/tmp`, where another account could make the `probe` user's lock directory before it and
keep every instance from starting. Checked on Debian 12 (systemd 252) and Debian 13 (systemd 257)
as PID 1: both outcomes, with a squatted `/tmp/espilon-probe-<uid>-locks` in the host's `/tmp` (the
first instance serves, the second refuses and takes over once the first stops); on systemd 252,
`systemd-analyze security` scores the unit 3.6.

### A board nobody reads

A service keeps reading its line whether a client is connected or not, into a buffer of 1 MiB
(`rx_buf_max`). In front of a board that talks and that nobody reads, the buffer fills and the
oldest bytes are dropped (`rx_dropped` counts them). Both are on the `meta:` line of `probe info`
(`meta: port=/dev/ttyACM0   baud=115200   rx_dropped=0   rx_buf_max=1048576`). The journal
reports the first drop at once, then at most once a minute what was dropped since:
`serial-rx: buffer still full, N more byte(s) dropped since the last note (dropped=TOTAL)`.

### When the device goes away

Unplugged, reset by a USB-Serial/JTAG chip that re-enumerates, or its interface removed: the bridge
ends the stream it serves (the client prints what came, then `probe: the connection closed ...`,
exit 1) and exits with status 1 and one line, `probe-bridge: <device> went away (unplugged, or its
line closed); exiting with status 1`. `Restart=on-failure` starts it again 5 s later; while the
device is absent, each start fails in one line (the device cannot be opened, status 1) and is
retried every 5 s, which stays under systemd's default start limit (5 starts in 10 s), so the
service serves again within about 5 s of the device's return. A bridge that retires for a reason of
its own exits 0 and is not restarted: `systemctl stop`, `--idle-timeout`, or another bridge that
took its device. Checked on Debian 12 (systemd 252) and Debian 13 (systemd 257) as PID 1, with a
pseudo-terminal for the device: the read in progress through an `ssh -L`-like relay exits 1, four
failed starts 5 s apart while the device is away, and the service serves again once it is back.

Two edge cases of the shared directory: instances given different `User=` by drop-ins share
`/run/probe-bridge`, which systemd re-owns to the user of each instance it starts, so keep one user
for all of them; and `systemctl clean --what=runtime` removes the directory, locks included, even
under a running instance, so run it only with every instance stopped.

### Check that the service reaches the device

```console
$ systemctl status probe-bridge@c6
$ journalctl -u probe-bridge@c6 -n 5 --no-pager
$ probe --backend virtual --target tcp://127.0.0.1:41000 info
```

The journal shows `PROBE_BRIDGE_LISTENING 41000` once the port is open; `Permission denied` means
the `probe` user lacks the group of the device. The unit keeps device nodes visible (no device
ACL), on purpose: the medium is a device.

### Update

```console
$ sudo /opt/probe-bridge/bin/pip install --upgrade espilon-probe
$ sudo systemctl restart 'probe-bridge@*'
```

## A simulated target in a container

To serve a Python target (see [Write a target](write-a-target.md)) in a container, the target
must listen on every interface of the container, which `serve()` refuses unless told
explicitly. The two example targets take `--listen` and `--allow-remote` for that, like
`probe-bridge`; here the toy lock, from the installed package:

```dockerfile
FROM python:3.12-slim
RUN pip install --no-cache-dir 'espilon-probe==1.0.*'
EXPOSE 41000
CMD ["python", "-m", "espilon_probe.examples.toy_target", "--listen", "0.0.0.0:41000", "--allow-remote"]
```

For your own target, `COPY mytarget.py /app/` and run `python /app/mytarget.py` instead.
`espilon-probe==1.0.*` takes the newest 1.0 release. You can also pin it
(`espilon-probe==1.0.0`), or copy the wheel file in and install that:

```dockerfile
COPY espilon_probe-1.0.0-py3-none-any.whl /tmp/
RUN pip install --no-cache-dir /tmp/espilon_probe-1.0.0-py3-none-any.whl
```

```console
$ docker build -t mytarget .
$ docker run --rm -p 127.0.0.1:41000:41000 mytarget
$ probe --target tcp://127.0.0.1:41000 info
```

Publish the port on the host's loopback only (`-p 127.0.0.1:...`), as above: the wire has no
authentication, and `--allow-remote` inside the container must not become an open port on your
network. For your own target, pass `allow_remote=True` to `serve()` behind an explicit option the
same way.
