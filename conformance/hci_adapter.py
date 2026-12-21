"""The REAL side of the GATT conformance, driven by the SHIPPED `probe --backend hci` client.

The BLE twin of `pty_adapter.RealDeviceSide` (docs/design/ble-gatt.md section 4.1): no pty, no
device thread. The device is the flashed reference peripheral (conformance/hardware/
gatt-peripheral-esp32/), the medium is the host adapter (BlueZ, through bleak). We bring up the
persistent hci bridge daemon for that peripheral and announce it to the SAME rendezvous file the
`probe --backend hci --target <addr>` client looks up, so every tape step rides the daemon's ONE held
BLE link, exactly as an operator's discrete `probe gatt` invocations do.

The harness owns the daemon's lifetime (isolated rendezvous, terminated on teardown), so each run
opens a FRESH link: the peripheral clears its unlock state per connection, and the tape's first
secret read must see the locked sentinel.

Also here: `find_reference_peripherals`, the presence check that keeps the real leg from ever running
against a board that is not there. It identifies the peripheral AUTHORITATIVELY by name AND by its
manufacturer data (company 0xFFFF, payload "pilot"); a device that only shares the name is not it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

from espilon_probe.backends.serial import _child_env, _target_key

_READY_PREFIX = "PROBE_BRIDGE_LISTENING"

# The reference peripheral's advertisement (gatt_peripheral.c, MFG_DATA / DEVICE_NAME).
PERIPHERAL_NAME = "probe-gatt"
PERIPHERAL_COMPANY_ID = 0xFFFF
PERIPHERAL_MFG_PAYLOAD = b"pilot"

# Presence scan window: several advertising intervals of the firmware's default (fast) interval.
_PRESENCE_SCAN_SECONDS = 5.0


def matches_reference(name, manufacturer_data) -> bool:
    """True iff one advertisement is the reference peripheral: exact name AND exactly the manufacturer
    data {0xFFFF: b"pilot"}. Anything else, including the right name with other vendor bytes, is not
    the reference peripheral (never guessed)."""
    if name != PERIPHERAL_NAME or not isinstance(manufacturer_data, dict):
        return False
    try:
        mfg = {int(k): bytes(v) for k, v in manufacturer_data.items()}
    except (TypeError, ValueError):
        return False
    return mfg == {PERIPHERAL_COMPANY_ID: PERIPHERAL_MFG_PAYLOAD}


def find_reference_peripherals(scan=None) -> list[str]:
    """The addresses of every advertising reference peripheral, deduplicated, in discovery order.

    `scan` returns an iterable of (address, name, manufacturer_data); the default scans the host
    adapter through bleak. Any failure of the scan itself raises: the caller decides whether that is
    a skip (no adapter) or an error, nothing here turns a failure into "absent"."""
    rows = _bleak_scan(_PRESENCE_SCAN_SECONDS) if scan is None else scan()
    found: list[str] = []
    for address, name, mfg in rows:
        if matches_reference(name, mfg) and address not in found:
            found.append(address)
    return found


def _bleak_scan(seconds: float):
    import asyncio

    import bleak

    async def _scan():
        seen = await bleak.BleakScanner.discover(timeout=seconds, return_adv=True)
        return [(dev.address, adv.local_name or dev.name, dict(adv.manufacturer_data or {}))
                for dev, adv in seen.values()]

    return asyncio.run(_scan())


class HciRealSide:
    """The real side against the flashed reference peripheral at BLE address `endpoint`."""

    backend = "hci"

    def __init__(self, endpoint: str, idle_timeout: float = 120.0):
        self.endpoint = endpoint
        self.idle_timeout = idle_timeout
        self._proc: subprocess.Popen | None = None
        self._runtime: str | None = None
        self._info_path: str | None = None

    @property
    def target(self) -> str:
        return self.endpoint

    @property
    def env(self) -> dict:
        e = dict(os.environ)
        e["ESPILON_PROBE_RUNTIME"] = self._runtime or ""
        e["ESPILON_PROBE_BRIDGE_IDLE"] = str(self.idle_timeout)
        return e

    def start(self) -> str:
        # Same layout as backends.serial._runtime_dir(), computed for OUR isolated base so the
        # client (given ESPILON_PROBE_RUNTIME through `env`) finds this daemon and no other.
        self._runtime = tempfile.mkdtemp(prefix="espilon-probe-hci-")
        rendezvous = os.path.join(self._runtime, "espilon-probe")
        os.makedirs(rendezvous, mode=0o700, exist_ok=True)
        self._info_path = os.path.join(rendezvous, f"{_target_key('hci', self.endpoint)}.json")
        cmd = [sys.executable, "-m", "espilon_probe.bridges",
               "--medium", "hci", "--endpoint", self.endpoint,
               "--listen", "127.0.0.1:0",
               "--announce", self._info_path, "--idle-timeout", str(self.idle_timeout)]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                      env=_child_env())
        line = self._proc.stdout.readline() if self._proc.stdout else ""
        if not line.strip().startswith(_READY_PREFIX):
            err = self._proc.stderr.read() if self._proc.stderr else ""
            self.stop()
            raise RuntimeError(f"hci bridge for {self.endpoint!r} did not start: "
                               f"{line.strip()!r} {err.strip()}")
        return self.endpoint

    def stop(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            for stream in (self._proc.stdout, self._proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass
            self._proc = None
        if self._runtime:
            shutil.rmtree(self._runtime, ignore_errors=True)
            self._runtime = None

    def __enter__(self) -> "HciRealSide":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()
