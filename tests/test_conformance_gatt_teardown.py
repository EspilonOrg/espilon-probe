"""The real GATT leg ends by DISCONNECTING the BLE link, proven without hardware.

`make conformance-gatt-real` owns its hci bridge daemon and stops it with SIGTERM at the end
(`HciRealSide.stop`). The reference peripheral accepts ONE link and only advertises while it has
none, so a daemon that dies without disconnecting leaves the board unreachable for the next run, and
a held link also keeps the unlock state alive. Session 4 hit exactly that (D2): the bridge did not
handle SIGTERM, its `finally` never ran, the link stayed open.

This test runs the whole real leg on the code path of the hardware session: the real
`probe-bridge --medium hci` process, the real hci medium and the shipped client, with only `bleak`
replaced by a stand-in package on the daemon's PYTHONPATH. The stand-in models the reference
peripheral firmware (silicon handles, per-link unlock state, one link at a time, ATT errors as
bleak 3 raises them) and records connect / disconnect in a file shared across processes. Two
back-to-back runs must both pass, and the record must show every link closed.
"""

from __future__ import annotations

import json
import os
import pathlib
import textwrap

import pytest

from conformance import run_gatt
from conformance.hci_adapter import HciRealSide

from _host import needs_hci_host

_TAPE = os.path.join(os.path.dirname(__file__), "..", "conformance", "tapes", "gatt_smoke.json")

_FAKE_BLEAK = textwrap.dedent('''
    """Stand-in for bleak: the reference peripheral firmware, seen from a BlueZ central."""
    import json, os

    from . import exc

    _STATE = os.environ["FAKE_BLEAK_STATE"]
    _U = "0000{:04x}-e5b1-4f00-9c00-70726f626500"
    # (handle as bleak reports it, uuid short, props) as gatt_peripheral.c serves them after GAP/GATT.
    _CHARS = [(0x000c, 0x0002, ["read"]), (0x000f, 0x0011, ["write-without-response", "write"]),
              (0x0011, 0x0012, ["read"])]


    def _load():
        try:
            with open(_STATE) as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {"linked": False, "events": []}


    def _save(state):
        with open(_STATE, "w") as fh:
            json.dump(state, fh)


    class _Char:
        def __init__(self, handle, short, props):
            self.handle, self.uuid, self.properties = handle, _U.format(short), props


    class _Service:
        def __init__(self, chars):
            self.characteristics = chars


    class BleakScanner:
        @staticmethod
        async def find_device_by_name(name, timeout=None):
            return None


    class BleakClient:
        def __init__(self, device, **kw):
            self.device = device
            self._connected = False
            self._unlocked = False

        async def connect(self, timeout=None):
            state = _load()
            if state["linked"]:
                # One link at a time: a peripheral still connected to a dead daemon does not
                # advertise, so the new central cannot find it.
                raise exc.BleakDeviceNotFoundError(self.device, "device not advertising")
            state["linked"] = True
            state["events"].append(["connect", os.getpid()])
            _save(state)
            self._connected, self._unlocked = True, False

        async def disconnect(self):
            if self._connected:
                state = _load()
                state["linked"] = False
                state["events"].append(["disconnect", os.getpid()])
                _save(state)
            self._connected, self._unlocked = False, False

        @property
        def is_connected(self):
            return self._connected

        @property
        def services(self):
            return [_Service([_Char(*_CHARS[0])]), _Service([_Char(*c) for c in _CHARS[1:]])]

        async def read_gatt_char(self, spec):
            if spec == 0x000c:
                return bytearray(b"pilot-1")
            if spec == 0x000f:
                raise exc.BleakGATTProtocolError(0x02)
            if spec == 0x0011:
                return bytearray(b"pilot-secret" if self._unlocked else b"\\x00\\x00\\x00\\x00")
            raise exc.BleakCharacteristicNotFoundError(spec)

        async def write_gatt_char(self, spec, data, response=True):
            if spec == 0x000f:
                if bytes(data) == b"\\x01\\x02\\x03\\x04":
                    self._unlocked = True
                return
            if spec in (0x000c, 0x0011):
                raise exc.BleakGATTProtocolError(0x03)
            raise exc.BleakCharacteristicNotFoundError(spec)
''')

_FAKE_EXC = textwrap.dedent('''
    class BleakError(Exception):
        pass


    class BleakGATTProtocolError(BleakError):
        def __init__(self, code):
            super().__init__(f"ATT error 0x{code:02x}")
            self.code = code


    class BleakDeviceNotFoundError(BleakError):
        def __init__(self, identifier, *args):
            super().__init__(identifier, *args)


    class BleakCharacteristicNotFoundError(BleakError):
        pass
''')


@pytest.fixture
def fake_bleak(tmp_path, monkeypatch):
    pkg = tmp_path / "fakebleak" / "bleak"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(_FAKE_BLEAK)
    (pkg / "exc.py").write_text(_FAKE_EXC)
    state = tmp_path / "peripheral.json"
    # The daemon inherits os.environ through _child_env(); the stand-in comes before site-packages.
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(pkg.parent) + (os.pathsep + existing if existing else ""))
    monkeypatch.setenv("FAKE_BLEAK_STATE", str(state))
    return state


def _state(path: pathlib.Path) -> dict:
    return json.loads(path.read_text())


@needs_hci_host
def test_the_real_leg_passes_and_leaves_no_link_open(fake_bleak):
    for run in (1, 2):
        ok, report = run_gatt.run_real(_TAPE, HciRealSide("AA:BB:CC:DD:EE:01"))
        assert ok, f"run {run}:\n{report}"
        state = _state(fake_bleak)
        assert state["linked"] is False, f"run {run} left the BLE link open: {state['events']}"
    kinds = [e[0] for e in _state(fake_bleak)["events"]]
    assert kinds == ["connect", "disconnect", "connect", "disconnect"], kinds


@needs_hci_host
def test_stopping_the_side_disconnects_and_the_daemon_exits_cleanly(fake_bleak):
    side = HciRealSide("AA:BB:CC:DD:EE:01")
    with side:
        disc = run_gatt.run_tape(side.backend, side.target, [{"argv": ["gatt", "enum"]}],
                                 env=side.env)[0]
        assert disc.exit_code == 0, disc.stderr
        assert _state(fake_bleak)["linked"] is True          # the daemon holds the link
        proc = side._proc
    # __exit__ ran stop(): SIGTERM, the bridge's finally closed the medium, the medium disconnected.
    assert proc.returncode == 0, proc.returncode             # a normal exit, not death by signal
    state = _state(fake_bleak)
    assert state["linked"] is False, state["events"]
    assert state["events"][-1][0] == "disconnect"
