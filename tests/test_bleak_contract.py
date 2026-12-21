"""The real bleak API the hci medium calls, checked against whatever bleak is installed.

The `[hci]` extra carries a lower bound only (`bleak>=0.21`), no ceiling: a ceiling on a library
extra makes pip refuse, or downgrade, any environment where another tool needs a newer bleak. What
a ceiling would protect against, a bleak release that renames what `bridges/media/hci.py` calls, is
caught here instead: the CI `bleak` job runs this file against the lowest supported bleak and the
newest one on PyPI (on every push and once a week), with PROBE_REQUIRE_BLEAK=1 so a missing bleak
FAILS rather than skips.

The rest of the suite proves the medium against a stand-in bleak (tests/test_hci_medium.py). This
file proves the stand-in's shape is still the real one: the call signatures, the attributes read
off an advertisement and a characteristic, and above all that a REAL bleak GATT error is mapped to
its ATT code by `_att_code`. The last one is load-bearing: `_is_gatt_protocol_error` recognises
bleak 3's `BleakGATTProtocolError` by class name and module, so a rename upstream would silently
turn every ATT error into a generic wire ERROR. Here it fails loud instead.

Without bleak installed (the default dev setup) the whole file is one named skip.
"""

import inspect
import os

import pytest

from espilon_probe.bridges.media import hci

if os.environ.get("PROBE_REQUIRE_BLEAK") == "1":
    import bleak                                  # the CI job: missing bleak is a failure
else:
    bleak = pytest.importorskip("bleak", reason="bleak not installed (pip install -e '.[hci]')")

import bleak.exc  # noqa: E402  (after the skip decision above)


def _accepts(func, name: str) -> bool:
    """True when `func` takes `name` as a keyword: a named parameter, or a **kwargs catch-all."""
    params = inspect.signature(func).parameters
    if name in params and params[name].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                                inspect.Parameter.KEYWORD_ONLY):
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def test_the_scanner_calls_the_medium_makes_exist():
    assert _accepts(bleak.BleakScanner.__init__, "detection_callback")
    assert inspect.iscoroutinefunction(bleak.BleakScanner.start)
    assert inspect.iscoroutinefunction(bleak.BleakScanner.stop)
    assert _accepts(bleak.BleakScanner.find_device_by_name, "timeout")


def test_the_client_calls_the_medium_makes_exist():
    first = list(inspect.signature(bleak.BleakClient.__init__).parameters)[1]
    assert first == "address_or_ble_device"          # BleakClient(device), positional
    assert _accepts(bleak.BleakClient.connect, "timeout")
    assert _accepts(bleak.BleakClient.write_gatt_char, "response")
    for coro in ("connect", "disconnect", "read_gatt_char", "write_gatt_char"):
        assert inspect.iscoroutinefunction(getattr(bleak.BleakClient, coro)), coro
    for prop in ("is_connected", "services"):
        assert isinstance(inspect.getattr_static(bleak.BleakClient, prop), property), prop


def test_the_attributes_the_medium_reads_exist():
    from bleak.backends.characteristic import BleakGATTCharacteristic
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData
    from bleak.backends.service import BleakGATTService

    for field in ("local_name", "manufacturer_data", "rssi"):
        assert field in AdvertisementData._fields, field
    for attr in ("handle", "uuid", "properties"):
        assert hasattr(BleakGATTCharacteristic, attr), attr
    assert hasattr(BleakGATTService, "characteristics")
    device = BLEDevice("AA:BB:CC:DD:EE:FF", "fob", None, **_rssi_kwarg())
    assert (device.address, device.name) == ("AA:BB:CC:DD:EE:FF", "fob")


def _rssi_kwarg() -> dict:
    """BLEDevice took a required `rssi` until bleak 1.0, which dropped it."""
    params = inspect.signature(bleak.backends.device.BLEDevice.__init__).parameters
    return {"rssi": -40} if "rssi" in params else {}


def test_a_real_bleak_att_error_maps_to_its_code():
    """At least one structured source must exist and be read, or ATT errors are lost silently."""
    sources = 0
    gatt_error = getattr(bleak.exc, "BleakGATTProtocolError", None)
    if gatt_error is not None:                        # bleak 3.0 and later
        sources += 1
        exc = gatt_error(0x05)
        assert hci._is_gatt_protocol_error(exc)
        assert hci._att_code(exc, is_write=False) == 0x05
        assert hci._att_code(exc, is_write=True) == 0x05
    dbus_error = getattr(bleak.exc, "BleakDBusError", None)
    if dbus_error is not None:                        # BlueZ, every generation
        sources += 1
        exc = dbus_error("org.bluez.Error.NotPermitted", [])
        assert not hci._is_gatt_protocol_error(exc)
        assert hci._att_code(exc, is_write=False) == 0x02
        assert hci._att_code(exc, is_write=True) == 0x03
        assert hci._att_code(dbus_error("org.bluez.Error.Failed", []), is_write=False) is None
    assert sources, "this bleak has neither BleakGATTProtocolError nor BleakDBusError"


def test_the_medium_takes_the_real_bleak():
    medium = hci.HciMedium(hci.NO_TARGET)
    try:
        assert medium._bleak is bleak
    finally:
        medium.close()
