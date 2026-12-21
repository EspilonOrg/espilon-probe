"""The REAL leg of the GATT conformance (`make conformance-gatt-real`), exercised without hardware.

The real leg cannot run in CI (BLE has no software loopback), so its machinery is proven here against
a SIMULATED SILICON side: the same GattServer model, served through the shipped client, but with the
layout a real stack produces - stack-assigned handles that differ from the pilot table, GAP/GATT
boilerplate rows, BlueZ's flag spelling, and an enumeration order that is not the table's. If the
UUID-keyed translation and comparison are right, that side passes; every way a real peripheral can
be wrong (no unlock, a leak before unlock, a missing write-without-response, an extra or missing
characteristic) must FAIL, never pass.

Also the presence check (`_esp32_present` used to be a hard-coded False, so the real leg could never
run) and main()'s skip / ambiguity / run decisions.
"""

from __future__ import annotations

import os

import pytest

from conformance import ble_attrs, hci_adapter, run_gatt
from conformance.gatt_server import AttError, GattServer
from conformance.runner import run_tape
from conformance.virtual_gatt_bridge import GattOpMedium, VirtualGattBridge
from espilon_probe.bridges.server import BridgeServer

_TAPE = os.path.join(os.path.dirname(__file__), "..", "conformance", "tapes", "gatt_smoke.json")

_SIG = "0000{:04x}-0000-1000-8000-00805f9b34fb"

# A plausible NimBLE layout as bleak over BlueZ reports it: GAP and GATT first, then the two vendor
# services, characteristic DECLARATION handles. The numbers only have to differ from the pilot table.
_SILICON = {ble_attrs.H_FW_VERSION: 0x000c, ble_attrs.H_UNLOCK: 0x000f, ble_attrs.H_SECRET: 0x0011}


class _SiliconMedium(GattOpMedium):
    """GattServer behind a real-stack-shaped layout. `props` overrides a characteristic's flags,
    `extra` adds characteristics, `drop` removes one, so each test can model one silicon fault."""

    def __init__(self, server=None, props=None, extra=(), drop=()):
        super().__init__(server or GattServer())
        self.props = {ble_attrs.H_FW_VERSION: "read",
                      ble_attrs.H_UNLOCK: "write-without-response,write",
                      ble_attrs.H_SECRET: "read"}
        self.props.update(props or {})
        self.extra = list(extra)
        self.drop = set(drop)
        self.to_model = {real: model for model, real in _SILICON.items()}

    def op(self, verb, args):
        if verb == "gatt.enum":
            rows = [{"handle": 0x0003, "uuid": _SIG.format(0x2a00), "props": "read"},
                    {"handle": 0x0005, "uuid": _SIG.format(0x2a01), "props": "read"},
                    {"handle": 0x0008, "uuid": _SIG.format(0x2a05), "props": "indicate"}]
            # Not the table's order: bleak builds each service's characteristics from a set.
            for a in reversed(self.server.enumerate()):
                if a.handle not in self.drop:
                    rows.append({"handle": _SILICON[a.handle], "uuid": a.uuid,
                                 "props": self.props[a.handle]})
            rows.extend(self.extra)
            return {"characteristics": rows}
        args = dict(args)
        real = int(args.get("handle"))
        if real not in self.to_model:
            raise ValueError(f"no characteristic with handle {real}")
        args["handle"] = self.to_model[real]
        return super().op(verb, args)


class _SiliconSide(VirtualGattBridge):
    """A real side reached through the shipped client, serving `_SiliconMedium`."""

    def __init__(self, medium):
        self.medium = medium
        self.server = BridgeServer(medium, host="127.0.0.1", port=0)
        self.port = None
        self._thread = None


class _NeverUnlocks(GattServer):
    def write(self, handle, value):
        res = super().write(handle, value)
        self.unlocked = False
        return res


class _Leaks(GattServer):
    def read(self, handle):
        if handle == ble_attrs.H_SECRET:
            return ble_attrs.SECRET_VALUE
        return super().read(handle)


class _WrongError(GattServer):
    def read(self, handle):
        if handle == ble_attrs.H_UNLOCK:
            return AttError(ble_attrs.ATT_INVALID_HANDLE)
        return super().read(handle)


# --- the real leg end to end over the shipped client -----------------------------------------------

def test_real_leg_passes_against_a_silicon_shaped_layout():
    ok, report = run_gatt.run_real(_TAPE, _SiliconSide(_SiliconMedium()))
    assert ok, report
    assert "RESULT: PASS" in report
    # The recorded layout is printed for record-then-encode.
    assert "0002->0x000c" in report and "0011->0x000f" in report and "0012->0x0011" in report


@pytest.mark.parametrize("medium, why", [
    (lambda: _SiliconMedium(server=_NeverUnlocks()), "the correct key does not unlock"),
    (lambda: _SiliconMedium(server=_Leaks()), "the secret is served before the unlock"),
    (lambda: _SiliconMedium(server=_WrongError()), "a read of unlock is not ATT 0x02"),
    (lambda: _SiliconMedium(props={ble_attrs.H_UNLOCK: "write"}), "no write-without-response"),
    (lambda: _SiliconMedium(props={ble_attrs.H_SECRET: "read,write"}), "secret is writable"),
    (lambda: _SiliconMedium(extra=[{"handle": 0x0020, "uuid": ble_attrs.uuid(0x0013),
                                    "props": "read"}]), "an extra vendor characteristic"),
    (lambda: _SiliconMedium(extra=[{"handle": 0x0020,
                                    "uuid": "12345678-1234-1234-1234-123456789abc",
                                    "props": "read"}]), "an unknown non-SIG characteristic"),
    (lambda: _SiliconMedium(extra=[{"handle": 0x0020, "uuid": ble_attrs.uuid(0x0012),
                                    "props": "read"}]), "a duplicated uuid"),
    (lambda: _SiliconMedium(drop={ble_attrs.H_SECRET}), "a missing characteristic"),
])
def test_real_leg_fails_on_every_silicon_fault(medium, why):
    ok, report = run_gatt.run_real(_TAPE, _SiliconSide(medium()))
    assert not ok, f"passed although {why}:\n{report}"
    assert "RESULT: FAIL" in report


def test_virtual_leg_accepts_a_write_command():
    # H07's virtual analogue: `gatt write --no-response` to unlock still unlocks.
    steps = [{"argv": ["gatt", "write", "--no-response", "0x0006", "01020304"]},
             {"argv": ["gatt", "read", "0x0008"]}]
    with VirtualGattBridge(GattServer()) as v:
        res = run_tape(v.backend, v.target, steps, env=v.env)
    assert [r.exit_code for r in res] == [0, 0]
    assert "pilot-secret" in res[1].stdout


# --- translation pieces ----------------------------------------------------------------------------

def test_parse_enum_is_strict():
    rows = run_gatt.parse_enum(f"0x000c  {ble_attrs.uuid(2)}  read\n\n")
    assert rows == [(0x000c, ble_attrs.uuid(2), frozenset({"read"}))]
    with pytest.raises(run_gatt.LayoutError):
        run_gatt.parse_enum(f"0x000c  {ble_attrs.uuid(2)}  read\nsomething else\n")
    with pytest.raises(run_gatt.LayoutError):
        run_gatt.parse_enum("0x0c  not-a-uuid  read\n")


def test_remap_steps_translates_handles_and_handle_expects():
    hmap = {0x0003: 0x000c, 0x0006: 0x000f, 0x0008: 0x0011}
    steps = [{"argv": ["gatt", "enum"], "expect": ["0x0003", "0x0006", "read"]},
             {"argv": ["gatt", "read", "0x0003"], "expect": ["pilot-1"]},
             {"argv": ["gatt", "write", "--no-response", "0x0006", "01020304"]},
             {"argv": ["gatt", "read", ble_attrs.uuid(0x0012)]}]
    out = run_gatt.remap_steps(steps, hmap)
    assert out[0]["expect"] == ["0x000c", "0x000f", "read"]
    assert out[1]["argv"] == ["gatt", "read", "0x000c"]
    assert out[2]["argv"] == ["gatt", "write", "--no-response", "0x000f", "01020304"]
    assert out[3]["argv"] == ["gatt", "read", ble_attrs.uuid(0x0012)]
    assert steps[1]["argv"] == ["gatt", "read", "0x0003"]          # the tape itself is untouched


@pytest.mark.parametrize("argv", [
    ["gatt", "read", "0x0042"],          # a handle outside the shared table
    ["gatt", "read", "fw_version"],      # neither a handle nor a full uuid
    ["gatt", "write", "--no-response"],  # no operand at all
])
def test_remap_steps_refuses_what_it_cannot_translate(argv):
    with pytest.raises(run_gatt.LayoutError):
        run_gatt.remap_steps([{"argv": argv}], {0x0003: 0x000c, 0x0006: 0x000f, 0x0008: 0x0011})


# --- presence -------------------------------------------------------------------------------------

_REF = ("AA:BB:CC:DD:EE:01", "probe-gatt", {0xFFFF: b"pilot"})


@pytest.mark.parametrize("rows, expected", [
    ([_REF], ["AA:BB:CC:DD:EE:01"]),
    ([_REF, _REF], ["AA:BB:CC:DD:EE:01"]),                                     # deduplicated
    ([("AA:BB:CC:DD:EE:02", "probe-gatt", {0xFFFF: b"other"})], []),          # name only
    ([("AA:BB:CC:DD:EE:03", "probe-gatt", {0xFFFF: b"pilot", 0x004C: b"x"})], []),
    ([("AA:BB:CC:DD:EE:04", "probe-gat", {0xFFFF: b"pilot"})], []),
    ([("AA:BB:CC:DD:EE:05", None, {0xFFFF: b"pilot"})], []),
    ([], []),
])
def test_presence_identifies_the_reference_peripheral_authoritatively(rows, expected):
    assert hci_adapter.find_reference_peripherals(lambda: rows) == expected
    assert run_gatt._esp32_present(lambda: rows) is bool(expected)


def test_presence_scan_failure_is_absent_not_present():
    def boom():
        raise OSError("adapter is powered off")
    assert run_gatt._esp32_present(boom) is False
    with pytest.raises(OSError):
        run_gatt._esp32_addresses(boom)


# --- main()'s decisions ----------------------------------------------------------------------------

def test_main_skips_without_hci(monkeypatch):
    monkeypatch.setattr(run_gatt, "_has_hci", lambda: False)
    assert run_gatt.main([_TAPE]) == 77


def test_main_skips_without_a_peripheral(monkeypatch):
    monkeypatch.setattr(run_gatt, "_has_hci", lambda: True)
    monkeypatch.setattr(run_gatt, "_esp32_addresses", lambda scan=None: [])
    assert run_gatt.main([_TAPE]) == 77


def test_main_refuses_to_pick_between_two_peripherals(monkeypatch, capsys):
    monkeypatch.setattr(run_gatt, "_has_hci", lambda: True)
    monkeypatch.setattr(run_gatt, "_esp32_addresses", lambda scan=None: ["A", "B"])
    assert run_gatt.main([_TAPE]) == 2
    assert "--real-target" in capsys.readouterr().err


@pytest.mark.parametrize("argv, scanned", [([_TAPE], True),
                                           (["--real-target", "AA:BB:CC:DD:EE:01", _TAPE], False)])
def test_main_runs_the_real_leg_on_the_found_or_given_address(monkeypatch, argv, scanned):
    seen = {}
    monkeypatch.setattr(run_gatt, "_has_hci", lambda: True)

    def fake_addresses(scan=None):
        seen["scanned"] = True
        return ["AA:BB:CC:DD:EE:01"]

    def fake_run_real(tape, side):
        seen["target"] = side.target
        return False, "RESULT: FAIL"

    monkeypatch.setattr(run_gatt, "_esp32_addresses", fake_addresses)
    monkeypatch.setattr(run_gatt, "run_real", fake_run_real)
    assert run_gatt.main(argv) == 1                       # a real-leg FAIL is exit 1, not a skip
    assert seen["target"] == "AA:BB:CC:DD:EE:01"
    assert seen.get("scanned", False) is scanned
