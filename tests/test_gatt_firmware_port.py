"""The GATT peripheral firmware is a faithful port of the shared table (conformance/ble_attrs.py).

The firmware (conformance/hardware/gatt-peripheral-esp32/main/gatt_peripheral.c) cannot run here, so
this test reads its SOURCE and holds every fidelity-bearing constant to the Python model it ports:
the values, the unlock key, the 128-bit UUIDs (byte order included), which service carries which
characteristic, each characteristic's flags against the model's props, and the advertisement the
presence check looks for. A drift on either side fails here instead of on the hardware bench.

The parser is deliberately narrow: it understands only the constructs the firmware uses, and a
construct it cannot read raises instead of being skipped.
"""

from __future__ import annotations

import pathlib
import re
import uuid as uuidlib

from conformance import ble_attrs, hci_adapter

_FW = pathlib.Path(__file__).resolve().parent.parent / "conformance" / "hardware" / \
    "gatt-peripheral-esp32"
_SRC = (_FW / "main" / "gatt_peripheral.c").read_text(encoding="utf-8")


def _byte_array(name: str) -> bytes:
    m = re.search(r"static const uint8_t " + name + r"\[\] = \{([^}]*)\};", _SRC)
    assert m, f"{name} not found as a static const uint8_t array"
    out = bytearray()
    for tok in (t.strip() for t in m.group(1).split(",")):
        if re.fullmatch(r"'[ -~]'", tok):
            out.append(ord(tok[1]))
        elif re.fullmatch(r"0x[0-9a-fA-F]{1,2}", tok):
            out.append(int(tok, 16))
        else:
            raise AssertionError(f"{name}: unreadable element {tok!r}")
    return bytes(out)


def _uuid_shorts() -> dict[str, int]:
    found = re.findall(r"static const ble_uuid128_t (UUID_\w+)\s*=\s*PROBE_UUID128\((0x[0-9a-fA-F]+)\);",
                       _SRC)
    return {name: int(short, 16) for name, short in found}


def _uuid_from_macro(short: int) -> str:
    m = re.search(r"#define PROBE_UUID128\(short16\)\s*\\\s*BLE_UUID128_INIT\(([^;]*?)\)\n", _SRC)
    assert m, "PROBE_UUID128 macro not found"
    toks = [t.strip() for t in m.group(1).replace("\\", " ").split(",")]
    assert len(toks) == 16, toks
    assert toks[12:] == ["(uint8_t)((short16) & 0xff)", "(uint8_t)((short16) >> 8)", "0x00", "0x00"]
    le = bytes(int(t, 16) for t in toks[:12]) + bytes([short & 0xFF, short >> 8, 0, 0])
    return str(uuidlib.UUID(bytes=le[::-1]))             # BLE_UUID128_INIT is little endian


def _services() -> list[tuple[str, list[tuple[str, set[str]]]]]:
    body = _SRC[_SRC.index("SERVICES[] = {"):]
    body = body[:body.index("\n};")]
    out = []
    for svc in re.split(r"\.type = BLE_GATT_SVC_TYPE_PRIMARY,", body)[1:]:
        svc_uuid = re.search(r"\.uuid = &(UUID_\w+)\.u,", svc).group(1)
        chars = []
        for chr_uuid, flags in re.findall(
                r"\.uuid = &(UUID_\w+)\.u,\s*\.access_cb = \w+,\s*\.flags = ([A-Z_| ]+),", svc):
            chars.append((chr_uuid, {f.strip() for f in flags.split("|")}))
        out.append((svc_uuid, chars))
    return out


_PROPS_TO_FLAGS = {"read": "BLE_GATT_CHR_F_READ", "write": "BLE_GATT_CHR_F_WRITE",
                   "write-without-response": "BLE_GATT_CHR_F_WRITE_NO_RSP"}


def test_values_are_the_model_values():
    assert _byte_array("FW_VERSION") == ble_attrs.FW_VERSION
    assert _byte_array("LOCKED_SENTINEL") == ble_attrs.LOCKED_SENTINEL
    assert _byte_array("SECRET_VALUE") == ble_attrs.SECRET_VALUE
    assert _byte_array("UNLOCK_KEY") == ble_attrs.UNLOCK_KEY
    for v in (ble_attrs.FW_VERSION, ble_attrs.SECRET_VALUE, ble_attrs.LOCKED_SENTINEL):
        assert len(v) <= 20                               # single-characteristic scope


def test_advertisement_is_what_the_presence_check_looks_for():
    m = re.search(r'static const char DEVICE_NAME\[\] = "([^"]*)";', _SRC)
    assert m and m.group(1) == hci_adapter.PERIPHERAL_NAME
    mfg = _byte_array("MFG_DATA")
    assert int.from_bytes(mfg[:2], "little") == hci_adapter.PERIPHERAL_COMPANY_ID
    assert mfg[2:] == hci_adapter.PERIPHERAL_MFG_PAYLOAD
    # flags (3) + complete name (2 + len) + manufacturer data (2 + len) fit a legacy advertisement.
    assert 3 + (2 + len(hci_adapter.PERIPHERAL_NAME)) + (2 + len(mfg)) <= 31


def test_uuids_are_the_model_uuids_byte_for_byte():
    shorts = _uuid_shorts()
    assert shorts == {"UUID_SVC_DEVINFO": 0x0001, "UUID_FW_VERSION": 0x0002,
                      "UUID_SVC_LOCK": 0x0010, "UUID_UNLOCK": 0x0011, "UUID_SECRET": 0x0012}
    for short in shorts.values():
        assert _uuid_from_macro(short) == ble_attrs.uuid(short)


def test_services_characteristics_and_flags_match_the_table():
    shorts = _uuid_shorts()
    services = _services()
    assert [s for s, _c in services] == ["UUID_SVC_DEVINFO", "UUID_SVC_LOCK"]
    chars = [(ble_attrs.uuid(shorts[c]), flags) for _s, cs in services for c, flags in cs]
    assert [u for u, _f in chars] == [a.uuid for a in ble_attrs.CHARACTERISTICS]
    for (u, flags), attr in zip(chars, ble_attrs.CHARACTERISTICS):
        assert flags == {_PROPS_TO_FLAGS[p] for p in attr.props.split(",")}, attr.uuid
    # fw_version in Device Info; unlock and secret in Lock (docs/design/ble-gatt.md 3.1).
    assert [c for c, _f in services[0][1]] == ["UUID_FW_VERSION"]
    assert [c for c, _f in services[1][1]] == ["UUID_UNLOCK", "UUID_SECRET"]


def test_unlock_state_is_per_connection():
    # Cleared on connect and on disconnect, so every link starts locked (the H06 case), and only one
    # link exists at a time, so a second central cannot read what another unlocked.
    gap = _SRC[_SRC.index("static int gap_event("):]
    gap = gap[:gap.index("\n}\n")]
    for event in ("BLE_GAP_EVENT_CONNECT:", "BLE_GAP_EVENT_DISCONNECT:"):
        case = gap[gap.index(event):]
        case = case[:case.index("return 0;")]
        assert "s_unlocked = false;" in case, event
    assert "CONFIG_BT_NIMBLE_MAX_CONNECTIONS=1" in \
        (_FW / "sdkconfig.defaults").read_text(encoding="utf-8").splitlines()


def test_only_the_exact_key_unlocks():
    body = _SRC[_SRC.index("static int unlock_access("):]
    body = body[:body.index("\n}\n")]
    # Length first, then the bytes: no prefix match, no longer value that starts with the key.
    assert "OS_MBUF_PKTLEN(ctxt->om) == sizeof(UNLOCK_KEY)" in body
    assert "memcmp(buf, UNLOCK_KEY, sizeof(UNLOCK_KEY)) == 0" in body
    assert body.count("s_unlocked = true;") == 1
