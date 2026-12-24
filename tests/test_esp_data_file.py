"""`esp write-flash` and `esp burn-key` read their content from a file too (1.1.2).

As hex on the command line an image doubles in size, and Windows `cmd` stops at 8191 characters:
an 8 KiB image did not fit. `--data-file FILE` reads the raw bytes instead, exclusive with the hex
form, which keeps working. Every refusal comes before any connection: a missing, unreadable, empty
or too large file, and both forms or neither.
"""

import os

import pytest

from espilon_probe import cli
from espilon_probe.core import wire

from test_esp import _serve


@pytest.fixture
def esp_target(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for name in ("ESP_PROBE_TARGET", "ESP_PROBE_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    ops, connections = [], []
    srv, port = _serve(ops)
    monkeypatch.setenv("ESP_PROBE", f"tcp://127.0.0.1:{port}")
    real_open = cli._make_backend

    def counted(*a, **kw):
        connections.append(a)
        return real_open(*a, **kw)
    monkeypatch.setattr(cli, "_make_backend", counted)
    yield ops, connections
    srv.shutdown()
    srv.server_close()


def _fails(argv, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    err = capsys.readouterr().err
    code = e.value.code
    return (2 if code == 2 else 1), (err or str(code))


def test_write_flash_reads_the_raw_bytes_of_a_file(esp_target, tmp_path, capsys):
    ops, _ = esp_target
    image = tmp_path / "app.bin"
    image.write_bytes(bytes(range(256)) * 33)                # 8448 bytes: 16896 hex characters
    assert cli.main(["esp", "write-flash", "--encrypt", "app", "--data-file", str(image)]) == 0
    assert capsys.readouterr().out.startswith("ok")
    assert ops[-1] == ("esp.write_flash", {"region": "app", "data": image.read_bytes().hex(),
                                           "encrypt": True})


def test_burn_key_reads_the_raw_bytes_of_a_file(esp_target, tmp_path, capsys):
    ops, _ = esp_target
    key = tmp_path / "xts.bin"
    key.write_bytes(bytes.fromhex("00112233445566778899aabbccddeeff" * 2))
    assert cli.main(["esp", "burn-key", "key1", "xts_aes_128", "--data-file", str(key)]) == 0
    assert ops[-1] == ("esp.burn_key", {"block": "key1", "purpose": "xts_aes_128",
                                        "data": key.read_bytes().hex()})


def test_the_hex_forms_still_work(esp_target, capsys):
    ops, _ = esp_target
    assert cli.main(["esp", "write-flash", "app", "deadbeef"]) == 0
    assert cli.main(["esp", "burn-key", "key0", "user", "--data", "aabb"]) == 0
    assert [o[1]["data"] for o in ops] == ["deadbeef", "aabb"]


def test_a_burn_key_on_an_unknown_block_is_still_refused(esp_target, tmp_path, capsys):
    ops, _ = esp_target
    key = tmp_path / "k.bin"
    key.write_bytes(b"\x01" * 32)
    code, err = _fails(["esp", "burn-key", "key9", "user", "--data-file", str(key)], capsys)
    assert code == 1 and "unknown key block 'key9'" in err
    assert ops == []                                        # nothing burned


@pytest.mark.parametrize("argv, says", [
    (["esp", "write-flash", "app", "00", "--data-file", "X"], "not both"),
    (["esp", "write-flash", "app"], "needs the image"),
    (["esp", "burn-key", "key0", "user", "--data", "00", "--data-file", "X"], "not allowed with"),
    (["esp", "burn-key", "key0", "user"], "one of the arguments --data --data-file is required"),
])
def test_both_forms_or_neither_is_a_usage_error(esp_target, argv, says, capsys):
    _, connections = esp_target
    code, err = _fails(argv, capsys)
    assert code == 2 and says in err, err
    assert connections == []


def test_a_missing_file_is_said_before_connecting(esp_target, tmp_path, capsys):
    _, connections = esp_target
    missing = tmp_path / "nope.bin"
    code, err = _fails(["esp", "write-flash", "app", "--data-file", str(missing)], capsys)
    assert code == 1 and f"cannot read the image file {missing}: " in err, err
    assert connections == []


def test_a_directory_is_unreadable(esp_target, tmp_path, capsys):
    _, connections = esp_target
    code, err = _fails(["esp", "burn-key", "key0", "user", "--data-file", str(tmp_path)], capsys)
    assert code == 1 and f"cannot read the key file {tmp_path}: " in err, err
    assert connections == []


def test_an_empty_file_is_refused(esp_target, tmp_path, capsys):
    _, connections = esp_target
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    code, err = _fails(["esp", "write-flash", "app", "--data-file", str(empty)], capsys)
    assert code == 2 and f"the image file {empty} is empty" in err, err
    assert connections == []


def test_a_file_larger_than_one_wire_message_is_refused_before_sending(esp_target, tmp_path,
                                                                      capsys):
    _, connections = esp_target
    room = cli._esp_data_room("esp.write_flash", region="app", encrypt=False)
    big = tmp_path / "big.bin"
    with open(big, "wb") as fh:
        fh.truncate(room + 1)
    code, err = _fails(["esp", "write-flash", "app", "--data-file", str(big)], capsys)
    assert code == 2, err
    assert f"is {room + 1} bytes; one wire message carries at most {room}" in err, err
    assert connections == []


def test_the_room_is_what_the_wire_really_carries():
    """The limit is the wire's own: the largest image fits one message, a byte more does not."""
    room = cli._esp_data_room("esp.write_flash", region="app", encrypt=True)
    msg = {"t": wire.OP, "verb": "esp.write_flash",
           "args": {"region": "app", "data": "00" * room, "encrypt": True}}
    assert len(wire.encode(msg)) <= wire.MAX_MSG + 4
    msg["args"]["data"] = "00" * (room + 1)
    with pytest.raises(wire.ProtocolError):
        wire.encode(msg)
    assert room > 4 * 1024 * 1024 - 4096                     # about 4 MiB, not a few KiB


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="POSIX permissions, not root")
def test_an_unreadable_file_is_said(esp_target, tmp_path, capsys):
    _, connections = esp_target
    locked = tmp_path / "locked.bin"
    locked.write_bytes(b"\x00")
    locked.chmod(0)
    try:
        code, err = _fails(["esp", "write-flash", "app", "--data-file", str(locked)], capsys)
    finally:
        locked.chmod(0o600)
    assert code == 1 and "Permission denied" in err, err
    assert connections == []
