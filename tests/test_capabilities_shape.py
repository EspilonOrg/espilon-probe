"""Capabilities.shape (convention C2): backward-compatible, surfaced by `info`.

`shape` is one of "packet" | "stream" | "transaction"; it defaults to "packet" so the
existing four protocols and any older bridge keep working unchanged.
"""

import os
try:
    import pty
except ImportError:          # no pty off POSIX: the tests that need one are marked
    pty = None

import pytest

from espilon_probe import cli
from espilon_probe.backends.serial import SerialBackend
from espilon_probe.bridges.media.socketcan import CanMedium
from espilon_probe.core.backend import Capabilities

from _mock_bridge import GATT_CAPS, gatt_respond, serve_mock
from _host import needs_pty


def test_shape_defaults_to_packet():
    c = Capabilities(protocol="x", transport="virtual")
    assert c.shape == "packet"


def test_ftdi_spi_medium_is_transaction_and_advertises_only_spi():
    # The ftdi SPI medium advertises its static caps with NO pyftdi and NO adapter (caps() touches
    # neither), mirroring the CanMedium static-caps check below. shape=transaction, verbs=[scan,spi]
    # only, so the client gate refuses the other buses and the relay verbs (docs/design/
    # real-bus-backends.md sections 2.4, 4).
    from espilon_probe.bridges.media.ftdi import SpiFtdiMedium
    caps = SpiFtdiMedium("ftdi://ftdi:232h/1").caps()
    assert caps["shape"] == "transaction"
    assert caps["protocol"] == "spi"
    assert caps["verbs"] == ["scan", "spi"]
    for gated in ("jtag", "i2c", "sniff", "inject", "replay", "gatt"):
        assert gated not in caps["verbs"]


@needs_pty
def test_socketcan_is_packet_and_serial_is_stream(probe_runtime):
    # socketcan is now a loopback launcher too; its packet shape is advertised by the bridge's
    # CanMedium (static caps, no socket needed). The serial backend's caps come from the bridge over
    # the medium: open it against a pty and read them back. protocol=uart, shape=stream,
    # transport=serial.
    assert CanMedium("vcan0").caps()["shape"] == "packet"
    master, slave = pty.openpty()
    slave_path = os.ttyname(slave)
    os.close(slave)
    b = SerialBackend(slave_path)
    b.open()
    try:
        caps = b.capabilities()
        assert caps.shape == "stream"
        assert caps.protocol == "uart"
        assert caps.transport == "serial"
    finally:
        b.close()
        os.close(master)


def test_virtual_defaults_shape_when_bridge_omits_it():
    # GATT_CAPS carries no "shape" key; the virtual backend must default it to "packet".
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))
    try:
        from espilon_probe.backends.virtual import VirtualBackend
        with VirtualBackend(f"tcp://127.0.0.1:{port}") as b:
            assert b.capabilities().shape == "packet"
    finally:
        srv.shutdown()
        srv.server_close()


def test_info_prints_shape(capsys):
    srv, port = serve_mock(GATT_CAPS, gatt_respond({"value": "x"}))
    try:
        os.environ["ESP_PROBE"] = f"tcp://127.0.0.1:{port}"
        cli.main(["info"])
        out = capsys.readouterr().out
        assert "shape: packet" in out
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("channels,shown", [([], None), ([11, 15], "channels: 11,15   ")])
def test_info_shows_channels_only_when_the_target_announces_some(capsys, channels, shown):
    srv, port = serve_mock({**GATT_CAPS, "channels": channels}, gatt_respond({"value": "x"}))
    try:
        os.environ["ESP_PROBE"] = f"tcp://127.0.0.1:{port}"
        cli.main(["info"])
        out = capsys.readouterr().out
        if shown is None:
            assert "channels" not in out and "shape: packet   verbs: " in out, out
        else:
            assert shown in out, out
    finally:
        srv.shutdown()
        srv.server_close()
